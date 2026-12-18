"""Machine/job settings and generation of the per-job pcb2gcode config file.

The pcb2gcode config of a job is assembled from three layers:
  1. DEFAULT_SETTINGS  - machine / board settings (same values as the former config.cfg)
  2. the tools selected from the tool library for each role (isolation, outline, milldrill, drill)
  3. per-job overrides (any pcb2gcode option, except the reserved ones below)
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .excellon import format_diameter
from .tool_library import ROLES, Tool, ToolLibrary, ToolLibraryError
from .validate import cz_dia

# Machine / board settings in pcb2gcode option names; values equal the former config.cfg.
DEFAULT_SETTINGS = {
    "zsafe": 1.5,
    "zchange": 30,
    "spinup-time": 1,
    "metric": 1,
    "metricoutput": 1,
    "nog64": 1,
    "mirror-axis": 25,
    "milling-overlap": "20%",
    "isolation-width": 5,
    "nog91-1": 1,
    "nog81": 1,
    # milled holes: depth (through the board) and the smallest hole that is milled instead of drilled
    "zmilldrill": -2,
    "drill-side": "front",
    "min-milldrill-hole-diameter": 1.7,
}

# Options of the G-code post-processing (not pcb2gcode options).
DEFAULT_OPTIONS = {
    # "M118 Change tool T<n>: <name>, dia <d> mm" before every tool change (firmware 2.1.0c and 2.3.x print it)
    "m118_tool_messages": True,
    # Emit M331.3 at the start / M332.3 at the end (Auto Ext. Out: Ext output = dust extraction follows
    # the spindle) - Community firmware >= 2.2.0c; older firmware ignores the line. On by default.
    "auto_ext_out": True,
}

# Options the library sets itself; overriding them would break the job directory layout.
RESERVED_KEYS = {"output-dir", "front", "back", "outline", "drill", "config", "cut-side",
                 "front-output", "back-output", "outline-output", "drill-output", "milldrill-output",
                 "drill-side", "drills-available", "basename", "noconfigfile"}

# Holes are snapped to an available drill only within this tolerance [mm] (both directions).
DRILL_TOLERANCE_MM = 0.15
# The smallest milled hole must be at least this much larger than the milldrill end mill.
MILLDRILL_MARGIN_MM = 0.1

# Tool parameters come from the tool library; overriding them per job would make the G-code
# header / M118 name a tool whose parameters are not the ones used.
TOOL_KEYS = {
    "mill-diameters", "zwork", "mill-feed", "mill-speed", "mill-vertfeed", "mill-infeed",
    "cutter-diameter", "zcut", "cut-feed", "cut-speed", "cut-vertfeed", "cut-infeed",
    "zdrill", "drill-feed", "drill-speed", "milldrill-diameter",
}
# Options that must keep the value of DEFAULT_SETTINGS (units, G-code dialect the merge relies on).
FIXED_KEYS = {"metric": 1, "metricoutput": 1, "nog64": 1, "nog91-1": 1, "nog81": 1}
# Options that would inject foreign G-code, remove tool changes, probe, or break the drill/tool mapping.
FORBIDDEN_KEYS = {
    "preamble", "preamble-text", "postamble", "pre-milling-gcode", "post-milling-gcode", "nom6",
    "software", "onedrill", "milldrill", "drill-front", "cut-front", "svg", "g64", "no-export",
    "al-front", "al-back", "al-x", "al-y", "al-probefeed", "al-probe-on", "al-probe-off",
    "al-probecode", "al-probevar", "al-setzzero", "zero-start",
}


def _num(key, value):
    if isinstance(value, bool):
        raise ValueError(f"Nastavení {key}: očekávám číslo, zadáno {value!r}")
    if isinstance(value, str):
        try:
            value = float(value.strip().replace(",", "."))
        except ValueError:
            raise ValueError(f"Nastavení {key}: očekávám číslo, zadáno {value!r}") from None
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Nastavení {key}: očekávám konečné číslo, zadáno {value!r}")
    return value


def _range(lo=None, hi=None, lo_incl=True, hi_incl=True, integer=False):
    def check(key, value):
        v = _num(key, value)
        if integer and v != int(v):
            raise ValueError(f"Nastavení {key}: očekávám celé číslo, zadáno {value!r}")
        if lo is not None and (v < lo or (not lo_incl and v == lo)):
            raise ValueError(f"Nastavení {key}: musí být {'>=' if lo_incl else '>'} {lo:g}, zadáno {value!r}")
        if hi is not None and (v > hi or (not hi_incl and v == hi)):
            raise ValueError(f"Nastavení {key}: musí být {'<=' if hi_incl else '<'} {hi:g}, zadáno {value!r}")
        return int(v) if integer else v
    return check


def _flag(key, value):
    try:
        return parse_bool(value)
    except ValueError:
        raise ValueError(f"Nastavení {key}: očekávám 0/1 (true/false), zadáno {value!r}") from None


def _overlap(key, value):
    if isinstance(value, str) and value.strip().endswith("%"):
        _range(0, 100, lo_incl=False, hi_incl=False)(key, value.strip()[:-1])
        return value.strip()
    return _range(0, None, lo_incl=False)(key, value)


def _choice(*choices):
    def check(key, value):
        if not isinstance(value, str) or value.strip() not in choices:
            raise ValueError(f"Nastavení {key}: povolené hodnoty {', '.join(choices)}, zadáno {value!r}")
        return value.strip()
    return check


def _min_milldrill(key, value):
    if isinstance(value, str) and value.strip().lower() == "inf":
        return "inf"  # pcb2gcode: no milled holes
    return _range(0, None, lo_incl=False)(key, value)


# Per-job overridable pcb2gcode options and their validators (anything else is rejected).
SETTING_VALIDATORS = {
    "zsafe": _range(0, 50, lo_incl=False),
    "zchange": _range(0, 100, lo_incl=False),
    "spinup-time": _range(0, 60),
    "mirror-axis": _range(),
    "milling-overlap": _overlap,
    "isolation-width": _range(0, 50),
    "extra-passes": _range(0, 50, integer=True),
    "offset": _range(0, 10),
    "tolerance": _range(0, 1, lo_incl=False),
    "voronoi": _flag,
    "optimise": _range(0, 1),
    "eulerian-paths": _flag,
    "tsp-2opt": _flag,
    "path-finding-limit": _range(0, None, integer=True),
    "preserve-thermal-reliefs": _flag,
    "invert-gerbers": _flag,
    "draw-gerber-lines": _flag,
    "fill-outline": _flag,
    "vectorial": _flag,
    "backtrack": _range(0, None),
    "mill-feed-direction": _choice("climb", "conventional", "any"),
    "bridges": _range(0, 20),
    "bridgesnum": _range(0, 50, integer=True),
    "zbridges": _range(-5, 0, hi_incl=True),
    "g0-vertical-speed": _range(0, None, lo_incl=False),
    "g0-horizontal-speed": _range(0, None, lo_incl=False),
    "zmilldrill": _range(-5, 0, hi_incl=False),
    "min-milldrill-hole-diameter": _min_milldrill,
    "x-offset": _range(),
    "y-offset": _range(),
    "mirror-absolute": _flag,
    "ignore-warnings": _flag,
    "single-thread": _flag,
}


def parse_bool(value) -> bool:
    """Strict bool: True/False, 1/0, "1"/"0", "true"/"false", "yes"/"no", "on"/"off"."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, float) and value in (0.0, 1.0):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("1", "true", "yes", "on", "ano"):
            return True
        if v in ("0", "false", "no", "off", "ne", ""):
            return False
    raise ValueError(f"expected a boolean, got {value!r}")


