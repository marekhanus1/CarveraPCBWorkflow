"""Input checks, origin normalization and G-code bounds check (pure Python, no Qt).

Every finding is a message {"level": "error"|"warning"|"info", "code": str, "message": str}
(Czech, says what is wrong and how to fix it in KiCad). Errors block the job, warnings and
infos are shown with the result. `Messages` deduplicates identical texts (the highest level
wins).

Origin rule
-----------
The user sets the work origin (X0 Y0) in the Controller at the lower-left corner of the stock,
so the program must start at the board's lower-left corner: pcbcam always shifts all layers by
the same offset so that the lower-left corner of the outline bounding box (Edge.Cuts centre
line, the edge pcb2gcode cuts along) is X0 Y0. pcb2gcode applies `x-offset`/`y-offset` to every
layer (front, outline, drill, milldrill), so drill holes stay aligned with the copper.
Without an outline the reference is the bounding box of the copper and the holes.

G-code bounds rule
------------------
After merging, the XY extents of every move (G0/G1 and G2/G3 arcs with their real extents)
are checked:
  - min X / min Y >= -(outline cutter radius + 0.1 mm): the outline is cut outside the board
    edge, so the cutter centre runs one radius left of / below X0 Y0; nothing else may be
    negative. Without an outline the isolation passes may reach isolation-width + V-bit
    diameter outside the copper, which is allowed instead.
  - max X <= 302 mm, max Y <= 212 mm: Carvera Air (CA1) travel, soft_endstop.x_min / y_min of
    the Controller's config_ca1.json (-302 / -212); the real limit also depends on where the
    work origin is, the Controller's soft limits check that.
  - drill holes lie inside the outline path.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from .excellon import DrillData, parse_drill_file
from .gerber import (GerberData, GerberError, arc_extents, copper_coverage, looks_like_excellon, looks_like_gerber,
                     parse_gerber)

LEVELS = ("error", "warning", "info")
_RANK = {lvl: i for i, lvl in enumerate(LEVELS)}

# Carvera Air (CA1) travel [mm]: carveracontroller/config_ca1.json soft_endstop.x_min / y_min
CARVERA_AIR_TRAVEL_MM = (302.0, 212.0)
MAX_COORD_MM = 2000.0  # larger coordinates = wrong number format / units
TINY_BOARD_MM = 3.0
OUTSIDE_TOL_MM = 0.05
GCODE_MARGIN_MM = 0.1
# Copper share of the board area below which the layer has no copper pour (GND zone). Measured on
# KiCad exports (kicad-cli, rasterised by gerber.copper_coverage): boards without a pour 4-17 %
# (blink fixture 8 %), with a GND pour 59-87 % (blink reproduction with pour 71 %). Without a pour
# pcb2gcode clears the whole isolation-width around every trace: ~3x longer V-bit path (blink
# reproduction 1880 -> 715 mm, a 61 x 36 mm board 9.9 -> 3.3 m).
COPPER_POUR_MIN_SHARE = 0.30


# ---- messages ------------------------------------------------------------------------------

class Messages:
    """Ordered, deduplicated list of messages."""

    def __init__(self, items=None):
        self._items: list[dict] = []
        for item in items or ():
            self.add_item(item)

    def add(self, level: str, code: str, message: str) -> None:
        if level not in _RANK:
            raise ValueError(f"unknown message level {level!r}")
        message = str(message).strip()
        if not message:
            return
        for item in self._items:
            if item["message"] == message:
                if _RANK[level] < _RANK[item["level"]]:
                    item["level"], item["code"] = level, code
                return
        self._items.append({"level": level, "code": code, "message": message})

    def error(self, code, message):
        self.add("error", code, message)

    def warning(self, code, message):
        self.add("warning", code, message)

    def info(self, code, message):
        self.add("info", code, message)

    def add_item(self, item) -> None:
        if isinstance(item, str):
            for m in legacy_messages([item]):
                self.add(m["level"], m["code"], m["message"])
        elif isinstance(item, dict):
            self.add(item.get("level") if item.get("level") in _RANK else "warning",
                     str(item.get("code") or "message"), str(item.get("message") or ""))

    def extend(self, items) -> None:
        for item in items or ():
            self.add_item(item)

    @property
    def errors(self) -> list[dict]:
        return [m for m in self._items if m["level"] == "error"]

    def texts(self, *levels) -> list[str]:
        return [m["message"] for m in self._items if not levels or m["level"] in levels]

    def to_list(self) -> list[dict]:
        return [dict(m) for m in self._items]

    def __iter__(self):
        return iter(self.to_list())

    def __len__(self):
        return len(self._items)


# pcb2gcode / gerbv stderr lines
_ROUNDED_RE = re.compile(r"^Info:\s*bit\s+\d+\s*\(([\d.]+)\s*mm\)\s*is rounded to\s*([\d.]+)\s*mm", re.I)
_PCB2GCODE_KNOWN = [
    (re.compile(r"Board dimensions unknown", re.I), "warning", "pcb2gcode_board_unknown",
     "pcb2gcode nezná rozměry desky (chybí obrys i měď) – vrtání může být posunuté. Nahraj i obrys (Edge.Cuts)."),
    (re.compile(r"fulfill all clearance requirements", re.I), "warning", "pcb2gcode_clearance",
     "Izolace: pcb2gcode nedokázal dodržet všechny mezery – některé spoje mohou zůstat propojené. "
     "Zkontroluj náhled izolace; pomůže menší V-bit nebo větší mezery mezi spoji v KiCadu."),
    (re.compile(r"zwork.*greater than zero", re.I), "warning", "pcb2gcode_zwork",
     "Hloubka izolace (zwork) je kladná – V-bit by se desky nedotkl. Oprav hloubku nástroje v knihovně."),
    (re.compile(r"high tolerance value", re.I), "warning", "pcb2gcode_tolerance",
     "Vysoká tolerance (tolerance) – dráhy se mohou odchylovat od navržených spojů."),
    (re.compile(r"Geometry of layer", re.I), "warning", "pcb2gcode_geometry",
     "pcb2gcode musel opravit neplatnou geometrii vrstvy – zkontroluj náhled. Původní hlášení: {line}"),
]


def translate_pcb2gcode_line(line: str):
    """(level, code, message) for one pcb2gcode/gerbv stderr line, or None to skip it."""
    line = line.strip()
    if not line:
        return None
    if m := _ROUNDED_RE.match(line):
        # pcbcam reports the snap itself in the same words -> the messages deduplicate
        return ("info", "drill_snap",
                f"Díry {cz_dia(float(m.group(1)))} mm se vrtají vrtákem {cz_dia(float(m.group(2)))} mm")
    for rx, level, code, text in _PCB2GCODE_KNOWN:
        if rx.search(line):
            return level, code, text.format(line=line)
    low = line.lower()
    if low.startswith("info:"):
        return "info", "pcb2gcode_info", "pcb2gcode: " + line[5:].strip()
    if low.startswith("warning") or "WARNING" in line:
        text = re.sub(r"^\**\s*\(process:\d+\):\s*", "", line)
        text = re.sub(r"^warning:?\s*", "", text, flags=re.I)
        return "warning", "pcb2gcode_warning", "pcb2gcode: " + text.strip()
    return None


def translate_pcb2gcode_stderr(stderr: str) -> list[dict]:
    out = Messages()
    for line in (stderr or "").splitlines():
        if t := translate_pcb2gcode_line(line):
            out.add(*t)
    return out.to_list()


_INFO_PATTERNS = ("se vrtají vrtákem", "zvětšena z", "posunuto o")


_OLD_SNAP_RE = re.compile(r"^Díry (\d+(?:\.\d+)?) mm se vrtají vrtákem (\d+(?:\.\d+)?) mm$")


def legacy_messages(warnings) -> list[dict]:
    """Messages from the plain string warnings of older results (deduplicated, pcb2gcode lines
    translated, so 'Info: bit 1 (0.9mm) is rounded to 1mm' merges with the Czech message)."""
    out = Messages()
    for w in warnings or ():
        if isinstance(w, dict):
            out.add_item(w)
            continue
        w = str(w).strip()
        if not w:
            continue
        t = translate_pcb2gcode_line(w) if w.lower().startswith(("info:", "warning")) or "WARNING" in w else None
        if not t and (m := _OLD_SNAP_RE.match(w)):  # older results: decimal dot -> same text as now
            t = ("info", "drill_snap", f"Díry {cz_dia(float(m.group(1)))} mm se vrtají vrtákem {cz_dia(float(m.group(2)))} mm")
        if t:
            out.add(*t)
        elif any(p in w for p in _INFO_PATTERNS):
            out.info("info", w)
        else:
            out.warning("warning", w)
    return out.to_list()


# ---- layer identification ---------------------------------------------------------------

LAYER_LABELS = {
    "top_copper": "přední měď (F.Cu)",
    "bottom_copper": "zadní měď (B.Cu)",
    "inner_copper": "vnitřní vrstva mědi (In*.Cu)",
    "profile": "obrys desky (Edge.Cuts)",
    "mask": "nepájivá maska (F/B.Mask)",
    "silk": "potisk (F/B.Silkscreen)",
    "paste": "pájecí pasta (F/B.Paste)",
    "fab": "dokumentační vrstva (Fab / Courtyard / User)",
    "drill_gerber": "vrtání exportované jako Gerber",
    "excellon": "vrtací soubor (Excellon)",
    "other": "jiná (nekopírovací) vrstva",
}

_NAME_PATTERNS = [
    (re.compile(r"(?:^|[-_.])f[._]cu(?:$|[-_.])|\.gtl$", re.I), "top_copper"),
    (re.compile(r"(?:^|[-_.])b[._]cu(?:$|[-_.])|\.gbl$", re.I), "bottom_copper"),
    (re.compile(r"(?:^|[-_.])in\d+[._]cu(?:$|[-_.])|\.g\d+$", re.I), "inner_copper"),
    (re.compile(r"edge[._]cuts|\.gko$|\.gm\d*$|\.gml$", re.I), "profile"),
    (re.compile(r"(?:^|[-_.])[fb][._]mask(?:$|[-_.])|\.g[tb]s$", re.I), "mask"),
    (re.compile(r"(?:^|[-_.])[fb][._]silk(?:s|screen)?(?:$|[-_.])|\.g[tb]o$", re.I), "silk"),
    (re.compile(r"(?:^|[-_.])[fb][._]paste(?:$|[-_.])|\.g[tb]p$", re.I), "paste"),
    (re.compile(r"(?:^|[-_.])(?:[fb][._](?:fab|crtyd|courtyard)|user[._]\w+|dwgs[._]user|cmts[._]user)(?:$|[-_.])",
                re.I), "fab"),
]


def layer_from_name(name: str | None) -> str | None:
    if not name:
        return None
    stem = Path(name).name
    if re.search(r"\.(drl|xln|exc|drd)$", stem, re.I):
        return "excellon"
    for rx, kind in _NAME_PATTERNS:
        if rx.search(stem):
            return kind
    return None


def layer_from_x2(ff: list[str] | None) -> str | None:
    if not ff:
        return None
    head = ff[0].strip().lower()
    if head == "copper":
        side = (ff[2] if len(ff) > 2 else "").strip().lower()
        layer = (ff[1] if len(ff) > 1 else "").strip().upper()
        if side == "bot":
            return "bottom_copper"
        if side == "inr":
            return "inner_copper"
        if side == "top" or layer == "L1":
            return "top_copper"
        return "inner_copper"
    return {"profile": "profile", "soldermask": "mask", "legend": "silk", "paste": "paste",
            "plated": "drill_gerber", "nonplated": "drill_gerber",
            "assemblydrawing": "fab", "fabricationdrawing": "fab", "component": "fab",
            "drillmap": "fab"}.get(head, "other")


def _hint_slot(kind: str) -> str:
    return {"bottom_copper": "Jen jednostranné desky: nahraj přední měď (*-F_Cu.gbr). Pokud jsou spoje na B.Cu, "
                             "přesuň je v KiCadu na F.Cu (nebo desku zrcadli) a exportuj znovu.",
            "profile": "Obrys (*-Edge_Cuts.gbr) patří do pole Obrys.",
            "top_copper": "Přední měď (*-F_Cu.gbr) patří do pole Přední měď.",
            "drill_gerber": "Vrtání exportuj v KiCadu přes Soubor → Výrobní výstupy → Vrtací soubory (formát Excellon) "
                            "a nahraj ho do pole Vrtání.",
            }.get(kind, "V KiCadu exportuj (Soubor → Výrobní výstupy → Gerbery) vrstvy F.Cu a Edge.Cuts "
                        "a nahraj je do správných polí.")


# ---- geometry helpers ----------------------------------------------------------------------

MINUS = "\u2212"  # true minus sign for user-facing Czech messages


def cz_num(v, decimals: int = 2, sign: bool = False) -> str:
    """Number for user-facing Czech messages: decimal comma, true minus, no trailing zeros.

    cz_num(-2.5) -> '−2,5', cz_num(1.001, 3) -> '1,001', cz_num(0.004) -> '0'.
    Never use it for G-code / CLI output (those need a decimal dot)."""
    v = float(v)
    s = f"{abs(v):.{decimals}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    if s == "0":
        return "0"
    return (MINUS if v < 0 else "+" if sign else "") + s.replace(".", ",")


def cz_dia(d) -> str:
    """Hole / tool diameter for messages: up to 3 decimals (0,8; 1; 1,001)."""
    return cz_num(d, 3)


def cz_range(a, b, decimals: int = 2) -> str:
    """'−2,5 až 17,5' (unit added by the caller)."""
    return f"{cz_num(a, decimals)} až {cz_num(b, decimals)}"


def _fmt(v: float) -> str:
    return cz_num(v, 2)


def _pt(x, y) -> str:
    return f"X {_fmt(x)} / Y {_fmt(y)}"


def _bbox_text(b) -> str:
    return f"X {cz_range(b[0], b[2])}, Y {cz_range(b[1], b[3])} mm"


def outline_centerline_bbox(g: GerberData):
    bbox = None
    for s in g.strokes:
        e = arc_extents(s.x1, s.y1, s.x2, s.y2, *s.arc) if s.arc else (
            min(s.x1, s.x2), min(s.y1, s.y2), max(s.x1, s.x2), max(s.y1, s.y2))
        bbox = e if bbox is None else (min(bbox[0], e[0]), min(bbox[1], e[1]), max(bbox[2], e[2]), max(bbox[3], e[3]))
    for r in g.regions:
        xs = [p[0] for p in r]
        ys = [p[1] for p in r]
        e = (min(xs), min(ys), max(xs), max(ys))
        bbox = e if bbox is None else (min(bbox[0], e[0]), min(bbox[1], e[1]), max(bbox[2], e[2]), max(bbox[3], e[3]))
    return bbox


def open_outline_ends(g: GerberData, tol: float = 0.01) -> list[tuple]:
    """End points of the outline strokes that are not shared by an even number of strokes."""
    cells: dict = {}
    nodes: list = []  # [x, y, degree]

    def node(x, y):
        cx, cy = round(x / tol), round(y / tol)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for idx in cells.get((cx + dx, cy + dy), ()):
                    n = nodes[idx]
                    if abs(n[0] - x) <= tol and abs(n[1] - y) <= tol:
                        return idx
        nodes.append([x, y, 0])
        cells.setdefault((cx, cy), []).append(len(nodes) - 1)
        return len(nodes) - 1

    for s in g.strokes:
        if math.hypot(s.x2 - s.x1, s.y2 - s.y1) <= tol and not s.arc:
            continue  # zero-length segment
        a = node(s.x1, s.y1)
        b = node(s.x2, s.y2)
        nodes[a][2] += 1
        nodes[b][2] += 1
    return [(n[0], n[1]) for n in nodes if n[2] % 2]


def _seg_dist(px, py, x1, y1, x2, y2) -> float:
    dx, dy = x2 - x1, y2 - y1
    ll = dx * dx + dy * dy
    t = 0.0 if ll == 0 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / ll))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _in_polygon(px, py, poly) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > py) != (y2 > py):
            if px < (x2 - x1) * (py - y1) / (y2 - y1) + x1:
                inside = not inside
    return inside


def on_copper(g: GerberData, px: float, py: float, tol: float = 0.05) -> bool:
    for fx, fy, ap in g.flashes:
        if abs(px - fx) <= ap.width / 2 + tol and abs(py - fy) <= ap.height / 2 + tol:
            return True
    for s in g.strokes:
        if s.arc:
            cx, cy, _ = s.arc
            r = math.hypot(s.x1 - cx, s.y1 - cy)
            d = min(abs(math.hypot(px - cx, py - cy) - r),
                    math.hypot(px - s.x1, py - s.y1), math.hypot(px - s.x2, py - s.y2))
        else:
            d = _seg_dist(px, py, s.x1, s.y1, s.x2, s.y2)
        if d <= s.width / 2 + tol:
            return True
    return any(_in_polygon(px, py, r) for r in g.regions)


# ---- input checks --------------------------------------------------------------------------

@dataclass
class InputCheck:
    messages: Messages = field(default_factory=Messages)
    front: GerberData | None = None
    outline: GerberData | None = None
    drill: DrillData | None = None
    board_bbox: tuple | None = None  # reference box (outline centre line, else copper + holes)
    reference: str | None = None  # "outline" / "copper" / None
    offset: tuple = (0.0, 0.0)  # added to every coordinate (pcb2gcode x-offset / y-offset)

    @property
    def board_size(self):
        b = self.board_bbox
        return (b[2] - b[0], b[3] - b[1]) if b else None


def _slot_check(msgs: Messages, slot: str, path, name: str | None, g: GerberData | None):
    """Wrong file in the wrong slot (X2 attributes first, KiCad file name as fallback)."""
    x2 = layer_from_x2(g.file_function) if g else None
    by_name = layer_from_name(name or (Path(path).name if path else None))
    kind = x2 or by_name
    src = "podle atributu %TF.FileFunction" if x2 else "podle názvu souboru"
    want = {"front": "top_copper", "outline": "profile"}[slot]
    slot_label = {"front": "Přední měď", "outline": "Obrys"}[slot]
    shown = name or Path(path).name
    if kind is None or kind == want:
        return
    if kind == "excellon":
        msgs.error(f"{slot}_wrong_layer", f"{slot_label}: soubor {shown} je vrtací soubor (Excellon), ne Gerber. "
                                          f"{_hint_slot('drill_gerber')}")
        return
    hard = kind in ("top_copper", "bottom_copper", "inner_copper", "profile", "mask", "silk", "paste",
                    "drill_gerber")
    text = (f"{slot_label}: soubor {shown} je {src} {LAYER_LABELS.get(kind, kind)}, "
            f"očekávám {LAYER_LABELS[want]}. {_hint_slot(kind if kind in ('bottom_copper', 'drill_gerber') else want)}")
    if hard or x2:
        msgs.error(f"{slot}_wrong_layer", text)
    else:
        msgs.warning(f"{slot}_wrong_layer", text)


def _read_gerber(msgs: Messages, slot: str, path, name: str | None) -> GerberData | None:
    slot_label = {"front": "Přední měď", "outline": "Obrys"}[slot]
    shown = name or Path(path).name
    if looks_like_excellon(path):
        msgs.error(f"{slot}_wrong_layer", f"{slot_label}: soubor {shown} je vrtací soubor (Excellon), ne Gerber. "
                                          f"{_hint_slot('drill_gerber' if slot == 'front' else 'profile')}")
        return None
    try:
        g = parse_gerber(path)
    except GerberError as e:
        msgs.error(f"{slot}_unreadable", f"{slot_label}: soubor {shown} není čitelný Gerber ({e}). "
                                         f"Exportuj ho znovu v KiCadu (Soubor → Výrobní výstupy → Gerbery).")
        return None
    if not g.objects:
        msgs.error(f"{slot}_empty", f"{slot_label}: soubor {shown} neobsahuje žádnou geometrii. "
                                    f"Zkontroluj, že je v KiCadu vrstva {'F.Cu' if slot == 'front' else 'Edge.Cuts'} "
                                    f"zaškrtnutá při exportu a že na ní něco je.")
    if g.units is None and g.objects:
        msgs.warning(f"{slot}_units", f"{slot_label}: soubor {shown} neuvádí jednotky (%MO) – předpokládám palce.")
    if g.max_abs > MAX_COORD_MM:
        msgs.error(f"{slot}_coords", f"{slot_label}: soubor {shown} má nesmyslně velké souřadnice "
                                     f"(až {cz_num(g.max_abs, 0)} mm) – špatný formát čísel nebo jednotky. Exportuj Gerbery "
                                     f"znovu z KiCadu (jednotky mm, formát 4.6).")
    if g.unknown_apertures:
        msgs.warning(f"{slot}_apertures", f"{slot_label}: soubor {shown} používá nedefinované apertury "
                                          f"D{', D'.join(str(d) for d in sorted(g.unknown_apertures))}.")
    before = len(msgs.errors)
    _slot_check(msgs, slot, path, name, g)
    return g if len(msgs.errors) == before else None  # wrong layer: no geometry checks on it


def _drill_kind(d: DrillData, name: str | None) -> bool | None:
    """True = plated only (PTH), False = non plated only (NPTH), None = mixed / unknown."""
    ff = [v.lower() for v in d.attributes.get("FileFunction", [])]
    if ff:
        if ff[0] == "plated" or "pth" in ff[-1:]:
            return True if "npth" not in ff else False
        if ff[0] == "nonplated" or "npth" in ff:
            return False
        return None
    stem = Path(name or d.path).stem.upper()
    if re.search(r"(^|[-_])NPTH$", stem):
        return False
    if re.search(r"(^|[-_])PTH$", stem):
        return True
    return None


def _read_drill(msgs: Messages, path, name: str | None) -> DrillData | None:
    shown = name or Path(path).name
    if looks_like_gerber(path) and not looks_like_excellon(path):
        msgs.error("drill_wrong_layer", f"Vrtání: soubor {shown} je Gerber, ne vrtací soubor Excellon. "
                                        f"{_hint_slot('drill_gerber')}")
        return None
    try:
        d = parse_drill_file(path)
    except (OSError, ValueError) as e:
        msgs.error("drill_unreadable", f"Vrtání: soubor {shown} nelze přečíst ({e}). Exportuj vrtání znovu "
                                       f"(KiCad: Výrobní výstupy → Vrtací soubory, formát Excellon, jednotky mm).")
        return None
    if not d.holes:
        msgs.error("drill_empty", f"Vrtání: soubor {shown} neobsahuje žádné otvory (prázdný nebo nečitelný "
                                  f"Excellon). Exportuj vrtání znovu, nebo pole Vrtání nech prázdné.")
        return d
    if d.units is None:
        msgs.warning("drill_units", f"Vrtání: soubor {shown} neuvádí jednotky (METRIC/INCH) – předpokládám palce. "
                                    f"Exportuj vrtání v KiCadu s jednotkami mm.")
    if d.integer_coords and d.zeros is None and d.format is None:
        msgs.warning("drill_format", f"Vrtání: soubor {shown} má souřadnice bez desetinné tečky a bez udaného "
                                     f"formátu – poloha děr může být špatně. V KiCadu zvol formát „Desítkový“.")
    bad_d = sorted({round(h.diameter, 3) for h in d.holes if not 0.05 <= h.diameter <= 20})
    if bad_d:
        msgs.error("drill_diameter", f"Vrtání: nesmyslné průměry děr {'; '.join(cz_dia(v) for v in bad_d)} mm "
                                     f"– pravděpodobně špatné jednotky (palce/mm). Exportuj vrtání s jednotkami mm.")
    if d.max_abs > MAX_COORD_MM:
        msgs.error("drill_coords", f"Vrtání: nesmyslně velké souřadnice děr (až {cz_num(d.max_abs, 0)} mm) – špatný formát "
                                   f"čísel nebo jednotky. Exportuj vrtání znovu (jednotky mm, formát Desítkový).")
    if _drill_kind(d, name) is True:
        # JQ-10: information only (most boards have no NPTH holes) – a warning on nearly every board hid the
        # warnings that matter
        msgs.info("npth_missing", f"Nahrán jen PTH soubor vrtání ({shown}) – montážní díry (NPTH) se nevyvrtají. "
                                  f"Pokud je deska má, přidej *-NPTH.drl.")
    return d


# Web hint (step 3 of the job wizard); the CLI replaces it with ROTATE_CLI_HINT (pcbcam.__main__)
ROTATE_HINT = "v kroku 3 (Rozmístění) ji otoč o 90°"
ROTATE_CLI_HINT = 'otoč ji v --boards: "placement": {"x": 0, "y": 0, "rot": 90}'


def is_rotation_message(m: dict) -> bool:
    """True for a finding saying the board fits the work area only rotated by 90 degrees."""
    return (m.get("code") == "board_needs_rotation"
            or (m.get("code") == "board_too_large" and ROTATE_HINT in (m.get("message") or "")))


def needs_rotation_message(w: float, h: float, travel=CARVERA_AIR_TRAVEL_MM) -> str:
    """Hint for a board that fits the Carvera Air work area only rotated by 90 degrees."""
    return (f"Deska {_fmt(w)} × {_fmt(h)} mm se do pracovního prostoru Carvera Air ({_fmt(travel[0])} × {_fmt(travel[1])} mm) "
            f"vejde jen otočená o 90° – {ROTATE_HINT}.")


def rotated_only_error_message(w: float, h: float, travel=CARVERA_AIR_TRAVEL_MM) -> str:
    """board_too_large for a job that cannot rotate the board (single board, rot 0) although it
    would fit rotated by 90 degrees."""
    return (f"Deska {_fmt(w)} × {_fmt(h)} mm je větší než pracovní prostor Carvera Air ({_fmt(travel[0])} × "
            f"{_fmt(travel[1])} mm), vejde se do něj jen otočená o 90° – {ROTATE_HINT}.")


def check_inputs(front=None, outline=None, drill=None, names: dict | None = None,
                 travel=CARVERA_AIR_TRAVEL_MM) -> InputCheck:
    """Check the input files and compute the origin offset (see module docstring).

    names: {"front"|"outline"|"drill": original file name} (KiCad suffixes help to detect
    a file in the wrong slot when the Gerber has no X2 attributes)."""
    names = names or {}
    res = InputCheck()
    msgs = res.messages
    if front:
        res.front = _read_gerber(msgs, "front", front, names.get("front"))
    if outline:
        res.outline = _read_gerber(msgs, "outline", outline, names.get("outline"))
    if drill:
        res.drill = _read_drill(msgs, drill, names.get("drill"))

    g_front = res.front if res.front and res.front.objects else None
    g_out = res.outline if res.outline and res.outline.objects else None
    holes = res.drill.holes if res.drill else []

    # ---- outline ----
    board = None
    if g_out is not None:
        if not g_out.strokes and not g_out.regions:
            msgs.error("outline_empty", "Obrys neobsahuje žádné čáry. V KiCadu nakresli obrys desky na vrstvu "
                                        "Edge.Cuts a exportuj ji.")
        else:
            ends = open_outline_ends(g_out)
            if ends:
                pts = "; ".join(_pt(x, y) for x, y in ends[:4]) + (" …" if len(ends) > 4 else "")
                msgs.error("outline_open", f"Obrys desky není uzavřený – volné konce čar u {pts}. V KiCadu spoj "
                                           f"čáry na vrstvě Edge.Cuts (DRC hlásí „Board outline“ chyby) a exportuj znovu.")
            board = outline_centerline_bbox(g_out)
            if board:
                w, h = board[2] - board[0], board[3] - board[1]
                if w < 1e-3 or h < 1e-3:
                    msgs.error("outline_degenerate", f"Obrys desky má nulovou plochu ({_fmt(w)} × {_fmt(h)} mm).")
                    board = None
                elif (w > travel[0] or h > travel[1]) and h <= travel[0] and w <= travel[1]:
                    # fits only rotated: the panel / layout path can place it with rot 90 (pcbcam.panel
                    # .check_layout checks the placed footprint); the single-board path turns this into
                    # an error (pcbcam.job._generate_single)
                    msgs.warning("board_needs_rotation", needs_rotation_message(w, h, travel))
                elif w > travel[0] or h > travel[1]:
                    msgs.error("board_too_large", f"Deska {_fmt(w)} × {_fmt(h)} mm je větší než pracovní prostor "
                                                  f"Carvera Air ({_fmt(travel[0])} × {_fmt(travel[1])} mm) a nevejde se "
                                                  f"do něj ani otočená o 90°.")
                elif min(w, h) < TINY_BOARD_MM:
                    msgs.warning("board_tiny", f"Deska je velmi malá ({_fmt(w)} × {_fmt(h)} mm) – zkontroluj obrys "
                                               f"a jednotky.")
    elif outline is None and (front or drill):
        msgs.warning("outline_missing", "Chybí obrys (Edge.Cuts): deska se nevyřízne a počátek X0 Y0 je levý dolní "
                                        "roh mědi / děr. Nahraj i *-Edge_Cuts.gbr.")

    if board is not None:
        res.board_bbox, res.reference = board, "outline"
    else:
        bb = None
        for b in ((g_front.bbox if g_front else None), (res.drill.bbox if holes else None)):
            if b:
                bb = b if bb is None else (min(bb[0], b[0]), min(bb[1], b[1]), max(bb[2], b[2]), max(bb[3], b[3]))
        if bb is not None and not msgs.errors:
            res.board_bbox, res.reference = bb, "copper"

    # ---- drill vs board ----
    if holes and board is not None:
        outside = [h for h in holes
                   if h.x < board[0] - h.diameter / 2 - OUTSIDE_TOL_MM or h.x > board[2] + h.diameter / 2 + OUTSIDE_TOL_MM
                   or h.y < board[1] - h.diameter / 2 - OUTSIDE_TOL_MM or h.y > board[3] + h.diameter / 2 + OUTSIDE_TOL_MM]
        if outside:
            hint = _alignment_hint(holes, board)
            pts = "; ".join(_pt(h.x, h.y) for h in outside[:3]) + (" …" if len(outside) > 3 else "")
            msgs.error("drill_outside_board",
                       f"Vrtání nesedí na desku: {len(outside)} z {len(holes)} děr leží mimo obrys "
                       f"(např. {pts}; obrys {_bbox_text(board)}). {hint}")
    elif holes and g_front is not None and g_front.bbox:
        fb = g_front.bbox
        outside = [h for h in holes if h.x < fb[0] - 1 or h.x > fb[2] + 1 or h.y < fb[1] - 1 or h.y > fb[3] + 1]
        if outside:
            msgs.error("drill_outside_copper",
                       f"Vrtání nesedí na měď: {len(outside)} z {len(holes)} děr leží mimo oblast mědi "
                       f"({_bbox_text(fb)}). {_alignment_hint(holes, fb)}")

    # ---- copper vs board ----
    if g_front is not None and board is not None and g_front.bbox:
        fb = g_front.bbox
        over = max(board[0] - fb[0], board[1] - fb[1], fb[2] - board[2], fb[3] - board[3])
        if over > 5:
            msgs.error("copper_outside_board",
                       f"Měď nesedí na obrys: přesahuje ho až o {_fmt(over)} mm (měď {_bbox_text(fb)}, obrys "
                       f"{_bbox_text(board)}). Gerbery F.Cu a Edge.Cuts byly nejspíš exportovány s jiným počátkem "
                       f"nebo z jiné desky – exportuj je znovu najednou.")
        elif over > OUTSIDE_TOL_MM:
            msgs.warning("copper_outside_board",
                         f"Měď přesahuje obrys desky až o {_fmt(over)} mm – část spojů se odřízne s obrysem. "
                         f"Zkontroluj v KiCadu DRC (Board edge clearance).")
        if over <= 5:
            share = copper_coverage(g_front, board)
            if share is not None and share < COPPER_POUR_MIN_SHARE:
                msgs.warning("no_copper_pour", no_pour_message(share))

    # ---- holes on copper ----
    if g_front is not None and holes and res.drill is not None and _drill_kind(res.drill, names.get("drill")) is not False \
            and not any(m["code"] in ("drill_outside_board", "drill_outside_copper") for m in msgs.errors):
        bare = [h for h in holes if not on_copper(g_front, h.x, h.y)]
        if bare:
            pts = "; ".join(f"{_pt(h.x, h.y)} (⌀{cz_dia(h.diameter)})" for h in bare[:4])
            msgs.warning("hole_not_on_copper",
                         f"{len(bare)} z {len(holes)} děr nemá kolem sebe měď (např. {pts}"
                         f"{' …' if len(bare) > 4 else ''}). U montážních (NPTH) děr je to v pořádku; jinak "
                         f"vrtání a měď nesedí (jiný počátek / jiná verze desky).")

    # ---- origin ----
    if res.board_bbox is not None and not msgs.errors:
        dx = round(-res.board_bbox[0], 4) + 0.0
        dy = round(-res.board_bbox[1], 4) + 0.0
        res.offset = (dx, dy)
        corner = "levý dolní roh obrysu" if res.reference == "outline" else "levý dolní roh mědi / děr"
        w, h = res.board_size
        if abs(dx) > 0.0005 or abs(dy) > 0.0005:
            msgs.info("origin_shifted", f"Deska nezačínala na 0,0 – posunuto o X {cz_num(dx, 3, sign=True)} / Y {cz_num(dy, 3, sign=True)} mm; "
                                        f"počátek X0 Y0 = {corner}.")
        if res.reference == "outline":
            msgs.info("board_size", f"Deska {_fmt(w)} × {_fmt(h)} mm; počátek X0 Y0 = {corner} "
                                    f"(nastav ho v Controlleru na roh materiálu).")
    return res


def no_pour_message(share: float, back: bool = False) -> str:
    """Warning text of a copper layer without a copper pour (share = copper / board area)."""
    layer, zone = ("Zadní měď", "B.Cu") if back else ("Měď", "F.Cu")
    return (f"{layer} pokrývá jen {round(share * 100)} % plochy desky – chybí rozlitá měď. V-bit pak odebírá skoro "
            f"celou plochu mezi spoji (zhruba 3× delší frézování, rychlejší opotřebení). V KiCadu přidej na {zone} "
            f"zónu GND přes celou desku (Přidat vyplněnou zónu) a před exportem znovu vyplň zóny (B).")


def check_back(back, board_bbox=None, name: str | None = None) -> tuple[Messages, GerberData | None]:
    """Checks of the back copper (B.Cu) of a double-sided board: readable, not empty, really the
    bottom copper layer (X2 attribute / KiCad file name) and inside the board outline."""
    msgs = Messages()
    shown = name or Path(back).name
    label = "Zadní měď"
    if looks_like_excellon(back):
        msgs.error("back_wrong_layer", f"{label}: soubor {shown} je vrtací soubor (Excellon), ne Gerber.")
        return msgs, None
    try:
        g = parse_gerber(back)
    except GerberError as e:
        msgs.error("back_unreadable", f"{label}: soubor {shown} není čitelný Gerber ({e}). Exportuj ho znovu v KiCadu.")
        return msgs, None
    if not g.objects:
        msgs.error("back_empty", f"{label}: soubor {shown} neobsahuje žádnou geometrii (vrstva B.Cu je prázdná "
                                 f"nebo nebyla exportována).")
        return msgs, None
    if g.max_abs > MAX_COORD_MM:
        msgs.error("back_coords", f"{label}: soubor {shown} má nesmyslně velké souřadnice (až {cz_num(g.max_abs, 0)} mm) – "
                                  f"špatný formát čísel nebo jednotky.")
    x2 = layer_from_x2(g.file_function)
    kind = x2 or layer_from_name(name or Path(back).name)
    if kind is not None and kind != "bottom_copper":
        text = (f"{label}: soubor {shown} je {'podle atributu %TF.FileFunction' if x2 else 'podle názvu souboru'} "
                f"{LAYER_LABELS.get(kind, kind)}, očekávám {LAYER_LABELS['bottom_copper']}.")
        if x2 or kind in ("top_copper", "profile", "mask", "silk", "paste", "drill_gerber", "inner_copper"):
            msgs.error("back_wrong_layer", text)
        else:
            msgs.warning("back_wrong_layer", text)
    if board_bbox is not None and g.bbox:
        fb, board = g.bbox, board_bbox
        over = max(board[0] - fb[0], board[1] - fb[1], fb[2] - board[2], fb[3] - board[3])
        if over > 5:
            msgs.error("back_outside_board",
                       f"Zadní měď nesedí na obrys: přesahuje ho až o {_fmt(over)} mm (měď {_bbox_text(fb)}, obrys "
                       f"{_bbox_text(board)}). B.Cu a Edge.Cuts musí být exportované najednou se stejným počátkem "
                       f"(B.Cu exportuj NEzrcadlenou – zrcadlení dělá pcbcam).")
        elif over > OUTSIDE_TOL_MM:
            msgs.warning("back_outside_board", f"Zadní měď přesahuje obrys desky až o {_fmt(over)} mm.")
        if over <= 5:
            share = copper_coverage(g, board)
            if share is not None and share < COPPER_POUR_MIN_SHARE:
                msgs.warning("back_no_copper_pour", no_pour_message(share, back=True))
    return msgs, g


def _alignment_hint(holes, ref) -> str:
    xs = [h.x for h in holes]
    ys = [h.y for h in holes]
    hb = (min(xs), min(ys), max(xs), max(ys))
    rw, rh = ref[2] - ref[0], ref[3] - ref[1]

    def fits(b):
        return b[0] >= ref[0] - 0.5 and b[1] >= ref[1] - 0.5 and b[2] <= ref[2] + 0.5 and b[3] <= ref[3] + 0.5

    size_fits = hb[2] - hb[0] <= rw + 0.5 and hb[3] - hb[1] <= rh + 0.5
    for factor, what in ((25.4, "palcích"), (1 / 25.4, "mm, ale čtené jako palce")):
        if not size_fits and fits(tuple(v * factor for v in hb)):
            return (f"Souřadnice děr vypadají jako v {what} – exportuj vrtání v KiCadu s jednotkami mm "
                    f"(Vrtací soubory → Jednotky: Milimetry).")
    hint = ("V KiCadu musí mít Gerbery i vrtání stejný počátek: v dialogu Vrtací soubory nastav „Počátek "
            "vrtání/umístění“ stejně jako volbu „Použít pomocný počátek“ u Gerberů (obojí absolutní, nebo obojí "
            "pomocný počátek), a exportuj obojí znovu.")
    if size_fits:
        hint = (f"Díry jsou proti desce posunuté (díry {_bbox_text(hb)}). " + hint)
    return hint


# ---- G-code bounds ---------------------------------------------------------------------------

_GC_WORD_RE = re.compile(r"([GXYIJ])\s*([+-]?\d*\.?\d+)")
_SECTION_RE = re.compile(r"^\(\s*(\S+\.ngc)(\s+end)?\s*\)$")


def gcode_extents(path) -> dict:
    """{section file name | "_all": (xmin, ymin, xmax, ymax)} of all XY moves of a merged program."""
    out: dict = {}
    x = y = None
    motion = 0
    section = None
    relative = False

    def grow(key, b):
        cur = out.get(key)
        out[key] = b if cur is None else (min(cur[0], b[0]), min(cur[1], b[1]), max(cur[2], b[2]), max(cur[3], b[3]))

    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.strip()
            if m := _SECTION_RE.match(line):
                section = None if m.group(2) else m.group(1)
                continue
            code = re.sub(r"\([^)]*\)", "", line).split(";", 1)[0].upper()
            if not code:
                continue
            words = _GC_WORD_RE.findall(code)
            nx, ny, i_off, j_off = x, y, 0.0, 0.0
            has_xy = False
            for letter, value in words:
                v = float(value)
                if letter == "G":
                    g = int(v)
                    if g in (0, 1, 2, 3):
                        motion = g
                    elif g == 90:
                        relative = False
                    elif g == 91:
                        relative = True
                elif letter == "X":
                    nx = (x or 0.0) + v if relative else v
                    has_xy = True
                elif letter == "Y":
                    ny = (y or 0.0) + v if relative else v
                    has_xy = True
                elif letter == "I":
                    i_off = v
                elif letter == "J":
                    j_off = v
            if not has_xy and motion not in (2, 3):
                continue
            if nx is None or ny is None:
                x, y = nx, ny
                continue
            if motion in (2, 3) and x is not None and y is not None and (i_off or j_off):
                b = arc_extents(x, y, nx, ny, x + i_off, y + j_off, motion == 2)
            else:
                b = (nx, ny, nx, ny) if x is None or y is None else (min(x, nx), min(y, ny), max(x, nx), max(y, ny))
                if x is None or y is None or motion == 0:
                    b = (nx, ny, nx, ny)
            grow("_all", b)
            if section:
                grow(section, b)
            x, y = nx, ny
    return out


def check_gcode_bounds(path, min_allowed: float, travel=CARVERA_AIR_TRAVEL_MM,
                       outline_present: bool = False) -> Messages:
    """Final safety check of the merged program (see module docstring)."""
    msgs = Messages()
    ext = gcode_extents(path)
    allb = ext.get("_all")
    if allb is None:
        return msgs
    if allb[0] < min_allowed - 1e-6 or allb[1] < min_allowed - 1e-6:
        msgs.error("gcode_negative",
                   f"G-code jde do záporných souřadnic (X min {_fmt(allb[0])}, Y min {_fmt(allb[1])} mm, povoleno "
                   f"nejvýš {_fmt(min_allowed)} mm) – stroj by obráběl mimo desku vlevo/dole od počátku. "
                   f"Zkontroluj, že Gerbery a vrtání mají v KiCadu stejný počátek, a exportuj je znovu.")
    if allb[2] > travel[0] + 1e-6 or allb[3] > travel[1] + 1e-6:
        msgs.error("gcode_out_of_area",
                   f"G-code přesahuje pracovní prostor Carvera Air (X max {_fmt(allb[2])}, Y max {_fmt(allb[3])} mm, "
                   f"limit {_fmt(travel[0])} × {_fmt(travel[1])} mm).")
    out_b = ext.get("outline.ngc")
    for name in ("drill.ngc", "milldrill.ngc"):
        b = ext.get(name)
        if outline_present and out_b and b and (b[0] < out_b[0] - 1e-3 or b[1] < out_b[1] - 1e-3
                                                or b[2] > out_b[2] + 1e-3 or b[3] > out_b[3] + 1e-3):
            msgs.error("gcode_drill_outside",
                       f"{'Vrtání' if name == 'drill.ngc' else 'Frézované díry'} v G-code leží mimo obrys "
                       f"({_bbox_text(b)}, obrys {_bbox_text(out_b)}) – vrtání a Gerbery nesedí.")
    return msgs
