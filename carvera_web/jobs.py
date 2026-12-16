"""Projects/jobs hub: job directories, PCB generation via the repo's `pcbcam` library,
plain G-code jobs, tool library access. No Kivy, no Controller.

Layout of one job (`<jobs_root>/<job_id>/`):
    meta.json       name, created, type (pcb|gcode), status, inputs, selection, result, uploads
    input/          uploaded inputs (front.gbr, outline.gbr, drill.drl, or the G-code file)
    out/            pcbcam job directory (merged.nc, tools.json, *.svg, pcb2gcode.cfg, job.json)
    sd/             copies with the time-stamped SD card names that were sent to the machine (history)

The file actually handed to the Controller lives OUTSIDE the job dir, in `<jobs_root>/.staging/`:
the Controller's upload thread re-reads it by path after the transfer, so it must survive a job
delete. A staged file is removed when the Controller confirms the upload (or reports it finished
without confirmation while idle); leftovers older than STAGING_MAX_AGE are swept.

Thread safety: every public JobStore method holds one RLock while touching meta.json;
PCB generation runs outside the lock in a worker thread (status "generating").
"""

from __future__ import annotations

import io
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
_FC_RE = re.compile(r"^[;(]\s*@FC\|TOOL\|(.*?)\)?\s*$")
_MKR_RE = re.compile(r"^;@MKR\|TOOL\|(.*)$")
_FUSION_RE = re.compile(r"^\(\s*T(\d+)\s+D=([\d.]+)(.*)\)\s*$", re.I)


def _kv(payload: str) -> dict:
    out = {}
    for part in payload.split("|"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip().lower()] = v.strip()
    return out


def parse_gcode_tools(path, max_lines: int = 400) -> list[dict]:
    """Tool table from a CAM header: FreeCAD Makera `(@FC|TOOL|…)`, Makera Studio `;@MKR|TOOL|…`
    or Fusion 360 style `(T1 D=6. CR=0. - ZMIN=-3. - flat end mill)`. Only the first lines are read."""
    tools: dict[int, dict] = {}
    with open(path, errors="replace") as f:
        for i, line in enumerate(f):
            if i >= max_lines:
                break
            s = line.strip()
            m = _FC_RE.match(s) or _MKR_RE.match(s)
            if m:
                kv = _kv(m.group(1))
                try:
                    n = int(float(kv.get("number", "")))
                except ValueError:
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
                lib.save()
            except ToolLibraryError as e:
                raise core.ActionError("invalid_tool", str(e), 400) from None
            except (TypeError, ValueError) as e:
                raise core.ActionError("invalid_tool", str(e), 400) from None
        return self.as_dict()

    def add(self, data: dict) -> dict:
        return self._mutate(lambda lib: lib.add(_clean_tool(data)))

    def update(self, tool_id: str, data: dict) -> dict:
        data = _clean_tool(data)
        data.pop("id", None)
        # explicit None / "" clears an optional field
        return self._mutate(lambda lib: _replace_tool(lib, tool_id, data))

    def remove(self, tool_id: str) -> dict:
        return self._mutate(lambda lib: lib.remove(tool_id))

    def set_defaults(self, defaults: dict) -> dict:
        def apply(lib):
            for role, tool_id in defaults.items():
                lib.set_default(role, tool_id or None)

        return self._mutate(apply)


_TOOL_FIELDS = ("id", "name", "type", "diameter_mm", "spindle_rpm", "feed_mm_min", "plunge_mm_min",
                "stepdown_mm", "depth_mm", "angle_deg", "notes")


def _clean_tool(data) -> dict:
    if not isinstance(data, dict):
        raise core.ActionError("invalid_tool", "Nástroj musí být JSON objekt.", 400)
    unknown = set(data) - set(_TOOL_FIELDS)
    if unknown:
        raise core.ActionError("invalid_tool", "Neznámá pole: %s" % ", ".join(sorted(unknown)), 400)
    out = {}
    for k, v in data.items():
        if v == "" and k not in ("name", "id", "type"):
            v = None
        if k in ("diameter_mm", "spindle_rpm", "feed_mm_min", "plunge_mm_min", "stepdown_mm", "depth_mm",
                 "angle_deg") and isinstance(v, str):
            try:
                v = float(v.replace(",", "."))
            except ValueError:
                raise core.ActionError("invalid_tool", "Pole %s musí být číslo." % k, 400) from None
        if k == "notes" and v is None:
            v = ""
        out[k] = v
    return out


