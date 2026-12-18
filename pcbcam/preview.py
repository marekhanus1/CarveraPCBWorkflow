"""Board and G-code previews as SVG strings, G-code statistics (pure Python, stdlib only).

board_info(files)  -> bounding box of the board [mm] (outline centre line, else copper + holes)
board_svg(files)   -> SVG of the input layers (front / back copper, outline, holes)
gcode_svg(nc)      -> SVG of a G-code program (cuts per tool, rapids, drill points, stock)
gcode_stats(nc)    -> bounds, per-tool lengths / plunges and an estimated run time

SVG conventions (both previews): user units are millimetres, the drawing sits inside a group
`<g class="flip" transform="scale(1,-1) ...">`, so coordinates inside it are machine/board
coordinates with Y up. In board_svg with normalize=True the board's lower-left corner is (0, 0)
- the same origin pcbcam gives the G-code. Layers are groups with ids/classes `layer-<name>`
(`layer-outline`, `layer-front`, `layer-back`, `layer-drills`); colours are presentation
attributes on the groups, so page CSS (`.layer-front { fill: ...; stroke: ... }`) overrides them
and `display: none` toggles a layer. A background rect has class `bg`.

Gerber support: standard apertures (C, R, O, P), aperture macros (primitives 1, 4, 5, 7, 20, 21
with $ expressions - KiCad RoundRect, RotRect, Outline... render exactly), strokes with
widths, linear / circular interpolation (G74/G75), regions (G36/G37, arcs included), dark/clear
polarity (%LP, via SVG masks). Not supported: step & repeat (%SR), block apertures (%AB),
aperture transformations (%LM/%LR/%LS), macro primitives with exposure off.
"""

from __future__ import annotations

import math
import re
from html import escape
from pathlib import Path

from .excellon import read_excellon, drill_file_kind
from .gerber import arc_extents, parse_gerber

INCH = 25.4
# Carvera Air: carveracontroller/config_ca1.json default_seek_rate 3000 mm/min (G0),
# alpha/beta_max_rate 3000, gamma_max_rate 2000 mm/min
RAPID_XY_MM_MIN = 3000.0
RAPID_Z_MM_MIN = 2000.0
MAX_FEED_MM_MIN = 3000.0
MAX_SEGMENTS = 200_000

COLORS = {
    "front": "#c87533",
    "back": "#4a7fd0",
    "outline": "#e6c619",
    "hole": "#101214",
    "hole_edge": "#9aa0a6",
    "npth_edge": "#ff8a65",
    "bg": "#16191d",
}
TOOL_PALETTE = ["#4fc3f7", "#ffb74d", "#81c784", "#e57373", "#ba68c8", "#fff176", "#4db6ac", "#f06292",
                "#a1887f", "#90a4ae", "#aed581", "#7986cb"]


def _n(v: float) -> str:
    """Compact number for SVG (4 decimals, no trailing zeros)."""
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


# ---- files argument helpers ----------------------------------------------------------------

def _p(v):
    if v is None or v == "":
        return None
    if isinstance(v, dict):
        v = v.get("path")
        return Path(v) if v else None
    return Path(v)


def _drills(files: dict) -> list[tuple[Path, str]]:
    """[(path, kind)] from files["drills"] (list of {"path","kind"} or paths) or files["drill"]."""
    out = []
    items = files.get("drills")
    if items is None and files.get("drill"):
        items = [files["drill"]]
    for item in items or ():
        if isinstance(item, dict):
            p = _p(item.get("path"))
            kind = item.get("kind")
        else:
            p, kind = _p(item), None
        if p is not None:
            out.append((p, kind or drill_file_kind(p)))
    return out


