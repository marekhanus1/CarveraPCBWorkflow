"""KivyControllerAdapter._make_snapshot / _playing / attach / detach / temp dir against stubs.

No Kivy is imported here (importing kivy would create a config in KIVY_HOME, by default ~/.kivy):
`kivy`, `kivy.app` and `carveracontroller.serial_listeners` are replaced by stub modules where needed,
`_tool_name` (imports the Controller's tooltip builder -> kivy) is stubbed per test.
"""

import logging
import os
import sys
import tempfile
import threading
import types

import pytest

from carvera_web import adapter as adapter_mod
from carvera_web import core

if "kivy" not in sys.modules:  # safety net: never let an accidental kivy import touch ~/.kivy
    os.environ.setdefault("KIVY_HOME", tempfile.mkdtemp(prefix="cw-test-kivyhome-"))

FW_231C = 2003001  # Utils.digitize_v("2.3.1c")
FW_200 = 2000000


class StubCNC:
    def __init__(self, **vars_):
        self.vars = {"state": "Idle", "tool": 3, "target_tool": -1, "playedlines": -1, "is_playing": 0,
                     "playedpercent": 0, "playedseconds": 0}
        self.vars.update(vars_)


def make_app(**kw):
    d = dict(playing=False, selected_remote_filename="", fw_version_digitized=FW_231C,
             is_community_firmware=True, model="CA1", has_atc=False)
    d.update(kw)
    return types.SimpleNamespace(**d)


class StubRoot:
    def __init__(self, **kw):
        self.controller = types.SimpleNamespace(stream=object(), sendNUM=0, loadNUM=0)
        self.uploading = False
        self.fw_version = "2.3.1c-sim"
        self.file_popup = types.SimpleNamespace(machine_dir="/sd/gcodes")
        self.gcode_viewer = types.SimpleNamespace(line_times_job_show_progress=False)
        self.popup = False
        self.__dict__.update(kw)

    def _is_popup_open(self):
        return self.popup

    def _current_remaining_sec(self):
        return 120.0

    def _format_target_tool_text(self):
        return "T2 · End Mill\nFlat 1 mm\n\nØ 1 mm"


def make_adapter(cnc=None, app=None, root=None):
    a = object.__new__(adapter_mod.KivyControllerAdapter)
    a.hub = core.Hub()
    a.controller_version = "2.3.0"
    a._app = app or make_app()
    a._root = root or StubRoot()
    a._upload = {"state": "idle", "file": "", "remote": "", "message": "", "ts": 0.0}
    a._upload_lock = threading.Lock()
    a._upload_active = False
    a._upload_thread_done_at = None
    a._saved_machine_dir = None
    a._watch = None
    a._upload_finished_at = None
    a._await_load_until = 0.0
    a._precreated_lz = None
    a._tick_errors = 0
    a._tick_error_logged_at = None
    a._conn_stream = None
    a._conn_since = 0.0
    a._conn_status_seen = False
    a._listener_handle = None
    a._snapshot_event = None
    a._Clock = None
    a._CNC = cnc or StubCNC()
    a._tool_name = lambda n: "" if n is None or n < 0 else ("Probe" if n == 0 else "Tool %d" % n)
    return a


# --------------------------------------------------------------------------- snapshot
def test_snapshot_idle_connected():
    s = make_adapter()._make_snapshot()
    assert s["connected"] is True and s["state"] == "Idle" and s["playing"] is False
    assert s["busy"] is False and s["controller_loading"] is False
    assert s["tool"] == 3 and s["tool_name"] == "Tool 3"
    assert s["firmware_version"] == "2.3.1c-sim" and s["model"] == "CA1"
    assert s["target_tool"] == -1 and s["target_tool_name"] == ""
    assert s["progress"]["lines"] is None and s["progress"]["remaining"] is None


@pytest.mark.parametrize("state", ["Idle", "Run", "Hold", "Tool", "Alarm", "Home", "Pause", "Sleep"])
def test_snapshot_state_passthrough(state):
    a = make_adapter(cnc=StubCNC(state=state, target_tool=2))
    s = a._make_snapshot()
    assert s["state"] == state and s["connected"] is True
    if state == "Tool":
        assert s["target_tool"] == 2 and s["target_tool_name"] == "Flat 1 mm (End Mill, Ø 1 mm)"
    else:
        assert s["target_tool"] == -1 and s["target_tool_name"] == ""


