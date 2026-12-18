"""Generate a Carvera program for one PCB job in its own directory."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

from .excellon import parse_drill_sizes
from .double import check_double_inputs, flip_messages, pin_settings, pins_ngc, place_pins
from .gcode import SIDE_A_ORDER, SIDE_B_ORDER, SINGLE_SIDED_ORDER, ToolInfo, atomic_write_text, merge_gcode
from .panel import (
    DEFAULT_SPACING_MM,
    Affine,
    check_layout,
    check_stock_bounds,
    combine_ngc,
    mirror_transform,
    norm_rot,
    placed_bbox,
    placement_transform,
)
from .stock import used_areas as stock_used_areas
from .settings import (
    DEFAULT_OPTIONS,
    DRILL_TOLERANCE_MM,
    ToolSelection,
    build_config,
    normalize_drills,
    parse_bool,
    render_config,
)
from .tool_library import AIR_FIRMWARE_MAX_RPM, Tool, ToolLibrary
from .validate import (
    GCODE_MARGIN_MM,
    LEVELS,
    Messages,
    check_back,
    check_gcode_bounds,
    check_inputs,
    cz_dia,
    cz_num,
    rotated_only_error_message,
    translate_pcb2gcode_stderr,
)

log = logging.getLogger(__name__)

MERGED_NAME = "merged.nc"
TOOLS_NAME = "tools.json"
CONFIG_NAME = "pcb2gcode.cfg"
RESULT_NAME = "job.json"
PCB2GCODE_BIN = os.environ.get("PCB2GCODE", "pcb2gcode")

# several drill files of one board (PTH + NPTH) merged into one Excellon file for pcb2gcode
MERGED_DRILL_NAME = "drills-merged.drl"
# panel / double-sided jobs: per-board pcb2gcode runs and the combined files live here
BOARDS_DIR = "_pcbcam_boards"

# Hidden list of every file the last run created in the job directory (written right after
# pcb2gcode, also when it fails), so the next run removes exactly those files.
MANIFEST_NAME = ".pcbcam-files.json"
# pcb2gcode outputs merged into the program (single sided, front only)
PCB2GCODE_OUTPUTS = ("front.ngc", "back.ngc", "outline.ngc", "drill.ngc", "milldrill.ngc")
# Files generate_job() owns inside a job directory; only these (plus the files listed in the
# manifest / previous job.json) are removed before a run - never other *.svg / *.ngc files.
_GENERATED_NAMES = (MERGED_NAME, TOOLS_NAME, CONFIG_NAME, RESULT_NAME, MANIFEST_NAME, MERGED_DRILL_NAME) \
    + PCB2GCODE_OUTPUTS \
    + tuple(n + "_patched.nc" for n in PCB2GCODE_OUTPUTS)


class PcbCamError(RuntimeError):
    """Base class of errors raised by generate_job()."""


class ValidationError(PcbCamError):
    """The input files (or the generated G-code) failed the checks of pcbcam.validate.

    `messages` holds every finding of the run ({"level", "code", "message"}), errors first;
    str(e) is the text of the errors."""

    def __init__(self, messages):
        self.messages = _sorted_messages(messages)
        errors = [m["message"] for m in self.messages if m["level"] == "error"]
        super().__init__("\n".join(errors) or "Kontrola vstupních souborů selhala")


def _sorted_messages(messages) -> list[dict]:
    items = messages.to_list() if isinstance(messages, Messages) else [dict(m) for m in messages]
    return sorted(items, key=lambda m: LEVELS.index(m["level"]) if m.get("level") in LEVELS else 1)


class Pcb2GcodeError(PcbCamError):
    """pcb2gcode failed; stderr/stdout carry its output."""

    def __init__(self, message, returncode=None, stdout="", stderr="", command=None):
        super().__init__(message)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.command = command


@dataclass
class JobResult:
    job_dir: Path
    gcode_path: Path
    tools: list[ToolInfo]
    sections: list  # list[gcode.Section]
    warnings: list[str]
    stdout: str
    stderr: str
    svg_paths: list[Path]
    config_path: Path
    command: list[str]
    options: dict = field(default_factory=dict)
    # every finding {"level": "error"|"warning"|"info", "code", "message"}; warnings = their texts
    messages: list = field(default_factory=list)
    board: dict = field(default_factory=dict)  # bbox / size / offset / reference of the origin
    # every program written: [{"file", "path", "side": None|"top"|"bottom", "title", "tools", "sections", "size"}]
    outputs: list = field(default_factory=list)
    # [{"id", "name", "size": {"w", "h"}, "placement": {"x", "y", "rot"}, "bbox_on_stock": {...}}]
    boards: list = field(default_factory=list)
    stock: dict | None = None
    layout_ok: bool = True
    double_sided: bool = False
    flip_axis: str | None = None
    alignment_pins: list = field(default_factory=list)  # [{"x", "y", "diameter", "depth"}]
    # areas of the stock this job cuts away (pcbcam.stock.used_areas; only with a stock):
    # [{"x0", "y0", "x1", "y1", "kind": "board"|"pins", "label"}]
    used_areas: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "job_dir": str(self.job_dir),
            "gcode_path": str(self.gcode_path),
            "tools": [t.to_dict() for t in self.tools],
            "sections": [s.to_dict() for s in self.sections],
            "warnings": list(self.warnings),
            "stdout": self.stdout,
            "stderr": self.stderr,
            "svg_paths": [str(p) for p in self.svg_paths],
            "config_path": str(self.config_path),
            "command": list(self.command),
            "options": dict(self.options),
            "messages": [dict(m) for m in self.messages],
            "board": dict(self.board),
            "outputs": [dict(o) for o in self.outputs],
            "boards": [dict(b) for b in self.boards],
            "stock": dict(self.stock) if self.stock else None,
            "layout_ok": self.layout_ok,
            "double_sided": self.double_sided,
            "flip_axis": self.flip_axis,
            "alignment_pins": [dict(p) for p in self.alignment_pins],
            "used_areas": [dict(a) for a in self.used_areas],
        }


def _plain_names(items) -> set[str]:
    out = set()
    for item in items or ():
        if isinstance(item, str) and item:
            name = Path(item).name
            if name not in ("", ".", "..") and not name.startswith("/"):
                out.add(name)
    return out


def _previous_outputs(job_dir: Path) -> set[str]:
    """File names created by the previous run (manifest, else job.json of an older version)."""
    names = set()
    for fname, keys in ((MANIFEST_NAME, ("files",)), (RESULT_NAME, ("generated_files", "svg_paths"))):
        try:
            data = json.loads((job_dir / fname).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            for key in keys:
                if isinstance(data.get(key), list):
                    names |= _plain_names(data[key])
    return names


def clean_job_dir(job_dir: Path) -> None:
    """Remove files of a previous run: only the files pcbcam itself produced (known names and
    the files recorded by the previous run), never subdirectories or other files.

    A job directory should be dedicated to one job (it may also hold the job's input files).
    """
    if job_dir == Path(job_dir.anchor) or job_dir == Path.home().resolve():
        raise PcbCamError(f"Refusing to use {job_dir} as a job directory")
    for name in sorted(set(_GENERATED_NAMES) | _previous_outputs(job_dir)):
        entry = job_dir / name
        if entry.is_symlink() or entry.is_file():
            entry.unlink()
    boards_dir = job_dir / BOARDS_DIR  # the only directory pcbcam creates (panel / double-sided)
    if boards_dir.is_dir() and not boards_dir.is_symlink():
        shutil.rmtree(boards_dir)
    elif boards_dir.is_symlink():
        boards_dir.unlink()


def _write_manifest(job_dir: Path, files) -> None:
    atomic_write_text(job_dir / MANIFEST_NAME, json.dumps({"files": sorted(files)}, indent=2) + "\n")


def _decode(data) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


def _abs_input(path, what):
    if not path:
        return None
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"{what} file not found: {p}")
    return p


DIAMETER_TOL_MM = 0.01  # pcb2gcode prints diameters rounded; inch files give e.g. 1.001 mm


def _make_resolver(roles: dict[str, Tool], library: ToolLibrary):
    """Return resolver(category, diameter, role) -> library Tool for a pcb2gcode tool.

    The tool selected for the section's role wins (the parameters pcb2gcode used are that
    tool's); drills of other sizes are looked up in the library by size. The resolver carries
    `reserved_numbers` = all library tool numbers.
    """

    def close(a, b):
        return abs(a - b) <= DIAMETER_TOL_MM + 1e-9

    def resolve(category, diameter, role=None):
        if role is None:  # legacy callers: guess the role from the category
            role = "drill" if category == "drill" else None
        if role is not None:
            tool = roles.get(role)
            if tool and close(tool.diameter_mm, diameter) and (role != "drill" or tool.type == "drill"):
                return tool
        else:
            for r in ("isolation", "outline", "milldrill"):
                tool = roles.get(r)
                if tool and tool.type == category and close(tool.diameter_mm, diameter):
                    return tool
        if category in ("vbit", "endmill", "drill"):
            return library.find(category, diameter, tol=DIAMETER_TOL_MM)
        return None

    resolve.reserved_numbers = library.used_numbers()
    return resolve


def auto_drill_role(library: ToolLibrary, drills_available) -> str | None:
    """Library drill used for the "drill" role when the job does not pick one explicitly.

    The role only supplies pcb2gcode's common drill-feed/-speed/zdrill (every drill block is then
    rewritten to its own library drill's parameters), so it is derived from the drills the user
    has: the library default drill if it is among `drills_available`, else the smallest library
    drill among them. None (= library default) without a list or when no listed size is a
    library drill.
    """
    drills = normalize_drills(drills_available)
    if not drills:
        return None
    matching = [t for t in library.by_type("drill")
                if t.depth_mm is not None
                and any(abs(t.diameter_mm - d) <= DIAMETER_TOL_MM + 1e-9 for d in drills)]
    if not matching:
        return None
    default = library.defaults.get("drill")
    if any(t.id == default for t in matching):
        return default
    return min(matching, key=lambda t: (t.diameter_mm, t.id)).id


def _make_params(values: dict):
    """Return params(role, lib_tool, category, diameter): the parameters a section really runs with."""

    def num(key):
        try:
            return float(values[key])
        except (KeyError, TypeError, ValueError):
            return None

    def params(role, lib_tool, category, diameter):
        if role == "isolation":
            return {"spindle_rpm": num("mill-speed"), "feed_mm_min": num("mill-feed"), "depth_mm": num("zwork")}
        if role == "outline":
            return {"spindle_rpm": num("cut-speed"), "feed_mm_min": num("cut-feed"), "depth_mm": num("zcut")}
        if role == "milldrill":  # pcb2gcode mills holes with the outline feed/speed at zmilldrill
            return {"spindle_rpm": num("cut-speed"), "feed_mm_min": num("cut-feed"),
                    "depth_mm": num("zmilldrill")}
        if role == "drill":
            if lib_tool is not None and lib_tool.type == "drill":
                depth = lib_tool.depth_mm if lib_tool.depth_mm is not None else num("zdrill")
                return {"spindle_rpm": float(lib_tool.spindle_rpm), "feed_mm_min": float(lib_tool.feed_mm_min),
                        "depth_mm": depth}
            return {"spindle_rpm": num("drill-speed"), "feed_mm_min": num("drill-feed"), "depth_mm": num("zdrill")}
        return None

    return params


def _fmt_sizes(sizes) -> str:
    return "; ".join(cz_dia(d) for d in sorted(sizes))  # decimal commas -> ";" separates items


def _plan_holes(drill_path: Path, values: dict, drills: list[float] | None, tolerance: float,
                milldrill: Tool | None) -> list[str]:
    """Check every hole of the drill file before pcb2gcode runs; return info warnings.

    - holes >= min-milldrill-hole-diameter are milled (the end mill must be smaller),
    - other holes are drilled; with a list of available drills a hole may only be snapped to a
      drill within +-tolerance - never shrunk/enlarged more (otherwise a clear error).
    """
    try:
        sizes = parse_drill_sizes(drill_path)
    except (OSError, ValueError) as e:
        raise PcbCamError(f"Soubor vrtání nelze přečíst ({drill_path.name}): {e}") from e
    holes = sorted(d for d, count in sizes.items() if count > 0)
    if not holes:
        raise PcbCamError(f"Soubor vrtání {drill_path.name} neobsahuje žádné otvory "
                          f"(prázdný nebo nečitelný Excellon soubor)")
    raw = values.get("min-milldrill-hole-diameter")
    try:
        threshold = float(raw) if raw is not None else math.inf
    except (TypeError, ValueError):
        threshold = math.inf
    to_mill = [d for d in holes if d >= threshold - 1e-9]
    to_drill = [d for d in holes if d < threshold - 1e-9]
    if to_mill:
        if milldrill is None:
            raise PcbCamError(f"Díry {_fmt_sizes(to_mill)} mm se mají frézovat, ale není vybrán nástroj "
                              f"pro frézované díry (milldrill)")
        if milldrill.diameter_mm >= min(to_mill) - 1e-9:
            raise PcbCamError(
                f"Fréza pro díry {milldrill.name!r} ({cz_dia(milldrill.diameter_mm)} mm) není menší "
                f"než nejmenší frézovaná díra {cz_dia(min(to_mill))} mm – díra by byla větší")
    infos = []
    if drills is not None and to_drill:
        bad = []
        for d in to_drill:
            best = min(drills, key=lambda x: abs(x - d)) if drills else None
            if best is None or abs(best - d) > tolerance + 1e-6:
                bad.append(d)
            elif abs(best - d) > 1e-6:
                infos.append(f"Díry {cz_dia(d)} mm se vrtají vrtákem {cz_dia(best)} mm")
        if bad:
            limit = "" if math.isinf(threshold) else (
                f"; díry od {cz_dia(threshold)} mm se frézují")
            raise PcbCamError(
                f"Díry {_fmt_sizes(bad)} mm nelze vyvrtat žádným dostupným vrtákem "
                f"(dostupné: {_fmt_sizes(drills) or 'žádné'} mm, tolerance ±{cz_dia(tolerance)} mm{limit}). "
                f"Přidej vhodný vrták, nebo uprav min-milldrill-hole-diameter.")
    return infos


def _parse_options(options) -> dict:
    opts = dict(DEFAULT_OPTIONS)
    if options is not None and not isinstance(options, dict):
        raise ValueError(f"options must be a dict, got {type(options).__name__}")
    for key, value in (options or {}).items():
        if key not in DEFAULT_OPTIONS:
            raise ValueError(f"Unknown option {key!r}; known: {sorted(DEFAULT_OPTIONS)}")
        try:
            opts[key] = parse_bool(value)
        except ValueError:
            raise ValueError(f"Option {key!r}: expected true/false, got {value!r}") from None
    return opts


def _as_list(value) -> list:
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return [v for v in value if v]
    return [value]


@dataclass
class _Board:
    """One board of a job after its input checks."""

    index: int
    id: str
    name: str
    placement: dict
    front: Path | None
    back: Path | None
    outline: Path | None
    drills: list  # list[Path] as given
    drill: Path | None = None  # single drill file used for checks / pcb2gcode (merged if several)
    drill_merged: bool = False
    names: dict = field(default_factory=dict)
    check: object = None  # validate.InputCheck
    size: tuple | None = None  # (w, h) of the reference box
    source: "_Board | None" = None  # copy of this board (same input files): checks + pcb2gcode run reused

    @property
    def input_key(self) -> tuple:
        return (self.front, self.back, self.outline, tuple(self.drills))

    @property
    def primary(self) -> "_Board":
        return self.source or self


def _lookup_name(input_names: dict, path, raw, role):
    for key in (raw, str(raw) if raw is not None else None, str(path) if path else None, role):
        if key is not None and isinstance(key, str) and input_names.get(key):
            return input_names[key]
    return None


def _coerce_board(index: int, b: dict) -> _Board:
    if not isinstance(b, dict):
        raise ValueError(f"Deska č. {index + 1}: očekávám slovník, ne {type(b).__name__}")
    names = dict(b.get("input_names") or {})
    bid = str(b.get("id") or f"board{index + 1}")
    name = str(b.get("name") or bid)
    placement = dict(b.get("placement") or {})
    placement = {"x": float(placement.get("x", 0) or 0), "y": float(placement.get("y", 0) or 0),
                 "rot": norm_rot(placement.get("rot", 0))}
    if not all(math.isfinite(placement[k]) for k in ("x", "y")):
        raise ValueError(f"Deska {name}: neplatné umístění {placement!r}")
    raw_drills = _as_list(b.get("drills")) or _as_list(b.get("drill"))
    board = _Board(index=index, id=bid, name=name, placement=placement,
                   front=_abs_input(b.get("front"), "Front copper"),
                   back=_abs_input(b.get("back"), "Back copper"),
                   outline=_abs_input(b.get("outline"), "Outline"),
                   drills=[_abs_input(d, "Drill") for d in raw_drills])
    board.names = {
        "front": _lookup_name(names, board.front, b.get("front"), "front"),
        "back": _lookup_name(names, board.back, b.get("back"), "back"),
        "outline": _lookup_name(names, board.outline, b.get("outline"), "outline"),
        "drills": [(_lookup_name(names, p, r, "drill" if len(raw_drills) == 1 else None) or p.name)
                   for p, r in zip(board.drills, raw_drills)],
    }
    return board


def _merge_drills(board: _Board, tmp_dir: Path) -> None:
    """Several drill files (PTH + NPTH ...) -> one metric Excellon file for checks and pcb2gcode."""
    if len(board.drills) <= 1:
        board.drill = board.drills[0] if board.drills else None
        return
    from . import excellon as _excellon

    merge = getattr(_excellon, "merge_drill_files", None)
    if merge is None:
        raise PcbCamError("Sloučení více vrtacích souborů není k dispozici (pcbcam.excellon.merge_drill_files)")
    out = tmp_dir / f"board{board.index + 1}-{MERGED_DRILL_NAME}"
    try:
        merge([str(p) for p in board.drills], str(out),
              names={str(p): n for p, n in zip(board.drills, board.names["drills"])})
    except (OSError, ValueError) as e:
        raise ValidationError([{"level": "error", "code": "drill_merge",
                                "message": f"Vrtací soubory {', '.join(board.names['drills'])} nelze sloučit: {e}"}]) \
            from e
    board.drill = out
    board.drill_merged = True


def _check_board(board: _Board, prefix: str, messages: Messages, skip_codes=()) -> None:
    names = {"front": board.names.get("front") or (board.front.name if board.front else None),
             "outline": board.names.get("outline") or (board.outline.name if board.outline else None)}
    if board.drill is not None:
        dn = board.names["drills"]
        # a neutral name for a merged file: no PTH/NPTH suffix (the "NPTH missing" hint does not apply)
        names["drill"] = dn[0] if len(dn) == 1 else f"sloučené vrtání ({', '.join(dn)})"
    check = check_inputs(board.front, board.outline, board.drill, names=names)
    board.check = check
    board.size = check.board_size
    for m in check.messages.to_list():
        if m["code"] not in skip_codes:
            messages.add(m["level"], m["code"], prefix + m["message"])


def _needs_rotation(board: _Board) -> bool:
    """The board fits the Carvera Air work area only rotated by 90 degrees (check_inputs hint)."""
    return board.check is not None and board.size is not None and \
        any(m["code"] == "board_needs_rotation" for m in board.check.messages.to_list())


def _check_back(board: _Board, prefix: str, messages: Messages) -> None:
    if board.back is None:
        return
    msgs, _ = check_back(board.back, board.check.board_bbox if board.check else None,
                         board.names.get("back") or board.back.name)
    for m in msgs.to_list():
        messages.add(m["level"], m["code"], prefix + m["message"])


def _run_pcb2gcode(cmd, cwd: Path, timeout, record_manifest: Path | None = None):
    """Run pcb2gcode in cwd; returns (proc, created file names)."""
    binary = cmd[0]
    log.info("Job %s: %s", cwd, " ".join(cmd))
    if shutil.which(binary) is None and not os.path.isfile(binary):
        raise Pcb2GcodeError(f"pcb2gcode not found ({binary})", command=cmd)
    before = {p.name for p in cwd.iterdir()}
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              cwd=cwd, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        if record_manifest is not None:
            _write_manifest(record_manifest, {p.name for p in cwd.iterdir() if p.is_file()} - before)
        raise Pcb2GcodeError(f"pcb2gcode timed out after {timeout} s", stdout=_decode(e.stdout),
                             stderr=_decode(e.stderr), command=cmd) from e
    created = {p.name for p in cwd.iterdir() if p.is_file()} - before
    if record_manifest is not None:
        _write_manifest(record_manifest, created)
    log.debug("pcb2gcode stdout:\n%s", proc.stdout)
    if proc.stderr.strip():
        log.info("pcb2gcode stderr:\n%s", proc.stderr.strip())
    if proc.returncode != 0:
        raise Pcb2GcodeError(f"pcb2gcode failed (code {proc.returncode}):\n{proc.stderr.strip()}",
                             returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr, command=cmd)
    return proc, created


def _tool_messages(tool_infos, roles, messages: Messages) -> None:
    drill_role = roles.get("drill")
    for info in tool_infos:
        if info.library_id is None:
            src = f" (z vrtáku {drill_role.id!r})" if info.category == "drill" and drill_role else ""
            messages.warning(
                "tool_not_in_library",
                f"T{info.number} ({info.name}) is not in the tool library – číslo T{info.number} není trvalé: "
                f"pokud v kleštině zůstal nástroj T{info.number} z jiné úlohy, firmware výměnu i měření "
                f"délky přeskočí. Použité parametry{src}: {_params_text(info)}. Přidej nástroj do knihovny.")
    for info in tool_infos:
        if info.spindle_rpm is not None and info.spindle_rpm > AIR_FIRMWARE_MAX_RPM:
            messages.warning(
                "spindle_limit",
                f"T{info.number} ({info.name}): otáčky {cz_num(info.spindle_rpm, 0)} ot/min – firmware Carvera Air "
                f"omezí otáčky na {AIR_FIRMWARE_MAX_RPM} ot/min (výchozí spindle.max_rpm)")


def _drill_z(values):
    try:
        return float(values["zdrill"]) if "zdrill" in values else None
    except (TypeError, ValueError):
        return None


def _coerce_stock(stock):
    if stock is None:
        return None
    if not isinstance(stock, dict):
        raise ValueError(f"stock must be a dict {{'w', 'h'}}, got {type(stock).__name__}")
    out = {}
    for key in ("w", "h", "t"):
        if stock.get(key) is None:
            if key == "t":
                continue
            raise ValueError(f"Polotovar: chybí rozměr {key!r}")
        v = float(stock[key])
        if not math.isfinite(v) or v <= 0:
            raise ValueError(f"Polotovar: neplatný rozměr {key}={stock[key]!r}")
        out[key] = v
    return out


def _board_record(board: _Board) -> dict:
    w, h = board.size if board.size else (0.0, 0.0)
    x0, y0, x1, y1 = placed_bbox(w, h, board.placement)
    return {"id": board.id, "name": board.name, "size": {"w": round(w, 4), "h": round(h, 4)},
            "placement": dict(board.placement),
            "bbox_on_stock": {"min_x": round(x0, 4), "min_y": round(y0, 4), "max_x": round(x1, 4),
                              "max_y": round(y1, 4)}}


def _safe_stem(name) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or "")).strip("._-")
    return stem[:60] or "deska"


def generate_job(job_dir, front=None, outline=None, drill=None, back=None, *,
                 tools=None, settings=None, options=None, drills_available=None,
                 library: ToolLibrary | None = None, library_path=None,
                 pcb2gcode_bin: str | None = None, timeout: float | None = 600,
                 drill_tolerance: float = DRILL_TOLERANCE_MM, input_names: dict | None = None,
                 boards: list | None = None, stock: dict | None = None,
                 double_sided: bool = False, flip_axis: str = "x",
                 spacing: float = DEFAULT_SPACING_MM, pins: dict | None = None,
                 output_name: str | None = None, obstacles: list | None = None) -> JobResult:
    """Run pcb2gcode and merge its output into one Carvera program per machine side.

    job_dir           directory of this job (created if missing); only files generated by a
                      previous run in it are removed, nothing outside it is touched
    front/back/outline/drill
                      input Gerber / Excellon files of a single board (any may be None);
                      `drill` may also be a list (PTH + NPTH ...: merged into one file);
                      `back` only with double_sided=True (otherwise PcbCamError)
    tools             ToolSelection or {"isolation"|"outline"|"milldrill"|"drill": tool_id};
                      missing roles use the library defaults, except "drill", which is derived
                      from drills_available when given (see auto_drill_role)
    settings          pcb2gcode option overrides, e.g. {"zsafe": 2, "isolation-width": 3}
    options           post-processing options, see settings.DEFAULT_OPTIONS
                      (m118_tool_messages, auto_ext_out)
    drills_available  diameters [mm] of drills you have; a hole is drilled with the nearest one
                      within +-drill_tolerance, holes >= min-milldrill-hole-diameter are milled,
                      any other hole is an error. None = use the hole sizes of the file as they are
    drill_tolerance   [mm], default settings.DRILL_TOLERANCE_MM
    library / library_path
                      tool library (default: tool_library.json next to the package)
    input_names       {"front"|"outline"|"drill": original file name} for the layer checks
                      (default: the file names of the inputs)
    boards            several boards in one job (panel), instead of front/outline/drill:
                      [{"id", "name", "front", "back", "outline", "drills": [...],
                        "input_names": {path: original name}, "placement": {"x", "y", "rot"}}]
                      placement = lower-left corner of the (rotated) board on the stock, rot in
                      0/90/180/270 (counter-clockwise), see pcbcam.panel
    stock             {"w", "h"[, "t"]} [mm] blank size (t = thickness, default 1.6); None = only
                      the machine work area is checked. Required for double_sided.
    double_sided      two programs: <name>_A_top.nc (pin holes, drilling, front isolation) and
                      <name>_B_bottom.nc (after flipping: back isolation, outline), see pcbcam.double
    flip_axis         "x" = blank turned over left<->right, "y" = top<->bottom
    spacing           min. gap between boards [mm] (warning below it)
    pins              alignment pin settings, see pcbcam.double.DEFAULT_PINS
    output_name       file name stem of the double-sided programs (default "deska")
    obstacles         used areas of a stock that earlier jobs already cut (pcbcam.stock area dicts
                      {"x0", "y0", "x1", "y1", "kind", "label", "job_name"?}, stock coordinates):
                      a board placed on one is a layout error; needs `stock`; not with double_sided
                      (the stock would have to be turned over)

    Single-sided single board (the old API) writes `<job_dir>/merged.nc` exactly as before. The
    inputs are checked first (pcbcam.validate.check_inputs) and every board is shifted so that
    the lower-left corner of its outline is its placement (X0 Y0 by default); the programs are
    checked against the stock and the Carvera Air work area. Errors raise ValidationError (with
    all messages); warnings / infos are in JobResult.messages (texts also in JobResult.warnings).
    """
    job_dir = Path(job_dir).expanduser().resolve()
    job_dir.mkdir(parents=True, exist_ok=True)
    library = library or ToolLibrary.load(library_path, create=library_path is None)
    opts = _parse_options(options)
    stock = _coerce_stock(stock)
    double_sided = parse_bool(double_sided)
    obstacles = list(obstacles or [])
    if obstacles and stock is None:
        raise ValueError("obstacles (použité oblasti cuprextitu) potřebují rozměr polotovaru (stock)")
    if obstacles and double_sided:
        messages = Messages()
        messages.error("double_on_used_stock",
                       "Oboustrannou desku na už použitém cuprextitu zatím generovat nejde – při otáčení by se "
                       "cuprextit musel odlepit a posunul by se počátek. Použij nový cuprextit.")
        raise ValidationError(messages)

    if boards is None:
        if back and not double_sided:
            # pcb2gcode would put the back side after the outline (board already cut out) with no
            # flip / re-registration step - unusable on the machine
            raise PcbCamError("Oboustranné desky (zadní strana / --back) se generují jen se zapnutou volbou "
                              "„oboustranná deska“ (double_sided) a zadaným rozměrem polotovaru – jinak "
                              "vygeneruj jednostrannou desku (přední měď, obrys, vrtání).")
        raw = {"front": front, "back": back, "outline": outline, "drills": _as_list(drill)}
        if not any((front, back, outline, raw["drills"])):
            raise ValueError("No input files given")
        names = {}
        for role in ("front", "back", "outline"):
            if raw[role] and (input_names or {}).get(role):
                names[str(raw[role])] = input_names[role]
        if len(raw["drills"]) == 1 and (input_names or {}).get("drill"):
            names[str(raw["drills"][0])] = input_names["drill"]
        board_specs = [dict(raw, id="board", name="deska", input_names=names)]
    else:
        if not isinstance(boards, (list, tuple)) or not boards:
            raise ValueError("boards: očekávám neprázdný seznam desek")
        board_specs = list(boards)
    parsed = [_coerce_board(i, b) for i, b in enumerate(board_specs)]
    ids = [b.id for b in parsed]
    if len(set(ids)) != len(ids):
        raise ValueError(f"boards: id desek musí být unikátní ({ids})")
    for b in parsed:
        if not any((b.front, b.outline, b.drills, b.back)):
            raise ValueError(f"Deska {b.name}: žádné vstupní soubory")
        if b.back and not double_sided:
            raise PcbCamError(f"Deska {b.name}: zadní měď (B.Cu) se zpracuje jen u oboustranné desky "
                              f"(zapni „oboustranná deska“), jinak ji nenahrávej.")

    # copies of one design (the same input files, the settings are shared by the whole job): checked
    # and run through pcb2gcode once, the copies reuse the result at their own placement
    primaries: dict = {}
    for b in parsed:
        if b.input_key in primaries:
            b.source = primaries[b.input_key]
        else:
            primaries[b.input_key] = b
    single = (not double_sided and len(parsed) == 1 and parsed[0].placement["rot"] == 0)
    with tempfile.TemporaryDirectory(prefix="pcbcam-") as tmp:
        for b in parsed:
            if b.source is None:
                _merge_drills(b, Path(tmp))
        for b in parsed:
            if b.source is not None:
                b.drill, b.drill_merged = b.source.drill, b.source.drill_merged
        if single:
            return _generate_single(job_dir, parsed[0], library=library, opts=opts, tools=tools,
                                    settings=settings, drills_available=drills_available,
                                    pcb2gcode_bin=pcb2gcode_bin, timeout=timeout,
                                    drill_tolerance=drill_tolerance, stock=stock, spacing=spacing,
                                    obstacles=obstacles)
        return _generate_multi(job_dir, parsed, library=library, opts=opts, tools=tools, settings=settings,
                               drills_available=drills_available, pcb2gcode_bin=pcb2gcode_bin,
                               timeout=timeout, drill_tolerance=drill_tolerance, stock=stock,
                               double_sided=double_sided, flip_axis=flip_axis, spacing=spacing,
                               pins=pins, output_name=output_name, obstacles=obstacles)


def _roles(library, tools, drills_available, settings, output_dir, drill_tolerance):
    library.assign_missing_numbers()  # in-memory libraries built without numbers
    library.validate()
    drills = normalize_drills(drills_available)
    selection = ToolSelection.coerce(tools)
    if selection.drill is None and (auto := auto_drill_role(library, drills)):
        selection = replace(selection, drill=auto)
    roles = selection.resolve(library)
    build = build_config(roles, settings, drills, output_dir=output_dir, drill_tolerance=drill_tolerance)
    return drills, roles, build


def _with_offset(values: dict, offset, placement=None) -> dict:
    """Config values with the board's origin offset (+ the placement shift for rot 0)."""
    out = dict(values)
    extra = (placement["x"], placement["y"]) if placement else (0.0, 0.0)
    for key, delta, more in (("x-offset", offset[0], extra[0]), ("y-offset", offset[1], extra[1])):
        total = round(float(out.get(key, 0) or 0) + delta + more, 4)
        if total:
            out[key] = total
        else:
            out.pop(key, None)
    return out


def _generate_single(job_dir: Path, board: _Board, *, library, opts, tools, settings, drills_available,
                     pcb2gcode_bin, timeout, drill_tolerance, stock, spacing, obstacles=()) -> JobResult:
    """One single-sided board (the original flow): pcb2gcode runs in job_dir, output merged.nc."""
    messages = Messages()
    _check_board(board, "", messages, skip_codes=("board_needs_rotation",))
    check = board.check
    if _needs_rotation(board):
        # this path never rotates (rot 0): a board that fits only rotated does not fit here
        messages.error("board_too_large", rotated_only_error_message(*board.size))
    if messages.errors:
        raise ValidationError(messages)
    moved = bool(board.placement["x"] or board.placement["y"])
    if stock is not None or moved:
        if board.size is None:
            messages.error("board_size_unknown", "Rozměr desky nelze určit (chybí obrys i měď) – nelze ji umístit "
                                                 "na polotovar.")
        else:
            messages.extend(check_layout([{"id": board.id, "name": board.name,
                                           "size": {"w": board.size[0], "h": board.size[1]},
                                           "placement": board.placement}], stock, spacing=spacing,
                                          obstacles=obstacles))
        if messages.errors:
            raise ValidationError(messages)
    layout_ok = True

    drills, roles, build = _roles(library, tools, drills_available, settings, str(job_dir), drill_tolerance)
    for w in build.warnings:
        messages.add("info" if "zvětšena" in w else "warning", "config", w)
    if board.drill:
        for w in _plan_holes(board.drill, build.values, drills, float(drill_tolerance), roles.get("milldrill")):
            messages.info("drill_snap", w)
    # origin: same offset for every layer (user x-offset / y-offset overrides add to it)
    build.values = _with_offset(build.values, check.offset, board.placement if moved else None)

    clean_job_dir(job_dir)
    drill_p = board.drill
    if board.drill_merged:
        drill_p = job_dir / MERGED_DRILL_NAME
        shutil.copyfile(board.drill, drill_p)
    config_path = job_dir / CONFIG_NAME
    atomic_write_text(config_path, render_config(build.values))

    binary = pcb2gcode_bin or PCB2GCODE_BIN
    # relative config path (cwd = job_dir): --config is a list option in pcb2gcode, an absolute
    # path containing spaces or commas would be split
    cmd = [binary, "--config", CONFIG_NAME]
    if board.front:
        cmd += ["--front", str(board.front)]
    if board.outline:
        cmd += ["--outline", str(board.outline)]
    if drill_p:
        cmd += ["--drill", str(drill_p)]
    cmd += ["--cut-side", "front", "--drill-side", "front"]
    proc, created = _run_pcb2gcode(cmd, job_dir, timeout, record_manifest=job_dir)
    if board.drill_merged:
        created = created | {MERGED_DRILL_NAME}
        _write_manifest(job_dir, created)
    messages.extend(translate_pcb2gcode_stderr(proc.stderr))

    category_overrides = {}
    if iso := roles.get("isolation"):
        category_overrides = {"front.ngc": iso.type, "back.ngc": iso.type}
    try:
        merged = merge_gcode(job_dir, SINGLE_SIDED_ORDER, job_dir / MERGED_NAME,
                             resolver=_make_resolver(roles, library),
                             m118=opts["m118_tool_messages"], auto_ext_out=opts["auto_ext_out"],
                             category_overrides=category_overrides,
                             reserved_numbers=library.used_numbers(),
                             params=_make_params(build.values), drill_z=_drill_z(build.values))
    except ValueError as e:
        raise PcbCamError(f"Nelze sestavit G-code: {e}") from e
    if not merged.sections:
        messages.warning("no_output", "pcb2gcode nevytvořil žádný G-code (vstupní soubory neobsahují nic k obrábění)")
    merged_files = {s.file for s in merged.sections}
    for ngc in sorted(n for n in created if n.endswith(".ngc") and n not in merged_files):
        messages.warning("unmerged_output", f"VAROVÁNÍ: pcb2gcode vytvořil {ngc}, který není součástí výsledného G-code")
    tool_list = [merged.tools.tools[n] for n in sorted(merged.tools.tools)]
    _tool_messages(tool_list, roles, messages)

    # final safety check of the program: positive quadrant from the origin, inside the work area
    margin = _program_margin(roles, build.values, board.outline is not None, board.front is not None)
    bounds = check_gcode_bounds(job_dir / MERGED_NAME, -margin, outline_present=bool(board.outline))
    messages.extend(bounds.to_list())
    if stock is not None:
        messages.extend(check_stock_bounds(job_dir / MERGED_NAME, stock, margin))
    if messages.errors:
        (job_dir / MERGED_NAME).unlink(missing_ok=True)  # never leave an unsafe program behind
        raise ValidationError(messages)

    atomic_write_text(job_dir / TOOLS_NAME, json.dumps([t.to_dict() for t in tool_list], indent=2) + "\n")

    ordered = _sorted_messages(messages)
    board_info = {}
    if check.board_bbox:
        b = check.board_bbox
        off = (check.offset[0] + (board.placement["x"] if moved else 0.0),
               check.offset[1] + (board.placement["y"] if moved else 0.0))
        board_info = {"reference": check.reference, "bbox": [round(v, 4) for v in b],
                      "size": [round(b[2] - b[0], 4), round(b[3] - b[1], 4)],
                      "offset": [round(off[0], 4) + 0.0, round(off[1], 4) + 0.0]}
    result = JobResult(
        job_dir=job_dir,
        gcode_path=job_dir / MERGED_NAME,
        tools=tool_list,
        sections=merged.sections,
        warnings=[m["message"] for m in ordered],
        stdout=proc.stdout,
        stderr=proc.stderr,
        svg_paths=sorted(job_dir / n for n in created if n.endswith(".svg")),
        config_path=config_path,
        command=cmd,
        options=opts,
        messages=ordered,
        board=board_info,
        outputs=[_output_record(job_dir / MERGED_NAME, None, OUTPUT_TITLES[None], tool_list, merged.sections)],
        boards=[_board_record(board)] if board.size else [],
        stock=dict(stock) if stock else None,
        layout_ok=layout_ok,
        used_areas=_used_areas([board], stock, roles, build.values) if board.size else [],
    )
    _write_result(job_dir, result, created | {MERGED_NAME, TOOLS_NAME, CONFIG_NAME, RESULT_NAME}
                  | {n + "_patched.nc" for n in merged_files})
    return result


OUTPUT_TITLES = {
    None: "Program (všechny operace)",
    "top": "Strana A – vrch: díry pro kolíky, vrtání, izolace přední mědi",
    "bottom": "Strana B – spodek po otočení: izolace zadní mědi, obrys",
}


def _output_record(path: Path, side, title, tool_list, sections) -> dict:
    return {"file": path.name, "path": str(path), "side": side, "title": title,
            "tools": [t.to_dict() for t in tool_list], "sections": [s.to_dict() for s in sections],
            "size": path.stat().st_size if path.exists() else 0}


def _program_margin(roles, values, outline_present: bool, front_present: bool) -> float:
    margin = GCODE_MARGIN_MM
    if outline_present and (out_tool := roles.get("outline")):
        margin += out_tool.diameter_mm / 2
    elif front_present and not outline_present and (iso := roles.get("isolation")):
        margin += _num_or(values.get("isolation-width"), 0.0) + iso.diameter_mm
    return margin


def _write_result(job_dir: Path, result: JobResult, generated: set) -> None:
    record = result.to_dict()
    record["generated_files"] = sorted(generated)
    atomic_write_text(job_dir / RESULT_NAME, json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    for m in result.messages:
        (log.info if m["level"] == "info" else log.warning)("%s", m["message"])


def _read(path: Path):
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None


def _generate_multi(job_dir: Path, boards: list, *, library, opts, tools, settings, drills_available,
                    pcb2gcode_bin, timeout, drill_tolerance, stock, double_sided, flip_axis, spacing,
                    pins, output_name, obstacles=()) -> JobResult:
    """Panel of boards and/or a double-sided job (see pcbcam.panel / pcbcam.double)."""
    messages = Messages()
    multi = len(boards) > 1
    designs = [b for b in boards if b.source is None]  # unique input file sets
    count = {b.id: sum(1 for x in boards if x.primary is b) for b in designs}
    for b in designs:
        prefix = f"Deska {b.name}: " if multi else ""
        # the origin of a panel / double-sided job is the stock corner, not the board corner
        _check_board(b, prefix, messages, skip_codes=("board_size", "origin_shifted", "board_needs_rotation"))
        # a board that fits the work area only rotated: fine when every copy is placed rotated by
        # 90 / 270 (check_layout checks the placed footprint); otherwise keep the hint next to the
        # check_layout error (board_outside_machine)
        if _needs_rotation(b) and any(x.primary is b and x.placement["rot"] % 180 == 0 for x in boards):
            messages.warning("board_needs_rotation",
                             prefix + next(m["message"] for m in b.check.messages.to_list()
                                           if m["code"] == "board_needs_rotation"))
        if double_sided:
            _check_back(b, prefix, messages)
    for b in boards:
        if b.source is not None:
            b.check, b.size = b.source.check, b.source.size
    if double_sided:
        messages.extend(check_double_inputs([{"id": b.id, "name": b.name, "back": b.back} for b in designs],
                                            stock, flip_axis).to_list())
    for b in designs:
        if b.size is None and not any(m["message"].startswith(f"Deska {b.name}:") for m in messages.errors):
            messages.error("board_size_unknown", f"Deska {b.name}: rozměr nelze určit (chybí obrys i měď).")
    if messages.errors:
        raise ValidationError(messages)
    sizes = ", ".join(f"{b.name} {cz_num(b.size[0])} × {cz_num(b.size[1])} mm" + (f" ({count[b.id]} ks)" if count[b.id] > 1 else "")
                      for b in designs)
    if stock:
        messages.info("origin_stock", f"Polotovar {cz_num(stock['w'])} × {cz_num(stock['h'])} mm, desky: {sizes}; počátek X0 Y0 = "
                                      f"levý dolní roh polotovaru (nastav ho v Controlleru na roh materiálu).")
    else:
        messages.info("origin_stock", f"Desky: {sizes}; počátek X0 Y0 = bod 0,0 rozmístění desek (nastav ho "
                                      f"v Controlleru na levý dolní roh materiálu).")

    drills, roles, build = _roles(library, tools, drills_available, settings, str(job_dir), drill_tolerance)
    out_tool = roles.get("outline")
    layout_input = [{"id": b.id, "name": b.name, "size": {"w": b.size[0], "h": b.size[1]},
                     "placement": b.placement} for b in boards]
    layout_msgs = check_layout(layout_input, stock, spacing=spacing,
                               cutter_diameter=out_tool.diameter_mm if out_tool and multi else None,
                               obstacles=obstacles)
    messages.extend(layout_msgs)
    layout_ok = not any(m["level"] == "error" for m in layout_msgs)
    for w in build.warnings:
        messages.add("info" if "zvětšena" in w else "warning", "config", w)
    for b in designs:
        if b.drill:
            for w in _plan_holes(b.drill, build.values, drills, float(drill_tolerance), roles.get("milldrill")):
                messages.info("drill_snap", (f"Deska {b.name}: " if multi else "") + w)

    zsafe = _num_or(build.values.get("zsafe"), 1.5)
    zchange = _num_or(build.values.get("zchange"), 30.0)
    pin_pos, pin_cfg, pin_tool = [], None, None
    if double_sided:
        try:
            pin_cfg = pin_settings(pins, stock)
        except (TypeError, ValueError) as e:
            messages.error("pins_invalid", f"Zarovnávací kolíky: {e}")
        pin_tool = roles.get("milldrill") or out_tool
        if pin_tool is None:
            messages.error("pins_tool", "Pro díry zarovnávacích kolíků je potřeba fréza (nástroj pro obrys nebo "
                                        "frézované díry).")
        if pin_cfg and pin_tool and layout_ok:
            union = [min(r[i] for r in (placed_bbox(b.size[0], b.size[1], b.placement) for b in boards))
                     for i in (0, 1)] + \
                    [max(r[i] for r in (placed_bbox(b.size[0], b.size[1], b.placement) for b in boards))
                     for i in (2, 3)]
            cutter_r = out_tool.diameter_mm / 2 if out_tool else 0.0
            found = place_pins(union, stock, flip_axis, pin_cfg["diameter"], pin_cfg["clearance"], cutter_r)
            if found is None:
                need = pin_cfg["diameter"] + 2 * pin_cfg["clearance"] + cutter_r
                messages.error("pins_no_room",
                               f"Na polotovaru není místo pro zarovnávací kolíky ⌀{cz_dia(pin_cfg['diameter'])} mm: nech "
                               f"mezi deskami a okrajem polotovaru volný pruh aspoň {cz_num(need, 1)} mm (na ose otočení "
                               f"pod i nad deskami, nebo souměrně vlevo i vpravo).")
            else:
                pin_pos = found
                messages.info("pins", f"Zarovnávací kolíky ⌀{cz_dia(pin_cfg['diameter'])} mm: díry v "
                              + "; ".join(f"X {cz_num(x)} Y {cz_num(y)}" for x, y in pin_pos)
                              + f" mm, hloubka {cz_num(pin_cfg['depth'])} mm (skrz polotovar do podložky).")
                # the tool library has no flute length: remind the user (a too short flute rubs / breaks)
                messages.warning("pins_flute", f"Zarovnávací kolíky: hloubka {cz_num(abs(pin_cfg['depth']))} mm – ověř, "
                                               f"že fréza ⌀{cz_dia(pin_tool.diameter_mm)} mm ({pin_tool.name}) má "
                                               f"dostatečnou délku břitu.")
    if messages.errors:
        raise ValidationError(messages)

    clean_job_dir(job_dir)
    work = job_dir / BOARDS_DIR
    work.mkdir()
    created_top = set()
    atomic_write_text(job_dir / CONFIG_NAME, render_config(build.values))  # shared settings, for reference
    binary = pcb2gcode_bin or PCB2GCODE_BIN
    runs = {}  # board index -> {"front": dir, "back": dir}
    stdout, stderr, svgs, first_cmd = [], [], [], None
    _write_manifest(job_dir, {CONFIG_NAME})
    for b in designs:  # copies reuse the run of their design (runs[] below)
        bdir = work / f"b{b.index + 1}"
        bdir.mkdir()
        drill_p = b.drill
        if b.drill_merged:
            drill_p = bdir / MERGED_DRILL_NAME
            shutil.copyfile(b.drill, drill_p)
        sides = [("front", bdir, b.front, b.outline, drill_p)]
        if double_sided:
            sides.append(("back", bdir / "back", b.back, b.outline, None))
        runs[b.index] = {}
        for side, d, copper, outline_p, drl in sides:
            d.mkdir(exist_ok=True)
            values = _with_offset(build.values, b.check.offset)
            values["output-dir"] = str(d)
            atomic_write_text(d / CONFIG_NAME, render_config(values))
            cmd = [binary, "--config", CONFIG_NAME]
            if copper:
                cmd += ["--front", str(copper)]
            if outline_p:
                # back side: the outline only masks the isolation to the board (its outline.ngc is unused)
                cmd += ["--outline", str(outline_p)]
            if drl:
                cmd += ["--drill", str(drl)]
            cmd += ["--cut-side", "front", "--drill-side", "front"]
            first_cmd = first_cmd or cmd
            proc, created = _run_pcb2gcode(cmd, d, timeout)
            label = f"[{b.name}{' / zadní strana' if side == 'back' else ''}]"
            stdout.append(f"{label}\n{proc.stdout}")
            if proc.stderr.strip():
                stderr.append(f"{label}\n{proc.stderr}")
            pre = f"Deska {b.name}: " if multi else ""
            for m in translate_pcb2gcode_stderr(proc.stderr):
                m = dict(m)
                m["message"] = pre + (f"zadní strana: " if side == "back" else "") + m["message"]
                messages.add_item(m)
            svgs += sorted(d / n for n in created if n.endswith(".svg"))
            runs[b.index][side] = d
    for b in boards:
        if b.source is not None:
            runs[b.index] = runs[b.source.index]

    # ---- combine the boards per pcb2gcode output, transform to the stock ----
    def transform(b: _Board, mirrored: bool) -> Affine:
        t = placement_transform(b.size[0], b.size[1], b.placement)
        return t.then(mirror_transform(stock, flip_axis)) if mirrored else t

    def combined(dest: Path, out_name: str, src_side: str, src_name: str, mirrored: bool, sort=False):
        parts = [(b.name, _read(runs[b.index][src_side] / src_name), transform(b, mirrored)) for b in boards]
        try:
            text = combine_ngc(parts, zsafe, sort_by_diameter=sort)
        except ValueError as e:
            raise PcbCamError(f"Nelze sestavit G-code ({src_name}): {e}") from e
        if text is not None:
            atomic_write_text(dest / out_name, text)

    category_overrides = {}
    if iso := roles.get("isolation"):
        category_overrides = {"front.ngc": iso.type, "back.ngc": iso.type}
    resolver = _make_resolver(roles, library)
    params = _make_params(build.values)

    if double_sided:
        stem = _safe_stem(output_name or (boards[0].name if len(boards) == 1 else "deska"))
        plan = [("top", f"{stem}_A_top.nc", SIDE_A_ORDER), ("bottom", f"{stem}_B_bottom.nc", SIDE_B_ORDER)]
    else:
        plan = [(None, MERGED_NAME, SINGLE_SIDED_ORDER)]

    outputs, all_tools, all_sections = [], {}, []
    first_merge = None
    for side, fname, order in plan:
        cdir = work / f"_{side or 'panel'}"
        cdir.mkdir()
        intro = None
        file_roles = {}
        if side in (None, "top"):
            combined(cdir, "drill.ngc", "front", "drill.ngc", False, sort=True)
            combined(cdir, "front.ngc", "front", "front.ngc", False)
            combined(cdir, "milldrill.ngc", "front", "milldrill.ngc", False)
        if side is None:
            combined(cdir, "outline.ngc", "front", "outline.ngc", False)
        if side == "top" and pin_pos:
            role = "milldrill" if roles.get("milldrill") is pin_tool else "outline"
            file_roles["pins.ngc"] = role
            feed = _num_or(build.values.get("cut-feed"), pin_tool.feed_mm_min)
            plunge = _num_or(build.values.get("cut-vertfeed"), feed / 2)
            atomic_write_text(cdir / "pins.ngc", pins_ngc(
                pin_pos, pin_cfg, pin_tool.diameter_mm, zsafe=zsafe, zchange=zchange, feed=feed,
                plunge_feed=plunge, spindle=_num_or(build.values.get("cut-speed"), pin_tool.spindle_rpm)))
        if side == "bottom":
            combined(cdir, "back.ngc", "back", "front.ngc", True)
            combined(cdir, "outline.ngc", "front", "outline.ngc", True)
            m118_lines, comments = flip_messages(flip_axis, pin_cfg["diameter"] if pin_cfg else 3.0)
            intro = comments + (m118_lines if opts["m118_tool_messages"] else [])
        out_path = job_dir / fname
        try:
            merged = merge_gcode(cdir, order, out_path, resolver=resolver,
                                 m118=opts["m118_tool_messages"], auto_ext_out=opts["auto_ext_out"],
                                 category_overrides=dict(category_overrides, **{"pins.ngc": "endmill"}),
                                 reserved_numbers=library.used_numbers(), params=params,
                                 drill_z=_drill_z(build.values), file_roles=file_roles, intro=intro)
        except ValueError as e:
            raise PcbCamError(f"Nelze sestavit G-code: {e}") from e
        created_top.add(fname)
        first_merge = first_merge or merged
        tool_list = [merged.tools.tools[n] for n in sorted(merged.tools.tools)]
        for t in tool_list:
            all_tools.setdefault(t.number, t)
        title = OUTPUT_TITLES[side]
        if not merged.sections:
            messages.warning("no_output", f"{title}: nevznikl žádný G-code (vstupy neobsahují nic k obrábění)")
        all_sections += merged.sections
        # safety checks of every program
        has_outline = all(b.outline for b in boards)
        margin = _program_margin(roles, build.values, any(b.outline for b in boards),
                                 any(b.front for b in boards))
        label = "" if side is None else f"{'Strana A' if side == 'top' else 'Strana B'}: "
        for m in check_gcode_bounds(out_path, -margin, outline_present=has_outline and side is None).to_list():
            messages.add(m["level"], m["code"], label + m["message"])
        if stock is not None:
            messages.extend(check_stock_bounds(out_path, stock, margin, label=(label.rstrip(": ") or "G-code")))
        outputs.append((out_path, side, title, tool_list, merged.sections))
    _tool_messages([all_tools[n] for n in sorted(all_tools)], roles, messages)
    if messages.errors:
        for out_path, *_ in outputs:
            out_path.unlink(missing_ok=True)  # never leave an unsafe program behind
        _write_manifest(job_dir, created_top | {CONFIG_NAME, BOARDS_DIR})
        raise ValidationError(messages)

    tool_list = [all_tools[n] for n in sorted(all_tools)]
    atomic_write_text(job_dir / TOOLS_NAME, json.dumps([t.to_dict() for t in tool_list], indent=2) + "\n")
    _write_manifest(job_dir, created_top | {CONFIG_NAME, TOOLS_NAME, RESULT_NAME, BOARDS_DIR})
    ordered = _sorted_messages(messages)
    b0 = boards[0]
    board_info = {}
    if not multi and b0.check.board_bbox:
        bb = b0.check.board_bbox
        board_info = {"reference": b0.check.reference, "bbox": [round(v, 4) for v in bb],
                      "size": [round(bb[2] - bb[0], 4), round(bb[3] - bb[1], 4)],
                      "offset": [b0.check.offset[0], b0.check.offset[1]]}
    result = JobResult(
        job_dir=job_dir,
        gcode_path=outputs[0][0],
        tools=tool_list,
        sections=first_merge.sections,
        warnings=[m["message"] for m in ordered],
        stdout="\n".join(stdout),
        stderr="\n".join(stderr),
        svg_paths=svgs,
        config_path=job_dir / CONFIG_NAME,
        command=first_cmd or [],
        options=opts,
        messages=ordered,
        board=board_info,
        outputs=[_output_record(*o) for o in outputs],
        boards=[_board_record(b) for b in boards],
        stock=dict(stock) if stock else None,
        layout_ok=layout_ok,
        double_sided=double_sided,
        flip_axis=flip_axis if double_sided else None,
        alignment_pins=[{"x": round(x, 4), "y": round(y, 4), "diameter": pin_cfg["diameter"],
                         "depth": pin_cfg["depth"]} for x, y in pin_pos],
        used_areas=_used_areas(boards, stock, roles, build.values, pins=pin_pos,
                               pin_diameter=pin_cfg["diameter"] if pin_cfg else None,
                               double_sided=double_sided, flip_axis=flip_axis),
    )
    _write_result(job_dir, result, created_top | {CONFIG_NAME, TOOLS_NAME, RESULT_NAME})
    return result


def _used_areas(boards, stock, roles, values, *, pins=(), pin_diameter=None, double_sided=False,
                flip_axis="x") -> list[dict]:
    """Areas of the stock the job cuts away (pcbcam.stock.used_areas): each board's placed rectangle +
    the reach of the tool around it (outline cutter radius; isolation reach for a board without
    outline) + a safety margin; alignment pins; mirrored too for a double-sided job."""
    if not stock:
        return []
    out_tool, iso = roles.get("outline"), roles.get("isolation")
    specs = []
    for b in boards:
        if not b.size:
            continue
        if b.outline and out_tool:
            reach = out_tool.diameter_mm / 2
        elif b.front and iso:
            reach = _num_or(values.get("isolation-width"), 0.0) + iso.diameter_mm
        else:
            reach = 0.0
        specs.append({"name": b.name, "rect": placed_bbox(b.size[0], b.size[1], b.placement), "reach": reach})
    return stock_used_areas(specs, stock, pins=pins, pin_diameter=pin_diameter, double_sided=double_sided,
                            flip_axis=flip_axis)


def _num_or(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _params_text(info: ToolInfo) -> str:
    parts = []
    if info.spindle_rpm is not None:
        parts.append(f"{cz_num(info.spindle_rpm, 0)} ot/min")
    if info.feed_mm_min is not None:
        parts.append(f"posuv {cz_num(info.feed_mm_min, 1)} mm/min")
    if info.depth_mm is not None:
        parts.append(f"hloubka {cz_num(info.depth_mm, 3)} mm")
    return ", ".join(parts) or "neznámé"
