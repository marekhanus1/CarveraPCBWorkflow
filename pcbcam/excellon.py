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


# ---- full reader (hole positions) for the input checks -----------------------------------

_COORD_RE = re.compile(r"([XY])([+-]?[\d.]+)")
_FORMAT_RE = re.compile(r"(?:FILE_FORMAT\s*=\s*|FORMAT\s*=\s*\{\s*)(\d)\s*:\s*(\d)")
_UNIT_RE = re.compile(r"^(METRIC|INCH)\s*(?:,\s*(LZ|TZ))?\s*(?:,\s*(0*)\.(0*))?")


class DrillHole:
    __slots__ = ("x", "y", "diameter", "tool")

    def __init__(self, x, y, diameter, tool):
        self.x, self.y, self.diameter, self.tool = x, y, diameter, tool

    def __repr__(self):
        return f"DrillHole({self.x:g}, {self.y:g}, d={self.diameter:g}, T{self.tool})"


class DrillData:
    def __init__(self, path):
        self.path = str(path)
        self.units = None  # "mm" / "in" as declared
        self.zeros = None  # "LZ" / "TZ" as declared
        self.integer_coords = False  # coordinates without decimal point were found
        self.format = None  # (int digits, decimal digits) if declared
        self.tools = {}  # number -> diameter mm
        self.holes: list[DrillHole] = []
        self.attributes = {}  # TF.<name> -> values (KiCad "; #@! TF.FileFunction,Plated,1,2,PTH")
        self.has_header = False
        self.max_abs = 0.0

    @property
    def bbox(self):
        if not self.holes:
            return None
        return (min(h.x - h.diameter / 2 for h in self.holes), min(h.y - h.diameter / 2 for h in self.holes),
                max(h.x + h.diameter / 2 for h in self.holes), max(h.y + h.diameter / 2 for h in self.holes))


def parse_drill_file(path) -> DrillData:
    """Read hole positions [mm] of an Excellon file (decimal or integer coordinates, slots G85 /
    routed M15-M16 as their end points). Raises ValueError for unreadable content."""
    data = DrillData(path)
    with open(path, "rb") as f:
        raw = f.read()
    if b"\0" in raw[:4096]:
        raise ValueError("binární soubor, nejde o Excellon")
    lines = raw.decode("utf-8", errors="replace").splitlines()
    scale = None
    current = None
    x = y = None
    in_header = False

    def number(value: str, digits) -> float:
        if "." in value:
            return float(value)
        data.integer_coords = True
        idig, ddig = digits
        sign = -1 if value.startswith("-") else 1
        d = value.lstrip("+-")
        if not d.isdigit():
            raise ValueError(f"neplatná souřadnice {value!r}")
        if data.zeros == "LZ":  # leading zeros kept, trailing suppressed
            d = d.ljust(idig + ddig, "0")
        return sign * int(d) / 10 ** ddig

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(";"):
            body = line[1:].strip()
            if body.startswith("#@!"):
                attr = body[3:].strip()
                if attr.startswith("TF."):
                    name, _, values = attr[3:].partition(",")
                    data.attributes[name.strip()] = [v.strip() for v in values.split(",")]
            if m := _FORMAT_RE.search(body):
                data.format = (int(m.group(1)), int(m.group(2)))
            continue
        up = line.upper()
        if up.startswith("M48"):
            in_header = data.has_header = True
            continue
        if up in ("%", "M95"):
            in_header = False
            continue
        if m := _UNIT_RE.match(up):
            data.units = "mm" if m.group(1) == "METRIC" else "in"
            scale = 1.0 if m.group(1) == "METRIC" else 25.4
            if m.group(2):
                data.zeros = m.group(2)
            if m.group(3) is not None and m.group(4) is not None and (m.group(3) or m.group(4)):
                data.format = (len(m.group(3)), len(m.group(4)))
            continue
        if up == "M71":
            data.units, scale = "mm", 1.0
            continue
        if up == "M72":
            data.units, scale = "in", 25.4
            continue
        if m := TOOL_DEF_RE.match(up):
            try:
                data.tools[int(m.group(1))] = float(m.group(2)) * (scale or 25.4)
            except ValueError:
                raise ValueError(f"neplatná definice vrtáku {line!r}") from None
            if not in_header:
                current = int(m.group(1))
            continue
        if m := re.match(r"^T(\d+)", up):
            current = int(m.group(1))
            continue
        if up.startswith(("M30", "M00")):
            break
        if "X" in up or "Y" in up:
            digits = data.format or ((3, 3) if (scale or 25.4) == 1.0 else (2, 4))
            s = scale or 25.4
            points = []
            for part in re.split(r"G85", up):
                for letter, value in _COORD_RE.findall(part):
                    if letter == "X":
                        x = number(value, digits) * s
                    else:
                        y = number(value, digits) * s
                if x is not None and y is not None:
                    points.append((x, y))
            if current is None or current == 0:
                continue
            d = data.tools.get(current, 0.0)
            for px, py in points:
                data.holes.append(DrillHole(px, py, d, current))
                data.max_abs = max(data.max_abs, abs(px), abs(py))
    return data


