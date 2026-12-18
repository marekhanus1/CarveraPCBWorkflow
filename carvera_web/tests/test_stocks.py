"""Reused copper-clad stock (cuprextit): evidence file, job stock modes, used areas after a machine run."""

import asyncio
import shutil
import time

import pytest

from carvera_web.stock_store import StockStore

from .helpers import DATA, Env, run

needs_pcb2gcode = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")
TEST_FILES = [(DATA / "test-F_Cu.gbr", "test-F_Cu.gbr"), (DATA / "test-Edge_Cuts.gbr", "test-Edge_Cuts.gbr"),
              (DATA / "test-PTH.drl", "test-PTH.drl")]
JOB = "20260101-000000-abcdef"


def area(x0, y0, x1, y1, label="a"):
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1, "kind": "board", "label": label}


# ---- StockStore ---------------------------------------------------------------------------------
def test_store_create_list_retire_delete(tmp_path):
    st = StockStore(tmp_path / "stocks.json")
    assert st.list() == [] and st.default_size() == {"w": 160.0, "h": 100.0, "t": 1.6}
    a = st.create({"w": 100, "h": 160})
    b = st.create({"name": "  Zbytek  ", "w": 80, "h": 50, "t": 1.0})
    assert a["name"] == "Cuprextit 1" and b["name"] == "Zbytek" and a["free_pct"] == 100.0
    st.update(a["id"], {"status": "retired"})
    lst = st.list()
    assert [s["id"] for s in lst] == [b["id"], a["id"]] and lst[1]["status"] == "retired" and lst[1]["retired_at"]
    st.delete(b["id"])
    assert [s["id"] for s in st.list()] == [a["id"]]
    with pytest.raises(Exception):
        st.create({"w": 0, "h": 10})
    with pytest.raises(Exception):
        st.update(a["id"], {"status": "gone"})


def test_store_record_run_new_used_maybe(tmp_path):
    st = StockStore(tmp_path / "stocks.json")
    plan = {"mode": "new", "stock": {"w": 100, "h": 160}, "areas": [area(0, 0, 50, 80)]}
    # aborted run of a job on a new stock: a new record with a "maybe" area
    r = st.record_run(plan, job_id=JOB, job_name="Blink", program_rev=5.0, run_id="r1", result="aborted")
    assert r["name"] == "Cuprextit 1" and r["origin"] == {"job_id": JOB, "program_rev": 5.0}
    assert [(a["status"], a["result"], a["job_name"]) for a in r["areas"]] == [("maybe", "aborted", "Blink")]
    assert r["free_pct"] == 75.0 and r["maybe"] == 1
    # the same run published again (alarm upgrade) – same area, no duplicate
    r = st.record_run(plan, job_id=JOB, job_name="Blink", program_rev=5.0, run_id="r1", result="alarm")
    assert len(r["areas"]) == 1 and r["areas"][0]["result"] == "alarm"
    # completed re-run of the same program: the same record, the area becomes "used"
    r = st.record_run(plan, job_id=JOB, job_name="Blink", program_rev=5.0, run_id="r2", result="completed")
    assert len(st.list()) == 1 and [a["status"] for a in r["areas"]] == ["used"]
    # never downgraded
    r = st.record_run(plan, job_id=JOB, job_name="Blink", program_rev=5.0, run_id="r3", result="aborted")
    assert [a["status"] for a in r["areas"]] == ["used"]
    # another job continues on it ("used" mode)
    sid = r["id"]
    r = st.record_run({"mode": "used", "stock_id": sid, "areas": [area(60, 0, 90, 30, "b")]},
                      job_id="20260102-000000-abcdef", job_name="Druhý", program_rev=7.0, run_id="r4", result="completed")
    assert len(r["areas"]) == 2 and r["jobs"] == 2
    # a running / unknown result does nothing; a missing stock is skipped
    assert st.record_run(plan, job_id=JOB, job_name="x", program_rev=1, run_id="r", result="running") is None
    assert st.record_run({"mode": "used", "stock_id": "20200101-000000-0000", "areas": []}, job_id=JOB,
                         job_name="x", program_rev=1, run_id="r", result="completed") is None


