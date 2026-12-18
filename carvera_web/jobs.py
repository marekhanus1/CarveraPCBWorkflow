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
import importlib
import inspect
import json
import math
import logging
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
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
    ValidationError,
    format_diameter,
    generate_job,
    legacy_messages,
    parse_drill_sizes,
)
from pcbcam.tool_library import ROLES  # noqa: E402

from .stock_store import STOCKS_FILE, StockStore  # noqa: E402

log = logging.getLogger("carvera_web.jobs")

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_JOBS_DIR = os.path.join(HERE, "jobs")
# FT-02: "Vyzkoušet na ukázkové desce" – fixed files of the repository (never a path from the client)
SAMPLE_DIR = Path(HERE).parent / "tests" / "data" / "import" / "kicad"
SAMPLE_FILES = ("blink-F_Cu.gbr", "blink-Edge_Cuts.gbr", "blink-PTH.drl", "blink-NPTH.drl")
SAMPLE_JOB_NAME = "Ukázková deska"
DEFAULT_LIBRARY_PATH = str(pcbcam.DEFAULT_LIBRARY_PATH)

JOB_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
SVG_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.svg$")
SVG_SEP = "__"  # result["svgs"]: path parts below out/ joined by this (panel boards live in subdirectories)


def _svg_names(paths, out_dir: Path) -> list[str]:
    """Unique URL-safe names of the pcb2gcode SVGs (relative to out/, parts joined by SVG_SEP).
    Panel / double-sided jobs write one set per board and side (_pcbcam_boards/bN[/back]/), so the
    bare file name is not unique."""
    names = []
    bases = [out_dir, out_dir.resolve()]  # pcbcam resolves the job dir (symlinked jobs root)
    for p in paths:
        p = Path(str(p))
        rel = p if not p.is_absolute() else Path(p.name)
        if p.is_absolute():
            for base in bases:
                try:
                    rel = p.relative_to(base)
                    break
                except ValueError:
                    continue
        n = SVG_SEP.join(rel.parts)
        if SVG_NAME_RE.match(n) and n not in names:
            names.append(n)
    return names
JOB_TYPES = ("pcb", "gcode")
PCB_INPUTS = ("front", "outline", "drill")
OPTION_KEYS = tuple(pcbcam.DEFAULT_OPTIONS)
WEB_DEFAULT_OPTIONS = {"m118_tool_messages": True, "auto_ext_out": False}
MAX_LOG_CHARS = 20000
STAGING_DIR = ".staging"
STAGING_MAX_AGE = 6 * 3600  # s; a staged file older than this cannot still be in an upload
LAST_UPLOAD_FILE = "last_upload.json"  # <jobs_root>/last_upload.json: who sent the last file to the SD card

# ---- multi-board jobs (boards, layout, double-sided, previews, import of many files / ZIP / folder)
BOARD_ID_RE = re.compile(r"^b\d{1,4}$")
# file of a board, relative to <job>/input/: "front.gbr" (single-board jobs of older versions),
# "b2/deska-F_Cu.gbr" (imported board) or "unassigned/x.gbr" (imported file without a role)
INPUT_REL_RE = re.compile(r"^(?:(?:b\d{1,4}|unassigned)/)?[A-Za-z0-9_-][A-Za-z0-9._-]{0,150}$")
BOARD_ROLES = ("front", "back", "outline")
ASSIGN_ROLES = BOARD_ROLES + ("drill", "ignore")
DRILL_KINDS = ("pth", "npth", "mixed")
ROTATIONS = (0, 90, 180, 270)
FLIP_AXES = ("x", "y")
PREVIEW_LAYERS = ("outline", "front", "back", "drills")
PREVIEW_DIR = ".preview"  # <job>/.preview/*.svg cache (hidden: not in the job ZIP, not cloned)
IMPORT_PREFIX = ".import-"  # <jobs_root>/.import-*/: streamed multi-file uploads before classification
MAX_IMPORT_FILES = 300  # files in one upload (a folder upload sends every file of the folder)
MAX_IMPORT_BYTES = 100 * 2**20  # total bytes of one upload (incl. ZIPs)
MAX_IMPORT_FILE_BYTES = core.MAX_GERBER_BYTES  # one Gerber / drill / other file
MAX_IMPORT_ZIP_BYTES = 50 * 2**20  # one ZIP archive
MAX_EXTRACTED_BYTES = 200 * 2**20  # everything extracted from the ZIPs of one upload
IMPORT_MODES = ("new", "fill", "replace", "ask")  # POST /boards: where the uploaded files go (JQ-05)
MAX_BOARDS = 24  # different designs (boards with their own files) in one job
MAX_COPIES = 50  # pieces of one design (the board + its copies)
MAX_INSTANCES = 100  # boards on the stock in total (designs + copies)
MAX_STOCK_MM = 1000.0
MAX_POS_MM = 2000.0
DEFAULT_SPACING_MM = 3.0
# reused stock (cuprextit, see stock_store.py): meta["stock_mode"] None = no evidence (as before),
# "new" = a fresh piece (recorded after the first run), "used" = continue on meta["stock_id"]
STOCK_MODES = ("new", "used")
# ignored files kept in the job (input/unassigned/) so the user can still give them a role
KEEP_UNASSIGNED_EXT = core.GERBER_EXT + core.DRILL_EXT + (".gbs", ".gts", ".gto", ".gbo", ".gtp", ".gbp",
                                                          ".gm2", ".gm3", ".gbx", ".g1", ".g2")
_UNSAFE_SVG_RE = re.compile(r"<\s*script|<\s*foreignobject|<\s*iframe|<\s*embed|<\s*object|\bon[a-z]+\s*=|"
                            r"javascript:|<!entity", re.I)


def _pcbcam_module(name: str):
    """pcbcam.<name> (importer / preview / panel) or None when this pcbcam version lacks it."""
    try:
        return importlib.import_module("pcbcam." + name)
    except ImportError:
        return None


def _require_module(name: str):
    mod = _pcbcam_module(name)
    if mod is None:
        raise core.ActionError("unsupported", "Tato verze pcbcam neumí %s (chybí pcbcam.%s)." % (
            {"importer": "import více souborů", "preview": "náhledy", "panel": "rozmístění desek"}.get(name, name),
            name), 501)
    return mod


def clean_display_name(name) -> str:
    """Original file name as the user sent it (a folder upload sends `folder/sub/x.gbr`): "/"
    separators, no control characters, no empty / "." / ".." parts, at most 200 characters."""
    s = str(name or "")
    if "%" in s:  # some clients percent-encode the file name (aiohttp: "a%2Fb.gbr")
        s = urllib.parse.unquote(s)
    s = re.sub(r"[\x00-\x1f\x7f]", "", s).replace("\\", "/")
    parts = [p.strip() for p in s.split("/")]
    parts = [p for p in parts if p and p not in (".", "..")]
    return "/".join(parts)[-200:]


def safe_basename(name: str, fallback: str = "file") -> str:
    """ASCII-safe base name for storing a file on disk (keeps the extension, never hidden)."""
    base = os.path.basename(str(name or "").replace("\\", "/"))
    stem, ext = os.path.splitext(base)
    stem = core._SAFE_NAME_RE.sub("_", core.transliterate(stem)).strip("._-")[:100] or fallback
    ext = core._SAFE_NAME_RE.sub("", ext.lower())[:12]
    if ext and not ext.startswith("."):
        ext = "." + ext
    return stem + (ext if ext != "." else "")


def guess_drill_kind(name: str) -> str:
    n = os.path.basename(str(name or "")).upper()
    if "NPTH" in n:
        return "npth"
    if "PTH" in n:
        return "pth"
    return "mixed"


def _cz(v: float) -> str:
    """1000 -> "1 000", -2.5 -> "−2,5" (Czech number for messages)."""
    t = ("%g" % abs(v)).replace(".", ",")
    i, _, f = t.partition(",")
    if len(i) > 3:
        i = "{:,}".format(int(i)).replace(",", "\u00a0")
    return ("−" if v < 0 else "") + i + ("," + f if f else "")


def _num(v, field: str, lo: float, hi: float, label: str | None = None, example: str = "12,5") -> float:
    """ER-11: the message names the field as the user sees it ("Šířka cuprextitu", "Mezera", "X" …)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise core.ActionError("invalid_" + field, "%s: zadej číslo %s až %s mm (např. %s; desetinná čárka i tečka)."
                               % (label or field, _cz(lo), _cz(hi), example), 400)
    return round(float(v), 4)


def validate_stock(stock) -> dict | None:
    """{"w", "h"} [mm] of the blank PCB (copper-clad board) or None."""
    if stock is None:
        return None
    if not isinstance(stock, dict) or set(stock) - {"w", "h"} or not {"w", "h"} <= set(stock):
        raise core.ActionError("invalid_stock", "stock: {\"w\": mm, \"h\": mm} nebo null.", 400)
    return {"w": _num(stock["w"], "stock", 1, MAX_STOCK_MM, "Šířka cuprextitu", "100"),
            "h": _num(stock["h"], "stock", 1, MAX_STOCK_MM, "Výška cuprextitu", "70")}


def validate_placement(p) -> dict:
    if not isinstance(p, dict) or set(p) - {"x", "y", "rot"}:
        raise core.ActionError("invalid_placement", "Umístění desky: {\"x\", \"y\", \"rot\"}.", 400)
    rot = p.get("rot", 0)
    if isinstance(rot, float) and rot.is_integer():
        rot = int(rot)
    if isinstance(rot, bool) or rot not in ROTATIONS:
        raise core.ActionError("invalid_placement", "Otočení desky: 0, 90, 180 nebo 270°.", 400)
    return {"x": _num(p.get("x", 0), "placement", -MAX_POS_MM, MAX_POS_MM, "X desky"),
            "y": _num(p.get("y", 0), "placement", -MAX_POS_MM, MAX_POS_MM, "Y desky"), "rot": rot}


def validate_spacing(v, default: float = DEFAULT_SPACING_MM) -> float:
    return default if v is None else _num(v, "spacing", 0, 50, "Mezera", "3,5")


def _rotated_size(size: dict | None, rot: int) -> dict | None:
    if not size:
        return None
    return {"w": size["h"], "h": size["w"]} if rot in (90, 270) else dict(size)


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
                   "angle_deg", "wear_limit_m")


def _tool_fields() -> tuple:
    """Fields the pcbcam Tool knows (incl. `number`, the persistent 1–99 tool number)."""
    import dataclasses

    names = tuple(f.name for f in dataclasses.fields(pcbcam.Tool))
    return names if "number" in names else names + ("number",)


# V8b-08: the field names of the tool form (Nástroje) for the server messages
_TOOL_FIELD_LABELS = {"diameter_mm": ("Průměr [mm]", "0,8"), "spindle_rpm": ("Otáčky [ot/min]", "12000"),
                      "feed_mm_min": ("Posuv [mm/min]", "300"), "plunge_mm_min": ("Zanoření [mm/min]", "100"),
                      "stepdown_mm": ("Krok do hloubky [mm]", "0,5"), "depth_mm": ("Hloubka [mm, záporná]", "-0,1"),
                      "angle_deg": ("Úhel V-bitu [°]", "30"), "wear_limit_m": ("Limit opotřebení (m)", "50")}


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
                label, ex = _TOOL_FIELD_LABELS.get(k, (k, "1"))
                raise core.ActionError("invalid_tool", "%s musí být číslo, např. %s." % (label, ex), 400) from None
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
    for k in ("selection", "result", "error", "result_selection"):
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
    _validate_boards(meta)
    return meta


def _rec_ok(rec) -> bool:
    return (isinstance(rec, dict) and isinstance(rec.get("file"), str) and bool(INPUT_REL_RE.match(rec["file"]))
            and ".." not in rec["file"] and isinstance(rec.get("name"), str))


def _legacy_board(meta: dict) -> dict | None:
    """Board 1 of a single-board job of an older version (inputs front / outline / drill)."""
    inputs = meta.get("inputs") or {}
    if not any(r in inputs for r in PCB_INPUTS):
        return None

    def rec(role):
        i = inputs.get(role)
        return {"name": i.get("original") or i["file"], "file": i["file"], "size": i.get("size")} if i else None

    drill = rec("drill")
    return {"id": "b1", "name": meta.get("name") or "Deska", "rev": int(meta.get("input_rev") or 0),
            "files": {"front": rec("front"), "back": None, "outline": rec("outline"),
                      "drills": [dict(drill, kind=guess_drill_kind(drill["name"]))] if drill else []},
            "size": None, "placement": {"x": 0, "y": 0, "rot": 0}, "drill_sizes": meta.get("drill_sizes")}


def _validate_boards(meta: dict) -> None:
    """Fill / check the multi-board fields; a job of an older version gets its inputs as board 1
    (in memory; persisted with the next write)."""
    if meta["type"] != "pcb":
        meta["boards"] = []
    elif not isinstance(meta.get("boards"), list):
        b = _legacy_board(meta)
        meta["boards"] = [b] if b else []
        meta["board_seq"] = 1 if b else 0
    seen = set()
    for b in meta["boards"]:
        if not (isinstance(b, dict) and isinstance(b.get("id"), str) and BOARD_ID_RE.match(b["id"])
                and b["id"] not in seen and isinstance(b.get("name"), str) and isinstance(b.get("files"), dict)):
            raise _Corrupt("meta.json jobu má neplatné desky.")
        seen.add(b["id"])
        f = b["files"]
        for r in BOARD_ROLES:
            f.setdefault(r, None)
            if f[r] is not None and not _rec_ok(f[r]):
                raise _Corrupt("meta.json jobu má neplatný soubor desky %s." % b["id"])
        f.setdefault("drills", [])
        if not isinstance(f["drills"], list) or not all(_rec_ok(d) for d in f["drills"]):
            raise _Corrupt("meta.json jobu má neplatné vrtací soubory desky %s." % b["id"])
        try:
            b["placement"] = validate_placement(b.get("placement") or {})
        except core.ActionError:
            b["placement"] = {"x": 0, "y": 0, "rot": 0}
        if not (isinstance(b.get("size"), dict) and all(isinstance(b["size"].get(k), (int, float)) for k in "wh")):
            b["size"] = None
        b.setdefault("drill_sizes", None)
        b["rev"] = int(b.get("rev") or 0)
    # copies of a design ({"copy_of": board id, "copy_index": 2..}) own no files: they always use the
    # files / size / drill sizes of their design; a copy without its design is dropped
    designs = {b["id"] for b in meta["boards"] if not b.get("copy_of")}
    kept = []
    for b in meta["boards"]:
        if b.get("copy_of") is not None:
            ci = b.get("copy_index")
            if b["copy_of"] not in designs or isinstance(ci, bool) or not isinstance(ci, int) or ci < 2:
                continue
            b["files"] = {"front": None, "back": None, "outline": None, "drills": []}
            b["size"], b["drill_sizes"] = None, None
        else:
            b.pop("copy_of", None)
            b.pop("copy_index", None)
        kept.append(b)
    meta["boards"] = kept
    nums = [int(b["id"][1:]) for b in meta["boards"]]
    meta["board_seq"] = max([int(meta.get("board_seq") or 0)] + nums)
    un = meta.get("unassigned")
    meta["unassigned"] = [u for u in un if _rec_ok(u)] if isinstance(un, list) else []
    try:
        meta["stock"] = validate_stock(meta.get("stock"))
    except core.ActionError:
        meta["stock"] = None
    meta["double_sided"] = meta.get("double_sided") is True
    meta["flip_axis"] = meta.get("flip_axis") if meta.get("flip_axis") in FLIP_AXES else "x"
    if meta.get("spacing") is not None:
        try:
            meta["spacing"] = validate_spacing(meta["spacing"])
        except core.ActionError:
            meta["spacing"] = None
    meta.setdefault("spacing", None)
    if meta.get("stock_mode") not in STOCK_MODES:
        meta["stock_mode"] = None
    if meta["stock_mode"] != "used" or not isinstance(meta.get("stock_id"), str):
        meta["stock_id"] = None
    if not isinstance(meta.get("cloned_from"), str) or not JOB_ID_RE.match(meta["cloned_from"]):
        meta["cloned_from"] = None
    if not isinstance(meta.get("import_report"), dict):
        meta["import_report"] = None


def _user_or_none(user) -> dict | None:
    """{"name", "team"} (team "" when not given) or None; the name is required."""
    if isinstance(user, dict) and isinstance(user.get("name"), str) and user["name"] \
            and isinstance(user.get("team") or "", str):
        return {"name": user["name"], "team": user.get("team") or ""}
    return None


def _params_of(fn) -> set:
    try:
        return set(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        return set()


def _call_classify(importer, paths: list, names: dict, skipped: list | None = None) -> dict:
    """importer.classify(paths, original_names[, skipped]) -> {"boards", "ignored", "messages"}."""
    kw = {"skipped": skipped} if skipped and "skipped" in _params_of(importer.classify) else {}
    try:
        res = importer.classify(paths, original_names=names, **kw)
    except ValueError as e:  # ImportProblem
        raise core.ActionError("import_failed", str(e), 400) from None
    if not isinstance(res, dict):
        raise core.ActionError("import_failed", "Import nevrátil výsledek.", 500)
    return res


def _supports_boards() -> bool:
    try:
        return "boards" in inspect.signature(generate_job).parameters
    except (TypeError, ValueError):
        return False


def _call_generate_job(out_dir, boards: list[dict], *, stock, double_sided, flip_axis, spacing=None,
                       output_name=None, **kw):
    """pcbcam.generate_job for the job's boards; with a pcbcam without multi-board support only a
    single one-sided board can be generated (front / outline / one drill file)."""
    if _supports_boards():
        extra = {"spacing": spacing} if spacing is not None else {}
        return generate_job(out_dir, boards=boards, stock=stock, double_sided=double_sided,
                            flip_axis=flip_axis, output_name=output_name, **extra, **kw)
    if len(boards) != 1 or boards[0]["back"] or double_sided or len(boards[0]["drills"]) > 1:
        raise PcbCamError("Tato verze pcbcam umí jen jednu jednostrannou desku s jedním vrtacím souborem.")
    b = boards[0]
    names = {r: b["input_names"].get(b[r]) for r in ("front", "outline") if b[r] and b["input_names"].get(b[r])}
    if b["drills"]:
        names["drill"] = b["input_names"].get(b["drills"][0])
    return generate_job(out_dir, front=b["front"], outline=b["outline"],
                        drill=b["drills"][0] if b["drills"] else None, input_names=names, **kw)


def _gcode_stats(path) -> dict | None:
    """{"est_time_s", "tools", "bounds"} of a G-code file (pcbcam.preview.gcode_stats) or None."""
    preview = _pcbcam_module("preview")
    if preview is None or not hasattr(preview, "gcode_stats"):
        return None
    try:
        st = preview.gcode_stats(str(path))
    except Exception as e:  # noqa: BLE001 - statistics are informative only
        log.warning("gcode_stats(%s) failed: %s", os.path.basename(str(path)), e)
        return None
    return json.loads(json.dumps(st, default=str)) if isinstance(st, dict) else None


_TOOL_HDR_RE = re.compile(r"^\(@FC\|TOOL\|(.*)\)\s*$")
_SECTION_RE = re.compile(r"^\(\s*([A-Za-z0-9_.-]+\.ngc)(\s+end)?\s*\)\s*$")
_M6_RE = re.compile(r"^(?:N\d+\s+)?(?:M0?6\s*T(\d+)|T(\d+)\s*M0?6)\b", re.I)
# pcb2gcode output file of a section -> operation key (pcbcam.gcode.OPERATION_NAMES, English)
_SECTION_OPS = {"drill.ngc": "Drilling", "milldrill.ngc": "Milled holes", "front.ngc": "Isolation (front)",
                "back.ngc": "Isolation (back)", "outline.ngc": "Outline", "pins.ngc": "Alignment pin holes"}


_TOOL_ORDER_CACHE: dict = {}


def _tool_order_cached(path) -> list[dict]:
    """V8b-05: `_tool_order` of an output generated before results stored it – read from the program
    itself (the (@FC|TOOL|…) header + M6 lines), cached by path + mtime + size."""
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (str(path), st.st_mtime_ns, st.st_size)
    hit = _TOOL_ORDER_CACHE.get(str(path))
    if hit and hit[0] == key:
        return [dict(t, operations=list(t["operations"])) for t in hit[1]]
    order = _tool_order(path)
    if len(_TOOL_ORDER_CACHE) > 256:
        _TOOL_ORDER_CACHE.clear()
    _TOOL_ORDER_CACHE[str(path)] = (key, order)
    return [dict(t, operations=list(t["operations"])) for t in order]


def _tool_order(path) -> list[dict]:
    """Tool changes of a merged program in the order the machine does them:
    [{"number", "name", "type", "operations": [operation keys]}]; consecutive changes to the same
    tool are one entry, a section without its own M6 (outline after milled holes) is added to the
    tool already in the spindle. [] when the file cannot be read."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    hdr: dict = {}
    for line in lines[:200]:
        m = _TOOL_HDR_RE.match(line.strip())
        if not m:
            continue
        kv = dict(p.split("=", 1) for p in m.group(1).split("|") if "=" in p)
        try:
            hdr[int(kv.get("number"))] = kv
        except (TypeError, ValueError):
            continue
    order: list[dict] = []
    op = None
    changed = False  # an M6 inside the current section

    def add_op(entry, name):
        if entry is not None and name and name not in entry["operations"]:
            entry["operations"].append(name)

    for raw in lines:
        line = raw.strip()
        sm = _SECTION_RE.match(line)
        if sm:
            if sm.group(2):  # section end: no M6 in it -> the tool in the spindle did it
                if not changed and order:
                    add_op(order[-1], op)
                op = None
            else:
                op, changed = _SECTION_OPS.get(sm.group(1), sm.group(1)), False
            continue
        mm = _M6_RE.match(line)
        if not mm:
            continue
        n = int(mm.group(1) or mm.group(2))
        changed = True
        if not order or order[-1]["number"] != n:
            h = hdr.get(n, {})
            order.append({"number": n, "name": h.get("name") or "", "type": h.get("type") or "", "operations": []})
        add_op(order[-1], op)
    return order


