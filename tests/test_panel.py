"""Panel of several boards in one job: G-code transforms, layout checks, auto arrange, generation."""

import shutil

import pytest
from conftest import DATA

from pcbcam import ValidationError, auto_arrange, check_layout, generate_job
from pcbcam.panel import (
    Affine,
    combine_ngc,
    mirror_transform,
    placed_bbox,
    placement_transform,
    split_ngc,
    transform_lines,
)
from pcbcam.validate import gcode_extents

real = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")

FRONT = DATA / "test-F_Cu.gbr"
OUTLINE = DATA / "test-Edge_Cuts.gbr"
DRILL = DATA / "test-PTH.drl"
NPTH = DATA / "panel" / "test-NPTH.drl"


def words(line):
    out = {}
    for tok in line.split("(")[0].split():
        out[tok[0]] = tok[1:]
    return out


def arc_end_and_center(line, start):
    w = words(line)
    return (float(w["X"]), float(w["Y"])), (start[0] + float(w["I"]), start[1] + float(w["J"])), w["G"]


# ---- transforms ------------------------------------------------------------------------------

@pytest.mark.parametrize("rot,expected", [
    (0, (13.0, 8.0)), (90, (10.0 + 15 - 3, 5.0 + 3)), (180, (10.0 + 20 - 3, 5.0 + 15 - 3)),
    (270, (10.0 + 3, 5.0 + 20 - 3)),
])
def test_placement_transform_rotations(rot, expected):
    t = placement_transform(20, 15, {"x": 10, "y": 5, "rot": rot})
    assert t.point(3, 3) == pytest.approx(expected)
    # the board rectangle lands exactly on its placed bbox
    pts = [t.point(x, y) for x, y in ((0, 0), (20, 0), (0, 15), (20, 15))]
    bb = placed_bbox(20, 15, {"x": 10, "y": 5, "rot": rot})
    assert (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)) \
        == pytest.approx(bb)


def test_transform_translation_keeps_z_feed_comments():
    lines = ["G01 X1.00000 Y2.00000 Z-0.1 F600 ( cut )", "G01 Z1.5", "G00 X3 Y4"]
    out, pos = transform_lines(lines, Affine(tx=10, ty=20))
    assert out[0] == "G01 X11.00000 Y22.00000 Z-0.1 F600 ( cut )"
    assert out[1] == "G01 Z1.5"
    assert words(out[2])["X"] == "13.00000" and words(out[2])["Y"] == "24.00000"
    assert pos == (3.0, 4.0)


def test_transform_single_axis_word_gets_both():
    out, _ = transform_lines(["G00 X1 Y2", "G01 X5"], placement_transform(20, 15, {"x": 0, "y": 0, "rot": 90}))
    w = words(out[1])
    assert (float(w["X"]), float(w["Y"])) == pytest.approx((15 - 2, 5))


@pytest.mark.parametrize("rot", [90, 180, 270])
def test_arc_rotation_keeps_direction_and_center(rot):
    # G2 (clockwise) quarter arc from (2,1) around (1,1) to (1,0)
    t = placement_transform(20, 15, {"x": 0, "y": 0, "rot": rot})
    out, _ = transform_lines(["G00 X2 Y1", "G2 X1 Y0 Z-1 I-1 J0"], t)
    start = (float(words(out[0])["X"]), float(words(out[0])["Y"]))
    end, center, g = arc_end_and_center(out[1], start)
    assert g == "2"
    assert end == pytest.approx(t.point(1, 0))
    assert center == pytest.approx(t.point(1, 1))
    assert "Z-1" in out[1]
    # still clockwise: cross product of (start-center) x (end-center) negative
    cross = (start[0] - center[0]) * (end[1] - center[1]) - (start[1] - center[1]) * (end[0] - center[0])
    assert cross < 0


def test_mirror_swaps_arc_direction():
    t = mirror_transform({"w": 40, "h": 30}, "x")
    out, _ = transform_lines(["G00 X2 Y1", "G02 X1 Y0 I-1 J0"], t)
    start = (float(words(out[0])["X"]), float(words(out[0])["Y"]))
    assert start == pytest.approx((38, 1))
    end, center, g = arc_end_and_center(out[1], start)
    assert g == "3" and end == pytest.approx((39, 0)) and center == pytest.approx((39, 1))
    ty = mirror_transform({"w": 40, "h": 30}, "y")
    assert ty.point(2, 1) == pytest.approx((2, 29))
    assert ty.mirrors and not placement_transform(5, 5, {"rot": 90}).mirrors


