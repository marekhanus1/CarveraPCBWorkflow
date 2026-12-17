"""Job lifecycle detection (L2/L3 + E2E findings): back-to-back jobs, Stop before the end, late
"Aborted" line, disconnect during a job, web restart mid-job, "Playing" line without the playing
flag, alarm_cleared, hub snapshot fields, fake scenarios.

tests/data/e2e_*.jsonl are SYNTHETIC recordings in the sim_*.jsonl format (see test_sim_replay.py),
built with the timings observed in the firmware simulator (4 Hz status, "Aborted" line up to ~2.5 s
after is_playing 1 -> 0, playedpercent 100 before the real end, state N/A while disconnected)."""

import time

import pytest

from carvera_web import core, fake_adapter
from carvera_web.fake_adapter import FakeAdapter

from .test_sim_replay import replay


def _types(evs):
    return [(e["type"], e.get("source") or e.get("reason")) for e in evs]


# ------------------------------------------------------------------ replay fixtures
def test_back_to_back_jobs_are_not_merged():
    events, _ = replay("e2e_back_to_back.jsonl")
    assert _types(events) == [("job_started", None), ("job_finished", "status"),
                              ("job_started", None), ("job_finished", "status")]
    assert [e["file"] for e in events] == ["/sd/gcodes/a.nc"] * 2 + ["/sd/gcodes/b.nc"] * 2


def test_stop_before_end_is_aborted_not_finished():
    events, _ = replay("e2e_stop_before_end.jsonl")
    assert _types(events) == [("job_started", None), ("job_aborted", "stopped")]


def test_late_aborted_line_after_100_percent_wins_and_no_double_end():
    events, _ = replay("e2e_stop_at_100.jsonl")
    assert _types(events) == [("job_started", None), ("job_aborted", "firmware")]


def test_disconnect_mid_job_then_reconnect_still_playing():
    events, _ = replay("e2e_disconnect_mid_job.jsonl")
    assert _types(events) == [("job_started", None), ("disconnected", None), ("job_connection_lost", None),
                              ("connected", None), ("job_resumed", "reconnect"), ("job_finished", "status")]
    lost = [e for e in events if e["type"] == "job_connection_lost"][0]
    assert lost["file"] == "/sd/gcodes/a.nc"


def test_disconnect_then_reconnect_not_playing_is_ended_unknown():
    events, _ = replay("e2e_disconnect_end.jsonl")
    assert _types(events) == [("job_started", None), ("disconnected", None), ("job_connection_lost", None),
                              ("connected", None), ("job_ended_unknown", "reconnect")]
    assert not any(e["type"] in ("job_aborted", "job_finished") for e in events)


def test_restart_mid_job_is_resumed_not_started():
    events, _ = replay("e2e_restart_mid_job.jsonl")
    assert _types(events) == [("connected", None), ("job_resumed", "already_playing"), ("job_finished", "status")]


def test_playing_line_without_flag_times_out():
    events, _ = replay("e2e_playing_no_flag.jsonl")
    assert _types(events) == [("job_started", None), ("job_aborted", "not_started"),
                              ("job_started", None), ("job_finished", "status")]


@pytest.mark.parametrize("name", ["sim_run_full.jsonl", "sim_hub_run.jsonl", "e2e_back_to_back.jsonl",
                                  "e2e_stop_before_end.jsonl", "e2e_stop_at_100.jsonl",
                                  "e2e_disconnect_mid_job.jsonl", "e2e_disconnect_end.jsonl",
                                  "e2e_restart_mid_job.jsonl", "e2e_playing_no_flag.jsonl"])
def test_every_job_has_exactly_one_end(name):
    events, _ = replay(name)
    starts = [e for e in events if e["type"] in ("job_started", "job_resumed")
              and not (e["type"] == "job_resumed" and e.get("reason") == "reconnect")]
    ends = [e for e in events if e["type"] in ("job_finished", "job_aborted", "job_ended_unknown")]
    assert len(ends) <= len(starts) and len(starts) - len(ends) in (0, 1)


