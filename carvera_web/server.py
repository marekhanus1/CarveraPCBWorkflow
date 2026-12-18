"""aiohttp web server: JSON API, Server-Sent Events, static frontend.

The web is a HUB: read-only machine status + notifications, jobs/projects (PCB generation via
pcbcam, plain G-code), tool library, and one machine-affecting action: "send to Carvera"
(upload to /sd/gcodes via the Controller). Talks to `core`, `jobs` and an adapter exposing
`upload_to_sd(path)`. All state-changing requests pass `security.security_middleware`.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import functools
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time

from aiohttp import web

from . import core, feedback, history, logsetup, security, uploads
from . import jobs as jobs_mod
from .bugreport import BugReportStore
from .feedback import FeedbackError, FeedbackStore
from .jobs import DEFAULT_JOBS_DIR, JobStore, LibraryService  # noqa: F401  (re-exported)
from .security import body_kind, same_origin_get

log = logging.getLogger("carvera_web.server")

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(HERE, "static")
CSRF_PLACEHOLDER = "__CSRF_TOKEN__"

HUB_KEY = web.AppKey("hub", core.Hub)
ADAPTER_KEY = web.AppKey("adapter", object)
JOBS_KEY = web.AppKey("jobs", JobStore)
STATE_KEY = web.AppKey("state", dict)
BUGREPORTS_KEY = web.AppKey("bugreports", BugReportStore)
FEEDBACK_KEY = web.AppKey("feedback", FeedbackStore)
UPLINK_KEY = web.AppKey("uplink", object)  # uplink agent (set by the launcher / fake server, may be absent)
USER_HEADER = "X-CW-User"
MAX_FEEDBACK_BODY = 256 * 1024  # bytes of a feedback JSON body (description ≤ 5000 chars + client info)
LOCAL_MAX_REQUEST = 200 * 2**20  # /api/info limits: one request body on the local web …
LOCAL_CHUNK_THRESHOLD = 190 * 2**20  # … and the file size from which the page uploads in chunks
RELAY_CHUNK_THRESHOLD = 64 * 2**20  # the same through the relay (requests ≤ security.RELAY_MAX_BODY)
GIT_INFO_TTL = 300.0  # s between `git rev-parse/status` runs for /api/info

SVG_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"


def _json(data, status=200):
    return web.json_response(data, status=status, dumps=lambda o: json.dumps(o, ensure_ascii=False))


def _err(e: core.ActionError):
    return _json(e.to_dict(), status=e.status)


def handle_errors(fn):
    """ActionError -> its JSON error; a client that went away -> INFO log only; anything else ->
    logged with traceback + JSON 500 {"ok": false, "error": "internal"} (never aiohttp's text page)."""

    @functools.wraps(fn)  # keeps body_kind / same_origin_get markers (copied via __dict__)
    async def wrapper(request):
        try:
            return await fn(request)
        except core.ActionError as e:
            return _err(e)
        except web.HTTPException:
            raise
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError) as e:
            log.info("%s %s: client disconnected (%s)", request.method, request.path, e or type(e).__name__)
            return _json({"ok": False, "error": "client_disconnected", "message": "Spojení s prohlížečem se přerušilo."},
                         status=400)
        except Exception:  # noqa: BLE001
            log.exception("unhandled error in %s %s", request.method, request.path)
            return _json({"ok": False, "error": "internal", "message": "Interní chyba serveru (podrobnosti v logu)."},
                         status=500)

    return wrapper


async def _io(request, fn, *args):
    """Run blocking disk work (copies, hashing, parsing, rmtree, listing) off the event loop
    (with the request's context, so log lines keep the request id)."""
    ctx = contextvars.copy_context()
    return await asyncio.get_running_loop().run_in_executor(request.app[STATE_KEY]["io_executor"], ctx.run, fn, *args)


def request_user(request) -> dict | None:
    """{"name", "email"} of the user of a request or None. Through the relay only the relay's login
    counts (request["relay_user"], set by the security middleware; name derived from the e-mail when
    the relay has none) and X-CW-User is ignored; on the local web the X-CW-User header (URL-encoded
    JSON {"name"}, no login, email None)."""
    if request.get("relay"):
        user = request.get("relay_user")
        return dict(user) if user else None
    return feedback.parse_user(request.headers.get(USER_HEADER))


def _who(user) -> str:
    """User for a log line: e-mail, else name, else '-'."""
    return (user or {}).get("email") or (user or {}).get("name") or "-"


def _require_user(request) -> dict:
    user = request_user(request)
    if user is None:
        raise FeedbackError("user_required", feedback.USER_REQUIRED, 400)
    return user


async def _body(request) -> dict:
    if not request.can_read_body:
        return {}
    try:
        data = await request.json()
    except Exception:
        raise core.ActionError("invalid_json", "Tělo požadavku musí být JSON.", 400) from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise core.ActionError("invalid_json", "Tělo požadavku musí být JSON objekt.", 400)
    return data


# ------------------------------------------------------------------ status
_STATIC_REF = re.compile(r'((?:src|href)="/static/[^"?#]+\.(?:js|css|svg))"')


def static_version() -> str:
    """Short hash of the size + mtime of every file in static/ (top level): changes with every deploy."""
    h = hashlib.sha1()
    try:
        entries = sorted((e for e in os.scandir(STATIC_DIR) if e.is_file()), key=lambda e: e.name)
    except OSError:
        return "0"
    for e in entries:
        st = e.stat()
        h.update(f"{e.name}:{st.st_size}:{st.st_mtime_ns};".encode())
    return h.hexdigest()[:12]


async def index(request):
    cfg = request.app[security.SECURITY_KEY]
    with open(os.path.join(STATIC_DIR, "index.html"), encoding="utf-8") as f:
        html = f.read().replace(CSRF_PLACEHOLDER, cfg.csrf_token)
    # versioned /static URLs: after a deploy the page asks for new URLs, so no browser / proxy / relay
    # cache can serve the old app.js or style.css (the page itself is never stored)
    ver = static_version()
    html = _STATIC_REF.sub(lambda m: f'{m.group(1)}?v={ver}"', html)
    return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})


async def favicon(request):
    """GET /favicon.ico: fallback icon (16/32/48 px) for browsers that ignore <link rel="icon" svg>."""
    return web.FileResponse(os.path.join(STATIC_DIR, "favicon.ico"),
                            headers={"Content-Type": "image/x-icon", "Cache-Control": "no-cache"})


async def get_state(request):
    return _json(request.app[HUB_KEY].snapshot())


async def get_recent_events(request):
    """Last 100 events with their ids and boot id (the page calls it after an SSE reconnect)."""
    return _json(request.app[HUB_KEY].recent_events())


@same_origin_get
async def get_csrf(request):
    """Current CSRF token (a page that survived a server restart refreshes its token here)."""
    return web.json_response({"token": request.app[security.SECURITY_KEY].csrf_token},
                             headers={"Cache-Control": "no-store"})


def _basename(path) -> str | None:
    return os.path.basename(str(path)) if path else None


