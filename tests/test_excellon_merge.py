"""pcbcam.excellon: complete reader (slots), PTH/NPTH kind and merge_drill_files."""

import shutil
import subprocess

import pytest

from conftest import DATA
from pcbcam.excellon import (drill_file_kind, merge_drill_files, parse_drill_file, parse_drill_sizes,
                             read_excellon)

KICAD = DATA / "import" / "kicad"
PCB2GCODE = shutil.which("pcb2gcode") or (
    "/usr/local/bin/pcb2gcode" if shutil.os.path.exists("/usr/local/bin/pcb2gcode") else None)


def test_read_excellon_inch_tz_with_slot():
    ex = read_excellon(KICAD / "blink-NPTH.drl")
    assert ex.units == "in"
    assert ex.tools[1] == pytest.approx(3.2004, abs=1e-3)
    assert len(ex.hits) == 1
    _, x, y = ex.hits[0]
    assert (x, y) == pytest.approx((1.999, 11.501), abs=1e-3)
    assert len(ex.slots) == 1
    _, x1, y1, x2, y2 = ex.slots[0]
    assert (x1, y1, x2, y2) == pytest.approx((5.0013, 5.0013, 5.9995, 5.0013), abs=1e-3)


def test_read_excellon_routed_slot(tmp_path):
    p = tmp_path / "route.drl"
    p.write_text("M48\nMETRIC\nT1C1.000\n%\nG90\nT1\nG00X10.0Y5.0\nM15\nG01X12.0Y5.0\nM16\nG05\nX3.0Y3.0\nM30\n")
    ex = read_excellon(p)
    assert ex.slots == [(1, 10.0, 5.0, 12.0, 5.0)]
    assert ex.hits == [(1, 3.0, 3.0)]


def test_drill_file_kind():
    assert drill_file_kind(KICAD / "blink-PTH.drl") == "pth"
    assert drill_file_kind(KICAD / "blink-NPTH.drl") == "npth"
    assert drill_file_kind(DATA / "validate" / "int-lz.drl") == "mixed"
    assert drill_file_kind(DATA / "validate" / "int-lz.drl", name="board-NPTH.drl") == "npth"


def test_drill_file_kind_type_comment_and_x2(tmp_path):
    a = tmp_path / "a.txt"
    a.write_text("M48\n;TYPE=NON_PLATED\nMETRIC\nT1C3.0\n%\nT1\nX1.0Y1.0\nM30\n")
    assert drill_file_kind(a) == "npth"
    b = tmp_path / "b.drl"
    b.write_text("M48\n; #@! TF.FileFunction,MixedPlating,1,2\nMETRIC\nT1C3.0\n%\nT1\nX1.0Y1.0\nM30\n")
    assert drill_file_kind(b, name="b-PTH.drl") == "mixed"


def test_merge_pth_npth_different_units(tmp_path):
    out = tmp_path / "merged.drl"
    info = merge_drill_files([KICAD / "blink-PTH.drl", KICAD / "blink-NPTH.drl"], out)
    assert info["holes"] == 7 and info["slots"] == 1
    tools = {t["diameter"]: t for t in info["tools"]}
    assert set(tools) == {0.8, 1.0, 3.2}  # 0.0394 in (1.0008 mm) deduplicated with 1.0 mm
    assert tools[0.8]["plated"] is True and tools[0.8]["count"] == 3
    assert tools[1.0]["plated"] is None and tools[1.0]["count"] == 3 and tools[1.0]["slots"] == 1
    assert tools[3.2]["plated"] is False
    assert [t["number"] for t in info["tools"]] == [1, 2, 3]
    assert [f["kind"] for f in info["files"]] == ["pth", "npth"]
    text = out.read_text()
    assert "METRIC" in text and "INCH" not in text
    for line in text.splitlines():  # every coordinate has a decimal point (no zero suppression issue)
        if line.startswith("X"):
            assert line.count(".") >= 2, line
    # re-read with both readers
    assert parse_drill_sizes(out) == {0.8: 3, 1.0: 3, 3.2: 1}
    merged = read_excellon(out)
    assert merged.units == "mm" and len(merged.hits) == 6 and len(merged.slots) == 1
    holes = sorted((round(h.x, 3), round(h.y, 3)) for h in parse_drill_file(out).holes)
    assert (1.999, 11.501) in holes and (10.0, 7.0) in holes


def test_merge_integer_lz_and_kinds_override(tmp_path):
    out = tmp_path / "m.drl"
    info = merge_drill_files([DATA / "validate" / "int-lz.drl", DATA / "test-PTH.drl"], out, kinds=["npth", "pth"])
    tools = {t["diameter"]: t for t in info["tools"]}
    assert tools[0.8]["plated"] is None and tools[0.8]["count"] == 6
    pts = {(round(x, 3), round(y, 3)) for _, x, y in read_excellon(out).hits}
    assert (10.5, 7.0) in pts and (3.0, 3.0) in pts


def test_merge_errors(tmp_path):
    empty = tmp_path / "e.drl"
    empty.write_text("M48\nMETRIC\nT1C1.0\n%\nM30\n")
    with pytest.raises(ValueError):
        merge_drill_files([empty], tmp_path / "o.drl")
    with pytest.raises(ValueError):
        merge_drill_files([], tmp_path / "o.drl")
    with pytest.raises(ValueError):
        merge_drill_files([tmp_path / "missing.drl"], tmp_path / "o.drl")


def test_old_reader_unchanged():
    assert parse_drill_sizes(DATA / "test-PTH.drl") == {0.8: 4, 1.0: 2, 2.0: 1}


@pytest.mark.skipif(PCB2GCODE is None, reason="pcb2gcode není nainstalovaný")
def test_pcb2gcode_accepts_merged_file(tmp_path):
    out = tmp_path / "merged.drl"
    merge_drill_files([KICAD / "blink-PTH.drl", KICAD / "blink-NPTH.drl"], out)
    cfg = tmp_path / "millproject"
    cfg.write_text("\n".join([
        "zsafe=1.5", "zchange=30", "spinup-time=1", "metric=1", "metricoutput=1", "nog64=1",
        f"output-dir={tmp_path}", "cutter-diameter=0.8", "zcut=-1.7", "cut-infeed=150", "cut-feed=150",
        "cut-speed=13000", "zdrill=-2", "drill-feed=100", "drill-speed=13000", "nog91-1=1", "nog81=1",
        "zmilldrill=-2", "drill-side=front", "milldrill-diameter=0.8", "min-milldrill-hole-diameter=1.7", ""]))
    r = subprocess.run([PCB2GCODE, "--config", str(cfg), "--drill", str(out),
                        "--outline", str(KICAD / "blink-Edge_Cuts.gbr")],
                       cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    drill = (tmp_path / "drill.ngc").read_text()
    assert "G0 X10.00000 Y7.00000" in drill and "G0 X17.00000 Y5.00000" in drill
    milldrill = (tmp_path / "milldrill.ngc").read_text()  # 3.2 mm NPTH milled
    assert "X3.19900 Y11.50110" in milldrill
