import asyncio
import threading
from datetime import datetime

import pytest

from carvera_web import core


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def snap(**kw):
    s = {"ready": True, "connected": True, "state": "Idle", "playing": False, "file": "/sd/gcodes/a.nc",
         "tool": 1, "target_tool": -1, "target_tool_name": "", "alarm_message": "", "busy": False,
         "ext_out": {"auto_supported": True}}
    s.update(kw)
    return s


def types(evs):
    return [e["type"] for e in evs]


# ------------------------------------------------------------ event detection
def test_tool_change_event_carries_number_and_name():
    d = core.EventDetector()
    d.feed(snap(state="Run", playing=True))
    evs = d.feed(snap(state="Tool", playing=True, target_tool=2, target_tool_name="0.8 mm vrták"))
    assert types(evs) == ["tool_change"]
    assert evs[0]["tool"] == 2 and evs[0]["name"] == "0.8 mm vrták"
    assert types(d.feed(snap(state="Run", playing=True, tool=2))) == ["tool_change_done"]


def test_job_start_and_firmware_finish_line_not_duplicated():
    c = Clock()
    d = core.EventDetector(clock=c)
    d.feed(snap())
    assert types(d.feed(snap(state="Run", playing=True))) == ["job_started"]
    assert types(d.feed_line("Done printing file")) == ["job_finished"]
    c.t += 5
    assert d.feed(snap(state="Idle", playing=False)) == []
    c.t += 5
    assert d.feed(snap()) == []


def test_playing_line_before_status_gives_single_start():
    d = core.EventDetector()
    d.feed(snap())
    assert types(d.feed_line("Playing /sd/gcodes/a.nc")) == ["job_started"]
    assert d.feed(snap(state="Run", playing=True)) == []


def test_fallback_finish_from_status_after_grace():
    c = Clock()
    d = core.EventDetector(end_grace=2.0, clock=c)
    d.feed(snap())
    d.feed(snap(state="Run", playing=True))
    assert d.feed(snap(playing=False)) == []
    c.t += 1
    assert d.feed(snap()) == []
    c.t += 1.5
    # without a progress percent the end may still be a late "Aborted …" line -> finish_wait (4 s)
    assert d.feed(snap()) == []
    c.t += 1.6
    evs = d.feed(snap())
    assert types(evs) == ["job_finished"] and evs[0]["source"] == "status"


def test_alarm_during_job_gives_alarm_and_aborted():
    c = Clock()
    d = core.EventDetector(end_grace=1.0, clock=c)
    d.feed(snap())
    d.feed(snap(state="Run", playing=True))
    evs = d.feed(snap(state="Alarm", playing=False, alarm_message="Limit"))
    assert types(evs) == ["alarm"] and evs[0]["message"] == "Limit"
    c.t += 2
    assert types(d.feed(snap(state="Alarm"))) == ["job_aborted"]


def test_abort_line():
    d = core.EventDetector()
    d.feed(snap())
    d.feed(snap(state="Run", playing=True))
    evs = d.feed_line("Aborted playing or paused file.")
    assert types(evs) == ["job_aborted"] and evs[0]["source"] == "firmware"


def test_disconnect_during_job():
    d = core.EventDetector()
    d.feed(snap())
    d.feed(snap(state="Run", playing=True))
    evs = d.feed(snap(connected=False, state="N/A", playing=False))
    # the machine keeps cutting without the USB link: not an abort (see test_job_lifecycle.py)
    assert types(evs) == ["disconnected", "job_connection_lost"]


def test_hub_stamps_ids_and_keeps_history():
    h = core.Hub()
    h.publish(snap())
    h.publish(snap(state="Alarm"))
    ev = h.recent_events()
    assert [e["type"] for e in ev] == ["alarm"] and ev[0]["id"] == 1
    assert h.snapshot()["state"] == "Alarm"


def test_hub_listener_called_and_errors_isolated():
    h = core.Hub()
    seen = []
    h.add_listener(lambda ev: 1 / 0)  # a broken listener must not stop the others
    h.add_listener(seen.append)
    h.publish_event("upload_done", file="a.nc")
    assert [e["type"] for e in seen] == ["upload_done"]


