"""Runs the real pcb2gcode on tests/data (skipped when pcb2gcode is not installed)."""

import json
import shutil

import pytest
from conftest import DATA

from pcbcam import Pcb2GcodeError, ValidationError, generate_job

pytestmark = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")

FRONT = DATA / "test-F_Cu.gbr"
OUTLINE = DATA / "test-Edge_Cuts.gbr"
DRILL = DATA / "test-PTH.drl"


def test_generate_job(tmp_path):
    job = tmp_path / "job1"
    job.mkdir()
    keep = job / "board-F_Cu.gbr"  # e.g. an uploaded input stored in the job dir
    keep.write_text("keep me")
    other = tmp_path / "job2"
    other.mkdir()
    (other / "merged.nc").write_text("other job")

    res = generate_job(job, front=FRONT, outline=OUTLINE, drill=DRILL)

    assert res.gcode_path == job / "merged.nc" and res.gcode_path.exists()
    assert keep.read_text() == "keep me"
    assert (other / "merged.nc").read_text() == "other job"
    assert [(t.number, t.name, t.category, t.diameter) for t in res.tools] == [
        (1, "V-bit 0.2 mm", "vbit", 0.2),
        (2, "End mill 0.8 mm", "endmill", 0.8),
        (3, "Drill 0.8 mm", "drill", 0.8),
        (4, "Drill 1.0 mm", "drill", 1.0),
    ]
    assert [s.operation for s in res.sections] == ["Drilling", "Isolation (front)", "Milled holes", "Outline"]
    assert res.svg_paths and all(p.parent == job for p in res.svg_paths)
    assert res.config_path.read_text().count("output-dir=" + str(job)) == 1
    text = res.gcode_path.read_text()
    assert text.startswith("( Carvera PCB Workflow tool table )\n(@FC|TOOL|number=1|")
    assert [l for l in text.splitlines() if l.startswith("M6")] == ["M6 T3", "M6 T4", "M6 T1", "M6 T2"]
    assert json.loads((job / "tools.json").read_text())[0]["name"] == "V-bit 0.2 mm"
    assert json.loads((job / "job.json").read_text())["gcode_path"] == str(res.gcode_path)

    # second run in the same dir with fewer inputs: stale files of the first run disappear
    res2 = generate_job(job, front=FRONT, options={"m118_tool_messages": False, "auto_ext_out": True})
    assert not (job / "drill.ngc").exists() and not (job / "outline.ngc").exists()
    assert [t.number for t in res2.tools] == [1]
    text2 = res2.gcode_path.read_text()
    assert "M118" not in text2 and "M331.3" in text2
    assert keep.exists()


def test_drills_available_rounding(tmp_path):
    # 0.8 mm holes may use the 1.0 mm drill only with a tolerance >= 0.2 mm; the 2 mm hole is milled
    res = generate_job(tmp_path, drill=DRILL, drills_available=[1.0], drill_tolerance=0.2)
    assert [(t.number, t.category, t.diameter) for t in res.tools] == [(2, "endmill", 0.8), (4, "drill", 1.0)]
    assert "drills-available=1:-0.2:+0.2" in res.config_path.read_text()
    assert any("0.8 mm se vrtají vrtákem 1 mm" in w for w in res.warnings)


def test_unreadable_gerber_is_a_validation_error(tmp_path):
    bad = tmp_path / "bad.gbr"
    bad.write_text("this is not a gerber\n")
    with pytest.raises(ValidationError) as e:
        generate_job(tmp_path / "job", front=bad)
    assert [m["code"] for m in e.value.messages if m["level"] == "error"] == ["front_unreadable"]
    assert not (tmp_path / "job" / "merged.nc").exists()


def test_pcb2gcode_failure(tmp_path):
    fake = tmp_path / "fake-pcb2gcode"
    fake.write_text("#!/bin/sh\necho 'ERROR. broken' >&2\nexit 100\n")
    fake.chmod(0o755)
    with pytest.raises(Pcb2GcodeError) as e:
        generate_job(tmp_path / "job", front=FRONT, pcb2gcode_bin=str(fake))
    assert e.value.returncode == 100
    assert e.value.stderr


def test_missing_input(tmp_path):
    with pytest.raises(FileNotFoundError):
        generate_job(tmp_path, front=tmp_path / "nope.gbr")
    with pytest.raises(ValueError):
        generate_job(tmp_path)
