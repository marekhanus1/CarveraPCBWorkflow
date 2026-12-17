"""Start Carvera Controller Community (unchanged GUI) + carvera_web hub in one process.

    python -m carvera_web.launcher [--host 127.0.0.1] [--port 8765] [--allow-host NAME] ...
    (or: python carvera_web/launcher.py ...)

Run from the repository root (CarveraPCBWorkflow); the sibling package `pcbcam` is found
there (carvera_web/jobs.py also adds the repo root to sys.path, so any cwd works).
Env: CARVERA_WEB_HOST, CARVERA_WEB_PORT, CARVERA_WEB_ALLOW_HOSTS (comma separated),
CARVERA_WEB_LOG_DIR, CARVERA_WEB_PID_FILE, CARVERA_WEB_FEEDBACK_DIR, CARVERA_WEB_HISTORY_DIR.
Closing the Controller window (or SIGINT / SIGTERM) stops everything.

Log: carvera_web/logs/carvera_web.log (rotating, includes the Controller's/Kivy's Python logging).
PID file: carvera_web/run/launcher.pid, flock-ed for the process lifetime (single instance;
used by deploy/carvera-web-{start,stop,restart}.sh).
"""

from __future__ import annotations

import argparse
import atexit
import logging
import os
import signal
import sys
import threading

if __package__ in (None, ""):  # executed as a script: make the package importable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "carvera_web"

log = logging.getLogger("carvera_web.launcher")


def add_common_args(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--host", default=os.environ.get("CARVERA_WEB_HOST", "127.0.0.1"),
                    help="bind address (default 127.0.0.1; 0.0.0.0 = LAN, NO authentication)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("CARVERA_WEB_PORT", "8765")))
    ap.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                    help="extra accepted Host name/IP (e.g. a DNS name of the laptop); repeatable")
    ap.add_argument("--jobs", default=None, help="jobs directory (default carvera_web/jobs)")
    ap.add_argument("--library", default=None, help="tool library JSON (default: repo tool_library.json)")
    ap.add_argument("--log-dir", default=os.environ.get("CARVERA_WEB_LOG_DIR"),
                    help="log directory (default carvera_web/logs)")
    ap.add_argument("--bugreports", default=None, help="bug report directory (default carvera_web/bugreports)")
    ap.add_argument("--feedback", default=os.environ.get("CARVERA_WEB_FEEDBACK_DIR") or None,
                    help="„Chyby a nápady“ items directory (default carvera_web/feedback)")
    ap.add_argument("--history", default=os.environ.get("CARVERA_WEB_HISTORY_DIR") or None,
                    help="machine run history directory (history.jsonl, default carvera_web/history)")


def build_bugreports(args):
    from carvera_web.bugreport import BugReportStore

    return BugReportStore(args.bugreports)


def build_feedback(args):
    from carvera_web.feedback import FeedbackStore

    return FeedbackStore(args.feedback)


def build_history(args):
    from carvera_web.history import DEFAULT_HISTORY_DIR, HistoryStore

    return HistoryStore(args.history or DEFAULT_HISTORY_DIR)


def build_services(args):
    """JobStore + SecurityConfig from parsed args (shared with fake_server)."""
    from carvera_web import security
    from carvera_web.jobs import DEFAULT_JOBS_DIR, DEFAULT_LIBRARY_PATH, JobStore, LibraryService

    allow = [h for item in args.allow_host for h in security.parse_allow_hosts(item)]
    store = JobStore(args.jobs or DEFAULT_JOBS_DIR, LibraryService(args.library or DEFAULT_LIBRARY_PATH))
    return store, security.SecurityConfig.for_bind(args.host, args.port, allow)


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Carvera Controller + web hub")
    add_common_args(ap)
    ap.add_argument("--pid-file", default=os.environ.get("CARVERA_WEB_PID_FILE"),
                    help="PID file (default carvera_web/run/launcher.pid)")
    return ap.parse_args(argv)


def _sigterm_to_keyboard_interrupt(*_):
    # SIGTERM (systemctl stop, deploy/carvera-web-stop.sh fallback) takes the same graceful path as Ctrl+C
    raise KeyboardInterrupt


