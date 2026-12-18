"""Copper-clad stock (cuprextit) reused over several jobs - pure geometry, no web, no files.

A piece of stock stays glued on the machine bed between jobs; every job cuts its boards out of it
and leaves holes. The *used areas* of a stock are rectangles in stock coordinates (X0 Y0 = the
lower-left corner of the stock = the work origin of every job on it, Y up):

    {"x0", "y0", "x1", "y1", "kind": "board"|"pins", "label": str, ...extra keys of the caller}

A board's area = its placed bounding box enlarged by the reach of the tool around it (outline cutter
radius; isolation reach for a board without outline) + a safety margin, clipped to the stock.
Alignment pins of a double-sided job count too, and a double-sided stock is turned over during the
job, so its areas are also recorded mirrored (the stock may lie either side up afterwards).

The web hub (carvera_web.stock_store) keeps the records on disk; pcbcam.panel.check_layout /
auto_arrange take the areas as obstacles (`obstacles=`) and pcbcam.job.generate_job reports the areas
a job will use (JobResult.used_areas).
"""

from __future__ import annotations

import math

# a classic 100 x 160 mm Eurocard blank laid landscape on the bed: w x h = X x Y = 160 x 100 mm
DEFAULT_STOCK_SIZE = {"w": 160.0, "h": 100.0, "t": 1.6}
USED_MARGIN_MM = 1.0  # safety margin around a used area (cutter wobble, burr, the user's taping)
_EPS = 1e-6


def _f(v, what: str) -> float:
    if isinstance(v, bool):
        raise ValueError(f"{what}: neplatné číslo {v!r}")
    x = float(v)
    if not math.isfinite(x):
        raise ValueError(f"{what}: neplatné číslo {v!r}")
    return x


def area_rect(a) -> tuple[float, float, float, float]:
    """(x0, y0, x1, y1) of an area dict (normalised: x0 <= x1, y0 <= y1)."""
    x0, y0 = _f(a["x0"], "x0"), _f(a["y0"], "y0")
    x1, y1 = _f(a["x1"], "x1"), _f(a["y1"], "y1")
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def clip_rect(r, stock) -> tuple[float, float, float, float] | None:
    """Rectangle clipped to the stock [0, w] x [0, h]; None when nothing is left."""
    W, H = float(stock["w"]), float(stock["h"])
    x0, y0, x1, y1 = max(r[0], 0.0), max(r[1], 0.0), min(r[2], W), min(r[3], H)
    if x1 - x0 <= _EPS or y1 - y0 <= _EPS:
        return None
    return (x0, y0, x1, y1)


def _area(r, kind: str, label: str) -> dict:
    return {"x0": round(r[0], 3), "y0": round(r[1], 3), "x1": round(r[2], 3), "y1": round(r[3], 3),
            "kind": kind, "label": label}


def _mirror(r, stock, flip_axis: str):
    W, H = float(stock["w"]), float(stock["h"])
    if flip_axis == "x":
        return (W - r[2], r[1], W - r[0], r[3])
    return (r[0], H - r[3], r[2], H - r[1])


def used_areas(boards, stock, *, reach: float = 0.0, margin: float = USED_MARGIN_MM, pins=(),
               pin_diameter: float | None = None, double_sided: bool = False, flip_axis: str = "x") -> list[dict]:
    """Areas of the stock a job uses.

    boards: [{"name", "rect": (x0, y0, x1, y1)} or {"name", "bbox_on_stock": {"min_x", "min_y", "max_x", "max_y"}},
    optionally "reach" (per-board tool reach overriding `reach`)] in stock coordinates.
    pins: [(x, y)] centres of alignment pin holes (diameter `pin_diameter`)."""
    if not stock:
        return []
    out = []
    rects = []
    for b in boards or ():
        if "rect" in b:
            r = tuple(float(v) for v in b["rect"])
        else:
            bb = b["bbox_on_stock"]
            r = (float(bb["min_x"]), float(bb["min_y"]), float(bb["max_x"]), float(bb["max_y"]))
        g = float(b.get("reach", reach) or 0.0) + float(margin or 0.0)
        rects.append(((r[0] - g, r[1] - g, r[2] + g, r[3] + g), "board", str(b.get("name") or "deska")))
    if pins:
        half = float(pin_diameter or 3.0) / 2 + float(margin or 0.0)
        for x, y in pins:
            rects.append(((float(x) - half, float(y) - half, float(x) + half, float(y) + half), "pins", "kolík"))
    for r, kind, label in rects:
        c = clip_rect(r, stock)
        if c:
            out.append(_area(c, kind, label))
        if double_sided:
            m = clip_rect(_mirror(r, stock, flip_axis), stock)
            if m and not (c and all(abs(p - q) < 1e-3 for p, q in zip(m, c))):
                out.append(_area(m, kind, label + " (otočená strana)"))
    return out


def union_area(rects) -> float:
    """Area of the union of rectangles (x0, y0, x1, y1) - coordinate compression, exact."""
    rs = [r for r in rects if r[2] - r[0] > _EPS and r[3] - r[1] > _EPS]
    if not rs:
        return 0.0
    xs = sorted({r[0] for r in rs} | {r[2] for r in rs})
    total = 0.0
    for xa, xb in zip(xs, xs[1:]):
        if xb - xa <= _EPS:
            continue
        spans = sorted((r[1], r[3]) for r in rs if r[0] <= xa + _EPS and r[2] >= xb - _EPS)
        cover, cur = 0.0, None
        for a, b in spans:
            if cur is None or a > cur[1]:
                if cur:
                    cover += cur[1] - cur[0]
                cur = [a, b]
            else:
                cur[1] = max(cur[1], b)
        if cur:
            cover += cur[1] - cur[0]
        total += cover * (xb - xa)
    return total


def free_fraction(stock, areas) -> float:
    """Share of the stock (0..1) not covered by the areas."""
    if not stock:
        return 1.0
    W, H = float(stock["w"]), float(stock["h"])
    if W <= 0 or H <= 0:
        return 0.0
    clipped = [c for c in (clip_rect(area_rect(a), stock) for a in areas or ()) if c]
    return max(0.0, min(1.0, 1.0 - union_area(clipped) / (W * H)))


def rects_overlap(a, b, eps: float = 1e-3) -> bool:
    return min(a[2], b[2]) - max(a[0], b[0]) > eps and min(a[3], b[3]) - max(a[1], b[1]) > eps


def obstacle_label(a: dict) -> str:
    """'deska „blink“ z jobu „Test“' / 'zarovnávací kolík z jobu „Test“' – for the layout messages."""
    what = "zarovnávací kolík" if a.get("kind") == "pins" else f"deska „{a.get('label') or 'deska'}“"
    job = a.get("job_name")
    return f"{what} z jobu „{job}“" if job else what
