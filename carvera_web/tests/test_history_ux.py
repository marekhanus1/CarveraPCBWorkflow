"""History UX fixes (HS-01 period on the run list, HS-02 alarm text / end details, HS-06 job_id filter,
HS-08 drill wear and per-section wear of interrupted runs)."""

import json
from datetime import date

from carvera_web import history

from .helpers import run
from .test_history import T0, StubJobs, _env, _rec, _run_job, items, make

JOB = "20261210-100000-abcdef"

# sections (0-based lines): T1 = 2..5, T2 = 6..8 (incl. the M118 line), T3 = 9..11; 12 lines in total
GCODE3 = """(@FC|TOOL|number=1|name=V-bit|type=vbit|diameter=0.2)
(header)
M6 T1
G1 X10 F100
G1 X20
G1 X30
T2 M6
G1 X40
M118 T3
M6 T3
G1 Z-1
G0 Z5
"""


def _stats3(path):
    return {"tools": [{"number": 1, "name": "V-bit", "cut_length_mm": 1000.0, "plunges": 10},
                      {"number": 2, "name": "Fréza", "cut_length_mm": 200.0, "plunges": 4},
                      {"number": 3, "name": "Vrták 0.8", "cut_length_mm": 0.0, "plunges": 120}],
            "est_time_s": 100}


def test_gcode_sections_and_fractions(tmp_path):
    g = tmp_path / "m.nc"
    g.write_text(GCODE3)
    secs, total = history.gcode_sections(g)
    assert total == 12 and secs == [(1, 2, 6), (2, 6, 9), (3, 9, 12)]
    f = history.tool_fractions(secs, total, 25)  # line 3 of 12
    assert f == {1: 0.25, 2: 0.0, 3: 0.0}
    f = history.tool_fractions(secs, total, 100 * 7.5 / 12)  # in the middle of T2 (lines 6-8)
    assert f[1] == 1.0 and f[2] == 0.5 and f[3] == 0.0
    assert history.tool_fractions(secs, total, None) == {1: 0.0, 2: 0.0, 3: 0.0}


def test_interrupted_run_wears_only_tools_whose_section_started(tmp_path):
    g = tmp_path / "merged.nc"
    g.write_text(GCODE3)
    hub, rec, clock, _ = make(jobs=StubJobs(g), gcode_stats=_stats3)
    clock.t = T0
    _run_job(hub, clock, "deska_20261210-100000.nc", 100)
    _run_job(hub, clock, "deska_20261210-100000.nc", 25, stop=True)  # before the change to T2
    aborted, done = items(rec)
    assert [(t["number"], t["cut_length_mm"], t["plunges"], t["used"]) for t in done["tools"]] == [
        (1, 1000.0, 10, True), (2, 200.0, 4, True), (3, 0.0, 120, True)]
    assert [(t["number"], t["cut_length_mm"], t["plunges"], t["used"]) for t in aborted["tools"]] == [
        (1, 250.0, 2, True), (2, 0.0, 0, False), (3, 0.0, 0, False)]
    st = history.compute_stats(rec.all_runs())
    by = {t["number"]: t for t in st["tools"]}
    assert by[1]["runs"] == 2 and by[2]["runs"] == 1 and by[3]["runs"] == 1  # "used" runs only
    assert by[1]["cut_length_m"] == 1.25 and by[1]["wear_unit"] == "m"
    # no library type: plunges without side cutting = drill, wear = holes
    assert by[3]["wear_unit"] == "holes" and by[3]["holes"] == 120 and by[3]["wear_pct"] is None
    assert by[2]["wear_unit"] == "m" and by[2]["holes"] == 4