NGC = """( pcb2gcode )
G94
G90
G00 S13000 ( RPM )

G00 Z30.00000 (Retract)
T1
M5
G04 P1.00000
(MSG, Change tool bit to drill size 0.8mm)
M6
M0
M3
G0 Z1.50000
G04 P1.00000

G1 F100.00000
G0 X3.00000 Y3.00000
G1 Z-2.00000
G1 Z1.50000

G00 Z30.00000 (Retract)
T2
M5
G04 P1.00000
(MSG, Change tool bit to drill size 1mm)
M6
M0
M3
G0 Z1.50000
G0 X5.00000 Y5.00000
G1 Z-2.00000
G1 Z1.50000

G00 Z30.000000 ( All done -- retract )
M5
G04 P1.000000
M9
M2
"""


def test_split_and_combine_groups_tools():
    f = split_ngc(NGC)
    assert [b.diameter for b in f.blocks] == [0.8, 1.0]
    assert f.trailer[0].startswith("G00 Z30.000000")
    assert any("X3.00000" in ln for ln in f.blocks[0].body)
    text = combine_ngc([("A", NGC, Affine()), ("B", NGC, Affine(tx=30))], zsafe=1.5)
    lines = text.splitlines()
    assert sum(1 for ln in lines if ln.strip().startswith("M6")) == 2  # one change per tool, not per board
    assert sum(1 for ln in lines if ln.startswith("(MSG")) == 2
    i08 = next(i for i, ln in enumerate(lines) if "drill size 0.8mm" in ln)
    i10 = next(i for i, ln in enumerate(lines) if "drill size 1mm" in ln)
    block08 = "\n".join(lines[i08:i10])
    assert "X3.00000 Y3.00000" in block08 and "X33.00000 Y3.00000" in block08
    assert "G00 Z1.50000 ( retract - next board )" in block08
    assert lines[-1] == "M2"


def test_combine_board_names_are_ascii_comments():
    text = combine_ngc([("Řídicí deska č.1", NGC, Affine()), ("Deska (řízení); B|2", NGC, Affine(tx=30))],
                       zsafe=1.5, label="F ")
    text.encode("ascii")
    assert "( F board: Ridici deska c.1 )" in text
    assert "( F board: Deska  rizeni   B 2 )" in text


# ---- layout ------------------------------------------------------------------------------------

def B(i, x, y, rot=0, w=20, h=15):
    return {"id": i, "name": i, "size": {"w": w, "h": h}, "placement": {"x": x, "y": y, "rot": rot}}


def codes(msgs, level=None):
    return [m["code"] for m in msgs if level is None or m["level"] == level]


def test_layout_ok_and_overlap():
    assert check_layout([B("a", 0, 0), B("b", 25, 0, 90)], {"w": 60, "h": 40}) == []
    msgs = check_layout([B("a", 0, 0), B("b", 10, 5)], {"w": 60, "h": 40})
    assert codes(msgs, "error") == ["boards_overlap"]
    # rotated board: 15 wide after rotation, touching gap 1 mm -> warning only
    msgs = check_layout([B("a", 0, 0), B("b", 21, 0, 270)], {"w": 60, "h": 40})
    assert codes(msgs, "error") == [] and codes(msgs, "warning") == ["boards_too_close"]


def test_layout_outside_stock_machine_and_cutter_spacing():
    msgs = check_layout([B("a", 50, 0)], {"w": 60, "h": 40})
    assert "board_outside_stock" in codes(msgs, "error")
    text = next(m["message"] for m in msgs if m["code"] == "board_outside_stock")
    assert "(X 50 až 70, Y 0 až 15 mm, polotovar 60 × 40 mm)" in text and ".." not in text
    msgs = check_layout([B("a", 0, 0), B("b", 21.5, 0)], None, spacing=2.0)
    assert "jen 1,5 mm (doporučeno aspoň 2 mm)" in msgs[0]["message"]
    msgs = check_layout([B("a", 290, 0)], None)
    assert "board_outside_machine" in codes(msgs, "error")
    msgs = check_layout([B("a", -1, 0)], None)
    assert "board_negative" in codes(msgs, "error")
    # 2.0 mm gap is fine with spacing 2, but not for a 1.2 mm outline cutter (2 x 1.2 + 0.2)
    assert check_layout([B("a", 0, 0), B("b", 22, 0)], None, spacing=2.0) == []
    msgs = check_layout([B("a", 0, 0), B("b", 22, 0)], None, spacing=2.0, cutter_diameter=1.2)
    assert codes(msgs) == ["boards_too_close"]
    assert codes(check_layout([B("a", 0, 0, rot=45)], None), "error") == ["layout_invalid"]


