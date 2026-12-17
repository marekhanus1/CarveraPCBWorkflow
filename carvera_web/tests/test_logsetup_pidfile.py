"""PID file races in logsetup.acquire_pid_file / release_pid_file (D6)."""

import fcntl
import os
import subprocess
import sys

import pytest

from carvera_web import logsetup


def test_pid_written_exactly_over_old_content(tmp_path):
    pid = tmp_path / "launcher.pid"
    pid.write_text("999999\nsome longer leftover garbage\n")
    h = logsetup.acquire_pid_file(str(pid))
    try:
        assert pid.read_text() == "%d\n" % os.getpid()
    finally:
        logsetup.release_pid_file(h)


def test_relocks_when_file_replaced_between_open_and_flock(tmp_path, monkeypatch):
    """Simulate: we opened the file, then its previous owner released (unlinked) it and a new
    file appeared at the path before our flock. We must end up locking the file AT the path."""
    pid = tmp_path / "launcher.pid"
    pid.write_text("123\n")
    real_flock = fcntl.flock
    calls = {"n": 0}

    def racy_flock(fd, op):
        calls["n"] += 1
        if calls["n"] == 1:
            os.remove(pid)
            pid.write_text("")  # new inode at the same path
        return real_flock(fd, op)

    monkeypatch.setattr(logsetup.fcntl, "flock", racy_flock)
    h = logsetup.acquire_pid_file(str(pid))
    try:
        assert calls["n"] == 2
        assert os.fstat(h.fileno()).st_ino == os.stat(pid).st_ino
        assert pid.read_text() == "%d\n" % os.getpid()
        # and the lock is really on the file at the path
        r = subprocess.run(["flock", "-n", str(pid), "true"])
        assert r.returncode != 0
    finally:
        logsetup.release_pid_file(h)


def test_relocks_when_file_unlinked_between_open_and_flock(tmp_path, monkeypatch):
    pid = tmp_path / "launcher.pid"
    real_flock = fcntl.flock
    calls = {"n": 0}

    def racy_flock(fd, op):
        calls["n"] += 1
        if calls["n"] == 1:
            os.remove(pid)
        return real_flock(fd, op)

    monkeypatch.setattr(logsetup.fcntl, "flock", racy_flock)
    h = logsetup.acquire_pid_file(str(pid))
    try:
        assert pid.exists() and pid.read_text() == "%d\n" % os.getpid()
        assert os.fstat(h.fileno()).st_ino == os.stat(pid).st_ino
    finally:
        logsetup.release_pid_file(h)


def test_release_does_not_remove_someone_elses_file(tmp_path):
    pid = tmp_path / "launcher.pid"
    h = logsetup.acquire_pid_file(str(pid))
    # path replaced by another file (e.g. a new owner after a forced cleanup) that happens to
    # contain our PID too: release must only unlink the inode it holds
    os.remove(pid)
    pid.write_text("%d\n" % os.getpid())
    logsetup.release_pid_file(h)
    assert pid.exists()


def test_release_removes_own_file_and_frees_lock(tmp_path):
    pid = tmp_path / "launcher.pid"
    h = logsetup.acquire_pid_file(str(pid))
    logsetup.release_pid_file(h)
    assert not pid.exists()
    h2 = logsetup.acquire_pid_file(str(pid))
    logsetup.release_pid_file(h2)


def test_busy_reports_other_pid(tmp_path):
    pid = tmp_path / "launcher.pid"
    code = ("import sys,time; from carvera_web import logsetup; h=logsetup.acquire_pid_file(sys.argv[1]); "
            "print('ok', flush=True); time.sleep(30)")
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    p = subprocess.Popen([sys.executable, "-c", code, str(pid)], cwd=root, stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "ok"
        with pytest.raises(logsetup.PidFileBusy, match=str(p.pid)):
            logsetup.acquire_pid_file(str(pid))
        assert pid.read_text() == "%d\n" % p.pid  # untouched by the failed attempt
    finally:
        p.kill()
        p.wait()
