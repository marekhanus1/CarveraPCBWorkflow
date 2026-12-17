"""Job name: placeholder names replaced by the KiCad project name of the first upload, rename,
SD name preview (sd_stem) and the page's drill-role simplification."""

import json
import shutil

import pytest

from carvera_web import core
from carvera_web.jobs import JobStore, LibraryService

from .helpers import DATA, Env, run

REPO_LIB = DATA.parents[1] / "tool_library.json"
BOARD = DATA


def _store(tmp_path) -> JobStore:
    lib = tmp_path / "lib.json"
    shutil.copyfile(REPO_LIB, lib)
    return JobStore(str(tmp_path / "jobs"), LibraryService(str(lib)))


@pytest.mark.parametrize("fname, expected", [
    ("test-F_Cu.gbr", "test"),
    ("test-Edge_Cuts.gbr", "test"),
    ("test-PTH.drl", "test"),
    ("test-NPTH.drl", "test"),
    ("relay_board-PTH-drl.drl", "relay_board"),
    ("ext-relay-B_Cu.gbl", "ext-relay"),
    ("ext_relay.drl", "ext_relay"),
    ("program.nc", "program"),
    ("Moje deska.F_Cu.gbr", "Moje deska"),
    ("-F_Cu.gbr", ""),
    ("", ""),
    (None, ""),
    ("../../etc/passwd", "passwd"),
])
def test_suggest_job_name(fname, expected):
    assert core.suggest_job_name(fname) == expected


def test_auto_name_replaced_by_first_upload_until_renamed(tmp_path):
    s = _store(tmp_path)
    j = s.create("Deska", "pcb", auto_name=True)
    assert j["name_auto"] is True and j["sd_stem"] == "Deska"
    dest, orig = s.input_target(j["id"], "front", "test-F_Cu.gbr")
    shutil.copyfile(BOARD / "test-F_Cu.gbr", dest)
    j = s.register_input(j["id"], "front", dest, orig, dest.stat().st_size)
    assert j["name"] == "test" and j["name_auto"] is True and j["sd_stem"] == "test"
    j = s.rename(j["id"], "Relé Ext Out")
    assert j["name"] == "Relé Ext Out" and j["name_auto"] is False and j["sd_stem"] == "Rele_Ext_Out"
    dest, orig = s.input_target(j["id"], "drill", "other-PTH.drl")
    shutil.copyfile(BOARD / "test-PTH.drl", dest)
    j = s.register_input(j["id"], "drill", dest, orig, dest.stat().st_size)
    assert j["name"] == "Relé Ext Out"  # a confirmed name is never overwritten


def test_explicit_name_not_replaced_and_old_meta_loads(tmp_path):
    s = _store(tmp_path)
    j = s.create("Můj program", "gcode")
    assert j["name_auto"] is False
    dest, orig = s.input_target(j["id"], "gcode", "x.nc")
    dest.write_bytes(b"G0 X0\n")
    j = s.register_input(j["id"], "gcode", dest, orig, 6)
    assert j["name"] == "Můj program" and j["sd_stem"] == "Muj_program"
    # meta.json written before name_auto existed
    p = tmp_path / "jobs" / j["id"] / "meta.json"
    meta = json.loads(p.read_text())
    del meta["name_auto"]
    p.write_text(json.dumps(meta))
    assert s.get(j["id"])["name_auto"] is False


def test_sd_stem_matches_sd_upload_name(tmp_path):
    s = _store(tmp_path)
    j = s.create("Плата №1", "gcode")
    dest, orig = s.input_target(j["id"], "gcode", "x.nc")
    dest.write_bytes(b"G0 X0\n")
    s.register_input(j["id"], "gcode", dest, orig, 6)
    _staged, name, _info = s.stage_for_sd(j["id"])
    assert name.startswith(s.get(j["id"])["sd_stem"] + "_")


def test_api_auto_name_flow_and_validation(tmp_path):
    async def main():
        async with Env(tmp_path / "e", fake=True) as env:
            info = await env.call("GET", "/api/info")
            assert info["sd_translit"]["ж"] == "zh"
            await env.call("POST", "/api/jobs", {"name": "x", "type": "pcb", "auto_name": "maybe"}, expect=400)
            job = await env.call("POST", "/api/jobs", {"name": "Deska", "type": "pcb", "auto_name": True}, expect=201)
            assert job["name_auto"] is True
            j = await env.upload(job["id"], "outline", BOARD / "test-Edge_Cuts.gbr")
            assert j["name"] == "test" and j["name_auto"] is True
            j = await env.call("POST", "/api/jobs/%s/rename" % job["id"], {"name": "  test  "})
            assert j["name"] == "test" and j["name_auto"] is False
            for bad in ("", "   ", 5, None):
                await env.call("POST", "/api/jobs/%s/rename" % job["id"], {"name": bad}, expect=400)
            j = await env.call("POST", "/api/jobs/%s/rename" % job["id"], {"name": "../" + "a" * 200})
            assert len(j["name"]) == 80 and "/" not in j["sd_stem"] and len(j["sd_stem"]) <= 40
            # default stays off for clients that do not send auto_name
            job2 = await env.call("POST", "/api/jobs", {"name": "Moje", "type": "pcb"}, expect=201)
            j = await env.upload(job2["id"], "front", BOARD / "test-F_Cu.gbr")
            assert j["name"] == "Moje"

    run(main())


def test_page_has_no_drill_role_select_and_no_spindle_word():
    static = DATA.parents[1] / "carvera_web" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    assert 'data-tool-role="drill"' not in html
    assert 'id="name-dialog"' in html
    for f in ("index.html", "app.js"):
        assert "vřeten" not in (static / f).read_text(encoding="utf-8").lower()
