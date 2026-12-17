"""Jobs hub end-to-end over HTTP: PCB job via pcbcam, plain G-code job, send to (fake) Carvera,
downloads, delete/rename, tool library. Uses the repo's tests/data board (read-only)."""

import io
import json
import shutil
import zipfile

import pytest

from carvera_web import core
from carvera_web.jobs import parse_gcode_tools

from .helpers import DATA, Env, run

needs_pcb2gcode = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")

FUSION_NC = b"""%
(Fusion job)
(T1 D=6. CR=0. - ZMIN=-3. - flat end mill)
(T5 D=3. CR=0. TAPER=118deg - ZMIN=-4. - drill)
G90 G94
T1 M6
S10000 M3
G0 X0 Y0
M30
%
"""


async def _make_pcb_job(env, name="Deska č.1"):
    job = await env.call("POST", "/api/jobs", {"name": name, "type": "pcb"}, expect=201)
    jid = job["id"]
    await env.upload(jid, "front", DATA / "test-F_Cu.gbr")
    await env.upload(jid, "outline", DATA / "test-Edge_Cuts.gbr")
    res = await env.upload(jid, "drill", DATA / "test-PTH.drl")
    return jid, res


@needs_pcb2gcode
def test_pcb_job_full_flow_and_send(tmp_path):
    async def main():
        async with Env(tmp_path, fake=True) as env:
            jid, res = await _make_pcb_job(env)
            sizes = {s["label"]: s["count"] for s in res["drill_sizes"]}
            assert sizes == {"0.8": 4, "1": 2, "2": 1}
            # library drills matching the holes are suggested
            assert res["drill_suggestion"]["default_available"] == [0.8, 1.0]

            r = await env.call("POST", "/api/jobs/%s/generate" % jid,
                               {"tools": {"isolation": "vbit-0.2"}, "drills_available": [0.8, 1.0],
                                "options": {"m118_tool_messages": True, "auto_ext_out": False}}, expect=202)
            assert r["status"] == "generating"
            # second generate while running is refused
            await env.call("POST", "/api/jobs/%s/generate" % jid, {}, expect=409)
            job = await env.wait_generated(jid)
            assert job["status"] == "ready", job["error"]
            assert job["ready"] is True
            names = [t["name"] for t in job["result"]["tools"]]
            assert "V-bit 0.2 mm" in names and "Drill 0.8 mm" in names
            assert job["result"]["sections"] and job["result"]["svgs"]

            # downloads
            r = await env.get("/api/jobs/%s/gcode" % jid)
            gcode = await r.text()
            assert "attachment" in r.headers["Content-Disposition"] and "M118" in gcode and "@FC|TOOL" in gcode
            r = await env.get("/api/jobs/%s/tools.json" % jid)
            assert json.loads(await r.text())[0]["number"] == 1
            svg = job["result"]["svgs"][0]
            r = await env.get("/api/jobs/%s/svg/%s" % (jid, svg))
            assert r.headers["Content-Type"].startswith("image/svg+xml")
            assert "sandbox" in r.headers["Content-Security-Policy"]
            r = await env.get("/api/jobs/%s/zip" % jid)
            z = zipfile.ZipFile(io.BytesIO(await r.read()))
            assert any(n.endswith("out/merged.nc") for n in z.namelist())
            assert any(n.endswith("input/front.gbr") for n in z.namelist())

            # send to the fake Carvera: refused when disconnected, OK when Idle
            await env.call("POST", "/api/jobs/%s/send" % jid, {}, expect=503)  # Controller not ready yet
            env.adapter.set_scenario("disconnect")
            env.adapter.step(0)
            r = await env.call("POST", "/api/jobs/%s/send" % jid, {}, expect=409)
            assert r["error"] == "not_connected"
            env.adapter.set_scenario("connect")
            env.set_idle_connected()
            r = await env.call("POST", "/api/jobs/%s/send" % jid, {})
            assert r["remote"].startswith("/sd/gcodes/Deska_c.1_") and r["remote"].endswith(".nc")
            assert "Controlleru" in r["message"]
            env.adapter.step(0)  # fake upload completes -> upload_done -> history updated
            job = await env.call("GET", "/api/jobs/" + jid)
            assert [u["status"] for u in job["uploads"]] == ["done"]
            assert env.adapter.sd_files[0]["name"] == r["file"]
            # the fake now shows the real tool names from the uploaded file's header
            assert env.adapter.tools[1] == "V-bit 0.2 mm"

            # second send gets a different, non-colliding name
            r2 = await env.call("POST", "/api/jobs/%s/send" % jid, {})
            assert r2["file"] != r["file"]
            # a third while the second is still "uploading" (fake upload not stepped) is refused
            await env.call("POST", "/api/jobs/%s/send" % jid, {}, expect=409)

    run(main())


