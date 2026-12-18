"""Header, M118 and tool numbering on synthetic pcb2gcode output (pcb2gcode is not run)."""

import re

from pcbcam import ToolLibrary
from pcbcam.gcode import (
    AUTO_EXT_OUT,
    SINGLE_SIDED_ORDER,
    ToolInfo,
    merge_gcode,
    m118_text,
    m118_text_is_safe,
)
from pcbcam.gcode import AUTO_EXT_OUT_OFF
from pcbcam.job import _make_params, _make_resolver
from pcbcam.settings import ToolSelection, build_config


def tool_block(pcb_tool, msg):
    return (f"G00 Z30.00000 (Retract to tool change height)\nT{pcb_tool}\nM5      (Spindle stop.)\n"
            f"G04 P1.00000\n(MSG, {msg})\nM6      (Tool change.)\nM0      (Temporary machine stop.)\n"
            "M3 ( Spindle on clockwise. )\nG04 P1.00000\nG04 P0 ( dwell )\nG00 Z1.50000\n")


HEAD = "( pcb2gcode 3.0.4 )\nG94 ( mm/min )\nG21\nG90\nG00 S13000 ( RPM spindle speed. )\nG01 F600.00000\n"
TAIL = "G00 Z30.000000 ( All done -- retract )\nM5\nM9      (Coolant off.)\nM2      (Program end.)\n"

FILES = {
    # real pcb2gcode drill output (nog81=1): G1 F / G0 XY / G1 Z<zdrill> / G1 Z<zsafe>
    "drill.ngc": HEAD + tool_block(1, "Change tool bit to drill size 0.8mm")
                 + "G1 F100.00000\nG0 X1.00000 Y1.00000\nG1 Z-2.00000\nG1 Z1.50000\n"
                 + "G0 X2.00000 Y2.00000\nG1 Z-2.00000\nG1 Z1.50000\n"
                 + tool_block(2, "Change tool bit to drill size 1mm")
                 + "G1 F100.00000\nG0 X3.00000 Y3.00000\nG1 Z-2.00000\nG1 Z1.50000\n" + TAIL,
    "front.ngc": HEAD + tool_block(1, "Change tool bit to mill diameter 0.20000mm")
                 + "G01 Z-0.10000\nG01 X5 Y5\n" + TAIL,
    "milldrill.ngc": HEAD + tool_block(3, "Change tool bit to drill size 0.80000mm")
                     + "G2 X5.6 Y7.5 I-0.6 J0\n" + TAIL,
    "outline.ngc": HEAD + tool_block(1, "Change tool bit to cutter diameter 0.80000mm")
                   + "G01 Z-1.70000\nG01 X20 Y0\n" + TAIL,
}


def write_files(tmp_path, names=FILES):
    for name in names:
        (tmp_path / name).write_text(FILES[name])


def resolver(lib=None, tools=None):
    lib = lib or ToolLibrary.default()
    return _make_resolver(ToolSelection.coerce(tools).resolve(lib), lib)


def merge(tmp_path, lib=None, tools=None, **kw):
    out = tmp_path / "merged.nc"
    lib = lib or ToolLibrary.default()
    roles = ToolSelection.coerce(tools).resolve(lib)
    kw.setdefault("params", _make_params(build_config(roles).values))
    kw.setdefault("drill_z", -2)
    overrides = {"front.ngc": roles["isolation"].type}
    res = merge_gcode(tmp_path, SINGLE_SIDED_ORDER, out, resolver=_make_resolver(roles, lib),
                      category_overrides=overrides, **kw)
    return out.read_text(encoding="utf-8"), res


