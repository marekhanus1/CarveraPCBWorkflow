"""ER-09: the job API tells how long the generation has been running (server clock) and how long the
last one took, so the web can show "Generuji G-code… 12 s (minule 18 s)"."""

import json
import shutil
import time

from carvera_web.jobs import JobStore, LibraryService

from .helpers import DATA, Env, run

SEL = {"tools": {}, "drills_available": None, "options": {}}


def _store(tmp_path):
    lib = tmp_path / "lib.json"
    shutil.copyfile(DATA.parents[1] / "tool_library.json", lib)
    return JobStore(str(tmp_path / "jobs"), LibraryService(str(lib)))


def _pcb_job(s):
    j = s.create("a", "pcb")
    dest, orig = s.input_target(j["id"], "front", "f.gbr")
    shutil.copyfile(DATA / "test-F_Cu.gbr", dest)
    s.register_input(j["id"], "front", dest, orig, 1)
    return j["id"]


def test_elapsed_while_generating_and_duration_after(tmp_path, monkeypatch):
    import carvera_web.jobs as jobs_mod

    def fake_generate(*a, **k):
        time.sleep(0.05)
        raise jobs_mod.PcbCamError("stub")

    monkeypatch.setattr(jobs_mod, "generate_job", fake_generate)
    s = _store(tmp_path)
    jid = _pcb_job(s)
    assert "generate_elapsed_s" not in s.get(jid)  # draft: nothing runs
    started = s.begin_generate(jid, SEL)
    assert started["status"] == "generating" and started["generate_elapsed_s"] is not None
    # pretend "Vygenerovat" was clicked 12 s ago
    meta = json.loads((s.root / jid / "meta.json").read_text())
    meta["generate_started"] = time.time() - 12
    (s.root / jid / "meta.json").write_text(json.dumps(meta))
    j = s.get(jid)
    assert 11.5 <= j["generate_elapsed_s"] <= 14
    assert jid in {x["id"] for x in s.list()}
    res = s.run_generate(jid)
    assert res["status"] == "error"
    assert "generate_elapsed_s" not in res
    assert 11.5 <= res["generate_duration_s"] <= 14  # finished - started


def test_stale_generating_job_has_no_elapsed(tmp_path):
    s = _store(tmp_path)
    jid = _pcb_job(s)
    s.begin_generate(jid, SEL)
    s._generating.discard(jid)  # the worker died (no live worker)
    j = s.get(jid)
    assert j["status"] == "error" and j["error"]["code"] == "interrupted"
    assert "generate_elapsed_s" not in j


def test_elapsed_missing_start_time_is_null(tmp_path):
    s = _store(tmp_path)
    jid = _pcb_job(s)
    s.begin_generate(jid, SEL)
    meta = json.loads((s.root / jid / "meta.json").read_text())
    meta.pop("generate_started")
    (s.root / jid / "meta.json").write_text(json.dumps(meta))
    assert s.get(jid)["generate_elapsed_s"] is None
    s._generating.discard(jid)


def test_api_job_shows_elapsed(tmp_path):
    async def main():
        async with Env(tmp_path / "e") as env:
            job = await env.call("POST", "/api/jobs", {"name": "p", "type": "pcb"}, expect=201)
            jid = job["id"]
            await env.upload(jid, "front", DATA / "test-F_Cu.gbr")
            env.store.begin_generate(jid, SEL)
            try:
                j = await env.call("GET", "/api/jobs/" + jid)
                assert j["status"] == "generating"
                assert isinstance(j["generate_elapsed_s"], (int, float)) and j["generate_elapsed_s"] >= 0
                assert isinstance(j["generate_started"], (int, float))
            finally:
                env.store._generating.discard(jid)

    run(main())


def test_job_list_has_input_file_names(tmp_path):
    """The job list searches by input file names: /api/jobs returns `input_files` (sorted, unique)."""
    async def main():
        async with Env(tmp_path / "e") as env:
            pcb = await env.call("POST", "/api/jobs", {"name": "p", "type": "pcb"}, expect=201)
            await env.upload(pcb["id"], "front", DATA / "test-F_Cu.gbr")
            await env.upload(pcb["id"], "outline", DATA / "test-Edge_Cuts.gbr")
            gc = await env.call("POST", "/api/jobs", {"name": "g", "type": "gcode"}, expect=201)
            nc = tmp_path / "prog.nc"
            nc.write_bytes(b"G90\nM30\n")
            await env.upload(gc["id"], "gcode", nc)
            empty = await env.call("POST", "/api/jobs", {"name": "e", "type": "pcb"}, expect=201)
            bad = env.store.root / "20200101-000000-deadbe"
            bad.mkdir()
            (bad / "meta.json").write_text("{broken")
            lst = await env.call("GET", "/api/jobs")
            items = lst["jobs"] if isinstance(lst, dict) else lst
            by = {j["id"]: j for j in items}
            assert by[pcb["id"]]["input_files"] == ["test-Edge_Cuts.gbr", "test-F_Cu.gbr"]
            assert by[gc["id"]]["input_files"] == ["prog.nc"]
            assert by[empty["id"]]["input_files"] == []
            corrupt = [j for j in items if j["status"] == "corrupt"]
            assert corrupt and all(j["input_files"] == [] for j in corrupt)

    run(main())
