"""Request security for the web hub (no authentication, but no cross-site abuse either).

Threat: any web page the user opens in a browser on the laptop (or in the LAN) could
otherwise POST to http://localhost:8765 (CSRF) or reach it via DNS rebinding.

Rules (enforced by `security_middleware`):
  1. Host header must be in the allowlist (localhost / 127.0.0.1 / [::1] with the configured
     port; when bound to a non-loopback address also the machine's own IPs and hostname;
     plus `--allow-host` / CARVERA_WEB_ALLOW_HOSTS). Otherwise 403 -> blocks DNS rebinding.
  2. State-changing methods (POST/PUT/PATCH/DELETE):
     - `Origin` must equal the request's own origin (scheme://Host); if the browser sent no
       Origin, `Sec-Fetch-Site: same-origin` is required. Otherwise 403.
     - `X-CSRF-Token` must equal the per-process random token embedded in index.html. 403.
     - Content-Type must match the endpoint: application/json for JSON endpoints,
       multipart/form-data for file uploads. Otherwise 415.
  3. GET endpoints marked `@same_origin_get` (the CSRF token endpoint) refuse cross-site
     fetch metadata (`Sec-Fetch-Site` other than same-origin/none, or a foreign `Origin`).
  4. Hardening headers on every response (nosniff, no framing, CSP) + `X-Request-Id`.
  5. Relay (uplink agent on loopback): `X-CW-Relay: <relay_secret>` marks a request that came
     through the relay. Compared in constant time with `SecurityConfig.relay_secret` (random per
     process); a wrong secret or none configured -> 403 bad_relay. A valid one sets
     request["relay"] = True and request["relay_user"] = {"email", "name"} | None (from the
     URL-encoded JSON in `X-CW-Relay-User`, which is ignored without a valid secret). Relay request
     bodies are capped at RELAY_MAX_BODY (Content-Length or counted while streaming) -> 413 too_large.
     Host / Origin / CSRF / Content-Type checks are the same for relay requests.
Every request gets request["request_id"] (`X-Request-Id` of the relay or a short random id); it is
on the response and on the log lines of the request (logsetup.REQUEST_ID).
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import os
import secrets
import socket
import re
import subprocess
import warnings

from aiohttp import web
from aiohttp.streams import AsyncStreamIterator
from aiohttp.web_exceptions import NotAppKeyWarning

from . import logsetup

log = logging.getLogger("carvera_web.security")
# request["relay"] / ["relay_user"] / ["request_id"] are plain string keys by contract (uplink agent, server)
warnings.filterwarnings("ignore", category=NotAppKeyWarning, module=r"carvera_web\.security$")

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
RELAY_HEADER = "X-CW-Relay"
RELAY_USER_HEADER = "X-CW-Relay-User"
REQUEST_ID_HEADER = "X-Request-Id"
RELAY_MAX_BODY = 95 * 2**20  # bytes of one request body through the relay (Cloudflare refuses > 100 MB)
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
BODY_TYPES = {"json": "application/json", "multipart": "multipart/form-data", "octet": "application/octet-stream"}
LOOPBACK_NAMES = ("localhost", "127.0.0.1", "[::1]")

CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


def body_kind(*kinds: str):
    """Decorator: declare the request body type(s) of a state-changing handler ("json" | "multipart" |
    "octet" = application/octet-stream, e.g. PUT /api/uploads/{id}).
    Several kinds may be given (e.g. `@body_kind("json", "multipart")` for POST /api/jobs, which takes
    a JSON body or a multipart upload of files); any other Content-Type is refused with 415."""
    if not kinds or any(k not in BODY_TYPES for k in kinds):
        raise ValueError("body_kind: json | multipart | octet")

    def deco(fn):
        fn.body_kind = kinds[0] if len(kinds) == 1 else tuple(kinds)
        return fn

    return deco


def same_origin_get(fn):
    """Decorator: a GET endpoint that must only be read by our own page (e.g. /api/csrf). If the
    browser sends `Sec-Fetch-Site` it must be same-origin / none, and an `Origin` must be our own."""
    fn.same_origin_get = True
    return fn


def is_loopback(host: str) -> bool:
    h = host.strip("[]")
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _fmt_host(h: str) -> str:
    h = h.strip().lower()
    if not h:
        return h
    try:
        if ipaddress.ip_address(h.strip("[]")).version == 6:
            return "[%s]" % h.strip("[]")
    except ValueError:
        pass
    return h


def local_addresses() -> set[str]:
    """Best-effort list of this machine's own IP addresses and host names."""
    names: set[str] = set()
    try:
        hn = socket.gethostname()
        names.update({hn, hn + ".local"})
        fq = socket.getfqdn()
        if fq:
            names.add(fq)
        for info in socket.getaddrinfo(hn, None):
            names.add(info[4][0])
    except OSError:
        pass
    for fam, probe in ((socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")):
        try:  # UDP connect sends no packet; it just picks the outgoing interface address
            with socket.socket(fam, socket.SOCK_DGRAM) as s:
                s.connect((probe, 9))
                names.add(s.getsockname()[0])
        except OSError:
            pass
    try:
        out = subprocess.run(["ip", "-j", "addr"], capture_output=True, text=True, timeout=2).stdout
        for iface in json.loads(out or "[]"):
            for a in iface.get("addr_info", []):
                if a.get("local"):
                    names.add(a["local"])
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return {n.split("%")[0] for n in names if n}  # drop IPv6 zone ids


def build_allowed_hosts(bind_host: str, port: int, extra=(), discover=local_addresses) -> set[str]:
    """Set of acceptable `Host` header values (lowercase, `name:port`)."""
    hosts = set(LOOPBACK_NAMES)
    if not is_loopback(bind_host):
        if bind_host not in ("0.0.0.0", "::", ""):
            hosts.add(bind_host)
        hosts.update(discover())
    hosts.update(h for h in extra if h)
    out = set()
    for h in hosts:
        h = _fmt_host(h)
        if not h:
            continue
        out.add("%s:%d" % (h, port))
        if port == 80:
            out.add(h)
    return out


def parse_allow_hosts(value: str | None) -> list[str]:
    return [h.strip() for h in (value or "").split(",") if h.strip()]


def new_relay_secret() -> str:
    """Random per-process secret shared (in memory only) by the uplink agent and the middleware."""
    return secrets.token_urlsafe(32)


class SecurityConfig:
    def __init__(self, allowed_hosts: set[str], csrf_token: str | None = None, relay_secret: str | None = None):
        self.allowed_hosts = {h.lower() for h in allowed_hosts}
        self.csrf_token = csrf_token or secrets.token_urlsafe(32)
        self.relay_secret = relay_secret or None  # None: no relay -> every X-CW-Relay request is refused

    @classmethod
    def for_bind(cls, bind_host: str, port: int, allow_hosts=None, relay_secret: str | None = None) -> "SecurityConfig":
        extra = list(allow_hosts or []) + parse_allow_hosts(os.environ.get("CARVERA_WEB_ALLOW_HOSTS"))
        return cls(build_allowed_hosts(bind_host, port, extra), relay_secret=relay_secret)


SECURITY_KEY = web.AppKey("security", SecurityConfig)


def _forbidden(code: str, message: str, status: int = 403):
    return web.json_response({"ok": False, "error": code, "message": message}, status=status,
                             dumps=lambda o: json.dumps(o, ensure_ascii=False))


def _harden(resp):
    h = resp.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "no-referrer")
    h.setdefault("Content-Security-Policy", CSP)
    return resp


async def add_security_headers(request, response) -> None:
    """on_response_prepare signal: hardening headers on every response (also streamed/files)."""
    _harden(response)
    rid = request.get("request_id")
    if rid:
        response.headers.setdefault(REQUEST_ID_HEADER, rid)


def request_id(value: str | None) -> str:
    """The relay's X-Request-Id when it is a sane token, else a short random id."""
    value = (value or "").strip()
    return value if _REQUEST_ID_RE.match(value) else secrets.token_hex(4)


def too_large_response():
    return _forbidden("too_large", "Požadavek přes relay je větší než %d MB – velký soubor nahraj po částech "
                                   "nebo lokálně u stroje." % (RELAY_MAX_BODY // 2**20), 413)


class BodyTooLarge(web.HTTPRequestEntityTooLarge):
    """Raised while reading a streamed relay body over RELAY_MAX_BODY (JSON 413 too_large)."""

    def __init__(self, limit: int, size: int):
        super().__init__(max_size=limit, actual_size=size, content_type="application/json",
                         text=json.dumps({"ok": False, "error": "too_large",
                                          "message": "Požadavek přes relay je větší než %d MB." % (limit // 2**20)},
                                         ensure_ascii=False))


class LimitedStream:
    """Counting proxy of a request's StreamReader (relay bodies without Content-Length): reading more
    than `limit` bytes raises BodyTooLarge. Data given back with unread_data is not counted twice."""

    def __init__(self, inner, limit: int):
        self._inner, self._limit, self._n = inner, limit, 0

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def _count(self, data):
        self._n += len(data)
        if self._n > self._limit:
            raise BodyTooLarge(self._limit, self._n)
        return data

    async def read(self, n: int = -1) -> bytes:
        return self._count(await self._inner.read(n))

    async def readany(self) -> bytes:
        return self._count(await self._inner.readany())

    async def readline(self, **kw) -> bytes:
        return self._count(await self._inner.readline(**kw))

    async def readuntil(self, *a, **kw) -> bytes:
        return self._count(await self._inner.readuntil(*a, **kw))

    async def readexactly(self, n: int) -> bytes:
        return self._count(await self._inner.readexactly(n))

    async def readchunk(self):
        data, end = await self._inner.readchunk()
        return self._count(data), end

    def unread_data(self, data: bytes) -> None:
        self._n -= len(data)
        self._inner.unread_data(data)

    def iter_chunked(self, n: int):
        return AsyncStreamIterator(lambda: self.read(n))

    def iter_any(self):
        return AsyncStreamIterator(self.readany)


def parse_relay_user(header: str | None) -> dict | None:
    from .feedback import parse_relay_user as _parse  # lazy: feedback -> core, no cycle at import

    return _parse(header)


def install(app: web.Application, cfg: SecurityConfig) -> None:
    app[SECURITY_KEY] = cfg
    app.middlewares.append(security_middleware)
    app.on_response_prepare.append(add_security_headers)


@web.middleware
async def security_middleware(request: web.Request, handler):
    rid = request["request_id"] = request_id(request.headers.get(REQUEST_ID_HEADER))
    token = logsetup.REQUEST_ID.set(rid)
    try:
        return await _check(request, handler, rid)
    finally:
        logsetup.REQUEST_ID.reset(token)


async def _check(request: web.Request, handler, rid: str):
    cfg: SecurityConfig = request.app[SECURITY_KEY]
    request["relay"], request["relay_user"] = False, None
    host = (request.headers.get("Host") or "").strip().lower()
    if host not in cfg.allowed_hosts:
        log.warning("rejected Host %r from %s", host, request.remote)
        return _forbidden("bad_host", "Nepovolený Host '%s'. Použij --allow-host." % host)

    relay = request.headers.get(RELAY_HEADER)
    if relay is not None:
        secret = getattr(cfg, "relay_secret", None)
        if not secret or not hmac.compare_digest(relay.encode("utf-8", "replace"), secret.encode()):
            log.warning("rejected relay request %s %s (bad relay secret)", request.method, request.path)
            return _forbidden("bad_relay", "Neplatné ověření relay.")
        request["relay"] = True
        user = request["relay_user"] = parse_relay_user(request.headers.get(RELAY_USER_HEADER))
        log.info("relay %s %s rid=%s user=%s", request.method, request.path, rid,
                 (user or {}).get("email") or "-")
        if request.path == "/api/fake" or request.path.startswith("/api/fake/"):
            return _forbidden("not_relayed", "Tato cesta přes relay nevede.", 404)
        length = request.content_length
        if length is not None and length > RELAY_MAX_BODY:
            return too_large_response()
        if length is None and request.body_exists:  # streamed (chunked) body: count while reading
            request._payload = LimitedStream(request._payload, RELAY_MAX_BODY)

    info = request.match_info
    if request.method not in UNSAFE_METHODS and getattr(info.handler, "same_origin_get", False):
        site = request.headers.get("Sec-Fetch-Site")
        origin = request.headers.get("Origin")
        if (site is not None and site not in ("same-origin", "none")) or (
                origin is not None and origin.lower() not in ("http://" + host, "https://" + host)):
            log.warning("rejected cross-site GET %s (Sec-Fetch-Site=%r, Origin=%r)", request.path, site, origin)
            return _forbidden("bad_origin", "Požadavek z cizího webu byl odmítnut.")

    if request.method in UNSAFE_METHODS:
        origin = request.headers.get("Origin")
        if origin is not None:
            if origin.lower() not in ("http://" + host, "https://" + host):
                log.warning("rejected cross-origin %s %s Origin=%r", request.method, request.path, origin)
                return _forbidden("bad_origin", "Požadavek z cizího webu (Origin) byl odmítnut.")
        elif request.headers.get("Sec-Fetch-Site") != "same-origin":
            return _forbidden("missing_origin", "Chybí hlavička Origin (požadavek odmítnut).")

        token = request.headers.get("X-CSRF-Token", "")
        if not hmac.compare_digest(token.encode(), cfg.csrf_token.encode()):
            return _forbidden("bad_csrf", "Chybí nebo nesedí CSRF token – obnov stránku.")

        if not isinstance(info.http_exception, Exception):  # matched a route
            kind = getattr(info.handler, "body_kind", "json")
            kinds = (kind,) if isinstance(kind, str) else tuple(kind)
            ctype = request.content_type  # aiohttp: lowercased mime type without params
            allowed = {BODY_TYPES[k] for k in kinds if k in BODY_TYPES}
            if ctype not in allowed:
                msg = "Očekávám Content-Type: %s." % " nebo ".join(sorted(allowed))
                return _forbidden("bad_content_type", msg, 415)

    return await handler(request)
