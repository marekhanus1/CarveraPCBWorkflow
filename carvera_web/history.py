"""Machine run history ("Historie a statistika") and tool wear statistics.

A *run* is one job played on the machine, derived from the hub's job lifecycle events
(core.EventDetector: job_started / job_resumed / job_finished / job_aborted / job_connection_lost /
job_ended_unknown, tool_change*, alarm) plus the published snapshots (progress, pauses, file).

Run record (persisted, one JSON object per line in <dir>/history.jsonl; append-only – every change
of a run appends its full record again, the last line of an id wins; the file is compacted on load):
    id, job_id, job_name, file (base name), operator {name, email} | None (older records: {name, team}, the team is dropped when read),
    started_at / ended_at (ISO UTC), started_ts / ended_ts / updated_ts (epoch s), duration_s,
    result "completed" | "aborted" | "alarm" | "disconnected" (None while running),
    end_reason (event source, "unknown" for an end nobody saw),
    tools [{number, name, cut_length_mm, plunges, used}], tool_changes, pauses, pause_s,
    tool_wait_s (time in the state "Tool" = waiting for / doing a tool change, from snapshots), max_pct,
    connection_lost, resumed, est_time_s, boot,
    alarm_message (text of the machine alarm that ended the run, from the hub's `alarm` event / the
    snapshot's alarm_message; None otherwise), waiting_tool (tool number of a tool change that was
    cancelled by the end of the run = the machine was waiting for it; None otherwise).
Fields added later (alarm_message, waiting_tool, tool_wait_s, tools[].plunges / used) are missing in older records;
readers treat a missing value as None (used: unknown = counted as used).

Restart: a run still open in the file (the web/Controller stopped during a job) is continued when the
detector reports `job_resumed` (machine still playing that file), otherwise it is closed as
"disconnected" (end_reason "unknown", end = its last saved time) at the first connected idle snapshot
or the next job start.

Tool wear: when the run belongs to a hub job with a G-code file, per-tool cut lengths and plunge
counts come from `pcbcam.preview.gcode_stats()` (optional – without it runs are only counted).
Completed runs add everything. Aborted / alarm / disconnected runs are split by the program's tool
sections (`gcode_sections`: from one M6 to the next, in file lines): the progress reached
(progress_pct ~ share of the file's lines played) gives the last line reached; tools whose section
was passed completely add everything, the tool in whose section the run ended a part proportional to
the lines of its section(s) played, later tools nothing (`used: False` – they did not cut and are
not counted in the tool's runs). A program without M6 falls back to "everything × progress".
Drills: a drill does not cut sideways (cut_length 0), so its wear is the number of holes = plunges.
Tool kind comes from the library `type` ("drill"), else a tool with plunges and no cut length is a
drill. Drill wear % uses `wear_limit_holes` (raw library key, if the library ever gets one) or
otherwise `wear_limit_m` read as drilled depth: holes × |depth_mm| of the library entry.
`wear_limit_m` / `type` / `depth_mm` are read from the tool library entry (raw JSON keys, if present).

Endpoints (GET only, behind security.security_middleware like every route; same-origin only):
    GET /api/history?limit=50&offset=0&user=<name or e-mail>&result=&job_id=&from=YYYY-MM-DD&to=YYYY-MM-DD
        (from/to = local start date, the same rule as /api/stats; job_id = hub job id;
        result = one of RESULTS, "running", or "unfinished" = aborted + alarm + disconnected)
    GET /api/stats?from=YYYY-MM-DD&to=YYYY-MM-DD
        totals {runs, completed, aborted, alarm, disconnected, unfinished, machine_time_s, pause_s,
        tool_wait_s}, by_month, tools
Hub event `history_run_ended {run}` is published when a run ends (or its result changes later).
"""

from __future__ import annotations

import json
import logging
import os
import re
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
UNFINISHED = ("aborted", "alarm", "disconnected")  # HS-04: "Nedokončeno" = every end but completed
TOOL_STATE = "Tool"  # waiting for / doing a tool change (time -> tool_wait_s)
PAUSE_STATES = ("Pause", "Hold", "Paused", "Hold:0", "Hold:1")
HEARTBEAT_S = 300.0  # running run is re-saved this often (restart then knows roughly when it ended)
ALARM_UPGRADE_S = 5.0  # alarm event this long after an "aborted" end turns it into "alarm"
MAX_LIMIT = 500
ALARM_MESSAGE_MAX = 300
JOB_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")  # = jobs.JOB_ID_RE (not imported: jobs pulls in pcbcam)
_M6 = re.compile(r"(?<![\d.])M0*6(?![\d.])")  # = pcbcam.preview._M6
_T_WORD = re.compile(r"T\s*(\d+)")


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