def uplink_status(app) -> dict | None:
    """Status dict of the uplink agent (never its token) or None when there is no agent."""
    agent = app.get(UPLINK_KEY)
    if agent is None:
        return None
    try:
        st = agent.status()
    except Exception:  # noqa: BLE001 - the info must not fail because of the uplink
        log.exception("uplink status failed")
        return None
    return st if isinstance(st, dict) else None


_git_cache: dict = {"t": 0.0, "v": None}


def _git_short() -> dict:
    """{"commit", "dirty"} of the running code (cached GIT_INFO_TTL s). Blocking: worker thread."""
    now = time.monotonic()
    if _git_cache["v"] is None or now - _git_cache["t"] > GIT_INFO_TTL:
        from .bugreport import git_info

        g = git_info()
        _git_cache.update(t=now, v={"commit": g.get("commit"), "dirty": g.get("dirty")})
    return dict(_git_cache["v"])


def request_limits(request) -> dict:
    """Upload limits for the page: through the relay one request is ≤ 95 MiB and files from 64 MiB go
    in chunks; locally 200 MiB / 190 MiB."""
    relay = bool(request.get("relay"))
    return {
        "max_request_bytes": security.RELAY_MAX_BODY if relay else LOCAL_MAX_REQUEST,
        "chunk_bytes": uploads.CHUNK_BYTES,
        "chunk_threshold": RELAY_CHUNK_THRESHOLD if relay else LOCAL_CHUNK_THRESHOLD,
        "gcode_bytes": core.MAX_GCODE_BYTES,
        "import_bytes": jobs_mod.MAX_IMPORT_BYTES,
        "gerber_bytes": core.MAX_GERBER_BYTES,
        "gcode_mb": core.MAX_GCODE_BYTES // 2**20,  # older names (MB), kept for the page
        "gerber_mb": core.MAX_GERBER_BYTES // 2**20,
    }


async def get_health(request):
    """GET /api/health: the hub answers + uplink status (no machine data)."""
    return _json({"ok": True, "boot": request.app[HUB_KEY].boot, "uplink": uplink_status(request.app)})


async def get_info(request):
    """Versions, mode and limits. No absolute filesystem paths (only base names)."""
    import shutil as _sh

    from .jobs import pcbcam

    adapter = request.app[ADAPTER_KEY]
    try:
        git = await _io(request, _git_short)
    except Exception:  # noqa: BLE001
        git = {"commit": None, "dirty": None}
    return _json({
        "fake": hasattr(adapter, "set_scenario"),
        "scenarios": list(getattr(adapter, "scenarios", ())) if hasattr(adapter, "set_scenario") else [],
        "controller_version": getattr(adapter, "controller_version", "fake"),
        "boot": request.app[HUB_KEY].boot,
        "pcb2gcode": _basename(_sh.which(pcbcam.job.PCB2GCODE_BIN)),
        "library_path": _basename(request.app[JOBS_KEY].library.path),
        "limits": request_limits(request),
        "relay": bool(request.get("relay")),
        "user": dict(request["relay_user"]) if request.get("relay") and request.get("relay_user") else None,
        "uplink": uplink_status(request.app),
        "git": git,
        # lets the page preview core.sd_stem() while the user types a job name
        "sd_translit": core._TRANSLIT,
        "log_file": _basename(logsetup.current_log_file()),
        "bugreports_dir": _basename(request.app[BUGREPORTS_KEY].root),
        "feedback_dir": _basename(request.app[FEEDBACK_KEY].root),
    })


async def sse(request):
    hub = request.app[HUB_KEY]
    resp = web.StreamResponse(
        headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )
    await resp.prepare(request)
    q = hub.subscribe()
    try:
        await resp.write(_sse_msg("state", hub.snapshot()))
        while True:
            try:
                msg = await asyncio.wait_for(q.get(), timeout=15)
            except asyncio.TimeoutError:
                await resp.write(b": keepalive\n\n")
                continue
            if msg["kind"] == "close":  # server shutdown
                break
            data = msg["data"]
            await resp.write(_sse_msg(msg["kind"], data, data.get("id") if msg["kind"] == "event" else None))
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        hub.unsubscribe(q)
    return resp


def _sse_msg(kind: str, data: dict, ev_id=None) -> bytes:
    out = "event: %s\n" % kind
    if ev_id is not None:
        out += "id: %s\n" % ev_id
    out += "data: %s\n\n" % json.dumps(data, ensure_ascii=False)
    return out.encode()


# ------------------------------------------------------------------ jobs
@handle_errors
async def list_jobs(request):
    jobs = await _io(request, request.app[JOBS_KEY].list)
    _add_run_counts(request.app, jobs)
    return _json(jobs)


def _add_run_counts(app, jobs: list[dict]) -> None:
    """HS-06: "runs" (machine runs of the job in the history, running one included) and "last_run"
    ({"result", "started_at", "progress_pct"} of the newest one, or None) for every listed job.
    The history recorder keeps its runs in memory, so this does not read the JSONL file."""
    rec = app.get(history.HISTORY_KEY)
    try:
        runs = rec.all_runs() if rec is not None else []
    except Exception:  # noqa: BLE001 - the job list must not fail because of the history
        log.exception("job list: history runs unavailable")
        runs = []
    count: dict = {}
    last: dict = {}
    for r in runs:
        jid = r.get("job_id") if isinstance(r, dict) else None
        if not isinstance(jid, str) or not jid:
            continue
        count[jid] = count.get(jid, 0) + 1
        if jid not in last or (r.get("started_ts") or 0) > (last[jid].get("started_ts") or 0):
            last[jid] = r
    for j in jobs:
        jid = j.get("id")
        j["runs"] = count.get(jid, 0)
        r = last.get(jid)
        j["last_run"] = {"result": r.get("result") or "running", "started_at": r.get("started_at"),
                         "progress_pct": r.get("max_pct")} if r else None


@body_kind("json", "multipart")
@handle_errors
async def create_job(request):
    """JSON {"name", "type", "auto_name"} -> empty job; multipart (fields name / type / auto_name +
    repeatable `files`: Gerbers, drill files, ZIPs, a whole folder) -> PCB job with the boards found."""
    store: JobStore = request.app[JOBS_KEY]
    if request.content_type == "multipart/form-data":
        skipped: list = []
        fields, imp, items = await _read_import(request, store, skipped)
        try:
            auto = core.validate_bool(fields.get("auto_name", "false") or "false", "auto_name")
            if not items and skipped:  # only empty / hidden / too large files
                raise _no_items_error(skipped)
            if not items:  # no files: same as the JSON variant
                job = store.create(fields.get("name"), fields.get("type") or "pcb", auto_name=auto,
                                   created_by=request_user(request))
                return _json(job, status=201)
            if (fields.get("type") or "pcb") != "pcb":
                raise core.ActionError("invalid_type", "Soubory desek lze nahrát jen do PCB jobu.", 400)
            prepared = await _io(request, functools.partial(store.prepare_import, imp, items, skipped=skipped))
            job = await _io(request, functools.partial(store.create_from_import, fields.get("name"), prepared,
                                                       created_by=request_user(request), auto_name=auto))
        finally:
            await _io(request, store.remove_import_dir, imp)
        return _json(job, status=201)
    body = await _body(request)
    auto = core.validate_bool(body.get("auto_name", False), "auto_name")
    job = store.create(body.get("name"), body.get("type", "pcb"), auto_name=auto, created_by=request_user(request))
    return _json(job, status=201)


