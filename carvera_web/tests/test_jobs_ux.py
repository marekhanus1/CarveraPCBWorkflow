"""UX of the PCB job wizard: input check right after import (board `checks`), generation parameters
saved on change (POST /selection) with an `outdated` result that cannot be sent, and the back copper
of a KiCad export ignored by a single-sided job."""

import shutil

import pytest

from .helpers import DATA, Env, run

needs_pcb2gcode = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")
KICAD = DATA / "import" / "kicad"
VAL = DATA / "validate"
TEST_FILES = [(DATA / "test-F_Cu.gbr", "test-F_Cu.gbr"), (DATA / "test-Edge_Cuts.gbr", "test-Edge_Cuts.gbr"),
              (DATA / "test-PTH.drl", "test-PTH.drl")]
KICAD_FILES = [(KICAD / n, n) for n in ("blink-F_Cu.gbr", "blink-B_Cu.gbr", "blink-Edge_Cuts.gbr",
                                        "blink-PTH.drl", "blink-NPTH.drl")]


def _codes(board, level=None):
    return {c["code"] for c in board["checks"] if level is None or c["level"] == level}


# ---- input check after import ------------------------------------------------------------------
def test_checks_after_import_clean_board(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            [b] = job["boards"]
            assert isinstance(b["checks"], list)
            assert not _codes(b, "error")
            assert all(set(c) == {"level", "code", "message"} for c in b["checks"])

    run(main())


def test_checks_report_open_outline_and_drill_origin(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", [(DATA / "test-F_Cu.gbr", "test-F_Cu.gbr"),
                                                     (VAL / "open-Edge_Cuts.gbr", "test-Edge_Cuts.gbr"),
                                                     (DATA / "test-PTH.drl", "test-PTH.drl")])
            [b] = job["boards"]
            assert "outline_open" in _codes(b, "error")
            assert b["checks"][0]["level"] == "error"  # errors first
            # replacing the outline re-runs the check
            fixed = env.store.root.parent / "test-Edge_Cuts.gbr"
            shutil.copyfile(DATA / "test-Edge_Cuts.gbr", fixed)
            from aiohttp import FormData

            fd = FormData()
            fd.add_field("file", fixed.read_bytes(), filename="test-Edge_Cuts.gbr")
            r = await env.client.post("/api/jobs/%s/boards/b1/files/outline" % job["id"], data=fd,
                                      headers=env.headers(json_body=False))
            assert r.status == 200, await r.text()
            [b] = (await r.json())["boards"]
            assert "outline_open" not in _codes(b)

    run(main())


def test_checks_wrong_origin_drill_and_multiple_drill_files(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", [(DATA / "test-F_Cu.gbr", "test-F_Cu.gbr"),
                                                     (DATA / "test-Edge_Cuts.gbr", "test-Edge_Cuts.gbr"),
                                                     (VAL / "origin-PTH.drl", "test-PTH.drl")])
            assert "drill_outside_board" in _codes(job["boards"][0], "error")
            job = await env.post_files("/api/jobs", KICAD_FILES)
            [b] = job["boards"]
            assert isinstance(b["checks"], list) and not _codes(b, "error"), b["checks"]

    run(main())


