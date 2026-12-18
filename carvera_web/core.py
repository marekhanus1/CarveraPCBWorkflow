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
    tool: int, target_tool: int, target_tool_name: str, progress: {percent, ...},
    alarm_message: str, busy: bool, popup_open: bool, upload_in_progress: bool, ts: float,
    controller_loading: bool (optional)
The Hub adds: boot (server boot id), tool_wait_since, alarm_since (epoch s or None),
last_upload ({name, email, job_id, job_name, file, at} of the last SD upload from the web, or None) and
operator (same without `at`, only while a job is running/paused/waiting for a tool change – `playing`
or the detector's job_active – with that uploaded file and its sender is known, else None) – "who is
working on the Carvera". After the job ends the page shows only last_upload ("Naposledy nahrál").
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


# KiCad plot / drill file suffixes: "<project>-F_Cu.gbr", "<project>-Edge_Cuts.gbr", "<project>-PTH.drl" …
_KICAD_SUFFIX_RE = re.compile(
    r"[-_.](?:(?:F|B|In\d+)[._](?:Cu|Mask|SilkS|Silkscreen|Paste|Fab|CrtYd|Courtyard|Adhes|Adhesive)"
    r"|Edge[._]Cuts|Dwgs[._]User|Cmts[._]User|Eco\d[._]User|User[._]\w+|Margin"
    r"|N?PTH(?:[-_]drl)?|drl|drill|job)$", re.I)


def suggest_job_name(filename) -> str:
    """Job name suggested from an uploaded file name: the KiCad project name for plot / drill files
    ("deska-F_Cu.gbr" -> "deska"), else the file stem. "" if nothing usable is left."""
    stem = os.path.splitext(os.path.basename(str(filename or "")))[0]
    for _ in range(3):
        new = _KICAD_SUFFIX_RE.sub("", stem)
        if new == stem:
            break
        stem = new
    try:
        return sanitize_job_name(stem.strip(" ._-"))
    except ActionError:
        return ""


# Small transliteration table for scripts that NFKD cannot turn into ASCII (Cyrillic, Greek, a few
# Latin letters without a decomposition). Diacritics (č, ř, ů …) are stripped by NFKD.
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "ґ": "g", "д": "d", "е": "e", "ё": "e", "є": "ye", "ж": "zh",
    "з": "z", "и": "i", "і": "i", "ї": "yi", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh",
    "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "α": "a", "β": "b", "γ": "g", "δ": "d", "ε": "e", "ζ": "z", "η": "i", "θ": "th", "ι": "i", "κ": "k",
    "λ": "l", "μ": "m", "ν": "n", "ξ": "x", "ο": "o", "π": "p", "ρ": "r", "σ": "s", "ς": "s", "τ": "t",
    "υ": "y", "φ": "f", "χ": "ch", "ψ": "ps", "ω": "o",
    "ß": "ss", "æ": "ae", "ø": "o", "đ": "d", "ł": "l", "þ": "th", "ð": "d", "œ": "oe",
}


def transliterate(text: str) -> str:
    """Best-effort ASCII form of `text`: strip diacritics, transliterate Cyrillic/Greek, drop the rest."""
    import unicodedata

    out = []
    for ch in unicodedata.normalize("NFKD", text or ""):
        if ord(ch) < 128:
            out.append(ch)
            continue
        low = ch.lower()
        if low in _TRANSLIT:
            t = _TRANSLIT[low]
            out.append(t.capitalize() if ch != low and t else t)
        # combining marks and everything else are dropped
    return "".join(out)


def sd_stem(job_name: str, fallback: str = "job") -> str:
    """ASCII stem for the SD card file name derived from the job name (`fallback` if nothing is left)."""
    stem = _SAFE_NAME_RE.sub("_", transliterate(job_name)).strip("._-")
    if not stem:
        stem = _SAFE_NAME_RE.sub("_", fallback or "job").strip("._-") or "job"
    return stem[:40]


def sd_upload_name(job_name: str, now: datetime | None = None, taken=(), fallback: str = "job") -> str:
    """`<sanitized-job-name>_<YYYYMMDD-HHMMSS>.nc`, with `-2`, `-3` … if that name is already taken.

    A fresh time-stamped name per upload means an existing file on the SD card is never
    silently overwritten (the Controller's uploadLocalFile does not ask when called directly).
    `taken` must contain the names used by ALL jobs (JobStore keeps a global index).
    """
    now = now or datetime.now()
    base = "%s_%s" % (sd_stem(job_name, fallback), now.strftime("%Y%m%d-%H%M%S"))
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