def test_program_without_m6_falls_back_to_progress(tmp_path):
    g = tmp_path / "merged.nc"
    g.write_text("G1 X1 F100\nG1 X2\n")
    hub, rec, clock, _ = make(jobs=StubJobs(g), gcode_stats=_stats3)
    clock.t = T0
    _run_job(hub, clock, "deska_20261210-100000.nc", 50, stop=True)
    (r,) = items(rec)
    assert [t["cut_length_mm"] for t in r["tools"]] == [500.0, 100.0, 0.0]
    assert [t["plunges"] for t in r["tools"]] == [5, 2, 60]


def test_drill_wear_limits():
    runs = [dict(_rec(1, "2026-12-01"), tools=[{"number": 3, "name": "D", "cut_length_mm": 0.0, "plunges": 500},
                                               {"number": 4, "name": "D1", "cut_length_mm": 0.0, "plunges": 100},
                                               {"number": 1, "name": "V", "cut_length_mm": 2000.0, "plunges": 50}])]
    limits = {3: {"name": "D", "type": "drill", "depth_mm": -2.0, "wear_limit_m": 4.0, "wear_limit_holes": None},
              4: {"name": "D1", "type": "drill", "depth_mm": -2.0, "wear_limit_m": None, "wear_limit_holes": 400},
              1: {"name": "V", "type": "vbit", "depth_mm": -0.1, "wear_limit_m": 10.0, "wear_limit_holes": None}}
    by = {t["number"]: t for t in history.compute_stats(runs, limits=limits)["tools"]}
    assert by[3]["wear_unit"] == "holes" and by[3]["drilled_m"] == 1.0 and by[3]["wear_pct"] == 25.0
    assert by[4]["wear_pct"] == 25.0 and by[4]["wear_limit_holes"] == 400
    assert by[1]["wear_unit"] == "m" and by[1]["wear_pct"] == 20.0 and by[1]["drilled_m"] is None


def test_wear_limits_reads_type_depth_and_holes(tmp_path):
    lib = tmp_path / "lib.json"
    lib.write_text(json.dumps({"tools": [
        {"id": "d", "number": 3, "name": "Drill", "type": "drill", "depth_mm": -2, "wear_limit_holes": 2000},
        {"id": "v", "number": 1, "name": "V", "type": "vbit", "wear_limit_m": 0}]}))
    _hub, rec, _clock, _ = make(library_path=str(lib))
    assert rec.wear_limits() == {
        3: {"name": "Drill", "type": "drill", "depth_mm": -2.0, "wear_limit_m": None, "wear_limit_holes": 2000},
        1: {"name": "V", "type": "vbit", "depth_mm": None, "wear_limit_m": None, "wear_limit_holes": None}}


# ------------------------------------------------------------------------------ HS-02 end details
BASE = {"ready": True, "connected": True, "playing": False, "state": "Idle", "file": "/sd/gcodes/x.nc",
        "tool": 1, "target_tool": -1, "progress": {"percent": 0}}


def _tick(hub, clock, n, **kw):
    for _ in range(n):
        clock.t += 0.25
        hub.publish(dict(BASE, **kw))


def test_alarm_message_and_waiting_tool_are_stored():
    hub, rec, clock, ended = make()
    hub.publish(BASE)
    clock.t = 1
    hub.publish(dict(BASE, state="Run", playing=True, progress={"percent": 40}))
    clock.t = 2
    hub.publish(dict(BASE, state="Tool", playing=True, target_tool=2, progress={"percent": 40}))
    clock.t = 3
    hub.publish(dict(BASE, state="Alarm", playing=False, alarm_message="ALARM: Fake: limit switch triggered",
                     progress={"percent": 40}))
    _tick(hub, clock, 12, state="Alarm", alarm_message="ALARM: Fake: limit switch triggered",
          progress={"percent": 40})
    (r,) = items(rec)
    assert r["result"] == "alarm" and r["progress_pct"] == 40
    assert r["alarm_message"] == "ALARM: Fake: limit switch triggered"
    assert r["waiting_tool"] == 2
    assert ended[-1]["alarm_message"] == "ALARM: Fake: limit switch triggered"