def test_numbering_header_and_m118(tmp_path):
    write_files(tmp_path)
    text, res = merge(tmp_path, auto_ext_out=False)
    lines = text.splitlines()

    # numbering: V-bit 1, outline cutter 2, drills 3, 4; milldrill shares T2 with the outline
    tools = {t["number"]: t for t in res.tools.to_list()}
    assert {n: (t["category"], t["diameter"], t["name"]) for n, t in tools.items()} == {
        1: ("vbit", 0.2, "V-bit 0.2 mm"),
        2: ("endmill", 0.8, "End mill 0.8 mm"),
        3: ("drill", 0.8, "Drill 0.8 mm"),
        4: ("drill", 1.0, "Drill 1.0 mm"),
    }
    assert tools[2]["operations"] == ["Milled holes", "Outline"]

    # the header comes before any G-code line
    first_code = next(i for i, l in enumerate(lines) if l and not l.startswith("("))
    assert lines[first_code] == "G17"
    header = lines[:first_code]
    assert "(@FC|TOOL|number=1|name=V-bit 0.2 mm|type=VBit|diameter=0.2)" in header
    assert "(@FC|TOOL|number=2|name=End mill 0.8 mm|type=Endmill|diameter=0.8)" in header
    assert "(@FC|TOOL|number=4|name=Drill 1.0 mm|type=Drill|diameter=1)" in header
    assert "( T3: Drill 0.8 mm - drill 0.8mm )" in header

    # tool changes in program order; milldrill -> outline does not change the tool again
    changes = [l for l in lines if l.startswith(("M6", "M118"))]
    assert changes == [
        "M118 Change tool T3: Drill 0.8 mm, dia 0.8 mm", "M6 T3",
        "M118 Change tool T4: Drill 1.0 mm, dia 1 mm", "M6 T4",
        "M118 Change tool T1: V-bit 0.2 mm, dia 0.2 mm", "M6 T1",
        "M118 Change tool T2: End mill 0.8 mm, dia 0.8 mm", "M6 T2",
    ]
    # pcb2gcode artefacts are gone, spindle speed moved onto M3
    for bad in (r"^T\d+$", r"^M0\b", r"^M2\b", r"^M9\b", r"^G04 P0\b", r"^\(MSG"):
        assert not any(re.match(bad, l) for l in lines), bad
    assert lines.count("M3 S13000") == 5  # spindle restarts after every pcb2gcode tool block
    assert lines[-2:] == ["M5", "G28"]
    assert AUTO_EXT_OUT not in text and "M332.3" not in text


def test_sections_line_numbers(tmp_path):
    write_files(tmp_path)
    text, res = merge(tmp_path)
    lines = text.splitlines()
    assert [s.file for s in res.sections] == ["drill.ngc", "front.ngc", "milldrill.ngc", "outline.ngc"]
    for s in res.sections:
        assert lines[s.start_line - 1] == f"( {s.file} )"
        assert lines[s.end_line - 1] == f"( {s.file} end )"
    assert res.sections[0].tool_numbers == [3, 4]
    assert res.sections[3].tool_numbers == [2]


def test_without_m118_and_with_auto_ext_out(tmp_path):
    write_files(tmp_path)
    text, _ = merge(tmp_path, m118=False, auto_ext_out=True)
    lines = text.splitlines()
    assert not any(l.startswith("M118") for l in lines)
    g54 = lines.index("G54")
    assert lines[g54 + 1] == AUTO_EXT_OUT
    assert lines.index(AUTO_EXT_OUT) < next(i for i, l in enumerate(lines) if l.startswith("M6"))


def test_motion_identical_with_and_without_additions(tmp_path):
    write_files(tmp_path)
    with_add, _ = merge(tmp_path, m118=True)
    without, _ = merge(tmp_path, m118=False)
    strip = lambda t: [l for l in t.splitlines() if l and not l.startswith(("(", "M118"))]
    assert strip(with_add) == strip(without)


def test_unknown_tool_gets_generated_name(tmp_path):
    (tmp_path / "drill.ngc").write_text(HEAD + tool_block(1, "Change tool bit to drill size 0.6mm") + TAIL)
    text, res = merge(tmp_path)
    t = res.tools.to_list()[0]
    assert (t["name"], t["library_id"], t["in_library"]) == ("Drill 0.6 mm", None, False)
    # not a library number (1-4), counted down from 99
    assert t["number"] == 99
    assert "M118 Change tool T99: Drill 0.6 mm, dia 0.6 mm" in text and "M6 T99" in text


def test_m118_text_safety():
    def info(name, number=1, d=0.8):
        return ToolInfo(number=number, category="endmill", diameter=d, name=name)

    assert m118_text(info("V-bit 20° 0.2 mm")) == "Change tool T1: V-bit 20deg 0.2 mm, dia 0.8 mm"
    # characters the firmware/serial console treats specially are removed
    for name in ("Mill ? fast!", "a~b", "x;y", "Error mill", "End mill 3 x 12 mm", "Flat 0.8 Z-axis"):
        text = m118_text(info(name))
        assert m118_text_is_safe(text), (name, text)
        assert not re.search(r"[()?!~;]", text)
    # a word that the 2.1.0 controller preview would read as an axis falls back to the generic text
    assert m118_text(info("End mill 3 x 12 mm")) == "Change tool T1, dia 0.8 mm"
    assert m118_text(info("Error mill")) == "Change tool T1, dia 0.8 mm"
    # a name starting with an active letter (auto-generated "Fréza 0,6 mm") is kept after "name"
    assert m118_text(info("Fréza 0,6 mm", 2, 0.6)) == "Change tool T2, name Freza 0,6 mm, dia 0.6 mm"
    assert m118_text(info("Xtra mill")) == "Change tool T1, name Xtra mill, dia 0.8 mm"
    assert m118_text(info("Fréza " + "a" * 60 + " 0,6 mm", 2, 0.6)) == "Change tool T2, dia 0.6 mm"


