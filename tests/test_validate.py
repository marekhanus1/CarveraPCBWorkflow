"""pcbcam.validate: input checks, origin normalization, G-code bounds, message dedupe."""

import math
import re
import shutil

import pytest
from conftest import DATA

from pcbcam import ValidationError, generate_job
from pcbcam.excellon import parse_drill_file
from pcbcam.gerber import arc_extents, copper_coverage, parse_gerber
from pcbcam.validate import (
    CARVERA_AIR_TRAVEL_MM,
    Messages,
    check_gcode_bounds,
    check_inputs,
    cz_dia,
    cz_num,
    cz_range,
    gcode_extents,
    layer_from_name,
    legacy_messages,
    outline_centerline_bbox,
    translate_pcb2gcode_stderr,
)

V = DATA / "validate"
KICAD = DATA / "import" / "kicad"
FRONT = DATA / "test-F_Cu.gbr"
OUTLINE = DATA / "test-Edge_Cuts.gbr"
DRILL = DATA / "test-PTH.drl"
needs_pcb2gcode = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")


def codes(check, level=None):
    return [m["code"] for m in check.messages.to_list() if level is None or m["level"] == level]


# ---- parsers ---------------------------------------------------------------------------------

def test_gerber_parser_reads_geometry_and_attributes():
    g = parse_gerber(V / "x2-top-F_Cu.gbr")
    assert g.units == "mm" and g.fs == ("L", 4, 6)
    assert g.file_function == ["Copper", "L1", "Top"]
    assert len(g.flashes) == 7 and len(g.strokes) == 3
    # pad 3 mm round at (5, 7.5) and 1.6 mm pads at (3, 3)
    assert g.bbox == pytest.approx((2.2, 2.2, 17.85, 12.8))
    assert parse_gerber(V / "kicad-x1-bottom.gbr").file_function == ["Copper", "L2", "Bot"]


def test_gerber_arcs_and_extents():
    g = parse_gerber(V / "rounded-Edge_Cuts.gbr")
    assert sum(1 for s in g.strokes if s.arc) == 4
    assert arc_extents(1, 0, -1, 0, 0, 0, False) == pytest.approx((-1, 0, 1, 1))  # ccw upper half
    assert arc_extents(1, 0, -1, 0, 0, 0, True) == pytest.approx((-1, -1, 1, 0))  # cw lower half
    assert arc_extents(1, 0, 1, 0, 0, 0, True) == pytest.approx((-1, -1, 1, 1))  # full circle


def test_excellon_integer_formats():
    lz = parse_drill_file(V / "int-lz.drl")
    assert [(round(h.x, 3), round(h.y, 3)) for h in lz.holes] == [(3.0, 3.0), (10.5, 7.0)]
    tz = parse_drill_file(V / "int-tz.drl")
    assert [(round(h.x, 2), round(h.y, 2)) for h in tz.holes] == [(3.0, 3.0), (10.5, 7.0)]
    assert tz.holes[0].diameter == pytest.approx(0.8, abs=0.001)
    d = parse_drill_file(DRILL)
    assert len(d.holes) == 7 and d.units == "mm" and not d.integer_coords


# ---- input checks ----------------------------------------------------------------------------

def test_good_board_has_no_errors_and_origin_at_corner():
    c = check_inputs(FRONT, OUTLINE, DRILL)
    assert codes(c, "error") == []
    assert c.offset == (0.0, 0.0) and c.reference == "outline"
    assert c.board_bbox == pytest.approx((0, 0, 20, 15))
    assert "origin_shifted" not in codes(c)
    assert "hole_not_on_copper" not in codes(c) and "copper_outside_board" not in codes(c)
    assert "board_size" in codes(c, "info")


def test_offset_board_is_normalized():
    c = check_inputs(V / "offset/test-F_Cu.gbr", V / "offset/test-Edge_Cuts.gbr", V / "offset/test-PTH.drl")
    assert codes(c, "error") == []
    assert c.offset == pytest.approx((37.3, 12.1))
    msg = [m["message"] for m in c.messages.to_list() if m["code"] == "origin_shifted"]
    assert msg and "posunuto o X +37,3 / Y +12,1 mm" in msg[0] and "levý dolní roh obrysu" in msg[0]


