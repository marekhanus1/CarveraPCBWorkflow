"""Adapter-independent logic: snapshot hub, event detection, upload guard, validation.

Nothing in this module knows about Kivy or Carvera Controller internals. It works
on the normalized snapshot dict produced by an adapter (see adapter.py /
fake_adapter.py), so it can be unit-tested without the GUI.

The web add-on is a HUB, not a controller: the only machine-affecting action is
uploading a G-code file to the SD card (/sd/gcodes). Everything else (tool change
confirmation, alarms, pause/stop, Ext Out, origin, probing, starting the job)
stays in the Controller app.

Normalized snapshot (keys used here):
    ready: bool, connected: bool, state: str, playing: bool, file: str,
    tool: int, target_tool: int, target_tool_name: str,
    alarm_message: str, busy: bool, popup_open: bool, upload_in_progress: bool, ts: float
"""

from __future__ import annotations

import asyncio
import collections
import logging
import os
import re
import threading
import time
from datetime import datetime
from typing import Callable

log = logging.getLogger("carvera_web.core")

# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------


class ActionError(Exception):
    """Request refused (guard failed or invalid input). Maps to HTTP 4xx/5xx."""

    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def to_dict(self) -> dict:
        return {"ok": False, "error": self.code, "message": self.message}


# --------------------------------------------------------------------------
# Input validation
# --------------------------------------------------------------------------

GCODE_EXT = (".nc", ".gcode", ".cnc", ".tap")
GERBER_EXT = (".gbr", ".ger", ".gtl", ".gbl", ".gko", ".gm1", ".gml", ".gm", ".pho", ".art")
DRILL_EXT = (".drl", ".xln", ".exc")
MAX_GCODE_BYTES = 200 * 1024 * 1024
MAX_GERBER_BYTES = 20 * 1024 * 1024
MAX_UPLOAD_BYTES = MAX_GCODE_BYTES  # backwards-compatible name

# input role -> (allowed extensions, max size)
INPUT_ROLES = {
    "front": (GERBER_EXT, MAX_GERBER_BYTES),
    "outline": (GERBER_EXT, MAX_GERBER_BYTES),
    "drill": (DRILL_EXT, MAX_GERBER_BYTES),
    "gcode": (GCODE_EXT, MAX_GCODE_BYTES),
}

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def sanitize_filename(name: str | None, allowed_ext=GCODE_EXT) -> str:
    """Return a safe ASCII basename with an allowed extension or raise ActionError."""
    if not name:
        raise ActionError("invalid_filename", "Chybí název souboru.", 400)
    base = name.replace("\\", "/").split("/")[-1].strip()  # strip any client-side path
    stem, ext = os.path.splitext(base)
    if ext.lower() not in allowed_ext:
        raise ActionError(
            "invalid_extension",
            "Nepovolená přípona '%s'. Povolené: %s" % (ext, ", ".join(allowed_ext)),
            400,
        )
    stem = _SAFE_NAME_RE.sub("_", stem).strip("._")
    if not stem:
        raise ActionError("invalid_filename", "Neplatný název souboru.", 400)
    return stem[:100] + ext.lower()


def sanitize_upload_filename(name: str | None) -> str:
    return sanitize_filename(name, GCODE_EXT)


def sanitize_job_name(name) -> str:
    """Human job name (any Unicode), trimmed, 1..80 chars, no control characters."""
    if not isinstance(name, str):
        raise ActionError("invalid_name", "Název musí být text.", 400)
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    if not name:
        raise ActionError("invalid_name", "Název nesmí být prázdný.", 400)
    return name[:80]


def sd_stem(job_name: str) -> str:
    """ASCII stem for the SD card file name derived from the job name."""
    import unicodedata

    ascii_name = unicodedata.normalize("NFKD", job_name).encode("ascii", "ignore").decode()
    stem = _SAFE_NAME_RE.sub("_", ascii_name).strip("._-")
    return (stem or "job")[:40]


