"""The "drill" role is derived from the available drills when the job does not pick one
(the web hub no longer asks for it: drills are chosen in the "available drills" list)."""

import shutil

import pytest
from conftest import DATA
from test_job_fixes import drill_file

from pcbcam import ToolLibrary, generate_job
from pcbcam.__main__ import main as cli_main
from pcbcam.job import CONFIG_NAME, MERGED_NAME, auto_drill_role

real = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")

FRONT = DATA / "test-F_Cu.gbr"
OUTLINE = DATA / "test-Edge_Cuts.gbr"
DRILL = DATA / "test-PTH.drl"


def _lib(tmp_path):
    lib = ToolLibrary.default(tmp_path / "lib.json")
    lib.add({"id": "drill-0.6", "name": "Drill 0.6 mm", "type": "drill", "diameter_mm": 0.6,
             "spindle_rpm": 12000, "feed_mm_min": 60, "depth_mm": -1.9})
    lib.update("drill-1.0", feed_mm_min=77, depth_mm=-1.8)
    lib.save()
    return lib


def test_auto_drill_role(tmp_path):
    lib = _lib(tmp_path)
    assert lib.defaults["drill"] == "drill-0.8"
    assert auto_drill_role(lib, None) is None              # no list -> library default
    assert auto_drill_role(lib, [2.5]) is None             # no library drill listed -> library default
    assert auto_drill_role(lib, [0.6, 0.8, 1.0]) == "drill-0.8"  # default drill is available -> keep it
    assert auto_drill_role(lib, [1.0]) == "drill-1.0"
    assert auto_drill_role(lib, [1.0, 0.6]) == "drill-0.6"  # smallest available library drill
    assert auto_drill_role(lib, [1.005]) == "drill-1.0"     # within DIAMETER_TOL_MM


def _cfg(job_dir):
    return dict(l.split("=", 1) for l in (job_dir / CONFIG_NAME).read_text().splitlines() if "=" in l)


@real
def test_auto_role_same_gcode_as_explicit_default(tmp_path):
    """Test board: auto-derived role (drill-0.8, the default) gives the same program as an explicit one."""
    lib = ToolLibrary.default(tmp_path / "lib.json")
    lib.save()
    kw = dict(front=FRONT, outline=OUTLINE, drill=DRILL, library=lib, drills_available=[0.8, 1.0])
    generate_job(tmp_path / "explicit", tools={"drill": "drill-0.8"}, **kw)
    generate_job(tmp_path / "auto", **kw)
    assert (tmp_path / "explicit" / MERGED_NAME).read_bytes() == (tmp_path / "auto" / MERGED_NAME).read_bytes()


@real
def test_auto_role_follows_available_drills_explicit_still_wins(tmp_path):
    lib = _lib(tmp_path)
    drl = drill_file(tmp_path, [1.0, 1.0])
    kw = dict(front=FRONT, outline=OUTLINE, drill=drl, library=lib, drills_available=[1.0])
    generate_job(tmp_path / "auto", **kw)
    cfg = _cfg(tmp_path / "auto")
    assert (cfg["drill-feed"], cfg["zdrill"]) == ("77", "-1.8")  # drill-1.0, not the default drill-0.8
    generate_job(tmp_path / "explicit10", tools={"drill": "drill-1.0"}, **kw)
    assert (tmp_path / "auto" / MERGED_NAME).read_bytes() == (tmp_path / "explicit10" / MERGED_NAME).read_bytes()
    # an explicit role (old job.json / CLI --tool drill=...) is still honoured
    generate_job(tmp_path / "explicit08", tools={"drill": "drill-0.8"}, **kw)
    assert _cfg(tmp_path / "explicit08")["drill-feed"] == "100"
    # every drill block still runs with its own library drill's parameters
    merged = (tmp_path / "explicit08" / MERGED_NAME).read_text()
    assert "F77" in merged and "Z-1.8" in merged


@real
def test_cli_tool_drill_still_works(tmp_path):
    lib = _lib(tmp_path)
    rc = cli_main(["--job-dir", str(tmp_path / "j"), "--front", str(FRONT), "--outline", str(OUTLINE),
                   "--drill", str(DRILL), "--library", str(lib.path), "--tool", "drill=drill-1.0",
                   "--drills", "0.8,1"])
    assert rc in (0, None)
    assert _cfg(tmp_path / "j")["drill-feed"] == "77"
