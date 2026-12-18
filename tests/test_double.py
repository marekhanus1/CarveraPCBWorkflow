"""Double-sided boards: alignment pins, mirrored side B, two programs."""

import math
import re
import shutil

import pytest
from conftest import DATA

from pcbcam import PcbCamError, ValidationError, generate_job
from pcbcam.double import pin_settings, pins_ngc, place_pins
from pcbcam.gcode import m118_text_is_safe
from pcbcam.panel import mirror_transform
from pcbcam.validate import check_back, gcode_extents

real = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")

FRONT = DATA / "test-F_Cu.gbr"
BACK = DATA / "double" / "test-B_Cu.gbr"
OUTLINE = DATA / "test-Edge_Cuts.gbr"
DRILL = DATA / "test-PTH.drl"
# holes of tests/data board with a pad on the back copper
BACK_PAD_HOLES = [(3, 3), (5, 12), (15, 12), (10, 7)]


# ---- pins ---------------------------------------------------------------------------------------

def mirrored_set(points, stock, axis):
    t = mirror_transform(stock, axis)
    return sorted((round(x, 6), round(y, 6)) for x, y in (t.point(*p) for p in points))


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("union", [(5, 10, 25, 25), (10, 10, 30, 25), (0, 0, 20, 15), (12, 3, 28, 38)])
def test_pins_map_onto_themselves(axis, union):
    stock = {"w": 40, "h": 45}
    pins = place_pins(union, stock, axis, 3.0, 1.5, 0.4)
    assert pins is not None and len(pins) == 2
    assert mirrored_set(pins, stock, axis) == sorted((round(x, 6), round(y, 6)) for x, y in pins)
    keep = 0.4 + 1.5 + 1.5
    for x, y in pins:
        assert 3.0 - 1e-9 <= x <= 37.0 + 1e-9 and 3.0 - 1e-9 <= y <= 42.0 + 1e-9  # clearance from stock edge
        dx = max(union[0] - x, 0, x - union[2])
        dy = max(union[1] - y, 0, y - union[3])
        assert math.hypot(dx, dy) >= keep - 1e-9  # clear of the boards
    assert math.dist(*pins) >= 10 - 1e-9


def test_pins_symmetric_pair_and_no_room():
    stock = {"w": 60, "h": 20}
    # boards fill the height on the axis line -> pair left/right of the boards
    pins = place_pins((15, 0, 45, 20), stock, "x", 3.0, 1.5, 0.4)
    assert pins == [pytest.approx((7.3, 10.0)), pytest.approx((52.7, 10.0))]
    assert place_pins((2, 0, 58, 20), stock, "x", 3.0, 1.5, 0.4) is None


def test_pin_settings_and_program():
    cfg = pin_settings(None, {"w": 40, "h": 40})
    assert cfg["diameter"] == 3.0 and cfg["depth"] == pytest.approx(-3.6)
    assert pin_settings({"into_wasteboard": 1}, {"w": 40, "h": 40, "t": 1.0})["depth"] == pytest.approx(-2.0)
    with pytest.raises(ValueError):
        pin_settings({"bogus": 1}, {"w": 1, "h": 1})
    text = pins_ngc([(20, 5), (20, 35)], cfg, 0.8, zsafe=1.5, zchange=30, feed=150, plunge_feed=75, spindle=13000)
    assert "(MSG, Change tool bit to cutter diameter 0.80000mm)" in text
    zs = [float(z) for z in re.findall(r"Z(-[\d.]+)", text)]
    assert min(zs) == pytest.approx(-3.6)
    ext = gcode_extents_text(text)
    # hole 3 mm with a 0.8 mm cutter: path radius 1.1 around the centres
    assert ext == pytest.approx((18.9, 3.9, 21.1, 36.1), abs=1e-6)
    with pytest.raises(ValueError, match="Fréza 3 mm je příliš velká na díry pro kolíky 3 mm"):
        pins_ngc([(0, 0)], cfg, 3.0, zsafe=1.5, zchange=30, feed=1, plunge_feed=1, spindle=1)
    with pytest.raises(ValueError, match="Hloubka děr pro kolíky \u221212,5 mm mimo rozsah \u221210 až 0 mm"):
        pin_settings({"depth": -12.5}, {"w": 40, "h": 40})


