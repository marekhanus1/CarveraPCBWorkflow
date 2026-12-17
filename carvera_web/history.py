"""Machine run history ("Historie a statistika") and tool wear statistics.

A *run* is one job played on the machine, derived from the hub's job lifecycle events
(core.EventDetector: job_started / job_resumed / job_finished / job_aborted / job_connection_lost /
job_ended_unknown, tool_change*, alarm) plus the published snapshots (progress, pauses, file).

Run record (persisted, one JSON object per line in <dir>/history.jsonl; append-only – every change
of a run appends its full record again, the last line of an id wins; the file is compacted on load):
    id, job_id, job_name, file (base name), operator {name, team} | None,
    started_at / ended_at (ISO UTC), started_ts / ended_ts / updated_ts (epoch s), duration_s,
    result "completed" | "aborted" | "alarm" | "disconnected" (None while running),
    end_reason (event source, "unknown" for an end nobody saw), tools [{number, name, cut_length_mm}],
    tool_changes, pauses, pause_s, max_pct, connection_lost, resumed, est_time_s, boot

Restart: a run still open in the file (the web/Controller stopped during a job) is continued when the
detector reports `job_resumed` (machine still playing that file), otherwise it is closed as
"disconnected" (end_reason "unknown", end = its last saved time) at the first connected idle snapshot
or the next job start.

Tool wear: when the run belongs to a hub job with a G-code file, per-tool cut lengths come from
`pcbcam.preview.gcode_stats()` (optional – without it runs are only counted). Completed runs add the
whole length, aborted / alarm / disconnected ones a part proportional to the progress reached.
`wear_limit_m` is read from the tool library entry (raw JSON key, if present).

Endpoints (GET only, behind security.security_middleware like every route; same-origin only):
    GET /api/history?limit=50&offset=0&user=&team=&result=
    GET /api/stats?from=YYYY-MM-DD&to=YYYY-MM-DD
Hub event `history_run_ended {run}` is published when a run ends (or its result changes later).
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

from aiohttp import web

from . import core
from .security import same_origin_get

log = logging.getLogger("carvera_web.history")

DEFAULT_HISTORY_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "history")
HISTORY_FILE = "history.jsonl"
RESULTS = ("completed", "aborted", "alarm", "disconnected")
PAUSE_STATES = ("Pause", "Hold", "Paused", "Hold:0", "Hold:1")
HEARTBEAT_S = 300.0  # running run is re-saved this often (restart then knows roughly when it ended)
ALARM_UPGRADE_S = 5.0  # alarm event this long after an "aborted" end turns it into "alarm"
MAX_LIMIT = 500


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_id(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y%m%d-%H%M%S") + "-" + os.urandom(2).hex()


def _base(path) -> str:
    return os.path.basename(str(path or "").replace("\\", "/"))


def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


# --------------------------------------------------------------------------- store
class HistoryStore:
    """Append-only JSONL store of run records. `root=None` = in memory only (tests, no --history)."""

    def __init__(self, root: str | None = DEFAULT_HISTORY_DIR):
        self.root = Path(root) if root else None
        self._lock = threading.Lock()
        self._runs: dict[str, dict] = {}
        self._load()

    @property
    def path(self) -> Path | None:
        return self.root / HISTORY_FILE if self.root else None

    def _load(self) -> None:
        p = self.path
        if p is None or not p.is_file():
            return
        lines = 0
        try:
            with open(p, encoding="utf-8") as f:
                for ln in f:
                    if not ln.strip():
                        continue
                    lines += 1
                    try:
                        rec = json.loads(ln)
                    except ValueError:
                        log.warning("history: skipping a broken line in %s", p)
                        continue
                    if isinstance(rec, dict) and isinstance(rec.get("id"), str):
                        self._runs.pop(rec["id"], None)  # keep insertion order = last write
                        self._runs[rec["id"]] = rec
        except OSError:
            log.exception("history: cannot read %s", p)
            return
        if lines > 2 * len(self._runs) + 50:
            self._compact()

    def _compact(self) -> None:
        p = self.path
        tmp = p.with_suffix(".jsonl.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                for rec in sorted(self._runs.values(), key=lambda r: r.get("started_ts") or 0):
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            os.replace(tmp, p)
            log.info("history: compacted %s (%d runs)", p, len(self._runs))
        except OSError:
            log.exception("history: compaction of %s failed", p)

    def save(self, run: dict) -> None:
        rec = {k: v for k, v in run.items() if not k.startswith("_")}
        with self._lock:
            self._runs.pop(rec["id"], None)
            self._runs[rec["id"]] = rec
            p = self.path
            if p is None:
                return
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                with open(p, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except OSError:
                log.exception("history: cannot write %s (run %s kept in memory)", p, rec["id"])

    def runs(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._runs.values()]

    def open_runs(self) -> list[dict]:
        return [r for r in self.runs() if not r.get("result")]


# --------------------------------------------------------------------------- recorder
def _load_gcode_stats():
    try:
        from pcbcam.preview import gcode_stats  # written separately; optional
    except Exception:  # noqa: BLE001 - absent or broken: runs are only counted
        return None
    return gcode_stats


class HistoryRecorder:
    """Hub listener (`on_event`) + state listener (`on_state`) building run records.

    Both run on the producer thread (Kivy thread, fake machine thread, web loop for publish_event),
    so they only update memory and append one line; job / G-code lookups run in a worker thread
    (`async_resolve=False` for tests)."""

    def __init__(self, store: HistoryStore, hub=None, jobs=None, library_path=None,
                 clock: Callable[[], float] = time.time, gcode_stats=None, async_resolve: bool = True):
        self.store = store
        self.hub = hub
        self.jobs = jobs
        self.library_path = library_path
        self.clock = clock
        self._gcode_stats = gcode_stats
        self.async_resolve = async_resolve
        self._lock = threading.RLock()
        self.current: dict | None = None
        self._orphans: list[dict] = store.open_runs()  # open runs from a previous process
        self._last_ended: dict | None = None
        self._last_snap: dict = {}
        self._in_pause_since: float | None = None
        if self._orphans:
            log.info("history: %d run(s) open from the previous start – waiting for job_resumed",
                     len(self._orphans))

    # ------------------------------------------------------------------ helpers
    def _save(self, run: dict) -> None:
        run["updated_ts"] = self.clock()
        self.store.save(run)

    def _publish_end(self, run: dict) -> None:
        if self.hub is None:
            return
        try:
            self.hub.publish_event("history_run_ended", run=public_run(run, self.clock()))
        except Exception:  # noqa: BLE001
            log.exception("history: could not publish history_run_ended")

    def _new_run(self, file: str, ts: float, resumed: bool = False) -> dict:
        snap = self._last_snap
        run = {
            "id": _new_id(ts), "job_id": None, "job_name": None, "file": _base(file) or _base(snap.get("file")),
            "operator": None, "started_at": iso(ts), "started_ts": ts, "ended_at": None, "ended_ts": None,
            "duration_s": None, "result": None, "end_reason": None, "tools": [], "tool_changes": 0,
            "pauses": 0, "pause_s": 0.0, "max_pct": None, "connection_lost": False, "resumed": 1 if resumed else 0,
            "est_time_s": None, "boot": getattr(self.hub, "boot", None),
            "_alarm": False, "_lengths": None, "_gcode_tools": None,
        }
        tool = snap.get("tool")
        if isinstance(tool, int) and not isinstance(tool, bool) and tool > 0:
            self._add_tool(run, tool, snap.get("tool_name") or "")
        self._match_job(run, snap.get("last_upload"))
        return run

    @staticmethod
    def _add_tool(run: dict, number, name: str = "") -> None:
        if isinstance(number, bool) or not isinstance(number, int) or number < 0:
            return
        for t in run["tools"]:
            if t["number"] == number:
                if name and not t.get("name"):
                    t["name"] = name
                return
        run["tools"].append({"number": number, "name": name or "", "cut_length_mm": None})

    def _match_job(self, run: dict, last_upload: dict | None) -> None:
        """Job / operator from the hub's last upload record (same rule as core.operator_of)."""
        if not run.get("file"):
            return
        lu = last_upload if isinstance(last_upload, dict) else None
        if lu and lu.get("file") and _base(lu["file"]) == run["file"]:
            run["job_id"] = lu.get("job_id")
            run["job_name"] = lu.get("job_name")
            op = core.operator_of(run["file"], lu, True)
            if op and op.get("name"):
                run["operator"] = {"name": op["name"], "team": op.get("team") or ""}
        self._start_resolve(run)

    def _start_resolve(self, run: dict) -> None:
        if self.jobs is None and self._gcode_stats is None:
            return
        if self.async_resolve:
            threading.Thread(target=self._resolve, args=(run,), name="history-resolve", daemon=True).start()
        else:
            self._resolve(run)

    def _resolve(self, run: dict) -> None:
        """Worker: find the hub job of the run's SD file, its G-code tools and cut lengths."""
        try:
            job_id, meta, gpath = run.get("job_id"), None, None
            if self.jobs is not None:
                if not job_id:
                    job_id = self.jobs.find_job_by_sd_name(run["file"])
                if job_id:
                    try:
                        meta = self.jobs.get(job_id)
                    except Exception:  # noqa: BLE001 - deleted / broken job
                        meta = None
                if meta:
                    try:
                        gpath = self.jobs.gcode_path_of(meta)
                    except Exception:  # noqa: BLE001
                        gpath = None
            header, lengths, est = None, None, None
            if gpath is not None:
                try:
                    from .jobs import parse_gcode_tools

                    header = parse_gcode_tools(gpath)
                except Exception:  # noqa: BLE001
                    header = None
                fn = self._gcode_stats or _load_gcode_stats()
                if fn is not None:
                    try:
                        st = fn(str(gpath)) or {}
                        lengths = {}
                        for t in st.get("tools") or []:
                            n = t.get("number")
                            if isinstance(n, int) and not isinstance(n, bool):
                                lengths[n] = (_num(t.get("cut_length_mm")) or 0.0, t.get("name") or "")
                        est = _num(st.get("est_time_s"))
                    except Exception:  # noqa: BLE001
                        log.exception("history: gcode_stats failed for %s", gpath)
                        lengths = None
            with self._lock:
                if job_id and not run.get("job_id"):
                    run["job_id"] = job_id
                if meta:
                    run["job_name"] = run.get("job_name") or meta.get("name")
                    if not run.get("operator"):
                        by = meta.get("uploaded_by")
                        if isinstance(by, dict) and by.get("name"):
                            run["operator"] = {"name": by["name"], "team": by.get("team") or ""}
                gtools = []
                for t in header or []:
                    gtools.append((t["number"], t.get("name") or ""))
                for n, (_mm, name) in sorted((lengths or {}).items()):
                    if n not in [g[0] for g in gtools]:
                        gtools.append((n, name))
                if gtools:
                    run["_gcode_tools"] = gtools
                    observed = {t["number"]: t.get("name") for t in run["tools"]}
                    run["tools"] = [{"number": n, "name": name or observed.get(n) or "", "cut_length_mm": None}
                                    for n, name in gtools]
                if lengths is not None:
                    run["_lengths"] = {n: mm for n, (mm, _name) in lengths.items()}
                    run["est_time_s"] = est
                ended = bool(run.get("result"))
                if ended:
                    self._apply_wear(run)
                changed = bool(meta or gtools or lengths is not None)
                if changed:
                    self._save(run)
            if ended and changed:
                self._publish_end(run)
        except Exception:  # noqa: BLE001 - never kill anything because of statistics
            log.exception("history: resolving run %s failed", run.get("id"))

    @staticmethod
    def _apply_wear(run: dict) -> None:
        lengths = run.get("_lengths")
        if not lengths:
            return
        if run.get("result") == "completed":
            factor = 1.0
        else:
            pct = _num(run.get("max_pct"))
            factor = max(0.0, min(1.0, (pct or 0.0) / 100.0))
        for t in run["tools"]:
            mm = lengths.get(t["number"])
            t["cut_length_mm"] = round(mm * factor, 1) if mm is not None else None

    def _end(self, run: dict, result: str, reason: str, ts: float) -> None:
        """Lock held. Close `run` with `result`."""
        if self._in_pause_since is not None and run is self.current:
            run["pause_s"] = round(run["pause_s"] + max(0.0, ts - self._in_pause_since), 1)
            self._in_pause_since = None
        run["result"] = result
        run["end_reason"] = reason
        run["ended_ts"] = ts
        run["ended_at"] = iso(ts)
        run["duration_s"] = round(max(0.0, ts - (run.get("started_ts") or ts)), 1)
        self._apply_wear(run)
        self._save(run)

    def _close_orphans(self, keep: dict | None = None) -> list[dict]:
        """Lock held. Close every leftover open run of a previous process as disconnected/unknown."""
        closed = []
        for run in self._orphans:
            if run is keep:
                continue
            end = run.get("updated_ts") or run.get("started_ts") or self.clock()
            run.setdefault("tools", [])
            self._end(run, "disconnected", "unknown", end)
            closed.append(run)
        self._orphans = []
        return closed

    # ------------------------------------------------------------------ listeners
    def on_event(self, ev: dict) -> None:
        t = ev.get("type")
        if t not in ("job_started", "job_resumed", "job_finished", "job_aborted", "job_ended_unknown",
                     "job_connection_lost", "tool_change", "tool_change_done", "alarm"):
            return
        ts = _num(ev.get("ts")) or self.clock()
        ended: list[dict] = []
        with self._lock:
            cur = self.current
            if t == "job_started":
                ended += self._close_orphans()
                if cur is not None:  # the detector always ends a job first; defensive
                    self._end(cur, "disconnected", "unknown", ts)
                    ended.append(cur)
                self.current = self._new_run(ev.get("file") or "", ts)
                self._in_pause_since = None
                self._save(self.current)
            elif t == "job_resumed":
                if cur is None:
                    file = _base(ev.get("file"))
                    pick = None
                    for run in sorted(self._orphans, key=lambda r: r.get("started_ts") or 0, reverse=True):
                        if not file or not run.get("file") or run["file"] == file:
                            pick = run
                            break
                    ended += self._close_orphans(keep=pick)
                    if pick is not None:
                        pick["resumed"] = int(pick.get("resumed") or 0) + 1
                        pick.setdefault("_alarm", False)
                        if not pick.get("file") and file:
                            pick["file"] = file
                        self.current = pick
                        self._restore_lengths(pick)
                    else:
                        self.current = self._new_run(ev.get("file") or "", ts, resumed=True)
                    self._save(self.current)
                elif cur.get("connection_lost"):
                    self._save(cur)
            elif t in ("job_finished", "job_aborted", "job_ended_unknown"):
                if cur is not None:
                    if t == "job_finished":
                        result = "completed"
                    elif t == "job_ended_unknown":
                        result = "disconnected"
                    elif (cur.get("_alarm") or ev.get("source") == "status"
                          or str(ev.get("line") or "").startswith("Aborted by halt")):
                        result = "alarm"
                    else:
                        result = "aborted"
                    reason = "unknown" if t == "job_ended_unknown" else str(ev.get("source") or "")
                    self._end(cur, result, reason, ts)
                    ended.append(cur)
                    self._last_ended = cur
                    self.current = None
            elif t == "job_connection_lost":
                if cur is not None:
                    cur["connection_lost"] = True
                    self._save(cur)
            elif t == "tool_change":
                if cur is not None:
                    self._add_tool(cur, ev.get("tool"), ev.get("name") or "")
            elif t == "tool_change_done":
                if cur is not None:
                    cur["tool_changes"] = int(cur.get("tool_changes") or 0) + 1
                    self._save(cur)
            elif t == "alarm":
                if cur is not None:
                    cur["_alarm"] = True
                else:
                    le = self._last_ended
                    if le is not None and le.get("result") == "aborted" and ts - (le.get("ended_ts") or 0) <= ALARM_UPGRADE_S:
                        le["result"] = "alarm"
                        self._apply_wear(le)
                        self._save(le)
                        ended.append(le)
        for run in ended:
            self._publish_end(run)

    def _restore_lengths(self, run: dict) -> None:
        """Lock held. A run loaded from the file lost its private fields – resolve its G-code again."""
        if run.get("_lengths") is None and (run.get("job_id") or run.get("file")):
            self._start_resolve(run)

    def on_state(self, snap: dict) -> None:
        now = self.clock()
        ended: list[dict] = []
        with self._lock:
            self._last_snap = snap
            connected, playing = bool(snap.get("connected")), bool(snap.get("playing"))
            if self._orphans and connected and not playing and self.current is None:
                det = getattr(self.hub, "detector", None)
                if not (det is not None and det.job_active):
                    ended += self._close_orphans()
            cur = self.current
            if cur is not None and connected:
                pct = _num((snap.get("progress") or {}).get("percent")) if isinstance(snap.get("progress"), dict) else None
                if pct is not None:
                    cur["max_pct"] = max(_num(cur.get("max_pct")) or 0.0, pct)
                if not cur.get("file") and snap.get("file"):
                    cur["file"] = _base(snap["file"])
                    self._match_job(cur, snap.get("last_upload"))
                state = snap.get("state")
                if state in PAUSE_STATES:
                    if self._in_pause_since is None:
                        self._in_pause_since = now
                        cur["pauses"] = int(cur.get("pauses") or 0) + 1
                        self._save(cur)
                elif self._in_pause_since is not None:
                    cur["pause_s"] = round(cur["pause_s"] + max(0.0, now - self._in_pause_since), 1)
                    self._in_pause_since = None
                    self._save(cur)
                if now - (cur.get("updated_ts") or 0) >= HEARTBEAT_S:
                    self._save(cur)
        for run in ended:
            self._publish_end(run)

    # ------------------------------------------------------------------ queries
    def all_runs(self) -> list[dict]:
        """Stored runs with the in-memory current run on top of its stored copy."""
        runs = {r["id"]: r for r in self.store.runs()}
        with self._lock:
            if self.current is not None:
                runs[self.current["id"]] = {k: v for k, v in self.current.items() if not k.startswith("_")}
        return list(runs.values())

    def wear_limits(self) -> dict[int, dict]:
        """{tool number: {"name", "wear_limit_m"}} from the raw tool library JSON (missing key -> None)."""
        out: dict[int, dict] = {}
        if not self.library_path:
            return out
        try:
            data = json.loads(Path(self.library_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return out
        for t in (data.get("tools") if isinstance(data, dict) else None) or []:
            if not isinstance(t, dict):
                continue
            n = t.get("number")
            if isinstance(n, bool) or not isinstance(n, int):
                continue
            lim = _num(t.get("wear_limit_m"))
            out[n] = {"name": t.get("name") or "", "wear_limit_m": lim if lim and lim > 0 else None}
        return out


# --------------------------------------------------------------------------- shaping / filters
def public_run(run: dict, now: float | None = None) -> dict:
    result = run.get("result") or "running"
    dur = run.get("duration_s")
    if result == "running" and run.get("started_ts"):
        dur = round(max(0.0, (now or time.time()) - run["started_ts"]), 1)
    op = run.get("operator")
    return {
        "id": run["id"], "job_id": run.get("job_id"), "job_name": run.get("job_name"), "file": run.get("file") or "",
        "operator": {"name": op.get("name"), "team": op.get("team") or ""} if isinstance(op, dict) and op.get("name") else None,
        "started_at": run.get("started_at"), "ended_at": run.get("ended_at"), "duration_s": dur, "result": result,
        "end_reason": run.get("end_reason"),
        "tools": [{"number": t.get("number"), "name": t.get("name") or "", "cut_length_mm": t.get("cut_length_mm")}
                  for t in run.get("tools") or []],
        "tool_changes": int(run.get("tool_changes") or 0), "pauses": int(run.get("pauses") or 0),
        "pause_s": run.get("pause_s") or 0.0, "progress_pct": run.get("max_pct"),
        "connection_lost": bool(run.get("connection_lost")), "est_time_s": run.get("est_time_s"),
    }


def _fold(s) -> str:
    return str(s or "").strip().casefold()


def query_history(runs: list[dict], limit: int = 50, offset: int = 0, user: str = "", team: str = "",
                  result: str = "", now: float | None = None) -> dict:
    items = sorted(runs, key=lambda r: r.get("started_ts") or 0, reverse=True)
    if user:
        items = [r for r in items if isinstance(r.get("operator"), dict) and _fold(r["operator"].get("name")) == _fold(user)]
    if team:
        items = [r for r in items if isinstance(r.get("operator"), dict) and _fold(r["operator"].get("team")) == _fold(team)]
    if result:
        items = [r for r in items if (r.get("result") or "running") == result]
    return {"items": [public_run(r, now) for r in items[offset: offset + limit]], "total": len(items)}


def _parse_date(value: str, field: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise core.ActionError("invalid_" + field, "Datum '%s' musí být ve tvaru RRRR-MM-DD." % field, 400) from None


def compute_stats(runs: list[dict], date_from: date | None = None, date_to: date | None = None,
                  limits: dict[int, dict] | None = None) -> dict:
    """Aggregates of ENDED runs whose local start date is within [date_from, date_to].

    Deliberately no per-user / per-team breakdown (privacy); per-run operator is in /api/history."""
    limits = limits or {}
    totals = {"runs": 0, "completed": 0, "aborted": 0, "alarm": 0, "disconnected": 0, "machine_time_s": 0.0}
    months: dict[str, dict] = {}
    tools: dict[int, dict] = {}
    for r in runs:
        if r.get("result") not in RESULTS or not r.get("started_ts"):
            continue
        local = datetime.fromtimestamp(r["started_ts"])
        if (date_from and local.date() < date_from) or (date_to and local.date() > date_to):
            continue
        dur = _num(r.get("duration_s")) or 0.0
        totals["runs"] += 1
        totals[r["result"]] += 1
        totals["machine_time_s"] += dur
        mkey = local.strftime("%Y-%m")
        m = months.setdefault(mkey, {"month": mkey, "runs": 0, "machine_time_s": 0.0})
        m["runs"] += 1
        m["machine_time_s"] += dur
        for t in r.get("tools") or []:
            n = t.get("number")
            if isinstance(n, bool) or not isinstance(n, int):
                continue
            agg = tools.setdefault(n, {"number": n, "name": "", "runs": 0, "cut_length_mm": 0.0})
            agg["runs"] += 1
            agg["name"] = t.get("name") or agg["name"]
            agg["cut_length_mm"] += _num(t.get("cut_length_mm")) or 0.0

    def _r(d):
        d["machine_time_s"] = round(d["machine_time_s"], 1)
        return d

    tool_list = []
    for n in sorted(tools):
        agg = tools[n]
        lim = (limits.get(n) or {}).get("wear_limit_m")
        cut_m = round(agg["cut_length_mm"] / 1000.0, 3)
        tool_list.append({"number": n, "name": agg["name"] or (limits.get(n) or {}).get("name") or "T%d" % n,
                          "runs": agg["runs"], "cut_length_m": cut_m, "wear_limit_m": lim,
                          "wear_pct": round(cut_m / lim * 100.0, 1) if lim else None})
    return {
        "totals": _r(totals),
        "by_month": [_r(months[k]) for k in sorted(months)],
        "tools": tool_list,
    }


# --------------------------------------------------------------------------- routes
HISTORY_KEY = web.AppKey("history", HistoryRecorder)


def _json(data, status=200):
    return web.json_response(data, status=status, dumps=lambda o: json.dumps(o, ensure_ascii=False))


def _int_param(request, name: str, default: int, lo: int, hi: int) -> int:
    raw = request.query.get(name, "")
    if raw == "":
        return default
    try:
        v = int(raw)
    except ValueError:
        raise core.ActionError("invalid_" + name, "Parametr '%s' musí být celé číslo." % name, 400) from None
    if not lo <= v <= hi:
        raise core.ActionError("invalid_" + name, "Parametr '%s' musí být %d–%d." % (name, lo, hi), 400)
    return v


@same_origin_get
async def get_history(request):
    try:
        limit = _int_param(request, "limit", 50, 1, MAX_LIMIT)
        offset = _int_param(request, "offset", 0, 0, 10 ** 9)
        result = request.query.get("result", "").strip()
        if result and result not in RESULTS + ("running",):
            raise core.ActionError("invalid_result", "Výsledek musí být jeden z: %s." % ", ".join(RESULTS + ("running",)), 400)
    except core.ActionError as e:
        return _json(e.to_dict(), e.status)
    rec: HistoryRecorder = request.app[HISTORY_KEY]
    return _json(query_history(rec.all_runs(), limit, offset, request.query.get("user", "").strip(),
                               request.query.get("team", "").strip(), result, rec.clock()))


@same_origin_get
async def get_stats(request):
    try:
        d_from = _parse_date(request.query.get("from", "").strip(), "from")
        d_to = _parse_date(request.query.get("to", "").strip(), "to")
    except core.ActionError as e:
        return _json(e.to_dict(), e.status)
    rec: HistoryRecorder = request.app[HISTORY_KEY]
    return _json(compute_stats(rec.all_runs(), d_from, d_to, rec.wear_limits()))


def setup_routes(app: web.Application) -> None:
    """Create the run recorder for the app's hub (store = `hub.history`, set by the launcher / fake
    server from --history / CARVERA_WEB_HISTORY_DIR; in-memory if unset) and add the GET endpoints.
    Call from server.create_app after the hub / jobs app keys are set."""
    from . import server  # lazy: server imports this module

    hub = app[server.HUB_KEY]
    jobs = app.get(server.JOBS_KEY)
    store = getattr(hub, "history", None)
    if not isinstance(store, HistoryStore):
        store = HistoryStore(None)
    library_path = getattr(getattr(jobs, "library", None), "path", None)
    rec = HistoryRecorder(store, hub, jobs=jobs, library_path=library_path)
    app[HISTORY_KEY] = rec
    hub.add_listener(rec.on_event)
    hub.add_state_listener(rec.on_state)

    async def _cleanup(_app):
        hub.remove_listener(rec.on_event)
        hub.remove_state_listener(rec.on_state)

    app.on_cleanup.append(_cleanup)
    app.router.add_get("/api/history", get_history)
    app.router.add_get("/api/stats", get_stats)
