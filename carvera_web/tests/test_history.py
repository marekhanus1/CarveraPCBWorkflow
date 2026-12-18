"""Machine run history (carvera_web/history.py): run records from replayed recordings, restart
reconciliation, tool wear, statistics and the GET endpoints (behind security_middleware)."""

import json
import time
from datetime import date, datetime
from pathlib import Path

import pytest

from carvera_web import core, history
from carvera_web.fake_adapter import FakeAdapter

from .helpers import Env, run
from .test_sim_replay import DATA, TICK, Clock, to_snapshot


# ------------------------------------------------------------------------------ helpers
def make(store=None, **kw):
    clock = Clock()
    hub = core.Hub(detector=core.EventDetector(clock=clock), clock=clock)
    store = store if store is not None else history.HistoryStore(None)
    rec = history.HistoryRecorder(store, hub, clock=clock, async_resolve=False, **kw)
    hub.add_listener(rec.on_event)
    hub.add_state_listener(rec.on_state)
    ended = []
    hub.add_listener(lambda e: ended.append(e["run"]) if e["type"] == "history_run_ended" else None)
    return hub, rec, clock, ended


def replay(name, store=None, t0=0.0, tail=5.0, **kw):
    """Feed a recording through a Hub with a recorder (4 Hz like the adapter)."""
    hub, rec, clock, ended = make(store, **kw)
    clock.t = t0
    recs = [json.loads(ln) for ln in (DATA / name).read_text(encoding="utf-8").splitlines() if ln.strip()]
    snap = None
    for r in recs:
        while snap is not None and clock.t + TICK < t0 + r["t"]:
            clock.t += TICK
            hub.publish(snap)
        clock.t = max(clock.t, t0 + r["t"])
        if "vars" in r:
            snap = to_snapshot(r["vars"])
            hub.publish(snap)
        else:
            hub.publish_line(r["line"])
    for _ in range(int(tail / TICK)):
        clock.t += TICK
        hub.publish(snap)
    return hub, rec, ended


def items(rec):
    return history.query_history(rec.all_runs(), limit=500, now=rec.clock())["items"]


T0 = datetime(2026, 12, 10, 10, 0, 0).timestamp()  # local time base for date-dependent tests


# ------------------------------------------------------------------------------ run lifecycle
def test_full_sim_run_completed_then_alarm_with_tool_changes():
    _hub, rec, ended = replay("sim_run_full.jsonl")
    runs = list(reversed(items(rec)))  # oldest first
    assert [r["result"] for r in runs] == ["completed", "alarm"]
    a, b = runs
    assert a["file"] == "pcb_a_short.nc" and b["file"] == "pcb_b_short.nc"
    assert a["tool_changes"] == 4 and b["tool_changes"] == 4
    assert {t["number"] for t in a["tools"]} >= {1, 2, 3, 4}
    assert 205 <= a["duration_s"] <= 210  # job_started 9.1 s -> job_finished 216.3 s
    assert a["progress_pct"] == 100.0
    assert [r["result"] for r in ended] == ["completed", "alarm"]


def test_stop_before_end_is_aborted():
    _hub, rec, ended = replay("e2e_stop_before_end.jsonl")
    (r,) = items(rec)
    assert r["result"] == "aborted" and r["end_reason"] == "stopped"
    assert r["progress_pct"] < 99 and 11 <= r["duration_s"] <= 12.5
    assert ended[0]["id"] == r["id"]


def test_stop_then_estop_stays_aborted_alarm_after_halt_line():
    _hub, rec, _ = replay("sim_hub_run.jsonl")
    runs = list(reversed(items(rec)))
    assert [r["result"] for r in runs] == ["completed", "aborted"]  # E-stop came 8 s after the stop


