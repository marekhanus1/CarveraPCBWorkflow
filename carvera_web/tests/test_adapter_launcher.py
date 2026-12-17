"""launcher.main() with a stubbed Controller (no Kivy, no window, no machine).

kivy / kivy.app / kivy.clock / carveracontroller.main / carveracontroller.CNC /
carveracontroller.serial_listeners are replaced by stub modules, so nothing touches KIVY_HOME
or a serial port.
"""

import logging
import os
import signal
import socket
import sys
import tempfile
import threading
import time
import types

import pytest

from carvera_web import adapter as adapter_mod
from carvera_web import launcher, logsetup

if "kivy" not in sys.modules:  # safety net: never let an accidental kivy import touch ~/.kivy
    os.environ.setdefault("KIVY_HOME", tempfile.mkdtemp(prefix="cw-test-kivyhome-"))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class StubClock:
    def __init__(self):
        self.pending = []
        self.intervals = []

    def schedule_once(self, fn, t=0):
        ev = types.SimpleNamespace(fn=fn, cancelled=False)
        ev.cancel = lambda: setattr(ev, "cancelled", True)
        self.pending.append(ev)
        return ev

    def schedule_interval(self, fn, t):
        ev = types.SimpleNamespace(fn=fn, t=t, cancelled=False)
        ev.cancel = lambda: setattr(ev, "cancelled", True)
        self.intervals.append(ev)
        return ev

    def run_pending(self):
        """One frame: run what is scheduled now (callbacks scheduled meanwhile wait for the next frame)."""
        now, self.pending = self.pending, []
        for ev in now:
            if not ev.cancelled:
                ev.fn(0)


class StubMakera:
    """Just enough of carveracontroller.main.Makera for adapter.attach / _make_snapshot / shutdown."""

    def __init__(self):
        self.controller = types.SimpleNamespace(stream=None, sendNUM=0, loadNUM=0)
        self.uploading = False
        self.fw_version = ""
        self.file_popup = types.SimpleNamespace(machine_dir="/sd/gcodes")
        self.temp_dir = tempfile.mkdtemp()  # main.py:2749
        open(os.path.join(self.temp_dir, "cached.nc"), "w").close()
        self.stop_run_called = 0

    def _is_popup_open(self):
        return False

    def stop_run(self):
        self.stop_run_called += 1


@pytest.fixture
def env(tmp_path, monkeypatch):
    clock = StubClock()
    app = types.SimpleNamespace(root=None, playing=False, selected_remote_filename="", fw_version_digitized=0,
                                is_community_firmware=False, model="", has_atc=False)
    reg = []
    mods = {
        "kivy": types.ModuleType("kivy"),
        "kivy.app": types.ModuleType("kivy.app"),
        "kivy.clock": types.ModuleType("kivy.clock"),
        "carveracontroller.main": types.ModuleType("carveracontroller.main"),
        "carveracontroller.CNC": types.ModuleType("carveracontroller.CNC"),
        "carveracontroller.serial_listeners": types.ModuleType("carveracontroller.serial_listeners"),
    }
    mods["kivy.app"].App = types.SimpleNamespace(get_running_app=lambda: app)
    mods["kivy.clock"].Clock = clock
    mods["carveracontroller.CNC"].CNC = types.SimpleNamespace(vars={"state": "N/A"})
    mods["carveracontroller.serial_listeners"].register_serial_listener = lambda cb: reg.append(cb) or len(reg)
    mods["carveracontroller.serial_listeners"].unregister_serial_listener = lambda h: None
    for k, v in mods.items():
        monkeypatch.setitem(sys.modules, k, v)
    import carveracontroller

    monkeypatch.setattr(carveracontroller, "main", mods["carveracontroller.main"], raising=False)
    # keep the test process clean: no root-logger file handler, no global excepthooks, no atexit
    monkeypatch.setattr(logsetup, "setup_logging", lambda *a, **k: str(tmp_path / "log"))
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    monkeypatch.setattr(launcher.atexit, "register", lambda *a, **k: None)
    monkeypatch.setattr(adapter_mod, "check_controller_version", lambda: "2.3.0")
    old_int, old_term = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
    port = free_port()
    pid_file = tmp_path / "run" / "launcher.pid"
    argv = ["launcher", "--port", str(port), "--jobs", str(tmp_path / "jobs"), "--log-dir", str(tmp_path / "logs"),
            "--bugreports", str(tmp_path / "br"), "--pid-file", str(pid_file)]
    lib = tmp_path / "tool_library.json"
    from carvera_web.jobs import DEFAULT_LIBRARY_PATH

    lib.write_bytes(open(DEFAULT_LIBRARY_PATH, "rb").read())
    argv += ["--library", str(lib)]
    monkeypatch.setattr(sys, "argv", argv)
    e = types.SimpleNamespace(clock=clock, app=app, cm=mods["carveracontroller.main"], port=port,
                              pid_file=str(pid_file), listeners=reg)
    yield e
    signal.signal(signal.SIGINT, old_int)
    signal.signal(signal.SIGTERM, old_term)