@body_kind("json")
@handle_errors
async def create_sample_job(request):
    """POST /api/jobs/sample {"job_id"?} (FT-02): the sample board – fixed files on the server
    (jobs.SAMPLE_DIR, never a client path) – into the empty PCB job `job_id`, else a new job."""
    store: JobStore = request.app[JOBS_KEY]
    body = await _body(request)
    if set(body) - {"job_id"}:
        raise core.ActionError("invalid_body", "Ukázková deska: jen job_id.", 400)
    job_id = body.get("job_id")
    if job_id is not None:
        job = store.get(job_id)  # 400 bad id / 404
        if job["type"] != "pcb" or job.get("boards"):
            raise core.ActionError("job_not_empty", "Ukázkovou desku lze nahrát jen do prázdného PCB jobu.", 409)
    imp = await _io(request, store.new_import_dir)
    try:
        items = await _io(request, store.sample_items, imp)
        prepared = await _io(request, functools.partial(store.prepare_import, imp, items))
        if job_id is not None:
            job = await _io(request, store.apply_import, job_id, prepared)
        else:
            job = await _io(request, functools.partial(store.create_from_import, jobs_mod.SAMPLE_JOB_NAME, prepared,
                                                       created_by=request_user(request)))
    finally:
        await _io(request, store.remove_import_dir, imp)
    return _json(job, status=201)


IMPORT_FIELDS = ("name", "type", "auto_name", "mode", "target")


