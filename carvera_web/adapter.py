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
    # Watchdog: an upload with no visible progress for longer than size/WATCHDOG_RATE + WATCHDOG_BASE
    # (at least WATCHDOG_MIN) is given up by the web (doUpload can return early without resetting
    # sendNUM, e.g. os.path.getsize failure at main.py:6583-6596). The watchdog never talks to the machine.
    WATCHDOG_RATE = 5000.0  # B/s, pessimistic USB transfer rate
    WATCHDOG_BASE = 120.0
    WATCHDOG_MIN = 180.0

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
        if self._listener_handle is not None:
            from carveracontroller.serial_listeners import unregister_serial_listener

            unregister_serial_listener(self._listener_handle)
        self._restore_machine_dir()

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
            log.exception("snapshot failed")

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
    def _playing(app, root, v) -> bool:
        """MakeraApp.playing, except in the first seconds after (re)connecting.

        Until the Controller knows the firmware version (Makera.fw_version, asked after connect),
        main.py:7607-7615 decides "playing" from playedlines > 0 instead of is_playing - and the status
        P field keeps the line count of the LAST job since machine boot. Seen in the simulator:
        reconnect after an aborted job -> app.playing True for ~7 s -> bogus job_started/job_finished
        ("Úloha dokončena") on every reconnect. In that window use the raw is_playing flag (4th value
        of P, sent by Community firmware >= 2.1.0; absent -> not playing)."""
        if getattr(root, "fw_version", ""):
            return bool(app.playing)
        return v.get("is_playing") == 1

    def _make_snapshot(self) -> dict:
        v = self._CNC.vars
        app, root = self._app, self._root
        ctl = root.controller  # Controller instance (Controller.py)
        state = str(v.get("state", NOT_CONNECTED_STATE))  # written by Controller.py:1410 / 1709 / 1756 / 1784
        # stream is set on connect (Controller.py:1723) and cleared on close (Controller.py:1754/1780)
        connected = ctl.stream is not None and state != NOT_CONNECTED_STATE
        busy = bool(
            getattr(root, "uploading", False)  # main.py:2638
            or getattr(ctl, "sendNUM", 0) != 0  # Controller.py:147
            or getattr(ctl, "loadNUM", 0) != 0  # Controller.py:141
        )
        tool = v.get("tool", -1)
        tt = v.get("target_tool", -1)
        # MakeraApp.playing main.py:9618, set at main.py:7627/7645 from CNC.vars["is_playing"] (status P
        # field, 4th value) on community firmware >= 2.1.0. NOTE: state can be "Idle" while playing
        # (G04 dwell / spindle spin-down mid-job) and percent reaches 100 before the real end.
        playing = self._playing(app, root, v)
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
            "tool_name": self._tool_name(tool) if connected else "",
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
        return bool(getattr(root, "uploading", False) or getattr(root.controller, "sendNUM", 0) != 0)

    @classmethod
    def watchdog_limit(cls, size: int) -> float:
        return max(cls.WATCHDOG_MIN, (size or 0) / cls.WATCHDOG_RATE + cls.WATCHDOG_BASE)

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
        self._upload.update(state="unknown", message=msg, controller_busy=busy)
        self.hub.publish_event("upload_unknown", file=self._upload["file"], reason="watchdog",
                               controller_busy=busy, message=msg)
        return True

    def _update_upload_state(self) -> None:
        """Kivy thread: detect the end of Makera.doUpload (main.py:6578) and finish our bookkeeping."""
        if not self._upload_active:
            # machine_dir kept forced by the watchdog while the Controller was still busy
            if self._saved_machine_dir is not None and self._root is not None and not self._controller_upload_busy():
                self._restore_machine_dir()
            return
        root, ctl = self._root, self._root.controller
        now = time.time()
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
            self._upload.update(state="unknown", message="Přenos skončil bez potvrzení (zrušen / chyba?) – zkontroluj Controller.")
            self._upload_active = False
            self._watch = None
            self.hub.publish_event("upload_unknown", file=self._upload["file"], controller_busy=False)

    def _upload_done(self, remote_path, local_path) -> None:
        # Same as the Controller's own file dialog: select the uploaded file (main.py:4830)
        try:
            self._root.select_file(remote_path, local_path)
        finally:
            self._restore_machine_dir()
            self._upload_active = False
            self._watch = None
            self._upload.update(state="done", remote=str(remote_path), message="Nahráno a vybráno v Controlleru.",
                                controller_busy=False)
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
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        self._upload_active = True
        self._upload_thread_done_at = None
        self._watch = {"limit": self.watchdog_limit(size), "last_change": time.time(),
                       "progress": self._upload_progress_value()}
        self._upload = {"state": "uploading", "file": name, "remote": MACHINE_BASE_DIR + "/" + name,
                        "message": "", "ts": time.time()}
        try:
            # main.py:6564; firmware=False explicitly so it can never be treated as a firmware image
            root.uploadLocalFile(path, callback=self._upload_done, firmware=False)
        except Exception:
            self._upload_active = False
            self._watch = None
            self._upload.update(state="error", message="uploadLocalFile selhal")
            self._restore_machine_dir()
            raise
        return {"ok": True, "remote_dir": MACHINE_BASE_DIR, "remote": MACHINE_BASE_DIR + "/" + name, "file": name}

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