def _union(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


# ---- board_info ----------------------------------------------------------------------------

def _outline_centerline_bbox(path) -> tuple | None:
    g = parse_gerber(path)
    bb = None
    for s in g.strokes:
        if s.arc:
            e = arc_extents(s.x1, s.y1, s.x2, s.y2, *s.arc)
        else:
            e = (min(s.x1, s.x2), min(s.y1, s.y2), max(s.x1, s.x2), max(s.y1, s.y2))
        bb = _union(bb, e)
    for reg in g.regions:
        xs = [p[0] for p in reg]
        ys = [p[1] for p in reg]
        bb = _union(bb, (min(xs), min(ys), max(xs), max(ys)))
    for x, y, ap in g.flashes:
        bb = _union(bb, (x - ap.width / 2, y - ap.height / 2, x + ap.width / 2, y + ap.height / 2))
    return bb


def _drill_bbox(path) -> tuple | None:
    ex = read_excellon(path)
    bb = None
    for t, x, y in ex.hits:
        r = ex.tools.get(t, 0.0) / 2
        bb = _union(bb, (x - r, y - r, x + r, y + r))
    for t, x1, y1, x2, y2 in ex.slots:
        r = ex.tools.get(t, 0.0) / 2
        bb = _union(bb, (min(x1, x2) - r, min(y1, y2) - r, max(x1, x2) + r, max(y1, y2) + r))
    return bb


def _info(bb, source: str) -> dict:
    x0, y0, x1, y1 = bb
    return {"min_x": round(x0, 4), "min_y": round(y0, 4), "max_x": round(x1, 4), "max_y": round(y1, 4),
            "w": round(x1 - x0, 4), "h": round(y1 - y0, 4), "source": source}


def board_info(files: dict) -> dict:
    """{"min_x","min_y","max_x","max_y","w","h","source"} [mm] of the board: outline centre line
    (the edge pcbcam's origin is taken from); without a usable outline the union of the copper
    layers and the holes ("source" = "outline" | "copper"). Raises ValueError when nothing can
    be read."""
    outline = _p(files.get("outline"))
    if outline is not None:
        try:
            bb = _outline_centerline_bbox(outline)
        except (OSError, ValueError):
            bb = None
        if bb is not None and bb[2] - bb[0] > 0 and bb[3] - bb[1] > 0:
            return _info(bb, "outline")
    bb = None
    for key in ("front", "back"):
        p = _p(files.get(key))
        if p is None:
            continue
        try:
            bb = _union(bb, parse_gerber(p).bbox)
        except (OSError, ValueError):
            pass
    for p, _ in _drills(files):
        try:
            bb = _union(bb, _drill_bbox(p))
        except (OSError, ValueError):
            pass
    if bb is None:
        raise ValueError("Z nahraných souborů nelze určit rozměr desky (chybí čitelný obrys, měď i vrtání).")
    return _info(bb, "copper")


# ---- Gerber -> SVG ----------------------------------------------------------------------------

_FS_RE = re.compile(r"^FS([LTD]?)([AI]?)(?:N\d+)?(?:G\d+)?X(\d)(\d)Y(\d)(\d)")
_AD_RE = re.compile(r"^ADD(\d+)([A-Za-z_.$][\w.$\-]*)(?:,(.*))?$", re.S)
_WORD_RE = re.compile(r"([GDMXYIJ])([+-]?[\d.]+)")
_EXPR_OK = re.compile(r"^[0-9.+\-*/() ]+$")


def _blocks(text: str):
    """Yield ("ext", [parts]) for %...% blocks and ("cmd", text) for ordinary commands."""
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
            continue
        if c == "%":
            end = text.find("%", i + 1)
            if end < 0:
                raise ValueError("neukončený rozšířený příkaz (chybí %)")
            parts = [p.strip() for p in text[i + 1:end].split("*")]
            yield "ext", [p for p in parts if p]
            i = end + 1
            continue
        end = text.find("*", i)
        if end < 0:
            rest = text[i:].strip()
            if rest:
                yield "cmd", rest
            break
        cmd = text[i:end].strip()
        if cmd:
            yield "cmd", cmd
        i = end + 1


def _eval(expr: str, var: dict) -> float:
    e = re.sub(r"\$(\d+)", lambda m: repr(var.get(int(m.group(1)), 0.0)), expr.strip())
    e = e.replace("x", "*").replace("X", "*")
    if not e:
        return 0.0
    if not _EXPR_OK.match(e):
        raise ValueError(f"neplatný výraz makra {expr!r}")
    try:
        return float(eval(e, {"__builtins__": {}}, {}))  # noqa: S307 - digits and operators only
    except Exception:  # noqa: BLE001
        raise ValueError(f"neplatný výraz makra {expr!r}") from None


def _rot(x, y, deg):
    if not deg:
        return x, y
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return x * c - y * s, x * s + y * c


def _poly_el(points, extra="") -> str:
    pts = " ".join(f"{_n(x)},{_n(y)}" for x, y in points)
    return f'<polygon points="{pts}" stroke="none"{extra}/>'


def _macro_elements(body: list[str], params: list[float], scale: float) -> list[str]:
    """SVG elements (centred on 0,0, mm) of an aperture macro instance."""
    var = {i + 1: v for i, v in enumerate(params)}
    out = []
    for prim in body:
        prim = prim.strip()
        if not prim or re.match(r"^0(\s|,|$)", prim):
            continue  # comment primitive
        if prim.startswith("$"):
            name, _, expr = prim.partition("=")
            try:
                var[int(name[1:])] = _eval(expr, var)
            except ValueError:
                pass
            continue
        fields = [f.strip() for f in prim.replace("\n", "").split(",")]
        try:
            code = int(float(fields[0]))
            vals = [_eval(f, var) for f in fields[1:]]
        except (ValueError, IndexError):
            continue
        if code in (1, 20, 21, 4, 5) and (not vals or vals[0] == 0):
            continue  # exposure off: not supported (rare in CAD output)
        s = scale
        try:
            if code == 1:  # circle: exp, diameter, cx, cy[, rot]
                d, cx, cy = vals[1] * s, vals[2] * s, vals[3] * s
                cx, cy = _rot(cx, cy, vals[4] if len(vals) > 4 else 0)
                out.append(f'<circle cx="{_n(cx)}" cy="{_n(cy)}" r="{_n(abs(d) / 2)}" stroke="none"/>')
            elif code == 20:  # vector line: exp, width, x1, y1, x2, y2, rot
                w, x1, y1, x2, y2, rot = vals[1] * s, vals[2] * s, vals[3] * s, vals[4] * s, vals[5] * s, vals[6]
                length = math.hypot(x2 - x1, y2 - y1)
                if length == 0 or w == 0:
                    continue
                nx, ny = -(y2 - y1) / length * w / 2, (x2 - x1) / length * w / 2
                pts = [(x1 + nx, y1 + ny), (x2 + nx, y2 + ny), (x2 - nx, y2 - ny), (x1 - nx, y1 - ny)]
                out.append(_poly_el([_rot(px, py, rot) for px, py in pts]))
            elif code == 21:  # centre line: exp, w, h, cx, cy, rot
                w, h, cx, cy, rot = vals[1] * s, vals[2] * s, vals[3] * s, vals[4] * s, vals[5]
                pts = [(cx - w / 2, cy - h / 2), (cx + w / 2, cy - h / 2), (cx + w / 2, cy + h / 2),
                       (cx - w / 2, cy + h / 2)]
                out.append(_poly_el([_rot(px, py, rot) for px, py in pts]))
            elif code == 4:  # outline: exp, n, x0, y0, ..., xn, yn, rot
                n = int(vals[1])
                coords = vals[2:2 + 2 * (n + 1)]
                rot = vals[2 + 2 * (n + 1)] if len(vals) > 2 + 2 * (n + 1) else 0
                pts = [_rot(coords[i] * s, coords[i + 1] * s, rot) for i in range(0, len(coords) - 1, 2)]
                if len(pts) >= 3:
                    out.append(_poly_el(pts))
            elif code == 5:  # polygon: exp, n, cx, cy, diameter, rot
                n, cx, cy, d, rot = int(vals[1]), vals[2] * s, vals[3] * s, vals[4] * s, vals[5]
                pts = [_rot(cx + d / 2 * math.cos(2 * math.pi * k / n), cy + d / 2 * math.sin(2 * math.pi * k / n), rot)
                       for k in range(max(n, 3))]
                out.append(_poly_el(pts))
            elif code == 7:  # thermal: cx, cy, outer, inner, gap, rot (drawn as a ring, gaps ignored)
                cx, cy, od, idia = vals[0] * s, vals[1] * s, vals[2] * s, vals[3] * s
                cx, cy = _rot(cx, cy, vals[5] if len(vals) > 5 else 0)
                out.append(f'<circle cx="{_n(cx)}" cy="{_n(cy)}" r="{_n((od + idia) / 4)}" fill="none" '
                           f'stroke-width="{_n((od - idia) / 2)}"/>')
        except (IndexError, ValueError, ZeroDivisionError):
            continue
    return out


def _std_aperture(shape: str, params: list[float], s: float) -> tuple[list[str], float]:
    """(elements, stroke width) for a standard aperture."""
    p = [v * s for v in params]
    if shape == "C":
        d = p[0] if p else 0.0
        return [f'<circle r="{_n(d / 2)}" stroke="none"/>'], d
    if shape in ("R", "O"):
        w = p[0] if p else 0.0
        h = p[1] if len(p) > 1 else w
        rx = f' rx="{_n(min(w, h) / 2)}"' if shape == "O" else ""
        return [f'<rect x="{_n(-w / 2)}" y="{_n(-h / 2)}" width="{_n(w)}" height="{_n(h)}"{rx} stroke="none"/>'], min(w, h)
    if shape == "P":
        d = p[0] if p else 0.0
        n = int(params[1]) if len(params) > 1 else 4
        rot = params[2] if len(params) > 2 else 0.0
        pts = [_rot(d / 2 * math.cos(2 * math.pi * k / n), d / 2 * math.sin(2 * math.pi * k / n), rot)
               for k in range(max(n, 3))]
        return [_poly_el(pts)], d
    return [], 0.0


def _arc_cmd(x, y, nx, ny, cx, cy, clockwise) -> str:
    """SVG path arc command(s) from (x, y) to (nx, ny) around (cx, cy) in Y-up coordinates."""
    r = math.hypot(x - cx, y - cy)
    if r < 1e-9:
        return f"L{_n(nx)} {_n(ny)}"
    sweep_flag = 0 if clockwise else 1
    if math.hypot(nx - x, ny - y) < 1e-9:  # full circle: two halves
        ox, oy = 2 * cx - x, 2 * cy - y
        return (f"A{_n(r)} {_n(r)} 0 0 {sweep_flag} {_n(ox)} {_n(oy)}"
                f"A{_n(r)} {_n(r)} 0 0 {sweep_flag} {_n(nx)} {_n(ny)}")
    a1 = math.atan2(y - cy, x - cx)
    a2 = math.atan2(ny - cy, nx - cx)
    sweep = (a1 - a2) % (2 * math.pi) if clockwise else (a2 - a1) % (2 * math.pi)
    large = 1 if sweep > math.pi else 0
    return f"A{_n(r)} {_n(r)} 0 {large} {sweep_flag} {_n(nx)} {_n(ny)}"


class _GerberSvg:
    """Renders one Gerber file into SVG elements (coordinates in mm, Y up)."""

    def __init__(self, path, prefix: str):
        self.prefix = prefix
        self.defs: list[str] = []
        self.runs: list[tuple[bool, list[str]]] = []  # (dark, elements)
        self.bbox = None
        self._parse(path)

    def _emit(self, dark: bool, el: str):
        if self.runs and self.runs[-1][0] == dark:
            self.runs[-1][1].append(el)
        else:
            self.runs.append((dark, [el]))

    def _grow(self, x0, y0, x1, y1):
        self.bbox = _union(self.bbox, (x0, y0, x1, y1))

    def _parse(self, path):
        with open(path, "rb") as f:
            raw = f.read()
        if b"\0" in raw[:4096]:
            raise ValueError("binární soubor, nejde o Gerber")
        text = raw.decode("utf-8", errors="replace")
        scale = None
        fs = None
        macros: dict[str, list[str]] = {}
        apertures: dict[int, dict] = {}
        cur = None
        dark = True
        x = y = 0.0
        interp = 1
        multi = True
        region = None  # list of contours, each a path string list
        contour: list[str] | None = None
        stroke = None  # [width, dark, [path cmds], last point]

        def coord(value: str) -> float:
            if "." in value:
                v = float(value)
            else:
                if fs is None:
                    raise ValueError("souřadnice před příkazem %FS")
                omit, idig, ddig = fs
                sign = -1 if value.startswith("-") else 1
                digits = value.lstrip("+-")
                if not digits.isdigit():
                    raise ValueError(f"neplatná souřadnice {value!r}")
                if omit == "T":
                    digits = digits.ljust(idig + ddig, "0")
                v = sign * int(digits) / 10 ** ddig
            return v * (scale or INCH)

        def flush_stroke():
            nonlocal stroke
            if stroke and len(stroke[2]) > 1:
                w = max(stroke[0], 0.01)
                self._emit(stroke[1], f'<path d="{"".join(stroke[2])}" fill="none" stroke-width="{_n(w)}" '
                                      f'stroke-linecap="round" stroke-linejoin="round"/>')
            stroke = None

        def flush_contour():
            nonlocal contour
            if contour and len(contour) > 2:
                region.append("".join(contour) + "Z")
            contour = None

        def define_aperture(code: int, shape: str, params_text: str | None):
            s = scale or INCH
            params = []
            for ptxt in (params_text or "").split("X"):
                ptxt = ptxt.strip()
                if ptxt:
                    try:
                        params.append(float(ptxt))
                    except ValueError:
                        params.append(0.0)
            if shape in ("C", "R", "O", "P"):
                els, width = _std_aperture(shape, params, s)
            else:
                els = _macro_elements(macros.get(shape, []), params, s)
                width = 0.0
            ident = f"{self.prefix}-ap{code}"
            self.defs.append(f'<g id="{ident}">{"".join(els)}</g>')
            # half extents for the bounding box (rough for macros)
            ext = 0.0
            for v in params:
                if math.isfinite(v):
                    ext = max(ext, abs(v) * s)
            if shape == "C" or shape == "P":
                ext = (params[0] * s / 2) if params else 0.0
            elif shape in ("R", "O"):
                ext = max(params[:2] or [0.0]) * s / 2
            else:
                ext = min(ext * 1.5, 25.0)
            apertures[code] = {"id": ident, "width": width, "ext": ext, "empty": not els}

        for kind, item in _blocks(text):
            if kind == "ext":
                head = item[0]
                if head.startswith("AM"):
                    macros[head[2:].strip()] = item[1:]
                    continue
                for cmd in item:
                    if cmd.startswith("FS"):
                        m = _FS_RE.match(cmd)
                        if not m:
                            raise ValueError(f"neplatný formát čísel {cmd!r}")
                        fs = (m.group(1) or "L", int(m.group(3)), int(m.group(4)))
                    elif cmd.startswith("MO"):
                        scale = 1.0 if cmd[2:4] == "MM" else INCH
                    elif cmd.startswith("AD"):
                        m = _AD_RE.match(cmd)
                        if m:
                            define_aperture(int(m.group(1)), m.group(2), m.group(3))
                    elif cmd.startswith("LP"):
                        flush_stroke()
                        dark = cmd[2:3] != "C"
                continue
            cmd = item
            if cmd.startswith("G04"):
                continue
            if cmd.startswith(("M02", "M00", "M01")):
                break
            for letter, value in _WORD_RE.findall(cmd):
                if letter == "G":
                    g = int(float(value))
                    if g == 36:
                        flush_stroke()
                        region, contour = [], None
                    elif g == 37:
                        if region is not None:
                            flush_contour()
                            if region:
                                self._emit(dark, f'<path d="{"".join(region)}" stroke="none" fill-rule="nonzero"/>')
                        region = None
            words = _WORD_RE.findall(cmd)
            nx, ny, i_off, j_off, op = x, y, 0.0, 0.0, None
            for letter, value in words:
                if letter == "G":
                    g = int(float(value))
                    if g in (1, 2, 3):
                        interp = g
                    elif g == 74:
                        multi = False
                    elif g == 75:
                        multi = True
                elif letter == "D":
                    d = int(float(value))
                    if d in (1, 2, 3):
                        op = d
                    elif d >= 10:
                        flush_stroke()
                        cur = apertures.get(d)
                elif letter == "X":
                    nx = coord(value)
                elif letter == "Y":
                    ny = coord(value)
                elif letter == "I":
                    i_off = coord(value)
                elif letter == "J":
                    j_off = coord(value)
            if op is None and (nx, ny) != (x, y):
                op = 1
            if op == 1:
                if interp in (2, 3):
                    if multi:
                        cx, cy = x + i_off, y + j_off
                    else:
                        best = None
                        for sx in (1, -1):
                            for sy in (1, -1):
                                ccx, ccy = x + sx * abs(i_off), y + sy * abs(j_off)
                                err = abs(math.hypot(x - ccx, y - ccy) - math.hypot(nx - ccx, ny - ccy))
                                if best is None or err < best[0]:
                                    best = (err, ccx, ccy)
                        cx, cy = best[1], best[2]
                    seg = _arc_cmd(x, y, nx, ny, cx, cy, interp == 2)
                    ext = arc_extents(x, y, nx, ny, cx, cy, interp == 2)
                else:
                    seg = f"L{_n(nx)} {_n(ny)}"
                    ext = (min(x, nx), min(y, ny), max(x, nx), max(y, ny))
                if region is not None:
                    if contour is None:
                        contour = [f"M{_n(x)} {_n(y)}"]
                    contour.append(seg)
                    self._grow(*ext)
                else:
                    w = cur["width"] if cur else 0.0
                    if stroke and (stroke[0] != w or stroke[1] != dark or stroke[3] != (x, y)):
                        flush_stroke()
                    if stroke is None:
                        stroke = [w, dark, [f"M{_n(x)} {_n(y)}"], (x, y)]
                    stroke[2].append(seg)
                    stroke[3] = (nx, ny)
                    self._grow(ext[0] - w / 2, ext[1] - w / 2, ext[2] + w / 2, ext[3] + w / 2)
            elif op == 2:
                if region is not None:
                    flush_contour()
                elif stroke and stroke[3] != (nx, ny):
                    flush_stroke()
            elif op == 3:
                flush_stroke()
                if cur and not cur["empty"]:
                    self._emit(dark, f'<use href="#{cur["id"]}" xlink:href="#{cur["id"]}" x="{_n(nx)}" y="{_n(ny)}"/>')
                    e = cur["ext"]
                    self._grow(nx - e, ny - e, nx + e, ny + e)
            x, y = nx, ny
        flush_stroke()
        if region is not None:
            flush_contour()
            if region:
                self._emit(dark, f'<path d="{"".join(region)}" stroke="none"/>')

    def body(self, bbox) -> str:
        """Layer content; clear polarity runs mask everything drawn before them."""
        out: list[str] = []
        k = 0
        x0, y0, x1, y1 = bbox
        for dark, els in self.runs:
            if dark:
                out.extend(els)
                continue
            k += 1
            mid = f"{self.prefix}-clear{k}"
            self.defs.append(
                f'<mask id="{mid}" maskUnits="userSpaceOnUse" x="{_n(x0)}" y="{_n(y0)}" width="{_n(x1 - x0)}" '
                f'height="{_n(y1 - y0)}"><rect x="{_n(x0)}" y="{_n(y0)}" width="{_n(x1 - x0)}" '
                f'height="{_n(y1 - y0)}" fill="white"/><g fill="black" stroke="black">{"".join(els)}</g></mask>')
            out = [f'<g mask="url(#{mid})">{"".join(out)}</g>']
        return "".join(out)


def _drill_layer(drills) -> tuple[str, tuple | None]:
    els = []
    bb = None
    for p, kind in drills:
        ex = read_excellon(p)
        cls = "npth" if kind == "npth" else ("pth" if kind == "pth" else "mixed")
        edge = COLORS["npth_edge"] if kind == "npth" else COLORS["hole_edge"]
        for t, x, y in ex.hits:
            d = ex.tools.get(t, 0.0)
            els.append(f'<circle class="hole {cls}" cx="{_n(x)}" cy="{_n(y)}" r="{_n(d / 2)}" stroke="{edge}" '
                       f'data-d="{_n(d)}"/>')
            bb = _union(bb, (x - d / 2, y - d / 2, x + d / 2, y + d / 2))
        for t, x1, y1, x2, y2 in ex.slots:
            d = ex.tools.get(t, 0.0)
            els.append(f'<path class="slot {cls}" d="M{_n(x1)} {_n(y1)}L{_n(x2)} {_n(y2)}" fill="none" '
                       f'stroke="{COLORS["hole"]}" stroke-width="{_n(d)}" stroke-linecap="round" data-d="{_n(d)}"/>')
            bb = _union(bb, (min(x1, x2) - d / 2, min(y1, y2) - d / 2, max(x1, x2) + d / 2, max(y1, y2) + d / 2))
    return "".join(els), bb


def board_svg(files: dict, *, layers=("outline", "front", "back", "drills"), normalize: bool = True,
              mirror_back: bool = False) -> str:
    """SVG preview of the board's input files (see module docstring for the conventions).

    `files` is the classify() "files" shape ({"front","back","outline": path|None, "drills":
    [{"path","kind"}]}; "drill" with one path also works). With normalize=True the board's
    lower-left corner (board_info) is moved to 0,0. mirror_back=True mirrors the back copper
    around the board's vertical centre line (as seen from the bottom side). A layer that cannot
    be read is an empty group with a `data-error` attribute."""
    info = board_info(files)
    ox, oy = (info["min_x"], info["min_y"]) if normalize else (0.0, 0.0)
    order = [l for l in ("back", "front", "outline", "drills") if l in layers]
    defs: list[str] = []
    groups: list[str] = []
    bb = (info["min_x"], info["min_y"], info["max_x"], info["max_y"])
    rendered = {}
    for layer in order:
        try:
            if layer == "drills":
                ds = _drills(files)
                if not ds:
                    continue
                body, lbb = _drill_layer(ds)
                rendered[layer] = (body, lbb, None)
            else:
                p = _p(files.get(layer))
                if p is None:
                    continue
                r = _GerberSvg(p, f"g{layer}")
                rendered[layer] = (r, r.bbox, None)
        except (OSError, ValueError) as e:
            rendered[layer] = ("", None, str(e))
        lbb = rendered[layer][1]
        if lbb is not None:
            if layer == "back" and mirror_back:
                lbb = (info["min_x"] + info["max_x"] - lbb[2], lbb[1], info["min_x"] + info["max_x"] - lbb[0], lbb[3])
            bb = _union(bb, lbb)
    margin = max(1.0, 0.03 * max(bb[2] - bb[0], bb[3] - bb[1]))
    clip = (bb[0] - margin, bb[1] - margin, bb[2] + margin, bb[3] + margin)
    style = {
        "front": f'fill="{COLORS["front"]}" stroke="{COLORS["front"]}"',
        "back": f'fill="{COLORS["back"]}" stroke="{COLORS["back"]}" opacity="0.85"',
        "outline": f'fill="none" stroke="{COLORS["outline"]}"',
        "drills": f'fill="{COLORS["hole"]}" stroke="{COLORS["hole_edge"]}" stroke-width="0.05"',
    }
    for layer in order:
        if layer not in rendered:
            continue
        content, _, err = rendered[layer]
        if isinstance(content, _GerberSvg):
            body = content.body(clip)
            defs.extend(content.defs)
        else:
            body = content
        if layer == "outline":
            body = body.replace('stroke-width="0.01"', 'stroke-width="0.1"')
        transform = ""
        if layer == "back" and mirror_back:
            transform = f' transform="translate({_n(info["min_x"] + info["max_x"])} 0) scale(-1 1)"'
        err_attr = f' data-error="{escape(err)}"' if err else ""
        groups.append(f'<g id="layer-{layer}" class="layer layer-{layer}" {style[layer]}{transform}{err_attr}>'
                      f'{body}</g>')
    # viewBox in flipped, normalized coordinates
    vx0, vy0, vx1, vy1 = clip[0] - ox, clip[1] - oy, clip[2] - ox, clip[3] - oy
    w, h = vx1 - vx0, vy1 - vy0
    mark = max(0.8, 0.02 * max(info["w"], info["h"]))
    origin = (f'<g class="origin" stroke="#ff5252" stroke-width="{_n(mark / 6)}" fill="none">'
              f'<path d="M{_n(info["min_x"] - mark)} {_n(info["min_y"])}H{_n(info["min_x"] + mark)}'
              f'M{_n(info["min_x"])} {_n(info["min_y"] - mark)}V{_n(info["min_y"] + mark)}"/></g>')
    shift = f" translate({_n(-ox)} {_n(-oy)})" if (ox or oy) else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
            f'class="pcb-preview board-preview" viewBox="{_n(vx0)} {_n(-vy1)} {_n(w)} {_n(h)}" '
            f'width="{_n(w)}mm" height="{_n(h)}mm" data-w="{_n(info["w"])}" data-h="{_n(info["h"])}" '
            f'data-offset-x="{_n(ox)}" data-offset-y="{_n(oy)}">'
            f'<defs>{"".join(defs)}</defs>'
            f'<rect class="bg" x="{_n(vx0)}" y="{_n(-vy1)}" width="{_n(w)}" height="{_n(h)}" fill="{COLORS["bg"]}"/>'
            f'<g class="flip" transform="scale(1 -1){shift}">{"".join(groups)}{origin}</g></svg>')


