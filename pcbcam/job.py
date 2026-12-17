"""Generate a Carvera program for one PCB job in its own directory."""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path

from .excellon import format_diameter, parse_drill_sizes
from .gcode import SINGLE_SIDED_ORDER, ToolInfo, atomic_write_text, merge_gcode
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

log = logging.getLogger(__name__)

MERGED_NAME = "merged.nc"
TOOLS_NAME = "tools.json"
CONFIG_NAME = "pcb2gcode.cfg"
RESULT_NAME = "job.json"
PCB2GCODE_BIN = os.environ.get("PCB2GCODE", "pcb2gcode")

# Hidden list of every file the last run created in the job directory (written right after
# pcb2gcode, also when it fails), so the next run removes exactly those files.
MANIFEST_NAME = ".pcbcam-files.json"
# pcb2gcode outputs merged into the program (single sided, front only)
PCB2GCODE_OUTPUTS = ("front.ngc", "back.ngc", "outline.ngc", "drill.ngc", "milldrill.ngc")
# Files generate_job() owns inside a job directory; only these (plus the files listed in the
# manifest / previous job.json) are removed before a run - never other *.svg / *.ngc files.
_GENERATED_NAMES = (MERGED_NAME, TOOLS_NAME, CONFIG_NAME, RESULT_NAME, MANIFEST_NAME) + PCB2GCODE_OUTPUTS \
    + tuple(n + "_patched.nc" for n in PCB2GCODE_OUTPUTS)


class PcbCamError(RuntimeError):
    """Base class of errors raised by generate_job()."""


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
    return ", ".join(format_diameter(d) for d in sorted(sizes))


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
                f"Fréza pro díry {milldrill.name!r} ({format_diameter(milldrill.diameter_mm)} mm) není menší "
                f"než nejmenší frézovaná díra {format_diameter(min(to_mill))} mm – díra by byla větší")
    infos = []
    if drills is not None and to_drill:
        bad = []
        for d in to_drill:
            best = min(drills, key=lambda x: abs(x - d)) if drills else None
            if best is None or abs(best - d) > tolerance + 1e-6:
                bad.append(d)
            elif abs(best - d) > 1e-6:
                infos.append(f"Díry {format_diameter(d)} mm se vrtají vrtákem {format_diameter(best)} mm")
        if bad:
            limit = "" if math.isinf(threshold) else (
                f"; díry od {format_diameter(threshold)} mm se frézují")
            raise PcbCamError(
                f"Díry {_fmt_sizes(bad)} mm nelze vyvrtat žádným dostupným vrtákem "
                f"(dostupné: {_fmt_sizes(drills) or 'žádné'} mm, tolerance ±{format_diameter(tolerance)} mm{limit}). "
                f"Přidej vhodný vrták, nebo uprav min-milldrill-hole-diameter.")
    return infos


