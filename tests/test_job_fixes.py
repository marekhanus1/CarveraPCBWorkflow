"""Regression tests for the pcbcam review fixes (C1, C2, H1, H2, M1-M4, M7, L2-L9).

Tests marked `real` run the installed pcb2gcode; the others use a small fake pcb2gcode script.
"""

import json
import re
import shutil
import stat
import sys
import textwrap

import pytest
from conftest import DATA

from pcbcam import Pcb2GcodeError, PcbCamError, ToolLibrary, generate_job
from pcbcam.__main__ import main as cli_main
from pcbcam.job import CONFIG_NAME, MANIFEST_NAME

real = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")

FRONT = DATA / "test-F_Cu.gbr"
OUTLINE = DATA / "test-Edge_Cuts.gbr"
DRILL = DATA / "test-PTH.drl"


def drill_file(tmp_path, sizes, name="d.drl", inch=False):
    """Excellon file with one hole per size."""
    head = ["M48", "INCH" if inch else "METRIC"]
    body = ["%", "G90", "G05"]
    for i, d in enumerate(sizes, 1):
        head.append(f"T{i}C{d}")
        body += [f"T{i}", f"X{3 + 4 * i}.0Y5.0"]
    p = tmp_path / name
    p.write_text("\n".join(head + body + ["M30"]) + "\n")
    return p


def library(tmp_path, numbers=None):
    lib = ToolLibrary.default(tmp_path / "lib.json")
    for tool_id, n in (numbers or {}).items():
        lib.update(tool_id, number=n)
    lib.save()
    return lib


def changes(path):
    return [l for l in path.read_text(encoding="utf-8").splitlines() if l.startswith("M6")]


def fake_pcb2gcode(tmp_path, script):
    """Executable that stands in for pcb2gcode (python, cwd = job dir)."""
    p = tmp_path / "fake-pcb2gcode"
    p.write_text(f"#!{sys.executable}\n" + textwrap.dedent(script))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


FRONT_NGC = ("( pcb2gcode )\nG94\nG21\nG90\nG00 S13000\nG00 Z30\nT1\nM5\n(MSG, Change tool bit to mill diameter 0.20000mm)\n"
             "M6\nM0\nM3\nG00 Z1.5\nG01 F600\nG01 Z-0.1\nG01 X5 Y5\nG00 Z30\nM5\nM9\nM2\n")


# ---- C1: stable numbers across jobs --------------------------------------------------------

@real
def test_c1_same_tool_same_number_in_every_job(tmp_path):
    lib = library(tmp_path, {"vbit-0.2": 11, "endmill-0.8": 12, "drill-0.8": 13, "drill-1.0": 14})
    a = generate_job(tmp_path / "a", front=FRONT, outline=OUTLINE, drill=DRILL, library=lib)
    b = generate_job(tmp_path / "b", drill=DRILL, library=lib)  # starts with drilling
    c = generate_job(tmp_path / "c", outline=OUTLINE, library=lib)
    assert changes(a.gcode_path) == ["M6 T13", "M6 T14", "M6 T11", "M6 T12"]
    assert changes(b.gcode_path) == ["M6 T13", "M6 T14", "M6 T12"]
    assert changes(c.gcode_path) == ["M6 T12"]
    for res in (a, b, c):
        for t in res.tools:
            assert t.number == lib.get(t.library_id).number


@real
def test_c1_drill_not_in_library_gets_unused_number_and_warning(tmp_path):
    lib = library(tmp_path)
    res = generate_job(tmp_path / "j", drill=drill_file(tmp_path, ["0.600", "0.800"]), library=lib)
    numbers = {t.diameter: (t.number, t.library_id) for t in res.tools}
    assert numbers == {0.6: (99, None), 0.8: (3, "drill-0.8")}
    w = [w for w in res.warnings if w.startswith("T99") and "tool library" in w]
    assert len(w) == 1 and "not in the tool library" in w[0] and "není trvalé" in w[0]
    assert "13000 ot/min" in w[0] and "posuv 100 mm/min" in w[0] and "hloubka −2 mm" in w[0]


# ---- C2 / H1: double sided boards are refused ---------------------------------------------

@pytest.mark.parametrize("front", [None, FRONT])
def test_c2_back_side_refused(tmp_path, front):
    job = tmp_path / "j"
    with pytest.raises(PcbCamError, match="Oboustranné desky"):
        generate_job(job, front=front, back=FRONT, outline=OUTLINE)
    assert not (job / "merged.nc").exists()