# ---- G-code --------------------------------------------------------------------------------

_GC_WORD = re.compile(r"([A-Z])\s*([+-]?\d*\.?\d+)")
_FC_TOOL = re.compile(r"\(@FC\|TOOL\|([^)]*)\)")
_T_COMMENT = re.compile(r"^\(\s*T(\d+)\s*:\s*(.*?)\s*(?:-\s.*)?\)$")
_M6 = re.compile(r"(?<![\d.])M0*6(?![\d.])")


class _GcodeModel:
    """One pass over a G-code program: geometry for the SVG (capped) and statistics."""

    def __init__(self, path, max_segments: int = MAX_SEGMENTS, geometry: bool = True):
        self.tools: dict[int, dict] = {}
        self.paths: dict[tuple, list] = {}  # (tool, kind) -> list of subpaths [ [x,y], cmd, ... ]
        self.drills: list[tuple[int, float, float]] = []
        self.segments = 0
        self.truncated = False
        self.bounds = None
        self.cut_bounds = None
        self.est_time = 0.0
        self.tool_changes = 0
        self.lines = 0
        self._geometry = geometry
        self._max = max_segments
        self._last: dict[tuple, list] = {}
        self._parse(path)

    def tool(self, n: int) -> dict:
        t = self.tools.get(n)
        if t is None:
            t = self.tools[n] = {"number": n, "name": None, "diameter": None, "cut_length_mm": 0.0,
                                 "rapid_length_mm": 0.0, "plunges": 0, "time_s": 0.0, "used": False}
        return t

    def _bound(self, key, b):
        cur = getattr(self, key)
        setattr(self, key, b if cur is None else (min(cur[0], b[0]), min(cur[1], b[1]), min(cur[2], b[2]),
                                                  max(cur[3], b[3]), max(cur[4], b[4]), max(cur[5], b[5])))

    def _add(self, tool, kind, x, y, cmd, nx, ny):
        if not self._geometry or self.truncated:
            return
        key = (tool, kind)
        sub = self._last.get(key)
        if sub is None or sub[-1][-2:] != (x, y):
            if self.segments >= self._max:
                self.truncated = True
                return
            sub = [("M", x, y)]
            self.paths.setdefault(key, []).append(sub)
            self._last[key] = sub
        if cmd[0] == "L" and sub[-1][0] == "L" and len(sub) >= 2:
            px, py = sub[-2][-2:]
            lx, ly = sub[-1][-2:]
            ax, ay = lx - px, ly - py
            bx, by = nx - lx, ny - ly
            la, lb = math.hypot(ax, ay), math.hypot(bx, by)
            if la > 0 and lb > 0 and abs(ax * by - ay * bx) <= 1e-4 * la * lb and ax * bx + ay * by > 0:
                sub[-1] = ("L", nx, ny)
                return
        if self.segments >= self._max:
            self.truncated = True
            return
        sub.append(cmd)
        self.segments += 1

    def _parse(self, path):
        scale = 1.0
        relative = False
        motion = 0
        feed = None
        x = y = z = None
        tool = 0
        pending = None
        canned = None  # (g, r, zdepth) while a G81/G82/G83/G73 cycle is modal
        plunge_at = None  # (tool, x, y) of the last plunge, cleared by XY cutting
        with open(path, encoding="utf-8", errors="replace") as f:
            for raw in f:
                self.lines += 1
                line = raw.strip()
                if not line:
                    continue
                if line.startswith("(") and "@FC|TOOL|" in line:
                    m = _FC_TOOL.search(line)
                    if m:
                        attrs = dict(kv.split("=", 1) for kv in m.group(1).split("|") if "=" in kv)
                        try:
                            n = int(attrs.get("number", ""))
                        except ValueError:
                            n = None
                        if n is not None:
                            t = self.tool(n)
                            t["name"] = attrs.get("name") or t["name"]
                            try:
                                t["diameter"] = float(attrs.get("diameter", ""))
                            except ValueError:
                                pass
                    continue
                if m := _T_COMMENT.match(line):
                    t = self.tool(int(m.group(1)))
                    if not t["name"]:
                        t["name"] = m.group(2).strip() or None
                    continue
                code = re.sub(r"\([^)]*\)", " ", line).split(";", 1)[0].upper().strip()
                if not code or code.startswith("%"):
                    continue
                words = _GC_WORD.findall(code)
                if not words:
                    continue
                vals: dict[str, float] = {}
                gs = []
                for letter, value in words:
                    v = float(value)
                    if letter == "G":
                        gs.append(v)
                    else:
                        vals.setdefault(letter, v)
                if "T" in vals:
                    pending = int(vals["T"])
                if _M6.search(code):
                    if pending is not None:
                        tool = pending
                    self.tool_changes += 1
                    self.tool(tool)
                dwell = False
                for g in gs:
                    gi = int(g) if g == int(g) else g
                    if gi in (0, 1, 2, 3):
                        motion, canned = gi, None
                    elif gi == 4:
                        dwell = True
                    elif gi == 20:
                        scale = INCH
                    elif gi == 21:
                        scale = 1.0
                    elif gi == 90:
                        relative = False
                    elif gi == 91:
                        relative = True
                    elif gi in (73, 81, 82, 83):
                        canned = [gi, None, None]
                        motion = gi
                    elif gi == 80:
                        canned = None
                        if motion in (73, 81, 82, 83):
                            motion = 0
                if dwell:
                    self.est_time += vals.get("P", vals.get("S", 0.0))
                    continue
                if "F" in vals:
                    feed = vals["F"] * scale
                has_xyz = any(k in vals for k in "XYZ")
                if canned is not None:
                    if "R" in vals:
                        canned[1] = vals["R"] * scale
                    if "Z" in vals:
                        canned[2] = vals["Z"] * scale
                    if not any(k in vals for k in "XY"):
                        continue
                    nx = (x or 0) + vals["X"] * scale if relative and "X" in vals else (vals["X"] * scale if "X" in vals else x)
                    ny = (y or 0) + vals["Y"] * scale if relative and "Y" in vals else (vals["Y"] * scale if "Y" in vals else y)
                    if nx is None or ny is None:
                        continue
                    t = self.tool(tool)
                    t["used"] = True
                    if x is not None and y is not None:
                        d = math.hypot(nx - x, ny - y)
                        t["rapid_length_mm"] += d
                        self.est_time += d / RAPID_XY_MM_MIN * 60
                        self._add(tool, "rapid", x, y, ("L", nx, ny), nx, ny)
                    r = canned[1] if canned[1] is not None else (z if z is not None else 1.0)
                    depth = canned[2] if canned[2] is not None else 0.0
                    t["plunges"] += 1
                    dz = abs(r - depth)
                    self.est_time += dz / min(feed or 100.0, RAPID_Z_MM_MIN) * 60 + dz / RAPID_Z_MM_MIN * 60
                    self.drills.append((tool, nx, ny))
                    self._bound("bounds", (nx, ny, min(depth, r), nx, ny, max(depth, r)))
                    self._bound("cut_bounds", (nx, ny, depth, nx, ny, depth))
                    x, y, z = nx, ny, r
                    continue
                if not has_xyz and motion not in (2, 3):
                    continue
                if motion not in (0, 1, 2, 3):
                    continue

                def axis(k, cur):
                    if k not in vals:
                        return cur
                    v = vals[k] * scale
                    return (cur or 0.0) + v if relative else v

                nx, ny, nz = axis("X", x), axis("Y", y), axis("Z", z)
                t = self.tool(tool)
                if x is None or y is None:
                    x, y, z = nx, ny, nz
                    if nx is not None and ny is not None:
                        zz = nz if nz is not None else 0.0
                        self._bound("bounds", (nx, ny, zz, nx, ny, zz))
                    continue
                if nx is None or ny is None:
                    nx, ny = x, y
                dz = (nz - z) if (nz is not None and z is not None) else 0.0
                dxy = math.hypot(nx - x, ny - y)
                arc = None
                if motion in (2, 3) and ("I" in vals or "J" in vals):
                    cx = x + vals.get("I", 0.0) * scale
                    cy = y + vals.get("J", 0.0) * scale
                    r = math.hypot(x - cx, y - cy)
                    a1 = math.atan2(y - cy, x - cx)
                    a2 = math.atan2(ny - cy, nx - cx)
                    if dxy < 1e-9:
                        sweep = 2 * math.pi
                    elif motion == 2:
                        sweep = (a1 - a2) % (2 * math.pi)
                    else:
                        sweep = (a2 - a1) % (2 * math.pi)
                    dxy = r * sweep
                    arc = (cx, cy, motion == 2)
                length = math.hypot(dxy, dz)
                zc = nz if nz is not None else 0.0
                zprev = z if z is not None else zc
                if arc:
                    e = arc_extents(x, y, nx, ny, *arc)
                else:
                    e = (min(x, nx), min(y, ny), max(x, nx), max(y, ny))
                self._bound("bounds", (e[0], e[1], min(zc, zprev), e[2], e[3], max(zc, zprev)))
                # plunges / drill points
                if zc <= 1e-6 < zprev:
                    t["plunges"] += 1
                    plunge_at = (tool, nx, ny)
                if motion == 0:
                    t["rapid_length_mm"] += length
                    self.est_time += max(dxy / RAPID_XY_MM_MIN, abs(dz) / RAPID_Z_MM_MIN) * 60
                    if dxy > 0:
                        self._add(tool, "rapid", x, y, ("L", nx, ny), nx, ny)
                else:
                    f_eff = min(feed or 100.0, MAX_FEED_MM_MIN)
                    if dxy < 1e-9:
                        f_eff = min(f_eff, RAPID_Z_MM_MIN)
                    self.est_time += length / f_eff * 60
                    t["used"] = True
                    cutting = zc <= 1e-6 or zprev <= 1e-6
                    if dxy > 1e-9 and cutting:
                        t["cut_length_mm"] += length
                        t["time_s"] += length / f_eff * 60
                        plunge_at = None
                        self._bound("cut_bounds", (e[0], e[1], min(zc, zprev), e[2], e[3], min(max(zc, zprev), 0.0)))
                        if arc:
                            cmd = ("A",) + (_arc_cmd(x, y, nx, ny, *arc), nx, ny)
                        else:
                            cmd = ("L", nx, ny)
                        self._add(tool, "cut", x, y, cmd, nx, ny)
                    elif dxy > 1e-9:
                        t["rapid_length_mm"] += length
                        self._add(tool, "rapid", x, y, ("L", nx, ny), nx, ny)
                    elif cutting:
                        t["time_s"] += length / f_eff * 60
                        self._bound("cut_bounds", (nx, ny, min(zc, zprev), nx, ny, min(max(zc, zprev), 0.0)))
                # retract after a plunge without XY cutting -> drill point
                if plunge_at is not None and zc > 1e-6 and zprev <= 1e-6:
                    self.drills.append(plunge_at)
                    plunge_at = None
                x, y, z = nx, ny, nz if nz is not None else z


