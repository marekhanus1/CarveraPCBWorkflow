"""Regression tests: job delete during send, staging outside the job dir, input upload vs.
generation races, delete while an input is streaming."""

import asyncio
import json
import os
import shutil

import aiohttp

from carvera_web import core
from carvera_web.jobs import STAGING_DIR, JobStore, LibraryService

from .helpers import DATA, Env, run

NC = b"(T1 D=0.8 - drill)\nG90\nT1 M6\nM30\n"


async def _gcode_job(env, tmp_path, name="send me"):
    job = await env.call("POST", "/api/jobs", {"name": name, "type": "gcode"}, expect=201)
    nc = tmp_path / "x.nc"
    nc.write_bytes(NC)
    await env.upload(job["id"], "gcode", nc)
    return job["id"]


def test_delete_refused_while_upload_in_progress_and_staging_survives(tmp_path):
    async def main():
        async with Env(tmp_path / "e", fake=True) as env:
            jid = await _gcode_job(env, tmp_path)
            env.set_idle_connected()
            r = await env.call("POST", "/api/jobs/%s/send" % jid, {})
            staged = env.store.root / STAGING_DIR / r["file"]
            # the file handed to the Controller lives outside the job dir; NO full history copy in the job
            # (only name, size and sha256 in meta.json)
            assert staged.is_file() and not (env.store.root / jid / "sd").exists()
            entry = (await env.call("GET", "/api/jobs/" + jid))["uploads"][-1]
            import hashlib
            assert entry["size"] == len(NC) and entry["sha256"] == hashlib.sha256(NC).hexdigest()
            # fake upload not stepped -> still uploading -> delete refused with a clear message
            j = await env.call("DELETE", "/api/jobs/" + jid, expect=409)
            assert j["error"] == "upload_in_progress" and r["file"] in j["message"]
            assert (env.store.root / jid).is_dir()
            # upload confirmed -> staged file cleaned, delete allowed
            env.adapter.step(0)
            job = await env.call("GET", "/api/jobs/" + jid)
            assert [u["status"] for u in job["uploads"]] == ["done"]
            assert not staged.exists()
            await env.call("DELETE", "/api/jobs/" + jid)
            assert not (env.store.root / jid).exists()

    run(main())


def test_delete_refused_when_adapter_reports_active_upload(tmp_path):
    async def main():
        async with Env(tmp_path / "e", fake=True) as env:
            jid = await _gcode_job(env, tmp_path)
            env.set_idle_connected()
            r = await env.call("POST", "/api/jobs/%s/send" % jid, {})
            # history says "unknown" (e.g. after a restart) but the Controller still reports the transfer
            meta = json.loads((env.store.root / jid / "meta.json").read_text())
            meta["uploads"][-1]["status"] = "unknown"
            (env.store.root / jid / "meta.json").write_text(json.dumps(meta))
            env.hub.publish(env.adapter._snapshot())  # fake upload still running (not stepped)
            assert env.hub.snapshot()["upload"]["file"] == r["file"]
            await env.call("DELETE", "/api/jobs/" + jid, expect=409)

    run(main())


def test_watchdog_unknown_with_busy_controller_keeps_staged_file(tmp_path):
    lib = tmp_path / "lib.json"
    shutil.copyfile(DATA.parents[1] / "tool_library.json", lib)
    s = JobStore(str(tmp_path / "jobs"), LibraryService(str(lib)))
    j = s.create("a", "gcode")
    src = tmp_path / "a.nc"
    src.write_bytes(NC)
    dest, _ = s.input_target(j["id"], "gcode", "a.nc")
    shutil.copyfile(src, dest)
    s.register_input(j["id"], "gcode", dest, "a.nc", len(NC))
    staged, name, _ = s.stage_for_sd(j["id"])
    s.record_upload(j["id"], {"ts": 0, "file": name, "remote": "/sd/gcodes/" + name, "status": "uploading"})
    # watchdog gave up while the Controller is still busy -> entry unknown, staged file kept
    s.on_hub_event({"type": "upload_unknown", "file": name, "controller_busy": True, "message": "stuck"})
    meta = s.get(j["id"])
    assert meta["uploads"][-1]["status"] == "unknown" and meta["uploads"][-1]["message"] == "stuck"
    assert staged.is_file()
    # now the job may be deleted, and the Controller's thread can still read the staged file
    s.delete(j["id"])
    assert staged.is_file()
    # a late confirmation removes the staged file (job already gone -> no error)
    s.on_hub_event({"type": "upload_done", "file": name})
    assert not staged.exists()


