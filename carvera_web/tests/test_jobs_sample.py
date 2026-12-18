"""FT-02: "Vyzkoušet na ukázkové desce" – POST /api/jobs/sample copies fixed files of the repository
(carvera_web/sample/blink: a KiCad project with a GND copper pour, exported like the Help says)."""

import shutil

import pytest

from carvera_web import jobs as jobs_mod

from .helpers import Env, run

needs_pcb2gcode = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")


def test_sample_is_the_kicad_project_not_the_importer_fixture():
    assert jobs_mod.SAMPLE_DIR.name == "blink" and "tests" not in jobs_mod.SAMPLE_DIR.parts
    assert (jobs_mod.SAMPLE_DIR / "blink.kicad_pcb").is_file() and (jobs_mod.SAMPLE_DIR / "blink.kicad_pro").is_file()
    assert all((jobs_mod.SAMPLE_DIR / n).is_file() for n in jobs_mod.SAMPLE_FILES)
    # exported with the recommended settings: no X2 attributes (%TF/%TA/%TO), no drill marks (clear
    # polarity), Excellon in mm / decimal, the slot as G85
    front = (jobs_mod.SAMPLE_DIR / "blink-F_Cu.gbr").read_text()
    assert "%TF" not in front and "%TA" not in front and "%TO" not in front and "%LPC" not in front
    for n in ("blink-PTH.drl", "blink-NPTH.drl"):
        t = (jobs_mod.SAMPLE_DIR / n).read_text()
        assert "METRIC" in t and "decimal" in t
    assert "G85" in (jobs_mod.SAMPLE_DIR / "blink-NPTH.drl").read_text()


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
            assert (round(b["size"]["w"], 2), round(b["size"]["h"], 2)) == (20.0, 15.0)
            ds = {d["diameter"]: d for d in job["drill_sizes"]}
            assert sorted(ds) == [0.8, 1.0, 3.2] and ds[1.0].get("slots") == 1  # 0.8 / 1.0 THT, 3.2 hole, 2 x 1 slot
            # the input check is clean: copper pour (no no_copper_pour), no copper past the outline,
            # every hole on copper – only infos (origin shift, board size)
            assert isinstance(b["checks"], list) and b["checks"]
            assert all(c["level"] == "info" for c in b["checks"]), b["checks"]
            assert "board_size" in {c["code"] for c in b["checks"]}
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


@needs_pcb2gcode
def test_sample_generates_one_program(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.call("POST", "/api/jobs/sample", {}, expect=201)
            await env.call("POST", "/api/jobs/%s/generate" % job["id"], {}, expect=202)
            done = await env.wait_generated(job["id"], timeout=120)
            assert done["status"] == "ready", done["error"]
            [out] = done["outputs"]
            assert out["file"] == "merged.nc"
            assert not [m for m in done["result"]["messages"] if m["level"] != "info"], done["result"]["messages"]

    run(main())