def test_store_confirm_and_remove_area_not_resurrected(tmp_path):
    st = StockStore(tmp_path / "stocks.json")
    s = st.create({"w": 100, "h": 160})
    plan = {"mode": "used", "stock_id": s["id"], "areas": [area(0, 0, 10, 10), area(20, 0, 30, 10)]}
    r = st.record_run(plan, job_id=JOB, job_name="j", program_rev=1.0, run_id="r1", result="aborted")
    a1, a2 = r["areas"]
    r = st.set_area(s["id"], a1["id"], "used")
    assert r["areas"][0]["status"] == "used"
    r = st.remove_area(s["id"], a2["id"])
    assert [a["id"] for a in r["areas"]] == [a1["id"]]
    # the same run published again does not bring the removed area back
    r = st.record_run(plan, job_id=JOB, job_name="j", program_rev=1.0, run_id="r1", result="alarm")
    assert [a["id"] for a in r["areas"]] == [a1["id"]]
    with pytest.raises(Exception):
        st.set_area(s["id"], "a99", "used")


def test_store_survives_broken_file(tmp_path):
    p = tmp_path / "stocks.json"
    p.write_text("{not json")
    st = StockStore(p)
    assert st.list() == []
    st.create({"w": 50, "h": 50})
    assert len(st.list()) == 1


# ---- jobs on a reused stock (HTTP) -------------------------------------------------------------
async def _job(env, name="Deska"):
    job = await env.post_files("/api/jobs", TEST_FILES, fields={"name": name})
    return job["id"]


def _occupy(env, sid, rect, job_id=JOB, result="completed"):
    return env.store.stocks.record_run({"mode": "used", "stock_id": sid, "areas": [area(*rect, label="stará")]},
                                       job_id=job_id, job_name="Minule", program_rev=1.0, run_id="r-" + job_id,
                                       result=result)


def test_new_stock_default_size_only_when_none(tmp_path):
    """Default 160 x 100 (landscape) only fills a missing size: a typed size or an older job's saved stock stays."""
    async def main():
        async with Env(tmp_path) as env:
            st = StockStore(tmp_path / "s.json")
            assert st.create({})["w"] == 160.0 and st.create({})["h"] == 100.0
            jid = await _job(env)
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock": {"w": 100, "h": 70}})
            job = await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock_mode": "new"})
            assert job["stock"] == {"w": 100.0, "h": 70.0}
            job = await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock_mode": "new", "stock": {"w": 100, "h": 160}})
            assert job["stock"] == {"w": 100.0, "h": 160.0}
            jid2 = await _job(env, "Druhá")
            assert (await env.call("GET", "/api/jobs/" + jid2))["stock"] is None  # no stock forced on a new job
    run(main())


def test_job_stock_modes_and_layout_check(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            jid = await _job(env)
            job = await env.call("GET", "/api/jobs/" + jid)
            assert job["stock_mode"] is None and job["stock_info"] is None and job["stock_problem"] is None
            # "Nový cuprextit": the default size 160 x 100 (landscape) when the job has none
            job = await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock_mode": "new"})
            assert job["stock_mode"] == "new" and job["stock"] == {"w": 160.0, "h": 100.0}
            # continue on a used stock: its size, areas of other jobs are obstacles
            s = (await env.call("POST", "/api/stocks", {"w": 120, "h": 90}, expect=201))
            _occupy(env, s["id"], (0, 0, 40, 40))
            job = await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock_mode": "used", "stock_id": s["id"]})
            assert job["stock"] == {"w": 120.0, "h": 90.0} and job["stock_id"] == s["id"]
            info = job["stock_info"]
            assert info["mode"] == "used" and info["name"] == s["name"] and info["areas"][0]["own"] is False
            assert info["free_pct"] == pytest.approx(85.2, abs=0.1)
            codes = [m["code"] for m in job["layout_messages"] if m["level"] == "error"]
            assert codes == ["board_on_used_area"]  # the board sits at 0,0 on the used corner
            # the stock size of a used stock is fixed
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock": {"w": 50, "h": 50}}, expect=409)
            # the same size is fine (the layout editor always sends it)
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock": {"w": 120, "h": 90}})
            # auto arrange keeps the used corner free
            job = await env.call("POST", "/api/jobs/%s/layout/auto" % jid, {})
            assert job["fits"] is True
            assert not [m for m in job["layout_messages"] if m["level"] == "error"]
            p = job["boards"][0]["placement"]
            assert p["x"] >= 40 or p["y"] >= 40
            # more copies go around the used area too
            job = await env.call("POST", "/api/jobs/%s/boards/b1/copies" % jid, {"count": 4})
            assert not [m for m in job["layout_messages"] if m["level"] == "error"], job["layout_messages"]
            # retired stock / unknown stock
            await env.call("POST", "/api/stocks/" + s["id"], {"status": "retired"})
            job = await env.call("GET", "/api/jobs/" + jid)
            assert "vyřazený" in job["stock_problem"]
            r = await env.call("POST", "/api/jobs/%s/generate" % jid, {}, expect=409)
            assert r["error"] == "stock_problem"
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock_mode": "used", "stock_id": s["id"]}, expect=409)
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock_mode": "used", "stock_id": "20200101-000000-0000"},
                           expect=404)
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock_mode": "old"}, expect=400)
            # back to no evidence: behaves as before
            job = await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock_mode": None})
            assert job["stock_mode"] is None and job["stock_id"] is None and job["stock_problem"] is None

    run(main())