def gcode_extents_text(text, tmp=None):
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".nc", delete=False) as f:
        f.write(text)
    return gcode_extents(f.name)["_all"]


def test_check_back_layer():
    msgs, g = check_back(BACK, (0, 0, 20, 15))
    assert g is not None and msgs.errors == []
    msgs, _ = check_back(FRONT, (0, 0, 20, 15), name="test-F_Cu.gbr")
    assert [m["code"] for m in msgs.errors] == ["back_wrong_layer"]
    msgs, _ = check_back(BACK, (100, 100, 120, 115))
    assert [m["code"] for m in msgs.errors] == ["back_outside_board"]


def test_check_back_without_copper_pour(tmp_path):
    # test board B.Cu: pads and traces only -> warning naming B.Cu; a poured layer -> no warning
    msgs, _ = check_back(BACK, (0, 0, 20, 15))
    [m] = [m for m in msgs.to_list() if m["code"] == "back_no_copper_pour" and m["level"] == "warning"]
    assert m["message"].startswith("Zadní měď pokrývá jen") and "na B.Cu zónu GND" in m["message"]
    pour = tmp_path / "pour-B_Cu.gbr"
    pour.write_text((DATA / "validate" / "pour-F_Cu.gbr").read_text().replace("Copper,L1,Top", "Copper,L2,Bot"))
    msgs, _ = check_back(pour, (0, -15, 20, 0))
    assert msgs.to_list() == []


def test_flip_messages_are_m118_safe():
    from pcbcam.double import flip_messages

    for axis in "xy":
        m118, comments = flip_messages(axis, 3.0)
        assert m118 and all(m118_text_is_safe(line[len("M118 "):]) for line in m118)
        assert all(line.isascii() and line.count("(") == 1 and line.count(")") == 1 for line in comments)


@pytest.mark.parametrize("axis, how", [("x", "zleva doprava kolem svisle osy"),
                                       ("y", "odspodu nahoru kolem vodorovne osy")])
@pytest.mark.parametrize("pin_d", [3.0, 3.175])
def test_flip_messages_match_ui_wording(axis, how, pin_d):
    """Same wording as the web UI (opt-flip); the full first candidate (pin size, XY note) fits."""
    from pcbcam.double import flip_messages

    m118, comments = flip_messages(axis, pin_d)
    assert m118 == [f"M118 Otoc desku {how}, nasad na koliky D{pin_d:g} mm",
                    "M118 Nemen pocatek XY - musi zustat jako u strany A"]
    assert how.split(" kolem")[0] in comments[1] and "kolem osy" not in comments[1]


# ---- generation (real pcb2gcode) -------------------------------------------------------------------

def dboard(x=5, y=10, rot=0, back=BACK):
    return {"id": "d", "name": "oboustranna", "front": str(FRONT), "back": str(back) if back else None,
            "outline": str(OUTLINE), "drills": [str(DRILL)], "placement": {"x": x, "y": y, "rot": rot}}


def xy_points(text, section):
    m = re.search(rf"\( {re.escape(section)} \)\n(.*?)\( {re.escape(section)} end \)", text, re.S)
    assert m, section
    pts = []
    for line in m.group(1).splitlines():
        if (mx := re.search(r"X(-?[\d.]+)", line)) and (my := re.search(r"Y(-?[\d.]+)", line)):
            pts.append((float(mx.group(1)), float(my.group(1))))
    return pts


def drill_points(text):
    return {(round(x, 3), round(y, 3)) for x, y in xy_points(text, "drill.ngc")}