def gcode_sections(path) -> tuple[list[tuple[int, int, int]], int]:
    """Tool sections of a G-code program: ([(tool, first_line, end_line), ...], total_lines).

    Lines are 0-based raw file lines (every line counts, like gcode_stats "lines"); a section starts
    at an M6 line (tool = the last T word seen) and ends before the next M6 / at the end of file.
    Lines before the first M6 belong to no section."""
    sections: list[list[int]] = []
    pending = None
    total = 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for i, raw in enumerate(f):
            total = i + 1
            code = re.sub(r"\([^)]*\)", " ", raw).split(";", 1)[0].upper()
            if not code.strip():
                continue
            m = _T_WORD.search(code)
            if m:
                pending = int(m.group(1))
            if _M6.search(code) and pending is not None:
                if sections:
                    sections[-1][2] = i
                sections.append([pending, i, total])
    if sections:
        sections[-1][2] = total
    return [tuple(s) for s in sections], total


def tool_fractions(sections, total_lines: int, pct: float | None) -> dict[int, float]:
    """{tool: share of its sections' lines played} for a run that reached `pct` % of the file."""
    reached = max(0.0, min(1.0, (pct or 0.0) / 100.0)) * total_lines
    done: dict[int, float] = {}
    size: dict[int, float] = {}
    for tool, a, b in sections:
        size[tool] = size.get(tool, 0.0) + (b - a)
        done[tool] = done.get(tool, 0.0) + max(0.0, min(reached - a, b - a))
    return {t: (done[t] / size[t] if size[t] > 0 else (1.0 if reached > 0 else 0.0)) for t in size}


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
        self._in_tool_since: float | None = None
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
            "pauses": 0, "pause_s": 0.0, "tool_wait_s": 0.0, "max_pct": None, "connection_lost": False, "resumed": 1 if resumed else 0,
            "est_time_s": None, "boot": getattr(self.hub, "boot", None),
            "alarm_message": None, "waiting_tool": None,
            "_alarm": False, "_lengths": None, "_plunges": None, "_sections": None, "_gcode_tools": None,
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
        run["tools"].append({"number": number, "name": name or "", "cut_length_mm": None, "plunges": None,
                             "used": None})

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
                run["operator"] = _operator(op)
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
            header, lengths, est, plunges, sections = None, None, None, None, None
            if gpath is not None:
                try:
                    sections = gcode_sections(gpath)
                except Exception:  # noqa: BLE001
                    sections = None
                try:
                    from .jobs import parse_gcode_tools

                    header = parse_gcode_tools(gpath)
                except Exception:  # noqa: BLE001
                    header = None
                fn = self._gcode_stats or _load_gcode_stats()
                if fn is not None:
                    try:
                        st = fn(str(gpath)) or {}
                        lengths, plunges = {}, {}
                        for t in st.get("tools") or []:
                            n = t.get("number")
                            if isinstance(n, int) and not isinstance(n, bool):
                                lengths[n] = (_num(t.get("cut_length_mm")) or 0.0, t.get("name") or "")
                                plunges[n] = int(_num(t.get("plunges")) or 0)
                        est = _num(st.get("est_time_s"))
                    except Exception:  # noqa: BLE001
                        log.exception("history: gcode_stats failed for %s", gpath)
                        lengths, plunges = None, None
            with self._lock:
                if job_id and not run.get("job_id"):
                    run["job_id"] = job_id
                if meta:
                    run["job_name"] = run.get("job_name") or meta.get("name")
                    if not run.get("operator"):
                        by = meta.get("uploaded_by")
                        if isinstance(by, dict) and by.get("name"):
                            run["operator"] = _operator(by)
                gtools = []
                for t in header or []:
                    gtools.append((t["number"], t.get("name") or ""))
                for n, (_mm, name) in sorted((lengths or {}).items()):
                    if n not in [g[0] for g in gtools]:
                        gtools.append((n, name))
                if gtools:
                    run["_gcode_tools"] = gtools
                    observed = {t["number"]: t.get("name") for t in run["tools"]}
                    run["tools"] = [{"number": n, "name": name or observed.get(n) or "", "cut_length_mm": None,
                                     "plunges": None, "used": None} for n, name in gtools]
                if sections is not None:
                    run["_sections"] = sections
                if lengths is not None:
                    run["_lengths"] = {n: mm for n, (mm, _name) in lengths.items()}
                    run["_plunges"] = plunges
                    run["est_time_s"] = est
                ended = bool(run.get("result"))
                if ended:
                    self._apply_wear(run)
                changed = bool(meta or gtools or lengths is not None or sections)
                if changed:
                    self._save(run)
            if ended and changed:
                self._publish_end(run)
        except Exception:  # noqa: BLE001 - never kill anything because of statistics
            log.exception("history: resolving run %s failed", run.get("id"))

    @staticmethod
    def _apply_wear(run: dict) -> None:
        """Per-tool usage of an ended run (see the module docstring, "Tool wear")."""
        lengths = run.get("_lengths")
        sections = run.get("_sections")
        if not lengths and not sections:
            return
        lengths = lengths or {}
        plunges = run.get("_plunges") or {}
        pct = _num(run.get("max_pct"))
        if run.get("result") == "completed":
            frac = None
            default = 1.0
        elif sections and sections[0]:
            frac = tool_fractions(sections[0], sections[1], pct)
            default = 0.0  # a tool without a section (header only) never got into the spindle
        else:
            frac = None
            default = max(0.0, min(1.0, (pct or 0.0) / 100.0))
        for t in run["tools"]:
            n = t["number"]
            f = frac.get(n, default) if frac is not None else default
            mm = lengths.get(n)
            t["cut_length_mm"] = round(mm * f, 1) if mm is not None else None
            pl = plunges.get(n)
            t["plunges"] = int(round(pl * f)) if pl is not None else None
            t["used"] = f > 0

    def _end(self, run: dict, result: str, reason: str, ts: float) -> None:
        """Lock held. Close `run` with `result`."""
        if self._in_pause_since is not None and run is self.current:
            run["pause_s"] = round(run["pause_s"] + max(0.0, ts - self._in_pause_since), 1)
            self._in_pause_since = None
        if self._in_tool_since is not None and run is self.current:
            run["tool_wait_s"] = round((_num(run.get("tool_wait_s")) or 0.0) + max(0.0, ts - self._in_tool_since), 1)
            self._in_tool_since = None
        run["result"] = result
        run["end_reason"] = reason
        if result == "completed":
            run["waiting_tool"] = None
        if result != "alarm":
            run["alarm_message"] = None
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
                     "job_connection_lost", "tool_change", "tool_change_done", "tool_change_cancelled",
                     "alarm"):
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
                self._in_tool_since = None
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
                    cur["waiting_tool"] = None
            elif t == "tool_change_done":
                if cur is not None:
                    cur["tool_changes"] = int(cur.get("tool_changes") or 0) + 1
                    cur["waiting_tool"] = None
                    self._save(cur)
            elif t == "tool_change_cancelled":
                # Stop / E-stop / disconnect while the machine waited for the change: the run ends
                # (or continues after a reconnect – then the next change / completion clears it)
                tool = ev.get("tool")
                if cur is not None and isinstance(tool, int) and not isinstance(tool, bool) and tool >= 0:
                    cur["waiting_tool"] = tool
            elif t == "alarm":
                msg = str(ev.get("message") or "").strip()[:ALARM_MESSAGE_MAX] or None
                if cur is not None:
                    cur["_alarm"] = True
                    if msg:
                        cur["alarm_message"] = msg
                else:
                    le = self._last_ended
                    if le is not None and ts - (le.get("ended_ts") or 0) <= ALARM_UPGRADE_S:
                        changed = False
                        if le.get("result") == "aborted":
                            le["result"] = "alarm"
                            self._apply_wear(le)
                            changed = True
                        if le.get("result") == "alarm" and msg and not le.get("alarm_message"):
                            le["alarm_message"] = msg
                            changed = True
                        if changed:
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
            amsg = str(snap.get("alarm_message") or "").strip()[:ALARM_MESSAGE_MAX]
            if connected and snap.get("state") == "Alarm" and amsg:
                le = self._last_ended
                if cur is not None and cur.get("_alarm") and not cur.get("alarm_message"):
                    cur["alarm_message"] = amsg
                elif (cur is None and le is not None and le.get("result") == "alarm" and not le.get("alarm_message")
                      and now - (le.get("ended_ts") or 0) <= ALARM_UPGRADE_S):
                    le["alarm_message"] = amsg
                    self._save(le)
                    ended.append(le)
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
                # HS-04: time spent in the tool-change state is not machining either
                if state == TOOL_STATE:
                    if self._in_tool_since is None:
                        self._in_tool_since = now
                elif self._in_tool_since is not None:
                    cur["tool_wait_s"] = round((_num(cur.get("tool_wait_s")) or 0.0) + max(0.0, now - self._in_tool_since), 1)
                    self._in_tool_since = None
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
        """{tool number: {"name", "type", "depth_mm", "wear_limit_m", "wear_limit_holes"}} from the raw
        tool library JSON (missing / invalid key -> None)."""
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
            lim_h = _num(t.get("wear_limit_holes"))
            ttype = t.get("type")
            out[n] = {"name": t.get("name") or "", "type": ttype if isinstance(ttype, str) and ttype else None,
                      "depth_mm": _num(t.get("depth_mm")),
                      "wear_limit_m": lim if lim and lim > 0 else None,
                      "wear_limit_holes": int(lim_h) if lim_h and lim_h > 0 else None}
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
        "operator": _operator(op),
        "started_at": run.get("started_at"), "ended_at": run.get("ended_at"), "duration_s": dur, "result": result,
        "end_reason": run.get("end_reason"),
        "tools": [{"number": t.get("number"), "name": t.get("name") or "", "cut_length_mm": t.get("cut_length_mm"),
                   "plunges": t.get("plunges"), "used": t.get("used")}
                  for t in run.get("tools") or []],
        "tool_changes": int(run.get("tool_changes") or 0), "pauses": int(run.get("pauses") or 0),
        "pause_s": run.get("pause_s") or 0.0, "tool_wait_s": run.get("tool_wait_s") or 0.0, "progress_pct": run.get("max_pct"),
        "connection_lost": bool(run.get("connection_lost")), "est_time_s": run.get("est_time_s"),
        "alarm_message": run.get("alarm_message") or None, "waiting_tool": run.get("waiting_tool"),
    }