def test_snapshot_not_connected_when_no_stream_or_na():
    a = make_adapter(root=StubRoot(controller=types.SimpleNamespace(stream=None, sendNUM=0, loadNUM=0)))
    assert a._make_snapshot()["connected"] is False
    a = make_adapter(cnc=StubCNC(state="N/A"))
    s = a._make_snapshot()
    assert s["connected"] is False and s["firmware_version"] == "" and s["model"] == "" and s["tool_name"] == ""


def test_playing_false_while_disconnected():
    """F8 contract: playing is false whenever connected is false (stale is_playing / app.playing)."""
    cnc = StubCNC(state="Run", is_playing=1, playedlines=500)
    root = StubRoot(controller=types.SimpleNamespace(stream=None, sendNUM=0, loadNUM=0))
    a = make_adapter(cnc=cnc, app=make_app(playing=True), root=root)
    s = a._make_snapshot()
    assert s["connected"] is False and s["playing"] is False and s["progress"]["remaining"] is None
    cnc.vars["state"] = "N/A"
    a._root.controller.stream = object()
    s = a._make_snapshot()
    assert s["connected"] is False and s["playing"] is False


def test_playing_running_job():
    a = make_adapter(cnc=StubCNC(state="Run", is_playing=1, playedlines=120, playedpercent=40))
    s = a._make_snapshot()
    assert s["playing"] is True and s["progress"]["lines"] == 120 and s["progress"]["remaining"] == 120.0


@pytest.mark.parametrize("field,value", [
    ("uploading", True), ("sendNUM", 1), ("loadNUM", 2), ("loading_file", True), ("viewer", True)])
def test_snapshot_busy_sources(field, value):
    root = StubRoot()
    if field in ("sendNUM", "loadNUM"):
        setattr(root.controller, field, value)
    elif field == "viewer":
        root.gcode_viewer.line_times_job_show_progress = value
    else:
        setattr(root, field, value)
    s = make_adapter(root=root)._make_snapshot()
    assert s["busy"] is True
    assert s["controller_loading"] is (field in ("loading_file", "viewer"))
    with pytest.raises(core.ActionError) as ei:
        core.check_upload_guard(s)
    assert ei.value.code == "busy"


def test_loading_file_missing_attribute_is_not_loading():
    root = StubRoot()
    assert not hasattr(root, "loading_file")  # Makera has no class default before the first load
    assert make_adapter(root=root)._make_snapshot()["controller_loading"] is False


def test_load_grace_after_our_upload_until_loading_seen():
    """F4: between select_file and load_start (~0.1-0.3 s) the Controller is not 'loading' yet."""
    a = make_adapter()
    a._await_load_until = 1e18
    assert a._make_snapshot()["controller_loading"] is True
    a._root.loading_file = True
    assert a._make_snapshot()["controller_loading"] is True
    a._root.loading_file = False  # load finished -> grace already cleared
    assert a._make_snapshot()["controller_loading"] is False


def test_controller_upload_busy_includes_loading():
    a = make_adapter()
    assert a._controller_upload_busy() is False
    a._root.loading_file = True
    assert a._controller_upload_busy() is True


def test_tool_name_hidden_during_wait_and_before_firmware_known():
    """F9: on connect the firmware reports tool 0 during Wait -> no "Probe" flash."""
    cnc = StubCNC(state="Wait", tool=0)
    app = make_app(fw_version_digitized=0)
    root = StubRoot(fw_version="")
    a = make_adapter(cnc=cnc, app=app, root=root)
    s = a._make_snapshot()
    assert s["tool"] == 0 and s["tool_name"] == ""
    cnc.vars["state"] = "Idle"  # Idle but firmware still unknown
    assert a._make_snapshot()["tool_name"] == ""
    app.fw_version_digitized = FW_231C
    root.fw_version = "2.3.1c-sim"
    assert a._make_snapshot()["tool_name"] == "Probe"  # real probe on the spindle -> named


# --------------------------------------------------------------------------- _playing (F1)
P = adapter_mod.KivyControllerAdapter._playing