def validate_setting(key: str, value):
    """Validate one per-job pcb2gcode override; return the normalized value (None = remove)."""
    if not isinstance(key, str):
        raise ValueError(f"Neplatný klíč nastavení {key!r}")
    if key in RESERVED_KEYS:
        raise ValueError(f"Setting {key!r} is managed by the job and cannot be overridden")
    if key in DEFAULT_OPTIONS:
        raise ValueError(f"{key!r} is a post-processing option, pass it in options=")
    if key in TOOL_KEYS:
        raise ValueError(f"Nastavení {key!r} pochází z knihovny nástrojů – změň parametry nástroje v knihovně "
                         f"(jinak by hlavička G-code uváděla nástroj s jinými parametry)")
    if key in FIXED_KEYS:
        try:
            ok = value is not None and parse_bool(value) is bool(FIXED_KEYS[key])
        except ValueError:
            ok = False
        if ok:
            return FIXED_KEYS[key]
        raise ValueError(f"Nastavení {key!r} musí zůstat {FIXED_KEYS[key]} (na tom závisí G-code pro Carveru)")
    if key == "zero-start":
        raise ValueError("Nastavení 'zero-start' není povolené: počátek X0 Y0 nastavuje pcbcam sám (levý dolní "
                         "roh obrysu, stejný posun pro všechny vrstvy); x-offset / y-offset se k němu přičtou")
    if key in FORBIDDEN_KEYS:
        raise ValueError(f"Nastavení {key!r} není povolené (vložilo by cizí G-code, odstranilo výměny "
                         f"nástrojů nebo rozbilo přiřazení vrtáků)")
    validator = SETTING_VALIDATORS.get(key)
    if validator is None:
        raise ValueError(f"Neznámé nebo nepovolené nastavení {key!r}; povolená: {', '.join(sorted(SETTING_VALIDATORS))}")
    if value is None:
        return None
    return validator(key, value)

