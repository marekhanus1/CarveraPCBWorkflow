"""Uplink agent: lets a relay forward browser traffic to this hub over an OUTBOUND WebSocket.

The laptop opens the WebSocket (`CARVERA_WEB_UPLINK_URL`, token from `CARVERA_WEB_UPLINK_TOKEN_FILE`);
nothing listens for the relay here. The relay sends `http_request` messages, the agent replays each of
them as an ordinary HTTP request to the hub on loopback (Host/Origin = the hub's own address), so every
relayed request goes through `security.security_middleware` exactly like a local browser request
(Host, Origin, X-CSRF-Token, Content-Type). The relay identity comes along as `X-CW-Relay: <relay_secret>`
(per-process random secret shared in memory with the middleware) and `X-CW-Relay-User`.

The agent adds NO capability: it only reaches existing endpoints, and only paths allowed by
`relay_path_allowed()` (checked here again, the relay checks the same). The only machine action stays
POST /api/jobs/{id}/send (hub -> core.check_upload_guard -> adapter.upload_to_sd); once its request body
has fully arrived, it is never aborted (cancel / uplink loss only drop the response).

Protocol 1:
  text frames  = JSON control messages with a string `type`
  binary frames = bodies `[u8 kind][u32 BE stream id][payload <= 1 MiB]`, kind 1 = request body (relay ->
                  laptop), kind 2 = response body (laptop -> relay)
  flow control  = the receiver sends {type: ack, id, bytes} (incremental, payload bytes without the 5 B
                  header) after consuming them; at most 4 MiB un-acked per stream and 8 MiB per connection.
The local SSE stream /api/events is subscribed once and re-sent as `sse_event` (+ `sse_reset` whenever the
local subscription (re)starts).

Runs in the hub's asyncio loop (the carvera-web thread). The token is never logged nor reported.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import struct
import time
import urllib.parse
import uuid
from dataclasses import dataclass

import aiohttp
from yarl import URL

log = logging.getLogger("carvera_web.uplink")

PROTOCOL = 1
KIND_REQ_BODY = 1
KIND_RES_BODY = 2
FRAME_HEADER = struct.Struct(">BI")
MAX_FRAME_PAYLOAD = 1 << 20          # 1 MiB per binary frame
MAX_CONTROL_BYTES = 64 << 10         # JSON control messages
MAX_SSE_EVENT_BYTES = 1 << 20        # whole sse_event message; larger than a control message (relay: 1 MiB + 5 B + 1 KiB)
MAX_WS_MESSAGE = MAX_FRAME_PAYLOAD + FRAME_HEADER.size + (64 << 10)
STREAM_WINDOW = 4 << 20              # un-acked bytes per stream
CONN_WINDOW = 8 << 20                # un-acked bytes per connection
PING_INTERVAL = 20.0
WATCHDOG = 60.0
BACKOFF_MIN = 1.0
BACKOFF_MAX = 60.0
STABLE_AFTER = 60.0                  # a connection this old resets the backoff
PROTOCOL_RETRY = 600.0               # after close 4400 (unsupported protocol): at most once per 10 min
CONNECT_TIMEOUT = 20.0
WELCOME_TIMEOUT = 15.0
SSE_BACKOFF_MAX = 30.0
MAX_STREAMS = 32                     # the relay allows 16; this is only a safety net
RELAY_MAX_BODY_DEFAULT = 95 << 20

PHASES = ("read", "full")
RELAY_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})
READ_METHODS = frozenset({"GET", "HEAD"})
# browser -> hub (lowercase); content-length is recomputed from the http_request `length`
REQUEST_HEADERS = frozenset({"content-type", "accept", "x-csrf-token", "x-cw-user", "user-agent",
                             "last-event-id", "range", "if-none-match"})
# hub -> browser (lowercase)
RESPONSE_HEADERS = frozenset({"content-type", "content-length", "content-disposition", "cache-control", "etag",
                              "last-modified", "content-security-policy", "x-content-type-options",
                              "x-frame-options", "referrer-policy", "x-request-id"})
_SEND_RE = re.compile(r"^/api/jobs/[^/]+/send/?$")
_TRUE = ("1", "true", "yes", "on")


# ------------------------------------------------------------------ path policy
def normalize_phase(value) -> str:
    """'read' | 'full' (default 'full'); anything unknown -> 'read' (the strictest)."""
    v = str(value or "").strip().lower() or "full"
    if v not in PHASES:
        log.warning("unknown relay phase %r – using 'read' (GET/HEAD only)", value)
        return "read"
    return v


def _decoded_path(path) -> str | None:
    """Percent-decoded path, or None when it is not a plain absolute path (query, fragment, dot segments,
    backslashes, control characters, empty segments)."""
    if not isinstance(path, str) or not path.startswith("/") or len(path) > 4096:
        return None
    if any(c in path for c in "?#\\") or any(ord(c) < 0x21 or ord(c) == 0x7F for c in path):
        return None
    if "%2f" in path.lower() or "%5c" in path.lower():  # encoded / or \ (same rule as the relay)
        return None
    dec = urllib.parse.unquote(path)
    if "\\" in dec or "//" in dec or any(ord(c) < 0x20 or ord(c) == 0x7F for c in dec):
        return None
    if any(seg in (".", "..") for seg in dec.split("/")[1:]):
        return None
    return dec


def relay_path_allowed(method, path, phase: str = "full") -> bool:
    """Path policy of the relay (same rule on both sides, the stricter phase wins):
    GET/HEAD `/`, `/static/*`, `/favicon.ico`; any method on `/api/*` except `/api/fake[/*]`.
    Phase 'read' = GET/HEAD only. Everything else -> 404 not_relayed."""
    m = str(method or "").upper()
    if m not in RELAY_METHODS:
        return False
    if phase != "full" and m not in READ_METHODS:  # unknown phase = read
        return False
    dec = _decoded_path(path)
    if dec is None:
        return False
    low = dec.lower()
    if low == "/api/fake" or low.startswith("/api/fake/"):
        return False
    if dec.startswith("/api/"):
        return True
    return m in READ_METHODS and (dec == "/" or dec == "/favicon.ico" or dec.startswith("/static/"))


def never_abort(method, path) -> bool:
    """POST /api/jobs/{id}/send: once its body has arrived it always finishes locally."""
    dec = _decoded_path(path)
    return str(method or "").upper() == "POST" and dec is not None and bool(_SEND_RE.match(dec))


# ------------------------------------------------------------------ config
def env_bool(name: str, default: bool = False, env=None) -> bool:
    v = (env if env is not None else os.environ).get(name)
    if v is None or not v.strip():
        return default
    return v.strip().lower() in _TRUE


@dataclass
class UplinkConfig:
    enabled: bool = False
    url: str = ""
    token_file: str = ""
    phase: str = "full"

    @classmethod
    def from_env(cls, env=None) -> "UplinkConfig":
        e = env if env is not None else os.environ
        return cls(enabled=env_bool("CARVERA_WEB_UPLINK", env=e), url=(e.get("CARVERA_WEB_UPLINK_URL") or "").strip(),
                   token_file=(e.get("CARVERA_WEB_UPLINK_TOKEN_FILE") or "").strip(),
                   phase=e.get("CARVERA_WEB_RELAY_PHASE") or "full")


def loopback_host(bind_host: str) -> str:
    """Address the agent calls the hub on: the bind host (e.g. a LAN IP – its Host is in the allowlist),
    127.0.0.1 for the IPv4 wildcard / '' / 'localhost', [::1] for the IPv6 wildcard (asyncio binds '::'
    IPv6-only, so 127.0.0.1 would not reach it)."""
    h = (bind_host or "").strip()
    if h in ("", "0.0.0.0", "localhost"):
        return "127.0.0.1"
    if h in ("::", "[::]"):
        return "[::1]"
    h = h.strip("[]")
    return "[%s]" % h if ":" in h else h


def _url_host(url: str) -> str | None:
    try:
        u = URL(url)
    except (ValueError, TypeError):
        return None
    if not u.host:
        return None
    host = "[%s]" % u.host if ":" in u.host else u.host
    return "%s:%d" % (host, u.port) if u.explicit_port else host


def _safe_url(url: str) -> str:
    """URL for the log: scheme://host[:port]/path, no user info or query."""
    try:
        u = URL(url)
        return "%s://%s%s" % (u.scheme, _url_host(url) or "?", u.path)
    except (ValueError, TypeError):
        return "?"


