"""Regression tests replaying recordings from the Carvera firmware simulator.

tests/data/sim_*.jsonl were recorded with the real Controller 2.3.0 connected to the f355
carvera_firmware_simulator running Community firmware 2.3.1c (CA1, makera protocol), see
/home/marek/Documents/CarveraPCB/carvera-sim/. Each record is either
  {"t": s, "vars": {state, is_playing, playedpercent, tool, target_tool, alarm_message, halt_reason,
                    extoutmode, app.playing}}   (CNC.vars when something changed)
  {"t": s, "line": "<serial line>"}            (job/tool/alarm related serial lines)

What the recordings show (and the detector must cope with):
  * no "Done printing file" line for a `play` job - the end is is_playing 1 -> 0,
  * state "Idle" with is_playing 1 in the middle of a job (G04 dwell / spindle spin-down),
  * playedpercent 100 seconds before the real end (final G28),
  * right after Confirm the tool is -1 (ETS calibration), target_tool stays = tool afterwards,
  * halt_reason stays != 1 after unlock.
"""

import json
from pathlib import Path

from carvera_web import core

DATA = Path(__file__).parent / "data"
TICK = 0.25  # adapter publishes 4x per second


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def to_snapshot(v: dict) -> dict:
    """Same normalisation as KivyControllerAdapter._make_snapshot for the fields the detector uses."""
    state = v["state"]
    tool_state = state == "Tool"
    return {
        "ready": True,
        "connected": state != "N/A",
        "state": state,
        "playing": bool(v["app.playing"]),
        "file": "/sd/gcodes/sim.nc",
        "tool": v["tool"],
        "target_tool": v["target_tool"] if tool_state else -1,
        "target_tool_name": ("name of T%s" % v["target_tool"]) if tool_state else "",
        "alarm_message": v["alarm_message"] or "",
        "halt_reason": v["halt_reason"],
        "progress": {"percent": v["playedpercent"]},
    }


def replay(name: str):
    """Feed a recording through EventDetector at the adapter's 4 Hz rate. Returns (events, records)."""
    recs = [json.loads(ln) for ln in (DATA / name).read_text(encoding="utf-8").splitlines() if ln.strip()]
    clock = Clock()
    det = core.EventDetector(clock=clock)
    events, snap = [], None
    for r in recs:
        # repeat the last snapshot until this record's time (status keeps coming at 4 Hz)
        while snap is not None and clock.t + TICK < r["t"]:
            clock.t += TICK
            events += det.feed(snap)
        clock.t = max(clock.t, r["t"])
        if "vars" in r:
            snap = to_snapshot(r["vars"])
            events += det.feed(snap)
        else:
            events += det.feed_line(r["line"])
    for _ in range(int(5 / TICK)):  # 5 s more of the final state
        clock.t += TICK
        events += det.feed(snap)
    return events, recs


def test_full_run_two_pcb_jobs_events():
    events, recs = replay("sim_run_full.jsonl")
    types = [e["type"] for e in events]
    changes = ["tool_change", "tool_change_done"] * 4
    # job A ends normally. In this recording the harness pressed E-stop ~30 ms after job B ended,
    # before the next 4 Hz status sample - so job B is seen ending in Alarm (-> job_aborted),
    # exactly what the 4 Hz adapter would see as well. Then the Controller was closed.
    assert types == (["job_started"] + changes + ["job_finished"]
                     + ["job_started"] + changes + ["alarm", "job_aborted", "alarm_cleared", "disconnected"]), types


def test_tool_change_numbers_and_done_tool_not_minus_one():
    events, _ = replay("sim_run_full.jsonl")
    changes = [e["tool"] for e in events if e["type"] == "tool_change"]
    done = [e["tool"] for e in events if e["type"] == "tool_change_done"]
    assert changes == [3, 4, 1, 2, 3, 4, 1, 2]
    # firmware reports tool -1 right after Confirm; the event must name the requested tool
    assert done == changes
    assert all(e["name"] == "name of T%d" % e["tool"] for e in events if e["type"] == "tool_change")


def test_job_finished_only_after_real_end_not_on_idle_or_100_percent():
    events, recs = replay("sim_run_full.jsonl")
    vars_recs = [r for r in recs if "vars" in r]
    # the recording really contains the tricky states
    assert any(r["vars"]["state"] == "Idle" and r["vars"]["is_playing"] == 1 for r in vars_recs)
    drops = [b["t"] for a, b in zip(vars_recs, vars_recs[1:])
             if a["vars"]["app.playing"] and not b["vars"]["app.playing"]]
    first_100 = [r["t"] for r in vars_recs if r["vars"]["playedpercent"] == 100 and r["vars"]["app.playing"]]
    finished = [e["ts"] for e in events if e["type"] == "job_finished"]
    assert len(drops) == 2 and len(finished) == 1  # job B: see test_full_run_two_pcb_jobs_events
    drop, fin = drops[0], finished[0]
    assert fin >= drop  # never before is_playing dropped (not on mid-job Idle, not on 100 %)
    assert fin - drop < 4.5  # but promptly (finish_wait: a late "Aborted …" line could still come)
    # 100 % arrives several seconds before the job really ends
    assert first_100[0] < drops[0] - 2
    assert all(e.get("source") == "status" for e in events if e["type"] == "job_finished")
    # no "Done printing file" in a `play` job
    assert not any("Done printing" in r.get("line", "") for r in recs)