def test_c2_cli_back_exits_nonzero(tmp_path, capsys):
    assert cli_main(["--job-dir", str(tmp_path / "j"), "--front", str(FRONT), "--back", str(FRONT)]) == 1
    assert "Oboustranné" in capsys.readouterr().err


def test_h1_unmerged_ngc_is_reported(tmp_path):
    fake = fake_pcb2gcode(tmp_path, f"""
        open("front.ngc", "w").write({FRONT_NGC!r})
        open("back.ngc", "w").write({FRONT_NGC!r})
        open("extra.ngc", "w").write("G0 X0\\n")
    """)
    res = generate_job(tmp_path / "j", front=FRONT, pcb2gcode_bin=fake)
    assert [s.file for s in res.sections] == ["front.ngc"]
    bad = [w for w in res.warnings if "není součástí výsledného G-code" in w]
    assert len(bad) == 2 and "back.ngc" in bad[0] and "extra.ngc" in bad[1]


# ---- M1: per-size drill parameters ---------------------------------------------------------

@real
def test_m1_header_tool_parameters_are_used(tmp_path):
    lib = library(tmp_path)
    lib.update("drill-1.0", feed_mm_min=70, spindle_rpm=12000, depth_mm=-1.9)
    res = generate_job(tmp_path / "j", drill=DRILL, library=lib)
    lines = res.gcode_path.read_text().splitlines()
    i3, i4 = lines.index("M6 T3"), lines.index("M6 T4")
    end = next(i for i in range(i4, len(lines)) if lines[i] == "( drill.ngc end )")
    b3, b4 = lines[i3:i4], lines[i4:end]
    assert "M3 S13000" in b3 and any(re.match(r"G1 F100(\.0+)?$", l) for l in b3)
    assert "M3 S12000" in b4 and "G1 F70" in b4
    assert [l for l in b4 if l.startswith("G1 Z-")] == ["G1 Z-1.9", "G1 Z-1.9"]
    t4 = next(t for t in res.tools if t.number == 4)
    assert (t4.spindle_rpm, t4.feed_mm_min, t4.depth_mm) == (12000, 70, -1.9)


# ---- M2: job dir with space / comma ---------------------------------------------------------

@real
def test_m2_job_dir_with_space_and_comma(tmp_path):
    job = tmp_path / "deska ů (2), kopie"
    res = generate_job(job, front=FRONT, outline=OUTLINE, drill=DRILL)
    assert res.command[1:3] == ["--config", CONFIG_NAME]
    assert changes(res.gcode_path) == ["M6 T3", "M6 T4", "M6 T1", "M6 T2"]
    assert res.svg_paths and all(p.parent == job for p in res.svg_paths)


# ---- M3: snapping only within tolerance -----------------------------------------------------

@real
def test_m3_hole_snapped_within_tolerance(tmp_path):
    res = generate_job(tmp_path / "j", drill=drill_file(tmp_path, ["0.850", "1.100"]),
                       drills_available=[0.8, 1.0])
    assert [(t.number, t.diameter) for t in res.tools] == [(3, 0.8), (4, 1.0)]


@real
def test_m3_out_of_tolerance_hole_is_an_error_not_shrunk(tmp_path):
    with pytest.raises(PcbCamError) as e:
        generate_job(tmp_path / "j", drill=drill_file(tmp_path, ["0.800", "1.300", "1.650"]),
                     drills_available=[0.8, 1.0])
    msg = str(e.value)
    assert "1,3; 1,65" in msg and "0,8; 1 mm" in msg and "±0,15" in msg
    assert not (tmp_path / "j" / "merged.nc").exists()


@real
def test_m3_big_hole_is_milled_not_shrunk(tmp_path):
    res = generate_job(tmp_path / "j", drill=drill_file(tmp_path, ["0.800", "3.200"]), drills_available=[0.8])
    assert [s.file for s in res.sections] == ["drill.ngc", "milldrill.ngc"]


# ---- M4: rpm above the firmware limit -------------------------------------------------------

@real
def test_m4_rpm_above_firmware_limit_warns(tmp_path):
    lib = library(tmp_path)
    # the seed tools run at the Air maximum (13000) and must not warn
    res = generate_job(tmp_path / "seed", drill=DRILL, library=lib)
    assert not [w for w in res.warnings if "omezí otáčky" in w]
    lib.update("endmill-0.8", spindle_rpm=16000)
    lib.update("drill-1.0", spindle_rpm=14000)
    res = generate_job(tmp_path / "j", drill=DRILL, library=lib)
    rpm = [w for w in res.warnings if "omezí otáčky na 13000" in w]
    assert len(rpm) == 2  # T2 (milled hole, outline speed 16000) and T4 (14000); not T3 (13000 = limit)
    assert rpm[0].startswith("T2 ") and rpm[1].startswith("T4 ")
    assert lib.get("drill-1.0").spindle_rpm == 14000  # the user's value is not changed