def test_late_done_after_watchdog_upgrades_entry(tmp_path):
    lib = tmp_path / "lib.json"
    shutil.copyfile(DATA.parents[1] / "tool_library.json", lib)
    s = JobStore(str(tmp_path / "jobs"), LibraryService(str(lib)))
    j = s.create("a", "gcode")
    dest, _ = s.input_target(j["id"], "gcode", "a.nc")
    dest.write_bytes(NC)
    s.register_input(j["id"], "gcode", dest, "a.nc", len(NC))
    staged, name, _ = s.stage_for_sd(j["id"])
    s.record_upload(j["id"], {"ts": 0, "file": name, "remote": "/sd/gcodes/" + name, "status": "uploading"})
    s.on_hub_event({"type": "upload_unknown", "file": name, "controller_busy": True})
    s.on_hub_event({"type": "upload_done", "file": name})
    assert s.get(j["id"])["uploads"][-1]["status"] == "done"


def test_stale_uploading_entries_and_staging_recovered_on_restart(tmp_path):
    lib = tmp_path / "lib.json"
    shutil.copyfile(DATA.parents[1] / "tool_library.json", lib)
    s = JobStore(str(tmp_path / "jobs"), LibraryService(str(lib)))
    j = s.create("a", "gcode")
    s.record_upload(j["id"], {"ts": 0, "file": "a.nc", "remote": "/sd/gcodes/a.nc", "status": "uploading"})
    old = s.staging_dir / "old.nc"
    s.staging_dir.mkdir(exist_ok=True)
    old.write_text("x")
    os.utime(old, (1, 1))
    s2 = JobStore(str(tmp_path / "jobs"), LibraryService(str(lib)))
    assert s2.get(j["id"])["uploads"][-1]["status"] == "unknown"
    assert not old.exists()
    s2.delete(j["id"])  # no longer blocked by the stale entry


def test_send_names_unique_across_jobs_in_staging(tmp_path):
    lib = tmp_path / "lib.json"
    shutil.copyfile(DATA.parents[1] / "tool_library.json", lib)
    s = JobStore(str(tmp_path / "jobs"), LibraryService(str(lib)))
    names = set()
    for _ in range(2):
        j = s.create("same", "gcode")
        dest, _ = s.input_target(j["id"], "gcode", "a.nc")
        dest.write_bytes(NC)
        s.register_input(j["id"], "gcode", dest, "a.nc", len(NC))
        _, name, _ = s.stage_for_sd(j["id"])
        names.add(name)
    assert len(names) == 2


def test_input_upload_refused_while_generating(tmp_path):
    async def main():
        async with Env(tmp_path / "e") as env:
            job = await env.call("POST", "/api/jobs", {"name": "p", "type": "pcb"}, expect=201)
            jid = job["id"]
            await env.upload(jid, "front", DATA / "test-F_Cu.gbr")
            front = env.store.root / jid / "input" / "front.gbr"
            before = front.read_bytes()
            env.store.begin_generate(jid, {"tools": {}, "drills_available": None, "options": {}})
            j = await env.upload(jid, "front", DATA / "test-Edge_Cuts.gbr", expect=409)
            assert j["error"] == "busy"
            assert front.read_bytes() == before  # input under pcb2gcode untouched
            assert not [p for p in (env.store.root / jid / "input").iterdir() if p.name.endswith(".part")]

    run(main())


