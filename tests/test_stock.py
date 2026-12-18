"""Reused copper-clad stock (cuprextit): used areas, collisions, auto arrange around them, origin."""

import shutil

import pytest
from conftest import DATA

from pcbcam import ValidationError, auto_arrange, check_layout, generate_job
from pcbcam.panel import placed_bbox
from pcbcam.stock import DEFAULT_STOCK_SIZE, free_fraction, union_area, used_areas
from pcbcam.validate import gcode_extents

real = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")

FRONT = DATA / "test-F_Cu.gbr"
BACK = DATA / "double" / "test-B_Cu.gbr"
OUTLINE = DATA / "test-Edge_Cuts.gbr"
DRILL = DATA / "test-PTH.drl"
STOCK = {"w": 100, "h": 160}


def area(x0, y0, x1, y1, **kw):
    return dict({"x0": x0, "y0": y0, "x1": x1, "y1": y1, "kind": "board", "label": "stará", "job_name": "Minule"}, **kw)


def board(i, x, y, rot=0, w=20, h=15):
    return {"id": i, "name": f"deska-{i}", "size": {"w": w, "h": h}, "placement": {"x": x, "y": y, "rot": rot}}


# ---- geometry -------------------------------------------------------------------------------------

def test_default_size_is_eurocard_landscape():
    # 100 x 160 Eurocard laid landscape: 160 mm in X (width), 100 mm in Y (height); thickness unchanged
    assert DEFAULT_STOCK_SIZE == {"w": 160.0, "h": 100.0, "t": 1.6}


def test_used_areas_reach_margin_clip_and_pins():
    a = used_areas([{"name": "a", "rect": (0, 0, 20, 15), "reach": 0.4}], STOCK, margin=1.0,
                   pins=[(50, 2)], pin_diameter=3.0)
    assert a[0] == {"x0": 0.0, "y0": 0.0, "x1": 21.4, "y1": 16.4, "kind": "board", "label": "a"}  # clipped at 0
    assert a[1]["kind"] == "pins" and (a[1]["x0"], a[1]["y0"], a[1]["x1"], a[1]["y1"]) == (47.5, 0.0, 52.5, 4.5)
    assert used_areas([{"name": "a", "rect": (0, 0, 20, 15)}], None) == []


def test_used_areas_double_sided_adds_mirror():
    a = used_areas([{"name": "a", "rect": (10, 10, 30, 25)}], STOCK, margin=0, double_sided=True, flip_axis="x")
    assert [(x["x0"], x["x1"]) for x in a] == [(10.0, 30.0), (70.0, 90.0)]
    # symmetric board: the mirrored area is the same one -> recorded once
    sym = used_areas([{"name": "s", "rect": (40, 10, 60, 25)}], STOCK, margin=0, double_sided=True, flip_axis="x")
    assert len(sym) == 1


def test_union_area_and_free_fraction():
    assert union_area([(0, 0, 10, 10), (5, 5, 15, 15)]) == pytest.approx(175)
    assert union_area([(0, 0, 10, 10), (0, 0, 10, 10)]) == pytest.approx(100)
    assert free_fraction({"w": 10, "h": 10}, [area(0, 0, 5, 10)]) == pytest.approx(0.5)
    assert free_fraction({"w": 10, "h": 10}, [area(-5, -5, 50, 50)]) == 0.0  # clipped to the stock
    assert free_fraction(STOCK, []) == 1.0


# ---- layout check ---------------------------------------------------------------------------------

def test_check_layout_board_on_used_area_is_error():
    msgs = check_layout([board("a", 5, 5)], STOCK, obstacles=[area(0, 0, 22, 17)])
    err = [m for m in msgs if m["level"] == "error"]
    assert [m["code"] for m in err] == ["board_on_used_area"]
    assert "deska-a" in err[0]["message"] and "„Minule“" in err[0]["message"]
    assert "vyfrézované" in err[0]["message"]
    # touching the area is fine (the area already includes the old cutter and a margin)
    assert not [m for m in check_layout([board("a", 22, 0)], STOCK, obstacles=[area(0, 0, 22, 17)])
                if m["level"] == "error"]
    # without obstacles nothing changes
    assert not [m for m in check_layout([board("a", 5, 5)], STOCK) if m["level"] == "error"]


def test_check_layout_invalid_obstacle():
    msgs = check_layout([board("a", 5, 5)], STOCK, obstacles=[{"x0": "x"}])
    assert [m["code"] for m in msgs] == ["stock_areas_invalid"]