def test_alarm_during_job_and_late_alarm_upgrade():
    hub, rec, clock, ended = make()
    base = {"ready": True, "connected": True, "playing": False, "state": "Idle", "file": "/sd/gcodes/x.nc",
            "tool": 1, "progress": {"percent": 0}}
    hub.publish(base)
    clock.t = 1
    hub.publish(dict(base, state="Run", playing=True, progress={"percent": 10}))
    clock.t = 2
    hub.publish(dict(base, state="Alarm", playing=False, alarm_message="Limit", progress={"percent": 20}))
    for i in range(12):
        clock.t = 2 + (i + 1) * 0.25
        hub.publish(dict(base, state="Alarm", playing=False, progress={"percent": 20}))
    (r,) = items(rec)
    assert r["result"] == "alarm" and r["progress_pct"] == 20

    # firmware "Aborted playing …" first, Alarm state a moment later -> upgraded to alarm
    clock.t = 10
    hub.publish(dict(base, progress={"percent": 0}))
    clock.t = 11
    hub.publish(dict(base, state="Run", playing=True, progress={"percent": 5}))
    clock.t = 12
    hub.publish_line("Aborted playing or paused file.")
    assert items(rec)[0]["result"] == "aborted"
    clock.t = 13
    hub.publish(dict(base, state="Alarm", playing=False))
    assert items(rec)[0]["result"] == "alarm"
    assert [r["result"] for r in ended][-2:] == ["aborted", "alarm"]


def test_disconnect_mid_job_continues_same_run():
    _hub, rec, _ = replay("e2e_disconnect_mid_job.jsonl")
    (r,) = items(rec)
    assert r["result"] == "completed" and r["connection_lost"] is True
    assert 33 <= r["duration_s"] <= 35


def test_disconnect_end_is_disconnected():
    _hub, rec, _ = replay("e2e_disconnect_end.jsonl")
    (r,) = items(rec)
    assert r["result"] == "disconnected" and r["end_reason"] == "unknown"


def test_back_to_back_jobs_two_runs():
    _hub, rec, _ = replay("e2e_back_to_back.jsonl")
    runs = list(reversed(items(rec)))
    assert [(r["file"], r["result"]) for r in runs] == [("a.nc", "completed"), ("b.nc", "completed")]


def test_pause_counted():
    hub, rec, clock, _ = make()
    base = {"ready": True, "connected": True, "file": "/sd/gcodes/p.nc", "tool": 1}
    hub.publish(dict(base, state="Idle", playing=False))
    clock.t = 1
    hub.publish(dict(base, state="Run", playing=True))
    clock.t = 5
    hub.publish(dict(base, state="Pause", playing=True))
    clock.t = 15
    hub.publish(dict(base, state="Run", playing=True))
    r = items(rec)[0]
    assert r["result"] == "running" and r["pauses"] == 1 and r["pause_s"] == 10.0
    assert r["duration_s"] == 14.0


# ------------------------------------------------------------------------------ persistence / restart
def test_restart_mid_job_continues_open_run(tmp_path):
    store = history.HistoryStore(str(tmp_path))
    hub, rec, clock, _ = make(store)
    clock.t = 100.0
    hub.publish({"ready": True, "connected": True, "state": "Idle", "playing": False, "file": "/sd/gcodes/sim.nc"})
    clock.t = 101.0
    hub.publish({"ready": True, "connected": True, "state": "Run", "playing": True, "file": "/sd/gcodes/sim.nc",
                 "progress": {"percent": 30}})
    hub.publish_event("tool_change_done", tool=2)
    run_id = rec.current["id"]
    # process dies here; a new one replays the recording that starts with the job already playing
    store2 = history.HistoryStore(str(tmp_path))
    assert [r["id"] for r in store2.open_runs()] == [run_id]
    _hub, rec2, _ = replay("e2e_restart_mid_job.jsonl", store=store2, t0=110.0)
    (r,) = items(rec2)
    assert r["id"] == run_id and r["result"] == "completed" and r["tool_changes"] == 1
    assert r["duration_s"] > 20  # counted from the original start (101 s), not from the restart
    assert history.HistoryStore(str(tmp_path)).runs()[0]["result"] == "completed"