def test_hub_broadcast_reaches_subscribers_while_others_subscribe():
    """Subscribing/unsubscribing on another thread during broadcasts must not skip a broadcast."""

    async def main():
        h = core.Hub()
        h.attach_loop(asyncio.get_running_loop())
        q = h.subscribe()
        stop = threading.Event()

        def churn():
            while not stop.is_set():
                x = h.subscribe()
                h.unsubscribe(x)

        t = threading.Thread(target=churn)
        t.start()
        try:
            def produce():
                for i in range(300):
                    h.publish_event("x", n=i)

            await asyncio.to_thread(produce)
        finally:
            stop.set()
            t.join()
        await asyncio.sleep(0.05)
        got = []
        while not q.empty():
            got.append(q.get_nowait()["data"]["n"])
        assert got[-200:] == list(range(100, 300))  # queue keeps the newest 200, none skipped
        assert h.subscriber_count() == 1

    asyncio.run(main())


# ------------------------------------------------------------ upload guard
def test_upload_guard_ok():
    core.check_upload_guard(snap())


@pytest.mark.parametrize("bad,code", [
    ({"ready": False}, "not_ready"),
    (snap(connected=False, state="N/A"), "not_connected"),
    (snap(state="Run", playing=True), "not_idle"),
    (snap(playing=True), "not_idle"),
    (snap(state="Tool"), "not_idle"),
    (snap(state="Alarm"), "not_idle"),
    (snap(busy=True), "busy"),
    (snap(upload_in_progress=True), "upload_in_progress"),
    (snap(popup_open=True), "popup_open"),
])
def test_upload_guard_refuses(bad, code):
    with pytest.raises(core.ActionError) as ei:
        core.check_upload_guard(bad)
    assert ei.value.code == code


def test_no_control_actions_left():
    for name in ("ACTIONS", "check_guard", "validate_pwm"):
        assert not hasattr(core, name)


# ------------------------------------------------------------ validation
@pytest.mark.parametrize("name,expected", [
    ("board.nc", "board.nc"),
    ("C:\\Users\\x\\My Board.GCODE", "My_Board.gcode"),
    ("../../etc/evil.tap", "evil.tap"),
    ("deska č.1.cnc", "deska_.1.cnc"),
])
def test_sanitize_ok(name, expected):
    assert core.sanitize_upload_filename(name) == expected


@pytest.mark.parametrize("name", ["", None, "x.exe", "x.nc.sh", "noext", "..nc", ".nc"])
def test_sanitize_rejects(name):
    with pytest.raises(core.ActionError):
        core.sanitize_upload_filename(name)


def test_sanitize_by_role_extensions():
    assert core.sanitize_filename("deska-F_Cu.gbr", core.GERBER_EXT) == "deska-F_Cu.gbr"
    assert core.sanitize_filename("deska-PTH.DRL", core.DRILL_EXT) == "deska-PTH.drl"
    with pytest.raises(core.ActionError):
        core.sanitize_filename("deska.nc", core.GERBER_EXT)


def test_sd_upload_name_is_timestamped_and_unique():
    now = datetime(2026, 12, 16, 9, 5, 7)
    assert core.sd_upload_name("Deska č. 1 / test", now) == "Deska_c._1_test_20261216-090507.nc"
    assert core.sd_upload_name("x", now, taken={"x_20261216-090507.nc"}) == "x_20261216-090507-2.nc"
    assert core.sd_upload_name("x", now, taken={"x_20261216-090507.nc", "x_20261216-090507-2.nc"}) == "x_20261216-090507-3.nc"
    assert core.sd_upload_name("ščř", now).startswith("scr_")


def test_sd_upload_name_transliterates_and_falls_back_to_job_id():
    now = datetime(2026, 12, 16, 9, 5, 7)
    assert core.sd_upload_name("Плата", now) == "Plata_20261216-090507.nc"
    assert core.sd_upload_name("Схема", now) == "Skhema_20261216-090507.nc"
    assert core.sd_upload_name("Πλακέτα", now).startswith("Plaketa_")
    # nothing transliterable (CJK, emoji) -> the job id, never a shared "job" name
    assert core.sd_upload_name("基板", now, fallback="20261216-090000-abc123") == \
        "20261216-090000-abc123_20261216-090507.nc"
    assert core.sd_upload_name("🙂", now) == "job_20261216-090507.nc"
    assert core.sd_upload_name("???", now) == "job_20261216-090507.nc"


@pytest.mark.parametrize("bad", ["", "   ", None, 5])
def test_job_name_rejects(bad):
    with pytest.raises(core.ActionError):
        core.sanitize_job_name(bad)


def test_job_name_strips_control_chars():
    assert core.sanitize_job_name("  a\x00b\n ") == "ab"
