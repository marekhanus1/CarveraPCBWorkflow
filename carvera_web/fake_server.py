"""Dev/test mode: the web hub against a simulated machine (no Kivy, no Controller, no hardware).

    python -m carvera_web.fake_server [--host 127.0.0.1] [--port 8765] [--speed 1.0] [--tool-wait 8]
                                      [--jobs DIR] [--library FILE] [--allow-host NAME]
                                      [--log-dir DIR] [--bugreports DIR] [--feedback DIR] [--history DIR]
                                      [--pid-file FILE] [--uplink --uplink-url URL --uplink-token-file FILE]

Logs to carvera_web/logs/carvera_web.log (or --log-dir / CARVERA_WEB_LOG_DIR) and stderr.

Scenarios (simulate what the user does in the Controller):
    POST /api/fake/scenario {"name": "start"|"tool_done"|"alarm"|"clear_alarm"|"stop"|"disconnect"|"connect"|
                                     "disconnect_mid_job"|"disconnect_end"}
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading

from . import core, logsetup
from .fake_adapter import FakeAdapter
from .launcher import (add_common_args, attach_uplink, build_bugreports, build_feedback, build_history,
                       build_services, build_uplink, start_uplink, stop_uplink)
from .server import WebServerThread, create_app


def main(argv=None):
    ap = argparse.ArgumentParser(description="carvera_web fake mode (simulated machine)")
    add_common_args(ap)
    ap.add_argument("--speed", type=float, default=1.0, help="simulation speed multiplier")
    ap.add_argument("--tool-wait", type=float, default=8.0,
                    help="seconds until the simulated user confirms a tool change in the Controller")
    ap.add_argument("--reconnect-after", type=float, default=6.0,
                    help="disconnect_* scenarios: seconds until the simulated USB link comes back")
    ap.add_argument("--pid-file", default=None, help="optional PID file (flock-ed, like the launcher's)")
    args = ap.parse_args(argv)
    logsetup.setup_logging(args.log_dir, stderr=True)
    pid_handle = None
    if args.pid_file:
        try:
            pid_handle = logsetup.acquire_pid_file(args.pid_file)
        except logsetup.PidFileBusy as e:
            print("carvera_web FAKE: %s" % e, file=sys.stderr, flush=True)
            sys.exit(3)
    logging.getLogger("carvera_web.fake").info("fake server start: pid %d, port %s", os.getpid(), args.port)

    store, sec = build_services(args)
    hub = core.Hub()
    hub.history = build_history(args)  # fake jobs produce runs too (Historie a statistika demo)
    adapter = FakeAdapter(hub, speed=args.speed, tool_wait=args.tool_wait, reconnect_after=args.reconnect_after)
    app = create_app(hub, adapter, jobs=store, security_cfg=sec, bugreports=build_bugreports(args),
                     feedback_store=build_feedback(args))
    uplink = build_uplink(args, sec, hub)
    attach_uplink(app, uplink)
    srv = WebServerThread(app, args.host, args.port).start()
    start_uplink(uplink, srv)
    adapter.attach()
    print("carvera_web FAKE mode – Ctrl+C to stop", flush=True)

    stop = threading.Event()
    signal.signal(signal.SIGINT, signal.default_int_handler)  # also when started in the background (SIG_IGN inherited)
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        while not stop.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass
    adapter.detach()
    stop_uplink(uplink, srv)
    srv.stop()
    logsetup.release_pid_file(pid_handle)


if __name__ == "__main__":
    main()
