"""deploy/carvera-web-{restart,stop,start}.sh against fake servers / dummies (subprocesses, free ports).

Safety of the tests themselves:
- every script run gets explicit --port/--pid-file (=> implied --no-systemd) or test env values,
  CARVERA_WEB_CONF=/nonexistent, a scratch CARVERA_WEB_LOG_DIR,
- `systemctl` is a PATH stub (never the real user manager),
- CARVERA_WEB_PYTHON is a guard wrapper that maps "-m carvera_web.launcher" to the FAKE server
  (with scratch dirs) and refuses anything else, so even a buggy start never runs the real Controller.
"""

import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import requests

from carvera_web.jobs import DEFAULT_LIBRARY_PATH

from .helpers import REPO, free_port

DEPLOY = REPO / "deploy"
pytestmark = pytest.mark.skipif(
    not all(shutil.which(x) for x in ("bash", "curl", "flock", "timeout", "setsid")),
    reason="bash/curl/flock/timeout/setsid required")

# ---------------------------------------------------------------------------------------- helpers

SYSTEMCTL_STUB = r"""#!/bin/bash
echo "$*" >> "$STUB_LOG"
case "$*" in
  "--user show-environment")
    [ "${STUB_SD:-0}" = 1 ] || exit 1
    echo "DISPLAY=${STUB_DISPLAY:-:0}"; echo "XAUTHORITY=/stub/xauth" ;;
  "--user is-active --quiet "*) [ "${STUB_ACTIVE:-0}" = 1 ] ;;
  "--user is-enabled --quiet "*) [ "${STUB_ENABLED:-0}" = 1 ] ;;
  "--user show -p MainPID --value "*) echo "${STUB_MAINPID:-0}" ;;
  "--user show -p ActiveState --value "*) echo active ;;
  *) exit 0 ;;
esac
"""

# Dummy "launcher": a package named carvera_web in a scratch dir, run as `-m carvera_web.fake_server`
# (exact cmdline the scripts accept). Holds the flock-ed PID file, serves /api/state and /api/jobs
# from files in DUMMY_DIR ("__NOW__" -> time.time(); missing file -> HTTP 500), signal behaviour
# from DUMMY_SIGNALS: exit (default) | ignore_int | ignore_all.
DUMMY_MAIN = r'''
import fcntl, os, signal, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
d = os.environ["DUMMY_DIR"]
a = sys.argv[1:]
port, pidf = int(a[a.index("--port") + 1]), a[a.index("--pid-file") + 1]
mode = os.environ.get("DUMMY_SIGNALS", "exit")
if mode in ("ignore_int", "ignore_all"):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
else:
    signal.signal(signal.SIGINT, signal.default_int_handler)
if mode == "ignore_all":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
f = open(pidf, "a+")
fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
os.ftruncate(f.fileno(), 0)
os.pwrite(f.fileno(), b"%d\n" % os.getpid(), 0)

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        name = {"/api/state": "state.json", "/api/jobs": "jobs.json"}.get(self.path)
        try:
            body = open(os.path.join(d, name), "rb").read().replace(b"__NOW__", str(time.time()).encode())
        except (TypeError, OSError):
            self.send_response(500); self.end_headers(); return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass

srv = HTTPServer(("127.0.0.1", port), H)
open(os.path.join(d, "dummy_up"), "w").write(str(os.getpid()))
try:
    srv.serve_forever()
except KeyboardInterrupt:
    pass
'''

IDLE = {"ready": True, "ts": "__NOW__", "connected": True, "state": "Idle", "playing": False,
        "busy": False, "upload_in_progress": False, "upload": {"state": "idle", "file": ""}}


def _state_body(**kw):
    d = dict(IDLE)
    for k, v in kw.items():
        if v is _DEL:
            d.pop(k, None)
        else:
            d[k] = v
    return json.dumps(d).replace('"__NOW__"', "__NOW__")


_DEL = object()


def _wait(pred, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.05)
    return False


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # zombie of our own child counts as dead
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().split(")")[-1].split()[0] != "Z"
    except OSError:
        return False


