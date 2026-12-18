"""Double-sided boards: registration (alignment) pins, flip transform, side B messages.

Workflow (two programs):
  A_top    - alignment pin holes (through the stock into the wasteboard), drilling of all holes,
             front copper isolation (and milled holes).
  B_bottom - after turning the blank over around the flip axis and putting it back on the pins:
             back copper isolation, then the outline (cut last, after both sides).

Mirror rule: the blank is turned over around its centre line, so a point (x, y) of the top view
(KiCad coordinates, also for B.Cu) lies after the flip at
    flip_axis "x" (left <-> right):  (W - x, y)
    flip_axis "y" (top <-> bottom):  (x, H - y)
(W, H = stock size, origin = lower-left corner of the stock). The work origin XY must stay the
same for both programs (do not re-zero XY after the flip; Z may be re-probed). The pins keep
the blank aligned: the pin holes are either on the flip axis (they map onto themselves) or a
mirror-symmetric pair (they swap places).
"""

from __future__ import annotations

import math

from .excellon import format_diameter
from .gcode import m118_text_is_safe
from .validate import Messages, cz_dia, cz_num

# Default alignment pins: 3 mm dowel / steel pins, holes milled with the end mill (helix),
# through the stock (thickness `t` of the stock, default 1.6 mm) and 2 mm into the wasteboard.
DEFAULT_PINS = {
    "diameter": 3.0,  # [mm] hole diameter = pin diameter (use pins that fit tightly)
    "depth": None,  # [mm] negative Z of the hole bottom; None = -(stock thickness + into_wasteboard)
    "into_wasteboard": 2.0,  # [mm] how deep the hole goes into the wasteboard below the stock
    "clearance": 1.5,  # [mm] min. distance of the hole edge from boards (outline cut) and stock edge
    "stepdown": 0.4,  # [mm] depth per helix turn
}
DEFAULT_STOCK_THICKNESS_MM = 1.6


def pin_settings(pins: dict | None, stock: dict) -> dict:
    cfg = dict(DEFAULT_PINS)
    for key, value in (pins or {}).items():
        if key not in DEFAULT_PINS:
            raise ValueError(f"Neznámé nastavení kolíků {key!r}; známé: {sorted(DEFAULT_PINS)}")
        cfg[key] = value
    for key in ("diameter", "into_wasteboard", "clearance", "stepdown"):
        v = float(cfg[key])
        if not math.isfinite(v) or v < 0 or (key in ("diameter", "stepdown") and v <= 0):
            raise ValueError(f"Neplatné nastavení kolíků {key}={cfg[key]!r}")
        cfg[key] = v
    if not 1.0 <= cfg["diameter"] <= 8.0:
        raise ValueError("Průměr zarovnávacích kolíků musí být 1–8 mm")
    t = float(stock.get("t") or DEFAULT_STOCK_THICKNESS_MM)
    if cfg["depth"] is None:
        cfg["depth"] = -(t + cfg["into_wasteboard"])
    cfg["depth"] = float(cfg["depth"])
    if not -10.0 <= cfg["depth"] < 0:
        raise ValueError(f"Hloubka děr pro kolíky {cz_num(cfg['depth'])} mm mimo rozsah −10 až 0 mm")
    return cfg


MIN_PIN_SPACING_MM = 10.0  # two pins on one side of the boards: at least this far apart


def place_pins(union, stock: dict, flip_axis: str, diameter: float, clearance: float,
               cutter_radius: float = 0.0):
    """Two pin hole centres [(x, y), (x, y)] that map onto the pin holes after the flip, or None.

    union = (min_x, min_y, max_x, max_y) of all boards on the stock. Tried in order:
    1. both on the flip axis line (they map onto themselves): one before and one after the boards,
       or both in one free stretch of the line (at least MIN_PIN_SPACING_MM apart),
    2. a mirror-symmetric pair in the side margins (they swap places after the flip)."""
    W, H = float(stock["w"]), float(stock["h"])
    r = diameter / 2
    keep = cutter_radius + clearance + r  # min. distance hole centre <-> board rectangle
    edge = clearance + r  # min. distance hole centre <-> stock edge
    if flip_axis == "x":
        axis, cross_lo, cross_hi = W / 2, union[0], union[2]  # axis line x = W/2 runs along Y
        along_lo, along_hi, length = union[1], union[3], H
        side_lo, side_hi, width = union[0], union[2], W
    else:
        axis, cross_lo, cross_hi = H / 2, union[1], union[3]
        along_lo, along_hi, length = union[0], union[2], W
        side_lo, side_hi, width = union[1], union[3], H

    def on_axis(t):
        return (axis, t) if flip_axis == "x" else (t, axis)

    # 1. on the axis line: free stretches [a, b] for the hole centre
    if axis <= cross_lo - keep or axis >= cross_hi + keep:  # the line misses the boards
        free = [(edge, length - edge)]
    else:
        free = [(edge, along_lo - keep), (along_hi + keep, length - edge)]
    free = [(a, b) for a, b in free if b >= a - 1e-9]
    if len(free) == 2:
        return [on_axis((free[0][0] + free[0][1]) / 2), on_axis((free[1][0] + free[1][1]) / 2)]
    for a, b in free:
        if b - a >= MIN_PIN_SPACING_MM - 1e-9:
            return [on_axis(a), on_axis(b)]
    # 2. symmetric pair in the margins across the axis
    a_max = min(side_lo, width - side_hi) - keep
    if a_max >= edge - 1e-9:
        a = (edge + a_max) / 2
        if flip_axis == "x":
            return [(a, H / 2), (W - a, H / 2)]
        return [(W / 2, a), (W / 2, H - a)]
    return None