def test_auto_arrange_fits_without_overlap():
    sizes = [{"id": f"b{i}", "w": 20, "h": 15} for i in range(6)] + [{"id": "big", "w": 40, "h": 30}]
    res = auto_arrange(sizes, {"w": 100, "h": 80}, spacing=3)
    assert res["fits"] is True and set(res["placements"]) == {s["id"] for s in sizes}
    boards = [B(s["id"], **res["placements"][s["id"]], w=s["w"], h=s["h"]) for s in sizes]
    assert codes(check_layout(boards, {"w": 100, "h": 80}, spacing=3), "error") == []
    assert codes(check_layout(boards, {"w": 100, "h": 80}, spacing=3), "warning") == []


def test_auto_arrange_rotates_and_reports_no_fit():
    # a tall board fits a flat stock only rotated
    res = auto_arrange([{"id": "t", "w": 10, "h": 50}], {"w": 60, "h": 20})
    assert res["fits"] and res["placements"]["t"]["rot"] == 90
    res = auto_arrange([{"id": "t", "w": 10, "h": 50}], {"w": 60, "h": 20}, allow_rotate=False)
    assert res["fits"] is False
    res = auto_arrange([{"id": str(i), "w": 50, "h": 50} for i in range(5)], {"w": 100, "h": 100})
    assert res["fits"] is False
    # no stock: machine area
    assert auto_arrange([{"id": "a", "w": 20, "h": 15}], None)["placements"]["a"] == {"x": 0.0, "y": 0.0, "rot": 0}


# ---- generation (real pcb2gcode) ---------------------------------------------------------------

def board(i, x, y, rot=0, drills=(DRILL,)):
    return {"id": i, "name": f"deska-{i}", "front": str(FRONT), "outline": str(OUTLINE),
            "drills": [str(d) for d in drills], "placement": {"x": x, "y": y, "rot": rot}}


def tool_changes(path):
    return [ln.split()[1] for ln in path.read_text().splitlines() if ln.startswith("M6")]


@real
def test_panel_two_boards_one_rotated(tmp_path):
    single = generate_job(tmp_path / "single", front=FRONT, outline=OUTLINE, drill=DRILL)
    res = generate_job(tmp_path / "panel", boards=[board("a", 0, 0), board("b", 25, 3, 90)],
                       stock={"w": 60, "h": 40})
    d = res.to_dict()
    assert res.gcode_path.name == "merged.nc" and res.layout_ok
    assert [o["file"] for o in d["outputs"]] == ["merged.nc"] and d["outputs"][0]["side"] is None
    # same tool changes as a single board, in the same order
    assert tool_changes(res.gcode_path) == tool_changes(single.gcode_path)
    assert d["boards"][1]["bbox_on_stock"] == {"min_x": 25.0, "min_y": 3.0, "max_x": 40.0, "max_y": 23.0}
    ext = gcode_extents(res.gcode_path)
    assert ext["outline.ngc"] == pytest.approx((-0.4, -0.4, 40.4, 23.4), abs=1e-3)
    assert ext["front.ngc"] == pytest.approx((0, 0, 40, 23), abs=1e-3)
    # every hole of board b at its rotated position: (x, y) -> (25 + 15 - y, 3 + x)
    text = res.gcode_path.read_text()
    for x, y in ((3, 3), (10, 7), (5, 12), (15, 12), (15, 5), (17, 5)):
        assert f"X{25 + 15 - y:.5f} Y{3 + x:.5f}" in text
        assert f"X{x:.5f} Y{y:.5f}" in text  # board a unchanged
    # milled 2 mm hole (path radius 0.6): a at (5, 7.5), b at the rotated position (32.5, 8)
    assert ext["milldrill.ngc"] == pytest.approx((4.4, 6.9, 33.1, 8.6), abs=1e-3)
    assert not [m for m in d["messages"] if m["level"] == "error"]
    assert any(m["code"] == "origin_stock" for m in d["messages"])
    # same input files = copies of one design: checked once (messages of the first board only)
    assert any(m["message"].startswith("Deska deska-a: ") for m in d["messages"])
    assert not any(m["message"].startswith("Deska deska-b: ") for m in d["messages"])


