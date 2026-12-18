"""Evidence of copper-clad stock pieces (cuprextit) reused over several jobs.

One JSON file (default `<jobs root>/stocks.json`, so the fake server with its own --jobs never touches
production), written atomically. The geometry (used areas, free share) is pcbcam.stock; this module only
stores records and applies the end of a machine run to them.

Record:
    id ("RRRRMMDD-HHMMSS-xxxx"), name, w, h, t [mm], status "active" | "retired", created_at (ISO UTC),
    created_by {name, email} | None (older records: {name, team}, the team is dropped when read), origin {job_id, program_rev} | None (created by the first run of a job
    set to "Nový cuprextit"), retired_at, area_seq, dismissed {area key: run id} (areas the user removed –
    a later publish of the same run does not bring them back),
    areas [{id ("a1"…), key ("<job_id>:<program_rev>:<n>"), x0, y0, x1, y1, kind "board"|"pins", label,
            job_id, job_name, program_rev, run_id, result, status "used"|"maybe", at (ISO UTC), by {name, email} | None}]

When is an area used: a job whose SD upload carries a stock plan (jobs.JobStore.stage_for_sd) ends on the
machine (history `history_run_ended`): completed -> "used"; stopped / alarm / disconnected -> "maybe"
(the user decides: confirm = "used", remove). A later completed run of the same program upgrades a
"maybe" area; nothing ever downgrades "used".
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import core

try:  # sibling package (repo root on sys.path via carvera_web.jobs)
    from pcbcam.stock import DEFAULT_STOCK_SIZE, area_rect, free_fraction
except ImportError:  # pragma: no cover - jobs.py puts the repo root on sys.path first
    from . import jobs as _jobs  # noqa: F401
    from pcbcam.stock import DEFAULT_STOCK_SIZE, area_rect, free_fraction

log = logging.getLogger("carvera_web.stocks")

STOCKS_FILE = "stocks.json"
STOCK_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")
AREA_ID_RE = re.compile(r"^a\d{1,6}$")
STATUSES = ("active", "retired")
AREA_STATUSES = ("used", "maybe")
RUN_RESULTS = ("completed", "aborted", "alarm", "disconnected")
MAX_STOCKS = 200
MAX_AREAS = 500
MAX_NAME = 60
MIN_MM, MAX_MM = 1.0, 1000.0


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cz(v: float) -> str:
    return ("%g" % round(float(v), 2)).replace(".", ",")


def clean_name(name, fallback: str = "") -> str:
    if name is None:
        return fallback
    if not isinstance(name, str):
        raise core.ActionError("invalid_name", "Název cuprextitu musí být text.", 400)
    s = " ".join("".join(ch for ch in name if ch.isprintable()).split())[:MAX_NAME]
    return s or fallback


def size_value(v, label: str, lo: float = MIN_MM, hi: float = MAX_MM) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= float(v) <= hi:
        raise core.ActionError("invalid_stock", "%s: zadej číslo %s až %s mm." % (label, _cz(lo), _cz(hi)), 400)
    return round(float(v), 3)



def user_or_none(user) -> dict | None:
    """{"name", "email"} (email None when unknown) or None, like jobs._user_or_none; a `team` key of older
    records is dropped."""
    if isinstance(user, dict) and isinstance(user.get("name"), str) and user["name"]:
        email = user.get("email")
        return {"name": user["name"], "email": email if isinstance(email, str) and email else None}
    return None

class StockStore:
    """Records of stock pieces in one JSON file; every method is thread-safe (one lock)."""

    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ storage
    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            log.warning("stocks: %s is unreadable – starting with an empty list", self.path)
            return []
        items = data.get("stocks") if isinstance(data, dict) else None
        out = []
        for s in items if isinstance(items, list) else []:
            try:
                out.append(self._valid(s))
            except (KeyError, TypeError, ValueError, core.ActionError):
                log.warning("stocks: dropping an invalid record %r", (s or {}).get("id") if isinstance(s, dict) else s)
        return out

    @staticmethod
    def _valid(s: dict) -> dict:
        if not isinstance(s, dict) or not isinstance(s.get("id"), str) or not STOCK_ID_RE.match(s["id"]):
            raise ValueError("id")
        s["name"] = clean_name(s.get("name"), "Cuprextit")
        for k in ("w", "h"):
            s[k] = size_value(s.get(k), k)
        s["t"] = size_value(s.get("t", DEFAULT_STOCK_SIZE["t"]), "t", 0.1, 20)
        if s.get("status") not in STATUSES:
            s["status"] = "active"
        areas = []
        for a in s.get("areas") or []:
            if not isinstance(a, dict) or not isinstance(a.get("id"), str) or not AREA_ID_RE.match(a["id"]):
                continue
            area_rect(a)  # raises on bad numbers
            if a.get("status") not in AREA_STATUSES:
                a["status"] = "maybe"
            a["by"] = user_or_none(a.get("by"))
            areas.append(a)
        s["areas"] = areas
        s["area_seq"] = max([int(s.get("area_seq") or 0)] + [int(a["id"][1:]) for a in areas])
        s["dismissed"] = s.get("dismissed") if isinstance(s.get("dismissed"), dict) else {}
        s.setdefault("origin", None)
        s["created_by"] = user_or_none(s.get("created_by"))
        s.setdefault("created_at", None)
        s.setdefault("retired_at", None)
        return s

    def _save(self, items: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".stocks-", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "stocks": items}, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    @staticmethod
    def _find(items: list[dict], stock_id) -> dict:
        if not isinstance(stock_id, str) or not STOCK_ID_RE.match(stock_id):
            raise core.ActionError("invalid_stock_id", "Neplatné id cuprextitu.", 400)
        for s in items:
            if s["id"] == stock_id:
                return s
        raise core.ActionError("stock_not_found", "Cuprextit v evidenci není (možná ho někdo smazal).", 404)

    @staticmethod
    def _new_id(items) -> str:
        taken = {s["id"] for s in items}
        while True:
            sid = datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
            if sid not in taken:
                return sid

    @staticmethod
    def _auto_name(items) -> str:
        n = 1
        names = {s["name"] for s in items}
        while "Cuprextit %d" % n in names:
            n += 1
        return "Cuprextit %d" % n

    def _prune(self, items: list[dict]) -> list[dict]:
        """Keep at most MAX_STOCKS records: the oldest retired ones go first."""
        if len(items) <= MAX_STOCKS:
            return items
        retired = sorted((s for s in items if s["status"] == "retired"), key=lambda s: s.get("retired_at") or "")
        drop = {s["id"] for s in retired[:len(items) - MAX_STOCKS]}
        return [s for s in items if s["id"] not in drop]

    # ------------------------------------------------------------------ public shape
    @staticmethod
    def public(s: dict) -> dict:
        areas = [{k: a.get(k) for k in ("id", "x0", "y0", "x1", "y1", "kind", "label", "job_id", "job_name",
                                         "status", "at", "result", "by")} for a in s["areas"]]
        free = free_fraction({"w": s["w"], "h": s["h"]}, s["areas"])
        return {"id": s["id"], "name": s["name"], "w": s["w"], "h": s["h"], "t": s["t"], "status": s["status"],
                "created_at": s.get("created_at"), "created_by": s.get("created_by"), "retired_at": s.get("retired_at"),
                "origin": s.get("origin"), "areas": areas, "free_pct": round(free * 100, 1),
                "maybe": sum(1 for a in s["areas"] if a["status"] == "maybe"),
                "jobs": len({a.get("job_id") for a in s["areas"] if a.get("job_id")})}

    def list(self) -> list[dict]:
        """Active first (newest first), then retired (newest first)."""
        with self._lock:
            items = self._load()
        items.sort(key=lambda s: s.get("created_at") or "", reverse=True)
        items.sort(key=lambda s: s["status"] != "active")  # stable: newest first within each group
        return [self.public(s) for s in items]

    def get(self, stock_id) -> dict:
        with self._lock:
            return self.public(self._find(self._load(), stock_id))

    def raw(self, stock_id) -> dict | None:
        """The stored record (a copy) or None – for the job store (obstacles)."""
        with self._lock:
            try:
                return json.loads(json.dumps(self._find(self._load(), stock_id)))
            except core.ActionError:
                return None

    @staticmethod
    def default_size() -> dict:
        return dict(DEFAULT_STOCK_SIZE)

    # ------------------------------------------------------------------ changes by the user
    def create(self, body: dict, user: dict | None = None) -> dict:
        if not isinstance(body, dict) or set(body) - {"name", "w", "h", "t"}:
            raise core.ActionError("invalid_stock", "Cuprextit: name, w, h, t.", 400)
        w = size_value(body.get("w", DEFAULT_STOCK_SIZE["w"]), "Šířka cuprextitu")
        h = size_value(body.get("h", DEFAULT_STOCK_SIZE["h"]), "Výška cuprextitu")
        t = size_value(body.get("t", DEFAULT_STOCK_SIZE["t"]), "Tloušťka cuprextitu", 0.1, 20)
        with self._lock:
            items = self._load()
            rec = self._record(items, clean_name(body.get("name")) or self._auto_name(items), w, h, t, user)
            items.append(rec)
            self._save(self._prune(items))
            return self.public(rec)

    def _record(self, items, name, w, h, t, user, origin=None) -> dict:
        return {"id": self._new_id(items), "name": name, "w": w, "h": h, "t": t, "status": "active",
                "created_at": now_iso(), "created_by": user_or_none(user), "origin": origin, "retired_at": None,
                "area_seq": 0, "dismissed": {}, "areas": []}

    def update(self, stock_id, body: dict) -> dict:
        """{"name"?, "status"?: "active"|"retired"} – retiring = "vzal jsem nový cuprextit"."""
        if not isinstance(body, dict) or not body or set(body) - {"name", "status"}:
            raise core.ActionError("invalid_stock", "Změna cuprextitu: name, status.", 400)
        if "status" in body and body["status"] not in STATUSES:
            raise core.ActionError("invalid_status", "Stav cuprextitu: active nebo retired.", 400)
        with self._lock:
            items = self._load()
            s = self._find(items, stock_id)
            if "name" in body:
                s["name"] = clean_name(body["name"], s["name"])
            if "status" in body and body["status"] != s["status"]:
                s["status"] = body["status"]
                s["retired_at"] = now_iso() if s["status"] == "retired" else None
            self._save(items)
            return self.public(s)

    def delete(self, stock_id) -> None:
        with self._lock:
            items = self._load()
            s = self._find(items, stock_id)
            self._save([x for x in items if x is not s])

    def set_area(self, stock_id, area_id, status) -> dict:
        """Confirm a "maybe" area ("used") or mark it back as uncertain ("maybe")."""
        if status not in AREA_STATUSES:
            raise core.ActionError("invalid_status", "Stav oblasti: used nebo maybe.", 400)
        with self._lock:
            items = self._load()
            s = self._find(items, stock_id)
            a = self._area(s, area_id)
            a["status"] = status
            self._save(items)
            return self.public(s)

    def remove_area(self, stock_id, area_id) -> dict:
        """The area is free after all (the job did not cut there) – remove it."""
        with self._lock:
            items = self._load()
            s = self._find(items, stock_id)
            a = self._area(s, area_id)
            s["areas"] = [x for x in s["areas"] if x is not a]
            if a.get("key"):
                s["dismissed"][a["key"]] = a.get("run_id")
                if len(s["dismissed"]) > 1000:
                    s["dismissed"] = dict(list(s["dismissed"].items())[-500:])
            self._save(items)
            return self.public(s)

    @staticmethod
    def _area(s: dict, area_id) -> dict:
        if not isinstance(area_id, str) or not AREA_ID_RE.match(area_id):
            raise core.ActionError("invalid_area_id", "Neplatné id oblasti.", 400)
        for a in s["areas"]:
            if a["id"] == area_id:
                return a
        raise core.ActionError("area_not_found", "Oblast na cuprextitu není (možná ji už někdo odebral).", 404)

    # ------------------------------------------------------------------ machine runs
    def record_run(self, plan: dict, *, job_id: str, job_name: str | None, program_rev, run_id: str | None,
                   result: str, by: dict | None = None) -> dict | None:
        """Apply the end of a machine run of a job with a stock plan
        ({"mode": "used"|"new", "stock_id"?, "stock": {"w", "h"[, "t"]}, "areas": [pcbcam.stock areas]}).
        Returns the public record or None (nothing to do / the stock is gone)."""
        if result not in RUN_RESULTS or not isinstance(plan, dict) or plan.get("mode") not in ("used", "new"):
            return None
        areas = plan.get("areas") if isinstance(plan.get("areas"), list) else []
        status = "used" if result == "completed" else "maybe"
        rev = round(float(program_rev), 3) if isinstance(program_rev, (int, float)) else None
        with self._lock:
            items = self._load()
            if plan["mode"] == "used":
                try:
                    s = self._find(items, plan.get("stock_id"))
                except core.ActionError:
                    log.warning("stocks: run %s of job %s – stock %r no longer exists", run_id, job_id, plan.get("stock_id"))
                    return None
            else:
                origin = {"job_id": job_id, "program_rev": rev}
                s = next((x for x in items if x.get("origin") == origin), None)
                if s is None:
                    st = plan.get("stock") or {}
                    try:
                        w = size_value(st.get("w"), "w")
                        h = size_value(st.get("h"), "h")
                    except core.ActionError:
                        log.warning("stocks: run %s of job %s – new stock without a valid size", run_id, job_id)
                        return None
                    t = st.get("t") if isinstance(st.get("t"), (int, float)) and 0.1 <= st.get("t") <= 20 \
                        else DEFAULT_STOCK_SIZE["t"]
                    s = self._record(items, self._auto_name(items), w, h, float(t), by, origin=origin)
                    items.append(s)
            changed = False
            for n, a in enumerate(areas):
                try:
                    r = area_rect(a)
                except (KeyError, TypeError, ValueError):
                    continue
                key = "%s:%s:%d" % (job_id, rev, n)
                if key in s["dismissed"] and s["dismissed"][key] == run_id:
                    continue
                ex = next((x for x in s["areas"] if x.get("key") == key), None)
                if ex is not None:
                    if status == "used" and ex["status"] != "used":
                        ex.update(status="used", result=result, run_id=run_id, at=now_iso())
                        changed = True
                    elif ex.get("run_id") == run_id and ex.get("result") != result and ex["status"] == "maybe":
                        ex["result"] = result  # aborted -> alarm of the same run
                        changed = True
                    continue
                if len(s["areas"]) >= MAX_AREAS:
                    log.warning("stocks: %s has %d areas – not adding more", s["id"], MAX_AREAS)
                    break
                s["dismissed"].pop(key, None)
                s["area_seq"] = int(s.get("area_seq") or 0) + 1
                s["areas"].append({
                    "id": "a%d" % s["area_seq"], "key": key, "x0": round(r[0], 3), "y0": round(r[1], 3),
                    "x1": round(r[2], 3), "y1": round(r[3], 3), "kind": a.get("kind") if a.get("kind") in ("board", "pins") else "board",
                    "label": clean_name(a.get("label"), "deska"), "job_id": job_id, "job_name": job_name,
                    "program_rev": rev, "run_id": run_id, "result": result, "status": status, "at": now_iso(),
                    "by": user_or_none(by)})
                changed = True
            if changed or plan["mode"] == "new":
                self._save(self._prune(items))
            return self.public(s)