# ---- M7: end mill not smaller than the milled hole -------------------------------------------

@real
def test_m7_big_milldrill_tool(tmp_path):
    lib = library(tmp_path)
    lib.add({"id": "em-2", "name": "End mill 2 mm", "type": "endmill", "diameter_mm": 2,
             "spindle_rpm": 12000, "feed_mm_min": 150, "depth_mm": -1.7})
    # the 2 mm hole is no longer milled with a 2 mm end mill (min-milldrill raised to 2.1)
    with pytest.raises(PcbCamError, match="2 mm nelze vyvrtat"):
        generate_job(tmp_path / "j", drill=DRILL, library=lib, tools={"milldrill": "em-2"},
                     drills_available=[0.8, 1.0])
    res = generate_job(tmp_path / "k", drill=drill_file(tmp_path, ["0.800", "3.000"]), library=lib,
                       tools={"milldrill": "em-2"})
    assert "min-milldrill-hole-diameter=2.1" in res.config_path.read_text()
    assert any("zvětšena" in w for w in res.warnings)


def test_m7_milldrill_must_be_smaller_than_hole(tmp_path):
    from pcbcam.job import _plan_holes
    lib = ToolLibrary.default()
    em = lib.get("endmill-0.8")
    d = drill_file(tmp_path, ["0.800"])
    with pytest.raises(PcbCamError, match="není menší"):
        _plan_holes(d, {"min-milldrill-hole-diameter": 0.5}, None, 0.15, em)


# ---- drill file problems -------------------------------------------------------------------

@pytest.mark.parametrize("content", ["", "M48\nMETRIC\n%\nM30\n", "M48\nMETRIC\nT1C0..8\n%\nT1\nX1Y1\nM30\n",
                                     "M48\nMETRIC\nT1C0.8\n%\nM30\n"])
def test_empty_or_broken_drill_file(tmp_path, content):
    d = tmp_path / "x.drl"
    d.write_text(content)
    with pytest.raises(PcbCamError, match="vrtání"):
        generate_job(tmp_path / "j", drill=d)


# ---- L2: only own files are removed ---------------------------------------------------------

def test_l2_foreign_svg_and_ngc_survive(tmp_path):
    fake = fake_pcb2gcode(tmp_path, f"""
        open("front.ngc", "w").write({FRONT_NGC!r})
        open("traced_front.svg", "w").write("<svg/>")
    """)
    job = tmp_path / "j"
    job.mkdir()
    (job / "my-drawing.svg").write_text("mine")
    (job / "hand-made.ngc").write_text("mine")
    res = generate_job(job, front=FRONT, pcb2gcode_bin=fake)
    assert res.svg_paths == [job / "traced_front.svg"]
    assert "traced_front.svg" in json.loads((job / MANIFEST_NAME).read_text())["files"]
    fake2 = fake_pcb2gcode(tmp_path, f"""
        open("front.ngc", "w").write({FRONT_NGC!r})
    """)
    generate_job(job, front=FRONT, pcb2gcode_bin=fake2)
    assert not (job / "traced_front.svg").exists()  # produced by the previous run
    assert (job / "my-drawing.svg").read_text() == "mine"
    assert (job / "hand-made.ngc").read_text() == "mine"


# ---- L3: utf-8, atomic -----------------------------------------------------------------------

def test_l3_outputs_utf8(tmp_path):
    fake = fake_pcb2gcode(tmp_path, f"""
        open("front.ngc", "w").write({FRONT_NGC!r})
    """)
    lib = library(tmp_path)
    lib.update("vbit-0.2", name="Rytec ů 0.2 mm")
    res = generate_job(tmp_path / "j", front=FRONT, pcb2gcode_bin=fake, library=lib)
    assert "name=Rytec u 0.2 mm" in res.gcode_path.read_bytes().decode("ascii")  # G-code comments are ASCII
    assert json.loads((tmp_path / "j" / "tools.json").read_bytes().decode("utf-8"))[0]["name"] == "Rytec ů 0.2 mm"
    assert not [p for p in (tmp_path / "j").iterdir() if p.name.endswith(".tmp")]


# ---- L4: timeout output is text ---------------------------------------------------------------

def test_l4_timeout_output_is_str(tmp_path):
    fake = fake_pcb2gcode(tmp_path, """
        import sys, time
        print("working", flush=True)
        print("warn", file=sys.stderr, flush=True)
        time.sleep(30)
    """)
    with pytest.raises(Pcb2GcodeError) as e:
        generate_job(tmp_path / "j", front=FRONT, pcb2gcode_bin=fake, timeout=1)
    assert isinstance(e.value.stdout, str) and isinstance(e.value.stderr, str)