def _bounds_dict(b):
    if b is None:
        return None
    return {"min_x": round(b[0], 4), "min_y": round(b[1], 4), "min_z": round(b[2], 4),
            "max_x": round(b[3], 4), "max_y": round(b[4], 4), "max_z": round(b[5], 4)}


def _tool_list(model: _GcodeModel) -> list[dict]:
    out = []
    for n in sorted(model.tools):
        t = model.tools[n]
        if n == 0 and not (t["cut_length_mm"] or t["plunges"]):
            continue
        out.append({"number": n, "name": t["name"], "diameter": t["diameter"],
                    "cut_length_mm": round(t["cut_length_mm"], 2), "rapid_length_mm": round(t["rapid_length_mm"], 2),
                    "plunges": t["plunges"], "cut_time_s": round(t["time_s"], 1), "used": bool(t["used"])})
    return out


def gcode_stats(nc_path) -> dict:
    """Statistics of a G-code program:
    {"bounds": {"min_x","min_y","min_z","max_x","max_y","max_z"} of all moves (None if no move),
     "cut_bounds": the same for cutting moves (Z <= 0), "tools": [{"number", "name", "diameter",
     "cut_length_mm", "rapid_length_mm", "plunges", "cut_time_s", "used"}], "est_time_s",
     "tool_changes", "lines"}.

    Time estimate: feed moves at their F (capped at 3000 mm/min, Z-only at 2000), rapids at the
    Carvera Air seek rate 3000 mm/min XY / 2000 mm/min Z, dwells (G4 P seconds); no
    acceleration and no tool-change time (manual), so the real run takes somewhat longer."""
    m = _GcodeModel(nc_path, geometry=False)
    return {"bounds": _bounds_dict(m.bounds), "cut_bounds": _bounds_dict(m.cut_bounds), "tools": _tool_list(m),
            "est_time_s": round(m.est_time, 1), "tool_changes": m.tool_changes, "lines": m.lines}