def sd_upload_name(job_name: str, now: datetime | None = None, taken=()) -> str:
    """`<sanitized-job-name>_<YYYYMMDD-HHMM>.nc`, with `-2`, `-3` … if that name is already taken.

    A fresh time-stamped name per upload means an existing file on the SD card is never
    silently overwritten (the Controller's uploadLocalFile does not ask when called directly).
    """
    now = now or datetime.now()
    base = "%s_%s" % (sd_stem(job_name), now.strftime("%Y%m%d-%H%M"))
    taken = set(taken)
    name = base + ".nc"
    i = 2
    while name in taken:
        name = "%s-%d.nc" % (base, i)
        i += 1
    return name


def validate_bool(value, field: str) -> bool:
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.lower() in ("true", "false", "on", "off", "1", "0"):
        return value.lower() in ("true", "on", "1")
    raise ActionError("invalid_" + field, "Pole '%s' musí být true/false." % field, 400)


# --------------------------------------------------------------------------
# Guard for the only machine-affecting action: upload to /sd/gcodes
# --------------------------------------------------------------------------


def check_upload_guard(snap: dict) -> None:
    """Raise ActionError if uploading a file to the machine is not allowed in snapshot `snap`."""
    if not snap or not snap.get("ready", True):
        raise ActionError("not_ready", "Controller ještě není připraven.", 503)
    if not snap.get("connected"):
        raise ActionError("not_connected", "Carvera není připojena (Controller je odpojený).", 409)
    state = snap.get("state", "")
    if state != "Idle" or snap.get("playing"):
        raise ActionError("not_idle", "Nahrávat lze jen ve stavu Idle bez běžící úlohy (stav %s)." % state)
    if snap.get("upload_in_progress"):
        raise ActionError("upload_in_progress", "Už probíhá jiný přenos souboru, počkej na jeho dokončení.")
    if snap.get("busy"):
        raise ActionError("busy", "Controller právě přenáší soubor nebo načítá data, zkus to za chvíli.")
    if snap.get("popup_open"):
        raise ActionError("popup_open", "V Controlleru je otevřený dialog – zavři ho a zkus znovu.")


# --------------------------------------------------------------------------
# Event detection
# --------------------------------------------------------------------------

# Firmware 2.3.1c (Player.cpp): "Playing <file>" on start (also "Playing file resumed" after a
# resume - NOT a start); "Done printing file" ONLY for M-code playback with a reply stream, never for
# the Controller's `play` command (verified in the simulator) -> the normal job end comes from the
# status flag (is_playing 1 -> 0, see EventDetector.feed).
LINE_JOB_STARTED = "Playing "
LINE_JOB_RESUMED = "Playing file resumed"
LINE_JOB_DONE = "Done printing file"
LINE_JOB_ABORTED = ("Aborted playing or paused file", "Aborted by halt")


def normalize_tool_name(text, number=None) -> str:
    """One-line tool name from the Controller's multi-line tool tooltip.

    Controller 2.3.0 `_format_target_tool_text()` returns e.g. "T1 · Chamfer Mill\nV-bit 0.2 mm\n\nØ 0.2 mm"
    (type, description, diameter). The web shows "T1 — <name>", so drop the "T<n> ·" prefix, collapse lines:
    -> "V-bit 0.2 mm (Chamfer Mill, Ø 0.2 mm)". Plain names ("Probe", "0.8 mm vrták") pass through."""
    if not text:
        return ""
    lines = [ln.strip() for ln in str(text).splitlines() if ln.strip()]
    if not lines:
        return ""
    head = lines[0]
    m = re.match(r"^T\s*-?\d+\s*(?:[·:\-–—]\s*)?(.*)$", head)
    if m and (number is None or re.match(r"^T\s*%s\b" % re.escape(str(number)), head)):
        head = m.group(1).strip()
    rest = lines[1:]
    if not rest:
        return head if head else ("T%s" % number if number is not None else "")
    name, extras = rest[0], []
    if head and head.lower() not in name.lower():
        extras.append(head)
    extras += [x for x in rest[1:] if x.lower() not in name.lower()]
    return name + (" (%s)" % ", ".join(extras) if extras else "")