async def _read_import(request, store: JobStore, skipped: list | None = None):
    """Stream a multipart upload into a fresh <jobs>/.import-* dir. Returns (fields, dir, items):
    items = [{"path", "name" (original, with the folder path of a folder upload), "size"}]. Limits:
    MAX_IMPORT_FILES files, MAX_IMPORT_BYTES in total, one file / ZIP size. Hidden and empty files
    are skipped, and so is a file over the size limit that by its name is not Gerber / drill (3D
    model, PDF … of a KiCad project folder). When `skipped` is a list, every skipped file is added
    as {"name", "size", "kind": hidden|empty|too_large, "reason"}. The caller removes the dir
    (store.remove_import_dir)."""
    try:
        reader = await request.multipart()
    except (ValueError, AssertionError):
        raise core.ActionError("invalid_upload", "Neplatný multipart požadavek.", 400) from None
    importer = jobs_mod._pcbcam_module("importer")
    non_cam = getattr(importer, "non_cam_reason", None) if importer is not None else None
    reasons = getattr(importer, "IGNORE_REASONS", {}) if importer is not None else {}
    fields: dict = {}
    items: list = []
    skip: list = skipped if skipped is not None else []
    total = slot = 0
    imp = await _io(request, store.new_import_dir)
    parts = uploads.iter_parts(request, reader)  # a text part `upload_ref` = a chunked upload
    try:
        async for part in parts:
            if not hasattr(part, "filename"):  # nested multipart
                await part.release()
                continue
            if part.filename is None:
                if part.name in IMPORT_FIELDS:
                    raw = await part.read_chunk(2048)
                    fields[part.name] = raw.decode("utf-8", "replace").strip()
                await part.release()
                continue
            if part.name not in ("files", "file"):
                await part.release()
                continue
            name = jobs_mod.clean_display_name(part.filename)
            if not name or any(x.startswith(".") for x in name.split("/")) or name.endswith("~"):
                await part.release()  # hidden files (.git, .DS_Store), editor backups
                if len(skip) < 1000:
                    skip.append({"name": name or str(part.filename or ""), "size": None, "kind": "hidden",
                                 "reason": "skrytý nebo záložní soubor"})
                continue
            if len(items) >= jobs_mod.MAX_IMPORT_FILES:
                raise core.ActionError("too_many_files", "Najednou lze nahrát nejvýš %d souborů." % jobs_mod.MAX_IMPORT_FILES, 413)
            is_zip = name.lower().endswith(".zip")
            limit = jobs_mod.MAX_IMPORT_ZIP_BYTES if is_zip else jobs_mod.MAX_IMPORT_FILE_BYTES
            # a big file that is not CAM input by its name is left out instead of failing the upload
            key = None
            if not is_zip and non_cam is not None:
                try:
                    key = non_cam(name)
                except Exception:  # noqa: BLE001 - only a hint
                    key = None
            dest = await _io(request, store.import_slot, imp, slot, name)
            slot += 1  # own counter: a skipped (empty / too large) file must not reuse the slot
            size = 0
            dropped = False
            with open(dest, "wb") as f:
                while True:
                    chunk = await part.read_chunk(256 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if dropped:
                        continue  # drain the rest of a skipped file
                    if size > limit:
                        if key is None:
                            raise core.ActionError("too_large", "Soubor %s je větší než %d MB." % (name, limit // 2**20), 413)
                        dropped = True
                        total -= size - len(chunk)
                        continue
                    total += len(chunk)
                    if total > jobs_mod.MAX_IMPORT_BYTES:
                        raise core.ActionError("too_large", "Nahrávané soubory mají dohromady víc než %d MB."
                                               % (jobs_mod.MAX_IMPORT_BYTES // 2**20), 413)
                    f.write(chunk)
            if dropped:
                os.remove(dest)
                skip.append({"name": name, "size": size, "kind": "too_large",
                             "reason": "%s (větší než %d MB, nenahráno)" % (reasons.get(key, "není Gerber ani vrtání"),
                                                                         limit // 2**20)})
                continue
            if size == 0:
                os.remove(dest)
                skip.append({"name": name, "size": 0, "kind": "empty", "reason": "prázdný soubor (0 B)"})
                continue
            items.append({"path": str(dest), "name": name, "size": size})
    except BaseException:
        await _io(request, store.remove_import_dir, imp)
        raise
    finally:
        await parts.aclose()  # removes the staged files of used `upload_ref` parts
    return fields, imp, items


def _no_items_error(skipped: list) -> core.ActionError:
    """Why an upload brought no usable file (all were empty / hidden / too large)."""
    empty = [s["name"] for s in skipped if s.get("kind") == "empty"]
    big = [s for s in skipped if s.get("kind") == "too_large"]
    if empty:
        more = len(empty) - 1
        return core.ActionError(
            "empty_file", "Soubor %s je prázdný (0 B)%s. V KiCadu zkontroluj, že je vrstva při vykreslení "
            "zaškrtnutá, a exportuj znovu." % (empty[0], " (a %d další)" % more if more else ""), 400)
    if big:
        return core.ActionError("no_boards", "Žádná deska – nahrané soubory nejsou Gerber ani vrtání (%s). V KiCadu: "
                                "Soubor → Výrobní výstupy → Gerbery + Vrtací soubory."
                                % ", ".join("%s – %s" % (s["name"], s["reason"]) for s in big[:5]), 400)
    if skipped:
        return core.ActionError("no_files", "Nahrané soubory jsou jen skryté nebo záložní (%s) – vyber Gerbery "
                                "a vrtací soubory z KiCadu." % ", ".join(s["name"] for s in skipped[:5]), 400)
    return core.ActionError("no_files", "Nepřišel žádný soubor – vyber Gerbery a vrtací soubory z KiCadu.", 400)


@body_kind("multipart")
@handle_errors
async def add_boards(request):
    """POST /api/jobs/{id}/boards (multipart `files`): add the boards found in the upload.
    Optional fields (JQ-05): `mode` = new (default) | ask | fill | replace, `target` = board id.
    ask: when the files match a board already in the job (same project / file names, or they bring
    the roles an incomplete board lacks), nothing changes and the answer is 200 {"ok", "choice":
    {"matches": [...], "boards": [names]}} – the page asks and uploads again with fill / replace / new."""
    store: JobStore = request.app[JOBS_KEY]
    job_id = request.match_info["job_id"]
    store.get(job_id)  # 404 / 400 before reading the upload
    skipped: list = []
    fields, imp, items = await _read_import(request, store, skipped)
    try:
        mode = fields.get("mode") or "new"
        target = fields.get("target") or None
        if mode not in jobs_mod.IMPORT_MODES:
            raise core.ActionError("invalid_mode", "mode: new | ask | fill | replace.", 400)
        if mode in ("fill", "replace") and not target:
            raise core.ActionError("invalid_board_id", "Chybí deska (target), do které se soubory nahrají.", 400)
        if not items:
            raise _no_items_error(skipped)
        prepared = await _io(request, functools.partial(store.prepare_import, imp, items, skipped=skipped))
        if mode == "ask":
            matches = await _io(request, store.import_matches, job_id, prepared)
            if matches:
                return _json({"ok": True, "choice": {"matches": matches,
                                                     "boards": [pb["name"] for pb in prepared["boards"]]}})
            mode = "new"
        job = await _io(request, store.apply_import, job_id, prepared, mode, target)
    finally:
        await _io(request, store.remove_import_dir, imp)
    return _json(job, status=201)


@body_kind("json")
@handle_errors
async def delete_board(request):
    m = request.match_info
    return _json(await _io(request, request.app[JOBS_KEY].delete_board, m["job_id"], m["board_id"]))


@body_kind("json")
@handle_errors
async def rename_board(request):
    m = request.match_info
    body = await _body(request)
    return _json(request.app[JOBS_KEY].rename_board(m["job_id"], m["board_id"], body.get("name")))


@body_kind("json")
@handle_errors
async def set_board_copies(request):
    """POST /api/jobs/{id}/boards/{board_id}/copies {"count": N}: pieces of one design in the job."""
    m = request.match_info
    body = await _body(request)
    return _json(await _io(request, request.app[JOBS_KEY].set_copies, m["job_id"], m["board_id"], body.get("count")))


@body_kind("json")
@handle_errors
async def assign_roles(request):
    m = request.match_info
    body = await _body(request)
    return _json(await _io(request, request.app[JOBS_KEY].assign_roles, m["job_id"], m["board_id"],
                           body.get("assignments")))


@body_kind("json")
@handle_errors
async def set_layout(request):
    body = await _body(request)
    return _json(await _io(request, request.app[JOBS_KEY].set_layout, request.match_info["job_id"], body))


@body_kind("json")
@handle_errors
async def auto_layout(request):
    body = await _body(request)
    return _json(await _io(request, request.app[JOBS_KEY].auto_layout, request.match_info["job_id"], body))


@body_kind("json")
@handle_errors
async def set_options(request):
    body = await _body(request)
    return _json(request.app[JOBS_KEY].set_options(request.match_info["job_id"], body))


@body_kind("json")
@handle_errors
async def set_selection(request):
    """POST /api/jobs/{id}/selection {"tools"?, "drills_available"?, "options"?}: generation parameters
    saved on change (the job gets "outdated" when its G-code was generated with other ones)."""
    body = await _body(request)
    return _json(request.app[JOBS_KEY].set_selection(request.match_info["job_id"], body))


def _svg_response(path):
    # Built from untrusted Gerbers / G-code: shown via <img>; strict CSP + sandbox + nosniff anyway.
    return web.FileResponse(path, headers={
        "Content-Type": "image/svg+xml",
        "Content-Security-Policy": SVG_CSP,
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline",
        "Cache-Control": "no-store",
    })


def _int_param(value, field: str, default: int = 0, hi: int = 99) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise core.ActionError("invalid_" + field, "%s: celé číslo 0–%d." % (field, hi), 400)
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise core.ActionError("invalid_" + field, "%s: celé číslo 0–%d." % (field, hi), 400) from None
    if not 0 <= n <= hi or (isinstance(value, float) and not value.is_integer()):
        raise core.ActionError("invalid_" + field, "%s: celé číslo 0–%d." % (field, hi), 400)
    return n


@handle_errors
async def board_preview(request):
    m, q = request.match_info, request.query
    store: JobStore = request.app[JOBS_KEY]
    layers = store.parse_layers(q.get("layers"))
    mirror = core.validate_bool(q.get("mirror_back", "0"), "mirror_back")
    path = await _io(request, functools.partial(store.board_preview, m["job_id"], m["board_id"], layers, mirror))
    return _svg_response(path)


@handle_errors
async def board_info(request):
    m = request.match_info
    return _json(await _io(request, request.app[JOBS_KEY].board_info, m["job_id"], m["board_id"]))


@handle_errors
async def output_preview(request):
    n = _int_param(request.match_info["n"], "output")
    path = await _io(request, request.app[JOBS_KEY].output_preview, request.match_info["job_id"], n)
    return _svg_response(path)


@body_kind("json")
@handle_errors
async def clone_job(request):
    """POST /api/jobs/{id}/clone {"generate"?: bool, "params"?: {...}, "name"?} -> new job (201)."""
    store: JobStore = request.app[JOBS_KEY]
    body = await _body(request)
    if set(body) - {"generate", "params", "name"}:
        raise core.ActionError("invalid_clone", "Opakování jobu: generate, params, name.", 400)
    gen = core.validate_bool(body.get("generate", False), "generate")
    job = await _io(request, functools.partial(store.clone, request.match_info["job_id"], name=body.get("name"),
                                               created_by=request_user(request), params=body.get("params")))
    if gen and job["type"] == "pcb":
        selection = job.get("selection") or store.validate_generate({})
        try:
            job = _start_generation(request, job["id"], selection)
        except core.ActionError as e:  # the copy exists; tell why it is not generating
            job = dict(store.get(job["id"]), generate_error=e.to_dict())
    return _json(job, status=201)


@handle_errors
async def get_job(request):
    return _json(request.app[JOBS_KEY].get(request.match_info["job_id"]))


@body_kind("json")
@handle_errors
async def rename_job(request):
    body = await _body(request)
    return _json(request.app[JOBS_KEY].rename(request.match_info["job_id"], body.get("name")))


@body_kind("multipart")
@handle_errors
async def upload_board_file(request):
    """POST /api/jobs/{id}/boards/{board_id}/files/{role} (multipart `file`): replace / add the file of
    one role (front | back | outline | pth | npth) of one board."""
    store: JobStore = request.app[JOBS_KEY]
    m = request.match_info
    store.get(m["job_id"])  # 404 / 400 before reading the upload
    if m["role"] not in store.BOARD_FILE_ROLES:
        raise core.ActionError("invalid_role", "Role souboru: front | back | outline | pth | npth", 400)
    skipped: list = []
    _fields, imp, items = await _read_import(request, store, skipped)
    try:
        if not items and skipped:
            raise _no_items_error(skipped)
        if len(items) != 1:
            raise core.ActionError("invalid_upload", "Nahraj právě jeden soubor (pole 'file').", 400)
        it = items[0]
        job = await _io(request, store.replace_board_file, m["job_id"], m["board_id"], m["role"],
                        it["path"], it["name"], it["size"])
    finally:
        await _io(request, store.remove_import_dir, imp)
    return _json(job)


@body_kind("json")
@handle_errors
async def delete_job(request):
    snap = request.app[HUB_KEY].snapshot() or {}
    up = snap.get("upload") or {}
    active = up.get("file") if (snap.get("upload_in_progress") or up.get("state") == "uploading") else None
    await _io(request, functools.partial(request.app[JOBS_KEY].delete, request.match_info["job_id"],
                                         active_upload_file=active or None))
    return _json({"ok": True})


@body_kind("multipart")
@handle_errors
async def upload_input(request):
    store: JobStore = request.app[JOBS_KEY]
    job_id, role = request.match_info["job_id"], request.match_info["role"]
    try:
        reader = await request.multipart()
    except (ValueError, AssertionError):
        raise core.ActionError("invalid_upload", "Neplatný multipart požadavek.", 400) from None
    field = None
    parts = uploads.iter_parts(request, reader)  # `upload_ref` = a chunked upload
    async for part in parts:
        if part.name == "file":
            field = part
            break
        await part.release()
    if field is None:
        raise core.ActionError("invalid_upload", "Chybí pole 'file'.", 400)
    dest, original = store.input_target(job_id, role, field.filename)
    limit = store.input_limit(role)
    try:
        fd, tmp = tempfile.mkstemp(prefix=".upload-", suffix=".part", dir=dest.parent)  # unique temp name
    except FileNotFoundError:
        raise core.ActionError("job_not_found", "Job neexistuje.", 404) from None
    size = 0
    try:
        with os.fdopen(fd, "wb") as f:
            while True:
                chunk = await field.read_chunk(256 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise core.ActionError("too_large", "Soubor je větší než %d MB." % (limit // 2**20), 413)
                f.write(chunk)
        if size == 0:
            raise core.ActionError("empty_file", "Soubor je prázdný.", 400)
        # parse (worker thread) + move into place + record under the store lock (re-checks deleted /
        # generating job)
        res = await _io(request, functools.partial(store.register_input, job_id, role, dest, original, size, tmp=tmp))
    finally:
        try:
            os.remove(tmp)  # partial upload / refused file
        except OSError:
            pass
        await parts.aclose()  # removes the staged file of a used `upload_ref`
    if role == "drill":
        res["drill_suggestion"] = await _io(request, store.drill_suggestion, job_id)
    return _json(res)


@handle_errors
async def get_drills(request):
    return _json(request.app[JOBS_KEY].drill_suggestion(request.match_info["job_id"]))


@body_kind("json")
@handle_errors
async def generate(request):
    store: JobStore = request.app[JOBS_KEY]
    job_id = request.match_info["job_id"]
    selection = store.validate_generate(await _body(request))
    return _json(_start_generation(request, job_id, selection), status=202)


def _start_generation(request, job_id: str, selection: dict) -> dict:
    """begin_generate + background pcbcam worker; returns the job ("generating")."""
    store: JobStore = request.app[JOBS_KEY]
    job = store.begin_generate(job_id, selection)
    st = request.app[STATE_KEY]
    hub = request.app[HUB_KEY]
    loop = asyncio.get_running_loop()

    async def _bg():
        try:
            res = await loop.run_in_executor(st["gen_executor"], store.run_generate, job_id)
            hub.publish_event("job_generated", job_id=job_id, name=res.get("name"), status=res.get("status"))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - run_generate already set status "error" (best effort)
            log.exception("generation task failed")
            hub.publish_event("job_generated", job_id=job_id, name=job.get("name"), status="error")

    task = loop.create_task(_bg())
    st["tasks"].add(task)
    task.add_done_callback(st["tasks"].discard)
    return job


def _download_name(job: dict, ext: str) -> str:
    return core.sd_stem(job.get("name") or "job") + ext


def _attachment(path, filename, content_type="application/octet-stream"):
    return web.FileResponse(path, headers={
        "Content-Disposition": 'attachment; filename="%s"' % filename,
        "Content-Type": content_type,
        "Cache-Control": "no-store",
    })


@handle_errors
async def download_gcode(request):
    """GET /api/jobs/{id}/gcode[?output=n] and /api/jobs/{id}/outputs/{n}/gcode."""
    store = request.app[JOBS_KEY]
    job_id = request.match_info["job_id"]
    n = _int_param(request.match_info.get("n", request.query.get("output")), "output")
    job = store.get(job_id)
    suffix = ""
    if len(job.get("outputs") or []) > 1 and n < len(job["outputs"]):
        suffix = "_" + str(job["outputs"][n].get("side") or n + 1)
    return _attachment(store.gcode_path(job_id, n), _download_name(job, suffix + ".nc"), "text/plain; charset=utf-8")


@handle_errors
async def download_tools(request):
    store = request.app[JOBS_KEY]
    job_id = request.match_info["job_id"]
    job = store.get(job_id)
    return _attachment(store.tools_json_path(job_id), _download_name(job, "_tools.json"), "application/json")


@handle_errors
async def download_zip(request):
    store = request.app[JOBS_KEY]
    job_id = request.match_info["job_id"]
    job = store.get(job_id)
    path = await _io(request, store.zip_to_file, job_id)  # temp file, streamed, never fully in RAM
    try:
        resp = web.StreamResponse(headers={
            "Content-Type": "application/zip",
            "Content-Disposition": 'attachment; filename="%s"' % _download_name(job, ".zip"),
            "Content-Length": str(os.path.getsize(path)),
            "Cache-Control": "no-store",
        })
        await resp.prepare(request)
        with open(path, "rb") as f:
            while True:
                chunk = await _io(request, f.read, 256 * 1024)
                if not chunk:
                    break
                await resp.write(chunk)
        await resp.write_eof()
        return resp
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


@handle_errors
async def get_svg(request):
    path = request.app[JOBS_KEY].svg_path(request.match_info["job_id"], request.match_info["name"])
    # Shown only via <img> (scripts never run there); the strict CSP/sandbox also covers direct opening.
    return web.FileResponse(path, headers={
        "Content-Type": "image/svg+xml",
        "Content-Security-Policy": SVG_CSP,
        "Content-Disposition": "inline",
        "Cache-Control": "no-store",
    })


@body_kind("json")
@handle_errors
async def send_to_carvera(request):
    store: JobStore = request.app[JOBS_KEY]
    hub = request.app[HUB_KEY]
    adapter = request.app[ADAPTER_KEY]
    st = request.app[STATE_KEY]
    job_id = request.match_info["job_id"]
    body = await _body(request)
    output = _int_param(body.get("output"), "output")
    store.gcode_path(job_id, output)  # 404 if there is nothing to send
    core.check_upload_guard(hub.snapshot())  # fast pre-check; adapter re-checks on the Kivy thread
    lock: asyncio.Lock = st["send_lock"]
    if lock.locked():
        raise core.ActionError("upload_in_progress", "Už probíhá jiné odesílání, počkej.")
    async with lock:
        dest, name, info = await _io(request, store.stage_for_sd, job_id, output)
        entry = {"ts": time.time(), "file": name, "remote": "/sd/gcodes/" + name, "status": "uploading",
                 "size": info["size"], "sha256": info["sha256"], "output": output,
                 "program_rev": info.get("program_rev")}  # V6-01: which program version went to the SD
        if info.get("stock_plan"):
            entry["stock_plan"] = info["stock_plan"]  # reused stock: the run of this file records its areas
        try:
            store.record_upload(job_id, entry)
        except BaseException:
            store.drop_upload(job_id, name)  # removes the staged file
            raise
        try:
            res = await asyncio.get_running_loop().run_in_executor(None, adapter.upload_to_sd, str(dest))
        except BaseException as e:
            store.drop_upload(job_id, name)  # also removes the staged + history copies
            if isinstance(e, core.ActionError):
                raise
            log.exception("upload failed")
            raise core.ActionError("upload_failed", "Odeslání selhalo: %s" % e, 500) from None
    user = request_user(request)
    if request.get("relay"):
        log.info("relay SEND job=%s file=%s by=%s", job_id, name, _who(user))
    try:
        rec = await _io(request, store.mark_uploaded, job_id, name, user, feedback.now_iso())
        hub.set_last_upload(rec)
    except Exception:  # noqa: BLE001 - the upload itself is running; bookkeeping must not fail it
        log.exception("could not record who uploaded %s", name)
    hub.publish_event("upload_started", job_id=job_id, file=name, remote=entry["remote"],
                      by=user)
    res.update(ok=True, file=name, remote=entry["remote"], output=output,
               message="Soubor %s se nahrává do Carvery; po dokončení bude vybraný v Controlleru — spusť úlohu tam." % name)
    return _json(res)


# ------------------------------------------------------------------ stock evidence (cuprextit)
@handle_errors
async def list_stocks(request):
    """GET /api/stocks -> {"stocks": [...], "default_size": {"w", "h", "t"}} (active first, newest first)."""
    stocks = request.app[JOBS_KEY].stocks
    return _json({"stocks": await _io(request, stocks.list), "default_size": stocks.default_size()})


@body_kind("json")
@handle_errors
async def create_stock(request):
    """POST /api/stocks {"name"?, "w", "h", "t"?} – a piece of stock entered by hand."""
    body = await _body(request)
    return _json(await _io(request, request.app[JOBS_KEY].stocks.create, body, request_user(request)), status=201)


@body_kind("json")
@handle_errors
async def update_stock(request):
    """POST /api/stocks/{id} {"name"?, "status"?: "active"|"retired"} (retired = a new piece was glued on)."""
    body = await _body(request)
    return _json(await _io(request, request.app[JOBS_KEY].stocks.update, request.match_info["stock_id"], body))


@body_kind("json")
@handle_errors
async def delete_stock(request):
    await _io(request, request.app[JOBS_KEY].stocks.delete, request.match_info["stock_id"])
    return _json({"ok": True})


@body_kind("json")
@handle_errors
async def set_stock_area(request):
    """POST /api/stocks/{id}/areas/{area_id} {"status": "used"|"maybe"} – confirm a possibly used area."""
    body = await _body(request)
    m = request.match_info
    return _json(await _io(request, request.app[JOBS_KEY].stocks.set_area, m["stock_id"], m["area_id"],
                           body.get("status")))


@body_kind("json")
@handle_errors
async def delete_stock_area(request):
    """DELETE /api/stocks/{id}/areas/{area_id} – the area is free after all."""
    m = request.match_info
    return _json(await _io(request, request.app[JOBS_KEY].stocks.remove_area, m["stock_id"], m["area_id"]))


def stock_run_listener(jobs: JobStore):
    """Hub listener: the end of a machine run (history `history_run_ended`) updates the stock evidence
    (jobs.on_run_ended) in a short worker thread – the hub calls listeners on the producer thread."""

    def on_event(ev: dict) -> None:
        if ev.get("type") != "history_run_ended" or not isinstance(ev.get("run"), dict):
            return
        threading.Thread(target=jobs.on_run_ended, args=(ev["run"],), name="stock-run", daemon=True).start()

    return on_event


# ------------------------------------------------------------------ tool library
@handle_errors
async def get_library(request):
    lib: LibraryService = request.app[JOBS_KEY].library
    try:
        return _json(lib.as_dict())
    except Exception as e:  # invalid file edited by hand
        raise core.ActionError("library_error", str(e), 500) from None


@body_kind("json")
@handle_errors
async def add_tool(request):
    return _json(request.app[JOBS_KEY].library.add(await _body(request)), status=201)


@body_kind("json")
@handle_errors
async def update_tool(request):
    return _json(request.app[JOBS_KEY].library.update(request.match_info["tool_id"], await _body(request)))


@body_kind("json")
@handle_errors
async def delete_tool(request):
    return _json(request.app[JOBS_KEY].library.remove(request.match_info["tool_id"]))


@body_kind("json")
@handle_errors
async def set_defaults(request):
    body = await _body(request)
    return _json(request.app[JOBS_KEY].library.set_defaults(body))


# ------------------------------------------------------------------ bug reports
@body_kind("json")
@handle_errors
async def create_bugreport(request):
    """Old „Nahlásit problém“ endpoint (kept for compatibility). With a known user (X-CW-User) the
    report is also listed on the „Chyby a nápady“ board as a bug item linked to the folder."""
    store: BugReportStore = request.app[BUGREPORTS_KEY]
    user = request_user(request)
    req = store.validate(await _body(request), author=user)
    req["via_relay"] = bool(request.get("relay"))
    item = None
    if user is not None:
        title = next((ln.strip() for ln in req["description"].splitlines() if ln.strip()), "")
        title = feedback.clean_line(title)[: feedback.MAX_TITLE] or "Hlášení problému"
        try:
            item = await _io(request, functools.partial(
                request.app[FEEDBACK_KEY].create, "bug", title, req["description"][: feedback.MAX_DESCRIPTION], user))
            req["feedback_id"] = item["id"]
        except Exception:  # noqa: BLE001 - the diagnostic report matters more than the board item
            log.exception("could not create a feedback item for the bug report")
    res = await _run_bugreport(request, req)
    if item is not None:
        try:
            await _io(request, request.app[FEEDBACK_KEY].set_bugreport, item["id"], res["name"])
        except Exception:  # noqa: BLE001
            log.exception("could not link bug report %s to feedback %s", res["name"], item["id"])
    log.info("bug report created: %s", res["name"])
    return _json({"ok": True, "name": res["name"], "files": res["files"],
                  "feedback_id": item["id"] if item else None,
                  "message": "Uloženo do bugreports/%s — řekni Claudovi: ‚oprav bugreport %s‘" % (res["name"], res["name"])},
                 status=201)


async def _run_bugreport(request, req: dict) -> dict:
    """BugReportStore.create in a worker thread, one at a time (unique names, bounded disk/CPU use)."""
    store: BugReportStore = request.app[BUGREPORTS_KEY]
    lock: asyncio.Lock = request.app[STATE_KEY]["bugreport_lock"]
    async with lock:
        return await asyncio.get_running_loop().run_in_executor(None, lambda: store.create(
            req, hub=request.app[HUB_KEY], jobs=request.app[JOBS_KEY], adapter=request.app[ADAPTER_KEY],
            user_agent=request.headers.get("User-Agent", ""),
            secret=request.app[security.SECURITY_KEY].csrf_token))


@handle_errors
async def list_bugreports(request):
    store: BugReportStore = request.app[BUGREPORTS_KEY]
    return _json(await asyncio.get_running_loop().run_in_executor(None, store.list))


# ------------------------------------------------------------------ „Chyby a nápady“ (feedback board)
async def _feedback_body(request) -> dict:
    if request.content_length is not None and request.content_length > MAX_FEEDBACK_BODY:
        raise FeedbackError("too_large", "Požadavek je moc velký.", 413)
    try:
        return await _body(request)
    except FeedbackError:
        raise
    except core.ActionError as e:
        raise FeedbackError(e.code, e.message, e.status) from None


async def get_feedback_list(request):
    fb: FeedbackStore = request.app[FEEDBACK_KEY]
    q = request.query
    return _json(await _io(request, functools.partial(fb.list, q.get("kind") or None, q.get("status") or None,
                                                      request_user(request))))


async def get_feedback_item(request):
    item = await _io(request, request.app[FEEDBACK_KEY].get, request.match_info["item_id"])
    return _json(feedback.with_voted(item, request_user(request)))


@body_kind("json")
async def create_feedback(request):
    fb: FeedbackStore = request.app[FEEDBACK_KEY]
    user = _require_user(request)
    body = await _feedback_body(request)
    req = fb.validate_new(body)
    item = await _io(request, functools.partial(fb.create, req["kind"], req["title"], req["description"], user))
    log.info("feedback %s created (%s) by %s", item["id"], item["kind"], _who(user))
    if item["kind"] == "bug":
        try:
            req = request.app[BUGREPORTS_KEY].for_feedback(item, body.get("client"))
            req["via_relay"] = bool(request.get("relay"))
            res = await _run_bugreport(request, req)
            item = await _io(request, fb.set_bugreport, item["id"], res["name"])
            log.info("bug report %s attached to feedback %s", res["name"], item["id"])
        except Exception:  # noqa: BLE001 - the item is saved; diagnostics are best effort
            log.exception("diagnostic bug report for feedback %s failed", item["id"])
    return _json(feedback.with_voted(item, user), status=201)


@body_kind("json")
async def vote_feedback(request):
    user = _require_user(request)
    await _feedback_body(request)
    item = await _io(request, request.app[FEEDBACK_KEY].toggle_vote, request.match_info["item_id"], user)
    return _json(feedback.with_voted(item, user))


@body_kind("json")
async def comment_feedback(request):
    user = _require_user(request)
    body = await _feedback_body(request)
    item = await _io(request, request.app[FEEDBACK_KEY].add_comment, request.match_info["item_id"], user,
                     body.get("text"))
    return _json(feedback.with_voted(item, user), status=201)


@body_kind("json")
async def status_feedback(request):
    user = _require_user(request)
    body = await _feedback_body(request)
    item = await _io(request, functools.partial(request.app[FEEDBACK_KEY].set_status, request.match_info["item_id"],
                                                user, body.get("status"), body.get("note")))
    return _json(feedback.with_voted(item, user))


# ------------------------------------------------------------------ fake mode
@body_kind("json")
@handle_errors
async def post_fake_scenario(request):
    body = await _body(request)
    return _json(request.app[ADAPTER_KEY].set_scenario(str(body.get("name", ""))))


# ------------------------------------------------------------------ app
def create_app(hub: core.Hub, adapter, *, jobs: JobStore | None = None,
               security_cfg: security.SecurityConfig | None = None,
               bugreports: BugReportStore | None = None, feedback_store: FeedbackStore | None = None) -> web.Application:
    """`security_cfg` defaults to localhost-only (127.0.0.1:8765); `bugreports` to carvera_web/bugreports;
    `feedback_store` to carvera_web/feedback."""
    app = web.Application(client_max_size=4 * 1024 * 1024)  # JSON bodies; file uploads are streamed
    security.install(app, security_cfg or security.SecurityConfig.for_bind("127.0.0.1", 8765))
    jobs = jobs or JobStore()
    hub.add_listener(jobs.on_hub_event)
    stock_listener = stock_run_listener(jobs)
    hub.add_listener(stock_listener)
    app[HUB_KEY] = hub
    app[ADAPTER_KEY] = adapter
    app[JOBS_KEY] = jobs
    app[BUGREPORTS_KEY] = bugreports or BugReportStore()
    app[FEEDBACK_KEY] = feedback_store or FeedbackStore()
    try:
        hub.set_last_upload(jobs.last_upload())  # "who works on the Carvera" survives a restart
    except Exception:  # noqa: BLE001
        log.exception("could not load the last upload record")
    app[STATE_KEY] = {
        "bugreport_lock": asyncio.Lock(),
        "gen_executor": concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="pcbcam"),
        "io_executor": concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="web-io"),
        "tasks": set(),
        "send_lock": asyncio.Lock(),
    }
    r = app.router
    r.add_get("/", index)
    r.add_get("/favicon.ico", favicon)
    r.add_get("/api/info", get_info)
    r.add_get("/api/health", get_health)
    r.add_get("/api/state", get_state)
    r.add_get("/api/events", sse)
    r.add_get("/api/events/recent", get_recent_events)
    r.add_get("/api/csrf", get_csrf)
    r.add_get("/api/jobs", list_jobs)
    r.add_post("/api/jobs", create_job)
    r.add_post("/api/jobs/sample", create_sample_job)
    r.add_get("/api/jobs/{job_id}", get_job)
    r.add_delete("/api/jobs/{job_id}", delete_job)
    r.add_post("/api/jobs/{job_id}/rename", rename_job)
    r.add_post("/api/jobs/{job_id}/files/{role}", upload_input)
    r.add_get("/api/jobs/{job_id}/drills", get_drills)
    r.add_post("/api/jobs/{job_id}/generate", generate)
    r.add_post("/api/jobs/{job_id}/send", send_to_carvera)
    r.add_get("/api/jobs/{job_id}/gcode", download_gcode)
    r.add_get("/api/jobs/{job_id}/tools.json", download_tools)
    r.add_get("/api/jobs/{job_id}/zip", download_zip)
    r.add_get("/api/jobs/{job_id}/svg/{name}", get_svg)
    r.add_post("/api/jobs/{job_id}/boards", add_boards)
    r.add_delete("/api/jobs/{job_id}/boards/{board_id}", delete_board)
    r.add_post("/api/jobs/{job_id}/boards/{board_id}/roles", assign_roles)
    r.add_post("/api/jobs/{job_id}/boards/{board_id}/rename", rename_board)
    r.add_post("/api/jobs/{job_id}/boards/{board_id}/copies", set_board_copies)
    r.add_post("/api/jobs/{job_id}/boards/{board_id}/files/{role}", upload_board_file)
    r.add_get("/api/jobs/{job_id}/boards/{board_id}/preview.svg", board_preview)
    r.add_get("/api/jobs/{job_id}/boards/{board_id}/info", board_info)
    r.add_post("/api/jobs/{job_id}/layout", set_layout)
    r.add_post("/api/jobs/{job_id}/layout/auto", auto_layout)
    r.add_post("/api/jobs/{job_id}/options", set_options)
    r.add_post("/api/jobs/{job_id}/selection", set_selection)
    r.add_get("/api/jobs/{job_id}/outputs/{n}/preview.svg", output_preview)
    r.add_get("/api/jobs/{job_id}/outputs/{n}/gcode", download_gcode)
    r.add_post("/api/jobs/{job_id}/clone", clone_job)
    r.add_get("/api/stocks", list_stocks)
    r.add_post("/api/stocks", create_stock)
    r.add_post("/api/stocks/{stock_id}", update_stock)
    r.add_delete("/api/stocks/{stock_id}", delete_stock)
    r.add_post("/api/stocks/{stock_id}/areas/{area_id}", set_stock_area)
    r.add_delete("/api/stocks/{stock_id}/areas/{area_id}", delete_stock_area)
    r.add_get("/api/library", get_library)
    r.add_post("/api/library/tools", add_tool)
    r.add_put("/api/library/tools/{tool_id}", update_tool)
    r.add_delete("/api/library/tools/{tool_id}", delete_tool)
    r.add_put("/api/library/defaults", set_defaults)
    r.add_post("/api/bugreport", create_bugreport)
    r.add_get("/api/bugreports", list_bugreports)
    r.add_get("/api/feedback", handle_errors(get_feedback_list))
    r.add_post("/api/feedback", handle_errors(create_feedback))
    r.add_get("/api/feedback/{item_id}", handle_errors(get_feedback_item))
    r.add_post("/api/feedback/{item_id}/vote", handle_errors(vote_feedback))
    r.add_post("/api/feedback/{item_id}/comments", handle_errors(comment_feedback))
    r.add_post("/api/feedback/{item_id}/status", handle_errors(status_feedback))
    if hasattr(adapter, "set_scenario"):
        r.add_post("/api/fake/scenario", post_fake_scenario)
    history.setup_routes(app)  # GET /api/history, /api/stats (reads HUB_KEY / JOBS_KEY)
    uploads.setup_routes(app, jobs.root)  # POST/PUT/DELETE /api/uploads[/{id}] (chunked uploads)
    r.add_static("/static/", STATIC_DIR)

    async def _static_no_cache(request, response):
        # browsers must revalidate app.js / style.css after a deploy or restart (no stale frontend)
        if request.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"

    app.on_response_prepare.append(_static_no_cache)

    async def _on_startup(app):
        hub.attach_loop(asyncio.get_running_loop())

    async def _on_shutdown(app):
        hub.close_subscribers()  # SSE streams end -> no wait for open connections
        for t in list(app[STATE_KEY]["tasks"]):
            t.cancel()

    async def _on_cleanup(app):
        hub.remove_listener(jobs.on_hub_event)
        hub.remove_listener(stock_listener)
        app[STATE_KEY]["gen_executor"].shutdown(wait=False, cancel_futures=True)
        app[STATE_KEY]["io_executor"].shutdown(wait=False, cancel_futures=True)

    app.on_startup.append(_on_startup)
    app.on_shutdown.append(_on_shutdown)
    app.on_cleanup.append(_on_cleanup)
    return app


def startup_warning(host: str) -> str | None:
    if security.is_loopback(host):
        return None
    return (
        "\n" + "!" * 78 + "\n"
        "!! carvera_web poslouchá na %s – web NEMÁ PŘIHLÁŠENÍ. Kdokoli v síti může nahrávat\n"
        "!! a mazat joby, měnit knihovnu nástrojů a posílat soubory do Carvery. Jen v důvěryhodné síti.\n"
        "!! Notifikace prohlížeče přes obyčejné HTTP v LAN nefungují (jen banner + zvuk).\n" % host
        + "!" * 78
    )


class WebServerThread:
    """Runs the aiohttp app on its own asyncio loop in a daemon thread."""

    def __init__(self, app: web.Application, host: str, port: int):
        self.app, self.host, self.port = app, host, port
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, name="carvera-web", daemon=True)
        self.started = threading.Event()
        self.error: BaseException | None = None
        self._runner: web.AppRunner | None = None

    def _run(self):
        asyncio.set_event_loop(self.loop)
        logsetup.install_asyncio_handler(self.loop)
        try:
            # short shutdown_timeout: SSE streams are closed in on_shutdown, nothing else is long-lived
            self._runner = web.AppRunner(self.app, handle_signals=False, shutdown_timeout=1.0)
            self.loop.run_until_complete(self._runner.setup())
            site = web.TCPSite(self._runner, self.host, self.port)
            self.loop.run_until_complete(site.start())
            log.info("carvera_web listening on http://%s:%s", self.host, self.port)
            print("carvera_web: http://%s:%s" % (self.host, self.port), flush=True)
            warn = startup_warning(self.host)
            if warn:
                print(warn, flush=True)
        except BaseException as e:  # noqa: BLE001
            self.error = e
            log.exception("web server failed to start")
            self.started.set()
            return
        self.started.set()
        self.loop.run_forever()
        self.loop.run_until_complete(self._runner.cleanup())
        self.loop.close()

    def start(self, timeout: float = 5.0):
        self.thread.start()
        self.started.wait(timeout)
        if self.error:
            raise self.error
        return self

    def stop(self, timeout: float = 3.0):
        if self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(timeout)