def _merge_stats(stats: list) -> dict | None:
    stats = [st for st in stats if isinstance(st, dict)]
    if not stats:
        return None
    times = [st.get("est_time_s") for st in stats]
    tools: dict = {}  # tools of all programs, summed per tool number
    for st in stats:
        for t in st.get("tools") or []:
            if not isinstance(t, dict):
                continue
            key = t.get("number")
            if key not in tools:
                tools[key] = dict(t)
                continue
            acc = tools[key]
            for k in ("cut_length_mm", "rapid_length_mm", "plunges", "cut_time_s"):
                if isinstance(t.get(k), (int, float)) and isinstance(acc.get(k), (int, float)):
                    acc[k] = round(acc[k] + t[k], 3)
            acc["used"] = bool(acc.get("used")) or bool(t.get("used"))
    tools = list(tools.values())
    return {"est_time_s": round(sum(times), 1) if all(isinstance(t, (int, float)) for t in times) else None,
            "tools": tools}


SAME_DIAMETER_MM = 0.01  # = pcbcam.job.DIAMETER_TOL_MM: inch files give 1.001 mm for a 1 mm hole


def _program_rev(meta: dict):
    """V6-01: identity of the program version that is sent now – the generation time of a PCB job, the
    upload time of a G-code job's file. An SD upload counts as current only for the same value."""
    if meta.get("type") == "gcode":
        g = (meta.get("inputs") or {}).get("gcode")
        v = g.get("ts") if isinstance(g, dict) else None
    else:
        v = meta.get("generate_finished")
    return float(v) if isinstance(v, (int, float)) else None


SENT_STATUSES = ("uploading", "done", "unknown")


def _upload_current(u: dict, rev) -> bool:
    """An upload record is of the current program: same program_rev (records before V6-01: sent after it)."""
    if rev is None:
        return True
    r = u.get("program_rev")
    if isinstance(r, (int, float)):
        return abs(float(r) - rev) < 1e-6
    return float(u.get("ts") or 0) >= rev


def _send_state(meta: dict, n_outputs: int, outdated: bool = False) -> dict:
    """{"outputs": [{"last_send", "sent_current"}], "upload_current", "upload_stale"} – what is on the SD
    card compared with the job's current program(s). `last_send` = newest upload of the output that is
    current ({file, remote, ts, status}) or None; `upload_stale` = newest finished upload of an older
    program version ({file, ts, output}) when no current one replaced it."""
    rev = _program_rev(meta)
    ups = [u for u in meta.get("uploads") or [] if isinstance(u, dict) and u.get("status") in SENT_STATUSES]
    outs, stale = [], None
    for i in range(n_outputs):
        mine = [u for u in ups if int(u.get("output") or 0) == i]
        cur = [u for u in mine if not outdated and _upload_current(u, rev)]
        last = cur[-1] if cur else None
        outs.append({"last_send": {k: last.get(k) for k in ("file", "remote", "ts", "status")} if last else None,
                     "sent_current": bool(last and last.get("status") == "done")})
        old = [u for u in mine if u.get("status") == "done" and u not in cur]
        if old and not last and (stale is None or float(old[-1].get("ts") or 0) > stale["ts"]):
            stale = {"file": old[-1].get("file"), "ts": float(old[-1].get("ts") or 0), "output": i}
    return {"outputs": outs, "upload_current": bool(outs) and all(o["sent_current"] for o in outs),
            "upload_stale": stale}


def _layout_ok(rects: list, stock: dict, spacing: float) -> bool:
    """All rects (x, y, w, h) inside the stock and apart (a gap of at least ~0 mm; `spacing` is the wish)."""
    eps = 1e-6
    for i, a in enumerate(rects):
        if a[0] < -eps or a[1] < -eps or a[0] + a[2] > float(stock["w"]) + eps or a[1] + a[3] > float(stock["h"]) + eps:
            return False
        for bb in rects[i + 1:]:
            if a[0] < bb[0] + bb[2] - eps and bb[0] < a[0] + a[2] - eps and a[1] < bb[1] + bb[3] - eps and bb[1] < a[1] + a[3] - eps:
                return False
    return True


def _rects_hit(a, b, eps: float = 1e-3) -> bool:
    """Rectangles (x, y, w, h) overlap (touching is fine)."""
    return min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]) > eps and min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]) > eps


def _place_free(rects: list, w: float, h: float, rots: list, stock: dict, spacing: float):
    """V6-07: first free spot (bottom-left first) for a w×h board on the stock next to the placed boards
    `rects` [(x, y, w, h)], keeping `spacing` mm from them; tries the rotations `rots` (deg) in order.
    Returns {"x", "y", "rot"} or None when nothing is free. Candidates: 0 and every right / top edge + spacing."""
    eps = 1e-6
    sw, sh = float(stock["w"]), float(stock["h"])
    for rot in rots:
        bw, bh = (h, w) if rot % 180 else (w, h)
        xs = sorted({0.0} | {r[0] + r[2] + spacing for r in rects})
        ys = sorted({0.0} | {r[1] + r[3] + spacing for r in rects})
        for y in ys:
            for x in xs:
                if x + bw > sw + eps or y + bh > sh + eps:
                    continue
                if all(x >= r[0] + r[2] + spacing - eps or r[0] >= x + bw + spacing - eps
                       or y >= r[1] + r[3] + spacing - eps or r[1] >= y + bh + spacing - eps for r in rects):
                    return {"x": round(x, 3), "y": round(y, 3), "rot": rot}
    return None


def _sd_base(meta: dict, outs: list, output: int) -> str:
    """Base of the SD file name of program `output`: the job name; a double-sided job adds the side as
    the files and the page call it – <name>_A_top_<time>.nc / <name>_B_bottom_<time>.nc (V5-08)."""
    base = meta.get("name") or ""
    if len(outs) > 1:
        side = str(outs[output].get("side") or "") if output < len(outs) else ""
        part = "%s_%s" % ("AB"[output], side) if output < 2 and side else str(output + 1)
        base = "%s %s" % (core.sd_stem(base, fallback=meta.get("id") or "job")[:32], part)
    return base


def _unique_board_name(meta: dict, name: str) -> str:
    """V5-10: a new board named like a design already in the job gets "test 2", "test 3" … (copies
    are "test ×2", V7-05; a rename by the user may still repeat a name)."""
    taken = {str(b.get("name") or "").casefold() for b in meta.get("boards") or [] if not b.get("copy_of")}
    if name.casefold() not in taken:
        return name
    i = 2
    while True:
        cand = "%s %d" % (name[:76], i)
        if cand.casefold() not in taken:
            return cand
        i += 1


def _snap_drill_sizes(sizes, library_drills) -> list[dict] | None:
    """V5-09: hole sizes as the drill picker shows them – a size within SAME_DIAMETER_MM of a library drill
    (0.0394" = 1.001 mm) is that drill's size ("1", one row with the counts merged; pcbcam uses the same
    tolerance to pick the drill), the measured value stays in `measured`."""
    if not isinstance(sizes, list):
        return sizes
    lib = sorted({float(d) for d in library_drills if isinstance(d, (int, float)) and d > 0})
    out: dict = {}
    for s in sizes:
        if not isinstance(s, dict) or not isinstance(s.get("diameter"), (int, float)):
            continue
        d = float(s["diameter"])
        near = min(lib, key=lambda x: abs(x - d), default=None)
        key = near if near is not None and abs(near - d) <= SAME_DIAMETER_MM + 1e-9 else d
        row = out.setdefault(key, {"diameter": key, "label": format_diameter(key), "count": 0, "measured": []})
        row["count"] += int(s.get("count") or 0)
        if s.get("slots"):  # VAL-05
            row["slots"] = int(row.get("slots") or 0) + int(s["slots"])
            row["slot_len_mm"] = max(float(row.get("slot_len_mm") or 0), float(s.get("slot_len_mm") or 0))
        if d not in row["measured"]:
            row["measured"].append(d)
    rows = [out[k] for k in sorted(out)]
    for r in rows:  # `measured` only where it differs from the shown size
        if r["measured"] == [r["diameter"]]:
            del r["measured"]
    return rows


def _drill_size_list(counts: dict, slots: dict | None = None) -> list[dict]:
    """[{"diameter", "label", "count"[, "slots", "slot_len_mm"]}]; `count` includes the slots (VAL-05:
    `slots` = how many of them are slots, `slot_len_mm` = the longest slot, overall length)."""
    out = []
    for d, c in sorted(counts.items()):
        row = {"diameter": d, "label": format_diameter(d), "count": c}
        n, ln = (slots or {}).get(d, (0, 0.0))
        if n:
            row.update(slots=n, slot_len_mm=ln)
        out.append(row)
    return out