# ------------------------------------------------------------------ unit cases
class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def snap(**kw):
    s = {"ready": True, "connected": True, "state": "Idle", "playing": False, "file": "/sd/gcodes/a.nc",
         "tool": 1, "target_tool": -1, "alarm_message": "", "progress": {"percent": 0}}
    s.update(kw)
    return s


def test_stop_line_inside_grace_gives_firmware_abort_only():
    c = Clock()
    d = core.EventDetector(clock=c)
    d.feed(snap())
    d.feed_line("Playing /sd/gcodes/a.nc")
    d.feed(snap(state="Run", playing=True, progress={"percent": 30}))
    assert d.feed(snap(progress={"percent": 30})) == []
    c.t += 1
    evs = d.feed_line("Aborted playing or paused file.")
    assert _types(evs) == [("job_aborted", "firmware")]
    c.t += 10
    assert d.feed(snap()) == []


def test_alarm_cleared_when_leaving_alarm_and_after_reconnect():
    d = core.EventDetector()
    d.feed(snap())
    assert _types(d.feed(snap(state="Alarm", alarm_message="x"))) == [("alarm", None)]
    assert _types(d.feed(snap(state="Idle"))) == [("alarm_cleared", None)]
    d.feed(snap(state="Alarm"))
    assert _types(d.feed(snap(connected=False, state="N/A"))) == [("disconnected", None)]  # not cleared yet
    assert _types(d.feed(snap(state="Idle"))) == [("connected", None), ("alarm_cleared", None)]


def test_playing_ignored_while_disconnected_and_controller_loading_tolerated():
    c = Clock()
    d = core.EventDetector(clock=c)
    d.feed(snap())
    d.feed(snap(state="Run", playing=True, controller_loading=False))
    # an adapter that does not force playing=false while disconnected
    evs = d.feed(snap(connected=False, state="N/A", playing=True, controller_loading=True))
    assert _types(evs) == [("disconnected", None), ("job_connection_lost", None)]
    c.t += 30
    assert d.feed(snap(connected=False, state="N/A", playing=False)) == []


def test_first_snapshot_playing_is_resumed():
    d = core.EventDetector()
    assert _types(d.feed(snap(state="Run", playing=True))) == [("job_resumed", "already_playing")]


def test_restart_resumed_without_file_takes_file_from_later_snapshot():
    """A restarted Controller has no selected file at first: job_resumed carries file "" and the
    end event gets the file once the snapshot reports it."""
    c = Clock()
    d = core.EventDetector(clock=c)
    evs = d.feed(snap(state="Run", playing=True, file="", progress={"percent": 40}))
    assert _types(evs) == [("job_resumed", "already_playing")] and evs[0]["file"] == ""
    c.t += 1
    assert d.feed(snap(state="Run", playing=True, file="/sd/gcodes/b.nc", progress={"percent": 99.5})) == []
    c.t += 1
    assert d.feed(snap(state="Idle", playing=False, file="/sd/gcodes/b.nc", progress={"percent": 100})) == []
    c.t += 5
    evs = d.feed(snap(state="Idle", playing=False, file="/sd/gcodes/b.nc", progress={"percent": 100}))
    assert _types(evs) == [("job_finished", "status")] and evs[0]["file"] == "/sd/gcodes/b.nc"


def test_resumed_after_reconnect_keeps_detector_file_over_snapshot():
    c = Clock()
    d = core.EventDetector(clock=c)
    d.feed(snap())
    d.feed_line("Playing /sd/gcodes/a.nc")
    d.feed(snap(state="Run", playing=True, progress={"percent": 10}))
    c.t += 1
    d.feed(snap(connected=False, state="N/A", playing=False, file=""))
    c.t += 1
    evs = d.feed(snap(state="Run", playing=True, file="", progress={"percent": 20}))
    assert _types(evs) == [("connected", None), ("job_resumed", "reconnect")]
    assert evs[1]["file"] == "/sd/gcodes/a.nc"


