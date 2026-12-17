"""Projects/jobs hub: job directories, PCB generation via the repo's `pcbcam` library,
plain G-code jobs, tool library access. No Kivy, no Controller.

Layout of one job (`<jobs_root>/<job_id>/`):
    meta.json       name, created, type (pcb|gcode), status, inputs, selection, result, uploads
    input/          uploaded inputs (front.gbr, outline.gbr, drill.drl, or the G-code file)
    out/            pcbcam job directory (merged.nc, tools.json, *.svg, pcb2gcode.cfg, job.json)
    sd/             (legacy only) full copies of sent files; new sends keep just name/size/sha256 in meta

The file actually handed to the Controller lives OUTSIDE the job dir, in `<jobs_root>/.staging/`:
the Controller's upload thread re-reads it by path after the transfer, so it must survive a job
delete. A staged file is removed when the Controller confirms the upload (or reports it finished
without confirmation while idle); leftovers older than STAGING_MAX_AGE are swept.

Thread safety: every public JobStore method holds one RLock while touching meta.json; slow I/O
(copies, hashing, rmtree, parsing, ZIP) runs outside it, in worker threads (the server uses
run_in_executor). PCB generation runs outside the lock in a worker thread (status "generating").
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

from . import core

# `pcbcam` is a sibling package in the repository root (CarveraPCBWorkflow/pcbcam). When the
# add-on is started as `python -m carvera_web.launcher` from the repo root it is importable
# anyway; this makes it work from any working directory too.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import pcbcam  # noqa: E402
from pcbcam import (  # noqa: E402
    Pcb2GcodeError,
    PcbCamError,
    ToolLibrary,
    ToolLibraryError,
    format_diameter,
    generate_job,
    parse_drill_sizes,
)
from pcbcam.tool_library import ROLES  # noqa: E402

log = logging.getLogger("carvera_web.jobs")

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_JOBS_DIR = os.path.join(HERE, "jobs")
DEFAULT_LIBRARY_PATH = str(pcbcam.DEFAULT_LIBRARY_PATH)

JOB_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
SVG_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.svg$")
JOB_TYPES = ("pcb", "gcode")
PCB_INPUTS = ("front", "outline", "drill")
OPTION_KEYS = tuple(pcbcam.DEFAULT_OPTIONS)
WEB_DEFAULT_OPTIONS = {"m118_tool_messages": True, "auto_ext_out": False}
MAX_LOG_CHARS = 20000
STAGING_DIR = ".staging"
STAGING_MAX_AGE = 6 * 3600  # s; a staged file older than this cannot still be in an upload
LAST_UPLOAD_FILE = "last_upload.json"  # <jobs_root>/last_upload.json: who sent the last file to the SD card


def new_job_id(now: datetime | None = None) -> str:
    now = now or datetime.now()
    return now.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)


def check_job_id(job_id: str) -> str:
    if not isinstance(job_id, str) or not JOB_ID_RE.match(job_id):
        raise core.ActionError("invalid_job_id", "Neplatné ID jobu.", 400)
    return job_id


def _atomic_write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# --------------------------------------------------------------------- G-code header tools
# No backtracking-prone regexes here: the header comes from an uploaded file and is parsed on a
# worker thread, but a pathological line must still never take more than linear time.
_FC_PREFIX = "@FC|TOOL|"
_MKR_PREFIX = ";@MKR|TOOL|"
_FUSION_RE = re.compile(r"^\(\s*T(\d+)\s+D=([\d.]+)(.*)\)$", re.I)  # applied to rstripped, length-capped lines
MAX_HEADER_LINE = 1000  # chars; longer lines are skipped (a CAM header line is short)
MAX_HEADER_BYTES = 512 * 1024  # never read more than this from the file start


def _kv(payload: str) -> dict:
    out = {}
    for part in payload.split("|"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip().lower()] = v.strip()
    return out


def _fc_payload(s: str) -> str | None:
    """`(@FC|TOOL|k=v|…)` or `;@FC|TOOL|k=v|…` -> 'k=v|…' (one trailing ')' removed)."""
    if not s or s[0] not in ";(":
        return None
    body = s[1:].lstrip()
    if not body.startswith(_FC_PREFIX):
        return None
    body = body[len(_FC_PREFIX):].rstrip()
    return body[:-1] if body.endswith(")") else body


def _header_lines(path, max_lines: int):
    """First `max_lines` lines (decoded), skipping over-long lines, reading at most MAX_HEADER_BYTES."""
    total = 0
    with open(path, "rb") as f:
        for _ in range(max_lines):
            raw = f.readline(MAX_HEADER_LINE + 1)
            if not raw:
                return
            total += len(raw)
            if len(raw) > MAX_HEADER_LINE and not raw.endswith(b"\n"):
                while total <= MAX_HEADER_BYTES:  # skip the rest of the over-long line
                    chunk = f.readline(64 * 1024)
                    total += len(chunk)
                    if not chunk or chunk.endswith(b"\n"):
                        break
            else:
                yield raw.decode("utf-8", "replace")
            if total > MAX_HEADER_BYTES:
                return


def parse_gcode_tools(path, max_lines: int = 400) -> list[dict]:
    """Tool table from a CAM header: FreeCAD Makera `(@FC|TOOL|…)`, Makera Studio `;@MKR|TOOL|…`
    or Fusion 360 style `(T1 D=6. CR=0. - ZMIN=-3. - flat end mill)`. Only the first lines are read."""
    tools: dict[int, dict] = {}
    for line in _header_lines(path, max_lines):
        s = line.strip()
        payload = _fc_payload(s)
        if payload is None and s.startswith(_MKR_PREFIX):
            payload = s[len(_MKR_PREFIX):]
        if payload is not None:
            kv = _kv(payload)
            try:
                n = int(float(kv.get("number", "")))
            except (ValueError, OverflowError):
                continue
            tools.setdefault(n, {"number": n, "name": kv.get("name", ""), "type": kv.get("type", ""),
                                 "diameter": _float(kv.get("diameter"))})
            continue
        m = _FUSION_RE.match(s)
        if m:
            n = int(m.group(1))
            desc = m.group(3).split(" - ")[-1].strip(" -") if " - " in m.group(3) else ""
            tools.setdefault(n, {"number": n, "name": desc, "type": "", "diameter": _float(m.group(2))})
    return [tools[n] for n in sorted(tools)]


def _float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------- tool library service
class LibraryService:
    """Thread-safe access to the shared tool_library.json (also used by the PyQt GUI).
    Every call re-reads the file so edits made in the GUI are picked up."""

    def __init__(self, path: str = DEFAULT_LIBRARY_PATH):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _load(self) -> ToolLibrary:
        return ToolLibrary.load(self.path, create=True)

    def load(self) -> ToolLibrary:
        with self._lock:
            return self._load()

    def as_dict(self) -> dict:
        lib = self.load()
        return {
            "path": str(self.path),
            "tools": [t.to_dict() for t in lib.tools],
            "defaults": dict(lib.defaults),
            "roles": {r: list(types) for r, types in ROLES.items()},
            "types": list(pcbcam.tool_library.TOOL_TYPES),
        }

    def _mutate(self, fn):
        with self._lock:
            try:
                lib = self._load()
                fn(lib)
                lib.save()  # ToolLibrary.validate(): ids, numbers, names, roles …
            except core.ActionError:
                raise
            except ToolLibraryError as e:
                raise core.ActionError("invalid_tool", str(e), 400) from None
            except (TypeError, ValueError, KeyError) as e:
                raise core.ActionError("invalid_tool", str(e), 400) from None
        return self.as_dict()

    def add(self, data: dict) -> dict:
        return self._mutate(lambda lib: lib.add(_clean_tool(data)))

    def update(self, tool_id: str, data: dict) -> dict:
        data = _clean_tool(data)
        if "id" in data and data["id"] != tool_id:
            raise core.ActionError("invalid_tool", "ID nástroje nelze změnit (smaž a přidej nový).", 400)
        data.pop("id", None)
        # explicit None / "" clears an optional field
        return self._mutate(lambda lib: lib.update(tool_id, **data))

    def remove(self, tool_id: str) -> dict:
        return self._mutate(lambda lib: lib.remove(tool_id))

    def set_defaults(self, defaults: dict) -> dict:
        if not isinstance(defaults, dict):
            raise core.ActionError("invalid_defaults", "Výchozí nástroje: {role: id}.", 400)

        def apply(lib):
            for role, tool_id in defaults.items():
                if tool_id is not None and not isinstance(tool_id, str):
                    raise ToolLibraryError("ID nástroje musí být text.")
                lib.set_default(role, tool_id or None)

        return self._mutate(apply)


_NUMERIC_FIELDS = ("diameter_mm", "spindle_rpm", "feed_mm_min", "plunge_mm_min", "stepdown_mm", "depth_mm",
                   "angle_deg")


def _tool_fields() -> tuple:
    """Fields the pcbcam Tool knows (incl. `number`, the persistent 1–99 tool number)."""
    import dataclasses

    names = tuple(f.name for f in dataclasses.fields(pcbcam.Tool))
    return names if "number" in names else names + ("number",)


def _clean_tool(data) -> dict:
    if not isinstance(data, dict):
        raise core.ActionError("invalid_tool", "Nástroj musí být JSON objekt.", 400)
    unknown = set(data) - set(_tool_fields())
    if unknown:
        raise core.ActionError("invalid_tool", "Neznámá pole: %s" % ", ".join(sorted(unknown)), 400)
    out = {}
    for k, v in data.items():
        if v == "" and k not in ("name", "id", "type"):
            v = None
        if k in _NUMERIC_FIELDS and isinstance(v, str):
            try:
                v = float(v.replace(",", "."))
            except ValueError:
                raise core.ActionError("invalid_tool", "Pole %s musí být číslo." % k, 400) from None
        if k == "number" and isinstance(v, str):
            try:
                v = int(v.strip())
            except ValueError:
                raise core.ActionError("invalid_tool", "Číslo nástroje musí být celé číslo 1–99.", 400) from None
        if k == "number" and isinstance(v, float) and v.is_integer():
            v = int(v)
        if k == "number" and v is not None and (isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 99):
            raise core.ActionError("invalid_tool", "Číslo nástroje musí být celé číslo 1–99.", 400)
        if k == "notes" and v is None:
            v = ""
        out[k] = v
    return out


# --------------------------------------------------------------------- job store
class _Corrupt(core.ActionError):
    def __init__(self, message="meta.json jobu chybí nebo je poškozený."):
        super().__init__("job_corrupt", message, 500)


def _validate_meta(meta, job_id: str) -> dict:
    """Raise _Corrupt unless `meta` has the shape the store relies on; fill optional keys."""
    if not isinstance(meta, dict):
        raise _Corrupt()
    if meta.get("id") != job_id:
        raise _Corrupt("meta.json patří jinému jobu (id %r)." % (meta.get("id"),))
    if not isinstance(meta.get("name"), str) or meta.get("type") not in JOB_TYPES \
            or not isinstance(meta.get("status"), str):
        raise _Corrupt("meta.json jobu nemá platné pole name / type / status.")
    inputs = meta.get("inputs")
    if not isinstance(inputs, dict) or not all(
            isinstance(v, dict) and isinstance(v.get("file"), str) and v["file"]
            and "/" not in v["file"] and not v["file"].startswith(".") for v in inputs.values()):
        raise _Corrupt("meta.json jobu má neplatné vstupy.")
    uploads = meta.setdefault("uploads", [])
    if not isinstance(uploads, list) or not all(isinstance(u, dict) for u in uploads):
        raise _Corrupt("meta.json jobu má neplatnou historii odeslání.")
    for k in ("selection", "result", "error"):
        if meta.get(k) is not None and not isinstance(meta[k], dict):
            raise _Corrupt("meta.json jobu má neplatné pole %s." % k)
        meta.setdefault(k, None)
    meta.setdefault("drill_sizes", None)
    meta["name_auto"] = meta.get("name_auto") is True
    meta.setdefault("gcode_tools", None)
    for k in ("created_by", "uploaded_by"):  # {"name", "team"} of the hub user (X-CW-User) or None
        meta[k] = _user_or_none(meta.get(k))
    if not isinstance(meta.get("uploaded_at"), str):
        meta["uploaded_at"] = None
    if isinstance(meta.get("created"), bool) or not isinstance(meta.get("created"), (int, float)):
        meta["created"] = 0
    return meta


def _user_or_none(user) -> dict | None:
    """{"name", "team"} (team "" when not given) or None; the name is required."""
    if isinstance(user, dict) and isinstance(user.get("name"), str) and user["name"] \
            and isinstance(user.get("team") or "", str):
        return {"name": user["name"], "team": user.get("team") or ""}
    return None


class JobStore:
    """Jobs on disk. One RLock guards meta.json read-modify-write; slow I/O (file copies, hashing,
    rmtree, parsing uploaded files, listing many jobs, ZIP) happens outside it, so the hub listener
    `on_hub_event` (called on the Controller's Kivy thread) never waits long.

    In-memory state (rebuilt at start-up):
      _generating     job ids with a live pcbcam worker; "generating" without one is stale
      _live_uploads   SD names whose transfer is still expected to report back {name: ts}
      _upload_final   final status of uploads whose meta write failed {name: status}
      _sd_names       every SD name ever used by any job (global uniqueness)
      _upload_index   SD name -> job id
    """

    def __init__(self, root: str = DEFAULT_JOBS_DIR, library: LibraryService | None = None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.library = library or LibraryService()
        self._lock = threading.RLock()
        self._generating: set[str] = set()
        self._live_uploads: dict[str, float] = {}
        self._upload_final: dict[str, str] = {}
        self._sd_names: set[str] = set()
        self._upload_index: dict[str, str] = {}
        self._sweep_trash()
        self._recover_interrupted()
        self._sweep_staging()

    def _job_dirs(self):
        for d in sorted(self.root.iterdir()):
            if d.is_dir() and JOB_ID_RE.match(d.name) and (d / "meta.json").is_file():
                yield d

    def _sweep_trash(self) -> None:
        """Leftovers of interrupted deletes / ZIP downloads."""
        for p in self.root.iterdir():
            try:
                if p.name.startswith(".deleting-") and p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p, ignore_errors=True)
                elif p.name.startswith(".zip-") and p.is_file():
                    p.unlink()
            except OSError:
                pass

    def _index_uploads(self, job_id: str, meta: dict) -> None:
        for u in meta.get("uploads", []):
            for n in (u.get("file"), os.path.basename(str(u.get("remote") or ""))):
                if isinstance(n, str) and n:
                    self._sd_names.add(n)
                    self._upload_index[n] = job_id

    def _recover_interrupted(self) -> None:
        """A job left in "generating" (or an upload left "uploading") by a killed process would
        stay locked forever. A corrupt job must never stop the start-up (the launcher builds the
        store before the Controller starts)."""
        for d in self._job_dirs():
            try:
                meta = self._read(d.name)
                self._index_uploads(d.name, meta)
                changed = False
                if meta.get("status") == "generating":
                    meta.update(status="error", error={"code": "interrupted", "stderr": "",
                                                       "message": "Generování bylo přerušeno (restart serveru)."})
                    changed = True
                for u in meta.get("uploads", []):
                    if u.get("status") == "uploading":
                        u.update(status="unknown", finished=time.time())
                        changed = True
                if changed:
                    self._write(meta)
            except Exception as e:  # noqa: BLE001
                log.warning("job %s skipped at start-up: %s", d.name, getattr(e, "message", e))

    # ---- live-worker bookkeeping ----------------------------------------------------
    def _is_generating(self, meta: dict) -> bool:
        return meta.get("status") == "generating" and meta.get("id") in self._generating

    def _upload_active(self, u: dict) -> bool:
        if u.get("status") != "uploading":
            return False
        ts = self._live_uploads.get(str(u.get("file") or ""))
        return ts is not None and time.time() - ts < STAGING_MAX_AGE

    def _effective(self, meta: dict) -> dict:
        """Copy of meta as the API shows it: a "generating" job without a live worker is an error,
        an "uploading" entry nobody waits for any more is "unknown" (or its final in-memory status)."""
        m = dict(meta)
        if m.get("status") == "generating" and not self._is_generating(m):
            m["status"] = "error"
            m["error"] = {"code": "interrupted", "stderr": "",
                          "message": "Generování se nedokončilo (chyba zápisu nebo pád workeru) – spusť ho znovu."}
        ups = []
        for u in m.get("uploads", []):
            if u.get("status") == "uploading" and not self._upload_active(u):
                u = dict(u, status=self._upload_final.get(str(u.get("file") or ""), "unknown"))
            ups.append(u)
        m["uploads"] = ups
        return m

    # ---- staging area for files handed to the Controller ----------------------------
    @property
    def staging_dir(self) -> Path:
        return self.root / STAGING_DIR

    def _sweep_staging(self, max_age: float = STAGING_MAX_AGE) -> None:
        d = self.staging_dir
        if not d.is_dir():
            return
        now = time.time()
        for p in d.iterdir():
            try:
                if p.is_file() and now - p.stat().st_mtime > max_age:
                    p.unlink()
            except OSError:
                pass

    def _remove_staged(self, fname: str) -> None:
        if not fname or "/" in fname or fname.startswith("."):
            return
        for p in (self.staging_dir / fname, self.staging_dir / (fname + ".lz")):
            try:
                p.unlink()
            except OSError:
                pass

    # ---- paths / meta -----------------------------------------------------------
    def job_dir(self, job_id: str) -> Path:
        d = self.root / check_job_id(job_id)
        if not d.is_dir():
            raise core.ActionError("job_not_found", "Job neexistuje.", 404)
        return d

    def _meta_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "meta.json"

    def _read(self, job_id: str) -> dict:
        try:
            meta = json.loads(self._meta_path(job_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise _Corrupt() from None
        return _validate_meta(meta, job_id)

    def _write(self, meta: dict) -> None:
        meta["updated"] = time.time()
        _atomic_write_json(self.root / meta["id"] / "meta.json", meta)

    def get(self, job_id: str) -> dict:
        with self._lock:
            return self._public(self._read(job_id))

    def list(self) -> list[dict]:
        """All jobs, newest `created` first. Reads without the store lock (meta.json is replaced
        atomically); corrupt jobs are listed with status "corrupt" so they can be deleted."""
        out = []
        for d in self.root.iterdir():
            if not (d.is_dir() and JOB_ID_RE.match(d.name) and (d / "meta.json").is_file()):
                continue
            try:
                m = self._effective(self._read(d.name))
            except core.ActionError as e:
                if e.code == "job_not_found":
                    continue  # deleted meanwhile
                try:
                    mtime = (d / "meta.json").stat().st_mtime
                except OSError:
                    continue
                out.append({"id": d.name, "name": d.name, "type": None, "status": "corrupt", "created": mtime,
                            "updated": mtime, "uploads": 0, "last_upload": None, "error": e.message,
                            "created_by": None, "uploaded_by": None, "uploaded_at": None})
                continue
            out.append({k: m.get(k) for k in ("id", "name", "type", "status", "created", "updated",
                                              "created_by", "uploaded_by", "uploaded_at")}
                       | {"uploads": len(m.get("uploads", [])),
                          "last_upload": (m.get("uploads") or [{}])[-1].get("remote")})
        out.sort(key=lambda j: (j.get("created") or 0, j["id"]), reverse=True)
        return out

    def _public(self, meta: dict) -> dict:
        m = self._effective(meta)
        m["ready"] = bool(self.gcode_path_of(m))
        m["sd_stem"] = core.sd_stem(m["name"], fallback=m["id"])  # SD file name = <sd_stem>_<time>.nc
        return m

    def find_job_by_sd_name(self, fname: str) -> str | None:
        """Job id that sent the SD file `fname` (basename), from the upload history index."""
        return self._upload_index.get(os.path.basename(str(fname or "")))

    # ---- create / rename / delete ---------------------------------------------------
    def create(self, name, job_type: str, auto_name: bool = False, created_by: dict | None = None) -> dict:
        """`auto_name`: the name is only a placeholder (the user typed none) – the first uploaded
        input renames the job to the project name derived from its file name (suggest_job_name)
        until the user confirms / renames it. `created_by`: {"name", "team"} of the hub user or None."""
        name = core.sanitize_job_name(name)
        if job_type not in JOB_TYPES:
            raise core.ActionError("invalid_type", "Typ jobu: pcb | gcode", 400)
        with self._lock:
            for _ in range(5):
                job_id = new_job_id()
                d = self.root / job_id
                try:
                    d.mkdir()
                    break
                except FileExistsError:
                    continue
            else:  # pragma: no cover
                raise core.ActionError("id_collision", "Nepodařilo se vytvořit ID jobu.", 500)
            (d / "input").mkdir()
            now = time.time()
            meta = {
                "id": job_id, "name": name, "type": job_type, "status": "draft", "created": now,
                "inputs": {}, "drill_sizes": None, "selection": None, "result": None, "error": None,
                "gcode_tools": None, "uploads": [], "name_auto": bool(auto_name),
                "created_by": _user_or_none(created_by), "uploaded_by": None, "uploaded_at": None,
            }
            self._write(meta)
            return self._public(meta)

    def rename(self, job_id: str, name) -> dict:
        name = core.sanitize_job_name(name)
        with self._lock:
            meta = self._read(job_id)
            meta["name"] = name
            meta["name_auto"] = False
            self._write(meta)
            return self._public(meta)

    def delete(self, job_id: str, active_upload_file: str | None = None) -> None:
        """`active_upload_file`: SD name of the file the Controller is uploading right now (adapter
        snapshot) – a job whose upload is still running cannot be deleted. A corrupt job can be
        deleted. The directory is renamed under the lock and removed outside it (blocking: call
        from a worker thread)."""
        with self._lock:
            d = self.job_dir(job_id)  # validates the id format and existence
            if job_id in self._generating:
                raise core.ActionError("busy", "Job se právě generuje, počkej na dokončení.")
            try:
                meta = self._read(job_id)
            except _Corrupt:
                meta = None
            for u in (meta or {}).get("uploads", []):
                if self._upload_active(u) or (active_upload_file and u.get("file") == active_upload_file):
                    raise core.ActionError(
                        "upload_in_progress",
                        "Soubor %s se právě nahrává do Carvery – job lze smazat až po dokončení přenosu."
                        % u.get("file"))
            # resolved path must be a direct child of the jobs root
            if d.resolve().parent != self.root.resolve() or d.is_symlink():
                raise core.ActionError("invalid_job_id", "Neplatné ID jobu.", 400)
            trash = self.root / (".deleting-%s-%s" % (job_id, secrets.token_hex(3)))
            os.rename(d, trash)
            for n, jid in list(self._upload_index.items()):
                if jid == job_id:
                    del self._upload_index[n]  # names stay in _sd_names (never reused)
        shutil.rmtree(trash, ignore_errors=True)

    # ---- inputs ---------------------------------------------------------------------
    def input_target(self, job_id: str, role: str, filename: str | None) -> tuple[Path, str]:
        """Validate role/file name; return (destination path, sanitized original name)."""
        if role not in core.INPUT_ROLES:
            raise core.ActionError("invalid_role", "Role souboru: front | outline | drill | gcode", 400)
        exts, _limit = core.INPUT_ROLES[role]
        safe = core.sanitize_filename(filename, exts)
        with self._lock:
            meta = self._read(job_id)
            if (meta["type"] == "gcode") != (role == "gcode"):
                raise core.ActionError("invalid_role", "Tento soubor do jobu typu %s nepatří." % meta["type"], 400)
            if self._is_generating(meta):
                raise core.ActionError("busy", "Job se právě generuje.")
        ext = os.path.splitext(safe)[1]
        dest_name = safe if role == "gcode" else role + ext
        return self.job_dir(job_id) / "input" / dest_name, safe

    def input_limit(self, role: str) -> int:
        return core.INPUT_ROLES[role][1]

    def register_input(self, job_id: str, role: str, dest: Path, original: str, size: int,
                       tmp: str | None = None) -> dict:
        """Move the streamed temp file `tmp` (if given) to `dest` and record it. The file is parsed
        BEFORE taking the lock (blocking: call from a worker thread); the move + meta update happen
        under the lock and are re-validated: the job may have been deleted or started generating
        while the file was streaming (pcb2gcode must never see an input swapped under it)."""
        check_job_id(job_id)
        src = tmp if tmp is not None else dest
        drill_sizes = gcode_tools = None
        try:
            if role == "drill":
                sizes = parse_drill_sizes(src)
                drill_sizes = [{"diameter": d, "label": format_diameter(d), "count": c}
                               for d, c in sorted(sizes.items())]
            if role == "gcode":
                gcode_tools = parse_gcode_tools(src)
        except FileNotFoundError:
            raise core.ActionError("job_not_found", "Job mezitím někdo smazal – soubor se neuložil.", 404) from None
        except (PcbCamError, ValueError, OSError) as e:
            raise core.ActionError("invalid_file", "Soubor nejde přečíst: %s" % e, 400) from None
        with self._lock:
            if not (self.root / job_id / "meta.json").is_file():
                raise core.ActionError("job_not_found", "Job mezitím někdo smazal – soubor se neuložil.", 404)
            meta = self._read(job_id)
            if self._is_generating(meta):
                raise core.ActionError("busy", "Job se právě generuje – soubor se neuložil, nahraj ho znovu po dokončení.")
            if meta.get("status") == "generating":  # stale (no live worker) -> the job is editable again
                meta["status"] = "draft"
            if tmp is not None:
                try:
                    os.replace(tmp, dest)
                except OSError:
                    raise core.ActionError("job_not_found", "Job mezitím někdo smazal – soubor se neuložil.", 404) from None
            meta["input_rev"] = int(meta.get("input_rev") or 0) + 1
            old = meta["inputs"].get(role)
            if old and old.get("file") != dest.name:
                try:
                    (self.job_dir(job_id) / "input" / old["file"]).unlink()
                except (OSError, KeyError):
                    pass
            meta["inputs"][role] = {"file": dest.name, "original": original, "size": size, "ts": time.time()}
            if meta.get("name_auto") and (suggested := core.suggest_job_name(original)):
                meta["name"] = suggested  # still name_auto: the page offers to confirm / edit it
            extra = {}
            if role == "drill":
                meta["drill_sizes"] = drill_sizes
                extra["drill_sizes"] = drill_sizes
            if role == "gcode":
                meta["gcode_tools"] = gcode_tools
                meta["status"] = "ready"
                meta["error"] = None
            elif meta["type"] == "pcb":
                # inputs changed -> previous result is stale
                if meta.get("result"):
                    meta["result"] = None
                meta["status"] = "draft"
            self._write(meta)
            return self._public(meta) | extra

    def drill_suggestion(self, job_id: str) -> dict:
        """Library drills and which hole sizes they match (for the "available drills" picker)."""
        meta = self.get(job_id)
        lib = self.library.load()
        drills = sorted({t.diameter_mm for t in lib.by_type("drill")})
        sizes = [s["diameter"] for s in meta.get("drill_sizes") or []]
        default = [d for d in drills if any(abs(d - s) <= 5e-4 for s in sizes)] or drills
        return {"library_drills": drills, "default_available": default}

    # ---- generation ---------------------------------------------------------------------
    def validate_generate(self, body: dict) -> dict:
        tools = body.get("tools") or {}
        if not isinstance(tools, dict) or set(tools) - set(ROLES):
            raise core.ActionError("invalid_tools", "tools: {isolation|outline|milldrill|drill: id}", 400)
        tools = {r: (v or None) for r, v in tools.items()}
        for v in tools.values():
            if v is not None and not isinstance(v, str):
                raise core.ActionError("invalid_tools", "ID nástroje musí být text.", 400)
        drills = body.get("drills_available")
        if drills is not None:
            if not isinstance(drills, list) or not drills:
                raise core.ActionError("invalid_drills", "drills_available: neprázdný seznam průměrů nebo null.", 400)
            out = []
            for d in drills:
                if isinstance(d, bool) or not isinstance(d, (int, float)) or not (0 < d < 20):
                    raise core.ActionError("invalid_drills", "Neplatný průměr vrtáku: %r" % (d,), 400)
                out.append(float(d))
            drills = sorted(set(out))
        opts = dict(WEB_DEFAULT_OPTIONS)
        raw = body.get("options") or {}
        if not isinstance(raw, dict) or set(raw) - set(OPTION_KEYS):
            raise core.ActionError("invalid_options", "options: %s" % ", ".join(OPTION_KEYS), 400)
        for k, v in raw.items():
            opts[k] = core.validate_bool(v, k)
        return {"tools": tools, "drills_available": drills, "options": opts}

    def begin_generate(self, job_id: str, selection: dict) -> dict:
        with self._lock:
            meta = self._read(job_id)
            if meta["type"] != "pcb":
                raise core.ActionError("invalid_type", "Generovat lze jen PCB job.", 400)
            if self._is_generating(meta):
                raise core.ActionError("busy", "Job se už generuje.")
            if not any(r in meta["inputs"] for r in PCB_INPUTS):
                raise core.ActionError("no_inputs", "Nahraj aspoň jeden vstupní soubor (Gerber / vrtání).", 400)
            meta.update(status="generating", selection=selection, error=None, result=None,
                        generate_started=time.time(), generate_input_rev=int(meta.get("input_rev") or 0))
            self._generating.add(job_id)
            try:
                self._write(meta)
            except BaseException:
                self._generating.discard(job_id)
                raise
            return self._public(meta)

    def run_generate(self, job_id: str) -> dict:
        """Blocking: run pcbcam.generate_job (call in a worker thread after begin_generate).
        Whatever happens, the job does not stay "generating": on an unexpected error the status is
        set to "error" (best effort) and the live-worker mark is always dropped."""
        try:
            return self._run_generate(job_id)
        except core.ActionError as e:
            if e.code != "job_not_found":
                self.mark_generate_failed(job_id, e.message)
            raise
        except BaseException as e:
            log.exception("generation of %s failed", job_id)
            self.mark_generate_failed(job_id, "%s: %s" % (type(e).__name__, e))
            raise
        finally:
            self._generating.discard(job_id)

    def mark_generate_failed(self, job_id: str, message: str) -> None:
        """Best effort: status "error" for a job whose generation crashed (never raises)."""
        try:
            with self._lock:
                meta = self._read(job_id)
                if meta.get("status") != "generating":
                    return
                meta["status"] = "error"
                meta["result"] = None
                meta["error"] = {"code": "internal", "message": str(message)[:MAX_LOG_CHARS], "stderr": ""}
                meta["generate_finished"] = time.time()
                self._write(meta)
        except Exception:  # noqa: BLE001
            log.warning("could not mark job %s as failed (it shows as interrupted)", job_id, exc_info=True)

    def _run_generate(self, job_id: str) -> dict:
        with self._lock:
            meta = self._read(job_id)
            d = self.job_dir(job_id)
        sel = meta["selection"] or {}
        inp = {r: str(d / "input" / meta["inputs"][r]["file"]) for r in PCB_INPUTS if r in meta["inputs"]}
        error = None
        result = None
        try:
            res = generate_job(
                d / "out",
                front=inp.get("front"), outline=inp.get("outline"), drill=inp.get("drill"),
                tools=sel.get("tools") or None, options=sel.get("options"),
                drills_available=sel.get("drills_available"),
                library_path=str(self.library.path),
            )
            result = self._result_summary(res)
        except Pcb2GcodeError as e:
            error = {"code": "pcb2gcode", "message": str(e)[:MAX_LOG_CHARS],
                     "stderr": (e.stderr or "")[-MAX_LOG_CHARS:], "returncode": e.returncode}
        except (PcbCamError, ToolLibraryError, ValueError, FileNotFoundError) as e:
            error = {"code": "pcbcam", "message": str(e)[:MAX_LOG_CHARS], "stderr": ""}
        except Exception as e:  # noqa: BLE001
            log.exception("generate_job failed")
            error = {"code": "internal", "message": "%s: %s" % (type(e).__name__, e), "stderr": ""}
        with self._lock:
            try:
                meta = self._read(job_id)
            except core.ActionError:
                raise core.ActionError("job_not_found", "Job byl během generování smazán.", 404) from None
            meta["generate_finished"] = time.time()
            if int(meta.get("input_rev") or 0) != int(meta.get("generate_input_rev") or 0):
                # inputs changed while pcb2gcode was running -> the result belongs to old inputs
                meta.update(status="draft", result=None, error={
                    "code": "stale_inputs", "stderr": "",
                    "message": "Vstupní soubory se během generování změnily – vygeneruj G-code znovu."})
            else:
                meta["status"] = "ready" if result else "error"
                meta["result"] = result
                meta["error"] = error
            self._write(meta)
            self._generating.discard(job_id)
            return self._public(meta)

    def _result_summary(self, res) -> dict:
        d = res.to_dict()
        return {
            "tools": d["tools"],
            "sections": d["sections"],
            "warnings": d["warnings"],
            "stderr": (d["stderr"] or "")[-MAX_LOG_CHARS:],
            "svgs": [Path(p).name for p in d["svg_paths"]],
            "options": d["options"],
            "gcode": "out/" + Path(d["gcode_path"]).name,
            "gcode_size": os.path.getsize(d["gcode_path"]) if os.path.exists(d["gcode_path"]) else 0,
        }

    # ---- files for download ---------------------------------------------------------------
    def gcode_path_of(self, meta: dict) -> Path | None:
        d = self.root / meta["id"]
        if meta["type"] == "gcode":
            g = meta["inputs"].get("gcode")
            p = d / "input" / g["file"] if g else None
        else:
            p = d / "out" / pcbcam.job.MERGED_NAME if meta.get("status") == "ready" and meta.get("result") else None
        return p if p is not None and p.is_file() else None

    def gcode_path(self, job_id: str) -> Path:
        with self._lock:
            p = self.gcode_path_of(self._read(job_id))
        if p is None:
            raise core.ActionError("no_gcode", "Job zatím nemá G-code.", 404)
        return p

    def tools_json_path(self, job_id: str) -> Path:
        p = self.job_dir(job_id) / "out" / pcbcam.job.TOOLS_NAME
        if not p.is_file():
            raise core.ActionError("no_tools", "tools.json neexistuje (job není vygenerovaný).", 404)
        return p

    def svg_path(self, job_id: str, name: str) -> Path:
        if not SVG_NAME_RE.match(name or ""):
            raise core.ActionError("invalid_name", "Neplatný název SVG.", 400)
        out = self.job_dir(job_id) / "out"
        if not out.is_dir() or name not in os.listdir(out):
            raise core.ActionError("not_found", "SVG neexistuje.", 404)
        p = out / name
        if p.is_symlink() or not p.is_file():
            raise core.ActionError("not_found", "SVG neexistuje.", 404)
        return p

    def _zip_members(self, d: Path):
        for p in sorted(d.rglob("*")):
            rel = p.relative_to(d)
            if rel.parts and rel.parts[0] == "sd":  # legacy history copies of sent files
                continue
            if p.is_file() and not p.is_symlink() and not any(x.startswith(".") for x in rel.parts):
                yield p, os.path.join(d.name, str(rel))

    def zip_to_file(self, job_id: str) -> Path:
        """Write the job ZIP (meta.json, input/, out/; no sd/) to a temp file in the jobs root and
        return its path; the caller streams and deletes it (blocking: worker thread)."""
        d = self.job_dir(job_id)
        fd, tmp = tempfile.mkstemp(prefix=".zip-", suffix=".zip", dir=self.root)
        try:
            with os.fdopen(fd, "wb") as f, zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
                for p, arc in self._zip_members(d):
                    z.write(p, arcname=arc)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return Path(tmp)

    def zip_bytes(self, job_id: str) -> bytes:
        """In-memory ZIP (tests / small jobs only; the server streams zip_to_file())."""
        p = self.zip_to_file(job_id)
        try:
            return p.read_bytes()
        finally:
            p.unlink()

    # ---- sending to the machine -----------------------------------------------------------
    def stage_for_sd(self, job_id: str) -> tuple[Path, str, dict]:
        """Copy the job's G-code to .staging/<name>_<YYYYMMDD-HHMMSS>.nc – the file handed to the
        Controller. The name is unique across ALL jobs (in-memory index of every name ever sent)
        and the staging dir. No full copy is kept in the job: the history entry gets size + sha256.
        The name is reserved under the lock; the copy/hash runs outside it (blocking: worker
        thread). Returns (staged path, name, {"size", "sha256"})."""
        with self._lock:
            meta = self._read(job_id)
            src = self.gcode_path_of(meta)
            if src is None:
                raise core.ActionError("no_gcode", "Job zatím nemá G-code – nejdřív ho vygeneruj / nahraj.", 409)
            staging = self.staging_dir
            staging.mkdir(exist_ok=True)
            self._sweep_staging()
            listing = os.listdir(staging)
            taken = self._sd_names | set(listing) | {n[:-3] for n in listing if n.endswith(".lz")}
            name = core.sd_upload_name(meta["name"], taken=taken, fallback=job_id)
            dest = staging / name
            fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)  # reserve on disk
            self._sd_names.add(name)
        h = hashlib.sha256()
        size = 0
        try:
            with open(src, "rb") as fin, os.fdopen(fd, "wb") as fout:
                while True:
                    chunk = fin.read(1024 * 1024)
                    if not chunk:
                        break
                    h.update(chunk)
                    fout.write(chunk)
                    size += len(chunk)
        except BaseException:
            self._remove_staged(name)
            raise
        return dest, name, {"size": size, "sha256": h.hexdigest()}

    def record_upload(self, job_id: str, entry: dict) -> None:
        with self._lock:
            meta = self._read(job_id)
            fname = str(entry.get("file") or "")
            if entry.get("status") == "uploading" and fname:
                self._live_uploads[fname] = time.time()
            if fname:
                self._sd_names.add(fname)
                self._upload_index[fname] = job_id
            meta.setdefault("uploads", []).append(entry)
            try:
                self._write(meta)
            except BaseException:
                self._live_uploads.pop(fname, None)
                raise

    def mark_uploaded(self, job_id: str, file: str, user: dict | None, at: str) -> dict:
        """The Controller accepted the SD upload of `file`: remember who sent it (job meta
        `uploaded_by` / `uploaded_at` + <jobs_root>/last_upload.json, survives a restart).
        Returns the last-upload record {"name", "team", "job_id", "job_name", "file", "at"}."""
        user = _user_or_none(user)
        with self._lock:
            meta = self._read(job_id)
            meta["uploaded_by"] = user
            meta["uploaded_at"] = at
            for u in reversed(meta.get("uploads", [])):
                if u.get("file") == file:
                    u["by"] = user
                    break
            self._write(meta)
            rec = {"name": user["name"] if user else None, "team": user["team"] if user else None,
                   "job_id": job_id, "job_name": meta.get("name"), "file": file, "at": at}
            _atomic_write_json(self.root / LAST_UPLOAD_FILE, rec)
            return rec

    def last_upload(self) -> dict | None:
        """Persisted record of the last SD upload (see mark_uploaded) or None."""
        try:
            rec = json.loads((self.root / LAST_UPLOAD_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(rec, dict) or not isinstance(rec.get("file"), str) or not rec["file"]:
            return None
        out = {k: rec.get(k) if isinstance(rec.get(k), str) else None
               for k in ("name", "team", "job_id", "job_name", "file", "at")}
        if not out["name"]:
            out["name"] = out["team"] = None
        elif out["team"] is None:
            out["team"] = ""
        return out

    def teams(self) -> list[str]:
        """Teams of everyone who created or sent a job (for the team suggestions)."""
        out = []
        for d in self._job_dirs():
            try:
                meta = self._read(d.name)
            except core.ActionError:
                continue
            for k in ("created_by", "uploaded_by"):
                if meta.get(k) and meta[k].get("team"):
                    out.append(meta[k]["team"])
        lu = self.last_upload()
        if lu and lu.get("team"):
            out.append(lu["team"])
        return out

    def drop_upload(self, job_id: str, file: str) -> None:
        """Remove a history entry of an upload the Controller refused (nothing was sent) and its
        staged file (never raises on I/O errors)."""
        with self._lock:
            self._live_uploads.pop(file, None)
            self._remove_staged(file)
            try:
                meta = self._read(job_id)
                meta["uploads"] = [u for u in meta.get("uploads", []) if u.get("file") != file]
                self._write(meta)
            except (core.ActionError, OSError):
                log.warning("could not drop upload entry %s of job %s", file, job_id)
            try:
                (self.root / job_id / "sd" / file).unlink()  # legacy history copy
            except OSError:
                pass

    def on_hub_event(self, ev: dict) -> None:
        """Hub listener (runs on the producer thread, normally the Kivy thread – keep it fast):
        update the upload history entry when the Controller confirms a transfer (or the adapter
        gives up on it) and remove the staged file once the Controller is done with it. Only an
        entry still "uploading" (or "unknown" for a late "done") is touched, newest first; the job
        is found through the in-memory index (one meta read), a full scan is only the fallback.
        A late "done" after "unknown" (watchdog) still upgrades the entry."""
        if ev.get("type") not in ("upload_done", "upload_unknown"):
            return
        fname = os.path.basename(str(ev.get("file") or ""))
        if not fname:
            return
        done = ev["type"] == "upload_done"
        new_status = "done" if done else "unknown"
        with self._lock:
            if done or not ev.get("controller_busy"):
                self._remove_staged(fname)  # Controller's thread no longer reads it
            self._live_uploads.pop(fname, None)
            self._upload_final[fname] = new_status
            if len(self._upload_final) > 1000:
                for k in list(self._upload_final)[:500]:
                    del self._upload_final[k]
            jid = self._upload_index.get(fname)
            candidates = [jid] if jid else [d.name for d in self._job_dirs()]
            best = None  # (ts, meta, entry)
            for job_id in candidates:
                try:
                    meta = self._read(job_id)
                except core.ActionError:
                    continue
                for u in meta.get("uploads", []):
                    if u.get("file") != fname and os.path.basename(str(u.get("remote") or "")) != fname:
                        continue
                    if u.get("status") == "uploading" or (done and u.get("status") == "unknown"):
                        ts = u.get("ts") if isinstance(u.get("ts"), (int, float)) else 0
                        if best is None or ts >= best[0]:
                            best = (ts, meta, u)
            if best is None:
                return
            _, meta, u = best
            u["status"] = new_status
            u["finished"] = time.time()
            if not done and ev.get("message"):
                u["message"] = str(ev["message"])[:300]
            try:
                self._write(meta)
            except OSError:
                log.warning("could not record upload result %s for %s (kept in memory)", new_status, fname)