def test_stop_has_no_alarm_text_and_completed_no_waiting_tool():
    hub, rec, clock, _ = make()
    clock.t = T0
    _run_job(hub, clock, "a.nc", 24, stop=True)
    _run_job(hub, clock, "b.nc", 100)
    b, a = items(rec)
    assert a["result"] == "aborted" and a["alarm_message"] is None and a["waiting_tool"] is None
    assert a["progress_pct"] == 24
    assert b["result"] == "completed" and b["alarm_message"] is None


def test_late_alarm_upgrade_keeps_message():
    hub, rec, clock, _ = make()
    hub.publish(BASE)
    clock.t = 1
    hub.publish(dict(BASE, state="Run", playing=True, progress={"percent": 5}))
    clock.t = 2
    hub.publish_line("Aborted playing or paused file.")
    hub.publish(dict(BASE, playing=False, progress={"percent": 5}))
    clock.t = 3
    hub.publish(dict(BASE, state="Alarm", alarm_message="Hard limit"))
    (r,) = items(rec)
    assert r["result"] == "alarm" and r["alarm_message"] == "Hard limit"


def test_old_records_without_new_fields():
    old = _rec(1, "2026-11-05", "alarm")
    pr = history.public_run(old)
    assert pr["alarm_message"] is None and pr["waiting_tool"] is None
    assert pr["tools"][0]["used"] is None and pr["tools"][0]["plunges"] is None
    st = history.compute_stats([old])
    assert st["tools"][0]["runs"] == 1 and st["tools"][0]["holes"] == 0


# ------------------------------------------------------------------------------ HS-01 / HS-06 list filters
def test_query_history_period_and_job_id():
    runs = [dict(_rec(1, "2026-10-20"), job_id=JOB), _rec(2, "2026-12-01"), dict(_rec(3, "2026-12-05"), job_id=JOB),
            dict(_rec(4, "2026-12-06"), result=None)]
    out = history.query_history(runs, date_from=date(2026, 12, 1), date_to=date(2026, 12, 31))
    assert [i["id"] for i in out["items"]] == ["r4", "r3", "r2"] and out["total"] == 3
    # the same rule as compute_stats (ended runs only there)
    assert history.compute_stats(runs, date(2026, 12, 1), date(2026, 12, 31))["totals"]["runs"] == 2
    assert history.query_history(runs, date_to=date(2026, 11, 30))["total"] == 1
    assert [i["id"] for i in history.query_history(runs, job_id=JOB)["items"]] == ["r3", "r1"]
    assert history.query_history(runs, job_id=JOB, date_from=date(2026, 12, 1))["total"] == 1
    assert history.query_history(runs, date_from=date(2027, 1, 1))["total"] == 0


def test_history_endpoint_period_and_job_id(tmp_path):
    async def go():
        async with _env(tmp_path) as env:
            rec = env.app[history.HISTORY_KEY]
            for r in [dict(_rec(1, "2026-10-20"), job_id=JOB), _rec(2, "2026-12-01"),
                      dict(_rec(3, "2026-12-05"), job_id=JOB)]:
                rec.store.save(r)
            j = await env.call("GET", "/api/history?from=2026-12-01&to=2026-12-31")
            assert [i["id"] for i in j["items"]] == ["r3", "r2"] and j["total"] == 2
            j = await env.call("GET", "/api/history?job_id=" + JOB + "&limit=5")
            assert [i["id"] for i in j["items"]] == ["r3", "r1"] and j["total"] == 2
            assert set(j["items"][0]) >= {"alarm_message", "waiting_tool", "progress_pct", "end_reason",
                                          "connection_lost"}
            j = await env.call("GET", "/api/history?from=2027-01-01")
            assert j == {"items": [], "total": 0}
            for bad in ("job_id=../x", "job_id=20261210-100000-ABCDEF", "job_id=x" * 40,
                        "from=2026-13-01", "to=dnes"):
                j = await env.call("GET", "/api/history?" + bad, expect=400)
                assert j["ok"] is False
    run(go())


