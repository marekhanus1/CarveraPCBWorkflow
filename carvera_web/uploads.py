"""Chunked uploads: a big file (G-code > the relay's 95 MiB request limit) sent in pieces.

    POST   /api/uploads            JSON {filename, size, field} -> 201 {id, chunk_bytes}
    PUT    /api/uploads/{id}?offset=N   application/octet-stream, body ≤ chunk_bytes -> {received}
    DELETE /api/uploads/{id}       -> 200 {ok} (also for an unknown / expired id)

Offsets are strictly sequential (offset == received). Resending the last accepted chunk at its
offset is idempotent (the piece is rewritten, `received` stays the same); any other offset is
409 bad_offset with the current `received`. `size` ≤ MAX_UPLOAD_BYTES (largest per-file limit of the
hub); the real per-kind limit is applied when the upload is used.

Using it: in any multipart upload endpoint (create_job, add_boards, upload_board_file, upload_input
…) a text part `upload_ref` = <id> stands for one complete file part with the session's field name
and file name (`iter_parts`). Several `upload_ref` parts are allowed. A session is consumed when it is
used (its file is removed after the request read it); unused sessions expire EXPIRY_S after their last
activity. Staging: <jobs>/.uploads/<id>.part (not a job: the job listing only takes job ids). Sessions
are kept in memory: a restart of the hub drops them (the directory is emptied at start).
All disk work runs off the event loop (server._io).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

from aiohttp import web

from . import core
from .security import body_kind

log = logging.getLogger("carvera_web.uploads")

UPLOADS_DIR = ".uploads"
CHUNK_BYTES = 8 * 2**20  # one PUT body
MAX_UPLOAD_BYTES = core.MAX_GCODE_BYTES  # 200 MiB: the largest per-file limit of the hub
EXPIRY_S = 3600  # an unused session is dropped 1 h after its last activity
MAX_SESSIONS = 16  # open sessions at a time (bounds the staged disk use to 16 × 200 MiB)
REF_FIELD = "upload_ref"
ID_RE = re.compile(r"^[0-9a-f]{32}$")
FIELD_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
MAX_FILENAME = 1000  # chars (a folder upload sends the relative path)

UPLOADS_KEY = web.AppKey("uploads", object)


class Session:
    __slots__ = ("id", "filename", "field", "size", "received", "prev_offset", "touched", "path", "lock")

    def __init__(self, sid: str, filename: str, field: str, size: int, path: Path, now: float):
        self.id, self.filename, self.field, self.size, self.path = sid, filename, field, size, path
        self.received = 0
        self.prev_offset = None  # offset of the last accepted chunk (idempotent resend)
        self.touched = now
        self.lock = asyncio.Lock()


class ChunkStore:
    def __init__(self, jobs_root, clock=time.time):
        self.dir = Path(jobs_root) / UPLOADS_DIR
        self.clock = clock
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()
        self._swept = False

    # ---- blocking helpers (worker thread) ------------------------------------------------
    def _ensure_dir(self) -> None:
        if not self._swept:  # leftovers of a previous process: their sessions are gone
            if self.dir.is_dir() and not self.dir.is_symlink():
                shutil.rmtree(self.dir, ignore_errors=True)
            self._swept = True
        self.dir.mkdir(parents=True, exist_ok=True)

    def sweep(self) -> None:
        """Drop expired sessions and staged files no session owns (an abandoned consumed file)."""
        now = self.clock()
        with self._lock:
            expired = [s for s in self._sessions.values() if now - s.touched > EXPIRY_S and not s.lock.locked()]
            for s in expired:
                del self._sessions[s.id]
            owned = {s.path.name for s in self._sessions.values()}
        for s in expired:
            log.info("upload %s (%s) expired", s.id, s.filename)
            _unlink(s.path)
        if self.dir.is_dir():
            for p in self.dir.iterdir():
                try:
                    if p.name not in owned and now - p.stat().st_mtime > EXPIRY_S:
                        p.unlink()
                except OSError:
                    pass

    def create(self, filename: str, size: int, field: str) -> Session:
        self._ensure_dir()
        self.sweep()
        sid = secrets.token_hex(16)
        path = self.dir / (sid + ".part")
        with self._lock:
            if len(self._sessions) >= MAX_SESSIONS:
                raise core.ActionError("too_many_uploads", "Rozpracovaných nahrávání je moc (max %d). Zkus to za chvíli."
                                       % MAX_SESSIONS, 429)
            path.touch()
            s = self._sessions[sid] = Session(sid, filename, field, size, path, self.clock())
        return s

    def get(self, sid) -> Session:
        if not isinstance(sid, str) or not ID_RE.match(sid):
            raise core.ActionError("upload_not_found", "Nahrávání neexistuje nebo vypršelo – nahraj soubor znovu.", 404)
        now = self.clock()
        with self._lock:
            s = self._sessions.get(sid)
            if s is not None and now - s.touched > EXPIRY_S and not s.lock.locked():
                del self._sessions[sid]
                _unlink(s.path)
                s = None
        if s is None:
            raise core.ActionError("upload_not_found", "Nahrávání neexistuje nebo vypršelo – nahraj soubor znovu.", 404)
        return s

    def write(self, s: Session, offset: int, data: bytes) -> int:
        """Blocking: put `data` at `offset` (after the checks in put_chunk)."""
        with open(s.path, "r+b") as f:
            f.truncate(offset)
            f.seek(offset)
            f.write(data)
        s.prev_offset, s.received, s.touched = offset, offset + len(data), self.clock()
        return s.received

    def delete(self, sid) -> bool:
        with self._lock:
            s = self._sessions.pop(sid, None) if isinstance(sid, str) else None
        if s is not None:
            _unlink(s.path)
        return s is not None

    def claim(self, sid: str) -> Session:
        """Take a complete session for use (it leaves the registry; the caller removes its file)."""
        try:
            s = self.get(sid)
        except core.ActionError:
            raise core.ActionError("invalid_upload_ref", "Nahraný soubor už vypršel nebo neexistuje – nahraj ho znovu.",
                                   400) from None
        with self._lock:
            if s.received != s.size or s.lock.locked():
                raise core.ActionError("upload_incomplete", "Soubor %s ještě není celý nahraný (%d z %d B)."
                                       % (s.filename, s.received, s.size), 409)
            if self._sessions.pop(s.id, None) is None:  # claimed by a parallel request
                raise core.ActionError("invalid_upload_ref", "Nahraný soubor už byl použit – nahraj ho znovu.", 400)
        try:
            os.utime(s.path)  # the orphan sweep must not take it while it is read
        except OSError:
            pass
        return s


def _unlink(path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


async def _io(request, fn, *args):
    from .server import _io as server_io  # lazy: server imports this module

    return await server_io(request, fn, *args)


def _store(request) -> ChunkStore:
    return request.app[UPLOADS_KEY]


# ------------------------------------------------------------------ the part that stands for a session
class StagedPart:
    """Looks like aiohttp's BodyPartReader for the upload handlers: name, filename, read_chunk(),
    read(), release(). Reads the staged file off the event loop and removes it at the end."""

    def __init__(self, request, session: Session):
        self._request, self._session = request, session
        self.name, self.filename = session.field, session.filename
        self.headers = {}
        self._f = None
        self._closed = False

    async def read_chunk(self, size: int = 256 * 1024) -> bytes:
        if self._closed:
            return b""
        if self._f is None:
            self._f = await _io(self._request, open, self._session.path, "rb")
        data = await _io(self._request, self._f.read, size)
        if not data:
            await self.close()
        return data

    async def read(self, *, decode: bool = False) -> bytes:
        out = bytearray()
        while True:
            chunk = await self.read_chunk()
            if not chunk:
                return bytes(out)
            out += chunk

    async def release(self) -> None:
        await self.close()

    def at_eof(self) -> bool:
        return self._closed

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        f, self._f = self._f, None
        path = self._session.path

        def _done():
            if f is not None:
                f.close()
            _unlink(path)

        await _io(self._request, _done)


async def iter_parts(request, reader):
    """Parts of a multipart upload; a text part `upload_ref` is replaced by the StagedPart of that
    (complete) chunked upload. Every claimed session's file is removed when the iteration ends."""
    claimed: list[StagedPart] = []
    try:
        while True:
            part = await reader.next()
            if part is None:
                return
            if getattr(part, "name", None) == REF_FIELD and getattr(part, "filename", "") is None:
                raw = await part.read_chunk(256)
                await part.release()
                sid = raw.decode("utf-8", "replace").strip()
                session = await _io(request, _store(request).claim, sid)
                sp = StagedPart(request, session)
                claimed.append(sp)
                log.info("upload %s used: %s (%d B, field %s)", sid, session.filename, session.size, session.field)
                yield sp
                continue
            yield part
    finally:
        for sp in claimed:
            try:
                await sp.close()
            except Exception:  # noqa: BLE001 - cleanup only (the sweep removes leftovers)
                log.exception("could not remove a used upload")