# ---- complete reader (holes + slots) and PTH/NPTH merge ------------------------------------

_TYPE_RE = re.compile(r"^;\s*TYPE\s*=\s*(PLATED|NON[_ -]?PLATED|MIXED)", re.I)


class Excellon:
    """Holes and slots [mm] of one Excellon file; tools in mm."""

    def __init__(self, path):
        self.path = str(path)
        self.tools: dict[int, float] = {}
        self.hits: list[tuple[int, float, float]] = []  # (tool, x, y)
        self.slots: list[tuple[int, float, float, float, float]] = []  # (tool, x1, y1, x2, y2)
        self.attributes: dict[str, list[str]] = {}
        self.type_comment: str | None = None  # Altium/other ";TYPE=PLATED" header comment
        self.units: str | None = None
        self.has_header = False

    @property
    def count(self) -> int:
        return len(self.hits) + len(self.slots)


def read_excellon(path) -> Excellon:
    """Read every hole and slot of an Excellon file in mm.

    Supports METRIC/INCH (M71/M72), LZ/TZ zero suppression, integer and decimal coordinates,
    G90/G91, G85 slots and routed slots (G00 start, M15, G01..., M16). Raises ValueError for
    content that cannot be understood (binary, routed arcs, bad numbers)."""
    ex = Excellon(path)
    with open(path, "rb") as f:
        raw = f.read()
    if b"\0" in raw[:4096]:
        raise ValueError("binární soubor, nejde o Excellon")
    scale = None
    zeros = None
    fmt = None
    current = None
    x = y = 0.0
    relative = False
    in_header = False
    routing = False  # between M15 and M16
    route_mode = False  # after G00 (router mode)

    def number(value: str, axis_scale: float) -> float:
        if "." in value:
            return float(value) * axis_scale
        sign = -1 if value.startswith("-") else 1
        d = value.lstrip("+-")
        if not d.isdigit():
            raise ValueError(f"neplatná souřadnice {value!r}")
        idig, ddig = fmt or ((3, 3) if axis_scale == 1.0 else (2, 4))
        if zeros == "LZ":
            d = d.ljust(idig + ddig, "0")
        return sign * int(d) / 10 ** ddig * axis_scale

    def coords(text: str, ox: float, oy: float):
        s = scale or 25.4
        nx, ny = ox, oy
        for letter, value in _COORD_RE.findall(text):
            v = number(value, s)
            if letter == "X":
                nx = ox + v if relative else v
            else:
                ny = oy + v if relative else v
        return nx, ny

    for raw_line in raw.decode("utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(";"):
            body = line[1:].strip()
            if body.startswith("#@!"):
                attr = body[3:].strip()
                if attr.startswith("TF."):
                    name, _, values = attr[3:].partition(",")
                    ex.attributes[name.strip()] = [v.strip() for v in values.split(",")]
            if m := _TYPE_RE.match(line):
                ex.type_comment = m.group(1).upper().replace("-", "_").replace(" ", "_")
            if m := _FORMAT_RE.search(body):
                fmt = (int(m.group(1)), int(m.group(2)))
            continue
        up = line.upper()
        if up.startswith("M48"):
            in_header = ex.has_header = True
            continue
        if up in ("%", "M95"):
            in_header = False
            continue
        if m := _UNIT_RE.match(up):
            ex.units = "mm" if m.group(1) == "METRIC" else "in"
            scale = 1.0 if m.group(1) == "METRIC" else 25.4
            if m.group(2):
                zeros = m.group(2)
            if m.group(3) is not None and m.group(4) is not None and (m.group(3) or m.group(4)):
                fmt = (len(m.group(3)), len(m.group(4)))
            continue
        if up == "M71":
            ex.units, scale = "mm", 1.0
            continue
        if up == "M72":
            ex.units, scale = "in", 25.4
            continue
        if m := TOOL_DEF_RE.match(up):
            try:
                ex.tools[int(m.group(1))] = float(m.group(2)) * (scale or 25.4)
            except ValueError:
                raise ValueError(f"neplatná definice vrtáku {line!r}") from None
            if not in_header:
                current = int(m.group(1))
            continue
        if m := re.match(r"^T(\d+)", up):
            current = int(m.group(1))
            continue
        if up.startswith(("M30", "M00")):
            break
        if up.startswith("G90"):
            relative = False
        elif up.startswith("G91"):
            relative = True
        if up.startswith("M15"):
            routing = True
            continue
        if up.startswith(("M16", "M17")):
            routing = False
            continue
        if up.startswith("G05"):
            route_mode = routing = False
            continue
        if up.startswith(("G02", "G03", "G2X", "G3X", "G2Y", "G3Y")) and routing:
            raise ValueError("frézované otvory s oblouky (G02/G03) nejsou podporované – "
                             "exportuj oválné díry v KiCadu jako G85")
        if "X" not in up and "Y" not in up:
            continue
        if up.startswith(("G00", "G0X", "G0Y")):
            route_mode = True
            x, y = coords(up, x, y)
            continue
        if current is None or current == 0:
            x, y = coords(up, x, y)
            continue
        if "G85" in up:
            first, _, second = up.partition("G85")
            x1, y1 = coords(first, x, y)
            x2, y2 = coords(second, x1, y1)
            ex.slots.append((current, x1, y1, x2, y2))
            x, y = x2, y2
            continue
        nx, ny = coords(up, x, y)
        if routing and (up.startswith(("G01", "G1X", "G1Y")) or route_mode):
            ex.slots.append((current, x, y, nx, ny))
        elif not route_mode:
            ex.hits.append((current, nx, ny))
        x, y = nx, ny
    return ex


def drill_file_kind(path, name: str | None = None, ex: Excellon | None = None) -> str:
    """"pth" / "npth" / "mixed" from X2 attributes, a ;TYPE= comment or the file name
    (KiCad *-PTH.drl / *-NPTH.drl); anything else (one combined file) is "mixed"."""
    if ex is None:
        try:
            ex = read_excellon(path)
        except (OSError, ValueError):
            ex = None
    if ex is not None:
        ff = [v.strip().lower() for v in ex.attributes.get("FileFunction", [])]
        if ff:
            if ff[0] == "nonplated" or "npth" in ff[1:]:
                return "npth"
            if ff[0] == "plated":
                return "pth"
            if ff[0] in ("mixedplating", "mixed"):
                return "mixed"
        if ex.type_comment:
            return {"PLATED": "pth", "MIXED": "mixed"}.get(ex.type_comment, "npth")
    stem = re.sub(r"\.[^./\\]*$", "", re.split(r"[/\\]", str(name or path))[-1]).upper()
    if re.search(r"(^|[-_. ])(NPTH|NON[-_]?PLATED|UNPLATED)($|[-_. ])", stem):
        return "npth"
    if re.search(r"(^|[-_. ])(PTH|PLATED)($|[-_. ])", stem):
        return "pth"
    return "mixed"


DIAMETER_MERGE_TOL_MM = 0.0105  # diameters closer than this are one tool (inch/mm rounding)


def _basename(p) -> str:
    return re.split(r"[/\\]", str(p))[-1]


def merge_drill_files(paths, out_path, *, kinds=None, names=None) -> dict:
    """Merge Excellon files (typically KiCad *-PTH.drl + *-NPTH.drl, possibly in different units,
    zero suppression or number formats) into one metric decimal Excellon file for pcb2gcode.

    Tools are renumbered T1.. by ascending diameter and deduplicated by diameter (0.001 mm).
    `kinds` optionally gives "pth"/"npth"/"mixed" per input (list in `paths` order or dict path ->
    kind); otherwise it is detected (drill_file_kind). Returns
    {"tools": [{"number", "diameter", "count", "slots", "plated": True|False|None}], "holes": int,
     "slots": int, "files": [{"path", "kind", "holes"}]} – plated None = both kinds or unknown.
    Raises ValueError when an input cannot be read or contains no holes at all."""
    paths = [str(p) for p in paths]
    if not paths:
        raise ValueError("žádné vrtací soubory ke sloučení")
    if isinstance(kinds, (list, tuple)):
        kinds = dict(zip(paths, kinds))
    kinds = {str(k): v for k, v in (kinds or {}).items()}
    names = {str(k): v for k, v in (names or {}).items()}
    by_diam: dict[float, dict] = {}
    files = []
    for p in paths:
        shown = names.get(p) or _basename(p)
        try:
            ex = read_excellon(p)
        except OSError as e:
            raise ValueError(f"vrtací soubor {shown} nelze přečíst: {e}") from e
        except ValueError as e:
            raise ValueError(f"vrtací soubor {shown}: {e}") from e
        kind = kinds.get(p) or drill_file_kind(p, names.get(p), ex)
        plated = {"pth": True, "npth": False}.get(kind)
        files.append({"path": p, "kind": kind, "holes": ex.count})
        for tool, *geom in ex.hits + ex.slots:
            d = round(ex.tools.get(tool, 0.0), 3)
            if d <= 0:
                raise ValueError(f"vrtací soubor {shown}: otvor s nedefinovaným vrtákem T{tool}")
            # inch files give e.g. 0.0394 in = 1.00076 mm: same tool as a metric 1.0 mm
            d = next((k for k in by_diam if abs(k - d) <= DIAMETER_MERGE_TOL_MM), d)
            entry = by_diam.setdefault(d, {"hits": [], "slots": [], "plated": set()})
            (entry["hits"] if len(geom) == 2 else entry["slots"]).append(tuple(geom))
            entry["plated"].add(plated)
    if not by_diam:
        raise ValueError("vrtací soubory neobsahují žádné otvory")

    def f(v: float) -> str:  # always with a decimal point (decimal format, no zero suppression)
        s = f"{v:.4f}".rstrip("0")
        s = s + "0" if s.endswith(".") else s
        return "0.0" if s == "-0.0" else s

    tools = []
    header = ["M48", "; Merged drill file (pcbcam merge_drill_files): "
              + ", ".join(f"{_basename(x['path'])} ({x['kind'].upper()})" for x in files),
              "; FORMAT={-:-/ absolute / metric / decimal}", "FMAT,2", "METRIC"]
    body = ["%", "G90", "G05"]
    for number, d in enumerate(sorted(by_diam), start=1):
        entry = by_diam[d]
        pl = entry["plated"]
        plated = next(iter(pl)) if len(pl) == 1 else None
        tag = {True: "PTH", False: "NPTH", None: "PTH+NPTH"}[plated]
        header.append(f"; T{number} {format_diameter(d)} mm {tag}")
        header.append(f"T{number}C{d:.3f}")
        body.append(f"T{number}")
        for hx, hy in entry["hits"]:
            body.append(f"X{f(hx)}Y{f(hy)}")
        for x1, y1, x2, y2 in entry["slots"]:
            body.append(f"X{f(x1)}Y{f(y1)}G85X{f(x2)}Y{f(y2)}")
        tools.append({"number": number, "diameter": d, "count": len(entry["hits"]) + len(entry["slots"]),
                      "slots": len(entry["slots"]), "plated": plated})
    body.append("M30")
    with open(out_path, "w", encoding="ascii", errors="replace", newline="\n") as fh:
        fh.write("\n".join(header + body) + "\n")
    return {"tools": tools, "holes": sum(t["count"] for t in tools),
            "slots": sum(t["slots"] for t in tools), "files": files}