# ---- selection saved on change / outdated result ------------------------------------------------
def test_selection_saved_and_validated(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            jid = job["id"]
            j = await env.call("POST", "/api/jobs/%s/selection" % jid, {"options": {"auto_ext_out": True}})
            assert j["selection"]["options"] == {"m118_tool_messages": True, "auto_ext_out": True}
            assert j["outdated"] is False and j["status"] == "draft"
            j = await env.call("POST", "/api/jobs/%s/selection" % jid, {"drills_available": [1.0, 0.8]})
            # merged: the option set before stays
            assert j["selection"]["drills_available"] == [0.8, 1.0]
            assert j["selection"]["options"]["auto_ext_out"] is True
            j = await env.call("POST", "/api/jobs/%s/selection" % jid, {"options": {"m118_tool_messages": False}})
            assert j["selection"]["options"] == {"m118_tool_messages": False, "auto_ext_out": True}
            assert "result_selection" not in j
            for bad in ({}, {"evil": 1}, {"drills_available": []}, {"options": {"x": True}},
                        {"tools": {"isolation": 3}}, {"options": {"auto_ext_out": "yes"}}):
                await env.call("POST", "/api/jobs/%s/selection" % jid, bad, expect=400)
            g = await env.call("POST", "/api/jobs", {"name": "g", "type": "gcode"}, expect=201)
            await env.call("POST", "/api/jobs/%s/selection" % g["id"], {"options": {"auto_ext_out": True}}, expect=400)

    run(main())


@needs_pcb2gcode
def test_selection_change_makes_result_outdated_and_blocks_send(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            jid = job["id"]
            await env.call("POST", "/api/jobs/%s/generate" % jid,
                           {"drills_available": [0.8, 1.0], "options": {"auto_ext_out": False}}, expect=202)
            done = await env.wait_generated(jid)
            assert done["status"] == "ready" and done["outdated"] is False, done["error"]
            # the same values again: still current
            j = await env.call("POST", "/api/jobs/%s/selection" % jid, {"options": {"auto_ext_out": False}})
            assert j["outdated"] is False
            j = await env.call("POST", "/api/jobs/%s/selection" % jid, {"options": {"auto_ext_out": True}})
            assert j["outdated"] is True and j["ready"] is True and j["status"] == "ready"
            assert j["outputs"]  # the result (preview) stays
            env.set_idle_connected()
            r = await env.client.post("/api/jobs/%s/send" % jid, data="{}", headers=env.headers())
            assert r.status == 409 and (await r.json())["error"] == "outdated"
            # switched back -> current again, can be sent
            j = await env.call("POST", "/api/jobs/%s/selection" % jid, {"options": {"auto_ext_out": False}})
            assert j["outdated"] is False
            await env.call("POST", "/api/jobs/%s/send" % jid, {})

    run(main())


# ---- back copper in a single-sided job ---------------------------------------------------------
@needs_pcb2gcode
def test_single_sided_ignores_back_copper(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", KICAD_FILES)
            jid = job["id"]
            assert job["boards"][0]["files"]["back"]["name"] == "blink-B_Cu.gbr"
            await env.call("POST", "/api/jobs/%s/generate" % jid, {}, expect=202)
            done = await env.wait_generated(jid, timeout=120)
            assert done["status"] == "ready", done["error"]
            assert len(done["outputs"]) == 1
            msgs = done["result"]["messages"]
            assert any(m["code"] == "back_unused" and m["level"] == "info" and "blink-B_Cu.gbr" in m["message"]
                       for m in msgs)

    run(main())


# ---- Auto Ext. Out (dust extraction) on by default for a new job, saved value kept ---------------
def test_new_job_selection_defaults_auto_ext_out_on(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            j = await env.call("POST", "/api/jobs/%s/selection" % job["id"], {"drills_available": [0.8, 1.0]})
            assert j["selection"]["options"] == {"m118_tool_messages": True, "auto_ext_out": True}
            j = await env.call("POST", "/api/jobs/%s/selection" % job["id"], {"options": {"auto_ext_out": False}})
            j = await env.call("POST", "/api/jobs/%s/selection" % job["id"], {"drills_available": [1.0]})
            assert j["selection"]["options"]["auto_ext_out"] is False  # saved choice stays

    run(main())


@needs_pcb2gcode
def test_generate_without_options_emits_auto_ext_out(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            on = await env.post_files("/api/jobs", TEST_FILES)
            off = await env.post_files("/api/jobs", TEST_FILES)
            await env.call("POST", "/api/jobs/%s/generate" % on["id"], {"drills_available": [0.8, 1.0]}, expect=202)
            await env.call("POST", "/api/jobs/%s/generate" % off["id"],
                           {"drills_available": [0.8, 1.0], "options": {"auto_ext_out": False}}, expect=202)
            for jid in (on["id"], off["id"]):
                done = await env.wait_generated(jid)
                assert done["status"] == "ready", done["error"]

            def gcode(jid):
                return "\n".join(p.read_text() for p in (tmp_path / "jobs").glob("*%s*/**/*.nc" % jid)
                                 if "_pcbcam_boards" not in p.parts)
            text_on, text_off = gcode(on["id"]), gcode(off["id"])
            assert "M331.3" in text_on and "M332.3" in text_on
            assert text_off and "M331.3" not in text_off and "M332.3" not in text_off

    run(main())