@pytest.mark.parametrize("front", ["x2-bottom.gbr", "kicad-x1-bottom.gbr", "board-B_Cu.gbr"])
def test_back_copper_in_front_slot_is_an_error(front):
    c = check_inputs(V / front, OUTLINE)
    assert codes(c, "error") == ["front_wrong_layer"]
    assert "B.Cu" in c.messages.errors[0]["message"]


@pytest.mark.parametrize("front", ["x2-mask.gbr", "board-F_Silkscreen.gbr", "x2-profile.gbr"])
def test_non_copper_in_front_slot_is_an_error(front):
    assert codes(check_inputs(V / front, OUTLINE), "error") == ["front_wrong_layer"]


def test_x2_attribute_wins_over_file_name_and_original_name_is_used():
    # file named B_Cu on disk, but uploaded as ...-F_Cu.gbr and X2 says top copper
    assert codes(check_inputs(V / "x2-top-F_Cu.gbr", OUTLINE, names={"front": "x-B_Cu.gbr"}), "error") == []
    # web stores inputs as front.gbr: the original name decides
    c = check_inputs(FRONT, OUTLINE, names={"front": "board-B_Cu.gbr"})
    assert codes(c, "error") == ["front_wrong_layer"]


def test_wrong_files_in_outline_and_drill_slots():
    assert codes(check_inputs(outline=V / "x2-top-F_Cu.gbr"), "error") == ["outline_wrong_layer"]
    assert "drill_wrong_layer" in codes(check_inputs(drill=FRONT), "error")
    assert "front_wrong_layer" in codes(check_inputs(front=DRILL), "error")


def test_layer_from_name():
    assert layer_from_name("proj-F_Cu.gbr") == "top_copper"
    assert layer_from_name("proj-B_Cu.gbr") == "bottom_copper"
    assert layer_from_name("proj-Edge_Cuts.gbr") == "profile"
    assert layer_from_name("proj-F_Mask.gbr") == "mask"
    assert layer_from_name("proj.GTO") == "silk"
    assert layer_from_name("proj-PTH.drl") == "excellon"
    assert layer_from_name("front.gbr") is None


def test_empty_and_unreadable_files(tmp_path):
    assert codes(check_inputs(V / "empty-F_Cu.gbr", OUTLINE), "error") == ["front_empty"]
    junk = tmp_path / "junk.gbr"
    junk.write_text("hello world\n")
    assert codes(check_inputs(junk, OUTLINE), "error") == ["front_unreadable"]
    empty = tmp_path / "e.gbr"
    empty.write_text("")
    assert codes(check_inputs(outline=empty), "error") == ["outline_unreadable"]
    nodrill = tmp_path / "x.drl"
    nodrill.write_text("M48\nMETRIC\nT1C0.8\n%\nM30\n")
    assert codes(check_inputs(FRONT, OUTLINE, nodrill), "error") == ["drill_empty"]


def test_outline_closed_check():
    c = check_inputs(outline=V / "open-Edge_Cuts.gbr")
    assert codes(c, "error") == ["outline_open"]
    assert "X 20 / Y 15" in c.messages.errors[0]["message"]
    assert codes(check_inputs(outline=V / "unordered-Edge_Cuts.gbr"), "error") == []
    r = check_inputs(outline=V / "rounded-Edge_Cuts.gbr")
    assert codes(r, "error") == []
    assert r.board_bbox == pytest.approx((10, 5, 40, 25)) and r.offset == pytest.approx((-10, -5))


def test_drill_with_other_origin_is_an_error():
    c = check_inputs(FRONT, OUTLINE, V / "origin-PTH.drl")
    assert codes(c, "error") == ["drill_outside_board"]
    text = c.messages.errors[0]["message"]
    assert "7 z 7 děr" in text and "posunuté" in text and "pomocný počátek" in text
    assert c.offset == (0.0, 0.0)  # no normalization when there are errors


def test_drill_unit_mismatch_hint():
    c = check_inputs(FRONT, OUTLINE, V / "inch-units.drl")
    assert "drill_outside_board" in codes(c, "error")
    assert any("palce" in m["message"] and "Milimetry" in m["message"] for m in c.messages.errors)