@real
@pytest.mark.parametrize("axis", ["x", "y"])
def test_double_sided_two_programs_mirror(tmp_path, axis):
    stock = {"w": 40, "h": 45}
    res = generate_job(tmp_path / "j", boards=[dboard()], stock=stock, double_sided=True, flip_axis=axis,
                       output_name="moje deska")
    d = res.to_dict()
    files = [o["file"] for o in d["outputs"]]
    assert files == ["moje_deska_A_top.nc", "moje_deska_B_bottom.nc"]
    assert [o["side"] for o in d["outputs"]] == ["top", "bottom"]
    assert res.gcode_path.name == files[0] and not (tmp_path / "j" / "merged.nc").exists()
    a = (tmp_path / "j" / files[0]).read_text()
    b = (tmp_path / "j" / files[1]).read_text()
    assert [s["file"] for s in d["outputs"][0]["sections"]] == ["drill.ngc", "front.ngc", "milldrill.ngc", "pins.ngc"]
    assert [s["file"] for s in d["outputs"][1]["sections"]] == ["back.ngc", "outline.ngc"]
    flute = [m for m in d["messages"] if m["code"] == "pins_flute"]
    assert len(flute) == 1 and flute[0]["level"] == "warning" and "délku břitu" in flute[0]["message"]
    # side B starts with the flip instructions, the outline is cut last
    assert re.search(r"G54\n(?:M331\.3[^\n]*\n)?\( STRANA B.*?\nM118 Otoc desku " + ("zleva doprava kolem svisle osy" if axis == "x"
                     else "odspodu nahoru kolem vodorovne osy"), b, re.S)
    assert b.index("( back.ngc )") < b.index("( outline.ngc )")

    t = mirror_transform(stock, axis)
    holes_a = drill_points(a)
    placed = {(hx + 5, hy + 10) for hx, hy in BACK_PAD_HOLES}
    assert placed <= holes_a
    back_pts = xy_points(b, "back.ngc")

    def nearest(p):
        return min(math.dist(p, q) for q in back_pts)

    # a hole drilled on side A at P is after the flip at mirror(P): the back pad isolation
    # (pad 1.6 mm, V-bit 0.2 mm -> path ~0.9 mm from the centre) is around mirror(P)
    for p in placed:
        assert 0.75 <= nearest(t.point(*p)) <= 1.15, p
    assert max(nearest(p) for p in placed) > 1.15  # not mirrored would not match

    # outline on B mirrored: board x 5..25 (axis x) / y 10..25 (axis y)
    ext_b = gcode_extents(tmp_path / "j" / files[1])
    if axis == "x":
        assert ext_b["outline.ngc"] == pytest.approx((15 - 0.4, 10 - 0.4, 35 + 0.4, 25 + 0.4), abs=1e-3)
    else:
        assert ext_b["outline.ngc"] == pytest.approx((5 - 0.4, 20 - 0.4, 25 + 0.4, 35 + 0.4), abs=1e-3)
    # alignment pins: on side A, symmetric under the flip
    pins = [(p["x"], p["y"]) for p in d["alignment_pins"]]
    assert len(pins) == 2 and mirrored_set(pins, stock, axis) == sorted((round(x, 6), round(y, 6)) for x, y in pins)
    ext_pins = gcode_extents(tmp_path / "j" / files[0])["pins.ngc"]
    assert ext_pins[0] <= min(x for x, _ in pins) - 1.1 + 1e-3
    # tool changes: side A drills + V-bit + end mill, side B V-bit + end mill
    assert [ln for ln in b.splitlines() if ln.startswith("M6")] == ["M6 T1", "M6 T2"]
    assert len([ln for ln in a.splitlines() if ln.startswith("M6")]) == 4
    assert d["double_sided"] is True and d["flip_axis"] == axis
    # both programs inside the stock
    for f in files:
        allb = gcode_extents(tmp_path / "j" / f)["_all"]
        assert allb[0] >= -0.5 and allb[1] >= -0.5 and allb[2] <= 40.5 and allb[3] <= 45.5