def test_restart_idle_closes_open_run_as_disconnected(tmp_path):
    store = history.HistoryStore(str(tmp_path))
    hub, rec, clock, _ = make(store)
    clock.t = 50.0
    hub.publish({"ready": True, "connected": True, "state": "Idle", "playing": False, "file": "a.nc"})
    clock.t = 51.0
    hub.publish({"ready": True, "connected": True, "state": "Run", "playing": True, "file": "a.nc"})
    clock.t = 60.0
    hub.publish({"ready": True, "connected": True, "state": "Run", "playing": True, "file": "a.nc"})
    rec._save(rec.current)  # heartbeat at 60 s
    hub2, rec2, clock2, ended = make(history.HistoryStore(str(tmp_path)))
    clock2.t = 500.0
    hub2.publish({"ready": True, "connected": False, "state": "N/A", "playing": False})
    assert items(rec2)[0]["result"] == "running"  # not decided while not connected
    clock2.t = 501.0
    hub2.publish({"ready": True, "connected": True, "state": "Idle", "playing": False})
    (r,) = items(rec2)
    assert r["result"] == "disconnected" and r["end_reason"] == "unknown"
    assert r["duration_s"] == 9.0  # last saved time (heartbeat), not the restart time
    assert ended and ended[0]["id"] == r["id"]


def test_store_append_only_and_compaction(tmp_path):
    store = history.HistoryStore(str(tmp_path))
    run_ = {"id": "x", "started_ts": 1.0, "result": None}
    for i in range(200):
        run_["tool_changes"] = i
        store.save(run_)
    p = tmp_path / history.HISTORY_FILE
    assert len(p.read_text().splitlines()) == 200
    p.write_text(p.read_text() + "{broken\n")
    s2 = history.HistoryStore(str(tmp_path))
    assert s2.runs()[0]["tool_changes"] == 199
    assert len(p.read_text().splitlines()) == 1  # compacted


def test_memory_store_writes_nothing(tmp_path):
    s = history.HistoryStore(None)
    s.save({"id": "a", "started_ts": 1})
    assert s.path is None and s.runs()[0]["id"] == "a"


# ------------------------------------------------------------------------------ job match + wear
class StubJobs:
    def __init__(self, gcode: Path):
        self.gcode = gcode

    def find_job_by_sd_name(self, name):
        return "20261210-100000-abcd" if name == "deska_20261210-100000.nc" else None

    def get(self, job_id):
        return {"id": job_id, "name": "Deska", "uploaded_by": {"name": "Eva", "team": "R&D"}}  # older meta (team dropped)

    def gcode_path_of(self, meta):
        return self.gcode


GCODE = """(@FC|TOOL|number=1|name=V-bit 0.2 mm|type=vbit|diameter=0.2)
(@FC|TOOL|number=3|name=Drill 0.8 mm|type=drill|diameter=0.8)
M6 T1
G1 X10 F100
M6 T3
G1 Z-1
"""


def _stats(path):
    return {"tools": [{"number": 1, "name": "V-bit 0.2 mm", "cut_length_mm": 2000.0},
                      {"number": 3, "name": "Drill 0.8 mm", "cut_length_mm": 100.0}], "est_time_s": 600}


def _run_job(hub, clock, file, end_pct, stop=False, last_upload=None):
    if last_upload is not None:
        hub.set_last_upload(last_upload)  # what server.send_to_carvera does after the SD upload
    base = {"ready": True, "connected": True, "file": "/sd/gcodes/" + file, "tool": 1}
    hub.publish(dict(base, state="Idle", playing=False))
    clock.t += 1
    hub.publish(dict(base, state="Run", playing=True, progress={"percent": 0}))
    clock.t += 10
    hub.publish(dict(base, state="Run", playing=True, progress={"percent": end_pct}))
    clock.t += 1
    if stop:
        hub.publish_line("Aborted playing or paused file.")
    hub.publish(dict(base, state="Idle", playing=False, progress={"percent": end_pct}))
    for _ in range(25):
        clock.t += 0.25
        hub.publish(dict(base, state="Idle", playing=False, progress={"percent": end_pct}))


