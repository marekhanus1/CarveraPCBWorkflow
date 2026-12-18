"""FT-02: "Vyzkoušet na ukázkové desce" – POST /api/jobs/sample copies fixed files of the repository."""

from carvera_web import jobs as jobs_mod

from .helpers import Env, run


def test_sample_creates_a_job_from_fixed_files(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.call("POST", "/api/jobs/sample", {}, expect=201)
            assert job["name"] == jobs_mod.SAMPLE_JOB_NAME and job["type"] == "pcb"
            [b] = job["boards"]
            assert b["name"] == "blink"
            assert b["files"]["front"]["name"] == "blink-F_Cu.gbr" and b["files"]["outline"]["name"] == "blink-Edge_Cuts.gbr"
            assert b["files"]["back"] is None
            assert sorted(d["kind"] for d in b["files"]["drills"]) == ["npth", "pth"]
            assert b["size"]["w"] > 0 and job["drill_sizes"]
            # the source files stay where they are, no import dir is left behind
            assert all((jobs_mod.SAMPLE_DIR / n).is_file() for n in jobs_mod.SAMPLE_FILES)
            assert not [p for p in env.store.root.iterdir() if p.name.startswith(jobs_mod.IMPORT_PREFIX)]

    run(main())


def test_sample_into_empty_job_only(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.call("POST", "/api/jobs", {"name": "Nový", "type": "pcb", "auto_name": True}, expect=201)
            job = await env.call("POST", "/api/jobs/sample", {"job_id": job["id"]}, expect=201)
            assert len(job["boards"]) == 1 and job["name"] == "blink"
            assert len(env.store.list()) == 1
            # not again into a job with a board, not into a G-code job, no other fields, bad ids
            await env.call("POST", "/api/jobs/sample", {"job_id": job["id"]}, expect=409)
            g = await env.call("POST", "/api/jobs", {"name": "g", "type": "gcode"}, expect=201)
            await env.call("POST", "/api/jobs/sample", {"job_id": g["id"]}, expect=409)
            await env.call("POST", "/api/jobs/sample", {"path": "/etc"}, expect=400)
            await env.call("POST", "/api/jobs/sample", {"job_id": "../x"}, expect=400)
            await env.call("POST", "/api/jobs/sample", {"job_id": "20990101-000000-abcdef"}, expect=404)

    run(main())


def test_sample_missing_on_server(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs_mod, "SAMPLE_DIR", tmp_path / "nowhere")

    async def main():
        async with Env(tmp_path / "e") as env:
            await env.call("POST", "/api/jobs/sample", {}, expect=404)
            assert env.store.list() == []

    run(main())