# ---- L5 / L6: CLI input errors ------------------------------------------------------------

def test_l5_cli_bad_drills(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        cli_main(["--job-dir", str(tmp_path / "j"), "--drill", str(DRILL), "--drills", "0.8,abc"])
    assert e.value.code == 2
    with pytest.raises(SystemExit):
        cli_main(["--job-dir", str(tmp_path / "j"), "--drill", str(DRILL), "--drills", "0.8,nan"])


@pytest.mark.parametrize("setting", ["metric=0", "metricoutput=0", "zwork=0.5", "zchange=1", "nom6=1",
                                     "preamble=/etc/passwd"])
def test_l6_cli_dangerous_set_rejected(tmp_path, capsys, setting):
    assert cli_main(["--job-dir", str(tmp_path / "j"), "--front", str(FRONT), "--set", setting]) == 1
    assert "error:" in capsys.readouterr().err


# ---- L7: inch drill files map to library drills ------------------------------------------------

@real
def test_l7_inch_drill_file_uses_library_drills(tmp_path):
    res = generate_job(tmp_path / "j", drill=drill_file(tmp_path, ["0.0315", "0.0394"], inch=True))
    assert [(t.number, t.library_id) for t in res.tools] == [(3, "drill-0.8"), (4, "drill-1.0")]


# ---- L8: Auto Ext. Out switched off at the end ---------------------------------------------------

def test_l8_auto_ext_out_off_in_postamble(tmp_path):
    fake = fake_pcb2gcode(tmp_path, f"""
        open("front.ngc", "w").write({FRONT_NGC!r})
    """)
    res = generate_job(tmp_path / "j", front=FRONT, pcb2gcode_bin=fake, options={"auto_ext_out": "true"})
    lines = res.gcode_path.read_text().splitlines()
    assert lines[-3:] == ["M5", "M332.3 ( Auto Ext. Out off )", "G28"]
    assert lines.index("M331.3 ( Auto Ext. Out: Ext output follows the spindle )") < lines.index("M6 T1")


# ---- L9: strict option booleans -----------------------------------------------------------------

def test_l9_options_strict_bool(tmp_path):
    fake = fake_pcb2gcode(tmp_path, f"""
        open("front.ngc", "w").write({FRONT_NGC!r})
    """)
    res = generate_job(tmp_path / "j", front=FRONT, pcb2gcode_bin=fake,
                       options={"auto_ext_out": "false", "m118_tool_messages": "0"})
    assert res.options == {"auto_ext_out": False, "m118_tool_messages": False}
    text = res.gcode_path.read_text()
    assert "M331.3" not in text and "M118" not in text
    with pytest.raises(ValueError):
        generate_job(tmp_path / "j", front=FRONT, pcb2gcode_bin=fake, options={"auto_ext_out": "maybe"})


# ---- Auto Ext. Out (dust extraction on Ext Out) is on by default ---------------------------------

def test_auto_ext_out_default_on_and_false_omits(tmp_path):
    fake = fake_pcb2gcode(tmp_path, f"""
        open("front.ngc", "w").write({FRONT_NGC!r})
    """)
    res = generate_job(tmp_path / "j", front=FRONT, pcb2gcode_bin=fake)
    assert res.options["auto_ext_out"] is True
    text = res.gcode_path.read_text()
    assert "M331.3" in text and "M332.3" in text
    res = generate_job(tmp_path / "k", front=FRONT, pcb2gcode_bin=fake, options={"auto_ext_out": False})
    text = res.gcode_path.read_text()
    assert "M331.3" not in text and "M332.3" not in text


@real
def test_cli_auto_ext_out_default_on_and_no_flag(tmp_path):
    assert cli_main(["--job-dir", str(tmp_path / "j"), "--front", str(FRONT)]) in (0, None)
    text = (tmp_path / "j" / "merged.nc").read_text()
    assert "M331.3" in text and "M332.3" in text
    assert cli_main(["--job-dir", str(tmp_path / "c"), "--front", str(FRONT), "--auto-ext-out"]) in (0, None)
    assert "M331.3" in (tmp_path / "c" / "merged.nc").read_text()
    assert cli_main(["--job-dir", str(tmp_path / "k"), "--front", str(FRONT), "--no-auto-ext-out"]) in (0, None)
    text = (tmp_path / "k" / "merged.nc").read_text()
    assert "M331.3" not in text and "M332.3" not in text