def _changes(text):
    return [l for l in text.splitlines() if l.startswith("M6")]


def _numbered_library():
    lib = ToolLibrary.default()
    for tool_id, number in (("vbit-0.2", 7), ("endmill-0.8", 12), ("drill-0.8", 5), ("drill-1.0", 9)):
        lib.update(tool_id, number=number)
    return lib


def test_c1_numbers_are_the_stable_library_numbers(tmp_path):
    """C1: T numbers come from the library, not from the order inside one job."""
    lib = _numbered_library()
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    write_files(a)
    (b / "drill.ngc").write_text(FILES["drill.ngc"])  # job B: drilling only
    text_a, res_a = merge(a, lib=lib)
    text_b, res_b = merge(b, lib=lib)
    assert _changes(text_a) == ["M6 T5", "M6 T9", "M6 T7", "M6 T12"]
    # the drill is T5 in both jobs; a per-job numbering would have made it T1 in job B
    assert _changes(text_b) == ["M6 T5", "M6 T9"]
    assert "(@FC|TOOL|number=12|name=End mill 0.8 mm|type=Endmill|diameter=0.8)" in text_a
    assert "M118 Change tool T5: Drill 0.8 mm, dia 0.8 mm" in text_b
    assert {t["number"]: t["library_id"] for t in res_b.tools.to_list()} == {5: "drill-0.8", 9: "drill-1.0"}


def test_c1_fallback_number_never_collides_with_library(tmp_path):
    lib = ToolLibrary.default()
    lib.update("drill-1.0", number=99)
    (tmp_path / "drill.ngc").write_text(HEAD + tool_block(1, "Change tool bit to drill size 0.6mm")
                                        + tool_block(2, "Change tool bit to drill size 1mm") + TAIL)
    text, res = merge(tmp_path, lib=lib)
    assert _changes(text) == ["M6 T98", "M6 T99"]
    assert {t["number"]: t["library_id"] for t in res.tools.to_list()} == {98: None, 99: "drill-1.0"}


def test_h2_same_diameter_different_tools_get_own_numbers(tmp_path):
    """H2: isolation end mill and outline end mill of the same diameter are different tools."""
    lib = ToolLibrary.default()
    lib.add({"id": "em-iso-0.8", "number": 20, "name": "Iso end mill 0.8 mm", "type": "endmill",
             "diameter_mm": 0.8, "spindle_rpm": 12000, "feed_mm_min": 300, "depth_mm": -0.1})
    (tmp_path / "front.ngc").write_text(HEAD + tool_block(1, "Change tool bit to mill diameter 0.80000mm")
                                        + "G01 Z-0.10000\nG01 X5 Y5\n" + TAIL)
    (tmp_path / "outline.ngc").write_text(FILES["outline.ngc"])
    text, res = merge(tmp_path, lib=lib, tools={"isolation": "em-iso-0.8"})
    assert _changes(text) == ["M6 T20", "M6 T2"]
    tools = {t["number"]: t for t in res.tools.to_list()}
    assert (tools[20]["library_id"], tools[2]["library_id"]) == ("em-iso-0.8", "endmill-0.8")
    assert tools[20]["operations"] == ["Isolation (front)"] and tools[2]["operations"] == ["Outline"]


def test_h2_same_library_tool_shares_number(tmp_path):
    """Milled holes + outline with the same library end mill: one number, no second M6."""
    write_files(tmp_path, ["milldrill.ngc", "outline.ngc"])
    text, res = merge(tmp_path)
    assert _changes(text) == ["M6 T2"]
    assert res.tools.to_list()[0]["operations"] == ["Milled holes", "Outline"]