def test_estop_alarm_message_and_no_alarm_from_halt_reason():
    events, recs = replay("sim_run_full.jsonl")
    alarms = [e for e in events if e["type"] == "alarm"]
    assert len(alarms) == 1 and alarms[0]["message"] == "Abort during cycle"


def test_unhomed_play_gives_alarm_only():
    events, recs = replay("sim_run_unhomed.jsonl")
    assert [e["type"] for e in events] == ["alarm", "alarm_cleared", "disconnected"]
    assert "not been homed" in events[0]["message"]
    # halt_reason stays 2 after unlock - Idle again, no further alarm events
    last_idle = [r for r in recs if "vars" in r and r["vars"]["state"] == "Idle"][-1]
    assert last_idle["vars"]["halt_reason"] == 2


def test_playing_file_resumed_is_not_a_new_job():
    d = core.EventDetector()
    assert [e["type"] for e in d.feed_line("Playing file resumed")] == []
    assert [e["type"] for e in d.feed_line("Playing /sd/gcodes/a.nc")] == ["job_started"]


def test_normalize_tool_name_from_controller_tooltip():
    n = core.normalize_tool_name
    assert n("T1 · Chamfer Mill\nV-bit 0.2 mm\n\nØ 0.2 mm", 1) == "V-bit 0.2 mm (Chamfer Mill, Ø 0.2 mm)"
    assert n("T3 · Drill\nDrill 0.8 mm\n\nØ 0.8 mm", 3) == "Drill 0.8 mm (Ø 0.8 mm)"
    assert n("T12 · Flat End Mill\nEnd mill 0.8 mm\n\nØ 0.8 mm", 12) == "End mill 0.8 mm (Flat End Mill, Ø 0.8 mm)"
    assert n("Probe", 0) == "Probe"
    assert n("0.8 mm vrták", 2) == "0.8 mm vrták"
    assert n("", 3) == "" and n(None) == ""
    assert "\n" not in n("T2 · X\nA\nB\n", 2)


def test_hub_events_carry_boot_id_for_client_dedupe():
    h1, h2 = core.Hub(), core.Hub()
    e1 = h1.publish_event("x")
    e2 = h2.publish_event("x")
    assert e1["id"] == e2["id"] == 1  # ids restart per process ...
    assert e1["boot"] and e2["boot"]  # ... so the browser dedupes by (boot, id)


def test_hub_run_finish_then_stop_during_tool_change():
    """Phase B recording (carvera_web hub + Controller + simulator): one full job with 4 tool changes
    confirmed after 15 s, then a second run stopped in the Controller while it waited for T3
    ("Aborted playing or paused file."), then E-stop."""
    events, recs = replay("sim_hub_run.jsonl")
    types = [e["type"] for e in events]
    assert types == (["job_started"] + ["tool_change", "tool_change_done"] * 4 + ["job_finished"]
                     + ["job_started", "tool_change", "job_aborted", "tool_change_cancelled", "alarm"]), types
    assert [e["tool"] for e in events if e["type"] == "tool_change_done"] == [3, 4, 1, 2]
    cancelled = [e for e in events if e["type"] == "tool_change_cancelled"]
    assert cancelled[0]["tool"] == 3
    aborted = [e for e in events if e["type"] == "job_aborted"][0]
    assert aborted["source"] == "firmware" and aborted["line"].startswith("Aborted playing")
    # exactly one "finished" and only after the playing flag dropped
    vars_recs = [r for r in recs if "vars" in r]
    drop = next(b["t"] for a, b in zip(vars_recs, vars_recs[1:])
                if a["vars"]["app.playing"] and not b["vars"]["app.playing"])
    (fin,) = [e["ts"] for e in events if e["type"] == "job_finished"]
    assert drop <= fin < drop + 4.5


def test_estop_while_waiting_for_tool_cancels_tool_change():
    d = core.EventDetector()
    d.feed({"connected": True, "state": "Run", "playing": True, "tool": 2, "target_tool": -1})
    d.feed({"connected": True, "state": "Tool", "playing": True, "tool": 2, "target_tool": 3})
    evs = d.feed({"connected": True, "state": "Alarm", "playing": False, "tool": 2, "target_tool": -1,
                  "alarm_message": "Abort during cycle"})
    assert [e["type"] for e in evs] == ["tool_change_cancelled", "alarm"] and evs[0]["tool"] == 3


def test_play_without_file_name_is_not_a_job():
    # simulator: `play ` with an empty name -> "Playing /" + absurd file size, nothing runs
    d = core.EventDetector()
    assert d.feed_line("Playing /") == []
