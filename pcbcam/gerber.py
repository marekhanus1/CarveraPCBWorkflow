"""Minimal Gerber (RS-274X / X2) reader for input checks (pure Python, no Qt).

Not a renderer: it collects just enough geometry to check the input files before pcb2gcode
runs - units, file attributes (X2 `%TF` and KiCad's `G04 #@! TF` comments), aperture sizes,
flashes, strokes (lines / arcs) and regions, and the bounding box of everything. All
coordinates are returned in millimetres.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

INCH = 25.4

_FS_RE = re.compile(r"^FS([LTD]?)([AI]?)(?:N\d+)?(?:G\d+)?X(\d)(\d)Y(\d)(\d)")
_AD_RE = re.compile(r"^ADD(\d+)([A-Za-z_.$][\w.$\-]*)(?:,(.*))?$")
_WORD_RE = re.compile(r"([GDMXYIJ])([+-]?[\d.]+)")
_ATTR_RE = re.compile(r"^(?:G04\s*#@!\s*)?%?(TF|TA|TO|TD)\.?([^,*%]*)(?:,(.*?))?\*?%?$")


class GerberError(ValueError):
    """The file is not a readable Gerber file."""


@dataclass
class Aperture:
    shape: str  # C, R, O, P or a macro name
    width: float  # mm, bounding box of the aperture
    height: float
    macro: bool = False


@dataclass
class Stroke:
    x1: float
    y1: float
    x2: float
    y2: float
    width: float
    arc: tuple | None = None  # (cx, cy, clockwise) for circular strokes


@dataclass
class GerberData:
    path: str
    units: str | None = None  # "mm" / "in" as declared by %MO
    fs: tuple | None = None  # (zero omission, int digits, decimal digits)
    attributes: dict = field(default_factory=dict)  # TF.<name> -> list of values
    apertures: dict = field(default_factory=dict)
    flashes: list = field(default_factory=list)  # (x, y, Aperture)
    strokes: list = field(default_factory=list)  # Stroke
    regions: list = field(default_factory=list)  # list of [(x, y), ...]
    bbox: tuple | None = None  # (xmin, ymin, xmax, ymax) of all geometry incl. aperture size
    max_abs: float = 0.0  # largest |coordinate| seen (format / unit sanity)
    unknown_apertures: set = field(default_factory=set)

    @property
    def objects(self) -> int:
        return len(self.flashes) + len(self.strokes) + len(self.regions)

    @property
    def file_function(self) -> list[str] | None:
        return self.attributes.get("FileFunction")


def _grow(bbox, xmin, ymin, xmax, ymax):
    if bbox is None:
        return (xmin, ymin, xmax, ymax)
    return (min(bbox[0], xmin), min(bbox[1], ymin), max(bbox[2], xmax), max(bbox[3], ymax))


def arc_extents(x1, y1, x2, y2, cx, cy, clockwise):
    """Bounding box (xmin, ymin, xmax, ymax) of a circular arc from (x1, y1) to (x2, y2)
    around (cx, cy); start == end is a full circle."""
    r = math.hypot(x1 - cx, y1 - cy)
    a1 = math.atan2(y1 - cy, x1 - cx)
    a2 = math.atan2(y2 - cy, x2 - cx)
    if math.hypot(x2 - x1, y2 - y1) < 1e-9:
        sweep = 2 * math.pi
    elif clockwise:
        sweep = (a1 - a2) % (2 * math.pi)
    else:
        sweep = (a2 - a1) % (2 * math.pi)
    xs, ys = [x1, x2], [y1, y2]
    for k, (px, py) in enumerate(((cx + r, cy), (cx, cy + r), (cx - r, cy), (cx, cy - r))):
        ang = k * math.pi / 2
        d = (a1 - ang) % (2 * math.pi) if clockwise else (ang - a1) % (2 * math.pi)
        if d <= sweep + 1e-12:
            xs.append(px)
            ys.append(py)
    return (min(xs), min(ys), max(xs), max(ys))


def _number(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        raise GerberError(f"neplatné číslo {text!r}") from None


def _macro_size(params: list[float]) -> float:
    """Rough half-size of a macro aperture: the largest parameter (KiCad RoundRect / outline
    macros pass corner coordinates as parameters)."""
    vals = [abs(p) for p in params if math.isfinite(p)]
    return min(max(vals, default=0.0), 25.0)


def _commands(text: str):
    """Yield (extended: bool, command) in file order."""
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
            continue
        if c == "%":
            end = text.find("%", i + 1)
            if end < 0:
                raise GerberError("neukončený rozšířený příkaz (chybí %)")
            for part in text[i + 1:end].split("*"):
                part = part.strip()
                if part:
                    yield True, part
            i = end + 1
            continue
        end = text.find("*", i)
        if end < 0:
            rest = text[i:].strip()
            if rest:
                yield False, rest
            break
        cmd = text[i:end].strip()
        if cmd:
            yield False, cmd
        i = end + 1


def parse_gerber(path) -> GerberData:
    """Parse a Gerber file; raises GerberError if it is not a Gerber file at all."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise GerberError(f"soubor nelze přečíst: {e}") from e
    if b"\0" in raw[:4096]:
        raise GerberError("binární soubor, nejde o Gerber")
    text = raw.decode("utf-8", errors="replace")
    data = GerberData(path=str(path))
    if not text.strip():
        raise GerberError("soubor je prázdný")

    scale = None  # mm per unit (None until %MO)
    fs = None
    macros = set()
    aperture = None
    x = y = 0.0
    interp = 1  # 1 linear, 2 cw, 3 ccw
    multi_quadrant = True
    region = None
    seen_any = False

    def coord(value: str, axis: int) -> float:
        if "." in value:
            v = _number(value)
        else:
            if fs is None:
                raise GerberError("souřadnice před příkazem %FS (formát čísel)")
            omit, idig, ddig = fs
            sign = -1 if value.startswith("-") else 1
            digits = value.lstrip("+-")
            if not digits.isdigit():
                raise GerberError(f"neplatná souřadnice {value!r}")
            if omit == "T":
                digits = digits.ljust(idig + ddig, "0")
            v = sign * int(digits) / 10 ** ddig
        return v * (scale or INCH)

    def add_bbox(xmin, ymin, xmax, ymax):
        data.bbox = _grow(data.bbox, xmin, ymin, xmax, ymax)

    for extended, cmd in _commands(text):
        seen_any = True
        if extended:
            if cmd.startswith("FS"):
                m = _FS_RE.match(cmd)
                if not m:
                    raise GerberError(f"neplatný formát čísel {cmd!r}")
                fs = (m.group(1) or "L", int(m.group(3)), int(m.group(4)))
                data.fs = fs
            elif cmd.startswith("MO"):
                if cmd[2:4] == "MM":
                    scale, data.units = 1.0, "mm"
                elif cmd[2:4] == "IN":
                    scale, data.units = INCH, "in"
                else:
                    raise GerberError(f"neznámé jednotky {cmd!r}")
            elif cmd.startswith("AM"):
                macros.add(cmd[2:].strip())
            elif cmd.startswith("AD"):
                m = _AD_RE.match(cmd)
                if not m:
                    raise GerberError(f"neplatná definice apertury {cmd!r}")
                s = scale or INCH
                shape = m.group(2)
                params = []
                for p in (m.group(3) or "").split("X"):
                    p = p.strip()
                    if p:
                        try:
                            params.append(float(p))
                        except ValueError:
                            params.append(float("nan"))
                if shape == "C":
                    w = h = (params[0] if params else 0.0) * s
                elif shape in ("R", "O"):
                    w = (params[0] if params else 0.0) * s
                    h = (params[1] if len(params) > 1 else w / s) * s
                elif shape == "P":
                    w = h = (params[0] if params else 0.0) * s
                else:
                    half = _macro_size(params) * s
                    w = h = 2 * half
                    if shape not in macros:
                        data.unknown_apertures.add(int(m.group(1)))
                if not all(math.isfinite(v) for v in (w, h)):
                    w = h = 0.0
                data.apertures[int(m.group(1))] = Aperture(shape, abs(w), abs(h), macro=shape not in "CROP")
            elif cmd.startswith("TF"):
                m = _ATTR_RE.match(cmd)
                if m:
                    data.attributes[m.group(2).lstrip(".")] = [v.strip() for v in (m.group(3) or "").split(",")]
            continue

        if cmd.startswith("G04"):
            m = _ATTR_RE.match(cmd)
            if m and m.group(1) == "TF":
                data.attributes[m.group(2).lstrip(".")] = [v.strip() for v in (m.group(3) or "").split(",")]
            continue
        if cmd.startswith("G36"):
            region = []
            continue
        if cmd.startswith("G37"):
            if region and len(region) >= 3:
                data.regions.append(region)
                xs = [p[0] for p in region]
                ys = [p[1] for p in region]
                add_bbox(min(xs), min(ys), max(xs), max(ys))
            region = None
            continue
        if cmd.startswith(("M02", "M00", "M01")):
            break
        words = _WORD_RE.findall(cmd)
        if not words and not cmd.startswith(("G", "D", "M")):
            raise GerberError(f"neznámý příkaz {cmd[:40]!r}")
        nx, ny, i_off, j_off, op = x, y, 0.0, 0.0, None
        for letter, value in words:
            if letter == "G":
                g = int(float(value))
                if g in (1, 2, 3):
                    interp = g
                elif g == 74:
                    multi_quadrant = False
                elif g == 75:
                    multi_quadrant = True
                elif g == 36:
                    region = []
                elif g == 37:
                    pass
            elif letter == "D":
                d = int(float(value))
                if d in (1, 2, 3):
                    op = d
                elif d >= 10:
                    aperture = data.apertures.get(d)
                    if aperture is None:
                        data.unknown_apertures.add(d)
            elif letter == "X":
                nx = coord(value, 0)
            elif letter == "Y":
                ny = coord(value, 1)
            elif letter == "I":
                i_off = coord(value, 0)
            elif letter == "J":
                j_off = coord(value, 1)
        moved = (nx, ny) != (x, y)
        data.max_abs = max(data.max_abs, abs(nx), abs(ny))
        if op is None and moved:
            op = 1  # deprecated modal D01
        if op == 1:
            arc = None
            if interp in (2, 3):
                if multi_quadrant:
                    cx, cy = x + i_off, y + j_off
                else:  # single quadrant: unsigned offsets, pick the centre equidistant to both ends
                    best = None
                    for sx in (1, -1):
                        for sy in (1, -1):
                            ccx, ccy = x + sx * abs(i_off), y + sy * abs(j_off)
                            err = abs(math.hypot(x - ccx, y - ccy) - math.hypot(nx - ccx, ny - ccy))
                            if best is None or err < best[0]:
                                best = (err, ccx, ccy)
                    cx, cy = best[1], best[2]
                arc = (cx, cy, interp == 2)
            if region is not None:
                if not region:
                    region.append((x, y))
                if arc:
                    ex = arc_extents(x, y, nx, ny, *arc)
                    region.append((ex[0], ex[1]))
                    region.append((ex[2], ex[3]))
                region.append((nx, ny))
            else:
                w = aperture.width if aperture else 0.0
                data.strokes.append(Stroke(x, y, nx, ny, w, arc))
                ext = arc_extents(x, y, nx, ny, *arc) if arc else (min(x, nx), min(y, ny), max(x, nx), max(y, ny))
                add_bbox(ext[0] - w / 2, ext[1] - w / 2, ext[2] + w / 2, ext[3] + w / 2)
        elif op == 2:
            if region is not None and len(region) >= 3:
                data.regions.append(region)
                xs = [p[0] for p in region]
                ys = [p[1] for p in region]
                add_bbox(min(xs), min(ys), max(xs), max(ys))
            if region is not None:
                region = []
        elif op == 3:
            ap = aperture or Aperture("?", 0.0, 0.0)
            data.flashes.append((nx, ny, ap))
            add_bbox(nx - ap.width / 2, ny - ap.height / 2, nx + ap.width / 2, ny + ap.height / 2)
        x, y = nx, ny

    if not seen_any:
        raise GerberError("soubor neobsahuje žádné Gerber příkazy")
    if fs is None and data.objects:
        raise GerberError("chybí příkaz %FS (formát souřadnic) – nejde o platný Gerber")
    return data