def _path_d(subpaths) -> str:
    parts = []
    for sub in subpaths:
        _, sx, sy = sub[0]
        parts.append(f"M{_n(sx)} {_n(sy)}")
        for cmd in sub[1:]:
            if cmd[0] == "L":
                parts.append(f"L{_n(cmd[1])} {_n(cmd[2])}")
            else:
                parts.append(cmd[1])
    return "".join(parts)


def gcode_svg(nc_path, *, stock: dict | None = None, show_rapids: bool = True,
              max_segments: int = MAX_SEGMENTS, pins: list | None = None) -> str:
    """SVG of a G-code program: cutting moves per tool (stroke width = tool diameter when known
    from the (@FC|TOOL...) header), rapids dashed and faint (class `rapid`), drill points as
    circles (class `drill`), stock rectangle (class `stock`; stock = {"x","y","w","h"} or
    {"min_x","min_y","max_x","max_y"}, x/y default 0), origin marker with X/Y arrows (class
    `origin`) and a legend (class `legend`, one `legend-item tool-N` per tool). Groups per tool
    have classes `tool tool-N` and `data-tool`. Collinear segments are merged; geometry stops
    after `max_segments` segments (svg gets `data-truncated="1"`).
    `pins` = [{"x", "y", "diameter"}] alignment pins of a double-sided board (JobResult.alignment_pins),
    drawn as white rings with a cross (class `pins`, one `pin` per pin) and a legend line – side B
    shows where the board sits on the pins after the flip."""
    m = _GcodeModel(nc_path, max_segments=max_segments)
    pins = [p for p in (pins or []) if isinstance(p, dict) and isinstance(p.get("x"), (int, float))
            and isinstance(p.get("y"), (int, float))]
    bb = None
    if m.bounds:
        b = m.bounds
        bb = (b[0], b[1], b[3], b[4])
    srect = None
    if stock:
        if "w" in stock or "width" in stock:
            sx, sy = float(stock.get("x", 0.0)), float(stock.get("y", 0.0))
            srect = (sx, sy, sx + float(stock.get("w", stock.get("width", 0))),
                     sy + float(stock.get("h", stock.get("height", 0))))
        elif "max_x" in stock:
            srect = (float(stock.get("min_x", 0)), float(stock.get("min_y", 0)), float(stock["max_x"]),
                     float(stock["max_y"]))
        if srect:
            bb = _union(bb, srect)
    for p in pins:
        r = float(p.get("diameter") or 3.0) / 2
        bb = _union(bb, (p["x"] - r, p["y"] - r, p["x"] + r, p["y"] + r))
    bb = _union(bb, (0.0, 0.0, 0.0, 0.0))
    size = max(bb[2] - bb[0], bb[3] - bb[1], 5.0)
    arrow = max(3.0, 0.08 * size)
    bb = _union(bb, (0.0, 0.0, arrow * 1.2, arrow * 1.2))
    margin = 0.04 * size + 1.0
    tools = [t for t in _tool_list(m)]
    legend_h = (len(tools) + 1 + (1 if pins else 0)) * size * 0.04
    x0, y0, x1, y1 = bb[0] - margin, bb[1] - margin, bb[2] + margin, bb[3] + margin + legend_h
    w, h = x1 - x0, y1 - y0
    colors = {t["number"]: TOOL_PALETTE[i % len(TOOL_PALETTE)] for i, t in enumerate(tools)}

    parts = []
    if srect:
        parts.append(f'<rect class="stock" x="{_n(srect[0])}" y="{_n(srect[1])}" width="{_n(srect[2] - srect[0])}" '
                     f'height="{_n(srect[3] - srect[1])}" fill="#2a3b2f" stroke="#6b8f74" stroke-width="{_n(size / 400)}"/>')
    if show_rapids:
        rapid_d = "".join(_path_d(subs) for (tool, kind), subs in m.paths.items() if kind == "rapid")
        if rapid_d:
            sw = size / 600
            parts.append(f'<path class="rapid" d="{rapid_d}" fill="none" stroke="#9e9e9e" stroke-opacity="0.45" '
                         f'stroke-width="{_n(sw)}" stroke-dasharray="{_n(sw * 6)} {_n(sw * 4)}"/>')
    for t in tools:
        n = t["number"]
        subs = m.paths.get((n, "cut"))
        drills = [(x, y) for tn, x, y in m.drills if tn == n]
        if not subs and not drills:
            continue
        color = colors[n]
        dia = t["diameter"] or 0.0
        sw = dia if dia > 0 else size / 300
        g = [f'<g class="tool tool-{n}" data-tool="{n}" stroke="{color}" fill="{color}">']
        if subs:
            g.append(f'<path class="cut" d="{_path_d(subs)}" fill="none" stroke-width="{_n(sw)}" '
                     f'stroke-linecap="round" stroke-linejoin="round" stroke-opacity="0.85"/>')
        r = max(dia / 2, size / 400) if dia else max(0.15, size / 300)
        for x, y in drills:
            g.append(f'<circle class="drill" cx="{_n(x)}" cy="{_n(y)}" r="{_n(r)}" stroke="none"/>')
        g.append("</g>")
        parts.append("".join(g))
    if pins:
        pw = size / 250
        g = [f'<g class="pins" fill="none" stroke="#ffffff" stroke-width="{_n(pw)}">']
        for p in pins:
            r = float(p.get("diameter") or 3.0) / 2
            x, y = p["x"], p["y"]
            g.append(f'<g class="pin"><circle cx="{_n(x)}" cy="{_n(y)}" r="{_n(r)}"/>'
                     f'<path d="M{_n(x - r * 1.6)} {_n(y)}H{_n(x + r * 1.6)}M{_n(x)} {_n(y - r * 1.6)}V{_n(y + r * 1.6)}"/></g>')
        g.append("</g>")
        parts.append("".join(g))
    aw = arrow / 12
    parts.append(f'<g class="origin" fill="none" stroke-width="{_n(aw)}">'
                 f'<path class="axis-x" stroke="#ff5252" d="M0 0H{_n(arrow)}M{_n(arrow * 0.8)} {_n(arrow * 0.1)}'
                 f'L{_n(arrow)} 0L{_n(arrow * 0.8)} {_n(-arrow * 0.1)}"/>'
                 f'<path class="axis-y" stroke="#69f0ae" d="M0 0V{_n(arrow)}M{_n(arrow * 0.1)} {_n(arrow * 0.8)}'
                 f'L0 {_n(arrow)}L{_n(-arrow * 0.1)} {_n(arrow * 0.8)}"/>'
                 f'<circle r="{_n(arrow * 0.12)}" stroke="#ffffff"/></g>')
    # legend in unflipped SVG coordinates (top-left of the view)
    fs = size * 0.03
    lx, ly = x0 + margin * 0.5, -y1 + fs * 1.4
    leg = [f'<g class="legend" font-family="sans-serif" font-size="{_n(fs)}" fill="#e0e0e0">']
    for i, t in enumerate(tools):
        yy = ly + i * fs * 1.35
        label = f"T{t['number']}" + (f" {t['name']}" if t["name"] else "")
        leg.append(f'<g class="legend-item tool-{t["number"]}" data-tool="{t["number"]}">'
                   f'<rect x="{_n(lx)}" y="{_n(yy - fs * 0.8)}" width="{_n(fs * 1.6)}" height="{_n(fs * 0.8)}" '
                   f'fill="{colors[t["number"]]}"/>'
                   f'<text x="{_n(lx + fs * 2)}" y="{_n(yy)}">{escape(label)}</text></g>')
    if pins:
        yy = ly + len(tools) * fs * 1.35
        pd = float(pins[0].get("diameter") or 3.0)
        leg.append(f'<g class="legend-item legend-pins"><circle cx="{_n(lx + fs * 0.8)}" cy="{_n(yy - fs * 0.4)}" '
                   f'r="{_n(fs * 0.4)}" fill="none" stroke="#ffffff" stroke-width="{_n(fs / 10)}"/>'
                   f'<text x="{_n(lx + fs * 2)}" y="{_n(yy)}">{escape("zarovnávací kolíky ⌀%g mm" % pd)}</text></g>')
    leg.append("</g>")
    trunc = ' data-truncated="1"' if m.truncated else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" class="pcb-preview gcode-preview" '
            f'viewBox="{_n(x0)} {_n(-y1)} {_n(w)} {_n(h)}" width="{_n(w)}mm" height="{_n(h)}mm"{trunc}>'
            f'<rect class="bg" x="{_n(x0)}" y="{_n(-y1)}" width="{_n(w)}" height="{_n(h)}" fill="{COLORS["bg"]}"/>'
            f'<g class="flip" transform="scale(1 -1)">{"".join(parts)}</g>{"".join(leg)}</svg>')