def _operator(op) -> dict | None:
    """{"name", "email"} of a run's operator (email None when unknown) or None."""
    if not isinstance(op, dict) or not op.get("name"):
        return None
    email = op.get("email")
    return {"name": op["name"], "email": email if isinstance(email, str) and email else None}


def _fold(s) -> str:
    return str(s or "").strip().casefold()


def _in_period(run: dict, date_from: date | None, date_to: date | None) -> bool:
    """Local start date within [date_from, date_to] (None = open end); the same rule for the list and
    the statistics."""
    if date_from is None and date_to is None:
        return True
    if not run.get("started_ts"):
        return False
    d = datetime.fromtimestamp(run["started_ts"]).date()
    return not ((date_from and d < date_from) or (date_to and d > date_to))


def query_history(runs: list[dict], limit: int = 50, offset: int = 0, user: str = "",
                  result: str = "", now: float | None = None, job_id: str = "",
                  date_from: date | None = None, date_to: date | None = None) -> dict:
    items = sorted(runs, key=lambda r: r.get("started_ts") or 0, reverse=True)
    if date_from is not None or date_to is not None:
        items = [r for r in items if _in_period(r, date_from, date_to)]
    if job_id:
        items = [r for r in items if r.get("job_id") == job_id]
    if user:
        items = [r for r in items if isinstance(r.get("operator"), dict)  # name or e-mail of the operator
                 and _fold(user) in (_fold(r["operator"].get("name")), _fold(r["operator"].get("email")))]
    if result == "unfinished":
        items = [r for r in items if r.get("result") in UNFINISHED]
    elif result:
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

    Deliberately no per-user breakdown (privacy); per-run operator is in /api/history."""
    limits = limits or {}
    totals = {"runs": 0, "completed": 0, "aborted": 0, "alarm": 0, "disconnected": 0, "unfinished": 0,
              "machine_time_s": 0.0, "pause_s": 0.0, "tool_wait_s": 0.0}
    months: dict[str, dict] = {}
    tools: dict[int, dict] = {}
    for r in runs:
        if r.get("result") not in RESULTS or not r.get("started_ts"):
            continue
        if not _in_period(r, date_from, date_to):
            continue
        local = datetime.fromtimestamp(r["started_ts"])
        dur = _num(r.get("duration_s")) or 0.0
        totals["runs"] += 1
        totals[r["result"]] += 1
        if r["result"] in UNFINISHED:
            totals["unfinished"] += 1
        totals["machine_time_s"] += dur
        # pauses / tool changes are part of the machine time (HS-04: shown as "z toho …"), never more than it
        idle = (_num(r.get("pause_s")) or 0.0) + (_num(r.get("tool_wait_s")) or 0.0)
        if idle > dur > 0:
            k = dur / idle
            totals["pause_s"] += (_num(r.get("pause_s")) or 0.0) * k
            totals["tool_wait_s"] += (_num(r.get("tool_wait_s")) or 0.0) * k
        elif dur > 0:
            totals["pause_s"] += _num(r.get("pause_s")) or 0.0
            totals["tool_wait_s"] += _num(r.get("tool_wait_s")) or 0.0
        mkey = local.strftime("%Y-%m")
        m = months.setdefault(mkey, {"month": mkey, "runs": 0, "machine_time_s": 0.0})
        m["runs"] += 1
        m["machine_time_s"] += dur
        for t in r.get("tools") or []:
            n = t.get("number")
            if isinstance(n, bool) or not isinstance(n, int):
                continue
            agg = tools.setdefault(n, {"number": n, "name": "", "runs": 0, "cut_length_mm": 0.0, "holes": 0})
            if t.get("used") is not False:  # missing (older record) / None = unknown -> counted
                agg["runs"] += 1
            agg["name"] = t.get("name") or agg["name"]
            agg["cut_length_mm"] += _num(t.get("cut_length_mm")) or 0.0
            agg["holes"] += int(_num(t.get("plunges")) or 0)

    def _r(d):
        for k in ("machine_time_s", "pause_s", "tool_wait_s"):
            if k in d:
                d[k] = round(d[k], 1)
        return d

    tool_list = []
    for n in sorted(tools):
        agg = tools[n]
        lib = limits.get(n) or {}
        lim = lib.get("wear_limit_m")
        lim_holes = lib.get("wear_limit_holes")
        cut_m = round(agg["cut_length_mm"] / 1000.0, 3)
        holes = agg["holes"]
        ttype = lib.get("type")
        drill = ttype == "drill" if ttype else (holes > 0 and agg["cut_length_mm"] <= 0)
        depth = lib.get("depth_mm")
        drilled_m = round(holes * abs(depth) / 1000.0, 3) if drill and depth else None
        if not drill:
            pct = round(cut_m / lim * 100.0, 1) if lim else None
        elif lim_holes:
            pct = round(holes / lim_holes * 100.0, 1)
        elif lim and drilled_m is not None:
            pct = round(drilled_m / lim * 100.0, 1)
        else:
            pct = None
        tool_list.append({"number": n, "name": agg["name"] or lib.get("name") or "T%d" % n,
                          "type": ttype, "runs": agg["runs"], "cut_length_m": cut_m, "holes": holes,
                          "wear_unit": "holes" if drill else "m", "drilled_m": drilled_m,
                          "wear_limit_m": lim, "wear_limit_holes": lim_holes, "wear_pct": pct})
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
        if result and result not in RESULTS + ("running", "unfinished"):
            raise core.ActionError("invalid_result", "Výsledek musí být jeden z: %s."
                                   % ", ".join(RESULTS + ("running", "unfinished")), 400)
        job_id = request.query.get("job_id", "").strip()
        if job_id and not JOB_ID_RE.match(job_id):
            raise core.ActionError("invalid_job_id", "Neplatné id jobu.", 400)
        d_from = _parse_date(request.query.get("from", "").strip(), "from")
        d_to = _parse_date(request.query.get("to", "").strip(), "to")
    except core.ActionError as e:
        return _json(e.to_dict(), e.status)
    rec: HistoryRecorder = request.app[HISTORY_KEY]
    return _json(query_history(rec.all_runs(), limit, offset, request.query.get("user", "").strip(),
                               result, rec.clock(), job_id=job_id,
                               date_from=d_from, date_to=d_to))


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