def looks_like_excellon(path) -> bool:
    """True if the file starts like an Excellon drill file (M48 header)."""
    try:
        with open(path, "rb") as f:
            head = f.read(2048).decode("utf-8", errors="replace")
    except OSError:
        return False
    lines = [l.strip() for l in head.splitlines() if l.strip() and not l.strip().startswith(";")]
    return bool(lines) and lines[0].upper().startswith("M48")


def looks_like_gerber(path) -> bool:
    """True if the file contains Gerber format statements (%FS / %MO / G04 ... *)."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096).decode("utf-8", errors="replace")
    except OSError:
        return False
    return "%FS" in head or "%MO" in head or bool(re.search(r"^G04[^\n]*\*\s*$", head, re.M))


def copper_coverage(g: GerberData, bbox, max_cells: int = 40000) -> float | None:
    """Approximate share (0..1) of the box `bbox` (xmin, ymin, xmax, ymax) covered by the copper
    of `g` - rasterised on a grid of at most ~`max_cells` cells (cell centre inside an object).
    Flashes use their aperture box (circles / obrounds exactly, rectangles and macros as the box),
    strokes are capsules (arcs split into short chords), regions are filled even-odd per row.
    Clear polarity (%LPC) is not tracked - KiCad does not use it for copper. None if the box is empty."""
    if bbox is None:
        return None
    x0, y0, x1, y1 = bbox
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        return None
    step = max(0.05, math.sqrt(w * h / max_cells))
    nx, ny = max(1, int(math.ceil(w / step))), max(1, int(math.ceil(h / step)))
    grid = bytearray(nx * ny)

    def cells(xmin, ymin, xmax, ymax):
        i0 = max(0, int(math.floor((xmin - x0) / step - 0.5)))
        i1 = min(nx - 1, int(math.ceil((xmax - x0) / step - 0.5)))
        j0 = max(0, int(math.floor((ymin - y0) / step - 0.5)))
        j1 = min(ny - 1, int(math.ceil((ymax - y0) / step - 0.5)))
        return i0, i1, j0, j1

    def capsule(ax, ay, bx, by, r):
        if r <= 0:
            return
        i0, i1, j0, j1 = cells(min(ax, bx) - r, min(ay, by) - r, max(ax, bx) + r, max(ay, by) + r)
        dx, dy = bx - ax, by - ay
        ll = dx * dx + dy * dy
        r2 = r * r
        for j in range(j0, j1 + 1):
            py = y0 + (j + 0.5) * step
            row = j * nx
            for i in range(i0, i1 + 1):
                px = x0 + (i + 0.5) * step
                t = 0.0 if ll == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / ll))
                qx, qy = px - (ax + t * dx), py - (ay + t * dy)
                if qx * qx + qy * qy <= r2:
                    grid[row + i] = 1

    def box(xmin, ymin, xmax, ymax):
        i0, i1, j0, j1 = cells(xmin, ymin, xmax, ymax)
        for j in range(j0, j1 + 1):
            py = y0 + (j + 0.5) * step
            if ymin <= py <= ymax:
                row = j * nx
                for i in range(i0, i1 + 1):
                    if xmin <= x0 + (i + 0.5) * step <= xmax:
                        grid[row + i] = 1

    for fx, fy, ap in g.flashes:
        aw, ah = ap.width, ap.height
        if ap.shape == "C":
            capsule(fx, fy, fx, fy, aw / 2)
        elif ap.shape == "O":
            if aw >= ah:
                capsule(fx - (aw - ah) / 2, fy, fx + (aw - ah) / 2, fy, ah / 2)
            else:
                capsule(fx, fy - (ah - aw) / 2, fx, fy + (ah - aw) / 2, aw / 2)
        else:
            box(fx - aw / 2, fy - ah / 2, fx + aw / 2, fy + ah / 2)
    for s in g.strokes:
        r = s.width / 2
        if s.arc:
            cx, cy, cw = s.arc
            rad = math.hypot(s.x1 - cx, s.y1 - cy)
            a1 = math.atan2(s.y1 - cy, s.x1 - cx)
            a2 = math.atan2(s.y2 - cy, s.x2 - cx)
            if math.hypot(s.x2 - s.x1, s.y2 - s.y1) < 1e-9:
                sweep = 2 * math.pi
            else:
                sweep = ((a1 - a2) if cw else (a2 - a1)) % (2 * math.pi)
            n = max(2, int(sweep / (math.pi / 36)) + 1)
            sign = -1 if cw else 1
            pts = [(cx + rad * math.cos(a1 + sign * sweep * k / n), cy + rad * math.sin(a1 + sign * sweep * k / n))
                   for k in range(n + 1)]
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                capsule(ax, ay, bx, by, r)
        else:
            capsule(s.x1, s.y1, s.x2, s.y2, r)
    for poly in g.regions:
        ys = [p[1] for p in poly]
        _, _, j0, j1 = cells(x0, min(ys), x0, max(ys))
        edges = list(zip(poly, poly[1:] + poly[:1]))
        for j in range(j0, j1 + 1):
            py = y0 + (j + 0.5) * step
            xs = sorted((ax + (py - ay) * (bx - ax) / (by - ay))
                        for (ax, ay), (bx, by) in edges if (ay > py) != (by > py))
            row = j * nx
            for k in range(0, len(xs) - 1, 2):
                i0 = max(0, int(math.ceil((xs[k] - x0) / step - 0.5)))
                i1 = min(nx - 1, int(math.floor((xs[k + 1] - x0) / step - 0.5)))
                for i in range(i0, i1 + 1):
                    grid[row + i] = 1
    return sum(grid) / (nx * ny)