def _percent(snap: dict):
    """Progress percent of the snapshot (None if the adapter does not report it)."""
    prog = snap.get("progress")
    if not isinstance(prog, dict):
        return None
    p = prog.get("percent")
    if isinstance(p, bool) or not isinstance(p, (int, float)):
        return None
    return float(p)


def _same_file(a: str, b: str) -> bool:
    return os.path.basename(a or "") == os.path.basename(b or "")


class EventDetector:
    """Derives user-facing events from consecutive snapshots and serial lines.

    Events are dicts {type, ts, ...}. Types (payload):
      connected {}, disconnected {}, alarm {message}, alarm_cleared {},
      tool_change {tool, name, current_tool}, tool_change_done {tool}, tool_change_cancelled {tool},
      job_started {file}, job_resumed {file, reason: "reconnect"|"already_playing"},
      job_finished {file, source: "status"|"firmware", line?},
      job_aborted {file, source: "firmware"|"stopped"|"status"|"not_started", line?},
      job_connection_lost {file}, job_ended_unknown {file, source: "reconnect"}

    Job start: the firmware line "Playing <file>" (always a real start) or the `playing` flag rising.
    If the flag rises in the very first connected snapshot (web/Controller restarted or reconnected
    while the machine was already running a job) it is `job_resumed`, not a new start.

    Job end:
      * "Aborted playing or paused file." / "Aborted by halt" -> job_aborted (source firmware), at once;
      * "Done printing file" (only M-code playback; `play` never sends it) -> job_finished (firmware);
      * otherwise the `playing` flag (Controller: is_playing, 4th value of the status P field) dropping:
          - Alarm seen during the job -> job_aborted (source status) after `end_grace`,
          - progress known and < 99 % -> job_aborted (source "stopped") after `end_grace` (Stop in the
            Controller; its "Aborted …" line may arrive up to ~2.5 s after the drop),
          - else job_finished (source status) only after `finish_wait`, so a late "Aborted …" line can
            still turn it into job_aborted (one job never gets both).
      * a "Playing <other file>" line (or a rise of `playing` with another file) while the previous job's
        end is pending finalizes the previous job first (back-to-back jobs);
      * a "Playing" line not followed by the `playing` flag within `start_timeout` -> job_aborted
        (source "not_started").
    Disconnect while a job is active: job_connection_lost (the machine keeps cutting), the job stays
    tracked and `playing` is ignored while disconnected. After reconnect: playing -> job_resumed
    (reason reconnect); not playing within `reconnect_grace` -> job_ended_unknown.

    Deliberately NOT used as end signals (seen on firmware 2.3.1c in the simulator):
      * state "Idle" while playing (G04 dwells / spindle spin-down mid-job),
      * progress 100 % (reached seconds before the real end, e.g. during the final G28),
      * halt_reason (never reset after unlock), target_tool outside state "Tool" (stays = tool).
    """

    FINISHED_PERCENT = 99.0

    def __init__(self, end_grace: float = 2.0, clock: Callable[[], float] = time.time, finish_wait: float = 4.0,
                 start_timeout: float = 15.0, reconnect_grace: float = 3.0):
        self.prev: dict | None = None
        self.end_grace = end_grace
        self.finish_wait = max(finish_wait, end_grace)
        self.start_timeout = start_timeout
        self.reconnect_grace = reconnect_grace
        self.clock = clock
        self._job_active = False
        self._end_reported = True
        self._pending_end: float | None = None
        self._saw_alarm_in_job = False
        self._file = ""
        self._abort_line_seen = False  # an "Aborted …" line arrived during the current Tool wait
        self._flag_seen = False  # `playing` was seen for the current job
        self._started_at = 0.0
        self._max_pct: float | None = None
        self._conn_lost = False  # job tracked through a disconnect
        self._connected_at = 0.0
        self._idle_seen = False  # a connected, not-playing snapshot since the last (re)connect
        self._was_playing = False
        self._alarm_active = False

    def _ev(self, type_: str, **kw) -> dict:
        d = {"type": type_, "ts": self.clock()}
        d.update(kw)
        return d

    @property
    def job_active(self) -> bool:
        return self._job_active and not self._end_reported

    def _start_job(self, file: str, kind: str = "job_started", **extra) -> list[dict]:
        self._job_active = True
        self._end_reported = False
        self._pending_end = None
        self._saw_alarm_in_job = False
        self._conn_lost = False
        self._file = file
        self._flag_seen = kind != "job_started"
        self._started_at = self.clock()
        self._max_pct = None
        return [self._ev(kind, file=file, **extra)]

    def _end_job(self, type_: str, source: str, line: str = "") -> list[dict]:
        if self._end_reported:
            return []
        self._end_reported = True
        self._job_active = False
        self._pending_end = None
        self._conn_lost = False
        kw = {"file": self._file, "source": source}
        if line:
            kw["line"] = line
        return [self._ev(type_, **kw)]

    def _status_end_kind(self, state: str | None) -> tuple[str, str]:
        if self._saw_alarm_in_job or state == "Alarm":
            return "job_aborted", "status"
        if self._max_pct is not None and self._max_pct < self.FINISHED_PERCENT:
            return "job_aborted", "stopped"
        return "job_finished", "status"

    def _finalize_now(self, state: str | None = None) -> list[dict]:
        """End the current job immediately by the status rules (back-to-back start, disconnect)."""
        kind, source = self._status_end_kind(state)
        return self._end_job(kind, source)

    # ---------------------------------------------------------------- serial lines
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
            out: list[dict] = []
            if self.job_active:
                recent = self.clock() - self._started_at < 2.0
                if self._pending_end is None and (_same_file(name, self._file) or not self._file or recent):
                    # the same job (the flag rose just before the line) - only fill in the name
                    if not self._file or recent:
                        self._file = name
                    return []
                if self._conn_lost:
                    out += self._end_job("job_ended_unknown", "reconnect")
                else:
                    out += self._finalize_now()  # previous job ended between two status samples
            return out + self._start_job(name)
        return []

    # ---------------------------------------------------------------- snapshots
    def feed(self, cur: dict) -> list[dict]:
        events: list[dict] = []
        first = self.prev is None
        prev = self.prev or {}
        self.prev = cur
        now = self.clock()

        was_conn, is_conn = bool(prev.get("connected")), bool(cur.get("connected"))
        if not first and was_conn != is_conn:
            events.append(self._ev("connected" if is_conn else "disconnected"))
        if is_conn and not was_conn:
            self._connected_at = now
            self._idle_seen = False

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
                self._alarm_active = True
                events.append(self._ev("alarm", message=cur.get("alarm_message") or ""))
        if self._alarm_active and is_conn and cs not in ("Alarm", "N/A", None, ""):
            self._alarm_active = False
            events.append(self._ev("alarm_cleared"))

        # ---- job tracking ----
        if not is_conn:
            # the adapter reports playing=false while disconnected; the machine may still be cutting
            if self.job_active:
                if self._pending_end is not None:
                    events += self._finalize_now(ps)  # it had already stopped before the link dropped
                elif not self._conn_lost:
                    self._conn_lost = True
                    events.append(self._ev("job_connection_lost", file=self._file))
            self._was_playing = False
            return events

        playing = bool(cur.get("playing"))
        pct = _percent(cur)
        if self.job_active and not self._file and cur.get("file"):
            # a restarted Controller has no selected file at first (job_resumed with file "");
            # take it from the snapshot once it appears so the end event names the job
            self._file = str(cur.get("file"))
        if self._conn_lost:  # reconnected while a job was tracked
            if playing:
                self._conn_lost = False
                self._flag_seen = True
                self._was_playing = True
                self._idle_seen = True
                if pct is not None:
                    self._max_pct = max(self._max_pct or 0.0, pct)
                events.append(self._ev("job_resumed", file=self._file or (cur.get("file") or ""), reason="reconnect"))
            elif now - self._connected_at >= self.reconnect_grace:
                events += self._end_job("job_ended_unknown", "reconnect")
            return events

        if playing:
            if self.job_active and pct is not None:
                self._max_pct = max(self._max_pct or 0.0, pct)
            if not self._was_playing:  # rising edge
                cfile = cur.get("file") or ""
                if self.job_active and self._pending_end is not None:
                    if cfile and self._file and not _same_file(cfile, self._file):
                        events += self._finalize_now(cs)
                        events += self._start_job(cfile)
                        self._flag_seen = True
                    else:
                        self._pending_end = None  # flag flickered - the same job goes on
                elif not self.job_active:
                    if self._idle_seen:
                        events += self._start_job(cfile)
                    else:  # already playing in the first connected snapshot: restart / reconnect
                        events += self._start_job(cfile, "job_resumed", reason="already_playing")
                    self._flag_seen = True
                if self.job_active and pct is not None:
                    self._max_pct = max(self._max_pct or 0.0, pct)
            self._flag_seen = self._flag_seen or self.job_active
            self._pending_end = None
        else:
            self._idle_seen = True
            if self._was_playing and self.job_active:
                self._pending_end = now
        self._was_playing = playing

        if self.job_active:
            if self._pending_end is not None:
                dt = now - self._pending_end
                kind, source = self._status_end_kind(cs)
                if dt >= (self.finish_wait if kind == "job_finished" else self.end_grace):
                    events += self._end_job(kind, source)
            elif not self._flag_seen and now - self._started_at >= self.start_timeout:
                events += self._end_job("job_aborted", "not_started")
        return events