def test_fake_alarm_scenario_stores_message(tmp_path):
    async def go():
        async with _env(tmp_path) as env:
            ad = env.adapter
            ad.tool_wait = 1e9
            ad.step(0)
            ad.set_scenario("alarm")  # starts a job that hits an alarm at 30 %
            for _ in range(40):
                ad.step(0.5)
            j = await env.call("GET", "/api/history")
            (it,) = j["items"]
            assert it["result"] == "alarm" and "limit switch" in (it["alarm_message"] or "")
    run(go())


# ------------------------------------------------------------------------------ HS-04
def test_unfinished_total_and_filter():
    runs = [_rec(1, "2026-12-01"), _rec(2, "2026-12-02", "aborted"), _rec(3, "2026-12-03", "aborted"),
            _rec(4, "2026-12-04", "alarm"), _rec(5, "2026-12-05", "disconnected"),
            dict(_rec(6, "2026-12-06"), result=None)]  # running: neither in stats nor "unfinished"
    t = history.compute_stats(runs)["totals"]
    assert t["runs"] == 5 and t["completed"] == 1 and t["unfinished"] == 4
    assert t["completed"] + t["unfinished"] == t["runs"]  # the tiles add up (disconnected included)
    out = history.query_history(runs, result="unfinished")
    assert out["total"] == 4 and {i["result"] for i in out["items"]} == {"aborted", "alarm", "disconnected"}


def test_pause_and_tool_wait_totals_capped_by_duration():
    runs = [dict(_rec(1, "2026-12-01", dur=600.0), pause_s=60.0, tool_wait_s=120.0),
            dict(_rec(2, "2026-12-02", dur=100.0), pause_s=150.0, tool_wait_s=50.0),  # bad data: > duration
            _rec(3, "2026-12-03", dur=30.0)]  # older record without the fields
    t = history.compute_stats(runs)["totals"]
    assert t["machine_time_s"] == 730.0
    assert t["pause_s"] == 60.0 + 75.0 and t["tool_wait_s"] == 120.0 + 25.0
    assert t["pause_s"] + t["tool_wait_s"] <= t["machine_time_s"]


def test_tool_state_time_recorded():
    from .test_history import make as _make
    hub, rec, clock, _ = _make()
    base = {"ready": True, "connected": True, "file": "/sd/gcodes/p.nc", "tool": 1}
    hub.publish(dict(base, state="Idle", playing=False))
    clock.t = 1
    hub.publish(dict(base, state="Run", playing=True))
    clock.t = 5
    hub.publish(dict(base, state="Tool", playing=True))
    clock.t = 25
    hub.publish(dict(base, state="Run", playing=True))
    clock.t = 30
    hub.publish(dict(base, state="Pause", playing=True))
    clock.t = 33
    hub.publish(dict(base, state="Tool", playing=True))  # pause -> tool: pause closed, tool wait opened
    clock.t = 40
    hub.publish(dict(base, state="Run", playing=True))
    (r,) = items(rec)
    assert r["tool_wait_s"] == 27.0 and r["pause_s"] == 3.0 and r["pauses"] == 1


def test_endpoint_accepts_unfinished(tmp_path):
    async def go():
        async with _env(tmp_path) as env:
            rec = env.app[history.HISTORY_KEY]
            for r in [_rec(1, "2026-12-01"), _rec(2, "2026-12-02", "alarm"), _rec(3, "2026-12-03", "disconnected")]:
                rec.store.save(r)
            j = await env.call("GET", "/api/history?result=unfinished")
            assert sorted(i["id"] for i in j["items"]) == ["r2", "r3"]
            st = await env.call("GET", "/api/stats")
            assert st["totals"]["unfinished"] == 2 and "pause_s" in st["totals"] and "tool_wait_s" in st["totals"]
    run(go())