@real
def test_double_sided_errors(tmp_path):
    with pytest.raises(ValidationError) as e:
        generate_job(tmp_path / "a", boards=[dboard()], double_sided=True)
    assert "stock_required" in [m["code"] for m in e.value.messages]
    with pytest.raises(ValidationError) as e:
        generate_job(tmp_path / "b", boards=[dboard(back=None)], stock={"w": 40, "h": 45}, double_sided=True)
    assert "back_missing" in [m["code"] for m in e.value.messages]
    with pytest.raises(ValidationError) as e:
        generate_job(tmp_path / "c", boards=[dboard(x=0, y=0)], stock={"w": 20, "h": 15}, double_sided=True)
    assert "pins_no_room" in [m["code"] for m in e.value.messages]
    # old API: back without double_sided is still refused
    with pytest.raises(PcbCamError):
        generate_job(tmp_path / "d", front=FRONT, back=BACK, outline=OUTLINE)


@real
def test_double_sided_old_api_kwargs(tmp_path):
    res = generate_job(tmp_path / "j", front=FRONT, back=BACK, outline=OUTLINE, drill=DRILL,
                       double_sided=True, stock={"w": 40, "h": 45})
    assert [o["file"] for o in res.outputs] == ["deska_A_top.nc", "deska_B_bottom.nc"]
    # the board stays at the origin, pins go where there is room
    assert res.boards[0]["bbox_on_stock"]["min_x"] == 0.0
    assert len(res.alignment_pins) == 2


@real
def test_cli_double_sided_and_multiple_drills(tmp_path, capsys):
    import json

    from pcbcam.__main__ import main as cli_main

    npth = DATA / "panel" / "test-NPTH.drl"
    rc = cli_main(["--job-dir", str(tmp_path / "j"), "--front", str(FRONT), "--back", str(BACK),
                   "--outline", str(OUTLINE), "--drill", str(DRILL), "--drill", str(npth),
                   "--double-sided", "--stock", "40,45", "--flip-axis", "y"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert [o["file"] for o in out["outputs"]] == ["deska_A_top.nc", "deska_B_bottom.nc"]
    assert len(out["alignment_pins"]) == 2
    with pytest.raises(SystemExit):
        cli_main(["--job-dir", str(tmp_path / "k"), "--front", str(FRONT), "--stock", "40"])


@real
def test_double_sided_copies(tmp_path, monkeypatch):
    """Two copies of one double-sided design: one pcb2gcode run per side, both copies on both sides
    (the back of copy 2 mirrored to its own place), pins around all boards."""
    from pcbcam import job as job_mod

    calls = []
    orig = job_mod._run_pcb2gcode

    def counting(cmd, cwd, timeout, record_manifest=None):
        calls.append(cwd)
        return orig(cmd, cwd, timeout, record_manifest=record_manifest)

    stock = {"w": 70, "h": 45}
    b1, b2 = dboard(), dboard(x=35)
    b2["id"], b2["name"] = "d2", "oboustranna (2)"
    monkeypatch.setattr(job_mod, "_run_pcb2gcode", counting)
    res = generate_job(tmp_path / "j", boards=[b1, b2], stock=stock, double_sided=True, flip_axis="x")
    assert len(calls) == 2  # front + back of the one design
    files = [o["file"] for o in res.to_dict()["outputs"]]
    a = (tmp_path / "j" / files[0]).read_text()
    b = (tmp_path / "j" / files[1]).read_text()
    holes = drill_points(a)
    assert {(hx + 5, hy + 10) for hx, hy in BACK_PAD_HOLES} <= holes
    assert {(hx + 35, hy + 10) for hx, hy in BACK_PAD_HOLES} <= holes
    ext_b = gcode_extents(tmp_path / "j" / files[1])
    # outlines x 5..25 and 35..55 mirrored in X on a 70 mm blank -> 15..35 and 45..65
    assert ext_b["outline.ngc"] == pytest.approx((15 - 0.4, 10 - 0.4, 65 + 0.4, 25 + 0.4), abs=1e-3)
    assert [ln for ln in b.splitlines() if ln.startswith("M6")] == ["M6 T1", "M6 T2"]
    assert len(res.alignment_pins) == 2