class EventDetector:
    """Derives user-facing events from consecutive snapshots and serial lines.

    Events are dicts {type, ts, ...}. Types:
      connected, disconnected, tool_change, tool_change_done, tool_change_cancelled, alarm,
      job_started, job_finished, job_aborted
    Job end: the firmware's "Aborted …" lines (or "Done printing file", which `play` never sends)
    end the job immediately; normally the end comes from the `playing` flag (Controller: is_playing,
    4th value of the status P field) dropping for `end_grace` seconds (source="status").
    Deliberately NOT used as end signals (seen on firmware 2.3.1c in the simulator):
      * state "Idle" while playing (G04 dwells / spindle spin-down mid-job),
      * progress 100 % (reached seconds before the real end, e.g. during the final G28),
      * halt_reason (never reset after unlock), target_tool outside state "Tool" (stays = tool).
    """

    def __init__(self, end_grace: float = 2.0, clock: Callable[[], float] = time.time):
        self.prev: dict | None = None
        self.end_grace = end_grace
        self.clock = clock
        self._job_active = False
        self._end_reported = True
        self._pending_end: float | None = None
        self._saw_alarm_in_job = False
        self._file = ""
        self._abort_line_seen = False  # an "Aborted …" line arrived during the current Tool wait

    def _ev(self, type_: str, **kw) -> dict:
        d = {"type": type_, "ts": self.clock()}
        d.update(kw)
        return d

    def _start_job(self, file: str) -> list[dict]:
        out = []
        if not self._job_active:
            self._job_active = True
            self._end_reported = False
            self._pending_end = None
            self._saw_alarm_in_job = False
            self._file = file
            out.append(self._ev("job_started", file=file))
        return out

    def _end_job(self, type_: str, source: str, line: str = "") -> list[dict]:
        if self._end_reported:
            return []
        self._end_reported = True
        self._job_active = False
        self._pending_end = None
        kw = {"file": self._file, "source": source}
        if line:
            kw["line"] = line
        return [self._ev(type_, **kw)]

    def feed_line(self, line: str) -> list[dict]:
        line = (line or "").strip()
        if line.startswith(LINE_JOB_DONE):
            return self._end_job("job_finished", "firmware", line)
        if line.startswith(LINE_JOB_ABORTED):
            self._abort_line_seen = True
            return self._end_job("job_aborted", "firmware", line)
        if line.startswith(LINE_JOB_RESUMED):
            return []
        if line.startswith(LINE_JOB_STARTED):
            name = line[len(LINE_JOB_STARTED):].strip()
            if name in ("", "/"):  # `play` without a file name: firmware prints "Playing /" and plays nothing
                return []
            return self._start_job(name)
        return []

    def feed(self, cur: dict) -> list[dict]:
        events: list[dict] = []
        prev = self.prev or {}
        self.prev = cur
        now = self.clock()

        was_conn, is_conn = bool(prev.get("connected")), bool(cur.get("connected"))
        if prev and was_conn != is_conn:
            events.append(self._ev("connected" if is_conn else "disconnected"))

        ps, cs = prev.get("state"), cur.get("state")
        if cs != ps:
            if cs == "Tool":
                self._abort_line_seen = False
                events.append(
                    self._ev(
                        "tool_change",
                        tool=cur.get("target_tool"),
                        name=cur.get("target_tool_name") or "",
                        current_tool=cur.get("tool"),
                    )
                )
            elif ps == "Tool" and (self._abort_line_seen or cs in ("Alarm", "N/A") or not is_conn):
                # Stop/Cancel in the Controller (firmware "Aborted playing or paused file."), E-stop or
                # disconnect while waiting - the tool was NOT changed
                events.append(self._ev("tool_change_cancelled", tool=prev.get("target_tool")))
            elif ps == "Tool":
                # right after Confirm the firmware reports tool -1 (M493.2 T-1) until the ETS
                # calibration is done -> report the tool that was requested
                tt = prev.get("target_tool")
                done_tool = tt if isinstance(tt, int) and tt >= 0 else cur.get("tool")
                events.append(self._ev("tool_change_done", tool=done_tool))
            if cs == "Alarm":
                if self._job_active:
                    self._saw_alarm_in_job = True
                events.append(self._ev("alarm", message=cur.get("alarm_message") or ""))

        pp, cp = bool(prev.get("playing")), bool(cur.get("playing"))
        if cp and not pp:
            events += self._start_job(cur.get("file") or "")
        elif pp and not cp and not self._end_reported:
            self._pending_end = now
        elif cp:
            self._pending_end = None

        if not is_conn and self._job_active and not self._end_reported:
            events += self._end_job("job_aborted", "disconnect")
        elif self._pending_end is not None and now - self._pending_end >= self.end_grace:
            kind = "job_aborted" if (self._saw_alarm_in_job or cs == "Alarm") else "job_finished"
            events += self._end_job(kind, "status")
        return events