@pytest.fixture
def env(tmp_path):
    """Base environment for the scripts (systemctl stub, guard python wrapper, scratch dirs)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "systemctl"
    stub.write_text(SYSTEMCTL_STUB)
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    lib = tmp_path / "tool_library.json"
    shutil.copyfile(DEFAULT_LIBRARY_PATH, lib)
    wrapper = bin_dir / "launcher-python"
    wrapper.write_text(textwrap.dedent("""\
        #!/bin/bash
        # test guard: never run the real launcher; map it to the fake server with scratch dirs
        [ "$1" = -m ] && [ "$2" = carvera_web.launcher ] || {{ echo "guard: refusing $*" >&2; exit 99; }}
        shift 2
        [ -n "${{WRAPPER_FAIL:-}}" ] && {{ echo "guard: simulated crash" >&2; exit 1; }}
        exec {py} -m carvera_web.fake_server "$@" --jobs {t}/wjobs --library {lib} --log-dir {t}/wlogs \\
            --bugreports {t}/wbr --speed 2 --tool-wait 1000
        """).format(py=sys.executable, t=tmp_path, lib=lib))
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    e = {k: v for k, v in os.environ.items()
         if not k.startswith("CARVERA_WEB_") and k not in ("SSH_CONNECTION", "WAYLAND_DISPLAY", "PYTHONPATH")}
    e.update(PATH="%s:%s" % (bin_dir, os.environ.get("PATH", "")), LC_ALL="C.UTF-8",
             CARVERA_WEB_CONF="/nonexistent", CARVERA_WEB_LOG_DIR=str(tmp_path / "slogs"),
             CARVERA_WEB_PYTHON=str(wrapper), CARVERA_WEB_PORT=str(free_port()),
             CARVERA_WEB_PID_FILE=str(tmp_path / "default-test.pid"),
             STUB_LOG=str(tmp_path / "systemctl.log"), DISPLAY=":99", TMPDIR=str(tmp_path))
    return e


def _run(name, env, *args, timeout=60, **extra_env):
    e = dict(env)
    e.update({k: str(v) for k, v in extra_env.items()})
    r = subprocess.run(["bash", str(DEPLOY / name), *map(str, args)], capture_output=True, text=True,
                       env=e, timeout=timeout)
    return r.returncode, r.stdout + r.stderr


def _script(name, env, port, pid_file, *extra, **extra_env):
    return _run(name, env, "--port", port, "--pid-file", pid_file, *extra, **extra_env)


def _stub_calls(env):
    p = env["STUB_LOG"]
    return open(p).read() if os.path.exists(p) else ""


@pytest.fixture
def fake(tmp_path):
    port = free_port()
    lib = tmp_path / "fake_library.json"
    shutil.copyfile(DEFAULT_LIBRARY_PATH, lib)
    pid_file = tmp_path / "run" / "fake.pid"
    log = open(tmp_path / "fake.out", "w")
    proc = subprocess.Popen(
        [sys.executable, "-m", "carvera_web.fake_server", "--port", str(port), "--jobs", str(tmp_path / "jobs"),
         "--library", str(lib), "--log-dir", str(tmp_path / "logs"), "--bugreports", str(tmp_path / "br"),
         "--pid-file", str(pid_file), "--speed", "2", "--tool-wait", "1000"],
        cwd=str(REPO), stdout=log, stderr=subprocess.STDOUT)
    base = "http://127.0.0.1:%d" % port
    for _ in range(100):
        try:
            requests.get(base + "/api/state", timeout=1)
            break
        except requests.RequestException:
            time.sleep(0.1)
    else:
        proc.kill()
        raise AssertionError((tmp_path / "fake.out").read_text())
    html = requests.get(base + "/").text
    token = re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)

    def scenario(name):
        r = requests.post(base + "/api/fake/scenario", data=json.dumps({"name": name}),
                          headers={"Origin": base, "X-CSRF-Token": token, "Content-Type": "application/json"})
        assert r.status_code == 200, r.text

    def state():
        return requests.get(base + "/api/state").json()

    yield {"port": port, "pid_file": pid_file, "proc": proc, "scenario": scenario, "state": state,
           "tmp": tmp_path}
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
    log.close()


class Dummy:
    def __init__(self, tmp_path, signals="exit", name="dummy"):
        self.dir = tmp_path / name
        pkg = self.dir / "pkg" / "carvera_web"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("")
        (pkg / "fake_server.py").write_text(DUMMY_MAIN)
        self.port = free_port()
        self.pid_file = self.dir / "dummy.pid"
        self.set_state(_state_body())
        self.set_jobs("[]")
        e = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONSAFEPATH")}
        e.update(DUMMY_DIR=str(self.dir), DUMMY_SIGNALS=signals)
        self.proc = subprocess.Popen([sys.executable, "-m", "carvera_web.fake_server", "--port", str(self.port),
                                      "--pid-file", str(self.pid_file)], cwd=str(self.dir / "pkg"), env=e,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # make sure the DUMMY started (not the real fake server from the repo)
        if not _wait(lambda: (self.dir / "dummy_up").exists(), 10):
            self.proc.kill()
            raise AssertionError("dummy did not start")
        assert (self.dir / "dummy_up").read_text() == str(self.proc.pid)

    @property
    def pid(self):
        return self.proc.pid

    def set_state(self, body):
        (self.dir / "state.json").write_text(body)

    def set_jobs(self, body):
        if body is None:
            (self.dir / "jobs.json").unlink(missing_ok=True)
        else:
            (self.dir / "jobs.json").write_text(body)

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(10)


@pytest.fixture
def dummies(tmp_path):
    made = []

    def make(signals="exit"):
        d = Dummy(tmp_path, signals, name="dummy%d" % len(made))
        made.append(d)
        return d

    yield make
    for d in made:
        d.close()


# ------------------------------------------------------------------------- integration with the fake

def test_restart_refuses_during_job_and_tool_change_allows_idle(fake, env):
    port, pid_file = fake["port"], fake["pid_file"]
    assert _wait(lambda: pid_file.exists())
    pid = pid_file.read_text().strip()
    assert pid == str(fake["proc"].pid)

    # a fake server must not be "restarted" into the real Controller
    rc, out = _script("carvera-web-restart.sh", env, port, pid_file, "--dry-run")
    assert rc == 1 and "fake server" in out, out
    rc, out = _script("carvera-web-restart.sh", env, port, pid_file, "--dry-run", "--force")
    assert rc == 1 and "fake server" in out, out

    allow = {"CARVERA_WEB_ALLOW_FAKE": 1}
    # Idle -> allowed; dry-run names the process and the start command but touches nothing
    rc, out = _script("carvera-web-restart.sh", env, port, pid_file, "--dry-run", **allow)
    assert rc == 0, out
    assert "kontrola stavu OK" in out
    assert "[dry-run] zastavil bych proces %s" % pid in out
    assert "[dry-run] potom bych spustil" in out and "carvera_web.launcher" in out
    assert "grafická relace z prostředí: DISPLAY=:99" in out
    assert fake["proc"].poll() is None

    # running job -> refused with exit 2 and a Czech reason
    fake["scenario"]("start")  # speed 2: Run for ~5 s, then Tool (until tool_done)
    assert _wait(lambda: fake["state"]()["playing"])
    rc, out = _script("carvera-web-restart.sh", env, port, pid_file, "--dry-run", **allow)
    assert rc == 2, out
    assert "ODMÍTNUTO" in out and "běží úloha" in out
    rc, out = _script("carvera-web-stop.sh", env, port, pid_file, "--dry-run")
    assert rc == 2 and "ODMÍTNUTO" in out

    # waiting for a tool change -> refused
    assert _wait(lambda: fake["state"]()["state"] == "Tool")
    rc, out = _script("carvera-web-restart.sh", env, port, pid_file, "--dry-run", **allow)
    assert rc == 2 and "výměnu nástroje" in out, out

    # --force skips the check (still dry-run)
    rc, out = _script("carvera-web-restart.sh", env, port, pid_file, "--dry-run", "--force", **allow)
    assert rc == 0 and "--force" in out, out

    # job finishes -> Idle -> allowed again
    fake["scenario"]("tool_done")
    assert _wait(lambda: fake["state"]()["state"] == "Idle" and not fake["state"]()["playing"], timeout=30)
    rc, out = _script("carvera-web-stop.sh", env, port, pid_file, "--dry-run")
    assert rc == 0 and "[dry-run] zastavil bych proces %s" % pid in out, out
    assert fake["proc"].poll() is None
    assert "Traceback" not in out


def test_scripts_refuse_when_state_cannot_be_verified(fake, env):
    # PID file says "running" but nothing answers on that port -> exit 3, "web ... neodpovídá"
    assert _wait(lambda: fake["pid_file"].exists())
    rc, out = _script("carvera-web-stop.sh", env, free_port(), fake["pid_file"], "--dry-run")
    assert rc == 3 and "nelze ověřit" in out and "neodpovídá" in out, out


def test_start_detects_running_instance_and_stale_pid_file(fake, env, tmp_path):
    assert _wait(lambda: fake["pid_file"].exists())
    rc, out = _script("carvera-web-start.sh", env, fake["port"], fake["pid_file"], "--dry-run")
    assert rc == 0 and "už běží (PID %s)" % fake["proc"].pid in out, out
    stale = tmp_path / "stale.pid"
    stale.write_text("%d\n" % os.getpid())  # live pid, but nobody holds the lock -> stale
    rc, out = _script("carvera-web-start.sh", env, free_port(), stale, "--dry-run")
    assert rc == 0 and "[dry-run] spustil bych" in out, out
    rc, out = _script("carvera-web-stop.sh", env, free_port(), stale, "--dry-run")
    assert rc == 0 and "neběží" in out, out


def test_restart_real_run_with_fake_wrapper(fake, env, tmp_path):
    """Non-dry-run restart: SIGINT the fake, start a new one through the guard wrapper."""
    port, pid_file = fake["port"], fake["pid_file"]
    assert _wait(lambda: pid_file.exists())
    old = fake["proc"].pid
    rc, out = _script("carvera-web-restart.sh", env, port, pid_file, CARVERA_WEB_ALLOW_FAKE=1)
    new_pid = None
    try:
        assert rc == 0, out
        assert "posílám SIGINT procesu %d" % old in out and "kontrola stavu těsně před zastavením OK" in out
        assert fake["proc"].wait(5) is not None
        m = re.search(r"běží: PID (\d+)", out)
        assert m, out
        new_pid = int(m.group(1))
        assert new_pid != old and pid_file.read_text().strip() == str(new_pid)
        assert requests.get("http://127.0.0.1:%d/api/state" % port, timeout=2).json()["fake"] is True
        assert (tmp_path / "slogs" / "launcher.out").exists()
    finally:
        if new_pid is None and pid_file.exists():
            txt = pid_file.read_text().strip()
            new_pid = int(txt) if txt.isdigit() and int(txt) != old else None
        if new_pid:
            os.kill(new_pid, signal.SIGTERM)
            _wait(lambda: not _alive(new_pid), 10)


# ------------------------------------------------------------------------- fail-safe state check (D1)

STATE_CASES = [
    # (description, state body, jobs body or None for HTTP 500, expected rc, expected text)
    ("empty object", "{}", "[]", 3, "ready"),
    ("JSON list", "[]", "[]", 3, "není JSON objekt"),
    ("not JSON", "<html>hi</html>", "[]", 3, "není platný JSON"),
    ("not ready", json.dumps({"ready": False, "connected": False, "state": "N/A"}), "[]", 3, "ready"),
    ("stale ts", _state_body(ts=1), "[]", 3, "zastaralý"),
    ("future ts", _state_body(ts=time.time() + 3600), "[]", 3, "zastaralý"),
    ("missing ts", _state_body(ts=_DEL), "[]", 3, "'ts'"),
    ("ts as string", _state_body(ts="now"), "[]", 3, "'ts'"),
    ("missing playing", _state_body(playing=_DEL), "[]", 3, "'playing'"),
    ("playing as string", _state_body(playing="no"), "[]", 3, "'playing'"),
    ("missing state", _state_body(state=_DEL), "[]", 3, "'state'"),
    ("renamed keys", json.dumps({"ready": True, "ts": "__NOW__", "connected": True, "machine_state": "Run",
                                 "is_playing": True}).replace('"__NOW__"', "__NOW__"), "[]", 3, "chybí klíč"),
    ("upload as string", _state_body(upload="uploading"), "[]", 3, "'upload'"),
    ("busy as string", _state_body(busy="yes"), "[]", 3, "'busy'"),
    ("Door state", _state_body(state="Door"), "[]", 2, "stavu Door"),
    ("Run state", _state_body(state="Run"), "[]", 2, "stavu Run"),
    ("Hold state", _state_body(state="Hold"), "[]", 2, "stavu Hold"),
    ("Home state", _state_body(state="Home"), "[]", 2, "stavu Home"),
    ("Tool", _state_body(state="Tool"), "[]", 2, "výměnu nástroje"),
    ("playing while Idle", _state_body(playing=True, file="/sd/gcodes/a.nc", progress={"percent": 40}),
     "[]", 2, "běží úloha /sd/gcodes/a.nc (40 %)"),
    ("controller loading", _state_body(controller_loading=True), "[]", 2, "připojuje"),
    ("upload in progress", _state_body(upload_in_progress=True, upload={"state": "uploading", "file": "x.nc"}),
     "[]", 2, "přenos souboru do Carvery (x.nc)"),
    ("busy", _state_body(busy=True), "[]", 2, "přenáší / načítá"),
    ("generating", _state_body(), json.dumps([{"id": "j1", "name": "Deska", "status": "generating"}]), 2,
     "generuje se G-code (job Deska)"),
    ("jobs HTTP 500", _state_body(), None, 3, "/api/jobs"),
    ("jobs not a list", _state_body(), json.dumps({"jobs": []}), 3, "není JSON seznam"),
    ("jobs not JSON", _state_body(), "oops", 3, "/api/jobs není platný JSON"),
    ("Idle", _state_body(), "[]", 0, "kontrola stavu OK"),
    ("Alarm", _state_body(state="Alarm"), "[]", 0, "kontrola stavu OK"),
    ("Sleep", _state_body(state="Sleep"), "[]", 0, "kontrola stavu OK"),
    ("disconnected", _state_body(connected=False, state="N/A"), "[]", 0, "odpojeno"),
    ("progress null", _state_body(progress=None), "[]", 0, "kontrola stavu OK"),
    ("big jobs list (no argv limit)", _state_body(),
     json.dumps([{"id": "j%d" % i, "name": "x" * 200, "status": "ready"} for i in range(15000)]), 0,
     "kontrola stavu OK"),
]


def test_state_check_fails_safe(dummies, env):
    d = dummies()
    for desc, body, jobs, want_rc, want_text in STATE_CASES:
        d.set_state(body)
        d.set_jobs(jobs)
        rc, out = _script("carvera-web-stop.sh", env, d.port, d.pid_file, "--dry-run")
        assert rc == want_rc, (desc, out)
        assert want_text in out, (desc, out)
        assert "Traceback" not in out, (desc, out)
        if want_rc == 3:
            assert "nelze ověřit" in out and ("neplatná odpověď" in out or "neodpovídá" in out), (desc, out)
        if want_rc == 0:
            assert "[dry-run] zastavil bych proces %d" % d.pid in out, (desc, out)
    assert d.proc.poll() is None


def test_state_http_error_is_not_responding(dummies, env):
    d = dummies()
    (d.dir / "state.json").unlink()  # -> HTTP 500
    rc, out = _script("carvera-web-stop.sh", env, d.port, d.pid_file, "--dry-run")
    assert rc == 3 and "neodpovídá (/api/state)" in out, out


# ------------------------------------------------------------------------- unmanaged port (D2)

class _Plain(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"ready": True, "ts": time.time(), "connected": True, "state": "Idle",
                           "playing": False, "fake": True}).encode() if self.path == "/api/state" else b"[]"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def plain_http():
    srv = HTTPServer(("127.0.0.1", 0), _Plain)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def test_restart_and_start_refuse_unmanaged_port(plain_http, env, tmp_path):
    no_pid = tmp_path / "none.pid"
    for script, extra in (("carvera-web-restart.sh", ["--dry-run"]), ("carvera-web-restart.sh", []),
                          ("carvera-web-start.sh", ["--dry-run"]), ("carvera-web-start.sh", []),
                          ("carvera-web-restart.sh", ["--force"])):
        rc, out = _script(script, env, plain_http, no_pid, *extra)
        assert rc == 1 and "neumím zastavit" in out, (script, extra, out)
        assert "spouštím launcher" not in out
    rc, out = _script("carvera-web-stop.sh", env, plain_http, no_pid)
    assert rc == 1 and "neumím zastavit" in out, out
    assert not (tmp_path / "slogs" / "launcher.out").exists()


def test_start_refuses_non_http_listener(env, tmp_path):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    try:
        rc, out = _script("carvera-web-start.sh", env, s.getsockname()[1], tmp_path / "none.pid")
        assert rc == 1 and "neumím zastavit" in out, out
    finally:
        s.close()


# ------------------------------------------------------------------------- real stop path (signals, D4)

def test_stop_sigint(dummies, env):
    d = dummies("exit")
    rc, out = _script("carvera-web-stop.sh", env, d.port, d.pid_file, "--timeout", "5")
    assert rc == 0 and "posílám SIGINT procesu %d" % d.pid in out and "zastaveno." in out, out
    assert "kontrola stavu těsně před zastavením OK" in out
    assert d.proc.wait(5) is not None


def test_stop_sigterm_after_timeout(dummies, env):
    d = dummies("ignore_int")
    t0 = time.time()
    rc, out = _script("carvera-web-stop.sh", env, d.port, d.pid_file, "--timeout", "1")
    assert rc == 0 and "SIGTERM" in out, out
    assert d.proc.wait(5) == -signal.SIGTERM
    assert time.time() - t0 < 10


def test_stop_unkillable_then_force_sigkill(dummies, env):
    d = dummies("ignore_all")
    rc, out = _script("carvera-web-stop.sh", env, d.port, d.pid_file, "--timeout", "1",
                      CARVERA_WEB_TERM_TIMEOUT=1)
    assert rc == 4 and "nepodařilo zastavit" in out, out
    assert d.proc.poll() is None
    rc, out = _script("carvera-web-stop.sh", env, d.port, d.pid_file, "--timeout", "1", "--force",
                      CARVERA_WEB_TERM_TIMEOUT=1)
    assert rc == 0 and "SIGKILL" in out, out
    assert d.proc.wait(5) == -signal.SIGKILL


def test_stop_refused_while_working_sends_no_signal(dummies, env):
    d = dummies("exit")
    d.set_state(_state_body(state="Run", playing=True))
    rc, out = _script("carvera-web-stop.sh", env, d.port, d.pid_file)
    assert rc == 2, out
    assert "SIGINT" not in out and d.proc.poll() is None


@pytest.mark.parametrize("args, msg", [
    (["--timeout", "1.5"], "neplatný --timeout"),
    (["--timeout=abc"], "neplatný --timeout"),
    (["--timeout", "0"], "neplatný --timeout"),
    (["--timeout"], "potřebuje hodnotu"),
    (["--timeout", "--force"], "potřebuje hodnotu"),
    (["--port"], "potřebuje hodnotu"),
    (["--pid-file"], "potřebuje hodnotu"),
    (["--port", "abc"], "neplatný port"),
    (["--port", "70000"], "neplatný port"),
    (["--bogus"], "neznámá volba"),
])
def test_option_validation(env, args, msg):
    rc, out = _run("carvera-web-stop.sh", env, *args)
    assert rc == 1 and msg in out, out
    assert "syntax error" not in out and "unbound variable" not in out


def test_missing_launcher_python_is_an_error(env, tmp_path):
    rc, out = _script("carvera-web-start.sh", env, free_port(), tmp_path / "x.pid", "--dry-run",
                      CARVERA_WEB_PYTHON=tmp_path / "nope" / "python")
    assert rc == 1 and "neexistuje" in out, out


def test_wait_up_stops_when_child_dies(env, tmp_path):
    t0 = time.time()
    rc, out = _script("carvera-web-start.sh", env, free_port(), tmp_path / "x.pid", WRAPPER_FAIL=1)
    assert rc == 1 and "skončil hned po startu" in out and "simulated crash" in out, out
    assert time.time() - t0 < 15


# ------------------------------------------------------------------------- systemd branches (D3, D8a)

def test_explicit_port_ignores_active_unit(dummies, env):
    d = dummies("exit")
    sd = dict(STUB_SD=1, STUB_ACTIVE=1, STUB_ENABLED=1, STUB_MAINPID=12345)
    rc, out = _script("carvera-web-stop.sh", env, d.port, d.pid_file, "--dry-run", **sd)
    assert rc == 0 and "[dry-run] zastavil bych proces %d" % d.pid in out, out
    assert "systemctl" not in out
    rc, out = _script("carvera-web-stop.sh", env, d.port, d.pid_file, **sd)
    assert rc == 0 and "posílám SIGINT procesu %d" % d.pid in out, out
    assert d.proc.wait(5) is not None
    calls = _stub_calls(env)
    assert "stop" not in calls.replace("show-environment", ""), calls


def test_systemd_branch_when_unit_runs_our_process(dummies, env):
    d = dummies("exit")
    e = dict(env, CARVERA_WEB_PORT=str(d.port), CARVERA_WEB_PID_FILE=str(d.pid_file))
    sd = dict(STUB_SD=1, STUB_ACTIVE=1, STUB_ENABLED=1, STUB_MAINPID=d.pid)
    rc, out = _run("carvera-web-stop.sh", e, "--dry-run", **sd)
    assert rc == 0 and "[dry-run] zastavil bych: systemctl --user stop carvera-web.service" in out, out
    rc, out = _run("carvera-web-stop.sh", e, **sd)
    assert rc == 0 and "systemctl --user stop carvera-web.service" in out, out
    assert "--user stop carvera-web.service" in _stub_calls(env)
    assert d.proc.poll() is None  # the (stubbed) unit stop, not our signal
    # --no-systemd: the PID path even with an active unit
    rc, out = _run("carvera-web-stop.sh", e, "--dry-run", "--no-systemd", **sd)
    assert rc == 0 and "[dry-run] zastavil bych proces %d" % d.pid in out, out


def test_systemd_unit_with_other_mainpid_is_not_ours(dummies, env):
    d = dummies("exit")
    e = dict(env, CARVERA_WEB_PORT=str(d.port), CARVERA_WEB_PID_FILE=str(d.pid_file))
    rc, out = _run("carvera-web-restart.sh", e, "--dry-run", STUB_SD=1, STUB_ACTIVE=1, STUB_MAINPID=d.pid + 100000)
    assert rc == 0 and "[dry-run] zastavil bych proces %d" % d.pid in out, out
    assert "systemctl --user stop" not in out


def test_display_from_user_manager_over_ssh(env, tmp_path):
    args = ("carvera-web-start.sh", env, free_port(), tmp_path / "x.pid", "--dry-run")
    rc, out = _script(*args, STUB_SD=1, STUB_DISPLAY=":0", SSH_CONNECTION="10.0.0.2 5000 10.0.0.1 22",
                      DISPLAY="localhost:10.0")
    assert rc == 0 and "grafická relace ze systemd --user: DISPLAY=:0" in out, out
    rc, out = _script(*args, STUB_SD=1, STUB_DISPLAY=":0")
    assert rc == 0 and "grafická relace z prostředí: DISPLAY=:99" in out, out
    e = {k: v for k, v in env.items() if k != "DISPLAY"}
    rc, out = _script("carvera-web-start.sh", e, free_port(), tmp_path / "x.pid", "--dry-run")
    assert rc == 0 and "VAROVÁNÍ: není dostupná grafická relace" in out, out


# ------------------------------------------------------------------------- PID file (D6, D7)

def test_old_pid_in_locked_file_is_not_trusted(fake, env, tmp_path):
    """Lock held by a new owner that has not written its PID yet; the file still names another
    live carvera_web process (the fake) -> must not be treated as the running launcher."""
    assert _wait(lambda: fake["pid_file"].exists())
    pf = tmp_path / "other.pid"
    pf.write_text("%d\n" % fake["proc"].pid)
    holder = subprocess.Popen(["flock", "-n", str(pf), "sleep", "30"], start_new_session=True)
    try:
        assert _wait(lambda: subprocess.run(["flock", "-n", str(pf), "true"]).returncode != 0, 5)
        rc, out = _script("carvera-web-stop.sh", env, free_port(), pf, "--dry-run")
        assert rc == 0 and "neběží" in out and "zastavil bych" not in out, out
    finally:
        os.killpg(holder.pid, signal.SIGKILL)  # flock and its sleep child
        holder.wait()


def test_cmdline_match_is_exact(env, tmp_path):
    """A process that merely mentions carvera_web in its argv is not ours."""
    pf = tmp_path / "x.pid"
    code = ("import fcntl,os,sys,time; f=open(sys.argv[1],'a+'); fcntl.flock(f, fcntl.LOCK_EX); "
            "os.ftruncate(f.fileno(),0); os.pwrite(f.fileno(), b'%d' % os.getpid(), 0); time.sleep(30)")
    p = subprocess.Popen([sys.executable, "-c", code, str(pf), "carvera_web.launcher"])
    try:
        assert _wait(lambda: pf.exists() and pf.read_text().strip() == str(p.pid), 5)
        rc, out = _script("carvera-web-stop.sh", env, free_port(), pf, "--dry-run")
        assert rc == 0 and "neběží" in out, out
    finally:
        p.kill()
        p.wait()


def test_scripts_syntax():
    for f in ("common.sh", "carvera-web-start.sh", "carvera-web-stop.sh", "carvera-web-restart.sh", "install.sh",
              "carvera-web-gui.sh"):
        subprocess.run(["bash", "-n", str(DEPLOY / f)], check=True)
    for f in DEPLOY.glob("*.sh"):
        if f.name != "common.sh":
            assert os.access(f, os.X_OK), f


def test_desktop_files_valid():
    files = sorted(DEPLOY.glob("*.desktop"))
    assert {f.name for f in files} >= {"carvera-web.desktop", "carvera-hub.desktop", "carvera-hub-restart.desktop",
                                       "carvera-hub-stop.desktop"}
    for f in files:
        text = f.read_text()
        assert "Terminal=false" in text, f
        icon = re.search(r"^Icon=.*/deploy/icons/(.+)$", text, re.M)
        assert icon and (DEPLOY / "icons" / icon.group(1)).is_file(), f
    v = shutil.which("desktop-file-validate")
    if not v:
        pytest.skip("desktop-file-validate not installed")
    r = subprocess.run([v, *map(str, files)], capture_output=True, text=True)
    assert r.returncode == 0 and not r.stdout.strip(), r.stdout + r.stderr


def test_shellcheck_clean():
    sc = os.environ.get("SHELLCHECK") or shutil.which("shellcheck")
    if not sc:
        pytest.skip("shellcheck not installed (set SHELLCHECK=/path/to/shellcheck)")
    files = sorted(str(f) for f in DEPLOY.glob("*.sh"))
    for extra in ([], ["-x"]):
        r = subprocess.run([sc, *extra, *files], capture_output=True, text=True, cwd=str(REPO))
        assert r.returncode == 0, r.stdout + r.stderr


def test_safety_check_script_never_tracebacks(tmp_path):
    st = tmp_path / "s.json"
    jb = tmp_path / "j.json"
    for body in (b"\xff\xfe", b'{"ready": true, "ts": 1e999}', b"1", b""):
        st.write_bytes(body)
        jb.write_text("[]")
        r = subprocess.run([sys.executable, "-I", str(DEPLOY / "safety_check.py"), "check", str(st), str(jb)],
                           capture_output=True, text=True)
        assert r.returncode == 3 and not r.stderr, (body, r.stdout, r.stderr)
    r = subprocess.run([sys.executable, "-I", str(DEPLOY / "safety_check.py"), "check", str(tmp_path / "no")],
                       capture_output=True, text=True)
    assert r.returncode == 3 and not r.stderr


# ------------------------------------------------------------------------- host without systemd (MX Linux, sysvinit)

NO_SD = {"CARVERA_WEB_SYSTEMD_RUNDIR": "/nonexistent/run/systemd/system"}


def test_no_systemd_host_uses_pid_file_and_keeps_safety_check(dummies, env):
    """PID 1 is not systemd: even a systemctl that claims an active unit is never asked; stop/restart work
    with the PID file and the safety check still refuses while the machine works."""
    d = dummies("exit")
    e = dict(env, CARVERA_WEB_PORT=str(d.port), CARVERA_WEB_PID_FILE=str(d.pid_file), **NO_SD)
    sd = dict(STUB_SD=1, STUB_ACTIVE=1, STUB_ENABLED=1, STUB_MAINPID=d.pid)
    rc, out = _run("carvera-web-stop.sh", e, "--dry-run", **sd)
    assert rc == 0 and "systemd neběží jako init" in out and "[dry-run] zastavil bych proces %d" % d.pid in out, out
    rc, out = _run("carvera-web-restart.sh", e, "--dry-run", **sd)
    assert rc == 0 and "zastavil bych proces %d" % d.pid in out, out
    assert "potom bych spustil: (cd" in out and "setsid nohup" in out, out
    # machine waits for a tool change -> refused, no signal
    d.set_state(_state_body(state="Tool"))
    for script in ("carvera-web-restart.sh", "carvera-web-stop.sh"):
        rc, out = _run(script, e, **sd)
        assert rc == 2 and "ODMÍTNUTO" in out and "Tool" in out, out
        assert d.proc.poll() is None
    # web does not answer -> cannot verify (exit 3)
    d.set_jobs(None)
    rc, out = _run("carvera-web-restart.sh", e, **sd)
    assert rc == 3 and "nelze ověřit" in out, out
    d.set_jobs("[]")
    d.set_state(_state_body())
    rc, out = _run("carvera-web-stop.sh", e, **sd)
    assert rc == 0 and "posílám SIGINT procesu %d" % d.pid in out, out
    assert d.proc.wait(10) is not None
    assert _stub_calls(env) == "", _stub_calls(env)  # systemctl never called


def test_no_systemd_display_fallback_to_local_x_server(env, tmp_path):
    x11 = tmp_path / "x11"
    x11.mkdir()
    e = {k: v for k, v in env.items() if k != "DISPLAY"}
    e.update(NO_SD, CARVERA_WEB_X11_DIR=str(x11))
    args = ("carvera-web-start.sh", e, free_port(), tmp_path / "x.pid", "--dry-run")
    rc, out = _script(*args, STUB_SD=1)
    assert rc == 0 and "VAROVÁNÍ: není dostupná grafická relace" in out, out
    sock = socket.socket(socket.AF_UNIX)
    try:
        sock.bind(str(x11 / "X0"))
        rc, out = _script(*args, STUB_SD=1)
        assert rc == 0 and "lokálního X serveru: DISPLAY=:0" in out, out
        # SSH with a forwarded DISPLAY -> the local X server, not the remote one
        rc, out = _script(*args, STUB_SD=1, SSH_CONNECTION="10.0.0.2 5000 10.0.0.1 22", DISPLAY="localhost:10.0")
        assert rc == 0 and "lokálního X serveru: DISPLAY=:0" in out, out
        # a normal desktop session keeps its own DISPLAY
        rc, out = _script(*args, DISPLAY=":1")
        assert rc == 0 and "z prostředí: DISPLAY=:1" in out, out
    finally:
        sock.close()
    assert "show-environment" not in _stub_calls(env)


# ------------------------------------------------------------------------- deploy/install.sh

LIBS = ("libGL.so.1", "libmtdev.so.1", "libhidapi-hidraw.so.0", "libEGL.so.1", "libxcb-cursor.so.0",
        "libxkbcommon-x11.so.0", "libxcb-icccm.so.4", "libxcb-image.so.0", "libxcb-keysyms.so.1",
        "libxcb-render-util.so.0", "libxcb-shape.so.0", "libxcb-xkb.so.1")

VENV_PY_STUB = r"""#!/bin/bash
echo "$0 $*" >> "$STUB_LOG"
case "$*" in
  "-m pip install"*) exit 0 ;;
  *carvera-controller-community*) echo 2.3.0 ;;
  *PyQt6*) echo ok ;;
