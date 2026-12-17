"""Excellon drill file helpers (pure Python, no Qt)."""

import re

TOOL_DEF_RE = re.compile(r"^T(\d+)\S*?C([\d.]+)")
TOOL_SELECT_RE = re.compile(r"^T(\d+)$")


def format_diameter(d: float) -> str:
    """0.8 -> '0.8', 1.0 -> '1', 0.1234 -> '0.123'."""
    return f"{d:.3f}".rstrip("0").rstrip(".")


def parse_drill_sizes(path) -> dict:
    """Return {diameter_mm: hole_count} from an Excellon drill file.

    Tools that are defined but never used have a count of 0. Raises ValueError on a malformed
    tool definition (callers treat an empty result as "no holes").
    """
    scale = 1.0
    tools = {}  # tool number -> diameter in mm
    counts = {}  # tool number -> hole count
    current = None
    with open(path, errors="replace") as f:
        for line in f:
            line = line.strip().upper()
            if line.startswith("INCH") or line == "M72":
                scale = 25.4
            elif line.startswith("METRIC") or line == "M71":
                scale = 1.0
            elif m := TOOL_DEF_RE.match(line):
                try:
                    diameter = float(m.group(2))
                except ValueError:
                    raise ValueError(f"{path}: neplatná definice vrtáku {line!r}") from None
                tools[int(m.group(1))] = diameter * scale
            elif m := TOOL_SELECT_RE.match(line):
                current = int(m.group(1))
            elif current is not None and line[:1] in ("X", "Y"):
                counts[current] = counts.get(current, 0) + 1

    sizes = {}
    for tool, diameter in tools.items():
        d = round(diameter, 3)
        if d > 0:
            sizes[d] = sizes.get(d, 0) + counts.get(tool, 0)
    return sizes