def test_wear_from_gcode_stats_completed_and_partial(tmp_path):
    g = tmp_path / "merged.nc"
    g.write_text(GCODE)
    lib = tmp_path / "lib.json"
    lib.write_text(json.dumps({"tools": [{"id": "v", "number": 1, "name": "V-bit 0.2 mm", "wear_limit_m": 10},
                                         {"id": "d", "number": 3, "name": "Drill 0.8 mm"}]}))
    hub, rec, clock, _ = make(jobs=StubJobs(g), gcode_stats=_stats, library_path=str(lib))
    clock.t = T0
    _run_job(hub, clock, "deska_20261210-100000.nc", 100)
    _run_job(hub, clock, "deska_20261210-100000.nc", 50, stop=True)
    runs = items(rec)
    assert [r["result"] for r in runs] == ["aborted", "completed"]
    done = runs[1]
    assert done["job_id"] == "20261210-100000-abcd" and done["job_name"] == "Deska"
    assert done["operator"] == {"name": "Eva", "email": None}
    assert [(t["number"], t["name"], t["cut_length_mm"]) for t in done["tools"]] == [
        (1, "V-bit 0.2 mm", 2000.0), (3, "Drill 0.8 mm", 100.0)]
    assert done["est_time_s"] == 600
    # stopped at 50 % of the file lines = in the middle of the T1 section (lines 2-3 of 0-5): T1 half,
    # T3 (its section never started) nothing and not "used"
    assert [(t["cut_length_mm"], t["used"]) for t in runs[0]["tools"]] == [(1000.0, True), (0.0, False)]
    st = history.compute_stats(rec.all_runs(), limits=rec.wear_limits())
    t1, t3 = st["tools"]
    assert t1 == {"number": 1, "name": "V-bit 0.2 mm", "type": None, "runs": 2, "cut_length_m": 3.0, "holes": 0,
                  "wear_unit": "m", "drilled_m": None, "wear_limit_m": 10.0, "wear_limit_holes": None,
                  "wear_pct": 30.0}
    assert t3["cut_length_m"] == 0.1 and t3["runs"] == 1 and t3["wear_limit_m"] is None and t3["wear_pct"] is None


def test_operator_from_last_upload_and_unknown_file_counts_only():
    hub, rec, clock, _ = make()
    clock.t = T0
    lu = {"name": "Petr", "email": "petr@example.com", "job_id": "j1", "job_name": "Moje deska", "file": "moje_1.nc", "at": "x"}
    _run_job(hub, clock, "moje_1.nc", 100, last_upload=lu)
    _run_job(hub, clock, "jiny.nc", 100, last_upload=lu)  # started from the Controller, not from the hub
    other, mine = items(rec)
    assert mine["operator"] == {"name": "Petr", "email": "petr@example.com"} and mine["job_name"] == "Moje deska"
    assert other["operator"] is None and other["job_id"] is None
    assert all(t["cut_length_mm"] is None for t in other["tools"])


def test_missing_gcode_stats_module_is_tolerated(tmp_path, monkeypatch):
    g = tmp_path / "merged.nc"
    g.write_text(GCODE)
    monkeypatch.setattr(history, "_load_gcode_stats", lambda: None)
    hub, rec, clock, _ = make(jobs=StubJobs(g))
    clock.t = T0
    _run_job(hub, clock, "deska_20261210-100000.nc", 100)
    (r,) = items(rec)
    assert r["result"] == "completed" and [t["number"] for t in r["tools"]] == [1, 3]  # from the header
    assert all(t["cut_length_mm"] is None for t in r["tools"])


# ------------------------------------------------------------------------------ stats + query
def _rec(i, day, result="completed", dur=60.0, name="Eva", team="R&D"):  # team: records of older versions
    ts = datetime.fromisoformat(day + "T12:00:00").timestamp() + i
    return {"id": "r%d" % i, "started_ts": ts, "started_at": history.iso(ts), "ended_ts": ts + dur,
            "ended_at": history.iso(ts + dur), "duration_s": dur, "result": result,
            "operator": {"name": name, "team": team} if name else None,
            "tools": [{"number": 1, "name": "V", "cut_length_mm": 500.0}], "tool_changes": 1}


