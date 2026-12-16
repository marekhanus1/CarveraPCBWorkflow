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
from pcbcam.job import _make_resolver
from pcbcam.settings import ToolSelection


def tool_block(pcb_tool, msg):
    return (f"G00 Z30.00000 (Retract to tool change height)\nT{pcb_tool}\nM5      (Spindle stop.)\n"
            f"G04 P1.00000\n(MSG, {msg})\nM6      (Tool change.)\nM0      (Temporary machine stop.)\n"
            "M3 ( Spindle on clockwise. )\nG04 P1.00000\nG04 P0 ( dwell )\nG00 Z1.50000\n")


HEAD = "( pcb2gcode 3.0.4 )\nG94 ( mm/min )\nG21\nG90\nG00 S16000 ( RPM spindle speed. )\nG01 F600.00000\n"
TAIL = "G00 Z30.000000 ( All done -- retract )\nM5\nM9      (Coolant off.)\nM2      (Program end.)\n"

FILES = {
    "drill.ngc": HEAD + tool_block(1, "Change tool bit to drill size 0.8mm") + "G81 X1 Y1 Z-2 R1\nX2 Y2\n"
                 + tool_block(2, "Change tool bit to drill size 1mm") + "G81 X3 Y3 Z-2 R1\n" + TAIL,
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


def resolver():
    lib = ToolLibrary.default()
    return _make_resolver(ToolSelection().resolve(lib), lib)


def merge(tmp_path, **kw):
    out = tmp_path / "merged.nc"
    res = merge_gcode(tmp_path, SINGLE_SIDED_ORDER, out, resolver=resolver(), **kw)
    return out.read_text(), res


def test_numbering_header_and_m118(tmp_path):
    write_files(tmp_path)
    text, res = merge(tmp_path)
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
    assert lines.count("M3 S16000") == 5  # spindle restarts after every pcb2gcode tool block
    assert lines[-2:] == ["M5", "G28"]
    assert AUTO_EXT_OUT not in text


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
    assert (t["name"], t["library_id"]) == ("Drill 0.6 mm", None)
    assert "M118 Change tool T1: Drill 0.6 mm, dia 0.6 mm" in text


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
