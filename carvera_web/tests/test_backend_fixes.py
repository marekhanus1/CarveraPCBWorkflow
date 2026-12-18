"""Regression tests for the backend review findings H1, H2, M1, M2, L1, L6, L7, L8 and the
snapshot/API contract additions (job list order, /api/info, library `number`, static caching,
bug report auto-link)."""

import asyncio
import json
import os
import shutil
import threading
import time
import zipfile
from pathlib import Path

import aiohttp
import pytest

from carvera_web import core, server
from carvera_web.bugreport import BugReportStore
from carvera_web.jobs import STAGING_DIR, JobStore, LibraryService, parse_gcode_tools

from .helpers import DATA, Env, free_port, run

NC = b"(@FC|TOOL|number=1|name=V-bit|type=vbit|diameter=0.2)\nG90\nT1 M6\nM30\n"


def _store(tmp_path) -> JobStore:
    lib = tmp_path / "lib.json"
    if not lib.exists():
        shutil.copyfile(DATA.parents[1] / "tool_library.json", lib)
    return JobStore(str(tmp_path / "jobs"), LibraryService(str(lib)))


def _gcode_job(s: JobStore, name: str) -> str:
    j = s.create(name, "gcode")
    dest, _ = s.input_target(j["id"], "gcode", "a.nc")
    dest.write_bytes(NC)
    s.register_input(j["id"], "gcode", dest, "a.nc", len(NC))
    return j["id"]


# ------------------------------------------------------------------ H1 SD name collisions
def test_h1_names_unique_across_jobs_same_second_and_transliterated(tmp_path):
    s = _store(tmp_path)
    ids = [_gcode_job(s, "Плата"), _gcode_job(s, "Схема"), _gcode_job(s, "基板"), _gcode_job(s, "基板")]
    names = []
    for jid in ids:
        staged, name, info = s.stage_for_sd(jid)
        s.record_upload(jid, {"ts": time.time(), "file": name, "remote": "/sd/gcodes/" + name, "status": "uploading"})
        s.on_hub_event({"type": "upload_done", "file": name})  # Controller done -> staged file removed
        assert not staged.exists() and info["size"] == len(NC)
        names.append(name)
    assert len(set(names)) == 4
    assert names[0].startswith("Plata_") and names[1].startswith("Skhema_")
    assert names[2].startswith(ids[2] + "_") and names[3].startswith(ids[3] + "_")
    # seconds in the time stamp: <stem>_YYYYMMDD-HHMMSS.nc
    assert len(names[0].split("_")[-1]) == len("20261216-090507.nc")


def test_h1_global_uniqueness_survives_restart_and_staging_cleanup(tmp_path):
    s = _store(tmp_path)
    a = _gcode_job(s, "same")
    _, n1, _ = s.stage_for_sd(a)
    s.record_upload(a, {"ts": 1, "file": n1, "remote": "/sd/gcodes/" + n1, "status": "uploading"})
    s.on_hub_event({"type": "upload_done", "file": n1})
    s2 = _store(tmp_path)  # restart: index rebuilt from meta.json
    b = _gcode_job(s2, "same")
    _, n2, _ = s2.stage_for_sd(b)
    assert n2 != n1


def test_h1_event_matches_only_open_entry_newest_first(tmp_path):
    """Two jobs with an entry of the same SD name (legacy minute names): a finished entry must not
    swallow the event of the new upload -> the new job does not stay "uploading" / undeletable."""
    s = _store(tmp_path)
    a, b = _gcode_job(s, "a"), _gcode_job(s, "b")
    s.record_upload(a, {"ts": 1, "file": "x_20261216-0905.nc", "remote": "/sd/gcodes/x_20261216-0905.nc",
                        "status": "done"})
    s.record_upload(b, {"ts": 2, "file": "x_20261216-0905.nc", "remote": "/sd/gcodes/x_20261216-0905.nc",
                        "status": "uploading"})
    s._upload_index["x_20261216-0905.nc"] = a  # worst case: the index points at the old job
    s._upload_index.pop("x_20261216-0905.nc")  # -> fallback scan over all jobs
    s.on_hub_event({"type": "upload_done", "file": "x_20261216-0905.nc"})
    assert [u["status"] for u in s.get(b)["uploads"]] == ["done"]
    assert [u["status"] for u in s.get(a)["uploads"]] == ["done"]
    s.delete(b)


