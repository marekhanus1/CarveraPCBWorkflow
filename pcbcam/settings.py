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
    # Emit M331.3 (Auto Ext. Out: Ext output follows the spindle) - Community firmware >= 2.2.0c only
    "auto_ext_out": False,
}

# Options the library sets itself; overriding them would break the job directory layout.
RESERVED_KEYS = {"output-dir", "front", "back", "outline", "drill", "config", "cut-side",
                 "front-output", "back-output", "outline-output", "drill-output", "milldrill-output"}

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


def build_config(roles: dict[str, Tool], settings: dict | None = None,
                 drills_available=None, output_dir: str = ".") -> ConfigBuild:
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
                f"Milled holes use feed/speed of the outline tool {outline.name!r}, "
                f"not of {tool.name!r} (pcb2gcode limitation)")

    if drills_available is not None:
        diameters = sorted({round(float(d), 3) for d in drills_available})
        if any(d <= 0 for d in diameters):
            raise ValueError(f"Invalid drill diameter in {drills_available!r}")
        if diameters:
            values["drills-available"] = ",".join(format_diameter(d) for d in diameters)

    for key, value in (settings or {}).items():
        if key in RESERVED_KEYS:
            raise ValueError(f"Setting {key!r} is managed by the job and cannot be overridden")
        if key in DEFAULT_OPTIONS:
            raise ValueError(f"{key!r} is a post-processing option, pass it in options=")
        if value is None:
            values.pop(key, None)
        else:
            values[key] = value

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