@real
def test_panel_czech_board_name_gives_ascii_gcode(tmp_path):
    a = dict(board("a", 0, 0), name="Řídicí deska č.1")
    res = generate_job(tmp_path / "panel", boards=[a, board("b", 25, 3)], stock={"w": 60, "h": 40})
    data = res.gcode_path.read_bytes()
    text = data.decode("ascii")
    assert "board: Ridici deska c.1 )" in text


@real
def test_panel_layout_error_raises(tmp_path):
    with pytest.raises(ValidationError) as e:
        generate_job(tmp_path / "j", boards=[board("a", 0, 0), board("b", 10, 0)], stock={"w": 60, "h": 40})
    assert "boards_overlap" in [m["code"] for m in e.value.messages]
    assert not (tmp_path / "j" / "merged.nc").exists()
    with pytest.raises(ValidationError) as e:
        generate_job(tmp_path / "k", boards=[board("a", 0, 0), board("b", 30, 30)], stock={"w": 60, "h": 40})
    assert "board_outside_stock" in [m["code"] for m in e.value.messages]


@real
def test_single_board_placement_on_stock(tmp_path):
    res = generate_job(tmp_path / "j", boards=[board("a", 7, 4)], stock={"w": 40, "h": 30})
    assert res.gcode_path.name == "merged.nc"
    ext = gcode_extents(res.gcode_path)
    assert ext["outline.ngc"] == pytest.approx((6.6, 3.6, 27.4, 19.4), abs=1e-3)
    assert res.board["offset"] == [7.0, 4.0]
    assert res.boards[0]["bbox_on_stock"]["min_x"] == 7.0
    assert res.outputs[0]["file"] == "merged.nc"


@real
def test_multiple_drill_files_merged(tmp_path):
    res = generate_job(tmp_path / "j", front=FRONT, outline=OUTLINE, drill=[DRILL, NPTH])
    text = res.gcode_path.read_text()
    assert "npth_missing" not in [m["code"] for m in res.messages]
    # NPTH 2 mm holes are milled like the PTH 2 mm hole
    ext = gcode_extents(res.gcode_path)
    assert ext["milldrill.ngc"] == pytest.approx((1.4, 1.4, 18.6, 13.6), abs=1e-3)
    assert (tmp_path / "j" / "drills-merged.drl").exists()
    assert len([ln for ln in text.splitlines() if ln.startswith("M6")]) == 4
    # and per board in a panel
    res2 = generate_job(tmp_path / "p", boards=[board("a", 0, 0, drills=(DRILL, NPTH)),
                                                 board("b", 25, 0, drills=(DRILL, NPTH))])
    ext2 = gcode_extents(res2.gcode_path)
    assert ext2["milldrill.ngc"] == pytest.approx((1.4, 1.4, 25 + 18.6, 13.6), abs=1e-3)


@real
def test_panel_rerun_cleans_board_dirs(tmp_path):
    job = tmp_path / "j"
    generate_job(job, boards=[board("a", 0, 0), board("b", 25, 0)])
    assert (job / "_pcbcam_boards").is_dir()
    generate_job(job, front=FRONT, outline=OUTLINE, drill=DRILL)
    assert not (job / "_pcbcam_boards").exists()
    assert (job / "merged.nc").exists()


def test_board_back_without_double_sided_rejected(tmp_path):
    from pcbcam import PcbCamError

    b = board("a", 0, 0)
    b["back"] = str(FRONT)
    with pytest.raises(PcbCamError):
        generate_job(tmp_path / "j", boards=[b])
    with pytest.raises(ValueError):
        generate_job(tmp_path / "j", boards=[board("a", 0, 0), board("a", 30, 0)])


