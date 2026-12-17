"""aiohttp web server: JSON API, Server-Sent Events, static frontend.

The web is a HUB: read-only machine status + notifications, jobs/projects (PCB generation via
pcbcam, plain G-code), tool library, and one machine-affecting action: "send to Carvera"
(upload to /sd/gcodes via the Controller). Talks to `core`, `jobs` and an adapter exposing
`upload_to_sd(path)`. All state-changing requests pass `security.security_middleware`.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import functools
import json
import logging
import os
import tempfile
import threading
import time

from aiohttp import web

from . import core, logsetup, security
from .bugreport import BugReportStore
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
    """Run blocking disk work (copies, hashing, parsing, rmtree, listing) off the event loop."""
    return await asyncio.get_running_loop().run_in_executor(request.app[STATE_KEY]["io_executor"], fn, *args)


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
async def index(request):
    cfg = request.app[security.SECURITY_KEY]
    with open(os.path.join(STATIC_DIR, "index.html"), encoding="utf-8") as f:
        html = f.read().replace(CSRF_PLACEHOLDER, cfg.csrf_token)
    return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})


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


async def get_info(request):
    """Versions, mode and limits. No absolute filesystem paths (only base names)."""
    import shutil as _sh

    from .jobs import pcbcam

    adapter = request.app[ADAPTER_KEY]
    return _json({
        "fake": hasattr(adapter, "set_scenario"),
        "scenarios": list(getattr(adapter, "scenarios", ())) if hasattr(adapter, "set_scenario") else [],
        "controller_version": getattr(adapter, "controller_version", "fake"),
        "boot": request.app[HUB_KEY].boot,
        "pcb2gcode": _basename(_sh.which(pcbcam.job.PCB2GCODE_BIN)),
        "library_path": _basename(request.app[JOBS_KEY].library.path),
        "limits": {"gcode_mb": core.MAX_GCODE_BYTES // 2**20, "gerber_mb": core.MAX_GERBER_BYTES // 2**20},
        # lets the page preview core.sd_stem() while the user types a job name
        "sd_translit": core._TRANSLIT,
        "log_file": _basename(logsetup.current_log_file()),
        "bugreports_dir": _basename(request.app[BUGREPORTS_KEY].root),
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
    return _json(await _io(request, request.app[JOBS_KEY].list))


@body_kind("json")
@handle_errors
async def create_job(request):
    body = await _body(request)
    auto = core.validate_bool(body.get("auto_name", False), "auto_name")
    job = request.app[JOBS_KEY].create(body.get("name"), body.get("type", "pcb"), auto_name=auto)
    return _json(job, status=201)


@handle_errors
async def get_job(request):
    return _json(request.app[JOBS_KEY].get(request.match_info["job_id"]))


@body_kind("json")
@handle_errors
async def rename_job(request):
    body = await _body(request)
    return _json(request.app[JOBS_KEY].rename(request.match_info["job_id"], body.get("name")))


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
    reader = await request.multipart()
    field = None
    async for part in reader:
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
    return _json(job, status=202)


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
    store = request.app[JOBS_KEY]
    job_id = request.match_info["job_id"]
    job = store.get(job_id)
    return _attachment(store.gcode_path(job_id), _download_name(job, ".nc"), "text/plain; charset=utf-8")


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
    store.gcode_path(job_id)  # 404 if there is nothing to send
    core.check_upload_guard(hub.snapshot())  # fast pre-check; adapter re-checks on the Kivy thread
    lock: asyncio.Lock = st["send_lock"]
    if lock.locked():
        raise core.ActionError("upload_in_progress", "Už probíhá jiné odesílání, počkej.")
    async with lock:
        dest, name, info = await _io(request, store.stage_for_sd, job_id)
        entry = {"ts": time.time(), "file": name, "remote": "/sd/gcodes/" + name, "status": "uploading",
                 "size": info["size"], "sha256": info["sha256"]}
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
    hub.publish_event("upload_started", job_id=job_id, file=name, remote=entry["remote"])
    res.update(ok=True, file=name, remote=entry["remote"],
               message="Soubor %s se nahrává do Carvery; po dokončení bude vybraný v Controlleru — spusť úlohu tam." % name)
    return _json(res)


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
    store: BugReportStore = request.app[BUGREPORTS_KEY]
    req = store.validate(await _body(request))
    lock: asyncio.Lock = request.app[STATE_KEY]["bugreport_lock"]
    async with lock:  # one at a time (unique folder names, bounded disk/CPU use)
        res = await asyncio.get_running_loop().run_in_executor(None, lambda: store.create(
            req, hub=request.app[HUB_KEY], jobs=request.app[JOBS_KEY], adapter=request.app[ADAPTER_KEY],
            user_agent=request.headers.get("User-Agent", ""),
            secret=request.app[security.SECURITY_KEY].csrf_token))
    log.info("bug report created: %s", res["name"])
    return _json({"ok": True, "name": res["name"], "files": res["files"],
                  "message": "Uloženo do bugreports/%s — řekni Claudovi: ‚oprav bugreport %s‘" % (res["name"], res["name"])},
                 status=201)


@handle_errors
async def list_bugreports(request):
    store: BugReportStore = request.app[BUGREPORTS_KEY]
    return _json(await asyncio.get_running_loop().run_in_executor(None, store.list))


# ------------------------------------------------------------------ fake mode
@body_kind("json")
@handle_errors
async def post_fake_scenario(request):
    body = await _body(request)
    return _json(request.app[ADAPTER_KEY].set_scenario(str(body.get("name", ""))))


# ------------------------------------------------------------------ app
def create_app(hub: core.Hub, adapter, *, jobs: JobStore | None = None,
               security_cfg: security.SecurityConfig | None = None,
               bugreports: BugReportStore | None = None) -> web.Application:
    """`security_cfg` defaults to localhost-only (127.0.0.1:8765); `bugreports` to carvera_web/bugreports."""
    app = web.Application(client_max_size=4 * 1024 * 1024)  # JSON bodies; file uploads are streamed
    security.install(app, security_cfg or security.SecurityConfig.for_bind("127.0.0.1", 8765))
    jobs = jobs or JobStore()
    hub.add_listener(jobs.on_hub_event)
    app[HUB_KEY] = hub
    app[ADAPTER_KEY] = adapter
    app[JOBS_KEY] = jobs
    app[BUGREPORTS_KEY] = bugreports or BugReportStore()
    app[STATE_KEY] = {
        "bugreport_lock": asyncio.Lock(),
        "gen_executor": concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="pcbcam"),
        "io_executor": concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="web-io"),
        "tasks": set(),
        "send_lock": asyncio.Lock(),
    }
    r = app.router
    r.add_get("/", index)
    r.add_get("/api/info", get_info)
    r.add_get("/api/state", get_state)
    r.add_get("/api/events", sse)
    r.add_get("/api/events/recent", get_recent_events)
    r.add_get("/api/csrf", get_csrf)
    r.add_get("/api/jobs", list_jobs)
    r.add_post("/api/jobs", create_job)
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
    r.add_get("/api/library", get_library)
    r.add_post("/api/library/tools", add_tool)
    r.add_put("/api/library/tools/{tool_id}", update_tool)
    r.add_delete("/api/library/tools/{tool_id}", delete_tool)
    r.add_put("/api/library/defaults", set_defaults)
    r.add_post("/api/bugreport", create_bugreport)
    r.add_get("/api/bugreports", list_bugreports)
    if hasattr(adapter, "set_scenario"):
        r.add_post("/api/fake/scenario", post_fake_scenario)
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