def test_hole_without_copper_is_a_warning_except_npth():
    c = check_inputs(FRONT, OUTLINE, V / "bare-hole-PTH.drl")
    assert codes(c, "error") == []
    w = [m["message"] for m in c.messages.to_list() if m["code"] == "hole_not_on_copper"]
    assert len(w) == 1 and "1 z 8 děr" in w[0] and "X 12 / Y 13,5" in w[0]
    n = check_inputs(FRONT, OUTLINE, V / "mount-NPTH.drl")
    assert "hole_not_on_copper" not in codes(n) and "npth_missing" not in codes(n)


def test_npth_hint_for_pth_only_file():
    # JQ-10: info, not a warning (short text pointing at *-NPTH.drl)
    c = check_inputs(FRONT, OUTLINE, DRILL)
    assert "npth_missing" in codes(c, "info") and "npth_missing" not in codes(c, "warning")
    [m] = [m for m in c.messages.to_list() if m["code"] == "npth_missing"]
    assert "jen PTH" in m["message"] and "*-NPTH.drl" in m["message"] and len(m["message"]) < 160


def test_copper_outside_outline_is_a_warning():
    c = check_inputs(V / "overhang-F_Cu.gbr", OUTLINE)
    assert codes(c, "error") == [] and "copper_outside_board" in codes(c, "warning")


def test_copper_coverage_raster():
    # whole board covered by one region / by nothing; a 2 mm wide stroke across a 20 x 10 box = 10 %
    g = parse_gerber(V / "pour-F_Cu.gbr")
    out = parse_gerber(V / "pour-Edge_Cuts.gbr")
    assert copper_coverage(g, outline_centerline_bbox(out)) == pytest.approx(0.71, abs=0.03)
    assert copper_coverage(parse_gerber(KICAD / "blink-F_Cu.gbr"), (0, 0, 20, 15)) == pytest.approx(0.082, abs=0.01)
    assert copper_coverage(g, None) is None and copper_coverage(g, (0, 0, 0, 5)) is None


def test_missing_copper_pour_is_a_warning():
    # blink fixture: traces and pads only (8 % of the board) -> warning, not an error
    c = check_inputs(KICAD / "blink-F_Cu.gbr", KICAD / "blink-Edge_Cuts.gbr")
    assert "no_copper_pour" in codes(c, "warning") and "no_copper_pour" not in codes(c, "error")
    [m] = [m for m in c.messages.to_list() if m["code"] == "no_copper_pour"]
    assert m["message"].startswith("Měď pokrývá jen 8 % plochy desky") and "zónu GND" in m["message"]
    assert "(B)" in m["message"] and len(m["message"]) < 320
    # the same layout exported from KiCad 10 with a GND zone over the board (71 % copper): no warning
    c = check_inputs(V / "pour-F_Cu.gbr", V / "pour-Edge_Cuts.gbr")
    assert codes(c, "error") == [] and codes(c, "warning") == []
    # without an outline there is no board area to compare with -> no pour check
    assert "no_copper_pour" not in codes(check_inputs(KICAD / "blink-F_Cu.gbr"))


def test_board_size_limits():
    c = check_inputs(outline=V / "big-Edge_Cuts.gbr")
    assert codes(c, "error") == ["board_too_large"]
    assert f"{CARVERA_AIR_TRAVEL_MM[0]:g} × {CARVERA_AIR_TRAVEL_MM[1]:g}" in c.messages.errors[0]["message"]


def test_absurd_coordinates(tmp_path):
    bad = tmp_path / "huge-F_Cu.gbr"
    bad.write_text(FRONT.read_text().replace("%FSLAX46Y46*%", "%FSLAX43Y43*%"))
    assert "front_coords" in codes(check_inputs(bad), "error")


def test_no_outline_uses_copper_corner():
    c = check_inputs(V / "offset/test-F_Cu.gbr", drill=V / "offset/test-PTH.drl")
    assert codes(c, "error") == [] and "outline_missing" in codes(c, "warning")
    assert c.reference == "copper"
    assert c.offset == pytest.approx((37.3 - 2.2, 12.1 - 2.2))


# ---- messages --------------------------------------------------------------------------------

def test_czech_number_format_for_messages():
    assert cz_num(0.8) == "0,8" and cz_num(2) == "2" and cz_num(-2.5) == "\u22122,5"
    assert cz_num(0.004) == "0" and cz_num(-0.001) == "0" and cz_num(1.006) == "1,01"
    assert cz_dia(1.001) == "1,001" and cz_dia(1.0) == "1" and cz_dia(0.1234) == "0,123"
    assert cz_num(37.3, 3, sign=True) == "+37,3" and cz_num(-1, sign=True) == "\u22121"
    assert cz_range(-2.5, 17.5) == "\u22122,5 až 17,5"


