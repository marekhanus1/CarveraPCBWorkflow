"""Logging for the launcher / fake server: rotating file + stderr + crash hooks.

    carvera_web/logs/carvera_web.log      (5 x 2 MB, rotated; gitignored)

`setup_logging()` attaches a RotatingFileHandler to the ROOT logger, so it also captures
the Controller's and Kivy's Python logging (Kivy's `Logger` propagates to root in the
default KIVY_LOG_MODE=KIVY). Our own `carvera_web.*` loggers are pinned to INFO, because
the Controller later sets the root level from its config (main.py:9737).

Request id: `security.security_middleware` sets REQUEST_ID (the relay's X-Request-Id or a short
random id) for the time of a request; RequestIdFilter puts it on the log line (` rid=<id>` after the
logger name), so the lines of one relay request can be found in the log.

Crash hooks: sys.excepthook, threading.excepthook and an asyncio loop exception handler
(`install_asyncio_handler(loop)`, called by server.WebServerThread) log uncaught exceptions
with traceback into the same file.

The PID-file helpers (`acquire_pid_file`) give a single-instance guard: the running process
holds an exclusive flock on the PID file for its whole lifetime (deploy/*.sh test it with
`flock -n`), so a stale PID file after a crash never blocks a new start.
"""

from __future__ import annotations

import contextvars
import fcntl
import logging
import logging.handlers
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_LOG_DIR = os.path.join(HERE, "logs")
DEFAULT_RUN_DIR = os.path.join(HERE, "run")
DEFAULT_PID_FILE = os.path.join(DEFAULT_RUN_DIR, "launcher.pid")
LOG_NAME = "carvera_web.log"
MAX_BYTES = 2 * 1024 * 1024
BACKUPS = 4  # current + 4 rotated = 5 x 2 MB
FORMAT = "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s%(rid)s: %(message)s"
REQUEST_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar("carvera_web_request_id", default=None)


class RequestIdFilter(logging.Filter):
    """Adds `record.rid` (" rid=<id>" while a web request is handled, else "") for FORMAT."""

    def filter(self, record):
        rid = REQUEST_ID.get()
        record.rid = " rid=%s" % rid if rid else ""
        return True

log = logging.getLogger("carvera_web.logsetup")

_state = {"log_file": None, "file_handler": None}


def current_log_file() -> str | None:
    """Path of the active log file (None if setup_logging was not called, e.g. in tests)."""
    return _state["log_file"]


def setup_logging(log_dir: str | None = None, stderr: bool = True, level: int = logging.INFO) -> str:
    """Install the rotating file handler (+ optional stderr handler) on the root logger.

    Returns the log file path. Safe to call twice (the second call is a no-op)."""
    if _state["file_handler"] is not None:
        return _state["log_file"]
    log_dir = log_dir or os.environ.get("CARVERA_WEB_LOG_DIR") or DEFAULT_LOG_DIR
    os.makedirs(log_dir, exist_ok=True)
    path = os.path.join(log_dir, LOG_NAME)
    fmt = logging.Formatter(FORMAT, defaults={"rid": ""})
    fh = logging.handlers.RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
    fh.setLevel(level)
    fh.setFormatter(fmt)
    fh.addFilter(RequestIdFilter())
    root = logging.getLogger()
    root.addHandler(fh)
    if root.level == logging.NOTSET or root.level > level:
        root.setLevel(level)
    if stderr:
        sh = logging.StreamHandler(sys.stderr)
        sh.setLevel(level)
        sh.setFormatter(fmt)
        sh.addFilter(RequestIdFilter())
        root.addHandler(sh)
    logging.getLogger("carvera_web").setLevel(logging.INFO)
    _state.update(log_file=path, file_handler=fh)
    install_excepthooks()
    log.info("logging to %s (pid %d)", path, os.getpid())
    return path