def test_m1_each_drill_runs_with_its_own_parameters(tmp_path):
    """M1: pcb2gcode drills all sizes with the drill-role parameters; every block is rewritten
    to the parameters of the library drill named in the header / M118."""
    lib = ToolLibrary.default()
    lib.update("drill-1.0", feed_mm_min=60, spindle_rpm=12000, depth_mm=-1.8)
    write_files(tmp_path, ["drill.ngc"])
    text, res = merge(tmp_path, lib=lib)
    lines = text.splitlines()
    t3, t4 = lines.index("M6 T3"), lines.index("M6 T4")
    block3, block4 = lines[t3:t4], lines[t4:]
    assert "M3 S13000" in block3 and "G1 F100.00000" in block3 and "G1 Z-2.00000" in block3
    assert "M3 S12000" in block4 and "G1 F60" in block4 and "G1 Z-1.8" in block4
    assert "G1 Z-2.00000" not in block4 and "G1 F100.00000" not in block4
    tools = {t["number"]: t for t in res.tools.to_list()}
    assert (tools[4]["spindle_rpm"], tools[4]["feed_mm_min"], tools[4]["depth_mm"]) == (12000, 60, -1.8)
    assert (tools[3]["spindle_rpm"], tools[3]["feed_mm_min"], tools[3]["depth_mm"]) == (13000, 100, -2)


def test_m1_role_drill_wins_over_other_library_drill_of_same_size(tmp_path):
    lib = ToolLibrary.default()
    lib.add({"id": "drill-0.8-carbide", "number": 30, "name": "Carbide drill 0.8 mm", "type": "drill",
             "diameter_mm": 0.8, "spindle_rpm": 12000, "feed_mm_min": 80, "depth_mm": -2})
    write_files(tmp_path, ["drill.ngc"])
    text, _ = merge(tmp_path, lib=lib, tools={"drill": "drill-0.8-carbide"})
    assert _changes(text) == ["M6 T30", "M6 T4"]
    assert "M118 Change tool T30: Carbide drill 0.8 mm, dia 0.8 mm" in text


def test_l8_auto_ext_out_is_switched_off_at_the_end(tmp_path):
    write_files(tmp_path)
    text, _ = merge(tmp_path, auto_ext_out=True)
    lines = text.splitlines()
    assert lines[-3:] == ["M5", AUTO_EXT_OUT_OFF, "G28"]
    assert AUTO_EXT_OUT_OFF.startswith("M332.3")


def test_l3_merged_file_is_ascii_and_written_atomically(tmp_path):
    lib = ToolLibrary.default()
    lib.update("vbit-0.2", name="Rytec ž 0.2 mm")
    write_files(tmp_path)
    text, _ = merge(tmp_path, lib=lib)
    data = (tmp_path / "merged.nc").read_bytes()
    data.decode("ascii")
    assert "(@FC|TOOL|number=1|name=Rytec z 0.2 mm|" in data.decode("ascii")
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_czech_tool_names_are_ascii_in_gcode_comments(tmp_path):
    lib = ToolLibrary.default()
    lib.update("vbit-0.2", name="Fréza 0,6 mm")
    lib.update("endmill-0.8", name="Vrták Ø 0,9 mm ř°")
    write_files(tmp_path)
    text, _ = merge(tmp_path, lib=lib)
    text.encode("ascii")
    (tmp_path / "merged.nc").read_bytes().decode("ascii")
    assert "(@FC|TOOL|number=1|name=Freza 0,6 mm|type=VBit|" in text
    assert "( T1: Freza 0,6 mm - vbit 0.2mm )" in text
    assert "|name=Vrtak D 0,9 mm rdeg|" in text
    assert re.search(r"^M118 Change tool T1\b[ -~]*$", text, re.M)


def test_header_sanitizes_comment_breaking_characters():
    from pcbcam.gcode import ToolTable
    table = ToolTable()
    table.tools[3] = ToolInfo(number=3, category="endmill", diameter=0.6, name="Fréza 0,6 mm (test)")
    header = table.header()
    header.encode("ascii")
    assert "(@FC|TOOL|number=3|name=Freza 0,6 mm  test|type=Endmill|diameter=0.6)" in header


def test_comment_safe_and_ascii():
    from pcbcam.gcode import _ascii, _comment_safe
    assert _ascii("Příliš žluťoučký kůň úpěl ďábelské ódy") == "Prilis zlutoucky kun upel dabelske ody"
    assert _ascii("⌀1 mm ± 0,1 – 90°") == "D1 mm +- 0,1 - 90deg"
    assert _ascii("漢") == "?"
    assert _comment_safe("a(b)|c;d\ne") == "a b  c d e"


def test_auto_ext_out_on_by_default_and_can_be_disabled(tmp_path):
    write_files(tmp_path)
    text, _ = merge(tmp_path)
    lines = text.splitlines()
    assert AUTO_EXT_OUT in lines and lines[-3:] == ["M5", AUTO_EXT_OUT_OFF, "G28"]
    text, _ = merge(tmp_path, auto_ext_out=False)
    assert "M331.3" not in text and "M332.3" not in text