@real
def test_copies_reuse_one_pcb2gcode_run(tmp_path, monkeypatch):
    """Three copies of one design: pcb2gcode runs once, the copies get the same tool blocks at their
    own placement and the program has as many tool changes as one board."""
    from pcbcam import job as job_mod

    calls = []
    orig = job_mod._run_pcb2gcode

    def counting(cmd, cwd, timeout, record_manifest=None):
        calls.append(cwd)
        return orig(cmd, cwd, timeout, record_manifest=record_manifest)

    monkeypatch.setattr(job_mod, "_run_pcb2gcode", counting)
    single = generate_job(tmp_path / "single", front=FRONT, outline=OUTLINE, drill=DRILL)
    calls.clear()
    res = generate_job(tmp_path / "copies", boards=[board("a", 0, 0), board("b", 25, 0), board("c", 0, 20, 90)],
                       stock={"w": 60, "h": 45})
    assert len(calls) == 1
    assert not (tmp_path / "copies" / "_pcbcam_boards" / "b2").exists()
    assert tool_changes(res.gcode_path) == tool_changes(single.gcode_path)
    text = res.gcode_path.read_text()
    for x, y in ((3, 3), (10, 7), (5, 12), (15, 12), (15, 5), (17, 5)):
        assert f"X{x:.5f} Y{y:.5f}" in text  # a
        assert f"X{25 + x:.5f} Y{y:.5f}" in text  # b: shifted
        assert f"X{15 - y:.5f} Y{20 + x:.5f}" in text  # c: rotated by 90 degrees
    ext = gcode_extents(res.gcode_path)
    assert ext["front.ngc"] == pytest.approx((0, 0, 45, 40), abs=1e-3)
    assert [b["id"] for b in res.boards] == ["a", "b", "c"]
    assert res.boards[2]["size"] == {"w": 20.0, "h": 15.0}
    assert sum(text.count(f"board: deska-{i} ") for i in "abc") >= 3
    # each design's messages only once
    msgs = [m["message"] for m in res.messages]
    assert len(msgs) == len(set(msgs))


# regression: user's job (hub 88x82 + 3x relay 49x31 on 160x100, spacing 2) - the old shelf packing
# put the 3rd relay above the stock although it fits right of the hub
USER_SIZES = [{"id": "b1", "w": 49.0, "h": 31.0}, {"id": "b2", "w": 88.0, "h": 82.0},
              {"id": "b3", "w": 49.0, "h": 31.0}, {"id": "b4", "w": 49.0, "h": 31.0}]


@pytest.mark.parametrize("n_relays", [1, 2, 3])
def test_auto_arrange_user_job_fits_inside_stock(n_relays):
    sizes = [s for s in USER_SIZES if s["id"] == "b2"] + [s for s in USER_SIZES if s["id"] != "b2"][:n_relays]
    stock = {"w": 160, "h": 100}
    res = auto_arrange(sizes, stock, spacing=2.0)
    assert res["fits"] is True and res["overflow"] == []
    boards = [B(s["id"], **res["placements"][s["id"]], w=s["w"], h=s["h"]) for s in sizes]
    assert codes(check_layout(boards, stock, spacing=2.0)) == []


def test_auto_arrange_tight_and_overflow():
    # exactly fits: 4 x 50x50 with spacing 0 on 100x100; with spacing 2 only 1 per row -> overflow
    sq = [{"id": str(i), "w": 50, "h": 50} for i in range(4)]
    assert auto_arrange(sq, {"w": 100, "h": 100}, spacing=0)["fits"] is True
    res = auto_arrange(sq, {"w": 100, "h": 100}, spacing=2)
    assert res["fits"] is False and len(res["overflow"]) == 3
    # boards that do not fit lie right of the stock (visibly outside), the rest inside without overlap
    for bid in res["overflow"]:
        assert res["placements"][bid]["x"] >= 100
    inside = [B(s["id"], **res["placements"][s["id"]], w=50, h=50) for s in sq if s["id"] not in res["overflow"]]
    assert codes(check_layout(inside, {"w": 100, "h": 100}, spacing=2)) == []
    # mixed sizes that need rotation of some boards and filling gaps
    mix = [{"id": "a", "w": 70, "h": 60}, {"id": "b", "w": 60, "h": 25}, {"id": "c", "w": 25, "h": 60},
           {"id": "d", "w": 20, "h": 20}]
    res = auto_arrange(mix, {"w": 100, "h": 90}, spacing=2)
    assert res["fits"] is True
    boards = [B(s["id"], **res["placements"][s["id"]], w=s["w"], h=s["h"]) for s in mix]
    assert codes(check_layout(boards, {"w": 100, "h": 90}, spacing=2)) == []


