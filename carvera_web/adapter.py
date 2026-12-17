"""Thin adapter over Carvera Controller Community internals (pinned v2.3.0).

EVERY Controller-internal name used by the web add-on lives in this file.
If a new Controller version renames something, this is the only file to fix.
References are to carveracontroller v2.3.0 source (file:line).

The web is a hub, not a controller: the adapter READS state (snapshot) and offers
exactly one machine-affecting call, `upload_to_sd()` (Controller.uploadLocalFile
into /sd/gcodes, after which the Controller selects the file). Starting the job,
tool-change confirmation, alarms, Ext Out etc. stay in the Controller GUI.

Threading: Kivy objects may only be touched on the Kivy main thread. The web
server calls `upload_to_sd()` from a worker thread; it is marshalled with
`Clock.schedule_once` and the caller waits for the result (with timeout; on timeout
the scheduled event is cancelled and can never run late).
Snapshots are produced on the Kivy thread by `Clock.schedule_interval`.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import threading
import time

from . import core

log = logging.getLogger("carvera_web.adapter")

EXPECTED_CONTROLLER_VERSION = "2.3.0"

# Controller.py:60-61
CONNECTED_STATE = "Wait"
NOT_CONNECTED_STATE = "N/A"
# ui/file_browser/sources.py:16
MACHINE_BASE_DIR = "/sd/gcodes"
# MakeraApp.playing uses the status flag is_playing only on community firmware >= 2.1.0 (main.py:7607)
CF_PLAYING_FLAG_MIN_FW = "2.1.0"
# Upload status (done / unknown / error) is reset to idle after this long (or once another file is selected)
UPLOAD_STATUS_TTL = 600.0
# After a successful upload the Controller selects the file and starts loading it ~0.1-0.3 s later
# (select_file main.py:4830 -> load_file_delayed -> load_gcode_file thread -> load_start main.py:9066).
# Count that gap as "loading" so a second file cannot be sent in between.
LOAD_START_GRACE = 3.0
# Controller.py:1709 sets state "Wait" as a placeholder on connect; the first status (<...>) replaces it
# (Controller.py:1410). Until then CNC.vars (is_playing, tool ...) are stale/defaults, so the snapshot
# says connected=false. Fallback for a firmware that really reports "Wait": give up waiting after this.
CONNECT_STATUS_TIMEOUT = 5.0


def _digitize_v(version: str) -> int:
    from carveracontroller import Utils  # Utils.py:848

    return Utils.digitize_v(version)


def is_known_upload_thread_bug(exc_type, exc, tb) -> bool:
    """Known upstream Controller 2.3.0 bug: Makera.doUpload (main.py:6712) raises
    UnboundLocalError('origin_path') when the compressed upload lives in the Controller's temp_dir and
    file_popup.machine_dir changed during the transfer (e.g. on shutdown). Harmless for the web hub."""
    if exc_type is not UnboundLocalError or "origin_path" not in str(exc):
        return False
    last = None
    while tb is not None:
        last = tb
        tb = tb.tb_next
    return last is not None and last.tb_frame.f_code.co_name == "doUpload"


def installed_controller_version() -> str:
    try:
        from importlib.metadata import version

        return version("carvera-controller-community")
    except Exception:  # pragma: no cover
        try:
            from carveracontroller.__version__ import __version__

            return __version__
        except Exception:
            return "unknown"


def check_controller_version() -> str:
    """Warn loudly if the installed Controller is not the version this adapter was written for."""
    v = installed_controller_version()
    if v != EXPECTED_CONTROLLER_VERSION:
        msg = (
            "\n" + "!" * 78 + "\n"
            "!! carvera_web: Carvera Controller verze %s, adapter je psaný pro %s.\n"
            "!! Interní API Controlleru se může lišit – zkontroluj carvera_web/adapter.py.\n" % (v, EXPECTED_CONTROLLER_VERSION)
            + "!" * 78
        )
        log.warning(msg)
        print(msg, flush=True)
    return v


class KivyControllerAdapter:
    """Live adapter: reads CNC.vars / app properties, uploads files via Makera.uploadLocalFile."""

    SNAPSHOT_HZ = 4.0
    CALLBACK_GRACE = 5.0  # s after doUpload finished without the success callback -> "unknown"
    LZ_GRACE = 120.0  # .lz uploads call back only after on-machine decompression
    # Watchdog: an upload whose transfer progress (progress_popup.progress_value) has not moved for
    # WATCHDOG_NO_PROGRESS seconds is given up by the web (doUpload can return early without resetting
    # sendNUM, e.g. os.path.getsize failure at main.py:6583-6596). Independent of the file size: a slow
    # but moving transfer is never given up. The watchdog never talks to the machine.
    WATCHDOG_NO_PROGRESS = 240.0
    TICK_ERROR_LOG_INTERVAL = 60.0  # s between repeated "snapshot failed" tracebacks

    def __init__(self, hub: core.Hub):
        self.hub = hub
        self.controller_version = installed_controller_version()
        self._app = None
        self._root = None
        self._upload = {"state": "idle", "file": "", "remote": "", "message": "", "ts": 0.0}
        self._upload_lock = threading.Lock()  # serializes upload_to_sd callers
        self._upload_active = False  # set on the Kivy thread BEFORE uploadLocalFile, cleared when finished
        self._upload_thread_done_at = None
        self._saved_machine_dir = None
        self._watch = None  # {"limit": s, "last_change": ts, "progress": value}
        self._upload_finished_at = None  # when the upload status became done / unknown / error
        self._await_load_until = 0.0  # LOAD_START_GRACE window after our upload selected a file
        self._precreated_lz = None
        self._tick_errors = 0
        self._tick_error_logged_at = None
        self._conn_stream = None  # stream object of the current connection (identity)
        self._conn_since = 0.0
        self._conn_status_seen = False
        self._listener_handle = None
        self._snapshot_event = None

        # Imported here (not at module import) so tests can import carvera_web without Kivy.
        from kivy.clock import Clock

        from carveracontroller.CNC import CNC  # CNC.py: class CNC, vars dict at CNC.py:208-267

        self._Clock = Clock
        self._CNC = CNC

    # ------------------------------------------------------------------ setup
    def attach(self, *_dt) -> None:
        """Call on the Kivy thread after App.build() (Clock.schedule_once(..., 0) before main())."""
        from kivy.app import App

        self._app = App.get_running_app()  # MakeraApp, main.py:9616
        self._root = self._app.root  # Makera, main.py:2582 (built in MakeraApp.build, main.py:9683)
        try:
            # serial_listeners.py (new in 2.3.0): callback(msg_kind, line) on the Kivy thread
            from carveracontroller.serial_listeners import register_serial_listener

            self._listener_handle = register_serial_listener(self._on_serial_line)
        except ImportError:
            log.warning("serial_listeners not available (Controller < 2.3.0); job end detected from status only")
        self._snapshot_event = self._Clock.schedule_interval(self._tick, 1.0 / self.SNAPSHOT_HZ)
        self._tick(0)
        log.info("carvera_web adapter attached to Controller %s", self.controller_version)

    @property
    def root(self):
        return self._root

    def detach(self) -> None:
        if self._snapshot_event is not None:
            self._snapshot_event.cancel()
            self._snapshot_event = None
        if self._listener_handle is not None:
            from carveracontroller.serial_listeners import unregister_serial_listener

            unregister_serial_listener(self._listener_handle)
            self._listener_handle = None
        if self._root is not None and (self._upload_active or self._controller_upload_busy()):
            # doUpload re-reads file_popup.machine_dir AFTER the transfer (main.py:6659) - changing it
            # now would store the file under a wrong cache path (and triggers the upstream
            # UnboundLocalError in doUpload). The process is ending anyway; leave the dir alone.
            log.info("detach: upload still running - file_popup.machine_dir left as is")
            return
        self._restore_machine_dir()

    # --------------------------------------------------------------- shutdown
    def active_upload(self) -> str:
        """Name of the file being transferred to the SD card right now ("" if none). Any thread."""
        if self._upload_active and self._upload.get("state") == "uploading":
            return str(self._upload.get("file") or "")
        root = self._root
        if root is not None and (getattr(root, "uploading", False)
                                 or getattr(getattr(root, "controller", None), "sendNUM", 0) != 0):
            # the Controller's own upload (main.py:6569 uploading_file, may be the temp .lz)
            name = os.path.basename(str(getattr(root, "uploading_file", "") or ""))
            return name[:-3] if name.endswith(".lz") else (name or "?")
        return ""

    def controller_temp_dir(self):
        """The Controller's private temp dir (Makera.temp_dir = tempfile.mkdtemp(), main.py:2749), only
        if it really is a mkdtemp() dir directly under the system temp dir; else None."""
        root = self._root
        path = getattr(root, "temp_dir", None) if root is not None else None
        if not path or not isinstance(path, str):
            return None
        try:
            real = os.path.realpath(path)
            tmp = os.path.realpath(tempfile.gettempdir())
        except Exception:
            return None
        if os.path.dirname(real) != tmp or not os.path.basename(real).startswith(tempfile.gettempprefix()):
            return None
        if os.path.islink(path) or not os.path.isdir(real):
            return None
        return real

    def cleanup_controller_temp_dir(self) -> bool:
        """Remove the Controller's temp dir (copies of uploaded/downloaded G-code). The Controller does
        that only in on_request_close (main.py:3061), i.e. never on SIGTERM / Ctrl+C. Errors ignored."""
        path = self.controller_temp_dir()
        if path is None:
            return False
        shutil.rmtree(path, ignore_errors=True)
        removed = not os.path.exists(path)
        log.info("Controller temp dir %s %s", path, "removed" if removed else "NOT removed")
        return removed

    # ------------------------------------------------------------- snapshot
    def _on_serial_line(self, msg_kind: int, line: str) -> None:
        if isinstance(line, bytes):
            line = line.decode(errors="ignore")
        self.hub.publish_line(str(line), kind=msg_kind)

    def _tick(self, _dt) -> None:
        try:
            self._update_upload_state()
            self.hub.publish(self._make_snapshot())
        except Exception:
            self._tick_errors += 1
            now = time.time()
            if self._tick_error_logged_at is None or now - self._tick_error_logged_at >= self.TICK_ERROR_LOG_INTERVAL:
                log.exception("snapshot failed (%d failures since last report)", self._tick_errors)
                self._tick_error_logged_at = now
                self._tick_errors = 0
        else:
            if self._tick_error_logged_at is not None:
                log.info("snapshot OK again (%d more failures before recovery)", self._tick_errors)
                self._tick_error_logged_at = None
                self._tick_errors = 0

    def _tool_name(self, n) -> str:
        """Name for arbitrary tool number from the CAM header tool table (if the selected file has one)."""
        try:
            from carveracontroller.addons.tool_visualization.tooltip_builder import format_tool_tooltip  # tooltip_builder.py:170
            from carveracontroller.CNC import LASER_TOOL_NUMBER, ZPROBE_TOOL_NUMBER  # CNC.py:145-146

            if n is None or n < 0:
                return ""
            if n == ZPROBE_TOOL_NUMBER:
                return "Probe"
            if n == LASER_TOOL_NUMBER:
                return "Laser"
            tool_def = (getattr(self._root, "tool_table", None) or {}).get(n)  # main.py:2661, filled at main.py:9306
            if not tool_def:
                return ""
            text = format_tool_tooltip(tool_def, markup=False, unit=getattr(self._root, "document_unit", "mm")) or ""
            # multi-line "T1 · Chamfer Mill\nV-bit 0.2 mm\n\nØ 0.2 mm" -> one line
            return core.normalize_tool_name(text, n)
        except Exception:
            return ""

    def _target_tool_name(self) -> str:
        v = self._CNC.vars
        tt = v.get("target_tool", -1)
        if tt is None or tt == -1:
            return ""
        try:
            text = self._root._format_target_tool_text()  # main.py:4618
        except Exception:
            text = ""
        # _format_target_tool_text falls back to str(tool_number) when there is no name
        if text == str(tt):
            return ""
        # CA1 (has_atc False) popup text is multi-line: "T3 · Drill\nDrill 0.8 mm\n\nØ 0.8 mm" -> one line
        return core.normalize_tool_name(text, tt)

    def _remaining_seconds(self, playing: bool):
        if not playing:
            return None
        # main.py:7038 - Controller's own live estimate (anchored on the gcode viewer's time estimate)
        r = self._safe(lambda: float(self._root._current_remaining_sec()), None)
        return r if r and r > 0 else None

    @staticmethod
    def _playing(app, root, v, connected: bool = True) -> bool:
        """Is a job playing - computed fresh from CNC.vars with the Controller's own rule.

        Not MakeraApp.playing: that is recomputed only in Makera.updateStatus (main.py:7607-7650) and
        while the firmware is unknown it is derived from playedlines > 0 - but the status P field keeps
        the line count of the LAST job since machine boot. After every (re)connect root.fw_version is
        set at once (main.py:4283) while app.is_community_firmware / fw_version_digitized follow a frame
        later (_apply_detected_firmware, main.py:5544) -> app.playing was True for a moment -> bogus
        job_started + "Úloha dokončena" on reconnect while idle.

        - not connected -> False (contract: playing is never true while disconnected)
        - firmware known as community >= 2.1.0 -> is_playing == 1 (Controller's use_cf_playing_flag)
        - firmware known otherwise (stock) -> playedlines > 0 (Controller's fallback)
        - firmware not known yet -> is_playing == 1 (community sends it; stock shows the job a few
          seconds later, once the version is known)"""
        if not connected or v.get("state", NOT_CONNECTED_STATE) == NOT_CONNECTED_STATE:
            return False
        fw = getattr(app, "fw_version_digitized", 0) or 0  # main.py:9649, 0 until known / after disconnect
        if fw:
            if getattr(app, "is_community_firmware", False) and fw >= _digitize_v(CF_PLAYING_FLAG_MIN_FW):
                return v.get("is_playing") == 1
            lines = v.get("playedlines", 0)
            return isinstance(lines, int) and lines > 0
        return v.get("is_playing") == 1

    def _controller_loading(self) -> bool:
        """The Controller is loading / parsing the selected G-code or still computing its time estimate."""
        root = self._root
        if getattr(root, "loading_file", False):  # set in load_start main.py:9066, cleared 9173/9241/9361
            self._await_load_until = 0.0
            return True
        viewer = getattr(root, "gcode_viewer", None)
        # GcodeViewer.py:1543 - async time estimate of a freshly loaded file (progress popup still open)
        if viewer is not None and getattr(viewer, "line_times_job_show_progress", False) is True:
            return True
        return time.time() < self._await_load_until

    def _connected(self, stream, state: str) -> bool:
        """Connected AND the first machine status of this connection has arrived.

        Right after (re)connect the Controller shows the placeholder state "Wait" while CNC.vars still
        hold defaults (fresh process: is_playing None) or values from the previous connection. Reporting
        connected=true then would e.g. announce a running job as a new job_started (launcher restart
        mid-job) - so the snapshot stays disconnected until a real status replaced the placeholder."""
        if stream is not self._conn_stream:
            self._conn_stream = stream
            self._conn_since = time.time()
            self._conn_status_seen = False
        if stream is None or state == NOT_CONNECTED_STATE:
            return False
        if not self._conn_status_seen:
            if state != CONNECTED_STATE or time.time() - self._conn_since > CONNECT_STATUS_TIMEOUT:
                self._conn_status_seen = True
        return self._conn_status_seen

    def _firmware_known(self) -> bool:
        return bool(getattr(self._app, "fw_version_digitized", 0) or getattr(self._root, "fw_version", ""))

    def _make_snapshot(self) -> dict:
        v = self._CNC.vars
        app, root = self._app, self._root
        ctl = root.controller  # Controller instance (Controller.py)
        state = str(v.get("state", NOT_CONNECTED_STATE))  # written by Controller.py:1410 / 1709 / 1756 / 1784
        # stream is set on connect (Controller.py:1723) and cleared on close (Controller.py:1754/1780)
        connected = self._connected(ctl.stream, state)
        loading = self._controller_loading()
        busy = bool(
            getattr(root, "uploading", False)  # main.py:2638
            or getattr(ctl, "sendNUM", 0) != 0  # Controller.py:147
            or getattr(ctl, "loadNUM", 0) != 0  # Controller.py:141
            or loading
        )
        tool = v.get("tool", -1)
        tt = v.get("target_tool", -1)
        # NOTE: state can be "Idle" while playing (G04 dwell / spindle spin-down mid-job) and percent
        # reaches 100 before the real end.
        playing = self._playing(app, root, v, connected)
        # During "Wait" right after connect the firmware reports tool 0 (= probe) before the real tool.
        tool_known = connected and state not in (CONNECTED_STATE, NOT_CONNECTED_STATE) and self._firmware_known()
        lines = v.get("playedlines", 0)
        if not isinstance(lines, int) or lines < 0:  # -1 = no P field yet (no job since boot)
            lines = None
        return {
            "ready": True,
            "ts": time.time(),
            "controller_version": self.controller_version,
            "connected": bool(connected),
            "state": state,
            "playing": playing,
            "file": str(app.selected_remote_filename or ""),  # main.py:9630
            "wpos": {"x": v.get("wx", 0.0), "y": v.get("wy", 0.0), "z": v.get("wz", 0.0), "a": v.get("wa", 0.0)},
            "mpos": {"x": v.get("mx", 0.0), "y": v.get("my", 0.0), "z": v.get("mz", 0.0), "a": v.get("ma", 0.0)},
            "spindle_rpm": v.get("curspindle", 0.0),
            "spindle_target": v.get("tarspindle", 0.0),
            "feed": v.get("curfeed", 0.0),
            "feed_override": v.get("OvFeed", 100),
            "spindle_override": v.get("OvSpindle", 100),
            "progress": {
                "percent": v.get("playedpercent", 0),
                "lines": lines,
                "seconds": v.get("playedseconds", 0),
                "remaining": self._remaining_seconds(playing),
            },
            "tool": tool,
            "tool_name": self._tool_name(tool) if tool_known else "",
            # target_tool is only meaningful in state "Tool"; afterwards the firmware keeps it = tool
            "target_tool": tt if state == "Tool" else -1,
            "target_tool_name": self._target_tool_name() if state == "Tool" else "",
            # M331.3 "Auto Ext. Out" (status S field, Controller.py:1483). Sticky: stays on after the
            # job ends and after halt/unlock until M332.3 - worth showing in the status.
            "auto_ext_out": bool(v.get("extoutmode", 0) == 1) if connected else False,
            "firmware_version": str(getattr(root, "fw_version", "") or "") if connected else "",  # main.py:2681
            "model": str(getattr(app, "model", "") or "") if connected else "",  # main.py:5660
            "alarm_message": str(v.get("alarm_message", "") or ""),
            # halt_reason is NOT an alarm indicator: the firmware never resets it after unlock
            "halt_reason": v.get("halt_reason", 0),
            "busy": busy,
            "controller_loading": loading,
            "popup_open": bool(self._safe(lambda: root._is_popup_open(), False)),  # main.py:8496
            "upload": dict(self._upload),
            "upload_in_progress": self._upload_active,
            "has_atc": bool(getattr(app, "has_atc", False)),
        }

    def machine_info(self) -> dict:
        """Read-only diagnostics for bug reports (plain attribute reads, safe from any thread).

        Firmware version: Makera.fw_version (main.py:2681), parsed from the machine's `version`
        reply at main.py:4283; model: MakeraApp.model (main.py:5660); community flag:
        MakeraApp.is_community_firmware (main.py:5544). Empty until the machine answered."""
        app, root = self._app, self._root
        return {
            "controller_version": self.controller_version,
            "firmware_version": str(getattr(root, "fw_version", "") or "") if root is not None else "",
            "model": str(getattr(app, "model", "") or "") if app is not None else "",
            "community_firmware": bool(getattr(app, "is_community_firmware", False)) if app is not None else None,
        }

    @staticmethod
    def _safe(fn, default):
        try:
            return fn()
        except Exception:
            return default

    # ---------------------------------------------------------------- upload
    def _restore_machine_dir(self) -> None:
        """Put the Controller's file browser dir back to what it was before our upload."""
        saved, self._saved_machine_dir = self._saved_machine_dir, None
        if saved is not None and self._root is not None:
            try:
                self._root.file_popup.machine_dir = saved  # FileBrowserPopup.py:132 (StringProperty)
            except Exception:
                log.exception("could not restore file_popup.machine_dir")

    def _controller_upload_busy(self) -> bool:
        root = self._root
        return bool(getattr(root, "uploading", False) or getattr(root.controller, "sendNUM", 0) != 0
                    or getattr(root, "loading_file", False))

    @classmethod
    def watchdog_limit(cls, size: int = 0) -> float:
        """Seconds WITHOUT PROGRESS before the web gives up an upload (size no longer matters)."""
        return cls.WATCHDOG_NO_PROGRESS

    def _set_upload_finished(self, **fields) -> None:
        self._upload.update(**fields)
        self._upload_finished_at = time.time()

    def _maybe_reset_upload_status(self, now: float, selected: str) -> None:
        """done/unknown/error -> idle once another file is selected or UPLOAD_STATUS_TTL passed."""
        st = self._upload.get("state")
        if st not in ("done", "unknown", "error") or self._upload_active:
            return
        expired = self._upload_finished_at is not None and now - self._upload_finished_at > UPLOAD_STATUS_TTL
        other_file = st == "done" and selected != self._upload.get("remote", "")
        if expired or other_file:
            self._upload = {"state": "idle", "file": "", "remote": "", "message": "", "ts": now}
            self._upload_finished_at = None

    def _upload_progress_value(self):
        # main.py:6853 progressUpdate -> progress_popup.progress_value (driven by uploadCallback main.py:6738)
        return self._safe(lambda: float(self._root.progress_popup.progress_value), None)

    def _watchdog(self, now: float) -> bool:
        """True if the watchdog gave up on the current upload (state -> unknown, web lock released)."""
        w = self._watch
        if w is None or self._upload["state"] != "uploading":
            return False
        p = self._upload_progress_value()
        if p is not None and p != w["progress"]:
            w.update(progress=p, last_change=now)
            return False
        if now - w["last_change"] <= w["limit"]:
            return False
        busy = self._controller_upload_busy()
        if not busy:
            self._restore_machine_dir()
            msg = "Přenos se nepotvrdil ani po %d s (Controller už nic nenahrává) – zkontroluj Controller." % w["limit"]
        else:
            # Keep the forced machine_dir (Controller may still compute the remote name from it);
            # it is restored on a later tick once the Controller is idle.
            msg = ("Přenos nemá žádný postup %d s a Controller stále hlásí přenos – web ho přestal hlídat. "
                   "Zkontroluj / zruš přenos v Controlleru (případně restart Controlleru)." % w["limit"])
        log.warning("upload watchdog: %s (controller busy=%s)", self._upload["file"], busy)
        self._upload_active = False
        self._watch = None
        self._set_upload_finished(state="unknown", message=msg, controller_busy=busy)
        self.hub.publish_event("upload_unknown", file=self._upload["file"], reason="watchdog",
                               controller_busy=busy, message=msg)
        return True

    def _update_upload_state(self) -> None:
        """Kivy thread: detect the end of Makera.doUpload (main.py:6578) and finish our bookkeeping."""
        now = time.time()
        if not self._upload_active:
            # machine_dir kept forced by the watchdog while the Controller was still busy
            if self._saved_machine_dir is not None and self._root is not None and not self._controller_upload_busy():
                self._restore_machine_dir()
            if self._app is not None:
                self._maybe_reset_upload_status(now, str(getattr(self._app, "selected_remote_filename", "") or ""))
            else:
                self._maybe_reset_upload_status(now, self._upload.get("remote", ""))
            return
        root, ctl = self._root, self._root.controller
        if self._watchdog(now):
            return
        thread_done = not getattr(root, "uploading", False) and getattr(ctl, "sendNUM", 0) == 0
        if not thread_done:
            return
        if self._upload_thread_done_at is None:
            self._upload_thread_done_at = now
            # doUpload has computed remotename/local_path (main.py:6597/6656) -> safe to restore now
            self._restore_machine_dir()
        if self._upload["state"] != "uploading":
            self._upload_active = False  # callback already arrived
            return
        lz_pending = bool(getattr(root, "pending_decompress_callback", None) or getattr(root, "decompstatus", False))
        grace = self.LZ_GRACE if lz_pending else self.CALLBACK_GRACE
        if now - self._upload_thread_done_at > grace:
            self._set_upload_finished(state="unknown",
                                      message="Přenos skončil bez potvrzení (zrušen / chyba?) – zkontroluj Controller.")
            self._upload_active = False
            self._watch = None
            self.hub.publish_event("upload_unknown", file=self._upload["file"], controller_busy=False)

    def _upload_done(self, remote_path, local_path) -> None:
        """uploadLocalFile success callback (Kivy thread; main.py:6713 for .lz after decompression,
        main.py:6715 otherwise). Attributed by the REMOTE name, not by "the current upload": a late
        callback of an older upload must not mark the current one done or select the old file."""
        name = os.path.basename(str(remote_path or ""))
        if name.endswith(".lz"):
            name = name[:-3]
        current = self._upload.get("file", "")
        if not name or name != current or self._upload.get("state") not in ("uploading", "unknown"):
            log.warning("upload callback for %r ignored (current upload %r, state %s)",
                        str(remote_path), current, self._upload.get("state"))
            return
        # Same as the Controller's own file dialog: select the uploaded file (main.py:4830)
        try:
            self._root.select_file(remote_path, local_path)
            self._await_load_until = time.time() + LOAD_START_GRACE
        finally:
            if not self._controller_upload_busy():
                self._restore_machine_dir()
            self._upload_active = False
            self._watch = None
            self._set_upload_finished(state="done", remote=str(remote_path),
                                      message="Nahráno a vybráno v Controlleru.", controller_busy=False)
            self.hub.publish_event("upload_done", file=self._upload["file"], remote=str(remote_path))

    def upload_to_sd(self, path: str, timeout: float = 5.0) -> dict:
        """Upload a local G-code file to /sd/gcodes (called from a web worker thread).

        The remote name is the basename of `path` (the caller makes it unique). The guard is
        re-checked on the Kivy thread against a fresh snapshot before anything is touched."""
        if not self._upload_lock.acquire(blocking=False):
            raise core.ActionError("upload_in_progress", "Už probíhá jiný přenos souboru.")
        try:
            return self._call_on_kivy(lambda: self._start_upload(path), timeout)
        finally:
            self._upload_lock.release()

    def _start_upload(self, path: str) -> dict:
        core.check_upload_guard(self._make_snapshot())
        root = self._root
        if root._is_popup_open():  # main.py:8496
            raise core.ActionError("popup_open", "V Controlleru je otevřený dialog – zavři ho a zkus znovu.")
        # uploadLocalFile uploads into file_popup.machine_dir (main.py:6597). Force the gcode dir and
        # restore the user's dir once doUpload has computed the remote name (_update_upload_state).
        if self._saved_machine_dir is None:  # else: a restore is still pending (watchdog) - keep the user's dir
            self._saved_machine_dir = root.file_popup.machine_dir
        root.file_popup.machine_dir = MACHINE_BASE_DIR
        name = os.path.basename(path)
        self._upload_active = True
        self._upload_thread_done_at = None
        self._upload_finished_at = None
        self._watch = {"limit": self.watchdog_limit(), "last_change": time.time(),
                       "progress": self._upload_progress_value()}
        self._upload = {"state": "uploading", "file": name, "remote": MACHINE_BASE_DIR + "/" + name,
                        "message": "", "ts": time.time()}
        self._precreate_lz(path)
        try:
            # main.py:6564; firmware=False explicitly so it can never be treated as a firmware image.
            # Compression (compress_file) runs synchronously in here, the transfer in a thread.
            root.uploadLocalFile(path, callback=self._upload_done, firmware=False)
        except Exception:
            self._upload_active = False
            self._watch = None
            self._set_upload_finished(state="error", message="uploadLocalFile selhal")
            self._restore_machine_dir()
            raise
        finally:
            self._drop_unused_lz()
        return {"ok": True, "remote_dir": MACHINE_BASE_DIR, "remote": MACHINE_BASE_DIR + "/" + name, "file": name}

    def _precreate_lz(self, path: str) -> None:
        """compress_file (main.py:6138) writes <file>.lz next to the file only if os.access(<file>.lz,
        W_OK) - always False for a file that does not exist yet -> it logs "Compression failed: Cannot
        write to ..." and compresses into its temp_dir instead (a copy of every upload, plus the
        UnboundLocalError path in doUpload). An empty placeholder makes it compress in place, next to
        our staged file; doUpload deletes the .lz after the transfer (main.py:6643/6699/6704)."""
        self._precreated_lz = None
        lz = path + ".lz"
        try:
            with open(lz, "x"):
                pass
            self._precreated_lz = lz
        except OSError:
            pass  # exists already / dir not writable: the Controller falls back to its temp dir

    def _drop_unused_lz(self) -> None:
        """Remove our placeholder if the Controller did not compress into it (no lz support, error)."""
        lz, self._precreated_lz = self._precreated_lz, None
        if lz is None:
            return
        try:
            if str(getattr(self._root, "uploading_file", "") or "") != lz and os.path.getsize(lz) == 0:
                os.remove(lz)
        except OSError:
            pass

    def _call_on_kivy(self, fn, timeout: float):
        """Run fn on the Kivy thread and wait. On timeout the event is cancelled and a flag makes
        sure it can never run late; if it already started, wait for it to finish instead."""
        result: dict = {}
        done = threading.Event()
        gate = threading.Lock()
        flags = {"cancelled": False, "started": False}

        def _do(_dt):
            with gate:
                if flags["cancelled"]:
                    return
                flags["started"] = True
            try:
                result["value"] = fn()
            except Exception as e:  # noqa: BLE001
                result["error"] = e
            finally:
                done.set()

        ev = self._Clock.schedule_once(_do, 0)
        if not done.wait(timeout):
            with gate:
                if not flags["started"]:
                    flags["cancelled"] = True
                    ev.cancel()
                    raise core.ActionError("timeout", "Controller nereagoval do %g s (GUI zaneprázdněné?) – nic se neodeslalo." % timeout, 504)
            # started just before the timeout: it is short, wait for the real result
            if not done.wait(60):
                raise core.ActionError("timeout", "Controller nedokončil požadavek – zkontroluj Controller.", 504)
        if "error" in result:
            raise result["error"]
        return result.get("value") or {"ok": True}