def pins_ngc(pins, cfg: dict, tool_diameter: float, *, zsafe: float, zchange: float,
             feed: float, plunge_feed: float, spindle: float) -> str:
    """pcb2gcode-like program milling the pin holes with the end mill (helical, rings inwards)."""
    R = cfg["diameter"] / 2
    rt = tool_diameter / 2
    if tool_diameter >= cfg["diameter"] - 0.1:
        raise ValueError(f"Fréza {cz_dia(tool_diameter)} mm je příliš velká na díry pro kolíky "
                         f"{cz_dia(cfg['diameter'])} mm")
    outer = R - rt
    inner = min(rt * 0.8, outer)
    n = max(1, math.ceil((outer - inner) / (0.7 * tool_diameter) - 1e-9)) if outer > inner else 0
    rings = [outer - k * (outer - inner) / n for k in range(n + 1)] if n else [outer]
    depth = cfg["depth"]
    step = cfg["stepdown"]
    levels = []
    z = 0.0
    while z > depth + 1e-9:
        z = max(depth, z - step)
        levels.append(z)

    def f(v):
        s = f"{v:.5f}"
        return "0.00000" if s == "-0.00000" else s

    out = [
        "( pcbcam: alignment pin holes )",
        "G94 ( Millimeters per minute feed rate. )",
        "G21 ( Units == Millimeters. )",
        "G90 ( Absolute coordinates. )",
        f"G00 S{spindle:g} ( RPM spindle speed. )",
        f"G01 F{f(feed)} ( Feedrate. )",
        "",
        f"G00 Z{f(zchange)} (Retract to tool change height)",
        "T1",
        "M5",
        "G04 P1.00000",
        f"(MSG, Change tool bit to cutter diameter {tool_diameter:.5f}mm)",
        "M6",
        "M0",
        "M3",
        "G04 P1.00000",
        f"G00 Z{f(zsafe)} ( retract )",
        "",
    ]
    for k, (cx, cy) in enumerate(pins, 1):
        out.append(f"( alignment pin hole {k}: D{format_diameter(cfg['diameter'])} mm )")
        out.append(f"G00 X{f(cx + outer)} Y{f(cy)}")
        out.append(f"G01 Z0.20000 F{f(plunge_feed)}")
        out.append(f"G01 F{f(feed)}")
        prev = 0.0
        for z in levels:
            out.append(f"G01 X{f(cx + outer)} Y{f(cy)}")
            out.append(f"G02 X{f(cx + outer)} Y{f(cy)} Z{f(z)} I{f(-outer)} J0.00000")
            for rr in rings:
                out.append(f"G01 X{f(cx + rr)} Y{f(cy)}")
                out.append(f"G02 X{f(cx + rr)} Y{f(cy)} I{f(-rr)} J0.00000")
            prev = z
        del prev
        out.append(f"G00 Z{f(zsafe)}")
        out.append("")
    out += [f"G00 Z{f(zchange)} ( All done -- retract )", "M5", "G04 P1.000000", "M9", "M2", ""]
    return "\n".join(out)


def flip_messages(flip_axis: str, pin_d: float) -> tuple[list[str], list[str]]:
    """(M118 lines, comment lines) at the start of side B. M118 text must stay ASCII-safe.

    Wording matches the web UI (opt-flip): "x" = zleva doprava (kolem svisle osy),
    "y" = odspodu nahoru (kolem vodorovne osy). M118 cannot contain "(" (the firmware cuts
    the line there), so the axis goes after a comma; the text starts with "Otoc" because
    a leading P/X/Y/... would be read as a G-code word by the 2.1.0 preview. For the same
    reason no punctuation may stand right before a word starting with K, S, J ... (", kolem",
    "- stejny" are unsafe), so the parts are joined by spaces."""
    how, axis = (("zleva doprava", "kolem svisle osy") if flip_axis == "x"
                 else ("odspodu nahoru", "kolem vodorovne osy"))
    pin = f"D{format_diameter(pin_d)} mm"
    # ASCII only: the comments go to the machine with the program
    comments = [
        "( STRANA B - spodni strana desky )",
        f"( Otoc desku {how} - {axis} - a nasad ji na zarovnavaci koliky {pin}. )",
        "( Pocatek X Y v Controlleru NEMEN - musi zustat stejny jako pro stranu A, Z muzes znovu zmerit. )",
    ]
    candidates = [
        [f"Otoc desku {how} {axis}, nasad na koliky {pin}",
         "Nemen pocatek XY - musi zustat jako u strany A"],
        [f"Otoc desku {how} {axis}, nasad na koliky", "Nemen pocatek XY"],
        [f"Otoc desku {how}, nasad na koliky", "Nemen pocatek XY"],
    ]
    for lines in candidates:
        if all(m118_text_is_safe(t) for t in lines):
            return [f"M118 {t}" for t in lines], comments
    return ["M118 Otoc desku, nasad na koliky"] if m118_text_is_safe("Otoc desku, nasad na koliky") else [], comments


def check_double_inputs(boards, stock, flip_axis: str) -> Messages:
    msgs = Messages()
    if not stock:
        msgs.error("stock_required", "Oboustranná deska potřebuje zadaný rozměr polotovaru (šířka × výška) – "
                                     "podle něj se zrcadlí spodní strana a umístí zarovnávací kolíky.")
    if flip_axis not in ("x", "y"):
        msgs.error("flip_axis", f"Osa otočení musí být „x“ nebo „y“, ne {flip_axis!r}.")
    for b in boards:
        if not b.get("back"):
            msgs.error("back_missing", f"Deska {b.get('name') or b.get('id')}: oboustranná deska potřebuje "
                                       f"zadní měď (B.Cu, *-B_Cu.gbr).")
    return msgs
