"""HS-06: the job list says how many times a job ran on the machine ("runs", "last_run" from the
history recorder), so the UI can show "proběhlo N×" instead of only "připraveno"."""

from carvera_web import history

from .helpers import Env, run
from .test_history import _rec


def _env(tmp_path):
    env = Env(tmp_path)
    if history.HISTORY_KEY not in env.app:
        history.setup_routes(env.app)
    return env


def test_job_list_has_run_counts(tmp_path):
    async def go():
        async with _env(tmp_path) as env:
            a = await env.call("POST", "/api/jobs", {"name": "A", "type": "pcb"}, expect=201)
            b = await env.call("POST", "/api/jobs", {"name": "B", "type": "gcode"}, expect=201)
            rec = env.app[history.HISTORY_KEY]
            rec.store.save(dict(_rec(1, "2026-12-01"), job_id=a["id"]))
            rec.store.save(dict(_rec(2, "2026-12-05", "aborted"), job_id=a["id"], max_pct=24.5))
            rec.store.save(_rec(3, "2026-12-06"))  # a run of a file without a job
            jobs = {j["id"]: j for j in await env.call("GET", "/api/jobs")}
            assert jobs[a["id"]]["runs"] == 2
            last = jobs[a["id"]]["last_run"]
            assert last["result"] == "aborted" and last["progress_pct"] == 24.5
            assert last["started_at"] == history.iso(_rec(2, "2026-12-05")["started_ts"])
            assert jobs[b["id"]]["runs"] == 0 and jobs[b["id"]]["last_run"] is None
            # a running one (no result yet) counts too
            rec.store.save(dict(_rec(4, "2026-12-07"), job_id=b["id"], result=None))
            jobs = {j["id"]: j for j in await env.call("GET", "/api/jobs")}
            assert jobs[b["id"]]["runs"] == 1 and jobs[b["id"]]["last_run"]["result"] == "running"
    run(go())


def test_job_list_survives_a_broken_history(tmp_path):
    async def go():
        async with _env(tmp_path) as env:
            await env.call("POST", "/api/jobs", {"name": "A", "type": "pcb"}, expect=201)
            rec = env.app[history.HISTORY_KEY]

            def boom():
                raise RuntimeError("history down")
            rec.all_runs = boom
            (j,) = await env.call("GET", "/api/jobs")
            assert j["runs"] == 0 and j["last_run"] is None
    run(go())