# --------------------------------------------------------------------------
# Hub: latest snapshot + recent events + async subscribers (SSE) + listeners
# --------------------------------------------------------------------------


class Hub:
    """Thread-safe store. publish()/publish_line()/publish_event() may be called from any
    thread (normally the Kivy main thread); SSE subscribers live on the web asyncio loop.
    Listeners (plain callables) are called synchronously in the producer thread for every event.
    """

    # Diagnostics history (for bug reports): ~15 min of state samples (<= 1/s, only when something
    # other than `ts` changed), all events from that window, and the last serial lines.
    HISTORY_SECONDS = 15 * 60
    STATE_SAMPLE_INTERVAL = 1.0
    STATE_HISTORY_MAX = 1200  # hard bound in addition to the age limit
    EVENT_HISTORY_MAX = 5000
    SERIAL_HISTORY_MAX = 2000
    SERIAL_LINE_MAX = 500  # chars kept per serial line

    def __init__(self, detector: EventDetector | None = None, history: int = 100,
                 history_seconds: float | None = None, clock: Callable[[], float] = time.time):
        self._lock = threading.Lock()
        self._subs_lock = threading.Lock()
        self._snap: dict = {"ready": False, "connected": False, "state": "N/A"}
        self._events: collections.deque = collections.deque(maxlen=history)
        self.history_seconds = self.HISTORY_SECONDS if history_seconds is None else history_seconds
        self._clock = clock
        self._state_hist: collections.deque = collections.deque(maxlen=self.STATE_HISTORY_MAX)  # (ts, snap)
        self._last_sample_ts = 0.0
        self._last_sample_cmp: dict | None = None
        self._event_hist: collections.deque = collections.deque(maxlen=self.EVENT_HISTORY_MAX)
        self._serial_hist: collections.deque = collections.deque(maxlen=self.SERIAL_HISTORY_MAX)
        self._seq = 0
        # Event ids restart at 1 with every process; the browser dedupes by (boot, id) so a page
        # that survives a server restart does not drop new events as "already seen".
        self.boot = "%x-%s" % (int(time.time() * 1000), os.urandom(3).hex())
        self._subs: set[asyncio.Queue] = set()
        self._listeners: list[Callable[[dict], None]] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self.detector = detector or EventDetector()

    # --- producer side -------------------------------------------------
    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def add_listener(self, fn: Callable[[dict], None]) -> None:
        with self._subs_lock:
            self._listeners.append(fn)

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._snap)

    def recent_events(self) -> list[dict]:
        with self._lock:
            return list(self._events)

    def publish(self, snap: dict) -> list[dict]:
        with self._lock:
            events = self.detector.feed(snap)
            self._snap = dict(snap)
            stamped = self._stamp(events)
            self._sample_state(self._snap)
        self._broadcast({"kind": "state", "data": snap})
        for e in stamped:
            self._emit(e)
        return stamped

    def publish_line(self, line: str, kind: int | None = None) -> list[dict]:
        with self._lock:
            text = str(line).rstrip("\r\n")
            if len(text) > self.SERIAL_LINE_MAX:
                text = text[: self.SERIAL_LINE_MAX] + "…"
            self._serial_hist.append((self._clock(), kind, text))
            stamped = self._stamp(self.detector.feed_line(line))
        for e in stamped:
            self._emit(e)
        return stamped

    def publish_event(self, type_: str, **kw) -> dict:
        ev = {"type": type_, "ts": self._clock()}
        ev.update(kw)
        with self._lock:
            (ev,) = self._stamp([ev])
        self._emit(ev)
        return ev

    def _stamp(self, events: list[dict]) -> list[dict]:
        for e in events:
            self._seq += 1
            e["id"] = self._seq
            e["boot"] = self.boot
            self._events.append(e)
            self._event_hist.append(e)
        if events:
            self._prune(self._event_hist, lambda e: e.get("ts", 0))
        return events

    # --- diagnostics history (bug reports) ---------------------------------
    def _prune(self, dq: collections.deque, ts_of) -> None:
        limit = self._clock() - self.history_seconds
        while dq and ts_of(dq[0]) < limit:
            dq.popleft()

    def _sample_state(self, snap: dict) -> None:
        """Lock held. Keep at most one sample per STATE_SAMPLE_INTERVAL, only if something changed."""
        now = self._clock()
        if now - self._last_sample_ts < self.STATE_SAMPLE_INTERVAL:
            return
        cmp = {k: v for k, v in snap.items() if k != "ts"}
        if cmp == self._last_sample_cmp:
            return
        self._last_sample_ts = now
        self._last_sample_cmp = cmp
        self._state_hist.append((now, snap))  # snap is our private copy, never mutated later
        self._prune(self._state_hist, lambda item: item[0])

    def state_history(self) -> list[dict]:
        """Samples as [{"ts", "full": snap} first, then {"ts", "changed": {key: value}}] (oldest first)."""
        with self._lock:
            self._prune(self._state_hist, lambda item: item[0])
            items = list(self._state_hist)
        out, prev = [], None
        for ts, snap in items:
            if prev is None:
                out.append({"ts": ts, "full": snap})
            else:
                changed = {k: v for k, v in snap.items() if k != "ts" and prev.get(k) != v}
                removed = [k for k in prev if k not in snap]
                rec = {"ts": ts, "changed": changed}
                if removed:
                    rec["removed"] = removed
                out.append(rec)
            prev = snap
        return out

    def event_history(self) -> list[dict]:
        with self._lock:
            self._prune(self._event_hist, lambda e: e.get("ts", 0))
            return [dict(e) for e in self._event_hist]

    def serial_history(self) -> list[tuple]:
        """[(ts, msg_kind | None, line)] – last SERIAL_HISTORY_MAX lines the adapter passed in."""
        with self._lock:
            return list(self._serial_hist)

    def _emit(self, ev: dict) -> None:
        with self._subs_lock:
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn(ev)
            except Exception:  # noqa: BLE001 - a listener must never break the producer
                log.exception("event listener failed")
        self._broadcast({"kind": "event", "data": ev})

    def _broadcast(self, msg: dict) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        with self._subs_lock:  # copy under the lock: subscribe/unsubscribe run on another thread
            subs = list(self._subs)
        for q in subs:
            try:
                loop.call_soon_threadsafe(_put_drop_oldest, q, msg)
            except RuntimeError:  # loop closed during shutdown
                return

    # --- consumer side (call on the web loop) ----------------------------
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        with self._subs_lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._subs_lock:
            self._subs.discard(q)

    def subscriber_count(self) -> int:
        with self._subs_lock:
            return len(self._subs)


def _put_drop_oldest(q: asyncio.Queue, msg: dict) -> None:
    if q.full():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
    q.put_nowait(msg)