# ---- auto arrange ---------------------------------------------------------------------------------

def test_auto_arrange_avoids_used_areas():
    obst = [area(0, 0, 60, 40), area(70, 0, 100, 160)]
    sizes = [{"id": str(i), "w": 20, "h": 15} for i in range(6)]
    res = auto_arrange(sizes, STOCK, spacing=3, obstacles=obst)
    assert res["fits"]
    boards = [board(k, p["x"], p["y"], p["rot"]) for k, p in res["placements"].items()]
    msgs = check_layout(boards, STOCK, spacing=3, obstacles=obst)
    assert not [m for m in msgs if m["level"] == "error"], msgs
    for b in boards:
        x0, y0, x1, y1 = placed_bbox(20, 15, b["placement"])
        assert x1 <= 70 + 1e-6  # the right strip is used
        assert not (x0 < 60 and y0 < 40)


def test_auto_arrange_full_stock_overflows():
    res = auto_arrange([{"id": "a", "w": 20, "h": 15}], {"w": 50, "h": 50}, obstacles=[area(0, 0, 50, 40)])
    assert not res["fits"] and res["overflow"] == ["a"]


# ---- generation -----------------------------------------------------------------------------------

def pboard(i, x, y, rot=0):
    return {"id": i, "name": f"deska-{i}", "front": str(FRONT), "outline": str(OUTLINE),
            "drills": [str(DRILL)], "placement": {"x": x, "y": y, "rot": rot}}


@real
def test_single_board_on_used_stock_origin_and_areas(tmp_path):
    obst = [area(0, 0, 30, 30)]
    res = generate_job(tmp_path / "j", boards=[pboard("a", 40, 50)], stock=STOCK, obstacles=obst)
    # one single-sided board: origin = lower-left corner of the stock, the board at its placement
    ext = gcode_extents(res.gcode_path)
    assert ext["outline.ngc"] == pytest.approx((39.6, 49.6, 60.4, 65.4), abs=1e-3)
    ua = res.to_dict()["used_areas"]
    assert len(ua) == 1 and ua[0]["kind"] == "board"
    # board 20 x 15 at (40, 50) + outline cutter radius 0.4 + 1 mm margin
    assert (ua[0]["x0"], ua[0]["y0"], ua[0]["x1"], ua[0]["y1"]) == pytest.approx((38.6, 48.6, 61.4, 66.4))


@real
def test_board_on_used_area_fails_generation(tmp_path):
    with pytest.raises(ValidationError) as e:
        generate_job(tmp_path / "j", boards=[pboard("a", 10, 10)], stock=STOCK, obstacles=[area(0, 0, 30, 30)])
    assert "board_on_used_area" in [m["code"] for m in e.value.messages]
    assert not (tmp_path / "j" / "merged.nc").exists()
    with pytest.raises(ValidationError) as e:  # panel path too
        generate_job(tmp_path / "k", boards=[pboard("a", 40, 40), pboard("b", 10, 10)], stock=STOCK,
                     obstacles=[area(0, 0, 30, 30)])
    assert "board_on_used_area" in [m["code"] for m in e.value.messages]


def test_obstacles_need_stock_and_refuse_double_sided(tmp_path):
    with pytest.raises(ValueError):
        generate_job(tmp_path / "j", boards=[pboard("a", 40, 40)], obstacles=[area(0, 0, 30, 30)])
    b = dict(pboard("a", 40, 40), back=str(BACK))
    with pytest.raises(ValidationError) as e:
        generate_job(tmp_path / "k", boards=[b], stock=STOCK, double_sided=True, obstacles=[area(0, 0, 30, 30)])
    assert [m["code"] for m in e.value.messages] == ["double_on_used_stock"]


@real
def test_double_sided_used_areas_include_pins_and_mirror(tmp_path):
    b = dict(pboard("a", 5, 15), back=str(BACK))
    res = generate_job(tmp_path / "j", boards=[b], stock={"w": 40, "h": 45}, double_sided=True, flip_axis="x")
    ua = res.used_areas
    boards = [(a["x0"], a["x1"]) for a in ua if a["kind"] == "board"]
    # the board 5..25 (+ reach) and its mirror after turning the stock over left <-> right: 15..35
    assert boards == [pytest.approx((3.6, 26.4)), pytest.approx((13.6, 36.4))]
    assert any(a["kind"] == "pins" for a in ua)