def install_excepthooks() -> None:
    prev_sys = sys.excepthook
    prev_thr = threading.excepthook

    def _sys_hook(exc_type, exc, tb):
        if not issubclass(exc_type, KeyboardInterrupt):
            logging.getLogger("carvera_web.crash").critical("uncaught exception", exc_info=(exc_type, exc, tb))
        prev_sys(exc_type, exc, tb)

    def _thread_hook(args):
        if args.exc_type is not SystemExit:
            name = args.thread.name if args.thread is not None else "?"
            logging.getLogger("carvera_web.crash").error(
                "uncaught exception in thread %s", name, exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        prev_thr(args)

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook


def install_asyncio_handler(loop) -> None:
    """Log exceptions that the asyncio loop would otherwise only print (never-retrieved task errors...)."""
    alog = logging.getLogger("carvera_web.asyncio")

    def _handler(_loop, context):
        exc = context.get("exception")
        msg = context.get("message", "asyncio error")
        if exc is not None:
            alog.error("%s", msg, exc_info=(type(exc), exc, exc.__traceback__))
        else:
            alog.error("%s | %r", msg, {k: v for k, v in context.items() if k != "message"})

    loop.set_exception_handler(_handler)


def tail_lines(path: str, n: int = 2000, include_rotated: bool = True) -> list[str]:
    """Last `n` lines of the log (also from `<path>.1` if the current file is shorter)."""
    files = []
    if include_rotated and os.path.isfile(path + ".1"):
        files.append(path + ".1")
    if os.path.isfile(path):
        files.append(path)
    out: list[str] = []
    for f in reversed(files):  # newest first
        if len(out) >= n:
            break
        out = _tail_file(f, n - len(out)) + out
    return out[-n:]


def _tail_file(path: str, n: int, block: int = 64 * 1024) -> list[str]:
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        end = pos = f.tell()
        data = b""
        while pos > 0 and data.count(b"\n") <= n:
            step = min(block, pos)
            pos -= step
            f.seek(pos)
            data = f.read(step) + data
            if end - pos > 64 * 1024 * 1024:  # safety
                break
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[-n:]


# --------------------------------------------------------------------------- PID file
class PidFileBusy(RuntimeError):
    pass


def acquire_pid_file(path: str | None = None):
    """Write our PID into `path` and hold an exclusive flock on it until exit.

    Raises PidFileBusy if another live process holds it. Returns the open file object
    (keep a reference!) – pass it to `release_pid_file` at shutdown.

    Race-safe against a concurrent `release_pid_file` (which unlinks the file while still
    holding the lock): after locking we check that `path` still names the inode we locked,
    otherwise we locked an orphaned file and retry. The PID is truncated + written with a single
    pwrite right after the lock; for the short window before that, deploy/common.sh does not trust
    the PID in a locked file unless that process holds the file open itself."""
    path = path or os.environ.get("CARVERA_WEB_PID_FILE") or DEFAULT_PID_FILE
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    for _attempt in range(20):
        f = open(path, "a+")
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.seek(0)
            other = f.read().strip()
            f.close()
            raise PidFileBusy("carvera_web už běží (PID %s, %s)" % (other or "?", path)) from None
        try:
            st, fst = os.stat(path), os.fstat(f.fileno())
            same = (st.st_dev, st.st_ino) == (fst.st_dev, fst.st_ino)
        except FileNotFoundError:
            same = False
        if not same:  # unlinked / replaced between open() and flock() -> lock the current file
            f.close()
            continue
        os.ftruncate(f.fileno(), 0)
        os.pwrite(f.fileno(), b"%d\n" % os.getpid(), 0)
        os.fsync(f.fileno())
        f.pid_path = path  # type: ignore[attr-defined]
        log.info("PID file %s (pid %d)", path, os.getpid())
        return f
    raise PidFileBusy("PID soubor %s se pořád mění pod rukama – jiná instance startuje?" % path)


def release_pid_file(f) -> None:
    if f is None:
        return
    path = getattr(f, "pid_path", None)
    try:
        # Unlink only the file we hold locked (same inode). A starting process that opened it
        # before the unlink notices the inode change after its flock and retries.
        if path:
            st, fst = os.stat(path), os.fstat(f.fileno())
            if (st.st_dev, st.st_ino) == (fst.st_dev, fst.st_ino):
                os.remove(path)
    except OSError:
        pass
    try:
        f.close()  # releases the flock
    except OSError:
        pass