def test_legacy_dot_snap_message_merges_with_comma_text():
    out = legacy_messages(["Díry 0.8 mm se vrtají vrtákem 1 mm", "Info: bit 1 (0.8mm) is rounded to 1mm"])
    assert [m["message"] for m in out] == ["Díry 0,8 mm se vrtají vrtákem 1 mm"]


def test_messages_dedupe_keeps_highest_level():
    m = Messages()
    m.info("a", "same text")
    m.warning("b", "same text")
    m.info("c", "same text")
    assert m.to_list() == [{"level": "warning", "code": "b", "message": "same text"}]


def test_pcb2gcode_rounded_lines_merge_with_pcbcam_message():
    m = Messages([{"level": "info", "code": "drill_snap", "message": "Díry 0,9 mm se vrtají vrtákem 1 mm"}])
    m.extend(translate_pcb2gcode_stderr("Info: bit 1 (0.9mm) is rounded to 1mm\n"
                                        "Info: bit 2 (0.95mm) is rounded to 1mm\n"
                                        "Warning: pcb2gcode hasn't been able to fulfill all clearance requirements.\n"))
    assert [x["message"] for x in m.to_list()][:2] == ["Díry 0,9 mm se vrtají vrtákem 1 mm",
                                                        "Díry 0,95 mm se vrtají vrtákem 1 mm"]
    assert len(m) == 3 and m.to_list()[2]["code"] == "pcb2gcode_clearance"


def test_legacy_string_warnings():
    old = ["Díry 0.9 mm se vrtají vrtákem 1 mm", "Díry 0.95 mm se vrtají vrtákem 1 mm",
           "Info: bit 1 (0.9mm) is rounded to 1mm", "Info: bit 2 (0.95mm) is rounded to 1mm",
           "T99 (Drill 1.3 mm) is not in the tool library", "T99 (Drill 1.3 mm) is not in the tool library"]
    out = legacy_messages(old)
    assert [(m["level"], m["message"]) for m in out] == [
        ("info", "Díry 0,9 mm se vrtají vrtákem 1 mm"), ("info", "Díry 0,95 mm se vrtají vrtákem 1 mm"),
        ("warning", "T99 (Drill 1.3 mm) is not in the tool library")]


# ---- G-code bounds ----------------------------------------------------------------------------

def _gcode(tmp_path, body):
    p = tmp_path / "m.nc"
    p.write_text(body)
    return p


def test_gcode_extents_with_arcs(tmp_path):
    p = _gcode(tmp_path, "G90\n( drill.ngc )\nG0 X5 Y5\nG1 Z-1\n( drill.ngc end )\n"
                         "( milldrill.ngc )\nG0 X6 Y7.5\nG2 X6 Y7.5 I-1 J0\n( milldrill.ngc end )\n")
    e = gcode_extents(p)
    assert e["drill.ngc"] == (5, 5, 5, 5)
    assert e["milldrill.ngc"] == pytest.approx((4, 6.5, 6, 8.5))
    assert e["_all"] == pytest.approx((4, 5, 6, 8.5))


def test_gcode_bounds_rules(tmp_path):
    ok = _gcode(tmp_path, "( outline.ngc )\nG0 X-0.4 Y-0.4\nG1 X20.4 Y15.4\n( outline.ngc end )\n"
                          "( drill.ngc )\nG0 X3 Y3\n( drill.ngc end )\n")
    assert check_gcode_bounds(ok, -0.5, outline_present=True).errors == []
    assert [m["code"] for m in check_gcode_bounds(ok, -0.1).errors] == ["gcode_negative"]
    far = _gcode(tmp_path, "G0 X310 Y5\n")
    assert [m["code"] for m in check_gcode_bounds(far, -0.1).errors] == ["gcode_out_of_area"]
    off = _gcode(tmp_path, "( outline.ngc )\nG0 X0 Y0\nG1 X20 Y15\n( outline.ngc end )\n"
                           "( drill.ngc )\nG0 X25 Y3\n( drill.ngc end )\n")
    assert [m["code"] for m in check_gcode_bounds(off, -0.5, outline_present=True).errors] == ["gcode_drill_outside"]


# ---- generate_job integration -----------------------------------------------------------------