def test_h1_api_two_cyrillic_jobs_sent_and_deletable(tmp_path):
    async def main():
        async with Env(tmp_path / "e", fake=True) as env:
            env.set_idle_connected()
            ids, files = [], []
            for name in ("Плата", "Схема"):
                job = await env.call("POST", "/api/jobs", {"name": name, "type": "gcode"}, expect=201)
                nc = tmp_path / "x.nc"
                nc.write_bytes(NC)
                await env.upload(job["id"], "gcode", nc)
                r = await env.call("POST", "/api/jobs/%s/send" % job["id"], {})
                env.adapter.step(0)  # upload confirmed
                ids.append(job["id"])
                files.append(r["file"])
            assert len(set(files)) == 2
            for jid in ids:
                job = await env.call("GET", "/api/jobs/" + jid)
                assert [u["status"] for u in job["uploads"]] == ["done"]
                await env.call("DELETE", "/api/jobs/" + jid)

    run(main())


# ------------------------------------------------------------------ H2 ReDoS / blocking
def test_h2_header_parser_linear_on_pathological_lines(tmp_path):
    p = tmp_path / "r.nc"
    p.write_bytes(("(@FC|TOOL|number=1|name=a" + " " * 50000 + "x\n").encode() * 2
                  + b"(@FC|TOOL|number=2|name=ok)\n")
    t = time.perf_counter()
    tools = parse_gcode_tools(p)
    assert time.perf_counter() - t < 0.5
    assert [x["number"] for x in tools] == [2]  # over-long lines skipped, parsing continues
    big = tmp_path / "big.nc"  # one 20 MB line without a newline: bounded read
    big.write_bytes(b"(" + b")" * 20_000_000)
    t = time.perf_counter()
    assert parse_gcode_tools(big) == []
    assert time.perf_counter() - t < 0.5
    fus = tmp_path / "f.nc"
    fus.write_bytes(b"(T1 D=6. " + b") " * 400 + b"- flat end mill)\n(@FC|TOOL|number=3|name=n)  \n")
    assert [x["number"] for x in parse_gcode_tools(fus)] == [1, 3]


def test_h2_upload_parsing_does_not_block_event_loop(tmp_path, monkeypatch):
    import carvera_web.jobs as jobs_mod

    real = jobs_mod.parse_gcode_tools
    started = threading.Event()

    def slow(path, *a, **k):
        started.set()
        time.sleep(1.0)
        return real(path, *a, **k)

    monkeypatch.setattr(jobs_mod, "parse_gcode_tools", slow)

    async def main():
        async with Env(tmp_path / "e", fake=True) as env:
            job = await env.call("POST", "/api/jobs", {"name": "x", "type": "gcode"}, expect=201)
            nc = tmp_path / "x.nc"
            nc.write_bytes(NC)
            up = asyncio.ensure_future(env.upload(job["id"], "gcode", nc))
            while not started.is_set():
                await asyncio.sleep(0.01)
            t = time.perf_counter()
            await env.call("GET", "/api/state")
            assert time.perf_counter() - t < 0.5  # loop free while the file is parsed
            await env.call("GET", "/api/jobs")  # listing does not wait for the store lock either
            assert time.perf_counter() - t < 0.5
            await up

    run(main())