# Key order of the generated file (same order as the former config.cfg); other keys follow.
CONFIG_ORDER = [
    "zsafe", "zchange", "spinup-time", "metric", "metricoutput", "nog64", "output-dir", "mirror-axis",
    None,
    "milling-overlap", "mill-diameters", "zwork", "isolation-width", "mill-feed", "mill-speed",
    "mill-vertfeed", "mill-infeed",
    None,
    "cutter-diameter", "zcut", "cut-infeed", "cut-feed", "cut-speed", "cut-vertfeed",
    None,
    "zdrill", "drill-feed", "drill-speed", "nog91-1", "nog81", "zmilldrill", "drill-side",
    "milldrill-diameter", "min-milldrill-hole-diameter", "drills-available",
]


@dataclass
class ToolSelection:
    """Library tool ids used for the job roles; None = take the library default."""

    isolation: str | None = None
    outline: str | None = None
    milldrill: str | None = None
    drill: str | None = None

    @classmethod
    def coerce(cls, value) -> ToolSelection:
        if value is None:
            return cls()
        if isinstance(value, cls):
            return value
        if isinstance(value, dict):
            unknown = set(value) - set(ROLES)
            if unknown:
                raise ToolLibraryError(f"Unknown tool role(s) {sorted(unknown)}; known: {sorted(ROLES)}")
            return cls(**value)
        raise TypeError(f"tools must be a ToolSelection or dict, got {type(value).__name__}")

    def resolve(self, library: ToolLibrary) -> dict[str, Tool]:
        resolved = {}
        for role in ROLES:
            tool_id = getattr(self, role) or library.defaults.get(role)
            if tool_id is None:
                continue
            tool = library.get(tool_id)
            library.check_role(role, tool)
            resolved[role] = tool
        return resolved


@dataclass
class ConfigBuild:
    values: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def format_value(value) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite config value {value!r}")
        return f"{value:.6f}".rstrip("0").rstrip(".") if value != int(value) else str(int(value))
    return str(value)


def normalize_drills(drills_available) -> list[float] | None:
    """Sorted unique drill diameters [mm]; None = use the hole sizes of the drill file."""
    if drills_available is None:
        return None
    if isinstance(drills_available, (str, bytes)) or not hasattr(drills_available, "__iter__"):
        raise ValueError(f"drills_available must be a list of diameters, got {drills_available!r}")
    out = set()
    for d in drills_available:
        try:
            v = float(d.replace(",", ".") if isinstance(d, str) else d)
        except (TypeError, ValueError):
            raise ValueError(f"Neplatný průměr vrtáku {d!r}") from None
        if isinstance(d, bool) or not math.isfinite(v) or not 0 < v <= 10:
            raise ValueError(f"Neplatný průměr vrtáku {d!r} (musí být číslo v intervalu (0, 10] mm)")
        out.add(round(v, 3))
    return sorted(out)