def _drill_points(path):
    """XY of every plunge (G1 Z below 0 after a G0 XY) in the drill section of merged.nc."""
    pts, x, y, sec = [], None, None, False
    for line in path.read_text().splitlines():
        if line.strip() == "( drill.ngc )":
            sec = True
        elif line.strip() == "( drill.ngc end )":
            sec = False
        elif sec:
            if m := re.match(r"G0?0\s+X([-\d.]+)\s+Y([-\d.]+)", line):
                x, y = float(m.group(1)), float(m.group(2))
            elif re.match(r"G0?1\s+Z-", line) and x is not None:
                pts.append((round(x, 3), round(y, 3)))
    return pts


@needs_pcb2gcode
def test_offset_board_generates_normalized_and_aligned_gcode(tmp_path):
    ref = generate_job(tmp_path / "ref", front=FRONT, outline=OUTLINE, drill=DRILL, drills_available=[0.8, 1.0])
    off = generate_job(tmp_path / "off", front=V / "offset/test-F_Cu.gbr", outline=V / "offset/test-Edge_Cuts.gbr",
                       drill=V / "offset/test-PTH.drl", drills_available=[0.8, 1.0])
    assert "x-offset=37.3" in off.config_path.read_text() and "y-offset=12.1" in off.config_path.read_text()
    assert "x-offset" not in ref.config_path.read_text()
    assert off.board["offset"] == pytest.approx([37.3, 12.1]) and off.board["size"] == pytest.approx([20, 15])
    assert any(m["code"] == "origin_shifted" and m["level"] == "info" for m in off.messages)
    e_ref, e_off = gcode_extents(ref.gcode_path), gcode_extents(off.gcode_path)
    for sec in ("front.ngc", "outline.ngc", "drill.ngc", "milldrill.ngc"):
        assert e_off[sec] == pytest.approx(e_ref[sec], abs=0.01), sec
    assert e_off["front.ngc"][:2] == pytest.approx((0, 0), abs=0.01)
    assert e_off["outline.ngc"][:2] == pytest.approx((-0.4, -0.4), abs=0.01)  # cutter radius outside the edge
    # drill holes land exactly on the copper pads of the original (unshifted) board
    pads = sorted((round(x, 3), round(y, 3)) for x, y, _ in parse_gerber(FRONT).flashes)
    drilled = sorted(_drill_points(off.gcode_path))
    assert drilled == sorted(_drill_points(ref.gcode_path))
    assert set(drilled) <= set(pads) and len(drilled) == 6  # the 2 mm hole is milled
    mill = e_off["milldrill.ngc"]
    assert ((mill[0] + mill[2]) / 2, (mill[1] + mill[3]) / 2) == pytest.approx((5, 7.5), abs=0.01)


@needs_pcb2gcode
def test_rounded_drill_reported_once(tmp_path):
    res = generate_job(tmp_path, front=FRONT, outline=OUTLINE, drill=DRILL, drills_available=[1.0],
                       drill_tolerance=0.2)
    texts = [m["message"] for m in res.messages]
    assert texts.count("Díry 0,8 mm se vrtají vrtákem 1 mm") == 1
    assert not [t for t in texts if t.startswith("Info:") or "is rounded" in t]
    assert len(texts) == len(set(texts)) and res.warnings == texts
    levels = [m["level"] for m in res.messages]
    assert levels == sorted(levels, key=["error", "warning", "info"].index)


@needs_pcb2gcode
def test_wrong_layer_blocks_generation(tmp_path):
    with pytest.raises(ValidationError) as e:
        generate_job(tmp_path, front=V / "x2-bottom.gbr", outline=OUTLINE, drill=DRILL)
    assert e.value.messages[0]["level"] == "error" and "B.Cu" in str(e.value)
    assert not (tmp_path / "merged.nc").exists()


@needs_pcb2gcode
def test_unsafe_gcode_is_removed(tmp_path, monkeypatch):
    import pcbcam.job as job
    monkeypatch.setattr(job, "check_gcode_bounds", lambda *a, **k: Messages(
        [{"level": "error", "code": "gcode_negative", "message": "neg"}]))
    with pytest.raises(ValidationError) as e:
        generate_job(tmp_path, front=FRONT, outline=OUTLINE, drill=DRILL, drills_available=[0.8, 1.0])
    assert [m["code"] for m in e.value.messages if m["level"] == "error"] == ["gcode_negative"]
    assert not (tmp_path / "merged.nc").exists()


