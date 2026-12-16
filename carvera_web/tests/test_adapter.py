"""KivyControllerAdapter upload logic against a stub Controller (no Kivy, no machine)."""

import threading
import time
import types

import pytest

from carvera_web import adapter as adapter_mod
from carvera_web import core

IDLE = {"ready": True, "connected": True, "state": "Idle", "playing": False, "busy": False,
        "popup_open": False, "upload_in_progress": False}


class StubClock:
    """Kivy Clock stand-in. auto=True runs scheduled callbacks on a thread right away."""

    def __init__(self, auto=True):
        self.auto = auto
        self.events = []

    def schedule_once(self, fn, _t):
        ev = types.SimpleNamespace(fn=fn, cancelled=False)
        ev.cancel = lambda: setattr(ev, "cancelled", True)
        self.events.append(ev)
        if self.auto:
            threading.Thread(target=fn, args=(0,)).start()
        return ev

    def run_pending(self):
        for ev in self.events:
            if not ev.cancelled:
                ev.fn(0)


class StubRoot:
    def __init__(self):
        self.file_popup = types.SimpleNamespace(machine_dir="/sd/user/projects")
        self.controller = types.SimpleNamespace(sendNUM=0, loadNUM=0, stream=object())
        self.uploading = False
        self.popup = False
        self.upload_calls = []
        self.selected = []

    def _is_popup_open(self):
        return self.popup

    def uploadLocalFile(self, path, callback=None, firmware=None):
        # what doUpload reads in its thread: machine_dir (main.py:6597)
        self.upload_calls.append((path, self.file_popup.machine_dir, firmware))
        self.controller.sendNUM = 1
        self.callback = callback

    def select_file(self, remote, local):
        self.selected.append(remote)


def make_adapter(clock=None, snap=IDLE):
    a = object.__new__(adapter_mod.KivyControllerAdapter)
    a.hub = core.Hub()
    a.controller_version = "2.3.0"
    a._app = None
    a._root = StubRoot()
    a._upload = {"state": "idle", "file": "", "remote": "", "message": "", "ts": 0.0}
    a._upload_lock = threading.Lock()
    a._upload_active = False
    a._upload_thread_done_at = None
    a._saved_machine_dir = None
    a._watch = None
    a._listener_handle = None
    a._snapshot_event = None
    a._Clock = clock or StubClock()
    a._make_snapshot = lambda: dict(snap, upload_in_progress=a._upload_active)
    return a


def test_upload_forces_gcode_dir_and_restores_after_transfer():
    a = make_adapter()
    events = []
    a.hub.add_listener(events.append)
    res = a.upload_to_sd("/tmp/x/job_20261216-0905.nc")
    root = a.root
    assert res["remote"] == "/sd/gcodes/job_20261216-0905.nc"
    assert root.upload_calls == [("/tmp/x/job_20261216-0905.nc", "/sd/gcodes", False)]
    # still uploading: dir must stay /sd/gcodes (doUpload thread reads it again at the end)
    a._update_upload_state()
    assert root.file_popup.machine_dir == "/sd/gcodes"
    # a second upload while the first is active is refused by the guard
    with pytest.raises(core.ActionError) as ei:
        a.upload_to_sd("/tmp/x/other.nc")
    assert ei.value.code == "upload_in_progress"
    # doUpload finished -> dir restored; then the success callback selects the file
    root.controller.sendNUM = 0
    a._update_upload_state()
    assert root.file_popup.machine_dir == "/sd/user/projects"
    root.callback("/sd/gcodes/job_20261216-0905.nc", "/cache/job.nc")
    assert root.selected == ["/sd/gcodes/job_20261216-0905.nc"]
    assert a._upload["state"] == "done" and not a._upload_active
    assert [e["type"] for e in events] == ["upload_done"]


def test_upload_without_callback_becomes_unknown(monkeypatch):
    a = make_adapter()
    a.CALLBACK_GRACE = 0.0
    a.upload_to_sd("/tmp/x/a.nc")
    a.root.controller.sendNUM = 0
    a._update_upload_state()
    time.sleep(0.01)
    a._update_upload_state()
    assert a._upload["state"] == "unknown" and not a._upload_active
    assert a.root.file_popup.machine_dir == "/sd/user/projects"


def test_guard_rechecked_on_kivy_thread():
    a = make_adapter(snap=dict(IDLE, state="Run", playing=True))
    with pytest.raises(core.ActionError) as ei:
        a.upload_to_sd("/tmp/x/a.nc")
    assert ei.value.code == "not_idle"
    assert a.root.upload_calls == [] and a.root.file_popup.machine_dir == "/sd/user/projects"


def test_popup_open_refused():
    a = make_adapter()
    a.root.popup = True
    with pytest.raises(core.ActionError) as ei:
        a.upload_to_sd("/tmp/x/a.nc")
    assert ei.value.code == "popup_open"