def test_register_input_rechecks_generating_and_deleted(tmp_path):
    lib = tmp_path / "lib.json"
    shutil.copyfile(DATA.parents[1] / "tool_library.json", lib)
    s = JobStore(str(tmp_path / "jobs"), LibraryService(str(lib)))
    j = s.create("a", "pcb")
    dest, orig = s.input_target(j["id"], "front", "x.gbr")  # validated while draft ...
    tmp = dest.parent / ".upload-x.part"
    tmp.write_bytes((DATA / "test-F_Cu.gbr").read_bytes())
    s.register_input(j["id"], "front", dest, orig, 1, tmp=str(tmp))
    dest2, _ = s.input_target(j["id"], "outline", "o.gbr")
    s.begin_generate(j["id"], {"tools": {}, "drills_available": None, "options": {}})  # ... then generation starts
    tmp2 = dest.parent / ".upload-y.part"
    tmp2.write_bytes(b"G04*")
    try:
        s.register_input(j["id"], "outline", dest2, "o.gbr", 4, tmp=str(tmp2))
        raise AssertionError("must refuse")
    except core.ActionError as e:
        assert e.code == "busy" and e.status == 409
    assert not dest2.exists()
    # deleted while streaming -> 404, never an OSError / 500
    meta = json.loads((s.root / j["id"] / "meta.json").read_text())
    meta["status"] = "draft"
    (s.root / j["id"] / "meta.json").write_text(json.dumps(meta))
    s._generating.discard(j["id"])  # the (simulated) worker finished
    s.delete(j["id"])
    try:
        s.register_input(j["id"], "outline", dest2, "o.gbr", 4, tmp=str(tmp2))
        raise AssertionError("must refuse")
    except core.ActionError as e:
        assert e.code == "job_not_found" and e.status == 404


def test_newer_input_invalidates_running_generation(tmp_path, monkeypatch):
    import carvera_web.jobs as jobs_mod

    def fake_generate(*a, **k):  # no pcb2gcode run needed; any failure/success is overridden
        raise jobs_mod.PcbCamError("stub")

    monkeypatch.setattr(jobs_mod, "generate_job", fake_generate)
    lib = tmp_path / "lib.json"
    shutil.copyfile(DATA.parents[1] / "tool_library.json", lib)
    s = JobStore(str(tmp_path / "jobs"), LibraryService(str(lib)))
    j = s.create("a", "pcb")
    dest, orig = s.input_target(j["id"], "front", "f.gbr")
    shutil.copyfile(DATA / "test-F_Cu.gbr", dest)
    s.register_input(j["id"], "front", dest, orig, 1)
    s.begin_generate(j["id"], {"tools": {}, "drills_available": None, "options": {}})
    # an input revision newer than the one generation started with (whatever the path)
    meta = json.loads((s.root / j["id"] / "meta.json").read_text())
    meta["input_rev"] += 1
    (s.root / j["id"] / "meta.json").write_text(json.dumps(meta))
    res = s.run_generate(j["id"])
    assert res["status"] == "draft" and res["result"] is None
    assert res["error"]["code"] == "stale_inputs" and res["ready"] is False


def test_delete_job_while_input_streams_gives_404_not_500(tmp_path):
    async def main():
        async with Env(tmp_path / "e") as env:
            job = await env.call("POST", "/api/jobs", {"name": "p", "type": "pcb"}, expect=201)
            jid = job["id"]
            deleted = {}

            async def body():
                yield b"G04 first chunk*\n" * 100
                await asyncio.sleep(0.3)  # handler has validated the job and is streaming now
                async with aiohttp.ClientSession() as sess:
                    async with sess.delete(env.origin + "/api/jobs/" + jid, data="{}", headers=env.headers()) as r:
                        deleted["status"] = r.status
                yield b"G04 second chunk*\n" * 100

            mp = aiohttp.MultipartWriter("form-data")
            part = mp.append(body())
            part.set_content_disposition("form-data", name="file", filename="front.gbr")
            r = await env.client.post("/api/jobs/%s/files/front" % jid, data=mp,
                                      headers=env.headers(json_body=False))
            j = await r.json()
            assert deleted["status"] == 200
            assert r.status == 404, (r.status, j)
            assert j["error"] == "job_not_found"
            assert not (env.store.root / jid).exists()

    run(main())