def test_stats_aggregation_and_date_filter():
    runs = [_rec(1, "2026-11-05"), _rec(2, "2026-11-20", "aborted", 30, "eva", "r&d"),
            _rec(3, "2026-12-01", "alarm", 10, "Jan", ""), _rec(4, "2026-12-02", "disconnected", 5, None),
            dict(_rec(5, "2026-12-03"), result=None)]  # running: not in stats
    st = history.compute_stats(runs)
    assert st["totals"] == {"runs": 4, "completed": 1, "aborted": 1, "alarm": 1, "disconnected": 1,
                            "unfinished": 3, "machine_time_s": 105.0, "pause_s": 0.0, "tool_wait_s": 0.0}
    assert "by_user" not in st and "by_team" not in st  # no per-person aggregation
    assert st["by_month"] == [{"month": "2026-11", "runs": 2, "machine_time_s": 90.0},
                              {"month": "2026-12", "runs": 2, "machine_time_s": 15.0}]
    assert st["tools"][0]["runs"] == 4 and st["tools"][0]["cut_length_m"] == 2.0
    dec = history.compute_stats(runs, date(2026, 12, 1), date(2026, 12, 1))
    assert dec["totals"]["runs"] == 1 and dec["totals"]["alarm"] == 1


def test_query_history_filters_and_paging():
    runs = [_rec(i, "2026-12-0%d" % (i % 9 + 1), name="Eva" if i % 2 else "Jan", team="A" if i % 3 else "B")
            for i in range(1, 9)]
    runs.append(dict(_rec(20, "2026-12-09"), result=None, duration_s=None))
    out = history.query_history(runs, limit=3, offset=0, now=runs[-1]["started_ts"] + 7)
    assert out["total"] == 9 and len(out["items"]) == 3
    first = out["items"][0]
    assert first["result"] == "running" and first["duration_s"] == 7.0
    starts = [i["started_at"] for i in history.query_history(runs, limit=50)["items"]]
    assert starts == sorted(starts, reverse=True)
    assert history.query_history(runs, user="eva")["total"] == 5  # 4 odd + running (Eva)
    runs[0]["operator"] = {"name": "Eva", "email": "eva.x@example.com"}
    assert history.query_history(runs, user="EVA.X@example.com")["total"] == 1  # by e-mail
    assert all("team" not in (i["operator"] or {}) for i in history.query_history(runs, limit=50)["items"])
    assert history.query_history(runs, result="running")["total"] == 1
    assert history.query_history(runs, limit=5, offset=8)["items"][0]["id"] == "r1"


# ------------------------------------------------------------------------------ endpoints
def _env(tmp_path, fake=True):
    env = Env(tmp_path, fake=fake)
    if history.HISTORY_KEY not in env.app:  # until server.create_app calls setup_routes itself
        history.setup_routes(env.app)
    return env


def test_endpoints_shapes(tmp_path):
    async def go():
        async with _env(tmp_path) as env:
            rec = env.app[history.HISTORY_KEY]
            for r in [_rec(1, "2026-11-05"), _rec(2, "2026-12-01", "aborted")]:
                rec.store.save(r)
            j = await env.call("GET", "/api/history?limit=1")
            assert j["total"] == 2 and len(j["items"]) == 1
            it = j["items"][0]
            assert set(it) >= {"id", "job_id", "job_name", "file", "operator", "started_at", "ended_at",
                               "duration_s", "result", "tools", "tool_changes"}
            assert it["id"] == "r2" and it["tools"][0]["number"] == 1
            j = await env.call("GET", "/api/history?result=completed&user=Eva&team=ignored")
            assert [i["id"] for i in j["items"]] == ["r1"]
            st = await env.call("GET", "/api/stats?from=2026-12-01&to=2026-12-31")
            assert set(st) == {"totals", "by_month", "tools"}
            assert st["totals"]["runs"] == 1 and st["totals"]["aborted"] == 1
            assert set(st["tools"][0]) == {"number", "name", "type", "runs", "cut_length_m", "holes", "wear_unit",
                                           "drilled_m", "wear_limit_m", "wear_limit_holes", "wear_pct"}
            for bad in ("/api/history?limit=0", "/api/history?limit=x", "/api/history?offset=-1",
                        "/api/history?result=nope", "/api/stats?from=2026-13-01", "/api/stats?to=dnes"):
                j = await env.call("GET", bad, expect=400)
                assert j["ok"] is False
    run(go())