# ------------------------------------------------------------------ M1 stuck generating / uploading
def test_m1_final_write_failure_does_not_leave_generating(tmp_path, monkeypatch):
    import carvera_web.jobs as jobs_mod

    s = _store(tmp_path)
    j = s.create("a", "pcb")
    dest, orig = s.input_target(j["id"], "front", "x.gbr")
    dest.write_bytes((DATA / "test-F_Cu.gbr").read_bytes())
    s.register_input(j["id"], "front", dest, orig, 1)
    s.begin_generate(j["id"], {"tools": {}, "drills_available": None, "options": {}})
    monkeypatch.setattr(jobs_mod, "generate_job", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    real_write = s._write
    calls = {"n": 0}

    def failing_write(meta):
        calls["n"] += 1
        raise OSError("disk full")

    monkeypatch.setattr(s, "_write", failing_write)
    with pytest.raises(OSError):
        s.run_generate(j["id"])
    monkeypatch.setattr(s, "_write", real_write)
    # meta.json still says "generating", but no live worker -> shown as error, job editable/deletable
    assert json.loads((s.root / j["id"] / "meta.json").read_text())["status"] == "generating"
    got = s.get(j["id"])
    assert got["status"] == "error" and got["error"]["code"] == "interrupted"
    assert [x["status"] for x in s.list()] == ["error"]
    s.begin_generate(j["id"], {"tools": {}, "drills_available": None, "options": {}})  # not "busy"
    s._generating.discard(j["id"])
    s.delete(j["id"])


def test_m1_generate_exception_sets_error_status(tmp_path, monkeypatch):
    s = _store(tmp_path)
    j = s.create("a", "pcb")
    dest, orig = s.input_target(j["id"], "front", "x.gbr")
    dest.write_bytes(b"G04*")
    s.register_input(j["id"], "front", dest, orig, 1)
    s.begin_generate(j["id"], {"tools": {}, "drills_available": None, "options": {}})
    monkeypatch.setattr(s, "_result_summary", lambda res: (_ for _ in ()).throw(KeyError("x")))
    import carvera_web.jobs as jobs_mod

    monkeypatch.setattr(jobs_mod, "generate_job", lambda *a, **k: object())
    res = s.run_generate(j["id"])  # unexpected error inside pcbcam handling -> recorded as error
    assert res["status"] == "error"
    monkeypatch.setattr(s, "_read", lambda job_id: (_ for _ in ()).throw(RuntimeError("bug")))
    with pytest.raises(RuntimeError):
        s.run_generate(j["id"])
    assert j["id"] not in s._generating


def test_m1_upload_result_write_failure_not_stuck_uploading(tmp_path, monkeypatch):
    s = _store(tmp_path)
    jid = _gcode_job(s, "a")
    _, name, _ = s.stage_for_sd(jid)
    s.record_upload(jid, {"ts": 1, "file": name, "remote": "/sd/gcodes/" + name, "status": "uploading"})
    with pytest.raises(core.ActionError):
        s.delete(jid)  # transfer still expected
    monkeypatch.setattr(s, "_write", lambda meta: (_ for _ in ()).throw(OSError("disk full")))
    s.on_hub_event({"type": "upload_done", "file": name})  # must not raise on the Kivy thread
    monkeypatch.undo()
    assert s.get(jid)["uploads"][-1]["status"] == "done"  # in-memory final status
    s.delete(jid)


def test_m1_send_cleans_staged_file_when_history_write_fails(tmp_path, monkeypatch):
    async def main():
        async with Env(tmp_path / "e", fake=False) as env:
            env.set_idle_connected()
            job = await env.call("POST", "/api/jobs", {"name": "x", "type": "gcode"}, expect=201)
            nc = tmp_path / "x.nc"
            nc.write_bytes(NC)
            await env.upload(job["id"], "gcode", nc)
            monkeypatch.setattr(env.store, "record_upload",
                                lambda *a: (_ for _ in ()).throw(OSError("disk full")))
            j = await env.call("POST", "/api/jobs/%s/send" % job["id"], {}, expect=500)
            assert j["error"] == "internal"
            assert os.listdir(env.store.root / STAGING_DIR) == []
            assert env.adapter.calls == []

    run(main())


# ------------------------------------------------------------------ M2 corrupt meta.json
@pytest.mark.parametrize("content", ['{"id": "%s", "name": "x"', '{"id": "%s"}', "[]", "null", '"x"',
                                     '{"id": "%s", "name": "n", "type": "pcb", "status": "draft", "inputs": [], "uploads": []}',
                                     '{"id": "%s", "name": "n", "type": "gcode", "status": "ready", "inputs": {}, "uploads": [1]}',
                                     '{"id": "other", "name": "n", "type": "pcb", "status": "draft", "inputs": {}}'])
def test_m2_corrupt_meta_startup_list_get_delete(tmp_path, content):
    s = _store(tmp_path)
    good = _gcode_job(s, "good")
    bad = s.create("bad", "pcb")["id"]
    (s.root / bad / "meta.json").write_text(content % bad if "%s" in content else content)
    s2 = _store(tmp_path)  # start-up must not crash (it would take the Controller down)
    lst = s2.list()
    assert {x["id"]: x["status"] for x in lst} == {good: "ready", bad: "corrupt"}
    with pytest.raises(core.ActionError) as e:
        s2.get(bad)
    assert e.value.code == "job_corrupt"
    s2.delete(bad)
    assert not (s2.root / bad).exists()

    async def main():  # and the API: JSON errors, never a plain 500
        async with Env(tmp_path / "e", fake=True) as env:
            jid = (await env.call("POST", "/api/jobs", {"name": "b", "type": "pcb"}, expect=201))["id"]
            (env.store.root / jid / "meta.json").write_text(content % jid if "%s" in content else content)
            lst = await env.call("GET", "/api/jobs")
            assert lst[0]["status"] == "corrupt"
            j = await env.call("GET", "/api/jobs/" + jid, expect=500)
            assert j["error"] == "job_corrupt"
            await env.call("DELETE", "/api/jobs/" + jid)

    run(main())


# ------------------------------------------------------------------ L1 no full copies, streamed ZIP
def test_l1_send_keeps_only_metadata_and_zip_excludes_sd(tmp_path):
    async def main():
        async with Env(tmp_path / "e", fake=False) as env:
            env.set_idle_connected()
            job = await env.call("POST", "/api/jobs", {"name": "x", "type": "gcode"}, expect=201)
            nc = tmp_path / "x.nc"
            nc.write_bytes(NC)
            await env.upload(job["id"], "gcode", nc)
            await env.call("POST", "/api/jobs/%s/send" % job["id"], {})
            d = env.store.root / job["id"]
            assert not (d / "sd").exists()
            (d / "sd").mkdir()  # legacy job with history copies
            (d / "sd" / "old.nc").write_bytes(b"x" * 1000)
            r = await env.get("/api/jobs/%s/zip" % job["id"])
            assert r.headers["Content-Type"] == "application/zip"
            data = await r.read()
            p = tmp_path / "j.zip"
            p.write_bytes(data)
            names = zipfile.ZipFile(p).namelist()
            assert "%s/meta.json" % job["id"] in names and not any("/sd/" in n for n in names)
            for _ in range(50):  # temp file removed right after streaming (handler's finally)
                if not list(env.store.root.glob(".zip-*")):
                    break
                await asyncio.sleep(0.02)
            assert not list(env.store.root.glob(".zip-*"))

    run(main())


# ------------------------------------------------------------------ L6 JSON 500
def test_l6_unexpected_exception_returns_json_500(tmp_path, monkeypatch):
    async def main():
        async with Env(tmp_path / "e", fake=True) as env:
            monkeypatch.setattr(env.store, "list", lambda: (_ for _ in ()).throw(RuntimeError("bug")))
            r = await env.client.get("/api/jobs")
            assert r.status == 500 and r.content_type == "application/json"
            j = await r.json()
            assert j == {"ok": False, "error": "internal", "message": j["message"]}
            assert "bug" not in j["message"]

    run(main())


def test_l6_client_disconnect_logged_without_traceback(tmp_path, caplog):
    @server.handle_errors
    async def h(request):
        raise ConnectionResetError("Connection lost")

    class R:
        method, path = "POST", "/api/jobs/x/files/gcode"

    caplog.set_level("INFO", logger="carvera_web.server")
    resp = asyncio.run(h(R()))
    assert resp.status == 400
    recs = [r for r in caplog.records if "client disconnected" in r.getMessage()]
    assert recs and recs[0].levelname == "INFO" and recs[0].exc_info is None


# ------------------------------------------------------------------ L7 shutdown with open SSE
def test_l7_shutdown_with_open_sse_is_fast(tmp_path):
    port = free_port()
    hub = core.Hub()
    lib = tmp_path / "lib.json"
    shutil.copyfile(DATA.parents[1] / "tool_library.json", lib)
    from carvera_web import security
    from carvera_web.feedback import FeedbackStore

    from .helpers import StubAdapter

    app = server.create_app(hub, StubAdapter(), jobs=JobStore(str(tmp_path / "jobs"), LibraryService(str(lib))),
                            security_cfg=security.SecurityConfig.for_bind("127.0.0.1", port),
                            bugreports=BugReportStore(str(tmp_path / "br"), log_file_fn=lambda: None),
                            feedback_store=FeedbackStore(str(tmp_path / "fb")))
    srv = server.WebServerThread(app, "127.0.0.1", port).start()
    got = threading.Event()

    def client():
        async def c():
            async with aiohttp.ClientSession() as sess:
                async with sess.get("http://127.0.0.1:%d/api/events" % port) as r:
                    async for _ in r.content:
                        got.set()
        try:
            asyncio.run(c())
        except Exception:  # noqa: BLE001
            pass

    th = threading.Thread(target=client, daemon=True)
    th.start()
    assert got.wait(5)
    t = time.perf_counter()
    srv.stop(timeout=3.0)
    assert not srv.thread.is_alive()
    assert time.perf_counter() - t < 2.5


# ------------------------------------------------------------------ L8 bug report limits
def test_l8_bugreports_pruned_to_newest(tmp_path):
    from datetime import datetime, timedelta

    store = BugReportStore(str(tmp_path / "br"), log_file_fn=lambda: None)
    hub = core.Hub()
    s = _store(tmp_path)
    req = store.validate({"description": "x"})
    t0 = datetime(2026, 1, 1)
    for i in range(5):
        store.create(req, hub=hub, jobs=s, adapter=None, now=t0 + timedelta(seconds=i))
    removed = store.prune(max_reports=3)
    assert len(removed) == 2 and len(store.list()) == 3
    names = [x["name"] for x in store.list()]
    assert names[0].startswith("20260101-000004")
    assert store.prune(max_reports=10, max_bytes=1, keep=names[0]) == names[1:]


# ------------------------------------------------------------------ contract additions
def test_job_list_sorted_by_created_desc(tmp_path):
    s = _store(tmp_path)
    ids = [s.create("j%d" % i, "pcb")["id"] for i in range(3)]
    for i, jid in enumerate(ids):  # created order != directory name order
        meta = json.loads((s.root / jid / "meta.json").read_text())
        meta["created"] = [300, 100, 200][i]
        (s.root / jid / "meta.json").write_text(json.dumps(meta))
    assert [x["id"] for x in s.list()] == [ids[0], ids[2], ids[1]]


def test_info_lists_fake_scenarios_and_limits(tmp_path):
    async def main():
        async with Env(tmp_path / "f", fake=True) as env:
            info = await env.call("GET", "/api/info")
            assert {"stop", "disconnect_mid_job", "disconnect_end"} <= set(info["scenarios"])
            assert info["limits"]["gcode_mb"] == 200 and info["limits"]["gerber_mb"] == 20
            for name in ("stop", "disconnect_mid_job", "disconnect_end"):
                assert name in info["scenarios"]
        async with Env(tmp_path / "n", fake=False) as env:
            assert (await env.call("GET", "/api/info"))["scenarios"] == []

    run(main())


def test_static_files_served_no_cache(tmp_path):
    async def main():
        async with Env(tmp_path / "e", fake=True) as env:
            for p in ("/static/app.js", "/static/style.css"):
                r = await env.get(p)
                assert r.headers["Cache-Control"] == "no-cache"
            r = await env.get("/")
            assert r.headers["Cache-Control"] in ("no-store", "no-cache")

    run(main())


def test_library_number_round_trip_and_errors(tmp_path):
    import dataclasses

    import pcbcam

    if "number" not in {f.name for f in dataclasses.fields(pcbcam.Tool)}:
        pytest.skip("pcbcam.Tool has no `number` yet")

    async def main():
        async with Env(tmp_path / "e", fake=True) as env:
            lib = await env.call("GET", "/api/library")
            used = {t.get("number") for t in lib["tools"]}
            free = next(n for n in range(1, 100) if n not in used)
            tool = {"id": "test-em", "name": "Test EM", "type": "endmill", "diameter_mm": 1.0,
                    "spindle_rpm": 10000, "feed_mm_min": 200, "number": free}
            lib = await env.call("POST", "/api/library/tools", tool, expect=201)
            assert next(t for t in lib["tools"] if t["id"] == "test-em")["number"] == free
            free2 = next(n for n in range(free + 1, 100) if n not in used)
            lib = await env.call("PUT", "/api/library/tools/test-em", {"number": str(free2)})
            assert next(t for t in lib["tools"] if t["id"] == "test-em")["number"] == free2
            # missing number -> pcbcam assigns one
            lib = await env.call("POST", "/api/library/tools", dict(tool, id="test-em2", number=None), expect=201)
            assert isinstance(next(t for t in lib["tools"] if t["id"] == "test-em2")["number"], int)
            for bad in (0, 100, 2.5, "x", True):
                j = await env.call("PUT", "/api/library/tools/test-em", {"number": bad}, expect=400)
                assert j["error"] == "invalid_tool" and "1–99" in j["message"]
            dup = next(t["number"] for t in lib["tools"] if t["id"] != "test-em" and t.get("number"))
            j = await env.call("PUT", "/api/library/tools/test-em", {"number": dup}, expect=400)
            assert j["error"] == "invalid_tool" and j["message"]
            j = await env.call("PUT", "/api/library/tools/test-em", {"diameter_mm": -1}, expect=400)
            assert j["error"] == "invalid_tool"

    run(main())


def test_bugreport_auto_links_job_of_selected_file(tmp_path):
    async def main():
        async with Env(tmp_path / "e", fake=True) as env:
            env.set_idle_connected()
            job = await env.call("POST", "/api/jobs", {"name": "auto", "type": "gcode"}, expect=201)
            nc = tmp_path / "x.nc"
            nc.write_bytes(NC)
            await env.upload(job["id"], "gcode", nc)
            await env.call("POST", "/api/jobs/%s/send" % job["id"], {})
            env.adapter.step(0)  # uploaded + selected in the (fake) Controller
            r = await env.call("POST", "/api/bugreport", {"description": "něco"}, expect=201)
            meta = json.loads((env.bugreports.root / r["name"] / "bugreport.json").read_text())
            assert meta["job_id"] == job["id"] and meta["job_auto_linked"] is True
            assert job["id"] in (env.bugreports.root / r["name"] / "report.md").read_text()

    run(main())


def test_tool_number_field_errors_use_the_form_labels():
    """V8b-08: a non-number in a numeric tool field is reported with the label of the form, not the key."""
    from carvera_web import core
    from carvera_web.jobs import _clean_tool

    with pytest.raises(core.ActionError) as e:
        _clean_tool({"diameter_mm": "abc"})
    assert e.value.code == "invalid_tool"
    assert "diameter_mm" not in str(e.value.message) and str(e.value.message).startswith("Průměr [mm] musí být číslo")
    assert _clean_tool({"diameter_mm": "0,8"})["diameter_mm"] == 0.8