def test_timeout_cancels_event_and_it_never_runs_late():
    clock = StubClock(auto=False)
    a = make_adapter(clock)
    t0 = time.time()
    with pytest.raises(core.ActionError) as ei:
        a.upload_to_sd("/tmp/x/a.nc", timeout=0.2)
    assert ei.value.code == "timeout" and ei.value.status == 504
    assert time.time() - t0 < 2
    assert clock.events[0].cancelled
    # even if the Kivy loop still fires the callback, nothing happens
    clock.events[0].fn(0)
    assert a.root.upload_calls == [] and a.root.file_popup.machine_dir == "/sd/user/projects"
    assert not a._upload_lock.locked()


def test_concurrent_callers_serialized():
    clock = StubClock(auto=False)
    a = make_adapter(clock)
    errors = []

    def first():
        try:
            a.upload_to_sd("/tmp/x/a.nc", timeout=0.5)
        except core.ActionError as e:
            errors.append(e.code)

    t = threading.Thread(target=first)
    t.start()
    time.sleep(0.05)
    with pytest.raises(core.ActionError) as ei:
        a.upload_to_sd("/tmp/x/b.nc")
    assert ei.value.code == "upload_in_progress"
    t.join()
    assert errors == ["timeout"]


def test_adapter_has_no_control_methods():
    for name in ("run_action", "_exec", "confirm_tool", "pause", "abort", "unlock"):
        assert not hasattr(adapter_mod.KivyControllerAdapter, name)


def _expire_watchdog(a):
    a._watch["last_change"] -= a._watch["limit"] + 1


def test_watchdog_limit_from_size():
    K = adapter_mod.KivyControllerAdapter
    assert K.watchdog_limit(0) == 180.0
    assert K.watchdog_limit(5_000_000) == 5_000_000 / 5000.0 + 120.0


def test_watchdog_releases_web_lock_but_keeps_dir_while_controller_busy():
    """doUpload returned early without resetting sendNUM: the web must not stay stuck."""
    a = make_adapter()
    events = []
    a.hub.add_listener(events.append)
    a.upload_to_sd("/tmp/x/a.nc")
    root = a.root
    root.controller.sendNUM = 1  # stuck, never reset; root.uploading stays False
    a._update_upload_state()
    assert a._upload_active and a._upload["state"] == "uploading"  # limit not reached yet
    _expire_watchdog(a)
    a._update_upload_state()
    assert not a._upload_active and a._upload["state"] == "unknown"
    assert a._upload["controller_busy"] is True and "Controller" in a._upload["message"]
    assert root.file_popup.machine_dir == "/sd/gcodes"  # Controller still busy -> kept
    assert [(e["type"], e.get("reason"), e.get("controller_busy")) for e in events] == [
        ("upload_unknown", "watchdog", True)]
    assert len(root.upload_calls) == 1  # nothing sent by the watchdog
    # Controller recovers later -> user's dir restored on the next tick
    root.controller.sendNUM = 0
    a._update_upload_state()
    assert root.file_popup.machine_dir == "/sd/user/projects"
    # and a new upload saves the user's dir again (not the forced one)
    a.upload_to_sd("/tmp/x/b.nc")
    assert a._saved_machine_dir == "/sd/user/projects"


def test_watchdog_restores_dir_when_controller_idle():
    a = make_adapter()
    a.upload_to_sd("/tmp/x/a.nc")
    root = a.root
    root.controller.sendNUM = 1
    root.uploading = True
    a._update_upload_state()
    # thread stops reporting, but our watch already expired before the grace logic ran
    root.uploading = False
    root.controller.sendNUM = 0
    _expire_watchdog(a)
    a._update_upload_state()
    assert a._upload["state"] == "unknown" and a._upload["controller_busy"] is False
    assert not a._upload_active and root.file_popup.machine_dir == "/sd/user/projects"


def test_watchdog_reset_by_progress():
    a = make_adapter()
    root = a.root
    root.progress_popup = types.SimpleNamespace(progress_value=0.0)
    a.upload_to_sd("/tmp/x/a.nc")
    root.controller.sendNUM = 1
    root.uploading = True
    _expire_watchdog(a)
    root.progress_popup.progress_value = 42.0  # transfer is moving
    a._update_upload_state()
    assert a._upload_active and a._upload["state"] == "uploading"
    assert time.time() - a._watch["last_change"] < 5


def test_playing_ignores_controller_flag_until_firmware_version_known():
    """Simulator finding: right after (re)connect the Controller derives app.playing from
    playedlines > 0 (last job's line count) until it knows the firmware version -> no fake job."""
    P = adapter_mod.KivyControllerAdapter._playing
    app = types.SimpleNamespace(playing=True)
    assert P(app, types.SimpleNamespace(fw_version=""), {"is_playing": 0, "playedlines": 34}) is False
    assert P(app, types.SimpleNamespace(fw_version=""), {"is_playing": 1}) is True
    assert P(app, types.SimpleNamespace(fw_version=""), {"is_playing": None}) is False
    assert P(app, types.SimpleNamespace(fw_version="2.3.1c"), {"is_playing": 0}) is True  # trust Controller
    assert P(types.SimpleNamespace(playing=False), types.SimpleNamespace(fw_version="2.3.1c"), {}) is False