def _measure_board(files_abs: dict) -> tuple[dict | None, list | None, list[str]]:
    """(size {"w","h"} | None, drill sizes | None, problems) of a board from its files on disk.
    Slow (parses Gerbers): call without the store lock."""
    problems = []
    size = None
    preview = _pcbcam_module("preview")
    if preview is not None and hasattr(preview, "board_info") and _board_has_files({"files": files_abs}):
        try:
            info = preview.board_info(files_abs)
            if isinstance(info, dict) and isinstance(info.get("w"), (int, float)) and isinstance(info.get("h"), (int, float)):
                size = {"w": round(float(info["w"]), 3), "h": round(float(info["h"]), 3)}
        except Exception as e:  # noqa: BLE001
            problems.append("Rozměr desky nejde zjistit: %s" % e)
    sizes = None
    if files_abs.get("drills"):
        counts: dict = {}
        slots: dict = {}
        excellon = _pcbcam_module("excellon")
        for d in files_abs["drills"]:
            try:
                for dia, c in parse_drill_sizes(d["path"]).items():
                    counts[dia] = counts.get(dia, 0) + c
            except (PcbCamError, ValueError, OSError) as e:
                problems.append("Vrtací soubor %s nejde přečíst: %s" % (os.path.basename(str(d["path"])), e))
                continue
            # VAL-05: slots (G85 / routed) per diameter – count and the longest one (overall length)
            if excellon is not None and hasattr(excellon, "read_excellon"):
                try:
                    ex = excellon.read_excellon(d["path"])
                    for tool, x1, y1, x2, y2 in ex.slots:
                        dia = round(float(ex.tools.get(tool) or 0), 3)
                        if dia <= 0:
                            continue
                        ln = round(math.hypot(x2 - x1, y2 - y1) + dia, 2)
                        n, mx = slots.get(dia, (0, 0.0))
                        slots[dia] = (n + 1, max(mx, ln))
                except Exception:  # noqa: BLE001 – slots are extra information only
                    pass
        sizes = _drill_size_list(counts, slots)
    return size, sizes, problems


MAX_CHECKS = 50  # findings of the input check stored per board


def _check_board_files(files_abs: dict, names: dict | None = None) -> list[dict]:
    """Input check of one board right after import / a file change (pcbcam.validate.check_inputs,
    the same check the generation runs first; no pcb2gcode, fast). `names` = {path: original
    name}. Returns [{level, code, message}] (errors first); [] when the check is unavailable.
    Slow-ish (parses Gerbers): call without the store lock."""
    validate = _pcbcam_module("validate")
    if validate is None or not hasattr(validate, "check_inputs") or not _board_has_files({"files": files_abs}):
        return []
    names = names or {}
    nm = lambda p: names.get(str(p)) or os.path.basename(str(p))  # noqa: E731
    drills = [str(d["path"]) for d in files_abs.get("drills") or []]
    out: list[dict] = []
    try:
        with tempfile.TemporaryDirectory(prefix="cw-check-") as tmp:
            drill, dname = (drills[0], nm(drills[0])) if len(drills) == 1 else (None, None)
            if len(drills) > 1:
                excellon = _pcbcam_module("excellon")
                merge = getattr(excellon, "merge_drill_files", None) if excellon else None
                if merge is not None:
                    drill = os.path.join(tmp, "merged.drl")
                    try:
                        merge(drills, drill, names={p: nm(p) for p in drills})
                        dname = "sloučené vrtání (%s)" % ", ".join(nm(p) for p in drills)
                    except (OSError, ValueError) as e:
                        out.append({"level": "error", "code": "drill_merge", "message": "Vrtací soubory %s nelze "
                                    "sloučit: %s" % (", ".join(nm(p) for p in drills), e)})
                        drill = None
            front, outline = files_abs.get("front"), files_abs.get("outline")
            check = validate.check_inputs(front, outline, drill, names={
                "front": nm(front) if front else None, "outline": nm(outline) if outline else None, "drill": dname})
            msgs = check.messages.to_list() if hasattr(check.messages, "to_list") else list(check.messages)
    except Exception:  # noqa: BLE001 - the generation runs the same check and reports it properly
        log.warning("input check failed", exc_info=True)
        return out
    order = {"error": 0, "warning": 1, "info": 2}
    for m in msgs:
        if isinstance(m, dict) and m.get("message"):
            lvl = m.get("level") if m.get("level") in order else "warning"
            out.append({"level": lvl, "code": str(m.get("code") or ""), "message": str(m["message"])})
    out.sort(key=lambda m: order[m["level"]])
    return out[:MAX_CHECKS]


def _set_generate_duration(meta: dict) -> None:
    """ER-09: how long the last generation took [s] (`generate_duration_s`, the web's "minule 18 s")."""
    try:
        d = float(meta.get("generate_finished") or 0) - float(meta.get("generate_started") or 0)
    except (TypeError, ValueError):
        return
    if 0 <= d < 86400:
        meta["generate_duration_s"] = round(d, 1)


def _public_rec(rec: dict | None, with_kind: bool = False) -> dict | None:
    if rec is None:
        return None
    out = {"name": rec["name"], "size": rec.get("size")}
    if with_kind:
        out["kind"] = rec.get("kind") or guess_drill_kind(rec["name"])
    return out


def _copies(meta: dict, board_id: str) -> list[dict]:
    """Copies of a design, by copy_index."""
    return sorted((b for b in meta["boards"] if b.get("copy_of") == board_id), key=lambda b: b["copy_index"])


def _resolved(meta: dict, b: dict) -> dict:
    """A board as it is machined: a copy gets the name "<design> (N)" and the files, size, drill
    sizes and problems of its design (its own id, placement and revision)."""
    if not b.get("copy_of"):
        return b
    src = next((x for x in meta["boards"] if x["id"] == b["copy_of"]), None)
    if src is None:
        return b
    # V7-05: a copy is "blink ×2" (a new design with the same name is "blink 2", _unique_board_name)
    return dict(b, name="%s ×%d" % (src["name"], b["copy_index"]), files=src["files"], size=src.get("size"),
                drill_sizes=src.get("drill_sizes"), problems=src.get("problems") or [],
                checks=src.get("checks"))


_X2_FF_RE = re.compile(r"(?:%TF\.?|G04\s*#@!\s*TF\.)FileFunction\s*,([^*%\n]*)", re.I)
_NAME_COPPER = ((re.compile(r"(?:^|[-_.])f[._]cu(?:[-_.]|$)|\.gtl$", re.I), "front"),
                (re.compile(r"(?:^|[-_.])b[._]cu(?:[-_.]|$)|\.gbl$", re.I), "back"))
_COPPER_CZ = {"front": "přední", "back": "zadní"}


def _copper_role_note(path, name: str, role: str) -> str:
    """JQ-11: why a copper file named like the other side has its role – the X2 attribute of its content
    ("Copper,L2,Bot") wins over the KiCad file name. "" when the name agrees or the file says nothing."""
    by_name = next((r for rx, r in _NAME_COPPER if rx.search(str(name or ""))), None)
    if by_name is None or by_name == role:
        return ""
    try:
        with open(path, "rb") as fh:
            head = fh.read(16384).decode("utf-8", "replace")
    except OSError:
        return ""
    m = _X2_FF_RE.search(head)
    if not m:
        return ""
    ff = [x.strip() for x in m.group(1).split(",")]
    side = ff[2].lower() if len(ff) > 2 else ""
    x2 = "front" if side == "top" else "back" if side == "bot" else None
    if ff[0].lower() != "copper" or x2 != role:
        return ""
    return ("podle obsahu souboru (X2: %s) je to %s měď, i když se jmenuje jako %s měď"
            % (",".join(ff[:3]), _COPPER_CZ[role], _COPPER_CZ[by_name]))


def _public_board(b: dict, meta: dict | None = None) -> dict:
    r = _resolved(meta, b) if meta is not None else b
    f = r["files"]
    out = {"id": b["id"], "name": r["name"],
           "files": {"front": _public_rec(f.get("front")), "back": _public_rec(f.get("back")),
                     "outline": _public_rec(f.get("outline")),
                     "drills": [_public_rec(d, True) for d in f.get("drills") or []]},
           "size": r.get("size"), "placement": dict(b["placement"]), "drill_sizes": r.get("drill_sizes"),
           "problems": list(r.get("problems") or []), "rev": b.get("rev", 0),
           # input check findings [{level, code, message}]; None = not checked (job of an older version)
           "checks": list(r["checks"]) if isinstance(r.get("checks"), list) else None}
    if b.get("copy_of"):
        out.update(copy_of=b["copy_of"], copy_index=b["copy_index"])
    elif meta is not None:
        out["copies"] = 1 + len(_copies(meta, b["id"]))  # pieces of this design incl. the board itself
    return out


def _result_outputs(result) -> list[dict]:
    """Outputs of a generation result; results of older versions have just merged.nc."""
    if not isinstance(result, dict):
        return []
    outs = result.get("outputs")
    if isinstance(outs, list) and outs:
        return [o for o in outs if isinstance(o, dict) and isinstance(o.get("file"), str)
                and re.match(r"^[A-Za-z0-9._-]+$", o["file"]) and not o["file"].startswith(".")]
    g = result.get("gcode")
    name = os.path.basename(g) if isinstance(g, str) and g else pcbcam.job.MERGED_NAME
    return [{"file": name, "side": None, "title": "Program", "tools": result.get("tools") or [],
             "size": result.get("gcode_size")}]


def _input_file_names(m: dict) -> list[str]:
    """Original names of the job's input files (board layers + drills, legacy `inputs`, uploaded
    G-code), sorted and unique – the job list searches them."""
    names = set()
    for b in m.get("boards") or []:
        files = b.get("files") if isinstance(b, dict) else None
        if not isinstance(files, dict):
            continue
        for v in files.values():
            for rec in (v if isinstance(v, list) else [v]):
                if isinstance(rec, dict) and (rec.get("name") or rec.get("original")):
                    names.add(str(rec.get("name") or rec.get("original")))
    inputs = m.get("inputs")
    if isinstance(inputs, dict):
        for rec in inputs.values():
            if isinstance(rec, dict) and (rec.get("original") or rec.get("name")):
                names.add(str(rec.get("original") or rec.get("name")))
    return sorted(names)