def generate_job(job_dir, front=None, outline=None, drill=None, back=None, *,
                 tools=None, settings=None, options=None, drills_available=None,
                 library: ToolLibrary | None = None, library_path=None,
                 pcb2gcode_bin: str | None = None, timeout: float | None = 600,
                 drill_tolerance: float = DRILL_TOLERANCE_MM) -> JobResult:
    """Run pcb2gcode for one board and merge its output into `<job_dir>/merged.nc`.

    job_dir           directory of this job (created if missing); only files generated by a
                      previous run in it are removed, nothing outside it is touched
    front/back/outline/drill
                      input Gerber / Excellon files (any may be None); `back` (double sided
                      boards) is not supported yet and raises PcbCamError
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
    """
    job_dir = Path(job_dir).expanduser().resolve()
    job_dir.mkdir(parents=True, exist_ok=True)
    library = library or ToolLibrary.load(library_path, create=library_path is None)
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

    if back:
        # pcb2gcode would put the back side after the outline (board already cut out) with no
        # flip / re-registration step - unusable on the machine
        raise PcbCamError("Oboustranné desky (zadní strana / --back) zatím nejsou podporované – "
                          "vygeneruj jen jednostrannou desku (přední měď, obrys, vrtání).")
    front_p = _abs_input(front, "Front copper")
    outline_p = _abs_input(outline, "Outline")
    drill_p = _abs_input(drill, "Drill")
    if not any((front_p, outline_p, drill_p)):
        raise ValueError("No input files given")

    library.assign_missing_numbers()  # in-memory libraries built without numbers
    library.validate()
    drills = normalize_drills(drills_available)
    selection = ToolSelection.coerce(tools)
    if selection.drill is None and (auto := auto_drill_role(library, drills)):
        selection = replace(selection, drill=auto)
    roles = selection.resolve(library)
    build = build_config(roles, settings, drills, output_dir=str(job_dir), drill_tolerance=drill_tolerance)
    warnings = list(build.warnings)
    if drill_p:
        warnings += _plan_holes(drill_p, build.values, drills, float(drill_tolerance), roles.get("milldrill"))

    clean_job_dir(job_dir)
    config_path = job_dir / CONFIG_NAME
    atomic_write_text(config_path, render_config(build.values))

    binary = pcb2gcode_bin or PCB2GCODE_BIN
    # relative config path (cwd = job_dir): --config is a list option in pcb2gcode, an absolute
    # path containing spaces or commas would be split
    cmd = [binary, "--config", CONFIG_NAME]
    if front_p:
        cmd += ["--front", str(front_p)]
    if outline_p:
        cmd += ["--outline", str(outline_p)]
    if drill_p:
        cmd += ["--drill", str(drill_p)]
    cmd += ["--cut-side", "front", "--drill-side", "front"]

    log.info("Job %s: %s", job_dir, " ".join(cmd))
    if shutil.which(binary) is None and not os.path.isfile(binary):
        raise Pcb2GcodeError(f"pcb2gcode not found ({binary})", command=cmd)
    before = {p.name for p in job_dir.iterdir()}
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              cwd=job_dir, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        _write_manifest(job_dir, {p.name for p in job_dir.iterdir() if p.is_file()} - before)
        raise Pcb2GcodeError(f"pcb2gcode timed out after {timeout} s", stdout=_decode(e.stdout),
                             stderr=_decode(e.stderr), command=cmd) from e
    created = {p.name for p in job_dir.iterdir() if p.is_file()} - before
    _write_manifest(job_dir, created)
    log.debug("pcb2gcode stdout:\n%s", proc.stdout)
    if proc.stderr.strip():
        log.info("pcb2gcode stderr:\n%s", proc.stderr.strip())
    if proc.returncode != 0:
        raise Pcb2GcodeError(f"pcb2gcode failed (code {proc.returncode}):\n{proc.stderr.strip()}",
                             returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr, command=cmd)
    for line in proc.stderr.splitlines():
        line = line.strip()
        if line.lower().startswith(("warning", "info:")) or "WARNING" in line:
            warnings.append(line)

    order = SINGLE_SIDED_ORDER
    category_overrides = {}
    if iso := roles.get("isolation"):
        category_overrides = {"front.ngc": iso.type, "back.ngc": iso.type}
    try:
        drill_z = float(build.values["zdrill"]) if "zdrill" in build.values else None
    except (TypeError, ValueError):
        drill_z = None
    try:
        merged = merge_gcode(job_dir, order, job_dir / MERGED_NAME,
                             resolver=_make_resolver(roles, library),
                             m118=opts["m118_tool_messages"], auto_ext_out=opts["auto_ext_out"],
                             category_overrides=category_overrides,
                             reserved_numbers=library.used_numbers(),
                             params=_make_params(build.values), drill_z=drill_z)
    except ValueError as e:
        raise PcbCamError(f"Nelze sestavit G-code: {e}") from e
    if not merged.sections:
        warnings.append("pcb2gcode produced no G-code files")
    merged_files = {s.file for s in merged.sections}
    for ngc in sorted(n for n in created if n.endswith(".ngc") and n not in merged_files):
        warnings.append(f"VAROVÁNÍ: pcb2gcode vytvořil {ngc}, který není součástí výsledného G-code")
    drill_role = roles.get("drill")
    for n in sorted(merged.tools.tools):
        info = merged.tools.tools[n]
        if info.library_id is None:
            src = f" (z vrtáku {drill_role.id!r})" if info.category == "drill" and drill_role else ""
            warnings.append(
                f"T{info.number} ({info.name}) is not in the tool library – číslo T{info.number} není trvalé: "
                f"pokud v kleštině zůstal nástroj T{info.number} z jiné úlohy, firmware výměnu i měření "
                f"délky přeskočí. Použité parametry{src}: {_params_text(info)}. Přidej nástroj do knihovny.")
    for n in sorted(merged.tools.tools):
        info = merged.tools.tools[n]
        if info.spindle_rpm is not None and info.spindle_rpm > AIR_FIRMWARE_MAX_RPM:
            warnings.append(
                f"T{info.number} ({info.name}): otáčky {info.spindle_rpm:g} ot/min – firmware Carvera Air "
                f"omezí otáčky na {AIR_FIRMWARE_MAX_RPM} ot/min (výchozí spindle.max_rpm)")

    tool_list = [merged.tools.tools[n] for n in sorted(merged.tools.tools)]
    atomic_write_text(job_dir / TOOLS_NAME, json.dumps([t.to_dict() for t in tool_list], indent=2) + "\n")

    result = JobResult(
        job_dir=job_dir,
        gcode_path=job_dir / MERGED_NAME,
        tools=tool_list,
        sections=merged.sections,
        warnings=warnings,
        stdout=proc.stdout,
        stderr=proc.stderr,
        svg_paths=sorted(job_dir / n for n in created if n.endswith(".svg")),
        config_path=config_path,
        command=cmd,
        options=opts,
    )
    record = result.to_dict()
    record["generated_files"] = sorted(created | {MERGED_NAME, TOOLS_NAME, CONFIG_NAME, RESULT_NAME}
                                       | {n + "_patched.nc" for n in merged_files})
    atomic_write_text(job_dir / RESULT_NAME, json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    for w in warnings:
        log.warning("%s", w)
    return result


def _params_text(info: ToolInfo) -> str:
    parts = []
    if info.spindle_rpm is not None:
        parts.append(f"{info.spindle_rpm:g} ot/min")
    if info.feed_mm_min is not None:
        parts.append(f"posuv {info.feed_mm_min:g} mm/min")
    if info.depth_mm is not None:
        parts.append(f"hloubka {info.depth_mm:g} mm")
    return ", ".join(parts) or "neznámé"