@needs_pcb2gcode
def test_pcb2gcode_error_is_reported(tmp_path):
    async def main():
        async with Env(tmp_path, fake=True) as env:
            job = await env.call("POST", "/api/jobs", {"name": "bad", "type": "pcb"}, expect=201)
            bad = tmp_path / "broken.gbr"
            bad.write_text("this is not a gerber\n")
            await env.upload(job["id"], "front", bad)
            await env.call("POST", "/api/jobs/%s/generate" % job["id"], {}, expect=202)
            j = await env.wait_generated(job["id"])
            assert j["status"] == "error" and j["error"]["message"]
            await env.call("POST", "/api/jobs/%s/send" % job["id"], {}, expect=404)

    run(main())


def test_generate_validation(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.call("POST", "/api/jobs", {"name": "v", "type": "pcb"}, expect=201)
            p = "/api/jobs/%s/generate" % job["id"]
            await env.call("POST", p, {}, expect=400)  # no inputs yet
            await env.upload(job["id"], "front", DATA / "test-F_Cu.gbr")
            for body in ({"tools": {"laser": "x"}}, {"drills_available": []}, {"drills_available": ["a"]},
                         {"options": {"evil": True}}, {"options": {"m118_tool_messages": "maybe"}}):
                await env.call("POST", p, body, expect=400)

    run(main())


def test_gcode_job_with_tool_header_and_send_normal_adapter(tmp_path):
    async def main():
        async with Env(tmp_path, fake=False) as env:
            job = await env.call("POST", "/api/jobs", {"name": "Hliník bracket", "type": "gcode"}, expect=201)
            jid = job["id"]
            nc = tmp_path / "bracket.nc"
            nc.write_bytes(FUSION_NC)
            # wrong role for a gcode job / wrong extension
            await env.upload(jid, "front", DATA / "test-F_Cu.gbr", expect=400)
            await env.upload(jid, "gcode", DATA / "test-F_Cu.gbr", expect=400)
            res = await env.upload(jid, "gcode", nc)
            assert res["status"] == "ready"
            assert [(t["number"], t["diameter"]) for t in res["gcode_tools"]] == [(1, 6.0), (5, 3.0)]
            assert res["gcode_tools"][0]["name"] == "flat end mill"
            r = await env.get("/api/jobs/%s/gcode" % jid)
            assert (await r.read()) == FUSION_NC
            env.set_idle_connected()
            r = await env.call("POST", "/api/jobs/%s/send" % jid, {})
            assert r["file"].startswith("Hlinik_bracket_")
            assert env.adapter.calls and env.adapter.calls[0].endswith(r["file"])

    run(main())


def test_send_refused_states_leave_no_history(tmp_path):
    async def main():
        async with Env(tmp_path, fake=True) as env:
            job = await env.call("POST", "/api/jobs", {"name": "g", "type": "gcode"}, expect=201)
            nc = tmp_path / "a.nc"
            nc.write_bytes(FUSION_NC)
            await env.upload(job["id"], "gcode", nc)
            env.adapter.set_scenario("disconnect")
            env.adapter.step(0)
            r = await env.call("POST", "/api/jobs/%s/send" % job["id"], {}, expect=409)
            assert r["error"] == "not_connected"
            env.adapter.set_scenario("connect")
            env.adapter.set_scenario("start")  # simulated user started a job in the Controller
            env.adapter.step(0)
            r = await env.call("POST", "/api/jobs/%s/send" % job["id"], {}, expect=409)
            assert r["error"] == "not_idle"
            j = await env.call("GET", "/api/jobs/" + job["id"])
            assert j["uploads"] == []
            assert not (env.store.root / job["id"] / "sd").exists() or not list((env.store.root / job["id"] / "sd").iterdir())

    run(main())


def test_rename_delete_and_id_validation(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.call("POST", "/api/jobs", {"name": "a", "type": "pcb"}, expect=201)
            jid = job["id"]
            j = await env.call("POST", "/api/jobs/%s/rename" % jid, {"name": "  b  "})
            assert j["name"] == "b"
            await env.call("POST", "/api/jobs/%s/rename" % jid, {"name": ""}, expect=400)
            outside = tmp_path / "keep.txt"
            outside.write_text("x")
            for bad in ("..", "..%2F..%2Fkeep.txt", "20260101-000000-zzzzzz", "abc"):
                r = await env.client.delete("/api/jobs/" + bad, data="{}", headers=env.headers())
                assert r.status in (400, 404), bad
            await env.call("DELETE", "/api/jobs/20260101-000000-abcdef", expect=404)
            await env.call("DELETE", "/api/jobs/" + jid)
            assert not (env.store.root / jid).exists() and outside.exists()
            assert await env.call("GET", "/api/jobs") == []
            await env.call("POST", "/api/jobs", {"name": "x", "type": "other"}, expect=400)

    run(main())


def test_svg_path_traversal_and_missing(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.call("POST", "/api/jobs", {"name": "a", "type": "pcb"}, expect=201)
            for name in ("..%2Fmeta.json", "x.svg", "meta.json", "..%2F..%2Fx.svg"):
                r = await env.client.get("/api/jobs/%s/svg/%s" % (job["id"], name))
                assert r.status in (400, 404), name

    run(main())


def test_input_size_limit_and_empty_file(tmp_path, monkeypatch):
    monkeypatch.setitem(core.INPUT_ROLES, "front", (core.GERBER_EXT, 100))

    async def main():
        async with Env(tmp_path) as env:
            job = await env.call("POST", "/api/jobs", {"name": "a", "type": "pcb"}, expect=201)
            big = tmp_path / "big.gbr"
            big.write_bytes(b"G04 x*\n" * 100)
            r = await env.upload(job["id"], "front", big, expect=413)
            assert r["error"] == "too_large"
            empty = tmp_path / "e.gbr"
            empty.write_bytes(b"")
            await env.upload(job["id"], "front", empty, expect=400)
            inp = env.store.root / job["id"] / "input"
            assert list(inp.iterdir()) == []  # no leftover temp files

    run(main())


def test_gerber_limit_is_lower_than_gcode_limit():
    assert core.INPUT_ROLES["front"][1] == 20 * 2**20 and core.INPUT_ROLES["gcode"][1] == 200 * 2**20


def test_tool_library_crud(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            lib = await env.call("GET", "/api/library")
            assert lib["defaults"]["isolation"] == "vbit-0.2"
            new = {"id": "drill-0.9", "name": "Drill 0.9 mm", "type": "drill", "diameter_mm": 0.9,
                   "spindle_rpm": 16000, "feed_mm_min": 100, "depth_mm": -2}
            lib = await env.call("POST", "/api/library/tools", new, expect=201)
            assert any(t["id"] == "drill-0.9" for t in lib["tools"])
            r = await env.call("POST", "/api/library/tools", new, expect=400)  # duplicate id
            assert "already exists" in r["message"]
            r = await env.call("POST", "/api/library/tools", dict(new, id="x", name="bad (name)"), expect=400)
            r = await env.call("POST", "/api/library/tools", dict(new, id="y", depth_mm=1), expect=400)
            lib = await env.call("PUT", "/api/library/tools/drill-0.9", {"name": "Vrták 0.9", "depth_mm": -1.8})
            t = next(t for t in lib["tools"] if t["id"] == "drill-0.9")
            assert t["name"] == "Vrták 0.9" and t["depth_mm"] == -1.8
            await env.call("PUT", "/api/library/tools/drill-0.9", {"type": "vbit"})  # not a default -> ok
            await env.call("PUT", "/api/library/tools/vbit-0.2", {"type": "drill"}, expect=400)  # default isolation
            await env.call("DELETE", "/api/library/tools/vbit-0.2", expect=400)  # is a default
            lib = await env.call("PUT", "/api/library/defaults", {"drill": "drill-1.0"})
            assert lib["defaults"]["drill"] == "drill-1.0"
            await env.call("PUT", "/api/library/defaults", {"drill": "vbit-0.2"}, expect=400)
            lib = await env.call("DELETE", "/api/library/tools/drill-0.9")
            assert not any(t["id"] == "drill-0.9" for t in lib["tools"])
            # persisted in the (temp) library file, readable by pcbcam
            from pcbcam import ToolLibrary

            assert ToolLibrary.load(env.store.library.path).defaults["drill"] == "drill-1.0"

    run(main())


def test_parse_gcode_tools_formats(tmp_path):
    p = tmp_path / "x.nc"
    p.write_text("(@FC|TOOL|number=2|name=End mill 0.8 mm|type=Endmill|diameter=0.8)\n"
                 ";@MKR|TOOL|number=3|id=a|name=Flat 3mm|type=flat|diameter=3\n"
                 "G0 X0\n")
    assert [(t["number"], t["name"], t["diameter"]) for t in parse_gcode_tools(p)] == [
        (2, "End mill 0.8 mm", 0.8), (3, "Flat 3mm", 3.0)]


def test_interrupted_generation_recovered(tmp_path):
    from carvera_web.jobs import JobStore, LibraryService

    lib = tmp_path / "lib.json"
    shutil.copyfile(DATA.parents[1] / "tool_library.json", lib)
    s = JobStore(str(tmp_path / "jobs"), LibraryService(str(lib)))
    j = s.create("a", "pcb")
    meta = json.loads((s.root / j["id"] / "meta.json").read_text())
    meta["status"] = "generating"
    (s.root / j["id"] / "meta.json").write_text(json.dumps(meta))
    s2 = JobStore(str(tmp_path / "jobs"), LibraryService(str(lib)))
    assert s2.get(j["id"])["status"] == "error"


def test_fake_scenario_endpoint_only_in_fake_mode(tmp_path):
    async def main():
        async with Env(tmp_path, fake=False) as env:
            r = await env.client.post("/api/fake/scenario", data="{}", headers=env.headers())
            assert r.status in (404, 405)
        async with Env(tmp_path / "f", fake=True) as env:
            await env.call("POST", "/api/fake/scenario", {"name": "start"})
            await env.call("POST", "/api/fake/scenario", {"name": "nope"}, expect=400)

    run(main())


def test_no_control_endpoints(tmp_path):
    async def main():
        async with Env(tmp_path, fake=True) as env:
            for a in ("confirm_tool", "pause", "resume", "abort", "unlock", "ext_out", "auto_ext_out", "open_start_dialog"):
                r = await env.client.post("/api/action/" + a, data="{}", headers=env.headers())
                assert r.status in (404, 405), a
            r = await env.client.post("/api/upload", data="{}", headers=env.headers())
            assert r.status in (404, 405)

    run(main())


# ---- input checks / message levels (pcbcam.validate) --------------------------------------------

VDATA = DATA / "validate"


@needs_pcb2gcode
def test_wrong_layer_upload_fails_cleanly_and_cannot_be_sent(tmp_path):
    async def main():
        async with Env(tmp_path, fake=True) as env:
            job = await env.call("POST", "/api/jobs", {"name": "wrong", "type": "pcb"}, expect=201)
            jid = job["id"]
            # the content is the front copper, but the KiCad name says B.Cu (no X2 attributes)
            await env.upload(jid, "front", DATA / "test-F_Cu.gbr", filename="deska-B_Cu.gbr")
            await env.upload(jid, "outline", DATA / "test-Edge_Cuts.gbr")
            await env.call("POST", "/api/jobs/%s/generate" % jid, {}, expect=202)
            j = await env.wait_generated(jid)
            assert j["status"] == "error" and j["ready"] is False and j["result"] is None
            err = j["error"]
            assert err["code"] == "validation" and "B.Cu" in err["message"]
            assert [m["code"] for m in err["messages"] if m["level"] == "error"] == ["front_wrong_layer"]
            env.set_idle_connected()
            await env.call("POST", "/api/jobs/%s/send" % jid, {}, expect=404)

    run(main())


@needs_pcb2gcode
def test_offset_board_result_has_levels_without_duplicates(tmp_path):
    async def main():
        async with Env(tmp_path, fake=True) as env:
            job = await env.call("POST", "/api/jobs", {"name": "posun", "type": "pcb"}, expect=201)
            jid = job["id"]
            for role, name in (("front", "test-F_Cu.gbr"), ("outline", "test-Edge_Cuts.gbr"), ("drill", "test-PTH.drl")):
                await env.upload(jid, role, VDATA / "offset" / name)
            await env.call("POST", "/api/jobs/%s/generate" % jid,
                           {"drills_available": [0.8, 1.0], "options": {"m118_tool_messages": True}}, expect=202)
            j = await env.wait_generated(jid)
            assert j["status"] == "ready", j["error"]
            msgs = j["result"]["messages"]
            texts = [m["message"] for m in msgs]
            assert len(texts) == len(set(texts))
            assert {m["level"] for m in msgs} <= {"warning", "info"}
            assert any(m["code"] == "origin_shifted" and m["level"] == "info" for m in msgs)
            assert not [t for t in texts if "is rounded" in t or t.startswith("Info:")]
            assert j["result"]["board"]["offset"] == [37.3, 12.1]

    run(main())


def test_legacy_string_warnings_are_served_as_messages(tmp_path):
    async def main():
        async with Env(tmp_path, fake=True) as env:
            job = await env.call("POST", "/api/jobs", {"name": "stary", "type": "pcb"}, expect=201)
            jid = job["id"]
            meta = env.store._read(jid)
            meta["result"] = {"tools": [], "sections": [], "svgs": [], "stderr": "", "warnings": [
                "Díry 0.9 mm se vrtají vrtákem 1 mm", "Info: bit 1 (0.9mm) is rounded to 1mm",
                "T99 (Drill 1.3 mm) is not in the tool library"]}
            env.store._write(meta)
            j = await env.call("GET", "/api/jobs/" + jid)
            assert [(m["level"], m["message"]) for m in j["result"]["messages"]] == [
                ("info", "Díry 0.9 mm se vrtají vrtákem 1 mm"),
                ("warning", "T99 (Drill 1.3 mm) is not in the tool library")]
            assert len(j["result"]["warnings"]) == 3  # stored data untouched

    run(main())