def install_known_bug_filter(adapter_mod) -> None:
    """Downgrade the known upstream doUpload UnboundLocalError (Controller 2.3.0, see
    adapter.is_known_upload_thread_bug) from a crash traceback to one WARNING line."""
    prev = threading.excepthook

    def _hook(args):
        try:
            known = adapter_mod.is_known_upload_thread_bug(args.exc_type, args.exc_value, args.exc_traceback)
        except Exception:
            known = False
        if known:
            log.warning("known Controller 2.3.0 bug in upload thread %s ignored (%s: %s) – the upload itself "
                        "finished, but the Controller did not select the file; check the SD card in the Controller",
                        getattr(args.thread, "name", "?"), args.exc_type.__name__, args.exc_value)
            log.debug("traceback of the known Controller bug", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
            return
        prev(args)

    threading.excepthook = _hook


def main():
    args = parse_args(sys.argv[1:])
    sys.argv = sys.argv[:1]  # Kivy / Controller must not see our options
    signal.signal(signal.SIGINT, signal.default_int_handler)  # Ctrl+C -> KeyboardInterrupt even if inherited as ignored
    signal.signal(signal.SIGTERM, _sigterm_to_keyboard_interrupt)
    os.environ.setdefault("KIVY_NO_ARGS", "1")

    from carvera_web import logsetup

    # Before Kivy is imported: our file handler sits on the root logger, Kivy adds its console handler
    # there too (KIVY_LOG_MODE=KIVY), so stderr comes from Kivy and we only add the file.
    logsetup.setup_logging(args.log_dir, stderr=False)
    try:
        pid_handle = logsetup.acquire_pid_file(args.pid_file)
    except logsetup.PidFileBusy as e:
        log.error("%s – druhou instanci nespouštím", e)
        print("carvera_web: %s – druhou instanci nespouštím" % e, flush=True)
        sys.exit(3)
    try:
        _run(args)
    finally:
        logsetup.release_pid_file(pid_handle)


def _run(args):
    from carvera_web import adapter as adapter_mod
    from carvera_web import core
    from carvera_web.server import WebServerThread, create_app

    store, sec = build_services(args)  # imports pcbcam: fail early, before the GUI starts
    bugreports = build_bugreports(args)
    feedback_store = build_feedback(args)
    log.info("launcher start: pid %d, http://%s:%s, jobs %s", os.getpid(), args.host, args.port, store.root)
    adapter_mod.check_controller_version()

    # Importing the Controller creates the Kivy window/config (same as a normal start).
    from kivy.app import App
    from kivy.clock import Clock

    import carveracontroller.main as cm  # main.main() at main.py:9945

    hub = core.Hub()
    hub.history = build_history(args)  # history.setup_routes() records runs into it
    adapter = adapter_mod.KivyControllerAdapter(hub)
    install_known_bug_filter(adapter_mod)

    srv = None
    try:
        srv = WebServerThread(create_app(hub, adapter, jobs=store, security_cfg=sec, bugreports=bugreports,
                                          feedback_store=feedback_store), args.host, args.port).start()
    except OSError as e:
        log.error("web server NOT started (%s) – Controller runs without the add-on", e)
        print("carvera_web: web server NOT started (%s) – Controller runs without the add-on" % e, flush=True)

    def _hook(_dt):
        app = App.get_running_app()
        if app is None or app.root is None or not hasattr(app.root, "controller"):
            Clock.schedule_once(_hook, 0.2)  # not built yet, try again
            return
        adapter.attach()
        log.info("hook attached to Controller")
        print("carvera_web: hook attached to Controller", flush=True)

    Clock.schedule_once(_hook, 0)  # fires on the first frame, after MakeraApp.build()
    try:
        cm.main()  # unchanged Controller startup; returns when the window is closed
    except KeyboardInterrupt:
        log.info("stop requested (SIGINT/SIGTERM)")
        print("carvera_web: Ctrl+C", flush=True)
    finally:
        try:
            uploading = adapter.active_upload()
        except Exception:
            uploading = ""
        if uploading:
            log.warning("stopping during upload of %s; SD file state unknown – check /sd/gcodes in the Controller "
                        "after the next start (the file may be missing or incomplete)", uploading)
        adapter.detach()
        # On Ctrl+C Kivy skips MakeraApp.on_stop (main.py:9667), so the Controller's worker
        # threads would keep the process alive. stop_run() (main.py:9605) is what on_stop calls.
        root = adapter.root
        if root is not None and hasattr(root, "stop_run"):
            try:
                root.stop_run()
            except Exception:
                pass
        if srv is not None:
            srv.stop()
        # The Controller removes its temp dir only in on_request_close (window closed), never on
        # SIGTERM/Ctrl+C. Remove it now and once more at exit (after non-daemon threads such as a
        # running doUpload have finished and might have written into it again).
        try:
            adapter.cleanup_controller_temp_dir()
        except Exception:
            log.exception("Controller temp dir cleanup failed")
        atexit.register(_cleanup_at_exit, adapter)
        log.info("launcher stopped")
        print("carvera_web: stopped", flush=True)


def _cleanup_at_exit(adapter) -> None:
    try:
        adapter.cleanup_controller_temp_dir()
    except Exception:
        pass


if __name__ == "__main__":
    main()