# ------------------------------------------------------------------ handlers
def _json(data, status=200):
    from .server import _json as server_json

    return server_json(data, status)


def _handle(fn):
    from .server import handle_errors

    return handle_errors(fn)


@body_kind("json")
async def create_upload(request):
    from .server import _body

    body = await _body(request)
    if set(body) - {"filename", "size", "field"}:
        raise core.ActionError("invalid_upload", "Nahrávání po částech: filename, size, field.", 400)
    filename, size, field = body.get("filename"), body.get("size"), body.get("field", "files")
    if not isinstance(filename, str) or not filename.strip() or len(filename) > MAX_FILENAME:
        raise core.ActionError("invalid_filename", "Chybí název souboru.", 400)
    if isinstance(size, bool) or not isinstance(size, int) or size < 1:
        raise core.ActionError("invalid_size", "Velikost souboru musí být kladné celé číslo (B).", 400)
    if size > MAX_UPLOAD_BYTES:
        raise core.ActionError("too_large", "Soubor je větší než %d MB." % (MAX_UPLOAD_BYTES // 2**20), 413)
    if not isinstance(field, str) or not FIELD_RE.match(field) or field == REF_FIELD:
        raise core.ActionError("invalid_field", "Neplatné pole formuláře (field).", 400)
    s = await _io(request, functools.partial(_store(request).create, filename, size, field))
    log.info("upload %s created: %s (%d B, field %s)", s.id, filename, size, field)
    return _json({"id": s.id, "chunk_bytes": CHUNK_BYTES}, status=201)


@body_kind("octet")
async def put_chunk(request):
    store = _store(request)
    s = await _io(request, store.get, request.match_info["upload_id"])
    raw = request.query.get("offset", "")
    if not raw.isdigit():
        raise core.ActionError("invalid_offset", "offset: celé číslo ≥ 0.", 400)
    offset = int(raw)
    limit = CHUNK_BYTES
    if request.content_length is not None and request.content_length > limit:
        raise core.ActionError("too_large", "Část je větší než %d MB." % (limit // 2**20), 413)
    async with s.lock:
        if offset != s.received and offset != s.prev_offset:
            return _json({"ok": False, "error": "bad_offset", "received": s.received,
                          "message": "Část nenavazuje (offset %d, nahráno %d B)." % (offset, s.received)}, status=409)
        data = bytearray()
        async for chunk in request.content.iter_chunked(256 * 1024):
            data += chunk
            if len(data) > limit:
                raise core.ActionError("too_large", "Část je větší než %d MB." % (limit // 2**20), 413)
        if not data:
            raise core.ActionError("empty_chunk", "Prázdná část.", 400)
        if offset + len(data) > s.size:
            raise core.ActionError("too_large", "Části jsou větší než ohlášená velikost souboru (%d B)." % s.size, 413)
        if store._sessions.get(s.id) is not s:  # deleted / expired while the body streamed
            raise core.ActionError("upload_not_found", "Nahrávání neexistuje nebo vypršelo – nahraj soubor znovu.", 404)
        received = await _io(request, store.write, s, offset, bytes(data))
    return _json({"ok": True, "received": received})


@body_kind("json")
async def delete_upload(request):
    sid = request.match_info["upload_id"]
    if await _io(request, _store(request).delete, sid):
        log.info("upload %s cancelled", sid)
    return _json({"ok": True})


def setup_routes(app: web.Application, jobs_root) -> ChunkStore:
    """Create the chunk store under <jobs_root>/.uploads/ and add the endpoints."""
    store = ChunkStore(jobs_root)
    app[UPLOADS_KEY] = store
    r = app.router
    r.add_post("/api/uploads", _handle(create_upload))
    r.add_put("/api/uploads/{upload_id}", _handle(put_chunk))
    r.add_delete("/api/uploads/{upload_id}", _handle(delete_upload))
    return store