@pytest.mark.parametrize("fake", [True, False])
def test_endpoints_behind_security(tmp_path, fake):
    async def go():
        async with _env(tmp_path, fake) as env:
            for path in ("/api/history", "/api/stats"):
                r = await env.client.get(path, headers={"Host": "evil.example:%d" % env.port})
                assert r.status == 403 and (await r.json())["error"] == "bad_host"
                r = await env.client.get(path, headers={"Origin": "http://evil.example"})
                assert r.status == 403 and (await r.json())["error"] == "bad_origin"
                r = await env.client.get(path, headers={"Sec-Fetch-Site": "cross-site"})
                assert r.status == 403
                r = await env.client.get(path, headers={"Origin": env.origin})
                assert r.status == 200 and r.headers["X-Content-Type-Options"] == "nosniff"
                r = await env.client.post(path, data="{}", headers=env.headers())
                assert r.status == 405
    run(go())


def test_fake_adapter_job_produces_runs(tmp_path):
    """Fake server scenarios (start + tool_done / stop / alarm) end up in the history."""
    async def go():
        async with _env(tmp_path) as env:
            ad: FakeAdapter = env.adapter
            ad.tool_wait = 1e9
            ad.step(0)
            ad.set_scenario("start")
            for _ in range(200):
                ad.step(0.5)
                if ad.s["state"] == "Tool":
                    ad.set_scenario("tool_done")
                if not ad.s["playing"]:
                    break
            ad.set_scenario("alarm")
            for _ in range(40):
                ad.step(0.5)
            ad.set_scenario("clear_alarm")
            ad.step(0)
            ad.set_scenario("start")
            ad.step(1)
            ad.set_scenario("stop")
            time.sleep(1.1)  # the fake "Aborted …" line follows ~1 s later
            for _ in range(5):
                ad.step(0.5)
            j = await env.call("GET", "/api/history")
            res = [i["result"] for i in reversed(j["items"])]
            assert res == ["completed", "alarm", "aborted"], j
            done = j["items"][-1]
            assert done["file"] == "demo_pcb.nc" and done["tool_changes"] == 1
            assert [t["number"] for t in done["tools"]] == [1, 2]
            st = await env.call("GET", "/api/stats")
            assert st["totals"]["runs"] == 3
    run(go())


def test_launcher_args_and_env(monkeypatch, tmp_path):
    import argparse

    from carvera_web import launcher

    monkeypatch.setenv("CARVERA_WEB_HISTORY_DIR", str(tmp_path / "h"))
    ap = argparse.ArgumentParser()
    launcher.add_common_args(ap)
    args = ap.parse_args([])
    assert launcher.build_history(args).root == tmp_path / "h"
    args = ap.parse_args(["--history", str(tmp_path / "x")])
    assert launcher.build_history(args).root == tmp_path / "x"
    monkeypatch.delenv("CARVERA_WEB_HISTORY_DIR")
    ap = argparse.ArgumentParser()
    launcher.add_common_args(ap)
    assert ap.parse_args([]).history is None  # -> build_history() uses history.DEFAULT_HISTORY_DIR


def test_hub_store_used_by_setup_routes(tmp_path):
    from carvera_web.server import create_app

    hub = core.Hub()
    hub.history = history.HistoryStore(str(tmp_path / "hist"))
    app = create_app(hub, FakeAdapter(hub), jobs=Env(tmp_path / "e").store)
    if history.HISTORY_KEY not in app:
        history.setup_routes(app)
    assert app[history.HISTORY_KEY].store is hub.history
