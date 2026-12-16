"""deploy/carvera-web-{restart,stop,start}.sh against a real fake server (subprocess, free port).

Only --dry-run is used, so nothing is stopped or started; --no-systemd so the user's systemd
state does not matter; CARVERA_WEB_CONF points nowhere so a local deploy/carvera-web.conf is ignored.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time

import pytest
import requests

from carvera_web.jobs import DEFAULT_LIBRARY_PATH

from .helpers import REPO, free_port

DEPLOY = REPO / "deploy"
pytestmark = pytest.mark.skipif(not (shutil.which("bash") and shutil.which("curl") and shutil.which("flock")),
                                reason="bash/curl/flock required")


@pytest.fixture
def fake(tmp_path):
    port = free_port()
    lib = tmp_path / "tool_library.json"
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


def _script(name, port, pid_file, *extra):
    env = dict(os.environ, CARVERA_WEB_CONF="/nonexistent", LC_ALL="C.UTF-8")
    for k in ("CARVERA_WEB_PORT", "CARVERA_WEB_PID_FILE"):
        env.pop(k, None)
    r = subprocess.run(["bash", str(DEPLOY / name), "--port", str(port), "--pid-file", str(pid_file),
                        "--no-systemd", *extra], capture_output=True, text=True, env=env, timeout=60)
    return r.returncode, r.stdout + r.stderr


def _wait(pred, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.1)
    return False


def test_restart_refuses_during_job_and_tool_change_allows_idle(fake):
    port, pid_file = fake["port"], fake["pid_file"]
    assert _wait(lambda: pid_file.exists())
    pid = pid_file.read_text().strip()
    assert pid == str(fake["proc"].pid)

    # Idle -> allowed; dry-run names the process and the start command but touches nothing
    rc, out = _script("carvera-web-restart.sh", port, pid_file, "--dry-run")
    assert rc == 0, out
    assert "kontrola stavu OK" in out
    assert "[dry-run] zastavil bych proces %s" % pid in out
    assert "[dry-run] potom bych spustil" in out and "carvera_web.launcher" in out
    assert fake["proc"].poll() is None

    # running job -> refused with exit 2 and a Czech reason
    fake["scenario"]("start")  # speed 2: Run for ~5 s, then Tool (until tool_done)
    assert _wait(lambda: fake["state"]()["playing"])
    rc, out = _script("carvera-web-restart.sh", port, pid_file, "--dry-run")
    assert rc == 2, out
    assert "ODMÍTNUTO" in out and "běží úloha" in out
    rc, out = _script("carvera-web-stop.sh", port, pid_file, "--dry-run")
    assert rc == 2 and "ODMÍTNUTO" in out

    # waiting for a tool change -> refused
    assert _wait(lambda: fake["state"]()["state"] == "Tool")
    rc, out = _script("carvera-web-restart.sh", port, pid_file, "--dry-run")
    assert rc == 2 and "výměnu nástroje" in out, out

    # --force skips the check (still dry-run)
    rc, out = _script("carvera-web-restart.sh", port, pid_file, "--dry-run", "--force")
    assert rc == 0 and "--force" in out, out

    # job finishes -> Idle -> allowed again
    fake["scenario"]("tool_done")
    assert _wait(lambda: fake["state"]()["state"] == "Idle" and not fake["state"]()["playing"], timeout=30)
    rc, out = _script("carvera-web-stop.sh", port, pid_file, "--dry-run")
    assert rc == 0 and "[dry-run] zastavil bych proces %s" % pid in out, out
    assert fake["proc"].poll() is None


def test_scripts_refuse_when_state_cannot_be_verified(fake):
    # PID file says "running" but nothing answers on that port -> exit 3
    assert _wait(lambda: fake["pid_file"].exists())
    rc, out = _script("carvera-web-stop.sh", free_port(), fake["pid_file"], "--dry-run")
    assert rc == 3 and "nelze ověřit" in out, out


def test_start_detects_running_instance_and_stale_pid_file(fake, tmp_path):
    assert _wait(lambda: fake["pid_file"].exists())
    rc, out = _script("carvera-web-start.sh", fake["port"], fake["pid_file"], "--dry-run")
    assert rc == 0 and "už běží (PID %s)" % fake["proc"].pid in out, out
    stale = tmp_path / "stale.pid"
    stale.write_text("%d\n" % os.getpid())  # live pid, but nobody holds the lock -> stale
    rc, out = _script("carvera-web-start.sh", free_port(), stale, "--dry-run")
    assert rc == 0 and "[dry-run] spustil bych" in out, out
    rc, out = _script("carvera-web-stop.sh", free_port(), stale, "--dry-run")
    assert rc == 0 and "neběží" in out, out


def test_scripts_syntax():
    for f in ("common.sh", "carvera-web-start.sh", "carvera-web-stop.sh", "carvera-web-restart.sh"):
        subprocess.run(["bash", "-n", str(DEPLOY / f)], check=True)