def test_playing_community_uses_is_playing_not_app_playing():
    app = make_app(playing=True)  # stale app.playing (computed from playedlines before fw was known)
    root = StubRoot()
    assert P(app, root, {"state": "Idle", "is_playing": 0, "playedlines": 34}) is False
    assert P(make_app(playing=False), root, {"state": "Idle", "is_playing": 1, "playedlines": 34}) is True


def test_playing_stock_firmware_mirrors_controller_playedlines_rule():
    app = make_app(is_community_firmware=False, fw_version_digitized=Fw(1, 0, 3))
    root = StubRoot(fw_version="1.0.3")
    assert P(app, root, {"state": "Run", "is_playing": 0, "playedlines": 10}) is True
    assert P(app, root, {"state": "Idle", "is_playing": 0, "playedlines": -1}) is False
    assert P(app, root, {"state": "Idle", "is_playing": 0, "playedlines": 0}) is False


def test_playing_old_community_below_2_1_uses_playedlines():
    app = make_app(is_community_firmware=True, fw_version_digitized=FW_200)
    root = StubRoot(fw_version="2.0.0c")
    assert P(app, root, {"state": "Run", "is_playing": 0, "playedlines": 10}) is True
    assert P(app, root, {"state": "Idle", "playedlines": -1}) is False


def test_playing_firmware_unknown_uses_flag():
    app = make_app(playing=True, fw_version_digitized=0, is_community_firmware=False)
    root = StubRoot(fw_version="2.3.1c-sim")  # fw_version already set at main.py:4283, rest not yet
    assert P(app, root, {"state": "Idle", "is_playing": 0, "playedlines": 34}) is False
    assert P(app, root, {"state": "Run", "is_playing": 1, "playedlines": 34}) is True


def test_playing_never_while_disconnected():
    app = make_app(playing=True)
    assert P(app, StubRoot(), {"state": "Run", "is_playing": 1}, connected=False) is False
    assert P(app, StubRoot(), {"state": "N/A", "is_playing": 1}) is False


def Fw(a, b, c):
    return a * 1000000 + b * 1000 + c


def test_reconnect_while_idle_after_job_produces_no_job_events():
    """F1 regression (simulator sequence, Controller 2.3.0 + fw 2.3.1c): after a finished job,
    disconnect + connect while idle. The status P field still carries the last job's line count
    (playedlines 34, is_playing 0). Until _apply_detected_firmware ran, the Controller computed
    app.playing = playedlines > 0 = True, while root.fw_version was already set."""
    cnc = StubCNC(state="Idle", tool=3, playedlines=34, playedpercent=100, playedseconds=210, is_playing=0)
    app = make_app()
    root = StubRoot()
    a = make_adapter(cnc=cnc, app=app, root=root)
    events = []
    a.hub.add_listener(events.append)

    def tick():
        a.hub.publish(a._make_snapshot())

    for _ in range(4):
        tick()  # idle after the job
    # --- disconnect (Controller.py:1754: stream None, state N/A; main.py:7222-7227 resets fw info)
    root.controller.stream = None
    cnc.vars["state"] = "N/A"
    app.fw_version_digitized, app.is_community_firmware, root.fw_version = 0, False, ""
    for _ in range(8):
        tick()
    # --- reconnect: Wait, first status (P keeps the last job: 34 lines, is_playing 0)
    root.controller.stream = object()
    cnc.vars["state"] = "Wait"
    tick()
    cnc.vars["state"] = "Idle"
    app.playing = True  # Controller: playedlines > 0 while fw unknown
    tick()
    root.fw_version = "2.3.1c-sim"  # main.py:4283, the frame BEFORE _apply_detected_firmware
    for _ in range(3):
        tick()
    app.fw_version_digitized, app.is_community_firmware = FW_231C, True
    for _ in range(3):
        tick()
    app.playing = False  # next updateStatus
    for _ in range(4):
        tick()
    job = [e["type"] for e in events if e["type"].startswith("job")]
    assert job == []
    assert all(not s for s in [a._make_snapshot()["playing"]])


