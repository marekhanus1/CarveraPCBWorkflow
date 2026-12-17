"""History ring buffers in core.Hub, log tail helper and the PID-file single-instance guard."""

import pytest

from carvera_web import core, logsetup


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def _snap(i, state="Run"):
    return {"ready": True, "connected": True, "state": state, "playing": state == "Run", "ts": i,
            "wpos": {"x": float(i), "y": 0.0}}


def test_state_history_downsampled_bounded_and_diffed():
    clk = Clock()
    hub = core.Hub(clock=clk)
    for i in range(40 * 60 * 4):  # 40 min of 4 Hz snapshots, always changing
        clk.t += 0.25
        hub.publish(_snap(i))
    hist = hub.state_history()
    assert len(hist) <= core.Hub.HISTORY_SECONDS / core.Hub.STATE_SAMPLE_INTERVAL + 1
    assert len(hist) <= core.Hub.STATE_HISTORY_MAX
    assert clk.t - hist[0]["ts"] <= core.Hub.HISTORY_SECONDS
    ts = [h["ts"] for h in hist]
    assert all(b - a >= core.Hub.STATE_SAMPLE_INTERVAL for a, b in zip(ts, ts[1:]))
    assert "full" in hist[0] and hist[0]["full"]["state"] == "Run"
    assert all(set(h) >= {"ts", "changed"} for h in hist[1:])
    assert all("state" not in h["changed"] and "ts" not in h["changed"] for h in hist[1:])
    assert all("wpos" in h["changed"] for h in hist[1:])


def test_state_history_skips_unchanged_snapshots():
    clk = Clock()
    hub = core.Hub(clock=clk)
    for i in range(100):
        clk.t += 1.0
        s = _snap(0, "Idle")
        s["ts"] = clk.t  # only ts changes
        hub.publish(s)
    assert len(hub.state_history()) == 1
    clk.t += 1.0
    hub.publish(_snap(0, "Alarm"))
    h = hub.state_history()
    # the hub adds alarm_since (epoch s when Alarm was entered) to the snapshot
    assert len(h) == 2 and h[1]["changed"] == {"state": "Alarm", "alarm_since": clk.t}


def test_event_history_keeps_window_and_bound():
    clk = Clock()
    hub = core.Hub(clock=clk, history_seconds=60)
    hub.detector.clock = clk
    for i in range(200):
        clk.t += 1.0
        hub.publish_event("upload_done", file="f%d" % i)
    evs = hub.event_history()
    assert 59 <= len(evs) <= 61
    assert evs[-1]["file"] == "f199"
    assert len(hub.recent_events()) == 100  # the SSE "recent" list is unchanged


def test_serial_history_bounded_and_truncated():
    hub = core.Hub()
    for i in range(core.Hub.SERIAL_HISTORY_MAX + 500):
        hub.publish_line("ok %d\r\n" % i, kind=0)
    hub.publish_line("x" * 5000, kind=1)
    hist = hub.serial_history()
    assert len(hist) == core.Hub.SERIAL_HISTORY_MAX
    assert hist[0][2] == "ok 501"
    assert hist[-1][1] == 1 and len(hist[-1][2]) == core.Hub.SERIAL_LINE_MAX + 1


def test_serial_lines_still_drive_event_detection():
    hub = core.Hub()
    evs = hub.publish_line("Playing /sd/gcodes/a.nc", kind=0)
    assert [e["type"] for e in evs] == ["job_started"]


def test_tail_lines_across_rotation(tmp_path):
    p = tmp_path / "x.log"
    (tmp_path / "x.log.1").write_text("".join("old %d\n" % i for i in range(100)))
    p.write_text("".join("new %d\n" % i for i in range(30)))
    t = logsetup.tail_lines(str(p), 50)
    assert len(t) == 50 and t[0] == "old 80" and t[-1] == "new 29"
    assert logsetup.tail_lines(str(tmp_path / "missing.log"), 10) == []


def test_pid_file_single_instance(tmp_path):
    pid = tmp_path / "run" / "launcher.pid"
    h = logsetup.acquire_pid_file(str(pid))
    try:
        assert pid.read_text().strip().isdigit()
        with pytest.raises(logsetup.PidFileBusy):
            logsetup.acquire_pid_file(str(pid))
    finally:
        logsetup.release_pid_file(h)
    assert not pid.exists()
    # stale file (no lock holder) does not block
    pid.write_text("999999\n")
    h = logsetup.acquire_pid_file(str(pid))
    logsetup.release_pid_file(h)