def _clip(v, n: int = 200) -> str:
    return str(v)[:n] if v is not None else ""


class _Stream:
    __slots__ = ("id", "method", "path", "query", "headers", "user", "rid", "has_body", "length", "queue",
                 "buffered", "received", "req_ended", "never_abort", "detached", "unacked", "task", "status",
                 "sent", "head_sent", "t0")

    def __init__(self, sid: int, msg: dict):
        self.id = sid
        self.method = str(msg.get("method") or "GET").upper()
        self.path = msg.get("path") if isinstance(msg.get("path"), str) else ""
        self.query = msg.get("query")
        self.headers = msg.get("headers") if isinstance(msg.get("headers"), dict) else {}
        user = msg.get("user")
        self.user = user if isinstance(user, dict) and (user.get("email") or user.get("name")) else None
        rid = msg.get("request_id")
        self.rid = re.sub(r"[^A-Za-z0-9._:-]", "", str(rid))[:64] if rid else ""
        self.rid = self.rid or uuid.uuid4().hex[:12]
        self.has_body = msg.get("body") == "stream"
        length = msg.get("length")
        self.length = length if isinstance(length, int) and not isinstance(length, bool) and length >= 0 else None
        self.queue: asyncio.Queue = asyncio.Queue()
        self.buffered = 0
        self.received = 0
        self.req_ended = not self.has_body  # `end {dir: req}` arrived (or there is no body)
        self.never_abort = never_abort(self.method, self.path)
        self.detached = False  # response is dropped (send cancelled / uplink lost), the request goes on
        self.unacked = 0
        self.task: asyncio.Task | None = None
        self.status = None
        self.sent = 0
        self.head_sent = False
        self.t0 = time.monotonic()