# --------------------------------------------------------------------------- tick (L9)
def test_tick_error_logging_rate_limited(caplog, monkeypatch):
    a = make_adapter()
    a._make_snapshot = lambda: 1 / 0
    now = [1000.0]
    monkeypatch.setattr(adapter_mod.time, "time", lambda: now[0])
    with caplog.at_level(logging.INFO, logger="carvera_web.adapter"):
        for _ in range(240):  # one minute at 4 Hz
            a._tick(0)
            now[0] += 0.25
        assert sum(1 for r in caplog.records if "snapshot failed" in r.getMessage()) == 1
        now[0] += 1
        a._tick(0)  # > 60 s after the first report
        msgs = [r.getMessage() for r in caplog.records if "snapshot failed" in r.getMessage()]
        assert len(msgs) == 2 and "240 failures" in msgs[1]
        a._make_snapshot = lambda: {"ready": True}
        a._tick(0)
        assert any("snapshot OK again" in r.getMessage() for r in caplog.records)
    assert a._tick_error_logged_at is None


# --------------------------------------------------------------------------- attach / detach
@pytest.fixture
def stub_kivy(monkeypatch):
    reg = {"registered": [], "unregistered": []}
    sl = types.ModuleType("carveracontroller.serial_listeners")
    sl.register_serial_listener = lambda cb: reg["registered"].append(cb) or "HANDLE"
    sl.unregister_serial_listener = lambda h: reg["unregistered"].append(h)
    app_obj = types.SimpleNamespace(root=StubRoot(), **vars(make_app()))
    kivy = types.ModuleType("kivy")
    kivy_app = types.ModuleType("kivy.app")
    kivy_app.App = types.SimpleNamespace(get_running_app=lambda: app_obj)
    monkeypatch.setitem(sys.modules, "kivy", kivy)
    monkeypatch.setitem(sys.modules, "kivy.app", kivy_app)
    monkeypatch.setitem(sys.modules, "carveracontroller.serial_listeners", sl)
    reg["app"] = app_obj
    return reg


class StubIntervalClock:
    def __init__(self):
        self.intervals = []

    def schedule_interval(self, fn, t):
        ev = types.SimpleNamespace(fn=fn, t=t, cancelled=False)
        ev.cancel = lambda: setattr(ev, "cancelled", True)
        self.intervals.append(ev)
        return ev


def test_attach_registers_listener_and_snapshot_interval(stub_kivy):
    a = make_adapter()
    a._app = a._root = None
    a._Clock = StubIntervalClock()
    a.attach()
    assert a.root is stub_kivy["app"].root
    assert len(stub_kivy["registered"]) == 1 and a._listener_handle == "HANDLE"
    (ev,) = a._Clock.intervals
    assert ev.t == 0.25 and not ev.cancelled
    assert a.hub.snapshot()["ready"] is True  # first tick published immediately
    # serial lines go to the hub
    stub_kivy["registered"][0](0, b" T2 End Mill\n")
    a.detach()
    assert ev.cancelled and stub_kivy["unregistered"] == ["HANDLE"]
    assert a._listener_handle is None and a._snapshot_event is None
    a.detach()  # idempotent
    assert stub_kivy["unregistered"] == ["HANDLE"]


def test_detach_restores_machine_dir_when_idle():
    a = make_adapter()
    a._saved_machine_dir = "/sd/user"
    a._root.file_popup.machine_dir = "/sd/gcodes"
    a.detach()
    assert a._root.file_popup.machine_dir == "/sd/user"


def test_detach_keeps_machine_dir_during_upload():
    """doUpload re-reads machine_dir after the transfer (main.py:6659) - do not change it on shutdown."""
    a = make_adapter()
    a._saved_machine_dir = "/sd/user"
    a._root.file_popup.machine_dir = "/sd/gcodes"
    a._root.uploading = True
    a.detach()
    assert a._root.file_popup.machine_dir == "/sd/gcodes"


# --------------------------------------------------------------------------- shutdown helpers (F6/F7)
def test_active_upload_names():
    a = make_adapter()
    assert a.active_upload() == ""
    a._upload_active = True
    a._upload = {"state": "uploading", "file": "job_1.nc"}
    assert a.active_upload() == "job_1.nc"
    a._upload_active = False
    a._root.uploading = True
    a._root.uploading_file = "/tmp/tmpabc/other.nc.lz"
    assert a.active_upload() == "other.nc"


def test_cleanup_controller_temp_dir_removes_mkdtemp_dir():
    d = tempfile.mkdtemp()  # exactly what Makera.__init__ does (main.py:2749)
    os.makedirs(os.path.join(d, "gcodes", ".lz"))
    open(os.path.join(d, "gcodes", "x.nc"), "w").close()
    a = make_adapter(root=StubRoot(temp_dir=d))
    assert a.controller_temp_dir() == os.path.realpath(d)
    assert a.cleanup_controller_temp_dir() is True
    assert not os.path.exists(d)
    assert a.cleanup_controller_temp_dir() is False  # already gone: no error