# ---- ER-07: a board that fits the work area only rotated by 90 degrees ------------------------

def _portrait_outline(tmp_path, w=200, h=280):
    p = tmp_path / "portrait-Edge_Cuts.gbr"
    p.write_text("G04 Synthetic rectangle outline*\n%FSLAX46Y46*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.100000*%\nD10*\n"
                 f"X0Y0D02*\nX{w * 10**6:.0f}Y0D01*\nX{w * 10**6:.0f}Y{h * 10**6:.0f}D01*\n"
                 f"X0Y{h * 10**6:.0f}D01*\nX0Y0D01*\nM02*\n")
    return p


def test_portrait_board_single_path_explains_rotation(tmp_path):
    # the single-board flow never rotates: still an error, but it says how to place the board rotated
    outline = _portrait_outline(tmp_path)
    for kw in ({"outline": outline}, {"boards": [{"id": "p", "outline": str(outline)}]}):
        with pytest.raises(ValidationError) as e:
            generate_job(tmp_path / "j", **kw)
        errs = [m for m in e.value.messages if m["level"] == "error"]
        assert [m["code"] for m in errs] == ["board_too_large"]
        msg = errs[0]["message"]
        assert "otočená o 90°" in msg and "v kroku 3 (Rozmístění) ji otoč o 90°" in msg
        assert "--boards" not in msg and "placement" not in msg and "rot 90" not in msg  # N-06
        assert not any(m["code"] == "board_needs_rotation" for m in e.value.messages)


def test_portrait_board_cli_adds_boards_hint(tmp_path, capsys):
    # N-06: the CLI hint (--boards … rot 90) is printed by the CLI only, not part of the message
    from pcbcam.__main__ import main as cli_main
    assert cli_main(["--job-dir", str(tmp_path / "j"), "--outline", str(_portrait_outline(tmp_path))]) == 1
    err = capsys.readouterr().err
    line = next(x for x in err.splitlines() if "jen otočená o 90°" in x)
    assert line.startswith("error: ") and "v kroku 3" not in line and "Rozmístění" not in line
    assert 'jen otočená o 90° – otoč ji v --boards: "placement": {"x": 0, "y": 0, "rot": 90}.' in line


def test_portrait_board_unrotated_in_panel_is_rejected_with_hint(tmp_path):
    outline = _portrait_outline(tmp_path)
    with pytest.raises(ValidationError) as e:
        generate_job(tmp_path / "j", boards=[{"id": "p", "name": "p", "outline": str(outline)},
                                             board("a", 210, 0)])
    msgs = e.value.messages
    assert "board_outside_machine" in [m["code"] for m in msgs if m["level"] == "error"]
    assert "board_too_large" not in [m["code"] for m in msgs]
    assert [m["code"] for m in msgs if m["code"] == "board_needs_rotation"] == ["board_needs_rotation"]


@real
def test_portrait_board_rotated_in_layout_generates(tmp_path):
    # ER-07: 200 x 280 mm placed with rot 90 = 280 x 200 mm, inside 302 x 212 mm
    outline = _portrait_outline(tmp_path)
    res = generate_job(tmp_path / "j", boards=[{"id": "p", "name": "p", "outline": str(outline),
                                                "placement": {"x": 5, "y": 5, "rot": 90}}])
    d = res.to_dict()
    assert res.layout_ok and not [m for m in d["messages"] if m["level"] == "error"]
    assert not any(m["code"] in ("board_too_large", "board_needs_rotation") for m in d["messages"])
    assert d["boards"][0]["bbox_on_stock"] == {"min_x": 5.0, "min_y": 5.0, "max_x": 285.0, "max_y": 205.0}
    ext = gcode_extents(res.gcode_path)["outline.ngc"]
    assert ext[2] <= 302 and ext[3] <= 212 and ext[2] - ext[0] > ext[3] - ext[1]