def test_resumed_without_file_and_never_known_stays_empty():
    c = Clock()
    d = core.EventDetector(clock=c)
    d.feed(snap(state="Run", playing=True, file="", progress={"percent": 99.5}))
    c.t += 1
    d.feed(snap(state="Idle", playing=False, file=""))
    c.t += 5
    evs = d.feed(snap(state="Idle", playing=False, file=""))
    assert _types(evs) == [("job_finished", "status")] and evs[0]["file"] == ""


# ------------------------------------------------------------------ hub snapshot fields
def test_hub_snapshot_has_boot_tool_wait_since_alarm_since():
    c = Clock()
    hub = core.Hub(clock=c)
    assert hub.snapshot()["boot"] == hub.boot
    hub.publish(snap())
    s = hub.snapshot()
    assert s["boot"] == hub.boot and s["tool_wait_since"] is None and s["alarm_since"] is None
    c.t += 1
    hub.publish(snap(state="Tool", target_tool=2))
    c.t += 5
    hub.publish(snap(state="Tool", target_tool=2))
    assert hub.snapshot()["tool_wait_since"] == 1001.0
    c.t += 1
    hub.publish(snap(state="Alarm"))
    s = hub.snapshot()
    assert s["tool_wait_since"] is None and s["alarm_since"] == 1007.0
    hub.publish(snap(state="Idle"))
    assert hub.snapshot()["alarm_since"] is None


# ------------------------------------------------------------------ fake scenarios
def _fake(monkeypatch, **kw):
    monkeypatch.setattr(fake_adapter, "STOP_LINE_DELAY", 0.05)
    det = core.EventDetector(end_grace=0.3, finish_wait=0.5, reconnect_grace=0.2)
    hub = core.Hub(detector=det)
    a = FakeAdapter(hub, upload_delay=0.0, reconnect_after=0.3, **kw)
    a.step(0)
    return hub, a


def _run(a, seconds, dt=0.0):
    t_end = time.time() + seconds
    while time.time() < t_end:
        a.step(dt)
        time.sleep(0.02)


def _hub_types(hub):
    return [e["type"] for e in hub.recent_events()]


def test_fake_scenarios_listed():
    assert {"stop", "disconnect_mid_job", "disconnect_end", "start", "alarm"} <= set(FakeAdapter.scenarios)


def test_fake_stop_scenario(monkeypatch):
    hub, a = _fake(monkeypatch)
    a.set_scenario("start")
    a.step(2.0)  # 8 %
    a.set_scenario("stop")
    _run(a, 0.8)
    t = _hub_types(hub)
    assert t.count("job_aborted") == 1 and "job_finished" not in t
    with pytest.raises(core.ActionError):
        a.set_scenario("stop")  # nothing runs any more


def test_fake_disconnect_mid_job_scenario(monkeypatch):
    hub, a = _fake(monkeypatch)
    a.set_scenario("disconnect_mid_job")  # starts a job and drops the link
    assert a.step(0)["playing"] is False and a.step(0)["connected"] is False
    _run(a, 0.6)
    t = _hub_types(hub)
    assert t[:2] == ["job_started", "disconnected"] and "job_connection_lost" in t
    assert "job_resumed" in t and "job_aborted" not in t and "job_ended_unknown" not in t
    assert a.step(0)["playing"] is True


def test_fake_disconnect_end_scenario(monkeypatch):
    hub, a = _fake(monkeypatch)
    a.set_scenario("disconnect_end")
    _run(a, 0.9)
    t = _hub_types(hub)
    assert "job_connection_lost" in t and "job_ended_unknown" in t and "job_resumed" not in t
    s = hub.snapshot()
    assert s["connected"] and not s["playing"] and s["controller_loading"] is False and s["boot"] == hub.boot