@pytest.mark.parametrize("make", [
    lambda tmp: None,
    lambda tmp: "",
    lambda tmp: str(tmp),  # pytest tmp dir: not a direct child of the system temp dir
    lambda tmp: tempfile.gettempdir(),  # the temp root itself
    lambda tmp: os.path.expanduser("~"),
])
def test_cleanup_controller_temp_dir_refuses_foreign_dirs(tmp_path, make):
    path = make(tmp_path)
    a = make_adapter(root=StubRoot(temp_dir=path))
    assert a.controller_temp_dir() is None
    assert a.cleanup_controller_temp_dir() is False
    if path:
        assert os.path.exists(path)


def test_cleanup_refuses_symlink_and_non_tmp_prefix():
    target = tempfile.mkdtemp()
    link = os.path.join(tempfile.gettempdir(), "tmp-cw-link-%d" % os.getpid())
    other = tempfile.mkdtemp(prefix="cwtest-")
    try:
        os.symlink(target, link)
        assert make_adapter(root=StubRoot(temp_dir=link)).controller_temp_dir() is None
        assert make_adapter(root=StubRoot(temp_dir=other)).controller_temp_dir() is None
        assert os.path.isdir(target) and os.path.isdir(other)
    finally:
        os.unlink(link)
        os.rmdir(target)
        os.rmdir(other)


def _raise_in_doUpload():
    def doUpload():
        if False:
            origin_path = 1  # noqa: F841
        return origin_path  # noqa: F821

    try:
        doUpload()
    except UnboundLocalError as e:
        return type(e), e, e.__traceback__


def test_known_upload_thread_bug_matcher():
    t, e, tb = _raise_in_doUpload()
    assert adapter_mod.is_known_upload_thread_bug(t, e, tb) is True
    assert adapter_mod.is_known_upload_thread_bug(ValueError, ValueError("origin_path"), tb) is False
    try:
        raise UnboundLocalError("cannot access local variable 'origin_path'")
    except UnboundLocalError as e2:
        assert adapter_mod.is_known_upload_thread_bug(type(e2), e2, e2.__traceback__) is False  # not doUpload


def test_not_connected_until_first_status_after_connect():
    """Launcher restart mid-job: on connect the Controller sets the placeholder state "Wait" while
    CNC.vars still hold defaults (is_playing None). Reporting connected=true + playing=false there would
    announce the running job as a NEW job (job_started) one tick later."""
    cnc = StubCNC(state="N/A", is_playing=None, playedlines=0, tool=-1)
    root = StubRoot(controller=types.SimpleNamespace(stream=None, sendNUM=0, loadNUM=0), fw_version="")
    a = make_adapter(cnc=cnc, app=make_app(fw_version_digitized=0, is_community_firmware=False), root=root)
    assert a._make_snapshot()["connected"] is False
    root.controller.stream = object()  # Controller.py:1709/1723
    cnc.vars["state"] = "Wait"
    s = a._make_snapshot()
    assert s["connected"] is False and s["playing"] is False and s["state"] == "Wait"
    cnc.vars.update(state="Run", is_playing=1, playedlines=120)  # first status
    s = a._make_snapshot()
    assert s["connected"] is True and s["playing"] is True
    # a later firmware "Wait" on the same connection stays connected
    cnc.vars["state"] = "Wait"
    assert a._make_snapshot()["connected"] is True


def test_reconnect_waits_for_status_again_and_times_out(monkeypatch):
    cnc = StubCNC(state="Idle")
    a = make_adapter(cnc=cnc)
    assert a._make_snapshot()["connected"] is True
    a._root.controller.stream = None
    cnc.vars["state"] = "N/A"
    assert a._make_snapshot()["connected"] is False
    a._root.controller.stream = object()
    cnc.vars["state"] = "Wait"
    assert a._make_snapshot()["connected"] is False
    a._conn_since -= adapter_mod.CONNECT_STATUS_TIMEOUT + 1  # firmware really says "Wait"
    assert a._make_snapshot()["connected"] is True