def _http_ok(port):
    import urllib.request

    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/state" % port, timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def test_sigterm_takes_graceful_path(env, caplog):
    root = StubMakera()
    seen = {}

    def fake_main():
        env.clock.run_pending()  # first frame: App not built yet -> hook re-schedules itself
        env.app.root = root  # MakeraApp.build()
        env.clock.run_pending()
        seen["attached"] = bool(env.listeners) and len(env.clock.intervals) == 1
        seen["http"] = _http_ok(env.port)
        root.uploading = True  # an upload is running when systemd stops us
        root.uploading_file = os.path.join(root.temp_dir, "job_1.nc.lz")
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(5)  # the SIGTERM handler raises KeyboardInterrupt here
        seen["not_interrupted"] = True

    env.cm.main = fake_main
    with caplog.at_level(logging.INFO):
        launcher.main()
    assert seen == {"attached": True, "http": True}
    assert root.stop_run_called == 1
    assert not os.path.exists(root.temp_dir)  # F6
    assert env.clock.intervals[0].cancelled
    assert not _http_ok(env.port)
    msgs = [r.getMessage() for r in caplog.records]
    assert any("stop requested" in m for m in msgs)
    assert any("stopping during upload of job_1.nc; SD file state unknown" in m for m in msgs)  # F7
    assert [r.levelno for r in caplog.records if "stopping during upload" in r.getMessage()] == [logging.WARNING]
    assert any("launcher stopped" in m for m in msgs)
    assert not os.path.exists(env.pid_file)  # released


def test_pid_file_busy_exits_3(env):
    holder = logsetup.acquire_pid_file(env.pid_file)
    called = []
    env.cm.main = lambda: called.append(1)
    try:
        with pytest.raises(SystemExit) as ei:
            launcher.main()
        assert ei.value.code == 3
        assert called == []
    finally:
        logsetup.release_pid_file(holder)


def test_web_port_busy_controller_still_runs(env, caplog):
    root = StubMakera()
    ran = []
    blocker = socket.socket()
    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    blocker.bind(("127.0.0.1", env.port))
    blocker.listen(1)

    def fake_main():
        env.app.root = root
        env.clock.run_pending()
        ran.append(bool(env.listeners))  # adapter still attached (snapshots for nobody, harmless)

    env.cm.main = fake_main
    try:
        with caplog.at_level(logging.INFO):
            launcher.main()
    finally:
        blocker.close()
    assert ran == [True]
    assert any("web server NOT started" in r.getMessage() for r in caplog.records)
    assert root.stop_run_called == 1 and not os.path.exists(root.temp_dir)


def test_known_bug_filter_downgrades_doUpload_unboundlocalerror(caplog):
    prev_calls = []
    old = threading.excepthook
    threading.excepthook = lambda args: prev_calls.append(args.exc_type)
    try:
        launcher.install_known_bug_filter(adapter_mod)

        def doUpload():
            if False:
                origin_path = 1  # noqa: F841
            return origin_path  # noqa: F821

        def other():
            raise RuntimeError("boom")

        with caplog.at_level(logging.WARNING, logger="carvera_web.launcher"):
            for fn in (doUpload, other):
                t = threading.Thread(target=fn, name="Thread-X (%s)" % fn.__name__)
                t.start()
                t.join()
    finally:
        threading.excepthook = old
    assert prev_calls == [RuntimeError]  # the known bug did not reach the crash hook
    w = [r for r in caplog.records if "known Controller 2.3.0 bug" in r.getMessage()]
    assert len(w) == 1 and w[0].levelno == logging.WARNING