def operator_of(machine_file, last_upload: dict | None, active: bool) -> dict | None:
    """{"name", "email", "job_id", "job_name", "file"} while a job is active (`active`: running, paused,
    tool change) and the machine's current file is the one last uploaded from the web by a known user,
    else None (compares base names). A merely selected file after the job ended is not an operator."""
    if not active or not last_upload or not last_upload.get("name") or not last_upload.get("file"):
        return None
    cur = os.path.basename(str(machine_file or "").replace("\\", "/"))
    if not cur or cur != os.path.basename(str(last_upload["file"])):
        return None
    return {k: last_upload.get(k) for k in ("name", "email", "job_id", "job_name", "file")}


# --------------------------------------------------------------------------
# Hub: latest snapshot + recent events + async subscribers (SSE) + listeners
# --------------------------------------------------------------------------


class Hub:
    """Thread-safe store. publish()/publish_line()/publish_event() may be called from any
    thread (normally the Kivy main thread); SSE subscribers live on the web asyncio loop.
    Listeners (plain callables) are called synchronously in the producer thread for every event.
    Delivery (listeners, SSE subscribers, state listeners) goes through one FIFO outbox filled under
    the lock in id order: a publish from a listener (reentrant) or from another thread while a
    delivery is running only enqueues, and the running drainer delivers it after the earlier items.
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
        self._state_listeners: list[Callable[[dict], None]] = []
        # machine run history (history.HistoryStore) – set by the launcher / fake server, read by
        # history.setup_routes(); None = in-memory history only (tests)
        self.history = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.detector = detector or EventDetector()
        self._snap["boot"] = self.boot
        self._tool_wait_since: float | None = None
        self._alarm_since: float | None = None
        self._prev_state: str | None = None
        self._last_upload: dict | None = None
        self._closed = False
        self._outbox: collections.deque = collections.deque()  # ("state" | "event" | "state_fns", payload)
        self._out_lock = threading.Lock()  # guards _outbox + _draining (taken inside _lock, never around it)
        self._draining = False

    # --- producer side -------------------------------------------------
    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def add_listener(self, fn: Callable[[dict], None]) -> None:
        with self._subs_lock:
            self._listeners.append(fn)

    def remove_listener(self, fn: Callable[[dict], None]) -> None:
        with self._subs_lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    def add_state_listener(self, fn: Callable[[dict], None]) -> None:
        """`fn(snap)` is called (producer thread) after every published snapshot, after the events of
        that snapshot went to the event listeners. Must be fast and must not raise."""
        with self._subs_lock:
            self._state_listeners.append(fn)

    def remove_state_listener(self, fn: Callable[[dict], None]) -> None:
        with self._subs_lock:
            if fn in self._state_listeners:
                self._state_listeners.remove(fn)

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._snap)

    def recent_events(self) -> list[dict]:
        with self._lock:
            return list(self._events)

    def _decorate(self, snap: dict) -> dict:
        """Lock held. Copy of the adapter snapshot plus the hub's own fields:
        `boot` (server boot id, same as in event ids), `tool_wait_since` / `alarm_since` (epoch seconds
        when the state entered Tool / Alarm, else None)."""
        snap = dict(snap)
        state = snap.get("state")
        now = self._clock()
        if state != self._prev_state:
            self._tool_wait_since = now if state == "Tool" else None
            self._alarm_since = now if state == "Alarm" else None
            self._prev_state = state
        snap["boot"] = self.boot
        snap["tool_wait_since"] = self._tool_wait_since
        snap["alarm_since"] = self._alarm_since
        lu = self._last_upload
        snap["last_upload"] = dict(lu) if lu else None
        active = bool(snap.get("playing")) or self.detector.job_active
        snap["operator"] = operator_of(snap.get("file"), lu, active)
        return snap

    def set_last_upload(self, rec: dict | None) -> None:
        """Record of the last SD upload sent from the web (JobStore.mark_uploaded / last_upload);
        republishes the current state so the page sees the new operator at once."""
        with self._lock:
            self._last_upload = dict(rec) if rec else None
            snap = self._decorate(self._snap)
            self._snap = snap
            self._enqueue("state", snap)
        self._drain()

    def publish(self, snap: dict) -> list[dict]:
        with self._lock:
            events = self.detector.feed(snap)
            snap = self._decorate(snap)
            self._snap = snap
            self._enqueue("state", snap)
            stamped = self._stamp(events)
            self._enqueue("state_fns", snap)
            self._sample_state(self._snap)
        self._drain()
        return stamped

    def publish_line(self, line: str, kind: int | None = None) -> list[dict]:
        with self._lock:
            text = str(line).rstrip("\r\n")
            if len(text) > self.SERIAL_LINE_MAX:
                text = text[: self.SERIAL_LINE_MAX] + "…"
            self._serial_hist.append((self._clock(), kind, text))
            stamped = self._stamp(self.detector.feed_line(line))
        self._drain()
        return stamped

    def publish_event(self, type_: str, **kw) -> dict:
        ev = {"type": type_, "ts": self._clock()}
        ev.update(kw)
        with self._lock:
            (ev,) = self._stamp([ev])
        self._drain()
        return ev

    def _stamp(self, events: list[dict]) -> list[dict]:
        for e in events:
            self._seq += 1
            e["id"] = self._seq
            e["boot"] = self.boot
            self._events.append(e)
            self._event_hist.append(e)
            self._enqueue("event", e)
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

    # --- ordered delivery ----------------------------------------------------
    def _enqueue(self, kind: str, payload: dict) -> None:
        """Lock held (so the outbox order is the id order)."""
        with self._out_lock:
            self._outbox.append((kind, payload))

    def _drain(self) -> None:
        """Deliver the outbox in FIFO order. Only one drainer at a time: a reentrant call (listener
        publishing) or a concurrent producer returns at once and the active drainer delivers its items.
        Check-empty and clearing the flag are atomic under _out_lock (no lost wakeup)."""
        with self._out_lock:
            if self._draining:
                return
            self._draining = True
        try:
            while True:
                with self._out_lock:
                    if not self._outbox:
                        self._draining = False
                        return
                    kind, payload = self._outbox.popleft()
                try:
                    if kind == "event":
                        self._emit(payload)
                    elif kind == "state":
                        self._broadcast({"kind": "state", "data": payload})
                    else:
                        self._call_state_listeners(payload)
                except Exception:  # noqa: BLE001 - one bad item must not stop the delivery
                    log.exception("hub delivery failed")
        except BaseException:
            with self._out_lock:
                self._draining = False
            raise

    def _call_state_listeners(self, snap: dict) -> None:
        with self._subs_lock:
            state_listeners = list(self._state_listeners)
        for fn in state_listeners:
            try:
                fn(snap)
            except Exception:  # noqa: BLE001 - a listener must never break the producer
                log.exception("state listener failed")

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

    def close_subscribers(self) -> None:
        """Shutdown: tell every SSE stream to finish (call on the web loop)."""
        with self._subs_lock:
            subs = list(self._subs)
        for q in subs:
            _put_drop_oldest(q, {"kind": "close", "data": {}})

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