esac
exit 0
"""


# host-independent python3: version 3.13, venv/ensurepip importable, sysconfig include dir = $STUB_PYINC
SYS_PY_STUB = r"""#!/bin/bash
echo "python3 $*" >> "$STUB_LOG"
case "$*" in
  *sys.version_info*) echo 3.13 ;;
  *sysconfig*) echo "$STUB_PYINC" ;;
  "-m venv"*) exit 1 ;;
esac
exit 0
"""


def _exe(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


@pytest.fixture
def inst(tmp_path):
    """A scratch copy of the repo files install.sh needs + fake HOME + PATH stubs (sudo, systemctl, id …)."""
    repo = tmp_path / "repo"
    (repo / "deploy").mkdir(parents=True)
    for f in DEPLOY.iterdir():
        if f.is_file() and f.name != "carvera-web.conf":
            shutil.copy2(f, repo / "deploy" / f.name)
        elif f.is_dir() and f.name == "icons":
            shutil.copytree(f, repo / "deploy" / f.name)
    for f in ("requirements.txt", "requirements-dev.txt", "tool_library.json", "carvera_web/requirements.txt"):
        (repo / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / f, repo / f)
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    log = tmp_path / "stub.log"
    pyinc = tmp_path / "include" / "python3.13"
    pyinc.mkdir(parents=True)
    (pyinc / "Python.h").write_text("/* stub */\n")
    _exe(bin_dir / "python3", SYS_PY_STUB)
    _exe(bin_dir / "pcb2gcode", "#!/bin/bash\necho 3.0.4\necho 'Git commit: stub'\n")
    _exe(bin_dir / "sudo", '#!/bin/bash\necho "sudo $*" >> "$STUB_LOG"\nexit 1\n')
    _exe(bin_dir / "systemctl", '#!/bin/bash\necho "systemctl $*" >> "$STUB_LOG"\nexit 0\n')
    _exe(bin_dir / "id", '#!/bin/bash\ncase "$1" in -u) echo 1000;; -un) echo tester;; -nG) echo "$STUB_GROUPS";;'
                         ' *) echo "uid=1000(tester)";; esac\n')
    _exe(bin_dir / "getent", '#!/bin/bash\necho "dialout:x:20:$STUB_GETENT"\n')
    _exe(bin_dir / "xclip", "#!/bin/bash\nexit 0\n")
    _exe(bin_dir / "gio", '#!/bin/bash\necho "gio $*" >> "$STUB_LOG"\nexit ${STUB_GIO_RC:-0}\n')
    _exe(bin_dir / "xdg-user-dir", '#!/bin/bash\n[ "$1" = DESKTOP ] && echo "${STUB_DESKTOP:-$HOME/Desktop}" || echo "$HOME"\n')
    _exe(bin_dir / "fake-ldconfig", "#!/bin/bash\n" + "".join(
        "printf '\\t%s (libc6,x86-64) => /usr/lib/%s\\n'\n" % (lib, lib) for lib in LIBS))
    e = {k: v for k, v in os.environ.items()
         if not k.startswith(("CARVERA_", "XDG_CONFIG", "KIVY_")) and k not in ("PCB2GCODE",)}
    e.update(PATH="%s:%s" % (bin_dir, os.environ.get("PATH", "")), HOME=str(home), LC_ALL="C.UTF-8",
             STUB_LOG=str(log), STUB_GROUPS="tester", STUB_GETENT="", DISPLAY=":99", STUB_PYINC=str(pyinc),
             CARVERA_INSTALL_LDCONFIG=str(bin_dir / "fake-ldconfig"), **NO_SD)

    def run(*args, **extra):
        env2 = dict(e)
        env2.update({k: str(v) for k, v in extra.items()})
        r = subprocess.run(["bash", str(repo / "deploy" / "install.sh"), *args], capture_output=True, text=True,
                           env=env2, timeout=120, cwd=str(repo))
        return r.returncode, r.stdout + r.stderr

    def stub_log():
        return log.read_text() if log.exists() else ""

    def fake_venvs():
        for v in (repo / "carvera_web" / ".venv", repo / ".venv"):
            _exe(v / "bin" / "python", VENV_PY_STUB)

    return {"repo": repo, "home": home, "run": run, "log": stub_log, "fake_venvs": fake_venvs, "pyinc": pyinc}


def _tree(*roots):
    return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for r in roots for p in sorted(r.rglob("*"))}


def test_install_check_reports_missing_and_changes_nothing(inst):
    auto = inst["home"] / ".config" / "autostart"
    auto.mkdir(parents=True)
    (auto / "carvera-controller.desktop").write_text("[Desktop Entry]\nExec=/opt/CarveraController/carveracontroller\n")
    old = subprocess.Popen(["bash", "-c", "exec -a /opt/CarveraController/carveracontroller sleep 30"])
    try:
        assert _wait(lambda: "carveracontroller" in open("/proc/%d/cmdline" % old.pid).read(), 5)
        before = _tree(inst["repo"], inst["home"])
        rc, out = inst["run"]("--check")
        after = _tree(inst["repo"], inst["home"])
    finally:
        old.kill()
        old.wait()
    assert rc == 1, out
    assert "jen kontrola, nic neměním" in out
    assert "[CHYBÍ]  carvera_web/.venv neexistuje" in out and "[CHYBÍ]  .venv neexistuje" in out, out
    assert "není ve skupině dialout" in out and "sudo usermod -aG dialout tester" in out, out
    assert "běží jiný (starý?) Carvera Controller: PID %d" % old.pid in out, out
    assert "autostart starého Controlleru" in out and "carvera-controller.desktop" in out, out
    assert "init: NENÍ systemd" in out and "pcb2gcode 3.0.4" in out, out
    assert before == after  # nothing created / modified
    assert "hlavičky Pythonu (%s/Python.h)" % inst["pyinc"] in out, out
    assert "sudo" not in inst["log"]() and "systemctl" not in inst["log"]()


def test_install_check_relogin_hint_and_missing_pcb2gcode(inst):
    rc, out = inst["run"]("--check", STUB_GETENT="tester", PCB2GCODE="/nonexistent/pcb2gcode")
    assert rc == 1
    assert "odhlas se a znovu přihlas" in out, out
    assert "[CHYBÍ]  pcb2gcode: /nonexistent/pcb2gcode (PCB2GCODE z prostředí) neexistuje" in out, out


def _pcb2gcode_section(out):
    start = out.index("pcb2gcode (jen pro PCB joby")
    end = out.index("\n=", start) if "\n=" in out[start:] else len(out)
    return out[start:end]


def _no_pcb2gcode_path(inst, tmp_path):
    """PATH with the install stubs but without any pcb2gcode (stub dir copied minus pcb2gcode)."""
    bin2 = tmp_path / "bin-nopcb"
    bin2.mkdir()
    for f in (tmp_path / "bin").iterdir():
        if f.name != "pcb2gcode":
            shutil.copy2(f, bin2 / f.name)
    dirs = [d for d in os.environ["PATH"].split(":") if d and not os.path.exists(os.path.join(d, "pcb2gcode"))]
    return ":".join([str(bin2)] + dirs)


def _fake_pcb2gcode(path, version="3.0.4"):
    _exe(path, "#!/bin/bash\necho %s\n" % version)
    return path


def test_install_check_pcb2gcode_from_conf_only(inst, tmp_path):
    binp = _fake_pcb2gcode(tmp_path / "local" / "bin" / "pcb2gcode")
    (inst["repo"] / "deploy" / "carvera-web.conf").write_text("CARVERA_WEB_PORT=8765\nPCB2GCODE='%s'\n" % binp)
    rc, out = inst["run"]("--check", PATH=_no_pcb2gcode_path(inst, tmp_path))
    sec = _pcb2gcode_section(out)
    assert "[ OK ]   pcb2gcode 3.0.4 (%s, z carvera-web.conf)" % binp in sec, out
    assert "CHYBÍ" not in sec, out
    assert "není v PATH" in sec and "hubu to nevadí" in sec, out


def test_install_check_pcb2gcode_from_env(inst, tmp_path):
    binp = _fake_pcb2gcode(tmp_path / "envbin" / "pcb2gcode")
    rc, out = inst["run"]("--check", PATH=_no_pcb2gcode_path(inst, tmp_path), PCB2GCODE=binp)
    sec = _pcb2gcode_section(out)
    assert "[ OK ]   pcb2gcode 3.0.4 (%s, prostředí)" % binp in sec, out
    assert "CHYBÍ" not in sec, out


def test_install_check_pcb2gcode_conf_beats_env(inst, tmp_path):
    conf_bin = _fake_pcb2gcode(tmp_path / "confbin" / "pcb2gcode")
    env_bin = _fake_pcb2gcode(tmp_path / "envbin" / "pcb2gcode", "9.9.9")
    (inst["repo"] / "deploy" / "carvera-web.conf").write_text("PCB2GCODE=%s\n" % conf_bin)
    rc, out = inst["run"]("--check", PCB2GCODE=env_bin)
    sec = _pcb2gcode_section(out)
    assert "[ OK ]   pcb2gcode 3.0.4 (%s, z carvera-web.conf)" % conf_bin in sec, out
    assert "hub použije hodnotu z carvera-web.conf (%s); PCB2GCODE z prostředí (%s) se ignoruje" \
        % (conf_bin, env_bin) in sec, out
    assert "9.9.9" not in sec, out


def test_install_check_pcb2gcode_conf_path_missing(inst, tmp_path):
    (inst["repo"] / "deploy" / "carvera-web.conf").write_text("PCB2GCODE=/nonexistent/x/pcb2gcode\n")
    rc, out = inst["run"]("--check")  # a pcb2gcode in PATH must not hide the broken conf entry
    assert rc == 1
    sec = _pcb2gcode_section(out)
    assert "[CHYBÍ]  pcb2gcode: /nonexistent/x/pcb2gcode (PCB2GCODE v deploy/carvera-web.conf) neexistuje" in sec, out


def test_install_check_pcb2gcode_only_on_path(inst, tmp_path):
    rc, out = inst["run"]("--check")
    sec = _pcb2gcode_section(out)
    assert "[ OK ]   pcb2gcode 3.0.4 (%s, PATH)" % (tmp_path / "bin" / "pcb2gcode") in sec, out
    assert "CHYBÍ" not in sec and "info" not in sec, out


def test_install_check_pcb2gcode_missing_everywhere(inst, tmp_path):
    rc, out = inst["run"]("--check", PATH=_no_pcb2gcode_path(inst, tmp_path))
    assert rc == 1
    assert "[CHYBÍ]  pcb2gcode není v PATH ani v PCB2GCODE" in _pcb2gcode_section(out), out


def test_install_check_conf_is_never_executed(inst, tmp_path):
    marker = tmp_path / "pwned"
    (inst["repo"] / "deploy" / "carvera-web.conf").write_text(
        "PCB2GCODE=$(touch %s)\nPCB2GCODE2=`touch %s`\n" % (marker, marker))
    rc, out = inst["run"]("--check")
    assert not marker.exists(), out
    assert "[CHYBÍ]  pcb2gcode: $(touch %s)" % marker in _pcb2gcode_section(out), out
    rc, out = inst["run"](STUB_GROUPS="tester dialout")  # install mode reads the conf too
    assert not marker.exists(), out


def test_install_mode_with_stub_venvs(inst):
    repo, home = inst["repo"], inst["home"]
    inst["fake_venvs"]()
    rc, out = inst["run"]("--autostart", STUB_GROUPS="tester dialout")
    assert rc == 0, out
    conf = repo / "deploy" / "carvera-web.conf"
    assert conf.read_text() == (repo / "deploy" / "carvera-web.conf.example").read_text()
    desktop = home / ".config" / "autostart" / "carvera-web.desktop"
    text = desktop.read_text()
    assert "Exec=%s/deploy/carvera-web-start.sh --autostart\n" % repo in text, text
    assert "/home/marek" not in text
    calls = inst["log"]()
    assert "-m pip install --disable-pip-version-check -r %s/carvera_web/requirements.txt -c %s/deploy/constraints-web.txt" \
        % (repo, repo) in calls, calls
    assert "constraints-gui.txt" in calls
    assert "carvera_web.launcher" not in calls and "sudo" not in calls and "systemctl" not in calls, calls
    assert "NESPUSTIL" in out
    # idempotent: the user's conf stays
    conf.write_text("CARVERA_WEB_PORT=8765\nCARVERA_WEB_HOST=0.0.0.0\n")
    rc, out = inst["run"]("--autostart", "--no-gui", STUB_GROUPS="tester dialout")
    assert rc == 0, out
    assert "existuje – neměním" in out and "CARVERA_WEB_HOST=0.0.0.0" in conf.read_text()
    assert desktop.read_text() == text


def test_install_systemd_only_with_systemd_as_init(inst, tmp_path):
    repo, home = inst["repo"], inst["home"]
    inst["fake_venvs"]()
    unit = home / ".config" / "systemd" / "user" / "carvera-web.service"
    rc, out = inst["run"]("--systemd", STUB_GROUPS="tester dialout")
    assert rc == 1 and "systemd tu neběží" in out and "--autostart" in out, out
    assert not unit.exists() and "systemctl" not in inst["log"]()
    rundir = tmp_path / "run-systemd-system"
    rundir.mkdir()
    rc, out = inst["run"]("--systemd", STUB_GROUPS="tester dialout", CARVERA_WEB_SYSTEMD_RUNDIR=rundir)
    assert rc == 0, out
    text = unit.read_text()
    assert "ExecStart=%s/carvera_web/.venv/bin/python -m carvera_web.launcher" % repo in text, text
    assert "%h/Documents" not in text
    calls = inst["log"]()
    assert "systemctl --user daemon-reload" in calls and "systemctl --user enable carvera-web.service" in calls
    assert "--now" not in calls and " start" not in calls and "restart" not in calls, calls
    rc, out = inst["run"]("--systemd", "--autostart")
    assert rc == 1 and "jen jednu variantu" in out


def test_install_refuses_root(inst, tmp_path):
    bin_dir = tmp_path / "rootbin"
    _exe(bin_dir / "id", "#!/bin/bash\necho 0\n")
    rc, out = inst["run"]("--check", PATH="%s:%s" % (bin_dir, os.environ["PATH"]))
    assert rc == 1 and "nespouštěj jako root" in out, out


def test_install_check_reports_missing_python_dev(inst, tmp_path):
    noinc = tmp_path / "noinc"
    noinc.mkdir()
    rc, out = inst["run"]("--check", STUB_GROUPS="tester dialout", STUB_PYINC=noinc)
    assert rc == 1, out
    assert "[CHYBÍ]  hlavičky Pythonu %s/Python.h (balíček python3-dev)" % noinc in out, out
    assert "pyquicklz" in out
    assert re.search(r"sudo apt install .*python3-dev", out), out
    # Controller already installed in the web venv: only informational
    inst["fake_venvs"]()
    rc, out = inst["run"]("--check", STUB_GROUPS="tester dialout", STUB_PYINC=noinc)
    assert rc == 0, out
    assert "[CHYBÍ]  hlavičky" not in out and "potřeba jen při přeinstalaci" in out, out


def test_install_mode_without_python_dev_fails_before_pip_but_writes_conf(inst, tmp_path):
    repo = inst["repo"]
    rc, out = inst["run"](STUB_GROUPS="tester dialout", STUB_PYINC=tmp_path / "missing")
    assert rc == 1, out
    assert "sudo apt install python3-dev" in out and "spusť deploy/install.sh znovu" in out, out
    calls = inst["log"]()
    assert "pip install" not in calls and "-m venv" not in calls, calls
    assert (repo / "deploy" / "carvera-web.conf").exists()  # conf does not depend on pip


def test_install_pip_failure_keeps_conf_and_says_rerun(inst):
    repo = inst["repo"]
    inst["fake_venvs"]()
    _exe(repo / "carvera_web" / ".venv" / "bin" / "python",
         VENV_PY_STUB.replace('"-m pip install"*) exit 0 ;;', '"-m pip install"*) exit 1 ;;')
                     .replace("*carvera-controller-community*) echo 2.3.0 ;;", ""))
    rc, out = inst["run"](STUB_GROUPS="tester dialout")
    assert rc == 1, out
    assert "pip install do" in out and "selhal" in out and "idempotentní" in out, out
    assert (repo / "deploy" / "carvera-web.conf").exists()


def _sha256(path):
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_install_desktop_launchers_and_autostart(inst):
    repo, home = inst["repo"], inst["home"]
    inst["fake_venvs"]()
    plocha = home / "Plocha"  # Czech xdg desktop dir
    rc, out = inst["run"]("--desktop", "--autostart", STUB_GROUPS="tester dialout", STUB_DESKTOP=plocha)
    assert rc == 0, out
    apps = home / ".local" / "share" / "applications"
    for name, action in (("carvera-hub.desktop", "open"), ("carvera-hub-restart.desktop", "restart"),
                         ("carvera-hub-stop.desktop", "stop")):
        for d in (plocha, apps):
            f = d / name
            text = f.read_text()
            assert "Exec=%s/deploy/carvera-web-gui.sh %s\n" % (repo, action) in text, text
            icon = re.search(r"^Icon=(.+)$", text, re.M).group(1)
            assert icon.startswith(str(repo / "deploy" / "icons")) and os.path.isfile(icon), icon
            assert "/home/marek" not in text and "Terminal=false" in text
        # desktop copies are executable + trusted for Xfce (checksum of the final file)
        assert (plocha / name).stat().st_mode & 0o777 == 0o755
        assert "gio set -t string %s metadata::xfce-exe-checksum %s" % (plocha / name, _sha256(plocha / name)) \
            in inst["log"](), inst["log"]()
    auto = (home / ".config" / "autostart" / "carvera-web.desktop").read_text()
    assert "Exec=%s/deploy/carvera-web-start.sh --autostart\n" % repo in auto
    assert "Icon=%s/deploy/icons/carvera-hub.svg\n" % repo in auto and "/home/marek" not in auto
    assert "ikona na ploše: %s" % (plocha / "carvera-hub.desktop") in out, out
    calls = inst["log"]()
    assert "carvera_web.launcher" not in calls and "carvera-web-gui.sh" not in calls and "sudo" not in calls
    # gio failing (no session bus over SSH …) never fails the install; xdg-user-dir = $HOME -> ~/Desktop
    rc, out = inst["run"]("--desktop", STUB_GROUPS="tester dialout", STUB_GIO_RC=1, STUB_DESKTOP=home)
    assert rc == 0 and "gio set selhal" in out, out
    assert (home / "Desktop" / "carvera-hub-restart.desktop").stat().st_mode & 0o777 == 0o755
    # --check accepts none of the install-only flags
    for flag in ("--desktop", "--move-old-controller"):
        rc, out = inst["run"]("--check", flag)
        assert rc == 1 and "nic neinstaluje" in out, out


def test_install_move_old_controller_moves_never_deletes(inst):
    home = inst["home"]
    inst["fake_venvs"]()
    plocha, desktop = home / "Plocha", home / "Desktop"
    plocha.mkdir()
    desktop.mkdir()
    a = plocha / "carveracontroller-community-2.1.0-x86_64.appimage"
    b = desktop / "CarveraController-2.0.0.AppImage"
    c = desktop / "carveracontroller-community-1.0.appimage"
    for f, body in ((a, b"A" * 100), (b, b"B" * 50), (c, b"C")):
        f.write_bytes(body)
        f.chmod(0o755)
    other = plocha / "notes.txt"
    other.write_text("keep")
    dest = home / "Applications" / "carvera-old"
    dest.mkdir(parents=True)
    (dest / c.name).write_bytes(b"existing")  # collision: never overwritten, c stays on the desktop
    apps = home / ".local" / "share" / "applications"
    apps.mkdir(parents=True)
    (apps / "appimagekit-carvera.desktop").write_text("[Desktop Entry]\nExec=%s\n" % a)
    env = dict(STUB_GROUPS="tester dialout", STUB_DESKTOP=plocha)
    # --check only reports
    rc, out = inst["run"]("--check", **env)
    assert "na ploše je starý Controller: %s" % a in out and str(b) in out, out
    assert a.exists() and b.exists()
    # plain install does not move anything
    rc, out = inst["run"](**env)
    assert rc == 0 and a.exists() and b.exists(), out
    rc, out = inst["run"]("--move-old-controller", **env)
    assert rc == 0, out
    assert not a.exists() and (dest / a.name).read_bytes() == b"A" * 100
    assert not b.exists() and (dest / b.name).read_bytes() == b"B" * 50
    assert (dest / a.name).stat().st_mode & 0o111
    assert c.read_bytes() == b"C" and (dest / c.name).read_bytes() == b"existing"
    assert "už existuje" in out and other.read_text() == "keep"
    assert "přesunuto: %s -> %s" % (a, dest / a.name) in out, out
    assert "appimagekit-carvera.desktop" in out  # stale menu entry pointing to the old path
    assert "NIKDY nespouštěj současně s hubem" in out and "Nic jsem nesmazal" in out
    assert sorted(p.name for p in dest.iterdir()) == sorted([a.name, b.name, c.name])
    # running AppImage is not moved
    c.unlink()  # (test file only)
    (dest / c.name).unlink()
    d = plocha / "carveracontroller-community-2.2.0-x86_64.appimage"
    d.write_bytes(b"D")
    proc = subprocess.Popen(["bash", "-c", "exec -a %s sleep 30" % d])
    try:
        assert _wait(lambda: d.name in open("/proc/%d/cmdline" % proc.pid).read(), 5)
        rc, out = inst["run"]("--move-old-controller", **env)
    finally:
        proc.kill()
        proc.wait()
    assert rc == 0 and d.exists() and "právě běží" in out, out


def test_install_check_reports_reconnect_method(inst):
    inst["fake_venvs"]()
    kivy = inst["home"] / ".kivy"
    kivy.mkdir()
    ini = kivy / "config.ini"
    ini.write_text("[carvera]\naddress = \nauto_reconnect_enabled = 1\nreconnect_method = wifi\nusb_device_id = \n")
    before = ini.read_text()
    rc, out = inst["run"]("--check", STUB_GROUPS="tester dialout")
    assert "reconnect_method = wifi" in out and "Preferred reconnection method = usb" in out, out
    assert "usb_device_id je prázdné" in out
    ini.write_text("[carvera]\nauto_reconnect_enabled = 0\nreconnect_method = usb\nusb_device_id = 1A86:7523\n")
    rc, out = inst["run"]("--check", STUB_GROUPS="tester dialout")
    assert "[ OK ]   reconnect_method = usb" in out and "usb_device_id = 1A86:7523" in out, out
    assert "auto_reconnect_enabled je vypnuté" in out
    ini.write_text(before)
    assert ini.read_text() == before


# ------------------------------------------------------------------------- deploy/carvera-web-gui.sh (desktop icons)

DLG_STUB = r"""#!/bin/bash
# zenity / yad stub: logs the call; question = $DLG_ANSWER (0 = force, 1 = cancel); progress reads stdin
echo "$(basename "$0") $*" >> "$DLG_LOG"
case "$*" in
  *--progress*) cat > /dev/null; exit 0 ;;
  *--question*|*"--button=Zrušit:1"*|*"-buttons Zrusit:1"*) exit "${DLG_ANSWER:-1}" ;;