def test_double_sided_on_used_stock_refused(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            jid = await _job(env)
            s = await env.call("POST", "/api/stocks", {"w": 100, "h": 160}, expect=201)
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock_mode": "used", "stock_id": s["id"]})
            job = await env.call("POST", "/api/jobs/%s/options" % jid, {"double_sided": True})
            assert "Oboustrannou" in job["stock_problem"]

    run(main())


def test_clone_keeps_stock_mode(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            jid = await _job(env)
            s = await env.call("POST", "/api/stocks", {"w": 100, "h": 160}, expect=201)
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock_mode": "used", "stock_id": s["id"]})
            c = await env.call("POST", "/api/jobs/%s/clone" % jid, {}, expect=201)
            assert c["stock_mode"] == "used" and c["stock_id"] == s["id"]

    run(main())


@needs_pcb2gcode
def test_generate_send_and_run_end_records_areas(tmp_path):
    async def main():
        async with Env(tmp_path, fake=False) as env:
            jid = await _job(env, "První")
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock_mode": "new", "stock": {"w": 100, "h": 160}})
            await env.call("POST", "/api/jobs/%s/generate" % jid, {"drills_available": [0.8, 1.0]}, expect=202)
            done = await env.wait_generated(jid)
            assert done["status"] == "ready", done["error"]
            plan = env.store.get(jid)["result"]["stock_plan"]
            assert plan["mode"] == "new" and plan["stock"] == {"w": 100.0, "h": 160.0}
            [a] = plan["areas"]
            assert (a["x0"], a["y0"]) == (0.0, 0.0) and a["x1"] == pytest.approx(21.4)  # 20 mm board + 0.4 + 1
            env.set_idle_connected()
            r = await env.call("POST", "/api/jobs/%s/send" % jid, {})
            # the upload entry keeps the plan; the public job does not show it
            assert "stock_plan" in env.store._read(jid)["uploads"][-1]
            assert "stock_plan" not in (await env.call("GET", "/api/jobs/" + jid))["uploads"][-1]
            # the machine run ends (history event) -> a new stock record with the used area
            env.hub.publish_event("history_run_ended", run={"id": "run1", "job_id": jid, "file": r["file"],
                                                            "result": "completed", "progress_pct": 100})
            for _ in range(50):
                stocks = (await env.call("GET", "/api/stocks"))["stocks"]
                if stocks:
                    break
                await asyncio.sleep(0.05)
            [s] = stocks
            assert s["status"] == "active" and [x["status"] for x in s["areas"]] == ["used"]
            assert s["areas"][0]["job_name"] == "První" and s["free_pct"] < 100

            # a second job continues on it: generated next to the hole, the origin stays the stock corner
            j2 = await _job(env, "Druhý")
            job = await env.call("POST", "/api/jobs/%s/layout" % j2, {"stock_mode": "used", "stock_id": s["id"]})
            assert [m["code"] for m in job["layout_messages"] if m["level"] == "error"] == ["board_on_used_area"]
            await env.call("POST", "/api/jobs/%s/layout/auto" % j2, {})
            await env.call("POST", "/api/jobs/%s/generate" % j2, {"drills_available": [0.8, 1.0]}, expect=202)
            d2 = await env.wait_generated(j2)
            assert d2["status"] == "ready", d2["error"]
            assert d2["result"]["stock_plan"]["stock_id"] == s["id"]
            # it was stopped on the machine -> "maybe"
            r2 = await env.call("POST", "/api/jobs/%s/send" % j2, {})
            assert env.store.on_run_ended({"id": "run2", "job_id": j2, "file": r2["file"], "result": "aborted"})
            s = env.store.stocks.get(s["id"])
            assert sorted(x["status"] for x in s["areas"]) == ["maybe", "used"]
            # a job placed on the area of the first job fails generation (layout check)
            j3 = await _job(env, "Třetí")
            await env.call("POST", "/api/jobs/%s/layout" % j3, {"stock_mode": "used", "stock_id": s["id"]})
            await env.call("POST", "/api/jobs/%s/generate" % j3, {"drills_available": [0.8, 1.0]}, expect=202)
            d3 = await env.wait_generated(j3)
            assert d3["status"] == "error" and d3["error"]["code"] == "validation"
            assert any(m["code"] == "board_on_used_area" for m in d3["error"]["messages"])

    run(main())


def test_run_end_without_plan_does_nothing(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            assert env.store.on_run_ended({"id": "x", "job_id": JOB, "file": "a.nc", "result": "completed"}) is None
            assert env.store.on_run_ended({"id": "x", "file": "", "result": "completed"}) is None
            assert env.store.on_run_ended(None) is None
            assert not env.store.stocks.path.exists()

    run(main())


def test_stock_api_area_actions(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            s = await env.call("POST", "/api/stocks", {"w": 100, "h": 160}, expect=201)
            _occupy(env, s["id"], (0, 0, 10, 10), result="alarm")
            lst = await env.call("GET", "/api/stocks")
            assert lst["default_size"] == {"w": 160.0, "h": 100.0, "t": 1.6} and lst["stocks"][0]["maybe"] == 1
            aid = lst["stocks"][0]["areas"][0]["id"]
            r = await env.call("POST", "/api/stocks/%s/areas/%s" % (s["id"], aid), {"status": "used"})
            assert r["maybe"] == 0
            r = await env.call("DELETE", "/api/stocks/%s/areas/%s" % (s["id"], aid))
            assert r["areas"] == [] and r["free_pct"] == 100.0
            await env.call("POST", "/api/stocks/%s/areas/a1" % s["id"], {"status": "x"}, expect=400)
            await env.call("POST", "/api/stocks/bad", {"name": "x"}, expect=400)
            await env.call("DELETE", "/api/stocks/" + s["id"])
            assert (await env.call("GET", "/api/stocks"))["stocks"] == []

    run(main())


def test_stocks_file_is_inside_the_jobs_root(tmp_path):
    env = Env(tmp_path)
    assert env.store.stocks.path == env.store.root / "stocks.json"
    t0 = time.time()
    env.store.stocks.create({"w": 10, "h": 10})
    assert env.store.stocks.path.stat().st_mtime >= t0 - 1


def test_stock_identity_name_email_older_team_dropped(tmp_path):
    """Stock records carry the hub identity {name, email}; older records with a `team` still load
    (the team is dropped), via the relay the login is used."""
    import json
    from urllib.parse import quote

    p = tmp_path / "stocks.json"
    st = StockStore(p)
    a = st.create({"w": 100, "h": 160}, {"name": "Jana", "team": "Výroba"})
    assert a["created_by"] == {"name": "Jana", "email": None}
    st.record_run({"mode": "used", "stock_id": a["id"], "areas": [area(0, 0, 10, 10)]}, job_id=JOB, job_name="j",
                  program_rev=1.0, run_id="r", result="completed", by={"name": "Petr", "team": "X", "email": "p@example.com"})
    raw = json.loads(p.read_text())
    raw["stocks"][0]["created_by"] = {"name": "Stará", "team": "Výroba"}
    raw["stocks"][0]["areas"][0]["by"] = {"name": "Starý", "team": "Y"}
    p.write_text(json.dumps(raw))
    [s] = StockStore(p).list()
    assert s["created_by"] == {"name": "Stará", "email": None}
    assert s["areas"][0]["by"] == {"name": "Starý", "email": None}

    async def main():
        async with Env(tmp_path / "env") as env:
            r = await env.client.post("/api/stocks", data=json.dumps({"w": 50, "h": 50}), headers=env.relay_headers(
                {"email": "jan.novak@example.com", "name": "Jan Novák"},
                **{"X-CW-User": quote(json.dumps({"name": "Podvodník"}), safe="")}))
            assert r.status == 201
            assert (await r.json())["created_by"] == {"name": "Jan Novák", "email": "jan.novak@example.com"}
            h = env.headers(**{"X-CW-User": quote(json.dumps({"name": "Jana", "team": "Výroba"}), safe="")})
            r = await env.client.post("/api/stocks", data=json.dumps({"w": 50, "h": 50}), headers=h)
            assert (await r.json())["created_by"] == {"name": "Jana", "email": None}

    run(main())