def _replace_tool(lib: ToolLibrary, tool_id: str, changes: dict) -> None:
    current = lib.get(tool_id)
    data = current.to_dict()
    data.update(changes)
    data = {k: v for k, v in data.items() if v is not None}
    new = pcbcam.Tool.from_dict(data)
    for role, rid in lib.defaults.items():
        if rid == tool_id:
            lib.check_role(role, new)
    lib.tools[lib.tools.index(current)] = new


# --------------------------------------------------------------------- job store
class JobStore:
    def __init__(self, root: str = DEFAULT_JOBS_DIR, library: LibraryService | None = None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.library = library or LibraryService()
        self._lock = threading.RLock()
        self._recover_interrupted()
        self._sweep_staging()

    def _job_dirs(self):
        for d in sorted(self.root.iterdir()):
            if d.is_dir() and JOB_ID_RE.match(d.name) and (d / "meta.json").is_file():
                yield d

    def _recover_interrupted(self) -> None:
        """A job left in "generating" (or an upload left "uploading") by a killed process would
        stay locked forever."""
        for d in self._job_dirs():
            try:
                meta = self._read(d.name)
            except core.ActionError:
                continue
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
            return json.loads(self._meta_path(job_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise core.ActionError("job_corrupt", "meta.json jobu chybí nebo je poškozený.", 500) from None

    def _write(self, meta: dict) -> None:
        meta["updated"] = time.time()
        _atomic_write_json(self.root / meta["id"] / "meta.json", meta)

    def get(self, job_id: str) -> dict:
        with self._lock:
            return self._public(self._read(job_id))

    def list(self) -> list[dict]:
        out = []
        with self._lock:
            for d in sorted(self.root.iterdir(), reverse=True):
                if d.is_dir() and JOB_ID_RE.match(d.name) and (d / "meta.json").is_file():
                    try:
                        m = self._read(d.name)
                    except core.ActionError:
                        continue
                    out.append({k: m.get(k) for k in ("id", "name", "type", "status", "created", "updated")}
                               | {"uploads": len(m.get("uploads", [])),
                                  "last_upload": (m.get("uploads") or [{}])[-1].get("remote")})
        return out

    def _public(self, meta: dict) -> dict:
        m = dict(meta)
        m["ready"] = bool(self.gcode_path_of(meta))
        return m

    # ---- create / rename / delete ---------------------------------------------------
    def create(self, name, job_type: str) -> dict:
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
                "gcode_tools": None, "uploads": [],
            }
            self._write(meta)
            return self._public(meta)

    def rename(self, job_id: str, name) -> dict:
        name = core.sanitize_job_name(name)
        with self._lock:
            meta = self._read(job_id)
            meta["name"] = name
            self._write(meta)
            return self._public(meta)

    def delete(self, job_id: str, active_upload_file: str | None = None) -> None:
        """`active_upload_file`: SD name of the file the Controller is uploading right now (adapter
        snapshot) – a job whose upload is still running cannot be deleted."""
        with self._lock:
            d = self.job_dir(job_id)  # validates the id format and existence
            meta = self._read(job_id)
            if meta.get("status") == "generating":
                raise core.ActionError("busy", "Job se právě generuje, počkej na dokončení.")
            for u in meta.get("uploads", []):
                if u.get("status") == "uploading" or (active_upload_file and u.get("file") == active_upload_file):
                    raise core.ActionError(
                        "upload_in_progress",
                        "Soubor %s se právě nahrává do Carvery – job lze smazat až po dokončení přenosu."
                        % u.get("file"))
            # resolved path must be a direct child of the jobs root
            if d.resolve().parent != self.root.resolve():
                raise core.ActionError("invalid_job_id", "Neplatné ID jobu.", 400)
            shutil.rmtree(d)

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
            if meta.get("status") == "generating":
                raise core.ActionError("busy", "Job se právě generuje.")
        ext = os.path.splitext(safe)[1]
        dest_name = safe if role == "gcode" else role + ext
        return self.job_dir(job_id) / "input" / dest_name, safe

    def input_limit(self, role: str) -> int:
        return core.INPUT_ROLES[role][1]

    def register_input(self, job_id: str, role: str, dest: Path, original: str, size: int,
                       tmp: str | None = None) -> dict:
        """Move the streamed temp file `tmp` (if given) to `dest` and record it. Everything happens
        under the lock and is re-validated: the job may have been deleted or started generating
        while the file was streaming (pcb2gcode must never see an input swapped under it)."""
        with self._lock:
            check_job_id(job_id)
            if not (self.root / job_id / "meta.json").is_file():
                raise core.ActionError("job_not_found", "Job mezitím někdo smazal – soubor se neuložil.", 404)
            meta = self._read(job_id)
            if meta.get("status") == "generating":
                raise core.ActionError("busy", "Job se právě generuje – soubor se neuložil, nahraj ho znovu po dokončení.")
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
            extra = {}
            if role == "drill":
                sizes = parse_drill_sizes(dest)
                meta["drill_sizes"] = [{"diameter": d, "label": format_diameter(d), "count": c}
                                       for d, c in sorted(sizes.items())]
                extra["drill_sizes"] = meta["drill_sizes"]
            if role == "gcode":
                meta["gcode_tools"] = parse_gcode_tools(dest)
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
            if meta.get("status") == "generating":
                raise core.ActionError("busy", "Job se už generuje.")
            if not any(r in meta["inputs"] for r in PCB_INPUTS):
                raise core.ActionError("no_inputs", "Nahraj aspoň jeden vstupní soubor (Gerber / vrtání).", 400)
            meta.update(status="generating", selection=selection, error=None, result=None,
                        generate_started=time.time(), generate_input_rev=int(meta.get("input_rev") or 0))
            self._write(meta)
            return self._public(meta)

    def run_generate(self, job_id: str) -> dict:
        """Blocking: run pcbcam.generate_job (call in a worker thread after begin_generate)."""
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

    def zip_bytes(self, job_id: str) -> bytes:
        d = self.job_dir(job_id)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(d.rglob("*")):
                if p.is_file() and not p.is_symlink() and not p.name.startswith("."):
                    z.write(p, arcname=os.path.join(d.name, str(p.relative_to(d))))
        return buf.getvalue()

    # ---- sending to the machine -----------------------------------------------------------
    def stage_for_sd(self, job_id: str) -> tuple[Path, str]:
        """Copy the job's G-code to .staging/<name>_<YYYYMMDD-HHMM>.nc (unique across all jobs and
        the staging dir; this is the file handed to the Controller) plus a history copy in the
        job's sd/. Returns (staged path, name)."""
        with self._lock:
            meta = self._read(job_id)
            src = self.gcode_path_of(meta)
            if src is None:
                raise core.ActionError("no_gcode", "Job zatím nemá G-code – nejdřív ho vygeneruj / nahraj.", 409)
            sd = self.job_dir(job_id) / "sd"
            sd.mkdir(exist_ok=True)
            staging = self.staging_dir
            staging.mkdir(exist_ok=True)
            self._sweep_staging()
            taken = (set(os.listdir(sd)) | set(os.listdir(staging))
                     | {n[:-3] for n in os.listdir(staging) if n.endswith(".lz")}
                     | {os.path.basename(u.get("remote", "")) for u in meta.get("uploads", [])})
            name = core.sd_upload_name(meta["name"], taken=taken)
            dest = staging / name
            shutil.copyfile(src, dest)
            try:
                shutil.copyfile(src, sd / name)
            except OSError:
                log.warning("could not write history copy sd/%s", name)
            return dest, name

    def record_upload(self, job_id: str, entry: dict) -> None:
        with self._lock:
            meta = self._read(job_id)
            meta.setdefault("uploads", []).append(entry)
            self._write(meta)

    def drop_upload(self, job_id: str, file: str) -> None:
        """Remove a history entry of an upload the Controller refused (nothing was sent)."""
        with self._lock:
            self._remove_staged(file)
            try:
                meta = self._read(job_id)
            except core.ActionError:
                return
            meta["uploads"] = [u for u in meta.get("uploads", []) if u.get("file") != file]
            self._write(meta)
            try:
                (self.root / job_id / "sd" / file).unlink()
            except OSError:
                pass

    def on_hub_event(self, ev: dict) -> None:
        """Hub listener: update upload history entries when the Controller confirms a transfer
        (or the adapter gives up on it) and remove the staged file once the Controller is done
        with it. A late "done" after "unknown" (watchdog) still upgrades the entry."""
        if ev.get("type") not in ("upload_done", "upload_unknown"):
            return
        fname = os.path.basename(str(ev.get("file") or ""))
        if not fname:
            return
        done = ev["type"] == "upload_done"
        with self._lock:
            if done or not ev.get("controller_busy"):
                self._remove_staged(fname)  # Controller's thread no longer reads it
            for d in self._job_dirs():
                try:
                    meta = self._read(d.name)
                except core.ActionError:
                    continue
                for u in reversed(meta.get("uploads", [])):
                    if u.get("file") != fname and os.path.basename(u.get("remote", "")) != fname:
                        continue
                    if u.get("status") == "uploading" or (done and u.get("status") == "unknown"):
                        u["status"] = "done" if done else "unknown"
                        u["finished"] = time.time()
                        if not done and ev.get("message"):
                            u["message"] = str(ev["message"])[:300]
                        self._write(meta)
                    return