esac
exit 0
"""

ACT_STUB = r"""#!/bin/bash
# start/restart/stop stub: logs args, prints reasons like the real scripts, exit code from env
echo "$(basename "$0") $*" >> "$ACT_LOG"
if [ "${1:-}" = --force ]; then exit "${RC_FORCE:-0}"; fi
echo "carvera-web: ODMÍTNUTO: test" >&2
echo "  - důvod z testu"
exit "${RC:-0}"
"""


@pytest.fixture
def gui(tmp_path):
    bin_dir = tmp_path / "gbin"
    for n in ("zenity", "yad", "xmessage"):
        _exe(bin_dir / n, DLG_STUB)
    _exe(bin_dir / "notify-send", '#!/bin/bash\necho "notify-send $*" >> "$DLG_LOG"\n')
    _exe(bin_dir / "browser", '#!/bin/bash\necho "$*" >> "$BROWSER_LOG"\n')
    _exe(bin_dir / "systemctl", "#!/bin/bash\nexit 1\n")
    for n in ("act-start", "act-restart", "act-stop"):
        _exe(bin_dir / n, ACT_STUB)
    logs = tmp_path / "glogs"
    e = {k: v for k, v in os.environ.items() if not k.startswith(("CARVERA_", "DLG_", "RC"))}
    e.update(PATH="%s:%s" % (bin_dir, os.environ["PATH"]), LC_ALL="C.UTF-8", DISPLAY=":99", TMPDIR=str(tmp_path),
             CARVERA_WEB_CONF="/nonexistent", CARVERA_WEB_LOG_DIR=str(logs), CARVERA_WEB_PORT=str(free_port()),
             CARVERA_WEB_PID_FILE=str(tmp_path / "grun" / "launcher.pid"), CARVERA_GUI_DIALOG="zenity",
             CARVERA_GUI_START=str(bin_dir / "act-start"), CARVERA_GUI_RESTART=str(bin_dir / "act-restart"),
             CARVERA_GUI_STOP=str(bin_dir / "act-stop"), CARVERA_GUI_BROWSER=str(bin_dir / "browser"),
             DLG_LOG=str(tmp_path / "dlg.log"), ACT_LOG=str(tmp_path / "act.log"),
             BROWSER_LOG=str(tmp_path / "browser.log"), **NO_SD)

    def run(action, **extra):
        for f in ("dlg.log", "act.log", "browser.log"):
            (tmp_path / f).unlink(missing_ok=True)
        env2 = dict(e)
        env2.update({k: str(v) for k, v in extra.items()})
        r = subprocess.run(["bash", str(DEPLOY / "carvera-web-gui.sh"), action], capture_output=True, text=True,
                           env=env2, timeout=60)
        read = lambda f: (tmp_path / f).read_text() if (tmp_path / f).exists() else ""  # noqa: E731
        return r.returncode, read("dlg.log"), read("act.log"), r.stdout + r.stderr

    return {"run": run, "env": e, "logs": logs, "tmp": tmp_path}


@pytest.mark.parametrize("dialog", ["zenity", "yad"])
def test_gui_restart_decisions(gui, dialog):
    run = gui["run"]
    # 0 -> info, no force
    rc, dlg, act, out = run("restart", CARVERA_GUI_DIALOG=dialog, RC=0, DLG_ANSWER=0)
    assert rc == 0 and act == "act-restart \n", (act, out)
    assert "byl restartován" in dlg and "--progress" in dlg, dlg
    # 2 (machine works) -> error with reasons, NEVER a question / --force (even if the user would click it)
    rc, dlg, act, out = run("restart", CARVERA_GUI_DIALOG=dialog, RC=2, DLG_ANSWER=0)
    assert rc == 2 and act == "act-restart \n", act
    assert "ODMÍTNUT" in dlg and "důvod z testu" in dlg and "Vynutit restart" not in dlg and "--question" not in dlg, dlg
    assert "--button=Zrušit:1" not in dlg
    # 3 (cannot verify / frozen) + Cancel -> no force
    rc, dlg, act, out = run("restart", CARVERA_GUI_DIALOG=dialog, RC=3, DLG_ANSWER=1)
    assert rc == 3 and act == "act-restart \n", act
    assert "ZAMRZL" in dlg and "Vynutit restart" in dlg, dlg
    if dialog == "zenity":
        assert "--question" in dlg and "--default-cancel" in dlg and "--cancel-label=Zrušit" in dlg, dlg
    else:
        assert dlg.index("--button=Zrušit:1") < dlg.index("--button=Vynutit restart:0"), dlg
    # 3 + Esc / window closed (yad 252, zenity 5 …) -> no force
    rc, dlg, act, out = run("restart", CARVERA_GUI_DIALOG=dialog, RC=3, DLG_ANSWER=252)
    assert rc == 3 and "--force" not in act, act
    # 3 + explicit "Vynutit restart" -> second run with --force
    rc, dlg, act, out = run("restart", CARVERA_GUI_DIALOG=dialog, RC=3, DLG_ANSWER=0, RC_FORCE=0)
    assert rc == 0 and act == "act-restart \nact-restart --force\n", act
    assert "byl restartován" in dlg
    # forced run fails too -> error dialog
    rc, dlg, act, out = run("restart", CARVERA_GUI_DIALOG=dialog, RC=3, DLG_ANSWER=0, RC_FORCE=4)
    assert rc == 4 and "nepodařil ani vynuceně (kód 4)" in dlg, dlg
    # other errors -> error with the output tail, no force
    rc, dlg, act, out = run("restart", CARVERA_GUI_DIALOG=dialog, RC=1, DLG_ANSWER=0)
    assert rc == 1 and act == "act-restart \n" and "nepodařil (kód 1)" in dlg and "gui.log" in dlg, dlg
    log = (gui["logs"] / "gui.log").read_text()
    assert "uživatel potvrdil vynucení v okně" in log and "--force NEpoužit" in log and "exit 3" in log


def test_gui_stop_and_dialogs_without_question(gui):
    run = gui["run"]
    rc, dlg, act, out = run("stop", RC=3, DLG_ANSWER=0)
    assert rc == 0 and act == "act-stop \nact-stop --force\n" and "Vynutit zastavení" in dlg, (act, dlg)
    rc, dlg, act, out = run("stop", RC=2, DLG_ANSWER=0)
    assert rc == 2 and "--force" not in act
    rc, dlg, act, out = run("stop", RC=0)
    assert rc == 0 and "je zastavený" in dlg
    # notify-send / no dialog program cannot ask -> never --force
    for d in ("notify", "none"):
        rc, dlg, act, out = run("restart", CARVERA_GUI_DIALOG=d, RC=3, DLG_ANSWER=0)
        assert rc == 3 and act == "act-restart \n", (d, act)
    assert "notify-send" in run("restart", CARVERA_GUI_DIALOG="notify", RC=3)[1]
    # xmessage asks with ASCII button names, default Zrusit
    rc, dlg, act, out = run("restart", CARVERA_GUI_DIALOG="xmessage", RC=3, DLG_ANSWER=1)
    assert rc == 3 and "-default Zrusit" in dlg and "--force" not in act, dlg
    rc, dlg, act, out = run("stop", CARVERA_GUI_DIALOG="xmessage", RC=3, DLG_ANSWER=0)
    assert rc == 0 and "-buttons Zrusit:1,Vynutit zastaveni:0" in dlg and act.endswith("act-stop --force\n"), dlg


def test_gui_open_starts_when_not_running_and_opens_browser(gui):
    run, tmp = gui["run"], gui["tmp"]
    rc, dlg, act, out = run("open", RC=0, CARVERA_WEB_OPEN_URL="http://dilna.example:8765/")
    assert rc == 0 and act == "act-start \n", (act, out)
    assert _wait(lambda: (tmp / "browser.log").exists(), 5)
    assert (tmp / "browser.log").read_text() == "http://dilna.example:8765/\n"
    rc, dlg, act, out = run("open", RC=1)
    assert rc == 1 and "nepodařilo spustit" in dlg, dlg
    time.sleep(0.3)
    assert not (tmp / "browser.log").exists()


def test_gui_open_when_running(gui, dummies):
    d = dummies("exit")
    run, tmp = gui["run"], gui["tmp"]
    extra = dict(CARVERA_WEB_PORT=d.port, CARVERA_WEB_PID_FILE=d.pid_file)
    rc, dlg, act, out = run("open", **extra)
    assert rc == 0 and act == "", (act, out)
    assert _wait(lambda: (tmp / "browser.log").exists(), 5)
    assert (tmp / "browser.log").read_text() == "http://localhost:%d\n" % d.port
    # running, but the web does not answer (frozen Controller) -> hint to the restart icon, nothing started
    d.set_state("")
    (d.dir / "state.json").unlink()
    rc, dlg, act, out = run("open", **extra)
    assert rc == 3 and act == "" and "restartovat" in dlg and "zamrzl" in dlg, (dlg, out)


def test_gui_single_action_at_a_time(gui):
    lock = Path(gui["env"]["CARVERA_WEB_PID_FILE"]).parent / "gui.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(["flock", str(lock), "sleep", "30"])
    try:
        assert _wait(lambda: subprocess.run(["flock", "-n", str(lock), "true"]).returncode != 0, 5)
        rc, dlg, act, out = gui["run"]("restart", RC=0)
    finally:
        holder.kill()
        holder.wait()
    assert rc == 1 and act == "" and "ještě probíhá" in dlg, dlg


def test_gui_children_do_not_inherit_the_lock(gui):
    """The started launcher must not keep gui.lock (fd 8) open: the next click would be refused forever."""
    probe = gui["tmp"] / "gbin" / "act-fds"
    _exe(probe, '#!/bin/bash\nls -l /proc/$$/fd > "$ACT_LOG"\n')
    rc, dlg, act, out = gui["run"]("restart", CARVERA_GUI_RESTART=probe)
    assert rc == 0 and "gui.lock" not in act, act


# ------------------------------------------------------------------------- start.sh --autostart

def test_autostart_waits_for_display_and_logs(env, tmp_path):
    x11 = tmp_path / "x11"
    x11.mkdir()
    _exe(tmp_path / "bin" / "notify-send", '#!/bin/bash\necho "notify-send $*" >> "$STUB_LOG"\n')
    _exe(tmp_path / "bin" / "xset", "#!/bin/bash\nexit 1\n")
    log = tmp_path / "slogs" / "autostart.log"
    e = dict(env, CARVERA_WEB_X11_DIR=str(x11), CARVERA_WEB_AUTOSTART_DELAY="0", CARVERA_WEB_DISPLAY_WAIT="1",
             DISPLAY=":57", **NO_SD)
    pf = tmp_path / "a.pid"
    rc, out = _run("carvera-web-start.sh", e, "--autostart", "--pid-file", pf, "--port", free_port(), "--dry-run")
    assert rc == 1 and out == "", out  # everything goes to the log (no terminal at login)
    text = log.read_text()
    assert "autostart" in text and "není ani po 1 s připravený" in text, text
    assert "Carvera HUB se nespustil" in _stub_calls(env)
    # the X socket appears while waiting -> starts
    sock = socket.socket(socket.AF_UNIX)
    try:
        def later():
            time.sleep(1.2)
            sock.bind(str(x11 / "X57"))
        t = threading.Thread(target=later)
        t.start()
        rc, out = _run("carvera-web-start.sh", e, "--autostart", "--pid-file", pf, "--port", free_port(), "--dry-run",
                       CARVERA_WEB_DISPLAY_WAIT="10")
        t.join()
    finally:
        sock.close()
    text = log.read_text()
    assert rc == 0, text
    assert "je připravený po" in text and "[dry-run] spustil bych" in text, text


def test_concurrent_starts_run_one_launcher(env, tmp_path):
    """Autostart + a click on the icon at the same time: one launcher, both report success,
    and the launcher does not inherit the start lock."""
    port, pf = free_port(), tmp_path / "run" / "c.pid"
    args = ["bash", str(DEPLOY / "carvera-web-start.sh"), "--port", str(port), "--pid-file", str(pf)]
    procs = [subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
             for _ in range(2)]
    outs = [p.communicate(timeout=90)[0] for p in procs]
    pid = None
    try:
        assert [p.returncode for p in procs] == [0, 0], outs
        assert sum("spouštím launcher" in o for o in outs) == 1, outs
        assert sum("už běží" in o for o in outs) == 1, outs
        pid = int(pf.read_text().strip())
        fds = " ".join(os.readlink("/proc/%d/fd/%s" % (pid, f)) for f in os.listdir("/proc/%d/fd" % pid))
        assert "startlock" not in fds, fds
    finally:
        if pid is None and pf.exists() and pf.read_text().strip().isdigit():
            pid = int(pf.read_text().strip())
        if pid:
            os.kill(pid, signal.SIGTERM)
            _wait(lambda: not _alive(pid), 10)