def test_zero_start_is_rejected():
    from pcbcam.settings import validate_setting
    with pytest.raises(ValueError, match="zero-start"):
        validate_setting("zero-start", 1)
    assert math.isclose(validate_setting("x-offset", "2.5"), 2.5)


def _rect_outline(path, w, h):
    """Synthetic Edge.Cuts: a w x h mm rectangle from 0,0."""
    path.write_text("G04 Synthetic rectangle outline*\n%FSLAX46Y46*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.100000*%\nD10*\n"
                    f"X0Y0D02*\nX{w * 10**6:.0f}Y0D01*\nX{w * 10**6:.0f}Y{h * 10**6:.0f}D01*\n"
                    f"X0Y{h * 10**6:.0f}D01*\nX0Y0D01*\nM02*\n")
    return path


def test_portrait_board_fits_rotated_is_a_hint(tmp_path):
    # ER-07: 200 x 280 mm does not fit 302 x 212 as is, but fits rotated by 90 degrees
    c = check_inputs(outline=_rect_outline(tmp_path / "portrait-Edge_Cuts.gbr", 200, 280))
    assert codes(c, "error") == []
    assert "board_needs_rotation" in codes(c, "warning")
    msg = next(m["message"] for m in c.messages.to_list() if m["code"] == "board_needs_rotation")
    assert "200 × 280" in msg and "otočená o 90°" in msg and "v kroku 3 (Rozmístění) ji otoč o 90°" in msg
    # N-06: no CLI syntax in the UI message
    assert "rot" not in msg and "--boards" not in msg and "placement" not in msg
    assert c.board_size == pytest.approx((200, 280)) and c.offset == (0.0, 0.0)
    # landscape orientation of the same board: fits, no hint
    c = check_inputs(outline=_rect_outline(tmp_path / "landscape-Edge_Cuts.gbr", 280, 200))
    assert codes(c, "error") == [] and "board_needs_rotation" not in codes(c, "warning")


def test_board_too_large_in_any_orientation(tmp_path):
    c = check_inputs(outline=_rect_outline(tmp_path / "huge-Edge_Cuts.gbr", 250, 250))
    assert codes(c, "error") == ["board_too_large"] and "board_needs_rotation" not in codes(c, "warning")
    assert "ani otočená o 90°" in c.messages.errors[0]["message"]


SAMPLE = DATA.parent.parent / "carvera_web" / "sample" / "blink"  # the hub's sample board (KiCad project)


def _sample_inputs(d, tmp_path):
    from pcbcam.excellon import merge_drill_files
    drill = tmp_path / ("%s-merged.drl" % d.parent.name)
    merge_drill_files([d / "blink-PTH.drl", d / "blink-NPTH.drl"], drill)
    return d / "blink-F_Cu.gbr", d / "blink-Edge_Cuts.gbr", drill


def test_hub_sample_board_is_clean(tmp_path):
    # carvera_web/sample/blink: GND pour, DRC clean -> no error, no warning (no_copper_pour,
    # copper_outside_board, hole_not_on_copper ...), only infos
    front, outline, drill = _sample_inputs(SAMPLE, tmp_path)
    c = check_inputs(front, outline, drill)
    assert codes(c, "error") == [] and codes(c, "warning") == [], c.messages.to_list()
    assert "board_size" in codes(c, "info")
    assert copper_coverage(parse_gerber(front), outline_centerline_bbox(parse_gerber(outline))) > 0.5


@needs_pcb2gcode
def test_hub_sample_board_isolation_is_shorter_than_without_pour(tmp_path):
    from pcbcam.preview import gcode_stats

    def vbit_cut(d):
        front, outline, drill = _sample_inputs(d, tmp_path)
        r = generate_job(tmp_path / d.parent.name, front=front, outline=outline, drill=drill)
        [out] = r.outputs
        assert out["file"] == "merged.nc"
        [t] = [t for t in gcode_stats(out["path"])["tools"] if t["name"].startswith("V-bit")]
        return t["cut_length_mm"]

    # same pads and traces, the importer fixture has no pour: ~1950 mm vs ~680 mm of V-bit path
    assert vbit_cut(SAMPLE) < 0.5 * vbit_cut(KICAD)