def build_config(roles: dict[str, Tool], settings: dict | None = None,
                 drills_available=None, output_dir: str = ".",
                 drill_tolerance: float = DRILL_TOLERANCE_MM) -> ConfigBuild:
    """Return the pcb2gcode option values for a job (not yet rendered)."""
    build = ConfigBuild()
    values = dict(DEFAULT_SETTINGS)
    values["output-dir"] = output_dir

    if tool := roles.get("isolation"):
        if tool.depth_mm is None:
            raise ToolLibraryError(f"Isolation tool {tool.id!r} needs depth_mm (zwork)")
        values.update({"mill-diameters": tool.diameter_mm, "zwork": tool.depth_mm,
                       "mill-feed": tool.feed_mm_min, "mill-speed": tool.spindle_rpm})
        if tool.plunge_mm_min is not None:
            values["mill-vertfeed"] = tool.plunge_mm_min
        if tool.stepdown_mm is not None:
            values["mill-infeed"] = tool.stepdown_mm

    if tool := roles.get("outline"):
        if tool.depth_mm is None:
            raise ToolLibraryError(f"Outline tool {tool.id!r} needs depth_mm (zcut)")
        values.update({"cutter-diameter": tool.diameter_mm, "zcut": tool.depth_mm,
                       "cut-feed": tool.feed_mm_min, "cut-speed": tool.spindle_rpm})
        if tool.stepdown_mm is not None:
            values["cut-infeed"] = tool.stepdown_mm
        if tool.plunge_mm_min is not None:
            values["cut-vertfeed"] = tool.plunge_mm_min

    if tool := roles.get("drill"):
        if tool.depth_mm is None:
            raise ToolLibraryError(f"Drill {tool.id!r} needs depth_mm (zdrill)")
        values.update({"zdrill": tool.depth_mm, "drill-feed": tool.feed_mm_min,
                       "drill-speed": tool.spindle_rpm})

    if tool := roles.get("milldrill"):
        values["milldrill-diameter"] = tool.diameter_mm
        outline = roles.get("outline")
        # pcb2gcode mills holes with a copy of the outline cutter (only diameter/depth differ)
        if outline and tool.id != outline.id and (
                tool.feed_mm_min != outline.feed_mm_min or tool.spindle_rpm != outline.spindle_rpm):
            build.warnings.append(
                f"Milled holes use feed/speed of the outline tool {outline.name!r} "
                f"(feed {outline.feed_mm_min:g} mm/min, {outline.spindle_rpm:g} rpm), "
                f"not of {tool.name!r} (feed {tool.feed_mm_min:g} mm/min, {tool.spindle_rpm:g} rpm) "
                f"(pcb2gcode limitation)")

    tol = _range(0, 1)("drill_tolerance", drill_tolerance)
    diameters = normalize_drills(drills_available)
    if diameters:
        # pcb2gcode syntax <diameter>:<-tol>:<+tol>: a hole is rounded only to a drill within the
        # tolerance (holes outside it are rejected earlier by generate_job, never shrunk)
        t = format_diameter(tol) if tol else "0"
        values["drills-available"] = ",".join(f"{format_diameter(d)}:-{t}:+{t}" for d in diameters)

    if settings is not None and not isinstance(settings, dict):
        raise ValueError(f"settings must be a dict, got {type(settings).__name__}")
    for key, value in (settings or {}).items():
        value = validate_setting(key, value)
        if value is None:
            values.pop(key, None)
        else:
            values[key] = value

    zsafe = _num("zsafe", values.get("zsafe", 0))
    if "zchange" in values and _num("zchange", values["zchange"]) < zsafe:
        raise ValueError(f"Nastavení zchange ({values['zchange']}) musí být >= zsafe ({values['zsafe']})")

    # milled holes: the end mill must be clearly smaller than the smallest milled hole
    if (md := roles.get("milldrill")) and "min-milldrill-hole-diameter" in values:
        current = values["min-milldrill-hole-diameter"]
        minimum = round(md.diameter_mm + MILLDRILL_MARGIN_MM, 3)
        if current != "inf" and float(current) < minimum:
            values["min-milldrill-hole-diameter"] = minimum
            build.warnings.append(
                f"Nejmenší frézovaná díra zvětšena z {cz_dia(float(current))} na "
                f"{cz_dia(minimum)} mm (fréza {md.name!r} má průměr {cz_dia(md.diameter_mm)} mm)")

    build.values = values
    return build


def render_config(values: dict) -> str:
    """Render option values as a pcb2gcode config file (key=value lines)."""
    lines = []
    for key in CONFIG_ORDER:
        if key is None:
            if lines and lines[-1] != "":
                lines.append("")
        elif key in values:
            lines.append(f"{key}={format_value(values[key])}")
    extra = [k for k in values if k not in CONFIG_ORDER]
    if extra:
        lines.append("")
        lines += [f"{k}={format_value(values[k])}" for k in extra]
    for k in values:
        if "\n" in format_value(values[k]) or "\n" in k:
            raise ValueError(f"Newline in config option {k!r}")
    return "\n".join(lines).strip() + "\n"


def parse_config(text: str) -> dict:
    """Parse a key=value pcb2gcode config into {key: str value} (comments/blank lines ignored)."""
    result = {}
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        key, value = line.split("=", 1)
        result[key.strip()] = value.strip()
    return result