class _Conn:
    def __init__(self, ws):
        self.ws = ws
        self.streams: dict[int, _Stream] = {}
        self.unacked = 0
        self.cond = asyncio.Condition()
        self.send_lock = asyncio.Lock()
        self.closed = False
        self.last_rx = time.monotonic()
        self.ping_seq = 0
        self.ping_sent = 0.0
        self.connected_at = time.monotonic()
        self.close_reason = ""


class _BodyError(Exception):
    pass


class UplinkAgent:
    """Outbound WebSocket uplink to the relay. `start()` / `stop()` on the hub's loop; `status()` from anywhere."""

    def __init__(self, config: UplinkConfig, *, hub_host: str, hub_port: int, relay_secret: str | None,
                 hub=None, max_body: int | None = None):
        self.config = config
        self.phase = normalize_phase(config.phase)
        self.hub = hub
        self.relay_secret = relay_secret or ""
        self.max_body = max_body or RELAY_MAX_BODY_DEFAULT
        self.hub_hostport = "%s:%d" % (loopback_host(hub_host), int(hub_port))
        self.base = "http://" + self.hub_hostport
        self.origin = self.base
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()
        self._conn: _Conn | None = None
        self._relay: aiohttp.ClientSession | None = None
        self._local: aiohttp.ClientSession | None = None
        self._stopping = False
        self._wake = None  # asyncio.Event, interrupts the reconnect sleep on stop
        self._git: dict | None = None
        self._warned_perm = False
        self._last_logged_error: str | None = None
        # status
        self.connected = False
        self.since: float | None = None
        self.pod = None
        self.last_error: str | None = None
        self.reconnects = 0
        self.rtt_ms: float | None = None
        self.stats = {"max_buffered": 0, "requests": 0}  # diagnostics (tests)

    # -------------------------------------------------------------- public API
    def status(self) -> dict:
        return {"enabled": bool(self.config.enabled), "connected": self.connected,
                "url_host": _url_host(self.config.url) if self.config.url else None, "since": self.since,
                "pod": self.pod, "last_error": self.last_error, "reconnects": self.reconnects,
                "rtt_ms": round(self.rtt_ms, 1) if self.rtt_ms is not None else None}

    def install(self, app, key=None) -> None:
        """Before the app starts: store the agent under `key` (server.UPLINK_KEY) and stop it on shutdown."""
        if key is not None:
            app[key] = self
        app.on_shutdown.append(self._on_shutdown)

    async def _on_shutdown(self, _app) -> None:
        await self.stop()

    async def start(self) -> None:
        if self._main is not None or not self.config.enabled:
            return
        self._loop = asyncio.get_running_loop()
        self._stopping = False
        self._wake = asyncio.Event()
        self._relay = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
        # loopback to the hub: no cookies, no env proxy, no connection limit beyond the relay's 16 streams
        self._local = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(), trust_env=False,
                                            connector=aiohttp.TCPConnector(limit=0, force_close=False),
                                            auto_decompress=False)
        self._main = asyncio.create_task(self._run(), name="uplink")
        log.info("uplink enabled: %s, phase %s, hub %s", _safe_url(self.config.url) if self.config.url else "(no URL)",
                 self.phase, self.base)

    def start_threadsafe(self, loop: asyncio.AbstractEventLoop, timeout: float = 5.0) -> None:
        asyncio.run_coroutine_threadsafe(self.start(), loop).result(timeout)

    async def stop(self) -> None:
        if self._main is None or self._stopping:
            return
        self._stopping = True
        if self._wake is not None:
            self._wake.set()
        conn = self._conn
        if conn is not None:
            conn.closed = True
            conn.close_reason = conn.close_reason or "hub stopping"
            try:
                await asyncio.wait_for(conn.ws.close(code=1001, message=b"hub stopping"), 2.0)
            except (asyncio.TimeoutError, aiohttp.ClientError, OSError, RuntimeError):
                pass
        self._main.cancel()
        tasks = [self._main, *self._tasks]
        for t in self._tasks:
            t.cancel()
        await asyncio.wait(tasks, timeout=3.0)
        for s in (self._relay, self._local):
            if s is not None:
                await s.close()
        self.connected = False
        log.info("uplink stopped")

    def stop_threadsafe(self, loop: asyncio.AbstractEventLoop, timeout: float = 5.0) -> None:
        if loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self.stop(), loop).result(timeout)
            except Exception:  # noqa: BLE001 - shutdown path, never raise
                log.exception("uplink stop failed")

    # -------------------------------------------------------------- reconnect loop
    def _read_token(self) -> str | None:
        path = self.config.token_file
        if not path:
            self.last_error = "no_token_file"
            return None
        try:
            st = os.stat(path)
            if st.st_mode & 0o077 and not self._warned_perm:
                self._warned_perm = True
                log.warning("uplink token file %s is readable by group/others – chmod 600 it", path)
            with open(path, encoding="utf-8") as f:
                token = f.read().strip()
        except OSError as e:
            self.last_error = "token_file: %s" % (e.strerror or type(e).__name__)
            return None
        if not token:
            self.last_error = "token_empty"
            return None
        return token

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._wake.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    @staticmethod
    def backoff(attempt: int) -> float:
        base = min(BACKOFF_MAX, BACKOFF_MIN * (2 ** min(attempt, 10)))
        return min(BACKOFF_MAX, base * random.uniform(0.75, 1.25))

    async def _run(self) -> None:
        url = self.config.url
        try:
            u = URL(url)
            valid = u.scheme in ("ws", "wss") and bool(u.host)
        except (ValueError, TypeError):
            valid = False
        if not url or not valid:
            self.last_error = "bad_url" if url else "no_url"
            log.error("uplink NOT started: CARVERA_WEB_UPLINK_URL is %s (expected ws:// or wss://)",
                      "invalid" if url else "empty")
            return
        if u.scheme == "ws" and not _is_loopback_name(u.host):
            log.warning("uplink URL %s is not encrypted (ws://) – the token travels in clear text; use wss://",
                        _safe_url(url))
        if not self.relay_secret:
            log.warning("uplink: no relay secret configured – the hub will not recognise relayed requests")
        try:
            from .bugreport import git_info

            gi = await asyncio.get_running_loop().run_in_executor(None, git_info)
            self._git = {"git": gi.get("commit"), "dirty": gi.get("dirty")}
        except Exception:  # noqa: BLE001
            self._git = {"git": None, "dirty": None}
        attempt = 0
        first = True
        while not self._stopping:
            token = self._read_token()
            code = None
            stable = False
            if token is None:
                log.warning("uplink: no token (%s), retrying in %.0f s", self.last_error, BACKOFF_MAX)
                await self._sleep(BACKOFF_MAX)
                continue
            if not first:
                self.reconnects += 1
            first = False
            try:
                code, stable = await self._connect_once(url, token)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - never let the loop die
                self.last_error = "internal: %s" % type(e).__name__
                log.exception("uplink connection failed unexpectedly")
            token = None
            if self._stopping:
                break
            if stable:
                attempt = 0
            if code == 4400:
                delay = PROTOCOL_RETRY
                log.error("uplink: relay does not support protocol %d (close 4400) – next try in %.0f min",
                          PROTOCOL, delay / 60)
            else:
                delay = self.backoff(attempt)
                attempt += 1
            log.debug("uplink reconnect in %.1f s", delay)
            await self._sleep(delay)

    async def _connect_once(self, url: str, token: str):
        """One connection: handshake, hello/welcome, serve until it closes. -> (close code, was stable)."""
        headers = {"x-uplink-token": token, "x-uplink-protocol": str(PROTOCOL)}
        try:
            ws = await asyncio.wait_for(self._relay.ws_connect(
                url, headers=headers, autoping=True, heartbeat=None, compress=0, max_msg_size=MAX_WS_MESSAGE,
                timeout=aiohttp.ClientWSTimeout(ws_receive=None, ws_close=5.0)), CONNECT_TIMEOUT)
        except aiohttp.WSServerHandshakeError as e:
            self.last_error = "token_rejected" if e.status in (401, 403) else "handshake_%s" % e.status
            self._log_connect_error()
            return None, False
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
            self.last_error = "connect: %s" % (type(e).__name__ if isinstance(e, asyncio.TimeoutError)
                                               else _clip(e, 160) or type(e).__name__)
            self._log_connect_error()
            return None, False
        conn = _Conn(ws)
        self._conn = conn
        helpers: list[asyncio.Task] = []
        stable = False
        try:
            hello = {"type": "hello", "protocol": PROTOCOL,
                     "hub": {"git": (self._git or {}).get("git"), "dirty": (self._git or {}).get("dirty"),
                             "boot": getattr(self.hub, "boot", None)},
                     "limits": {"max_body": self.max_body}, "phase": self.phase}
            await self._send_json(conn, hello)
            welcome = await self._wait_welcome(conn)
            if welcome is None:
                return ws.close_code, False
            self.pod = welcome.get("pod")
            self.connected = True
            self.since = time.time()
            self.last_error = None
            conn.connected_at = time.monotonic()
            log.info("uplink connected pod=%s url=%s protocol=%d", _clip(self.pod, 80), _safe_url(url), PROTOCOL)
            reader = asyncio.create_task(self._reader(conn), name="uplink-reader")
            helpers = [asyncio.create_task(self._pinger(conn, reader), name="uplink-ping"),
                       asyncio.create_task(self._sse_loop(conn), name="uplink-sse")]
            await asyncio.wait({reader})
            if reader.cancelled() and not conn.close_reason:
                conn.close_reason = "cancelled"
            stable = time.monotonic() - conn.connected_at >= STABLE_AFTER
        finally:
            was_connected = self.connected
            self.connected = False
            if was_connected:
                self.since = time.time()
            await self._close_conn(conn, helpers)
            if self._conn is conn:
                self._conn = None
            code = ws.close_code if ws.close_code is not None else (1001 if self._stopping else None)
            reason = conn.close_reason or ""
            if code is not None and code not in (1000, 1001) and not self.last_error:
                self.last_error = "closed %s %s" % (code, reason)
            if was_connected:
                log.info("uplink closed code=%s reason=%s", code, _clip(reason, 120) or "-")
        return ws.close_code, stable

    def _log_connect_error(self) -> None:
        # first failure of a series at WARNING, repeats of the same error at DEBUG (no log flood while offline)
        if self._last_logged_error != self.last_error:
            self._last_logged_error = self.last_error
            log.warning("uplink connect to %s failed: %s", _safe_url(self.config.url), self.last_error)
        else:
            log.debug("uplink connect failed again: %s", self.last_error)

    async def _wait_welcome(self, conn: _Conn):
        try:
            msg = await asyncio.wait_for(conn.ws.receive(), WELCOME_TIMEOUT)
        except asyncio.TimeoutError:
            self.last_error = "no_welcome"
            conn.close_reason = "no welcome"
            log.warning("uplink: relay sent no welcome within %.0f s", WELCOME_TIMEOUT)
            return None
        if msg.type == aiohttp.WSMsgType.TEXT:
            try:
                data = json.loads(msg.data)
            except ValueError:
                data = None
            if isinstance(data, dict) and data.get("type") == "welcome":
                if data.get("protocol", PROTOCOL) != PROTOCOL:
                    self.last_error = "protocol_mismatch"
                    conn.close_reason = "protocol %s" % data.get("protocol")
                    log.error("uplink: relay speaks protocol %s, this hub %d", data.get("protocol"), PROTOCOL)
                    try:
                        await conn.ws.close(code=4400, message=b"unsupported protocol")
                    except (aiohttp.ClientError, OSError, RuntimeError):
                        pass
                    return None
                return data
            self.last_error = "no_welcome"
            conn.close_reason = "unexpected first message"
            return None
        if msg.type == aiohttp.WSMsgType.CLOSE:
            conn.close_reason = _clip(msg.extra, 120)
            if msg.data == 4400:
                self.last_error = "protocol_mismatch"
            else:
                self.last_error = "closed %s %s" % (msg.data, conn.close_reason)
            return None
        self.last_error = "no_welcome"
        return None

    async def _close_conn(self, conn: _Conn, helpers) -> None:
        conn.closed = True
        for t in helpers:
            t.cancel()
        if helpers:
            await asyncio.wait(helpers, timeout=2.0)
        # streams: a send whose body arrived goes on (response dropped); everything else is aborted
        for st in list(conn.streams.values()):
            if st.never_abort and st.req_ended:
                if not st.detached:
                    st.detached = True
                    log.warning("uplink lost during %s %s rid=%s – the send finishes locally, response dropped",
                                st.method, st.path, st.rid)
            elif st.task is not None:
                st.task.cancel()
        async with conn.cond:
            conn.cond.notify_all()
        if not conn.ws.closed:
            try:
                await asyncio.wait_for(conn.ws.close(code=1000 if self._stopping else 4000,
                                                     message=(conn.close_reason or "closing").encode()[:120]), 2.0)
            except (asyncio.TimeoutError, aiohttp.ClientError, OSError, RuntimeError):
                pass
            if not conn.ws.closed:  # dead TCP: drop the connection without the close handshake
                resp = getattr(conn.ws, "_response", None)
                if resp is not None:
                    resp.close()

    # -------------------------------------------------------------- sending
    async def _send_json(self, conn: _Conn, obj: dict) -> bool:
        if conn.closed:
            return False
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        return await self._send(conn, data)

    async def _send(self, conn: _Conn, data) -> bool:
        if conn.closed:
            return False
        try:
            async with conn.send_lock:
                if isinstance(data, str):
                    await conn.ws.send_str(data)
                else:
                    await conn.ws.send_bytes(data)
            return True
        except (ConnectionError, RuntimeError, aiohttp.ClientError, OSError) as e:
            if not conn.closed:
                conn.closed = True
                conn.close_reason = conn.close_reason or "send failed: %s" % type(e).__name__
                log.debug("uplink send failed: %r", e)
                asyncio.get_running_loop().create_task(self._force_close(conn))
            return False

    async def _force_close(self, conn: _Conn) -> None:
        try:
            await asyncio.wait_for(conn.ws.close(code=4000, message=b"send failed"), 2.0)
        except (asyncio.TimeoutError, aiohttp.ClientError, OSError, RuntimeError):
            resp = getattr(conn.ws, "_response", None)
            if resp is not None:
                resp.close()

    async def _send_stream_json(self, conn: _Conn, st: _Stream, obj: dict) -> bool:
        if st.detached or conn.closed:
            return False
        return await self._send_json(conn, obj)

    async def _send_body(self, conn: _Conn, st: _Stream, payload: bytes) -> bool:
        n = len(payload)
        async with conn.cond:
            await conn.cond.wait_for(lambda: conn.closed or st.detached or (
                (st.unacked == 0 or st.unacked + n <= STREAM_WINDOW)
                and (conn.unacked == 0 or conn.unacked + n <= CONN_WINDOW)))
            if conn.closed or st.detached:
                return False
            st.unacked += n
            conn.unacked += n
        return await self._send(conn, FRAME_HEADER.pack(KIND_RES_BODY, st.id) + payload)

    # -------------------------------------------------------------- receiving
    async def _reader(self, conn: _Conn) -> None:
        ws = conn.ws
        while True:
            msg = await ws.receive()
            conn.last_rx = time.monotonic()
            if msg.type == aiohttp.WSMsgType.TEXT:
                if len(msg.data) > MAX_CONTROL_BYTES:
                    await self._send_json(conn, {"type": "error", "error": "control message too large"})
                    continue
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    await self._send_json(conn, {"type": "error", "error": "bad json"})
                    continue
                if isinstance(data, dict) and isinstance(data.get("type"), str):
                    await self._dispatch(conn, data)
                else:
                    await self._send_json(conn, {"type": "error", "error": "message without type"})
            elif msg.type == aiohttp.WSMsgType.BINARY:
                await self._on_binary(conn, msg.data)
            elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
                if msg.type == aiohttp.WSMsgType.CLOSE:
                    conn.close_reason = conn.close_reason or _clip(msg.extra, 120)
                return
            elif msg.type == aiohttp.WSMsgType.ERROR:
                conn.close_reason = conn.close_reason or "error: %s" % _clip(ws.exception(), 120)
                return

    async def _dispatch(self, conn: _Conn, m: dict) -> None:
        t = m["type"]
        if t == "ping":
            await self._send_json(conn, {"type": "pong", "seq": m.get("seq"), "t": m.get("t")})
        elif t == "pong":
            if m.get("seq") == conn.ping_seq and conn.ping_sent:
                self.rtt_ms = (time.monotonic() - conn.ping_sent) * 1000.0
        elif t == "http_request":
            await self._on_request(conn, m)
        elif t == "end":
            st = conn.streams.get(m.get("id"))
            if st is not None and m.get("dir", "req") == "req" and not st.req_ended:
                st.req_ended = True
                st.queue.put_nowait(None)
        elif t == "ack":
            await self._on_ack(conn, m)
        elif t == "cancel":
            self._on_cancel(conn, m)
        elif t == "error":
            log.warning("uplink: relay reported error id=%s: %s", m.get("id"), _clip(m.get("error"), 200))
        elif t == "welcome":
            pass
        else:
            log.debug("uplink: unknown message type %r", _clip(t, 40))

    async def _on_ack(self, conn: _Conn, m: dict) -> None:
        st = conn.streams.get(m.get("id"))
        n = m.get("bytes")
        if st is None or not isinstance(n, int) or n <= 0:
            return
        n = min(n, st.unacked)
        async with conn.cond:
            st.unacked -= n
            conn.unacked = max(0, conn.unacked - n)
            conn.cond.notify_all()

    def _on_cancel(self, conn: _Conn, m: dict) -> None:
        st = conn.streams.get(m.get("id"))
        if st is None:
            return
        reason = _clip(m.get("reason"), 80) or "-"
        if st.never_abort and st.req_ended:
            if not st.detached:
                st.detached = True
                log.warning("uplink: cancel (%s) of %s %s rid=%s ignored – the send finishes locally",
                            reason, st.method, st.path, st.rid)
                self._notify(conn)
            return
        log.info("uplink cancel %s %s rid=%s reason=%s", st.method, st.path, st.rid, reason)
        if st.task is not None:
            st.task.cancel()

    def _notify(self, conn: _Conn) -> None:
        async def _n():
            async with conn.cond:
                conn.cond.notify_all()
        asyncio.get_running_loop().create_task(_n())

    async def _on_binary(self, conn: _Conn, data: bytes) -> None:
        if len(data) < FRAME_HEADER.size:
            await self._send_json(conn, {"type": "error", "error": "short binary frame"})
            return
        kind, sid = FRAME_HEADER.unpack_from(data)
        payload = data[FRAME_HEADER.size:]
        if kind != KIND_REQ_BODY or len(payload) > MAX_FRAME_PAYLOAD:
            await self._send_json(conn, {"type": "error", "id": sid, "error": "bad binary frame"})
            return
        st = conn.streams.get(sid)
        if st is None or st.req_ended or not st.has_body:
            # stream gone (answered / cancelled): drop, but give the relay its credit back
            if payload:
                await self._send_json(conn, {"type": "ack", "id": sid, "bytes": len(payload)})
            return
        if st.buffered + len(payload) > STREAM_WINDOW + MAX_FRAME_PAYLOAD:
            log.warning("uplink: relay overran the request window on %s %s rid=%s – cancelling", st.method,
                        st.path, st.rid)
            await self._send_json(conn, {"type": "cancel", "id": sid, "reason": "flow_control"})
            if st.task is not None:
                st.task.cancel()
            return
        if payload:
            st.buffered += len(payload)
            self.stats["max_buffered"] = max(self.stats["max_buffered"], st.buffered)
            st.queue.put_nowait(payload)

    # -------------------------------------------------------------- heartbeat
    async def _pinger(self, conn: _Conn, reader: asyncio.Task) -> None:
        next_ping = time.monotonic() + PING_INTERVAL
        while not conn.closed:
            await asyncio.sleep(min(5.0, PING_INTERVAL, WATCHDOG / 4))
            now = time.monotonic()
            if now - conn.last_rx > WATCHDOG:
                self.last_error = "watchdog"
                conn.close_reason = "watchdog: %.0f s without data" % (now - conn.last_rx)
                log.warning("uplink: no data from the relay for %.0f s – reconnecting", now - conn.last_rx)
                reader.cancel()
                return
            if now >= next_ping:
                next_ping = now + PING_INTERVAL
                conn.ping_seq += 1
                conn.ping_sent = now
                await self._send_json(conn, {"type": "ping", "seq": conn.ping_seq, "t": int(time.time() * 1000)})

    # -------------------------------------------------------------- HTTP over the uplink
    async def _on_request(self, conn: _Conn, m: dict) -> None:
        sid = m.get("id")
        if not isinstance(sid, int) or isinstance(sid, bool) or not 0 <= sid <= 0xFFFFFFFF:
            await self._send_json(conn, {"type": "error", "error": "http_request without a valid id"})
            return
        if sid in conn.streams:
            await self._send_json(conn, {"type": "error", "id": sid, "error": "duplicate stream id"})
            return
        st = _Stream(sid, m)
        conn.streams[sid] = st
        self.stats["requests"] += 1
        st.task = asyncio.create_task(self._serve(conn, st), name="uplink-req-%d" % sid)
        self._tasks.add(st.task)
        st.task.add_done_callback(self._tasks.discard)

    def _hub_headers(self, st: _Stream) -> dict:
        h = {}
        for k, v in st.headers.items():
            if isinstance(k, str) and isinstance(v, str) and k.lower() in REQUEST_HEADERS:
                h[k.lower()] = v
        h["Host"] = self.hub_hostport
        h["Origin"] = self.origin
        h["Accept-Encoding"] = "identity"
        h["X-Request-Id"] = st.rid
        if self.relay_secret:
            h["X-CW-Relay"] = self.relay_secret
            if st.user:
                user = {"email": _clip(st.user.get("email"), 254) or None, "name": _clip(st.user.get("name"), 200) or None}
                h["X-CW-Relay-User"] = urllib.parse.quote(json.dumps(user, ensure_ascii=False), safe="")
        if st.has_body and st.length is not None:
            h["Content-Length"] = str(st.length)
        return h

    def _hub_url(self, st: _Stream) -> URL:
        q = st.query
        if isinstance(q, dict):
            q = urllib.parse.urlencode([(str(k), str(v)) for k, v in q.items()])
        q = q[1:] if isinstance(q, str) and q.startswith("?") else (q if isinstance(q, str) else "")
        q = "".join(c for c in q if 0x20 < ord(c) < 0x7F and c != "#")
        return URL(self.base + st.path + ("?" + q if q else ""), encoded=True)

    async def _body(self, conn: _Conn, st: _Stream):
        """Request body for aiohttp (`data=`): consumes binary frames as the hub reads them, acks each chunk."""
        while True:
            chunk = await st.queue.get()
            if chunk is None:
                return
            st.buffered -= len(chunk)
            st.received += len(chunk)
            if st.length is not None and st.received > st.length:
                raise _BodyError("request body longer than its Content-Length")
            yield chunk
            # aiohttp has written the chunk to the hub socket (with drain) before asking for the next one
            await self._send_json(conn, {"type": "ack", "id": st.id, "bytes": len(chunk)})

    async def _respond_simple(self, conn: _Conn, st: _Stream, status: int, error: str, message: str) -> None:
        body = json.dumps({"ok": False, "error": error, "message": message}, ensure_ascii=False).encode()
        st.status = status
        if await self._send_stream_json(conn, st, {
                "type": "http_response", "id": st.id, "status": status,
                "headers": {"content-type": "application/json; charset=utf-8", "content-length": str(len(body)),
                            "x-request-id": st.rid, "cache-control": "no-store"}, "body": "stream"}):
            st.head_sent = True
            await self._send_body(conn, st, body)
            st.sent = len(body)
            await self._send_stream_json(conn, st, {"type": "end", "id": st.id, "dir": "res"})

    async def _serve(self, conn: _Conn, st: _Stream) -> None:
        outcome = ""
        try:
            if not relay_path_allowed(st.method, st.path, self.phase):
                outcome = " not_relayed"
                await self._respond_simple(conn, st, 404, "not_relayed", "Tato adresa se přes relay nepřeposílá.")
            elif len(conn.streams) > MAX_STREAMS:
                outcome = " relay_busy"
                await self._respond_simple(conn, st, 503, "relay_busy", "Příliš mnoho souběžných požadavků.")
            elif st.has_body and st.length is not None and st.length > self.max_body:
                outcome = " too_large"
                await self._respond_simple(conn, st, 413, "too_large", "Soubor je pro přenos přes relay příliš velký.")
            else:
                await self._proxy(conn, st)
            if st.has_body and not st.req_ended:
                # answered without reading the whole body (404 not_relayed, 403, 413 …): stop the browser upload
                await self._send_stream_json(conn, st, {"type": "cancel", "id": st.id,
                                                        "reason": outcome.strip() or "body_not_read"})
        except asyncio.CancelledError:
            outcome = " cancelled"
            raise
        except Exception as e:  # noqa: BLE001
            outcome = " error=%s" % type(e).__name__
            log.warning("uplink %s %s rid=%s failed: %r", st.method, st.path, st.rid, e)
            if not st.head_sent:
                await self._respond_simple(conn, st, 502, "hub_unreachable", "Hub na notebooku neodpovídá.")
            else:
                await self._send_stream_json(conn, st, {"type": "cancel", "id": st.id, "reason": "error"})
        finally:
            await self._finish_stream(conn, st, outcome)

    async def _proxy(self, conn: _Conn, st: _Stream) -> None:
        data = self._body(conn, st) if st.has_body else None
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=10)
        async with self._local.request(st.method, self._hub_url(st), headers=self._hub_headers(st), data=data,
                                       allow_redirects=False, timeout=timeout,
                                       skip_auto_headers=("User-Agent",)) as resp:
            st.status = resp.status
            headers = {}
            for k, v in resp.headers.items():
                lk = k.lower()
                if lk in RESPONSE_HEADERS:
                    headers[lk] = v
            headers.setdefault("x-request-id", st.rid)
            no_body = st.method == "HEAD" or resp.status in (204, 304) or resp.headers.get("Content-Length") == "0"
            if await self._send_stream_json(conn, st, {"type": "http_response", "id": st.id, "status": resp.status,
                                                       "headers": headers, "body": "none" if no_body else "stream"}):
                st.head_sent = True
            if not no_body:
                while True:
                    chunk = await resp.content.readany()
                    if not chunk:
                        break
                    st.sent += len(chunk)
                    if st.detached or conn.closed:
                        continue  # send after cancel / uplink loss: read to the end, drop the bytes
                    for i in range(0, len(chunk), MAX_FRAME_PAYLOAD):
                        await self._send_body(conn, st, chunk[i:i + MAX_FRAME_PAYLOAD])
                await self._send_stream_json(conn, st, {"type": "end", "id": st.id, "dir": "res"})

    async def _finish_stream(self, conn: _Conn, st: _Stream, outcome: str) -> None:
        if conn.streams.get(st.id) is st:
            del conn.streams[st.id]
        async with conn.cond:
            conn.unacked = max(0, conn.unacked - st.unacked)
            st.unacked = 0
            conn.cond.notify_all()
        ms = (time.monotonic() - st.t0) * 1000.0
        email = (st.user or {}).get("email") or "-"
        # the hub logs every relayed request itself ("relay <METHOD> <path> rid=…"); here only the unusual ones
        important = bool(outcome) or (st.status or 0) >= 500 or st.detached
        log.log(logging.INFO if important else logging.DEBUG,
                "uplink %s %s rid=%s user=%s -> %s %d B %.0f ms%s%s", st.method, st.path, st.rid, _clip(email, 254),
                st.status, st.sent, ms, outcome, " (response dropped)" if st.detached else "")

    # -------------------------------------------------------------- SSE
    async def _sse_loop(self, conn: _Conn) -> None:
        attempt = 0
        while not conn.closed:
            started = time.monotonic()
            try:
                await self._sse_once(conn)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.log(logging.WARNING if attempt == 0 else logging.DEBUG,
                        "uplink: local /api/events stream failed: %s", _clip(e, 160) or type(e).__name__)
            if conn.closed:
                return
            if time.monotonic() - started > STABLE_AFTER:
                attempt = 0
            delay = min(SSE_BACKOFF_MAX, BACKOFF_MIN * (2 ** min(attempt, 6))) * random.uniform(0.75, 1.25)
            attempt += 1
            await asyncio.sleep(delay)

    async def _sse_once(self, conn: _Conn) -> None:
        headers = {"Host": self.hub_hostport, "Accept": "text/event-stream", "Accept-Encoding": "identity",
                   "X-Request-Id": "uplink-sse"}
        if self.relay_secret:
            headers["X-CW-Relay"] = self.relay_secret
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=60)  # hub keepalive = 15 s
        async with self._local.get(self.base + "/api/events", headers=headers, timeout=timeout) as resp:
            if resp.status != 200:
                raise RuntimeError("HTTP %d" % resp.status)
            if not await self._send_json(conn, {"type": "sse_reset"}):
                return
            buf = b""
            ev_type, ev_id, data_lines = None, None, []
            while not conn.closed:
                chunk = await resp.content.readany()
                if not chunk:
                    raise RuntimeError("stream ended")
                buf += chunk
                if len(buf) > MAX_SSE_EVENT_BYTES * 4:
                    raise RuntimeError("SSE line too long")
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    line = raw.rstrip(b"\r").decode("utf-8", "replace")
                    if line == "":
                        if data_lines:
                            ev = {"type": "sse_event", "event": ev_type or "message", "data": "\n".join(data_lines)}
                            if ev_id is not None:
                                ev["id"] = ev_id
                            await self._send_sse(conn, ev)
                        ev_type, ev_id, data_lines = None, None, []
                        continue
                    if line.startswith(":"):
                        continue
                    field, _, value = line.partition(":")
                    if value.startswith(" "):
                        value = value[1:]
                    if field == "event":
                        ev_type = value
                    elif field == "id":
                        ev_id = value
                    elif field == "data":
                        data_lines.append(value)

    async def _send_sse(self, conn: _Conn, ev: dict) -> None:
        data = json.dumps(ev, ensure_ascii=False, separators=(",", ":"))
        size = len(data.encode())
        if size > MAX_SSE_EVENT_BYTES:
            log.warning("uplink: SSE event %s of %d B too large for the relay – dropped", ev["event"], size)
            return
        await self._send(conn, data)


def _is_loopback_name(host: str | None) -> bool:
    if not host:
        return False
    if host == "localhost":
        return True
    import ipaddress

    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False