def _board_has_files(b: dict) -> bool:
    f = b["files"]
    return any(f.get(r) for r in BOARD_ROLES) or bool(f.get("drills"))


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

    def __init__(self, root: str = DEFAULT_JOBS_DIR, library: LibraryService | None = None,
                 stocks: StockStore | None = None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.library = library or LibraryService()
        # evidence of reused stock pieces: <jobs root>/stocks.json unless given (fake server: its own --jobs)
        self.stocks = stocks or StockStore(self.root / STOCKS_FILE)
        self._lock = threading.RLock()
        self._preview_locks: dict[str, threading.Lock] = {}  # preview file -> render lock (_cached_svg)
        self._preview_locks_guard = threading.Lock()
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
                elif p.name.startswith(IMPORT_PREFIX) and p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p, ignore_errors=True)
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
        if m.get("status") == "generating":
            # ER-09: seconds since "Vygenerovat" by the server clock (a phone's clock may be off)
            try:
                started = float(m.get("generate_started") or 0)
            except (TypeError, ValueError):
                started = 0.0
            m["generate_elapsed_s"] = round(max(0.0, time.time() - started), 1) if started > 0 else None
        ups = []
        for u in m.get("uploads", []):
            if u.get("status") == "uploading" and not self._upload_active(u):
                u = dict(u, status=self._upload_final.get(str(u.get("file") or ""), "unknown"))
            if "stock_plan" in u:  # internal: applied to the stock evidence when the run ends
                u = {k: v for k, v in u.items() if k != "stock_plan"}
            ups.append(u)
        m["uploads"] = ups
        res = m.get("result")
        if isinstance(res, dict) and not isinstance(res.get("messages"), list):
            # results of older versions: plain string warnings (with pcb2gcode's duplicates)
            m["result"] = dict(res, messages=legacy_messages(res.get("warnings") or []))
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
                out.append({"id": d.name, "name": d.name, "type": None, "kind": None, "status": "corrupt",
                            "created": mtime, "updated": mtime, "uploads": 0, "last_upload": None,
                            "error": e.message, "created_by": None, "uploaded_by": None, "uploaded_at": None,
                            "cloned_from": None, "double_sided": False, "board_count": 0, "est_time_s": None,
                            "last_upload_at": None, "last_upload_status": None, "sent": False, "input_files": [],
                            "sent_current": False, "upload_stale": None, "outputs_sent": []})
                continue
            stats = (m.get("result") or {}).get("stats") if isinstance(m.get("result"), dict) else None
            out.append({k: m.get(k) for k in ("id", "name", "type", "status", "created", "updated",
                                              "created_by", "uploaded_by", "uploaded_at", "cloned_from",
                                              "double_sided")}
                       | {"uploads": len(m.get("uploads", [])), "kind": m.get("type"),
                          "board_count": len(m.get("boards") or []),
                          "input_files": _input_file_names(m),
                          "design_count": len([b for b in m.get("boards") or [] if not b.get("copy_of")]),
                          "est_time_s": stats.get("est_time_s") if isinstance(stats, dict) else None,
                          "last_upload": (m.get("uploads") or [{}])[-1].get("remote"),
                          # JQ-12 "na SD 18:29" chip: time / status of the last send
                          "last_upload_at": (m.get("uploads") or [{}])[-1].get("ts"),
                          "last_upload_status": (m.get("uploads") or [{}])[-1].get("status"),
                          "sent": any(isinstance(u, dict) and u.get("status") == "done" for u in m.get("uploads") or [])}
                       | self._list_send_state(m))
        out.sort(key=lambda j: (j.get("created") or 0, j["id"]), reverse=True)
        return out

    @staticmethod
    def _list_send_state(m: dict) -> dict:
        """V6-01 for the job list: is the current program on the SD (`sent_current`), or only an older one
        (`upload_stale` {file, ts, output})? Without the outdated-selection check (cheap)."""
        if m.get("type") == "gcode":
            n = 1 if (m.get("inputs") or {}).get("gcode") else 0
        else:
            n = len(_result_outputs(m.get("result"))) if m.get("status") == "ready" else 0
        st = _send_state(m, n)
        # V7-02: per program (side A / B) whether its current version is on the SD
        return {"sent_current": st["upload_current"], "upload_stale": st["upload_stale"],
                "outputs_sent": [o["sent_current"] for o in st["outputs"]]}

    def _public(self, meta: dict) -> dict:
        m = self._effective(meta)
        m["ready"] = bool(self.gcode_path_of(m))
        # the G-code was generated with other tools / drills / options than the job has now
        m["outdated"] = bool(m["ready"] and self.selection_outdated(m))
        # which part of the selection changed since the generation: tools | drills_available | options
        m["outdated_by"] = self.selection_changes(m) if m["outdated"] else []
        m.pop("result_selection", None)
        m["sd_stem"] = core.sd_stem(m["name"], fallback=m["id"])  # SD file name = <sd_stem>_<time>.nc
        m["kind"] = m["type"]
        m["boards"] = [_public_board(b, meta) for b in m.get("boards") or []]
        # JQ-11: a copper file whose content (X2) says the other side than its name
        for pb, b in zip(m["boards"], meta.get("boards") or []):
            for role in ("front", "back"):
                rec = (b.get("files") or {}).get(role) if not b.get("copy_of") else None
                if pb["files"].get(role) and isinstance(rec, dict) and isinstance(rec.get("file"), str):
                    note = _copper_role_note(self.root / m["id"] / "input" / rec["file"], rec.get("name") or "", role)
                    if note:
                        pb["files"][role]["role_note"] = note
        if m.get("drill_sizes"):
            try:
                lib_drills = [t.diameter_mm for t in self.library.load().by_type("drill")]
            except Exception:  # noqa: BLE001 – a broken library must not hide the job
                lib_drills = []
            m["drill_sizes"] = _snap_drill_sizes(m["drill_sizes"], lib_drills)
            for pb in m["boards"]:
                if pb.get("drill_sizes"):
                    pb["drill_sizes"] = _snap_drill_sizes(pb["drill_sizes"], lib_drills)
        m["unassigned"] = [{"name": u["name"], "reason": u.get("reason") or "", "size": u.get("size")}
                           for u in m.get("unassigned") or []]
        m.pop("board_seq", None)
        m["outputs"] = self._public_outputs(m)
        # V8a-04: the SD file name(s) the NEXT generation will send – from the double_sided option, not from
        # the (possibly older / not yet generated) outputs: <name>_A_top_… / <name>_B_bottom_… or <name>_…
        plan = [{"side": "top"}, {"side": "bottom"}] if m["type"] == "pcb" and m.get("double_sided") else [{}]
        m["sd_patterns"] = [core.sd_stem(_sd_base(m, plan, i), fallback=m["id"]) + "_RRRRMMDD-HHMMSS.nc"
                            for i in range(len(plan))]
        res = m.get("result") if isinstance(m.get("result"), dict) else None
        m["stats"] = res.get("stats") if res and m["outputs"] else None
        if m["type"] == "gcode" and m.get("ready"):
            m["stats"] = m.get("gcode_stats")
        # JA-08: the layout check with every job (not only with a layout change), so step 3 / step 5 say
        # "oprav rozmístění" after a reload too (rectangles only – cheap)
        if m["type"] == "pcb" and meta.get("boards"):
            m["layout_messages"] = self._layout_messages(meta)
        if m["type"] == "pcb":
            m["stock_info"], m["stock_problem"] = self._stock_public(meta)
        return m

    def _public_outputs(self, m: dict) -> list[dict]:
        """[{"index", "file", "side", "title", "sd_name", "size", "stats", "tools"}] – the programs to
        download / send (a double-sided job has one per side). `sd_name` = SD file of the last send of the
        current program (V7-01), `sd_name_old` = SD file of an older program version (only when not sent since)."""
        if m["type"] == "gcode":
            g = m["inputs"].get("gcode")
            outs = [{"file": g["file"], "side": None, "title": g.get("original") or g["file"],
                     "size": g.get("size"), "stats": m.get("gcode_stats"), "tools": m.get("gcode_tools") or []}] \
                if g and m.get("ready") else []
        else:
            outs = [dict(o) for o in _result_outputs(m.get("result"))] if m.get("ready") else []
            for o in outs:
                if not isinstance(o.get("tool_order"), list):  # V8b-05: a result older than tool_order
                    o["tool_order"] = _tool_order_cached(self.root / m["id"] / "out" / o["file"])
        send = _send_state(m, len(outs), outdated=bool(m.get("outdated")))
        m["upload_current"] = send["upload_current"]
        m["upload_stale"] = send["upload_stale"]
        # V7-09: each send record says whether it is of the current program (history greys the older ones)
        rev = _program_rev(m)
        m["uploads"] = [dict(u, current=bool(outs) and not m.get("outdated") and int(u.get("output") or 0) < len(outs)
                             and _upload_current(u, rev)) if isinstance(u, dict) else u for u in m.get("uploads") or []]
        for i, o in enumerate(outs):
            o["index"] = i
            o.update(send["outputs"][i])
            # V5-08: what the SD file of this program will be called (the time is filled in on send)
            o["sd_pattern"] = core.sd_stem(_sd_base(m, outs, i), fallback=m["id"]) + "_RRRRMMDD-HHMMSS.nc"
            # V7-01: the SD file of THIS program only (an upload of the current revision of this output);
            # an upload of an older program (other side split, regenerated …) is `sd_name_old`, never `sd_name`
            last = send["outputs"][i]["last_send"]
            o["sd_name"] = last.get("file") if last else None
            o["sd_name_old"] = None
            if not last:
                for u in reversed(m.get("uploads") or []):
                    if (isinstance(u, dict) and int(u.get("output") or 0) == i
                            and u.get("status") in ("uploading", "done", "unknown")):
                        o["sd_name_old"] = u.get("file")
                        break
        return outs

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
        drill_sizes = gcode_tools = gcode_stats = None
        try:
            if role == "drill":
                sizes = parse_drill_sizes(src)
                drill_sizes = [{"diameter": d, "label": format_diameter(d), "count": c}
                               for d, c in sorted(sizes.items())]
            if role == "gcode":
                gcode_tools = parse_gcode_tools(src)
                gcode_stats = _gcode_stats(src)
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
            meta["inputs"][role] = {"file": dest.name, "original": original, "size": size, "ts": time.time()}
            board_id = self._sync_legacy_input(meta, role, dest.name, original, size, drill_sizes)
            if old and old.get("file") != dest.name and not self._file_referenced(meta, old["file"]):
                self._unlink_input(job_id, old["file"])
            if meta.get("name_auto") and (suggested := core.suggest_job_name(original)):
                meta["name"] = suggested  # still name_auto: the page offers to confirm / edit it
            extra = {}
            if role == "drill":
                meta["drill_sizes"] = drill_sizes
                extra["drill_sizes"] = drill_sizes
            if role == "gcode":
                meta["gcode_tools"] = gcode_tools
                meta["gcode_stats"] = gcode_stats
                meta["status"] = "ready"
                meta["error"] = None
            elif meta["type"] == "pcb":
                # inputs changed -> previous result is stale
                if meta.get("result"):
                    meta["result"] = None
                meta["status"] = "draft"
            self._write(meta)
            pub = self._public(meta) | extra
        if board_id:
            pub = self._remeasure(job_id, board_id) | extra
        return pub

    def _sync_legacy_input(self, meta, role, fname, original, size, drill_sizes) -> str | None:
        """The per-role upload (POST /files/{role}) of older pages fills board 1 (created if missing);
        a file it replaces is deleted. Returns the board id (None for a G-code job)."""
        if meta["type"] != "pcb" or role not in PCB_INPUTS:
            return None
        if not meta["boards"]:
            meta["board_seq"] = int(meta.get("board_seq") or 0) + 1
            meta["boards"].append({"id": "b%d" % meta["board_seq"], "name": meta["name"], "rev": 0,
                                   "files": {"front": None, "back": None, "outline": None, "drills": []},
                                   "size": None, "placement": {"x": 0, "y": 0, "rot": 0}, "drill_sizes": None})
        b = meta["boards"][0]
        rec = {"name": original, "file": fname, "size": size}
        old = b["files"]["drills"] if role == "drill" else ([b["files"][role]] if b["files"].get(role) else [])
        if role == "drill":
            b["files"]["drills"] = [dict(rec, kind=guess_drill_kind(original))]
            b["drill_sizes"] = drill_sizes
        else:
            b["files"][role] = rec
        for o in old:
            if o["file"] != fname and not self._file_referenced(meta, o["file"]):
                self._unlink_input(meta["id"], o["file"])
        self._touch_board(meta, b)
        return b["id"]

    def drill_suggestion(self, job_id: str) -> dict:
        """Library drills and which hole sizes they match (for the "available drills" picker)."""
        meta = self.get(job_id)
        lib = self.library.load()
        drills = sorted({t.diameter_mm for t in lib.by_type("drill")})
        sizes = [s["diameter"] for s in meta.get("drill_sizes") or []]
        default = [d for d in drills if any(abs(d - s) <= 5e-4 for s in sizes)] or drills
        return {"library_drills": drills, "default_available": default}


    # ---- boards (multi-board jobs) -----------------------------------------------------------
    @staticmethod
    def _file_referenced(meta: dict, rel: str) -> bool:
        for b in meta.get("boards") or []:
            f = b["files"]
            if any(f.get(r) and f[r]["file"] == rel for r in BOARD_ROLES) or any(d["file"] == rel for d in f["drills"]):
                return True
        if any(u["file"] == rel for u in meta.get("unassigned") or []):
            return True
        return any(isinstance(i, dict) and i.get("file") == rel for i in (meta.get("inputs") or {}).values())

    def _unlink_input(self, job_id: str, rel: str) -> None:
        if not isinstance(rel, str) or not INPUT_REL_RE.match(rel) or ".." in rel:
            return
        try:
            (self.root / job_id / "input" / rel).unlink()
        except OSError:
            pass

    @staticmethod
    def _invalidate(meta: dict) -> None:
        """Inputs / layout / options changed: the previous result is stale and a generation still
        running (stale worker) is discarded when it finishes (input_rev)."""
        meta["input_rev"] = int(meta.get("input_rev") or 0) + 1
        if meta["type"] == "pcb":
            meta["result"] = None
            meta["status"] = "draft"

    @staticmethod
    def _job_drill_sizes(meta: dict) -> list | None:
        counts, slots, found = {}, {}, False
        for b in meta.get("boards") or []:
            for d in b.get("drill_sizes") or []:
                found = True
                counts[d["diameter"]] = counts.get(d["diameter"], 0) + int(d.get("count") or 0)
                if d.get("slots"):
                    n, ln = slots.get(d["diameter"], (0, 0.0))
                    slots[d["diameter"]] = (n + int(d["slots"]), max(ln, float(d.get("slot_len_mm") or 0)))
        return _drill_size_list(counts, slots) if found else None

    def _touch_board(self, meta: dict, b: dict) -> None:
        b["rev"] = int(b.get("rev") or 0) + 1
        for c in _copies(meta, b["id"]):  # copies follow their design
            c["rev"] = int(c.get("rev") or 0) + 1
        meta["drill_sizes"] = self._job_drill_sizes(meta)
        self._invalidate(meta)

    def _editable(self, meta: dict) -> None:
        if meta["type"] != "pcb":
            raise core.ActionError("invalid_type", "Desky, rozmístění a volby má jen PCB job.", 400)
        if self._is_generating(meta):
            raise core.ActionError("busy", "Job se právě generuje – počkej na dokončení.")

    @staticmethod
    def _board(meta: dict, board_id) -> dict:
        if not isinstance(board_id, str) or not BOARD_ID_RE.match(board_id):
            raise core.ActionError("invalid_board_id", "Neplatné ID desky.", 400)
        for b in meta["boards"]:
            if b["id"] == board_id:
                return b
        raise core.ActionError("board_not_found", "Deska v jobu neexistuje.", 404)

    @classmethod
    def _design(cls, meta: dict, board_id) -> dict:
        """A board with its own files (not a copy) – for renaming, file changes and copies."""
        b = cls._board(meta, board_id)
        if b.get("copy_of"):
            raise core.ActionError("board_is_copy", "Tohle je kopie desky – soubory, název a počet kusů se mění "
                                                    "u původní desky.", 400)
        return b

    def _abs_files(self, job_id: str, b: dict) -> dict:
        base = self.root / job_id / "input"
        f = b["files"]
        out = {r: (str(base / f[r]["file"]) if f.get(r) else None) for r in BOARD_ROLES}
        out["drills"] = [{"path": str(base / d["file"]), "kind": d.get("kind") or guess_drill_kind(d["name"])}
                         for d in f["drills"]]
        return out

    def _remeasure(self, job_id: str, board_id: str) -> dict:
        """Size + drill sizes of a board from its files (parsing without the lock; blocking: worker
        thread). Returns the public job."""
        with self._lock:
            meta = self._read(job_id)
            b = self._board(meta, board_id)
            rev, files = b["rev"], self._abs_files(job_id, b)
            names = {files[r]: b["files"][r]["name"] for r in BOARD_ROLES if b["files"].get(r)}
            names.update({fd["path"]: rec["name"] for rec, fd in zip(b["files"]["drills"], files["drills"])})
        size, sizes, problems = _measure_board(files)
        checks = _check_board_files(files, names)
        with self._lock:
            meta = self._read(job_id)
            b = next((x for x in meta["boards"] if x["id"] == board_id), None)
            if b is not None and b["rev"] == rev:
                b.update(size=size, drill_sizes=sizes, problems=problems, checks=checks)
                meta["drill_sizes"] = self._job_drill_sizes(meta)
                self._write(meta)
            return self._public(meta)

    def _next_placement(self, meta: dict, size: dict | None) -> dict:
        """New board goes right of the boards already placed (the user / auto layout moves it)."""
        if not meta["boards"]:
            return {"x": 0, "y": 0, "rot": 0}
        right = 0.0
        for b in meta["boards"]:
            sz = _rotated_size(_resolved(meta, b).get("size"), b["placement"]["rot"]) or {"w": 0, "h": 0}
            right = max(right, b["placement"]["x"] + sz["w"])
        return {"x": round(right + DEFAULT_SPACING_MM, 3), "y": 0, "rot": 0}

    # ---- import of many files / ZIP / folder ------------------------------------------------
    def new_import_dir(self) -> Path:
        d = self.root / (IMPORT_PREFIX + secrets.token_hex(6))
        d.mkdir()
        return d

    @staticmethod
    def import_slot(import_dir: Path, index: int, display: str) -> Path:
        d = Path(import_dir) / ("u%04d" % index)
        d.mkdir()
        return d / safe_basename(display)

    @classmethod
    def sample_items(cls, import_dir) -> list[dict]:
        """Copy the sample board (SAMPLE_DIR / SAMPLE_FILES, fixed on the server) into an import dir
        -> items for prepare_import. Blocking."""
        items = []
        for i, name in enumerate(SAMPLE_FILES):
            src = SAMPLE_DIR / name
            if not src.is_file():
                raise core.ActionError("sample_missing", "Ukázková deska na serveru chybí (%s)." % name, 404)
            dest = cls.import_slot(import_dir, i, name)
            shutil.copyfile(src, dest)
            items.append({"path": str(dest), "name": name, "size": dest.stat().st_size})
        return items

    @staticmethod
    def remove_import_dir(import_dir) -> None:
        d = Path(import_dir)
        if d.name.startswith(IMPORT_PREFIX) and not d.is_symlink():
            shutil.rmtree(d, ignore_errors=True)

    def prepare_import(self, import_dir, items: list[dict], skipped: list | None = None) -> dict:
        """Extract ZIPs, classify every file (pcbcam.importer) and measure the boards found.
        `items`: [{"path", "name", "size"}] streamed into `import_dir`. Blocking: worker thread.
        Returns {"boards": [{"name", "files": {role: path|None}, "drills": [{"path", "kind"}],
        "size", "drill_sizes", "problems"}], "ignored": [{"path"|None, "name", "reason"}], "messages", "names"}.
        `skipped`: files the upload left out ({"name", "kind", "reason"}, server._read_import); empty and
        too large ones are listed among the ignored files (path None), hidden ones are not.
        Non-CAM members of a ZIP (3D models, PDFs …) are not extracted, only listed (path None)."""
        importer = _require_module("importer")
        root = Path(import_dir).resolve()
        paths, names, ignored = [], {}, []
        zip_skipped: list = []  # [{"name": "x.zip/3d/model.step", "size", "reason"}] for classify
        extracted = 0
        zip_skips = "skipped" in _params_of(importer.extract_zip)
        for i, it in enumerate(items):
            p = Path(it["path"]).resolve()
            if p.suffix.lower() != ".zip":
                paths.append(p)
                names[str(p)] = it["name"]
                continue
            dest = root / ("z%04d" % i)
            dest.mkdir()
            try:
                zs: list = []
                members = importer.extract_zip(p, dest, skipped=zs) if zip_skips else importer.extract_zip(p, dest)
            except (ValueError, zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError) as e:
                raise core.ActionError("invalid_zip", "ZIP %s: %s" % (it["name"], e), 400) from None
            droot = dest.resolve()
            for m in members or []:
                mp = Path(m)
                rp = (droot / mp).resolve() if not mp.is_absolute() else mp.resolve()
                if droot not in rp.parents or mp.is_symlink() or not rp.is_file():
                    raise core.ActionError("invalid_zip", "ZIP %s obsahuje nepovolenou cestu." % it["name"], 400)
                extracted += rp.stat().st_size
                if extracted > MAX_EXTRACTED_BYTES:
                    raise core.ActionError("too_large", "Obsah ZIPů je větší než %d MB." % (MAX_EXTRACTED_BYTES // 2**20), 413)
                paths.append(rp)
                names[str(rp)] = clean_display_name(it["name"] + "/" + str(rp.relative_to(droot)))
            for sk in zs:
                if isinstance(sk, dict):
                    zip_skipped.append(dict(sk, name=clean_display_name(it["name"] + "/" + str(sk.get("name") or ""))))
            if len(paths) > MAX_IMPORT_FILES * 4:
                raise core.ActionError("too_many_files", "V ZIPech je víc než %d souborů." % (MAX_IMPORT_FILES * 4), 413)
            try:
                p.unlink()
            except OSError:
                pass
        res = _call_classify(importer, paths, names, zip_skipped)

        def inside(x) -> Path | None:
            if x is None:
                return None
            rp = Path(x).resolve()
            if root not in rp.parents or not rp.is_file():
                raise core.ActionError("import_failed", "Import vrátil soubor mimo nahrané soubory.", 500)
            return rp

        boards, used = [], set()
        for bd in res.get("boards") or []:
            f = bd.get("files") or {}
            pb = {"name": str(bd.get("name") or ""), "files": {r: inside(f.get(r)) for r in BOARD_ROLES},
                  "drills": []}
            for d in f.get("drills") or []:
                dp = inside(d.get("path") if isinstance(d, dict) else d)
                kind = d.get("kind") if isinstance(d, dict) else None
                pb["drills"].append({"path": dp, "kind": kind if kind in DRILL_KINDS else guess_drill_kind(names.get(str(dp)))})
            used.update(str(x) for x in pb["files"].values() if x)
            used.update(str(d["path"]) for d in pb["drills"])
            if not (any(pb["files"].values()) or pb["drills"]):
                continue
            fabs = {**{r: (str(v) if v else None) for r, v in pb["files"].items()},
                    "drills": [{"path": str(d["path"]), "kind": d["kind"]} for d in pb["drills"]]}
            pb["size"], pb["drill_sizes"], pb["problems"] = _measure_board(fabs)
            pb["checks"] = _check_board_files(fabs, names)
            boards.append(pb)
        seen = set(used)
        listed = set()
        for ig in res.get("ignored") or []:
            ip = ig.get("path") if isinstance(ig, dict) else ig
            if ip is None and isinstance(ig, dict):  # not extracted from a ZIP (non-CAM by name)
                nm = str(ig.get("name") or "")
                if nm and nm not in listed:
                    listed.add(nm)
                    ignored.append({"path": None, "name": nm, "reason": str(ig.get("reason") or "Nerozpoznaný soubor")})
                continue
            try:
                rp = inside(ip)
            except core.ActionError:
                continue
            if rp is None or str(rp) in seen:
                continue
            seen.add(str(rp))
            ignored.append({"path": rp, "name": names.get(str(rp), rp.name),
                            "reason": str((ig.get("reason") if isinstance(ig, dict) else "") or "Nerozpoznaný soubor")})
        for p in paths:
            if str(p) not in seen:
                ignored.append({"path": p, "name": names.get(str(p), p.name), "reason": "Nerozpoznaný soubor"})
        # an older pcbcam.classify without `skipped`: list the ZIP members it did not get
        for sk in zip_skipped:
            if sk["name"] not in listed:
                listed.add(sk["name"])
                ignored.append({"path": None, "name": sk["name"], "reason": str(sk.get("reason") or "není Gerber ani vrtání")})
        for sk in skipped or []:
            if isinstance(sk, dict) and sk.get("kind") in ("empty", "too_large"):
                ignored.append({"path": None, "name": str(sk.get("name") or ""), "reason": str(sk.get("reason") or "")})
        messages = json.loads(json.dumps(list(res.get("messages") or []), default=str))
        return {"boards": boards, "ignored": ignored, "messages": messages, "names": names}

    def create_from_import(self, name, prepared: dict, *, created_by: dict | None = None,
                           auto_name: bool = False) -> dict:
        """New PCB job with the boards found in an upload (prepare_import). Blocking: worker thread."""
        if not prepared["boards"]:
            reasons = "; ".join("%s: %s" % (i["name"], i["reason"]) for i in prepared["ignored"][:8])
            raise core.ActionError("no_boards", "V nahraných souborech není žádná deska (Gerber / vrtání)."
                                   + (" " + reasons if reasons else ""), 400)
        if name is None or (isinstance(name, str) and not name.strip()):
            name = prepared["boards"][0]["name"] or "Deska"
            auto_name = True
        job = self.create(name, "pcb", auto_name=auto_name, created_by=created_by)
        try:
            return self.apply_import(job["id"], prepared)
        except BaseException:
            try:
                self.delete(job["id"])
            except Exception:  # noqa: BLE001
                log.warning("could not remove job %s after a failed import", job["id"])
            raise

    # ---- JQ-05: an upload that belongs to a board already in the job ------------------------
    @staticmethod
    def _plain_name(n) -> str:
        """"x.zip/gerber/blink-F_Cu (2).gbr" -> "blink-f_cu.gbr" (file names compared across uploads)."""
        base = str(n or "").replace("\\", "/").split("/")[-1]
        stem, ext = os.path.splitext(base)
        stem = re.sub(r" \(\d+\)$", "", stem)
        return (stem + ext).casefold()

    @staticmethod
    def _roles_of(files: dict, drills) -> set[str]:
        return {r for r in BOARD_ROLES if files.get(r)} | ({"drills"} if drills else set())

    def import_matches(self, job_id: str, prepared: dict) -> list[dict]:
        """Boards of the job the upload probably belongs to (JQ-05): the same project name, the same
        file names, or an incomplete board whose missing roles the upload brings (and nothing else).
        [{"board_id", "board_name", "reasons": [same_name|same_files|missing_roles], "fills": [roles the
        board lacks], "overlap": [roles it already has], "suggested": "fill"|"replace"}], best first."""
        if not prepared.get("boards"):
            return []
        names = prepared.get("names") or {}
        up_roles: set[str] = set()
        up_names: set[str] = set()
        up_projects: set[str] = set()
        for pb in prepared["boards"]:
            up_roles |= self._roles_of(pb["files"], pb["drills"])
            up_projects.add(str(pb.get("name") or "").strip().casefold())
            for x in [pb["files"].get(r) for r in BOARD_ROLES] + [d["path"] for d in pb["drills"]]:
                if x:
                    up_names.add(self._plain_name(names.get(str(x), Path(x).name)))
        up_projects.discard("")
        meta = self.get(job_id)
        out = []
        for b in meta.get("boards") or []:
            if b.get("copy_of"):
                continue
            f = b["files"]
            have = self._roles_of(f, f.get("drills"))
            fills, overlap = sorted(up_roles - have), sorted(up_roles & have)
            reasons = []
            if b.get("name") and str(b["name"]).strip().casefold() in up_projects:
                reasons.append("same_name")
            if up_names & {self._plain_name(r["name"]) for r in self._board_recs(b)}:
                reasons.append("same_files")
            missing = {"front", "outline"} - have
            if fills and missing and not overlap:
                reasons.append("missing_roles")
            if not reasons:
                continue
            score = 4 * ("same_files" in reasons) + 2 * ("same_name" in reasons) + ("missing_roles" in reasons)
            out.append((score, {"board_id": b["id"], "board_name": b.get("name") or b["id"], "reasons": reasons,
                                "fills": fills, "overlap": overlap, "suggested": "fill" if fills else "replace"}))
        out.sort(key=lambda x: -x[0])
        return [m for _, m in out]

    def apply_import(self, job_id: str, prepared: dict, mode: str = "new", target: str | None = None) -> dict:
        """Move the classified files of an upload into the job as new boards (+ unassigned files).
        mode "fill" / "replace" + `target` (JQ-05): the files go into the existing board `target` instead –
        "fill" only takes the roles the board lacks (the rest is listed as unused), "replace" swaps the
        board's files of every role the upload brings (the old ones become unassigned); the board keeps
        its name, placement and copies."""
        if mode not in IMPORT_MODES or mode == "ask":
            raise core.ActionError("invalid_mode", "mode: new | fill | replace.", 400)
        if mode != "new" and prepared["boards"]:
            return self._apply_into_board(job_id, prepared, mode, target)
        with self._lock:
            if not (self.root / check_job_id(job_id) / "meta.json").is_file():
                raise core.ActionError("job_not_found", "Job neexistuje.", 404)
            meta = self._read(job_id)
            self._editable(meta)
            designs = [b for b in meta["boards"] if not b.get("copy_of")]
            if len(designs) + len(prepared["boards"]) > MAX_BOARDS:
                raise core.ActionError("too_many_boards", "Job může mít nejvýš %d desek." % MAX_BOARDS, 400)
            if not prepared["boards"] and not prepared["ignored"]:
                raise core.ActionError("no_files", "Žádný soubor k importu.", 400)
            inp = self.root / job_id / "input"
            taken_names = {u["name"] for u in meta["unassigned"]}
            for b in meta["boards"]:
                taken_names.update(r["name"] for r in self._board_recs(b))
            names = prepared.get("names") or {}

            def uniq_name(n: str) -> str:
                n = n or "soubor"
                cand, i = n, 2
                while cand in taken_names:
                    cand = "%s (%d)" % (n, i)
                    i += 1
                taken_names.add(cand)
                return cand

            def take(path: Path, sub: str, extra=None) -> dict:
                d = inp / sub
                d.mkdir(exist_ok=True)
                disp = uniq_name(names.get(str(path), path.name))
                base = safe_basename(disp)
                stem, ext = os.path.splitext(base)
                dest, i = d / base, 2
                while dest.exists():
                    dest = d / ("%s_%d%s" % (stem, i, ext))
                    i += 1
                os.replace(path, dest)
                rec = {"name": disp, "file": "%s/%s" % (sub, dest.name), "size": dest.stat().st_size}
                return rec | (extra or {})

            added = []
            for pb in prepared["boards"]:
                meta["board_seq"] = int(meta.get("board_seq") or 0) + 1
                bid = "b%d" % meta["board_seq"]
                files = {r: take(pb["files"][r], bid) if pb["files"].get(r) else None for r in BOARD_ROLES}
                files["drills"] = [take(d["path"], bid, {"kind": d["kind"]}) for d in pb["drills"]]
                try:
                    bname = core.sanitize_job_name(pb.get("name") or "")
                except core.ActionError:
                    bname = "Deska %d" % (len(meta["boards"]) + 1)
                bname = _unique_board_name(meta, bname)
                b = {"id": bid, "name": bname, "rev": 1, "files": files, "size": pb.get("size"),
                     "placement": self._next_placement(meta, pb.get("size")), "drill_sizes": pb.get("drill_sizes"),
                     "problems": pb.get("problems") or [], "checks": pb.get("checks")}
                meta["boards"].append(b)
                added.append(bid)
            for ig in prepared["ignored"]:
                p = ig.get("path")
                if p is not None and Path(p).suffix.lower() in KEEP_UNASSIGNED_EXT and Path(p).is_file():
                    meta["unassigned"].append(take(Path(p), "unassigned", {"reason": ig["reason"]}))
            meta["import_report"] = {
                "ignored": [{"name": i["name"], "reason": i["reason"]} for i in prepared["ignored"]][:500],
                "messages": list(prepared.get("messages") or [])[:200],
                "boards": added, "ts": time.time()}
            if meta.get("name_auto") and added:
                first = next(b for b in meta["boards"] if b["id"] == added[0])
                meta["name"] = first["name"]
            meta["drill_sizes"] = self._job_drill_sizes(meta)
            self._invalidate(meta)
            self._write(meta)
            pub = self._public(meta)
        pub["added_boards"] = added
        return pub

    def _apply_into_board(self, job_id: str, prepared: dict, mode: str, target) -> dict:
        with self._lock:
            if not (self.root / check_job_id(job_id) / "meta.json").is_file():
                raise core.ActionError("job_not_found", "Job neexistuje.", 404)
            meta = self._read(job_id)
            self._editable(meta)
            b = self._design(meta, target)
            f = b["files"]
            names = prepared.get("names") or {}
            label = {"front": "přední měď", "back": "zadní měď", "outline": "obrys", "drills": "vrtání"}
            # the files of the upload by role (several boards of one upload are merged; the first wins)
            new_roles: dict = {}
            new_drills: list = []
            spare: list = []  # [(path, reason)] files of the upload the board does not take
            for pb in prepared["boards"]:
                for r in BOARD_ROLES:
                    p = pb["files"].get(r)
                    if not p:
                        continue
                    if r in new_roles:
                        spare.append((p, "%s už je v nahraných souborech" % label[r]))
                    else:
                        new_roles[r] = p
                new_drills += pb["drills"]
            have_kinds = {d.get("kind") or guess_drill_kind(d["name"]) for d in f["drills"]}
            why = "Nahrazeno novým souborem"
            olds: list = []
            changed: list = []
            for r, p in new_roles.items():
                if mode == "fill" and f.get(r):
                    spare.append((p, "deska %s už má %s – pro výměnu zvol „Nahradit soubory desky“" % (b["name"], label[r])))
                    continue
                if f.get(r):
                    olds.append(f[r])
                f[r] = {"_path": p}
                changed.append(r)
            if new_drills:
                if mode == "replace":
                    olds += f["drills"]
                    f["drills"] = [{"_path": d["path"], "kind": d["kind"]} for d in new_drills]
                    changed.append("drills")
                else:
                    # fill: a drill file of a kind the board does not have yet (PTH + forgotten NPTH)
                    covered = have_kinds | ({"pth", "npth"} if "mixed" in have_kinds else set())
                    take_d = new_drills if not f["drills"] else \
                        [d for d in new_drills if d["kind"] in ("pth", "npth") and d["kind"] not in covered]
                    for d in new_drills:
                        if not any(d is t for t in take_d):
                            spare.append((d["path"], "deska %s už má vrtání – pro výměnu zvol „Nahradit soubory desky“" % b["name"]))
                    if take_d:
                        f["drills"] = f["drills"] + [{"_path": d["path"], "kind": d["kind"]} for d in take_d]
                        changed.append("drills")
            for o in olds:
                meta["unassigned"].append({k: o[k] for k in ("name", "file", "size") if k in o} | {"reason": why})
            inp = self.root / job_id / "input"
            taken_names = {u["name"] for u in meta["unassigned"]}
            for x in meta["boards"]:
                taken_names.update(r["name"] for r in self._board_recs(x) if "name" in r)

            def take(path: Path, sub: str, extra=None) -> dict:
                d = inp / sub
                d.mkdir(exist_ok=True)
                disp = n0 = names.get(str(path), path.name)
                i = 2
                while disp in taken_names:
                    stem, ext = os.path.splitext(n0)
                    disp, i = "%s (%d)%s" % (stem, i, ext), i + 1
                taken_names.add(disp)
                base = safe_basename(disp)
                stem, ext = os.path.splitext(base)
                dest, i = d / base, 2
                while dest.exists():
                    dest, i = d / ("%s_%d%s" % (stem, i, ext)), i + 1
                os.replace(path, dest)
                return {"name": disp, "file": "%s/%s" % (sub, dest.name), "size": dest.stat().st_size} | (extra or {})

            for r in BOARD_ROLES:
                if f.get(r) and "_path" in f[r]:
                    f[r] = take(Path(f[r]["_path"]), b["id"])
            f["drills"] = [take(Path(d["_path"]), b["id"], {"kind": d["kind"] if d["kind"] in DRILL_KINDS else "mixed"})
                           if "_path" in d else d for d in f["drills"]]
            ignored = [{"path": Path(p), "name": names.get(str(p), Path(p).name), "reason": why_} for p, why_ in spare]
            ignored += list(prepared["ignored"])
            for ig in ignored:
                p = ig.get("path")
                if p is not None and Path(p).suffix.lower() in KEEP_UNASSIGNED_EXT and Path(p).is_file():
                    meta["unassigned"].append(take(Path(p), "unassigned", {"reason": ig["reason"]}))
            if meta["boards"][0] is b:  # the legacy per-role view must not point at a replaced file
                for r in PCB_INPUTS:
                    li = meta["inputs"].get(r)
                    if li and not any(c["file"] == li.get("file") for c in self._board_recs(b)):
                        del meta["inputs"][r]
            meta["import_report"] = {
                "ignored": [{"name": i["name"], "reason": i["reason"]} for i in ignored][:500],
                "messages": list(prepared.get("messages") or [])[:200],
                "boards": [], "into": {"board": b["id"], "name": b["name"], "mode": mode, "roles": changed},
                "ts": time.time()}
            self._touch_board(meta, b)
            self._write(meta)
        pub = self._remeasure(job_id, b["id"])
        pub["added_boards"] = []
        pub["into_board"] = {"board": b["id"], "name": b["name"], "mode": mode, "roles": changed}
        return pub

    @staticmethod
    def _board_recs(b: dict) -> list[dict]:
        f = b["files"]
        return [f[r] for r in BOARD_ROLES if f.get(r)] + list(f["drills"])

    def delete_board(self, job_id: str, board_id: str) -> dict:
        with self._lock:
            meta = self._read(job_id)
            self._editable(meta)
            b = self._board(meta, board_id)
            meta["boards"].remove(b)
            if b.get("copy_of"):  # the remaining copies keep their numbers 2, 3, ...
                for i, c in enumerate(_copies(meta, b["copy_of"]), start=2):
                    c["copy_index"] = i
            else:  # a design takes its copies with it
                meta["boards"] = [c for c in meta["boards"] if c.get("copy_of") != board_id]
            recs = self._board_recs(b)
            files = {r["file"] for r in recs}
            meta["inputs"] = {k: v for k, v in meta["inputs"].items() if v.get("file") not in files}
            meta["unassigned"] = [u for u in meta["unassigned"] if not u["file"].startswith(board_id + "/")]
            gone = [f for f in files if not self._file_referenced(meta, f)]
            meta["drill_sizes"] = self._job_drill_sizes(meta)
            self._invalidate(meta)
            self._write(meta)
            pub = self._public(meta)
        for f in gone:
            self._unlink_input(job_id, f)
        d = self.root / job_id / "input" / board_id
        if d.is_dir() and not d.is_symlink() and not any(u["file"].startswith(board_id + "/") for u in meta["unassigned"]):
            shutil.rmtree(d, ignore_errors=True)
        self._drop_previews(job_id, "board-%s-" % board_id)
        return pub

    def rename_board(self, job_id: str, board_id: str, name) -> dict:
        name = core.sanitize_job_name(name)
        with self._lock:
            meta = self._read(job_id)
            self._editable(meta)
            self._design(meta, board_id)["name"] = name
            self._write(meta)
            return self._public(meta)

    def assign_roles(self, job_id: str, board_id: str, assignments) -> dict:
        """Manual role fixes: [{"name": original name, "role": front|back|outline|drill|ignore,
        "kind"?: pth|npth|mixed}]. A file is looked up in the board and among the unassigned files;
        a file it pushes out of a role slot becomes unassigned. Blocking (re-measures the board)."""
        if not isinstance(assignments, list) or not assignments or len(assignments) > 500:
            raise core.ActionError("invalid_assignments", "assignments: neprázdný seznam {name, role}.", 400)
        for a in assignments:
            if not isinstance(a, dict) or not isinstance(a.get("name"), str) or a.get("role") not in ASSIGN_ROLES \
                    or (a.get("kind") is not None and a.get("kind") not in DRILL_KINDS) or set(a) - {"name", "role", "kind"}:
                raise core.ActionError("invalid_assignments",
                                       "Přiřazení: {name, role: front|back|outline|drill|ignore, kind?: pth|npth|mixed}.", 400)
        with self._lock:
            meta = self._read(job_id)
            self._editable(meta)
            b = self._design(meta, board_id)
            f = b["files"]

            def pop(name: str) -> dict:
                for r in BOARD_ROLES:
                    if f.get(r) and f[r]["name"] == name:
                        rec, f[r] = f[r], None
                        return rec
                for lst in (f["drills"], meta["unassigned"]):
                    for rec in lst:
                        if rec["name"] == name:
                            lst.remove(rec)
                            return rec
                raise core.ActionError("file_not_found", "Soubor %s v desce ani mezi nepřiřazenými soubory není." % name, 400)

            for a in assignments:
                rec = pop(a["name"])
                plain = {k: rec[k] for k in ("name", "file", "size") if k in rec}
                role = a["role"]
                if role in BOARD_ROLES:
                    if f.get(role):
                        meta["unassigned"].append(dict(f[role], reason="Nahrazeno ručním přiřazením"))
                    f[role] = plain
                elif role == "drill":
                    f["drills"].append(dict(plain, kind=a.get("kind") or rec.get("kind") or guess_drill_kind(rec["name"])))
                else:
                    meta["unassigned"].append(dict(plain, reason="Ručně vyřazeno"))
            if meta["boards"] and meta["boards"][0] is b:  # keep the legacy per-role view consistent
                for role in PCB_INPUTS:
                    i = meta["inputs"].get(role)
                    cur = [f["drills"][0]] if role == "drill" and f["drills"] else ([f[role]] if role != "drill" and f.get(role) else [])
                    if i and not any(c["file"] == i.get("file") for c in cur):
                        del meta["inputs"][role]
            self._touch_board(meta, b)
            self._write(meta)
        return self._remeasure(job_id, board_id)

    BOARD_FILE_ROLES = ("front", "back", "outline", "pth", "npth")

    def replace_board_file(self, job_id: str, board_id: str, role: str, src, original: str, size: int) -> dict:
        """One file for one role of one board (POST /boards/{id}/files/{role}: "změnit" in the page).
        role: front | back | outline | pth | npth. The file it replaces (and for pth / npth every
        drill file of that kind, a "mixed" one for pth) becomes unassigned. `src` = streamed temp file
        (moved into the job). Blocking (re-measures the board)."""
        if role not in self.BOARD_FILE_ROLES:
            raise core.ActionError("invalid_role", "Role souboru: front | back | outline | pth | npth", 400)
        drill = role in ("pth", "npth")
        exts = core.DRILL_EXT + (".txt",) if drill else tuple(e for e in KEEP_UNASSIGNED_EXT if e not in core.DRILL_EXT)
        name = clean_display_name(original).split("/")[-1]
        if not name or os.path.splitext(name)[1].lower() not in exts:
            raise core.ActionError("invalid_file", "Soubor %s sem nepatří – očekávám %s." % (
                name or "?", ", ".join(core.DRILL_EXT) if drill else "Gerber (.gbr, .gtl, .gko …)"), 400)
        if size <= 0:
            raise core.ActionError("empty_file", "Soubor je prázdný.", 400)
        with self._lock:
            if not (self.root / check_job_id(job_id) / "meta.json").is_file():
                raise core.ActionError("job_not_found", "Job neexistuje.", 404)
            meta = self._read(job_id)
            self._editable(meta)
            b = self._design(meta, board_id)
            f = b["files"]
            taken = {u["name"] for u in meta["unassigned"]}
            for x in meta["boards"]:
                taken.update(r["name"] for r in self._board_recs(x))
            disp, i = name, 2
            while disp in taken:
                stem, ext = os.path.splitext(name)
                disp, i = "%s (%d)%s" % (stem, i, ext), i + 1
            d = self.root / job_id / "input" / b["id"]
            d.mkdir(exist_ok=True)
            base = safe_basename(disp)
            stem, ext = os.path.splitext(base)
            dest, i = d / base, 2
            while dest.exists():
                dest, i = d / ("%s_%d%s" % (stem, i, ext)), i + 1
            os.replace(src, dest)
            rec = {"name": disp, "file": "%s/%s" % (b["id"], dest.name), "size": size}
            why = "Nahrazeno novým souborem"
            if drill:
                kinds = ("pth", "mixed") if role == "pth" else ("npth",)
                keep = []
                for x in f["drills"]:
                    if (x.get("kind") or guess_drill_kind(x["name"])) in kinds:
                        meta["unassigned"].append({k: x[k] for k in ("name", "file", "size") if k in x} | {"reason": why})
                    else:
                        keep.append(x)
                f["drills"] = keep + [dict(rec, kind=role)]
            else:
                if f.get(role):
                    meta["unassigned"].append(dict(f[role], reason=why))
                f[role] = rec
            if meta["boards"][0] is b:  # the legacy per-role view must not point at a replaced file
                for r in PCB_INPUTS:
                    inp = meta["inputs"].get(r)
                    if inp and not any(c["file"] == inp.get("file") for c in self._board_recs(b)):
                        del meta["inputs"][r]
            self._touch_board(meta, b)
            self._write(meta)
        return self._remeasure(job_id, board_id)

    # ---- layout / options -------------------------------------------------------------------
    def _layout_input(self, meta: dict) -> list[dict]:
        out = []
        for b in meta["boards"]:
            r = _resolved(meta, b)
            p, sz = b["placement"], r.get("size")
            out.append({"id": b["id"], "name": r["name"], "size": sz, "placement": dict(p),
                        "w": sz["w"] if sz else None, "h": sz["h"] if sz else None,
                        "x": p["x"], "y": p["y"], "rot": p["rot"]})
        return out

    def _layout_messages(self, meta: dict) -> list:
        panel = _pcbcam_module("panel")
        if panel is None or not hasattr(panel, "check_layout"):
            return []
        boards = [b for b in self._layout_input(meta) if b["size"]]
        obst = self._stock_obstacles(meta)
        kw = {"obstacles": obst} if obst and "obstacles" in _params_of(panel.check_layout) else {}
        try:
            msgs = panel.check_layout(boards, meta.get("stock"), spacing=meta.get("spacing") or 2.0, **kw)
        except Exception as e:  # noqa: BLE001
            log.warning("check_layout failed: %s", e)
            return [{"level": "warning", "code": "layout_check_failed", "message": "Kontrola rozmístění selhala: %s" % e}]
        return json.loads(json.dumps(list(msgs or []), default=str))

    # ---- reused stock (cuprextit) ----------------------------------------------------------
    def _stock_obstacles(self, meta: dict, rec: dict | None = None) -> list[dict] | None:
        """Used areas of the job's stock ("used" mode) that are in the way: every area of other jobs
        (used or maybe). Areas of this job itself are not – after a stopped run the same job may cut the
        same place again. None when the job is not on a reused stock."""
        if meta.get("type") != "pcb" or meta.get("stock_mode") != "used":
            return None
        rec = rec or self.stocks.raw(meta.get("stock_id"))
        if not rec:
            return None
        return [{k: a.get(k) for k in ("x0", "y0", "x1", "y1", "kind", "label", "job_name")}
                for a in rec.get("areas") or [] if a.get("job_id") != meta.get("id")]

    def _obstacle_kw(self, meta: dict, fn) -> dict:
        obst = self._stock_obstacles(meta)
        return {"obstacles": obst} if obst and "obstacles" in _params_of(fn) else {}

    def _stock_public(self, meta: dict) -> tuple[dict | None, str | None]:
        """(stock_info, stock_problem) for the page: the reused stock with its used areas (own = areas of
        this job) / why the job cannot be generated on it."""
        mode = meta.get("stock_mode")
        if mode != "used":
            return ({"mode": mode} if mode else None), None
        rec = self.stocks.raw(meta.get("stock_id"))
        if rec is None:
            return {"mode": "used", "id": meta.get("stock_id"), "missing": True}, \
                "Vybraný cuprextit už v evidenci není – v kroku 3 vyber jiný nebo nový."
        pub = self.stocks.public(rec)
        for a in pub["areas"]:
            a["own"] = a.get("job_id") == meta.get("id")
        info = dict(pub, mode="used")
        problem = None
        if rec["status"] != "active":
            problem = "Cuprextit %s je vyřazený – v kroku 3 vyber jiný nebo nový." % rec["name"]
        elif meta.get("double_sided"):
            problem = ("Oboustrannou desku zatím nejde frézovat na rozpracovaném cuprextitu (při otáčení by se musel "
                       "odlepit a posunul by se počátek) – v kroku 3 zvol „Nový cuprextit“.")
        elif meta.get("stock") and (abs(float(meta["stock"]["w"]) - rec["w"]) > 1e-6
                                    or abs(float(meta["stock"]["h"]) - rec["h"]) > 1e-6):
            problem = "Rozměr cuprextitu neodpovídá evidenci – v kroku 3 ho vyber znovu."
        return info, problem

    def on_run_ended(self, run: dict) -> dict | None:
        """A machine run ended (history `history_run_ended` {run}): when the run's SD file was sent with
        a stock plan, record the areas on the stock (completed -> used, else maybe). Idempotent – the
        history publishes the same run again when it learns more. Never raises."""
        try:
            if not isinstance(run, dict) or run.get("result") not in ("completed", "aborted", "alarm", "disconnected"):
                return None
            fname = os.path.basename(str(run.get("file") or ""))
            job_id = run.get("job_id") if isinstance(run.get("job_id"), str) and JOB_ID_RE.match(run["job_id"]) else None
            if not job_id and fname:
                job_id = self.find_job_by_sd_name(fname)
            if not job_id or not fname:
                return None
            with self._lock:
                try:
                    meta = self._read(job_id)
                except core.ActionError:
                    return None
            up = None
            for u in reversed(meta.get("uploads") or []):
                if u.get("file") == fname or os.path.basename(str(u.get("remote") or "")) == fname:
                    up = u
                    break
            plan = up.get("stock_plan") if up else None
            if not isinstance(plan, dict):
                return None
            return self.stocks.record_run(plan, job_id=job_id, job_name=meta.get("name"), program_rev=up.get("program_rev"),
                                          run_id=run.get("id"), result=run["result"], by=_user_or_none(up.get("by")))
        except Exception:  # noqa: BLE001 - statistics of the stock must never break the hub
            log.exception("stock evidence: could not apply run %s", (run or {}).get("id") if isinstance(run, dict) else run)
            return None

    def set_layout(self, job_id: str, body: dict) -> dict:
        """{"stock"?: {"w","h"}|null, "placements"?: {board_id: {"x","y","rot"}}, "spacing"?: mm,
        "stock_mode"?: null|"new"|"used", "stock_id"?: id of an active stock (with "used")}.
        "used" takes the size of the stock record; its size cannot be changed while the mode is "used"."""
        if set(body) - {"stock", "placements", "spacing", "stock_mode", "stock_id"}:
            raise core.ActionError("invalid_layout", "Rozmístění: stock, placements, spacing, stock_mode, stock_id.", 400)
        placements = body.get("placements", {})
        if not isinstance(placements, dict):
            raise core.ActionError("invalid_layout", "placements: {id desky: {x, y, rot}}.", 400)
        clean = {bid: validate_placement(p) for bid, p in placements.items()}
        stock = validate_stock(body["stock"]) if "stock" in body else None
        spacing = validate_spacing(body["spacing"]) if body.get("spacing") is not None else None
        mode_given = "stock_mode" in body
        mode = body.get("stock_mode")
        if mode_given and mode is not None and mode not in STOCK_MODES:
            raise core.ActionError("invalid_stock_mode", "stock_mode: null, \"new\" nebo \"used\".", 400)
        rec = None
        if mode == "used":
            rec = self.stocks.raw(body.get("stock_id"))
            if rec is None:
                raise core.ActionError("stock_not_found", "Cuprextit v evidenci není (možná ho někdo smazal).", 404)
            if rec["status"] != "active":
                raise core.ActionError("stock_retired", "Cuprextit %s je vyřazený – vyber jiný nebo nový." % rec["name"], 409)
        elif "stock_id" in body and body["stock_id"] is not None:
            raise core.ActionError("invalid_layout", "stock_id jen se stock_mode \"used\".", 400)
        with self._lock:
            meta = self._read(job_id)
            self._editable(meta)
            for bid, p in clean.items():
                self._board(meta, bid)["placement"] = p
            if mode_given:
                meta["stock_mode"] = mode
                meta["stock_id"] = rec["id"] if rec else None
                if rec:
                    meta["stock"] = {"w": rec["w"], "h": rec["h"]}
                elif mode == "new" and "stock" not in body and not meta.get("stock"):
                    d = self.stocks.default_size()
                    meta["stock"] = {"w": d["w"], "h": d["h"]}
            if "stock" in body and meta.get("stock_mode") == "used":
                if stock != meta.get("stock"):
                    raise core.ActionError("stock_fixed", "Rozměr rozpracovaného cuprextitu nejde změnit – "
                                           "pro jiný rozměr zvol „Nový cuprextit“.", 409)
            elif "stock" in body:
                meta["stock"] = stock
            if spacing is not None:
                meta["spacing"] = spacing
            self._invalidate(meta)
            self._write(meta)
            pub = self._public(meta)
        pub["layout_messages"] = self._layout_messages(meta)
        return pub

    def auto_layout(self, job_id: str, body: dict) -> dict:
        """pcbcam.panel.auto_arrange over the boards with a known size; {"stock"?, "spacing"?, "allow_rotate"?}."""
        panel = _require_module("panel")
        if set(body) - {"stock", "spacing", "allow_rotate"}:
            raise core.ActionError("invalid_layout", "Automatické rozmístění: stock, spacing, allow_rotate.", 400)
        allow_rotate = core.validate_bool(body.get("allow_rotate", True), "allow_rotate")
        stock_given = "stock" in body
        stock = validate_stock(body.get("stock")) if stock_given else None
        with self._lock:
            meta = self._read(job_id)
            self._editable(meta)
            if stock_given and meta.get("stock_mode") == "used":
                if stock != meta.get("stock"):
                    raise core.ActionError("stock_fixed", "Rozměr rozpracovaného cuprextitu nejde změnit – "
                                           "pro jiný rozměr zvol „Nový cuprextit“.", 409)
            elif stock_given:
                meta["stock"] = stock
            spacing = validate_spacing(body.get("spacing"), meta.get("spacing") or DEFAULT_SPACING_MM)
            meta["spacing"] = spacing
            sizes = self._sizes(meta)
            if not sizes:
                raise core.ActionError("no_sizes", "Rozměry desek nejsou známé – nahraj obrys (Edge.Cuts).", 400)
            try:
                res = panel.auto_arrange(sizes, meta["stock"], spacing=spacing, allow_rotate=allow_rotate,
                                         **self._obstacle_kw(meta, panel.auto_arrange))
            except (ValueError, TypeError) as e:
                raise core.ActionError("layout_failed", "Automatické rozmístění selhalo: %s" % e, 400) from None
            fits = bool((res or {}).get("fits"))
            if fits:  # does not fit: keep the previous placements (only stock / spacing change)
                for bid, p in ((res or {}).get("placements") or {}).items():
                    b = next((x for x in meta["boards"] if x["id"] == bid), None)
                    if b is not None:
                        b["placement"] = validate_placement({k: p.get(k, 0) for k in ("x", "y", "rot")})
            self._invalidate(meta)
            self._write(meta)
            pub = self._public(meta)
        pub["fits"] = fits
        pub["overflow"] = list((res or {}).get("overflow") or [])
        pub["layout_messages"] = self._layout_messages(meta)
        return pub

    @staticmethod
    def _sizes(meta: dict) -> list[dict]:
        out = []
        for b in meta["boards"]:
            sz = _resolved(meta, b).get("size")
            if sz:
                out.append({"id": b["id"], "w": sz["w"], "h": sz["h"]})
        return out

    def set_copies(self, job_id: str, board_id: str, count) -> dict:
        """Number of pieces of one design (the board + its copies), 1..MAX_COPIES. New copies are
        placed automatically: with a stock size every board is auto-arranged (if they do not fit, the
        best layout is saved anyway with the boards that do not fit right of the stock, "fits" is false
        and "overflow" lists them), without one they go in a row right of the last
        board. Fewer pieces remove the highest-numbered copies. Returns the job + fits + layout_messages."""
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_COPIES:
            raise core.ActionError("invalid_count", "Počet kusů: celé číslo 1 až %d (např. 4)." % MAX_COPIES, 400)
        panel = _pcbcam_module("panel")
        fits = None
        overflow = []
        rearranged = False
        with self._lock:
            meta = self._read(job_id)
            self._editable(meta)
            b = self._design(meta, board_id)
            copies = _copies(meta, board_id)
            cur = 1 + len(copies)
            if len(meta["boards"]) - cur + count > MAX_INSTANCES:
                raise core.ActionError("too_many_boards", "Na jednom polotovaru může být nejvýš %d desek." % MAX_INSTANCES,
                                       400)
            if count < cur:
                drop = {c["id"] for c in copies[count - 1:]}
                meta["boards"] = [x for x in meta["boards"] if x["id"] not in drop]
            elif count > cur:
                for i in range(cur + 1, count + 1):
                    meta["board_seq"] = int(meta.get("board_seq") or 0) + 1
                    p = self._next_placement(meta, b.get("size"))
                    p["rot"] = b["placement"]["rot"]
                    meta["boards"].append({
                        "id": "b%d" % meta["board_seq"], "name": "%s ×%d" % (b["name"], i), "copy_of": board_id,
                        "copy_index": i, "rev": b["rev"], "size": None, "drill_sizes": None, "placement": p,
                        "files": {"front": None, "back": None, "outline": None, "drills": []}})
                sizes = self._sizes(meta)
                # V6-07: the boards already placed (dragged by hand) stay; new copies go into free space
                placed_free = False
                new_ids = {x["id"] for x in meta["boards"] if x.get("copy_of") == board_id
                           and int(x.get("copy_index") or 0) > cur}
                size = b.get("size")
                if meta.get("stock") and size and size.get("w") and size.get("h"):
                    spacing = meta.get("spacing") if meta.get("spacing") is not None else DEFAULT_SPACING_MM
                    rects = []
                    for x in meta["boards"]:
                        if x["id"] in new_ids:
                            continue
                        sz = _rotated_size(_resolved(meta, x).get("size"), x["placement"]["rot"])
                        if sz:
                            rects.append((x["placement"]["x"], x["placement"]["y"], sz["w"], sz["h"]))
                    rot0 = int(b["placement"].get("rot") or 0)
                    got = {}
                    # a layout that is already broken (overlap / outside the stock / on a used area of a
                    # reused stock) is arranged anew; the used areas are kept free like placed boards
                    blocked = [(a["x0"], a["y0"], a["x1"] - a["x0"], a["y1"] - a["y0"])
                               for a in self._stock_obstacles(meta) or []]
                    ok_layout = _layout_ok(rects, meta["stock"], float(spacing)) and not any(
                        _rects_hit(r, o) for r in rects for o in blocked)
                    rects = rects + blocked
                    for x in meta["boards"] if ok_layout else []:
                        if x["id"] not in new_ids:
                            continue
                        p = _place_free(rects, float(size["w"]), float(size["h"]), [rot0, (rot0 + 90) % 360],
                                        meta["stock"], float(spacing))
                        if p is None:
                            break
                        got[x["id"]] = p
                        sz = _rotated_size(size, p["rot"])
                        rects.append((p["x"], p["y"], sz["w"], sz["h"]))
                    if len(got) == len(new_ids):
                        for x in meta["boards"]:
                            if x["id"] in got:
                                x["placement"] = validate_placement(got[x["id"]])
                        placed_free = True  # fits: from the layout check of the whole stock
                if not placed_free and meta.get("stock") and sizes and panel is not None and hasattr(panel, "auto_arrange"):
                    spacing = meta.get("spacing") or DEFAULT_SPACING_MM
                    try:
                        res = panel.auto_arrange(sizes, meta["stock"], spacing=spacing, allow_rotate=True,
                                                 **self._obstacle_kw(meta, panel.auto_arrange))
                    except (ValueError, TypeError) as e:
                        log.warning("auto_arrange for copies failed: %s", e)
                        res = None
                    if res:
                        rearranged = True
                        for bid, p in (res.get("placements") or {}).items():
                            x = next((y for y in meta["boards"] if y["id"] == bid), None)
                            if x is not None:
                                x["placement"] = validate_placement({k: p.get(k, 0) for k in ("x", "y", "rot")})
                        fits = bool(res.get("fits"))
                        overflow = list(res.get("overflow") or [])
            if count != cur:
                self._invalidate(meta)
                self._write(meta)
            pub = self._public(meta)
        msgs = self._layout_messages(meta)
        pub["layout_messages"] = msgs
        pub["fits"] = fits if fits is not None else not any(m.get("level") == "error" for m in msgs)
        pub["overflow"] = overflow
        pub["rearranged"] = rearranged  # V6-07: the new copies did not fit beside the others -> all re-arranged
        return pub

    @staticmethod
    def selection_outdated(meta: dict) -> bool:
        """True when the selection saved in the job (tools / drills / options) differs from the one
        the current result was generated with."""
        if meta.get("type") != "pcb" or not meta.get("result"):
            return False
        used = meta.get("result_selection")
        cur = meta.get("selection")
        if not isinstance(used, dict) or not isinstance(cur, dict):
            return False
        return any(cur.get(k) != used.get(k) for k in ("tools", "drills_available", "options"))

    @staticmethod
    def selection_changes(meta: dict) -> list[str]:
        """Keys of the selection (tools / drills_available / options) that differ from the one the
        current result was generated with ([] when not outdated)."""
        if not JobStore.selection_outdated(meta):
            return []
        used, cur = meta.get("result_selection"), meta.get("selection")
        return [k for k in ("tools", "drills_available", "options") if cur.get(k) != used.get(k)]

    def set_selection(self, job_id: str, body: dict) -> dict:
        """POST /selection {"tools"?, "drills_available"?, "options"?}: the generation parameters are
        saved as soon as they change in the page (merged into the saved ones). The result is kept; when
        it was generated with other parameters the job is `outdated` (cannot be sent until generated
        again). Allowed while generating (the running generation uses its own copy)."""
        if not isinstance(body, dict) or not body or set(body) - {"tools", "drills_available", "options"}:
            raise core.ActionError("invalid_selection", "Výběr: tools, drills_available, options.", 400)
        with self._lock:
            meta = self._read(job_id)
            if meta["type"] != "pcb":
                raise core.ActionError("invalid_type", "Nástroje, vrtáky a volby má jen PCB job.", 400)
            old = meta.get("selection") or {}
            base = {k: old.get(k) for k in ("tools", "drills_available", "options") if old.get(k) is not None}
            if isinstance(body.get("options"), dict) and isinstance(base.get("options"), dict):
                body = dict(body, options=dict(base["options"], **body["options"]))
            sel = self.validate_generate(base | body)
            if meta.get("result") and not isinstance(meta.get("result_selection"), dict) and meta.get("selection"):
                meta["result_selection"] = meta["selection"]  # result of an older version: generated with it
            meta["selection"] = sel
            self._write(meta)
            return self._public(meta)

    def set_options(self, job_id: str, body: dict) -> dict:
        """{"double_sided"?: bool, "flip_axis"?: "x"|"y"}."""
        if not body or set(body) - {"double_sided", "flip_axis"}:
            raise core.ActionError("invalid_options", "Volby jobu: double_sided, flip_axis.", 400)
        ds = core.validate_bool(body["double_sided"], "double_sided") if "double_sided" in body else None
        fa = body.get("flip_axis")
        if "flip_axis" in body and fa not in FLIP_AXES:
            raise core.ActionError("invalid_flip_axis", "flip_axis: x | y.", 400)
        with self._lock:
            meta = self._read(job_id)
            self._editable(meta)
            if ds is not None:
                meta["double_sided"] = ds
            if fa is not None:
                meta["flip_axis"] = fa
            self._invalidate(meta)
            self._write(meta)
            return self._public(meta)

    # ---- previews (cached SVG / JSON in <job>/.preview) ---------------------------------------
    def _drop_previews(self, job_id: str, prefix: str, keep: Path | None = None) -> None:
        d = self.root / job_id / PREVIEW_DIR
        try:
            for p in d.iterdir():
                if p.name.startswith(prefix) and p != keep:
                    p.unlink()
        except OSError:
            pass

    @staticmethod
    def _key_hash(value) -> str:
        return hashlib.sha1(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:16]

    def _cached_svg(self, job_id: str, prefix: str, key, render, variant=None) -> Path:
        """<job>/.preview/<prefix><hash(key)>[-<hash(variant)>].svg, rendered once.
        `key` = what makes older previews stale (board revision, files, output mtime …); `variant` =
        views of the same data (layers, mirroring) that the page requests side by side. Only files of
        an older `key` are removed, never another variant of the current one (concurrent requests for
        several layer sets of one board must not delete each other's file before it is served).
        Rendering of one file is serialised by a per-file lock (no duplicate work, no torn writes)."""
        base = prefix + self._key_hash(key)
        name = base + ("-" + self._key_hash(variant) if variant is not None else "") + ".svg"
        d = self.job_dir(job_id) / PREVIEW_DIR
        p = d / name
        with self._preview_locks_guard:
            lk = self._preview_locks.setdefault(str(p), threading.Lock())
        with lk:
            if p.is_file() and not p.is_symlink():
                return p
            try:
                svg = render()
            except core.ActionError:
                raise
            except (PcbCamError, ValueError, OSError) as e:
                raise core.ActionError("preview_failed", "Náhled nejde vytvořit: %s" % e, 422) from None
            if not isinstance(svg, str) or _UNSAFE_SVG_RE.search(svg):
                raise core.ActionError("preview_unsafe", "Náhled obsahuje nepovolený obsah.", 500)
            try:
                d.mkdir(exist_ok=True)
                fd, tmp = tempfile.mkstemp(prefix=".svg-", suffix=".tmp", dir=d)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(svg)
                os.replace(tmp, p)
            except FileNotFoundError:
                raise core.ActionError("job_not_found", "Job mezitím někdo smazal.", 404) from None
        self._drop_stale_previews(job_id, prefix, base)
        return p

    def _drop_stale_previews(self, job_id: str, prefix: str, current: str) -> None:
        """Remove <prefix>*.svg previews that do not belong to the current key (`current` = name stem)."""
        d = self.root / job_id / PREVIEW_DIR
        try:
            for p in d.iterdir():
                n = p.name
                if n.startswith(prefix) and n.endswith(".svg") and not (n == current + ".svg" or n.startswith(current + "-")):
                    with self._preview_locks_guard:
                        self._preview_locks.pop(str(p), None)
                    try:
                        p.unlink()
                    except FileNotFoundError:
                        pass
        except OSError:
            pass

    @staticmethod
    def parse_layers(value) -> list[str]:
        if value is None or value == "":
            return list(PREVIEW_LAYERS)
        layers = [x.strip() for x in str(value).split(",") if x.strip()]
        if not layers or set(layers) - set(PREVIEW_LAYERS) or len(set(layers)) != len(layers):
            raise core.ActionError("invalid_layers", "layers: čárkou oddělené %s." % ", ".join(PREVIEW_LAYERS), 400)
        return layers

    def board_preview(self, job_id: str, board_id: str, layers=None, mirror_back: bool = False) -> Path:
        """Cached SVG of one board (pcbcam.preview.board_svg). Blocking: worker thread."""
        preview = _require_module("preview")
        layers = self.parse_layers(layers) if not isinstance(layers, list) else layers
        with self._lock:
            meta = self._read(job_id)
            b = self._board(meta, board_id)
            if b.get("copy_of"):  # a copy looks exactly like its design: one cached preview
                b = self._board(meta, b["copy_of"])
            files = self._abs_files(job_id, b)
            key = [b["rev"], b["files"]]
        if not _board_has_files(b):
            raise core.ActionError("no_inputs", "Deska nemá žádný soubor.", 404)
        return self._cached_svg(job_id, "board-%s-" % b["id"], key, lambda: preview.board_svg(
            files, layers=layers, normalize=True, mirror_back=bool(mirror_back)),
            variant=[layers, bool(mirror_back)])

    def board_info(self, job_id: str, board_id: str) -> dict:
        preview = _require_module("preview")
        with self._lock:
            meta = self._read(job_id)
            b = _resolved(meta, self._board(meta, board_id))
            files = self._abs_files(job_id, b)
        if not _board_has_files(b):
            raise core.ActionError("no_inputs", "Deska nemá žádný soubor.", 404)
        try:
            info = preview.board_info(files)
        except (PcbCamError, ValueError, OSError) as e:
            raise core.ActionError("preview_failed", "Rozměr desky nejde zjistit: %s" % e, 422) from None
        return json.loads(json.dumps(info, default=str))

    def output_preview(self, job_id: str, output: int) -> Path:
        """Cached SVG of a generated program (pcbcam.preview.gcode_svg, with the stock outline)."""
        preview = _require_module("preview")
        with self._lock:
            meta = self._read(job_id)
            path = self.gcode_path_of(meta, output)
            if path is None:
                raise core.ActionError("no_gcode", "Výstup č. %d neexistuje (job není vygenerovaný)." % (output + 1), 404)
            st = path.stat()
            stock = meta.get("stock")
            # JA-01: side B (bottom) shows the alignment pins the flipped board sits on
            res = meta.get("result") if isinstance(meta.get("result"), dict) else {}
            outs = _result_outputs(res) if meta["type"] == "pcb" else []
            side = str(outs[output].get("side") or "") if output < len(outs) else ""
            pins = [p for p in res.get("alignment_pins") or [] if isinstance(p, dict)] if side == "bottom" else []
            key = [path.name, st.st_size, st.st_mtime_ns, stock, meta.get("generate_finished"), pins]
        kw = {"pins": pins} if pins and "pins" in _params_of(preview.gcode_svg) else {}
        return self._cached_svg(job_id, "output-%d-" % output, key, lambda: preview.gcode_svg(str(path), stock=stock, **kw))

    # ---- repeat (clone) ---------------------------------------------------------------------
    def _copy_name(self, name: str) -> str:
        """Name of a copy: "blink (kopie)", "blink (kopie 2)" … (unique among the jobs)."""
        base = re.sub(r"\s*\(kopie(?: \d+)?\)$", "", name).strip() or name
        try:
            taken = {j.get("name") for j in self.list()}
        except Exception:  # noqa: BLE001
            taken = set()
        cand, i = "%s (kopie)" % base[:70], 2
        while cand in taken and i < 1000:
            cand, i = "%s (kopie %d)" % (base[:70], i), i + 1
        return cand

    def clone(self, job_id: str, *, name=None, created_by: dict | None = None, params=None) -> dict:
        """New job with the inputs, boards, layout, options and generation parameters of `job_id`
        (`params` overrides tools / drills_available / options). Blocking: worker thread."""
        with self._lock:
            src = self._read(job_id)
        if params is not None and not isinstance(params, dict):
            raise core.ActionError("invalid_params", "params: {tools, drills_available, options}.", 400)
        sel = src.get("selection") or None
        if params:
            base = {k: v for k, v in (sel or {}).items() if k in ("tools", "drills_available", "options")}
            sel = self.validate_generate(base | params)
        new_name = core.sanitize_job_name(name) if name is not None else self._copy_name(src["name"])
        job = self.create(new_name, src["type"], created_by=created_by)
        nid = job["id"]
        try:
            sdir, ddir = self.root / job_id / "input", self.root / nid / "input"
            for p in sorted(sdir.rglob("*")) if sdir.is_dir() else []:
                rel = p.relative_to(sdir)
                if p.is_symlink() or not p.is_file() or any(x.startswith(".") for x in rel.parts):
                    continue
                (ddir / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(p, ddir / rel)
            with self._lock:
                meta = self._read(nid)
                for k in ("inputs", "drill_sizes", "gcode_tools", "gcode_stats", "boards", "board_seq", "unassigned",
                          "stock", "double_sided", "flip_axis", "spacing", "import_report", "stock_mode", "stock_id"):
                    if k in src:
                        meta[k] = json.loads(json.dumps(src[k]))
                meta["selection"] = sel
                meta["cloned_from"] = job_id
                meta["status"] = "ready" if src["type"] == "gcode" and meta["inputs"].get("gcode") else "draft"
                self._write(meta)
                return self._public(meta)
        except BaseException:
            try:
                self.delete(nid)
            except Exception:  # noqa: BLE001
                log.warning("could not remove half-cloned job %s", nid)
            raise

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
            if not any(_board_has_files(b) for b in meta["boards"]):
                raise core.ActionError("no_inputs", "Nahraj aspoň jeden vstupní soubor (Gerber / vrtání).", 400)
            _info, problem = self._stock_public(meta)
            if problem:
                raise core.ActionError("stock_problem", problem, 409)
            meta.update(status="generating", selection=selection, result_selection=selection, error=None, result=None,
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
                _set_generate_duration(meta)
                self._write(meta)
        except Exception:  # noqa: BLE001
            log.warning("could not mark job %s as failed (it shows as interrupted)", job_id, exc_info=True)

    def _run_generate(self, job_id: str) -> dict:
        with self._lock:
            meta = self._read(job_id)
            d = self.job_dir(job_id)
        sel = meta.get("result_selection") or meta["selection"] or {}
        dropped_back = []
        boards = []
        for b in meta["boards"]:
            b = _resolved(meta, b)  # a copy: the files of its design at its own placement
            if not _board_has_files(b):
                continue
            f = self._abs_files(job_id, b)
            # original upload names (KiCad suffixes -F_Cu / -Edge_Cuts help to spot a file in the wrong slot)
            names = {}  # {absolute path: original name}
            for r in BOARD_ROLES:
                if b["files"].get(r):
                    names[f[r]] = b["files"][r]["name"]
            for rec, fd in zip(b["files"]["drills"], f["drills"]):
                names[fd["path"]] = rec["name"]
            back = f["back"]
            if back and not meta.get("double_sided") and f["front"]:
                # single-sided job: a back copper file (every KiCad export has B_Cu) is not used
                dropped_back.append("%s (%s)" % (b["files"]["back"]["name"], b["name"]))
                back = None
            boards.append({"id": b["id"], "name": b["name"], "front": f["front"], "back": back,
                           "outline": f["outline"], "drills": [fd["path"] for fd in f["drills"]],
                           "drill_kinds": [fd["kind"] for fd in f["drills"]], "input_names": names,
                           "placement": dict(b["placement"])})
        error = None
        result = None
        mode = meta.get("stock_mode") if meta.get("stock") else None
        rec = self.stocks.raw(meta.get("stock_id")) if mode == "used" else None
        extra = {}
        obst = self._stock_obstacles(meta, rec) if mode == "used" else None
        if obst and "obstacles" in _params_of(generate_job):
            extra["obstacles"] = obst
        try:
            res = _call_generate_job(
                d / "out", boards, stock=meta.get("stock"), double_sided=meta.get("double_sided", False),
                flip_axis=meta.get("flip_axis", "x"), spacing=meta.get("spacing"),
                output_name=core.sd_stem(meta["name"], fallback="deska"),
                tools=sel.get("tools") or None, options=sel.get("options"),
                drills_available=sel.get("drills_available"), library_path=str(self.library.path), **extra,
            )
            result = self._result_summary(res, d / "out")
            if mode in STOCK_MODES:
                # what the job cuts away: applied to the stock evidence when the run ends (on_run_ended)
                result["stock_plan"] = {
                    "mode": mode, "stock_id": rec["id"] if rec else None, "stock_name": rec["name"] if rec else None,
                    "stock": dict(meta["stock"], t=rec["t"]) if rec else dict(meta["stock"]),
                    "areas": json.loads(json.dumps(getattr(res, "used_areas", None) or [], default=str))}
            if dropped_back:
                result.setdefault("messages", []).append({
                    "level": "info", "code": "back_unused",
                    "message": "Zadní měď se nepoužila – jednostranná deska: %s. Pro obě strany zapni "
                               "oboustrannou desku v kroku 4." % ", ".join(dict.fromkeys(dropped_back))})
        except ValidationError as e:
            # input / G-code checks failed: the job stays "error" (cannot be sent) with every finding
            error = {"code": "validation", "message": str(e)[:MAX_LOG_CHARS], "stderr": "",
                     "messages": e.messages}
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
            _set_generate_duration(meta)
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

    def _result_summary(self, res, out_dir: Path) -> dict:
        """JSON-safe summary of a JobResult, with the outputs (one program per side) and their
        statistics (pcbcam.preview.gcode_stats). Blocking: runs in the generation worker."""
        d = json.loads(json.dumps(res.to_dict(), default=str))
        outs = d.get("outputs") or [{"file": d.get("gcode_path"), "side": None, "title": "Program"}]
        outputs = []
        for o in outs:
            f = Path(str(o.get("file") or ""))
            path = f if f.is_absolute() else out_dir / f
            if not f.name or not path.is_file():
                continue
            outputs.append({"file": path.name, "side": o.get("side"),  # None | "top" | "bottom"
                            "title": o.get("title") or "Program",
                            "tools": o.get("tools") if o.get("tools") is not None else d.get("tools"),
                            "size": path.stat().st_size, "stats": _gcode_stats(path),
                            "tool_order": _tool_order(path)})
        if not outputs:
            raise PcbCamError("Generování nevytvořilo žádný G-code.")
        return {
            "tools": d.get("tools") or [],
            "sections": d.get("sections") or [],
            "warnings": d.get("warnings") or [],
            "messages": d.get("messages") or [],
            "board": d.get("board") or {},
            "boards": d.get("boards"),
            "layout_ok": d.get("layout_ok"),
            "stderr": (d.get("stderr") or "")[-MAX_LOG_CHARS:],
            "svgs": _svg_names(d.get("svg_paths") or [], out_dir),
            "options": d.get("options") or {},
            "outputs": outputs,
            # double-sided: [{"x", "y", "diameter", "depth"}] – drawn in the side B toolpath preview (JA-01)
            "alignment_pins": d.get("alignment_pins") or [],
            "stats": _merge_stats([o["stats"] for o in outputs]),
            "gcode": "out/" + outputs[0]["file"],
            "gcode_size": outputs[0]["size"],
        }

    # ---- files for download ---------------------------------------------------------------
    def gcode_path_of(self, meta: dict, output: int = 0) -> Path | None:
        d = self.root / meta["id"]
        p = None
        if meta["type"] == "gcode":
            g = meta["inputs"].get("gcode")
            p = d / "input" / g["file"] if g and output == 0 else None
        elif meta.get("status") == "ready" and meta.get("result"):
            outs = _result_outputs(meta["result"])
            if 0 <= output < len(outs):
                p = d / "out" / outs[output]["file"]
        return p if p is not None and p.is_file() and not p.is_symlink() else None

    def gcode_path(self, job_id: str, output: int = 0) -> Path:
        with self._lock:
            p = self.gcode_path_of(self._read(job_id), output)
        if p is None:
            raise core.ActionError("no_gcode", "Job zatím nemá G-code." if output == 0 else
                                   "Job nemá výstup č. %d." % (output + 1), 404)
        return p

    def tools_json_path(self, job_id: str) -> Path:
        p = self.job_dir(job_id) / "out" / pcbcam.job.TOOLS_NAME
        if not p.is_file():
            raise core.ActionError("no_tools", "tools.json neexistuje (job není vygenerovaný).", 404)
        return p

    def svg_path(self, job_id: str, name: str) -> Path:
        """`name` from result["svgs"]: a file in out/, or a file in a subdirectory of out/
        (panel / double-sided: _pcbcam_boards/b1/back/x.svg) with the parts joined by "__"."""
        if not SVG_NAME_RE.match(name or ""):
            raise core.ActionError("invalid_name", "Neplatný název SVG.", 400)
        out = self.job_dir(job_id) / "out"
        parts = [name] if out.is_dir() and name in os.listdir(out) else name.split(SVG_SEP)
        if any(not x or x.startswith(".") or x in ("..", ".") for x in parts):
            raise core.ActionError("not_found", "SVG neexistuje.", 404)
        p = out
        for x in parts:
            if not p.is_dir() or p.is_symlink() or x not in os.listdir(p):
                raise core.ActionError("not_found", "SVG neexistuje.", 404)
            p = p / x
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
    def stage_for_sd(self, job_id: str, output: int = 0) -> tuple[Path, str, dict]:
        """Copy the job's G-code to .staging/<name>_<YYYYMMDD-HHMMSS>.nc – the file handed to the
        Controller. The name is unique across ALL jobs (in-memory index of every name ever sent)
        and the staging dir. No full copy is kept in the job: the history entry gets size + sha256.
        The name is reserved under the lock; the copy/hash runs outside it (blocking: worker
        thread). Returns (staged path, name, {"size", "sha256"})."""
        with self._lock:
            meta = self._read(job_id)
            src = self.gcode_path_of(meta, output)
            if src is not None and self.selection_outdated(meta):
                raise core.ActionError("outdated", "G-code neodpovídá aktuálnímu nastavení (nástroje, vrtáky, "
                                       "volby) – vygeneruj ho znovu.", 409)
            if src is None:
                raise core.ActionError("no_gcode", "Job zatím nemá G-code – nejdřív ho vygeneruj / nahraj."
                                       if output == 0 else "Job nemá výstup č. %d." % (output + 1), 409)
            staging = self.staging_dir
            staging.mkdir(exist_ok=True)
            self._sweep_staging()
            listing = os.listdir(staging)
            taken = self._sd_names | set(listing) | {n[:-3] for n in listing if n.endswith(".lz")}
            outs = _result_outputs(meta.get("result")) if meta["type"] == "pcb" else []
            name = core.sd_upload_name(_sd_base(meta, outs, output), taken=taken, fallback=job_id)
            rev = _program_rev(meta)
            plan = (meta.get("result") or {}).get("stock_plan") if meta["type"] == "pcb" else None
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
        info = {"size": size, "sha256": h.hexdigest(), "program_rev": rev}
        if isinstance(plan, dict):
            info["stock_plan"] = plan  # the upload entry keeps it: the run of this file updates the stock
        return dest, name, info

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
