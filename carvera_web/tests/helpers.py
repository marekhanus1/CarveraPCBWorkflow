"""Test helpers: build the app (fake or "normal" adapter) and talk to it over real HTTP."""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import time
from pathlib import Path
from urllib.parse import quote

from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer

from carvera_web import core, security
from carvera_web.bugreport import BugReportStore
from carvera_web.fake_adapter import FakeAdapter
from carvera_web.feedback import FeedbackStore
from carvera_web.jobs import DEFAULT_LIBRARY_PATH, JobStore, LibraryService
from carvera_web.server import create_app

REPO = Path(__file__).resolve().parents[2]
DATA = REPO / "tests" / "data"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class StubAdapter:
    """Same interface as adapter.KivyControllerAdapter (no set_scenario -> 'normal' app)."""

    controller_version = "2.3.0-stub"

    def __init__(self):
        self.calls = []

    def upload_to_sd(self, path, timeout=5.0):
        self.calls.append(path)
        name = Path(path).name
        return {"ok": True, "remote_dir": "/sd/gcodes", "remote": "/sd/gcodes/" + name, "file": name}


class Env:
    """App + client on 127.0.0.1:<free port>; library is a temp copy of the repo tool_library.json.
    `relay_secret`: "auto" = a fresh secret (relay_headers() then act like the uplink agent), None = no relay.
    `lan_host`: simulate a hub bound to that LAN address (allowlist as for `--host <lan_host>`); headers()
    then send Host/Origin of the LAN address like a browser on another computer in the LAN."""

    def __init__(self, tmp_path, fake=True, relay_secret="auto", uplink=None, lan_host=None):
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.port = free_port()
        self.hub = core.Hub()
        lib = tmp_path / "tool_library.json"
        shutil.copyfile(DEFAULT_LIBRARY_PATH, lib)
        self.store = JobStore(str(tmp_path / "jobs"), LibraryService(str(lib)))
        self.adapter = FakeAdapter(self.hub, upload_delay=0.0) if fake else StubAdapter()
        self.relay_secret = security.new_relay_secret() if relay_secret == "auto" else relay_secret
        if lan_host:
            self.sec = security.SecurityConfig(
                security.build_allowed_hosts(lan_host, self.port, discover=lambda: {lan_host}),
                relay_secret=self.relay_secret)
        else:
            self.sec = security.SecurityConfig.for_bind("127.0.0.1", self.port, relay_secret=self.relay_secret)
        self.host_header = "%s:%d" % (lan_host, self.port) if lan_host else None
        self.bugreports = BugReportStore(str(tmp_path / "bugreports"), log_file_fn=lambda: None)
        self.feedback = FeedbackStore(str(tmp_path / "feedback"))
        self.app = create_app(self.hub, self.adapter, jobs=self.store, security_cfg=self.sec,
                              bugreports=self.bugreports, feedback_store=self.feedback)
        if uplink is not None:
            from carvera_web import server

            self.app[server.UPLINK_KEY] = uplink
        self.origin = "http://%s" % (self.host_header or "127.0.0.1:%d" % self.port)
        self.client = None

    def set_idle_connected(self):
        if isinstance(self.adapter, FakeAdapter):
            self.adapter.step(0)
        else:
            self.hub.publish({"ready": True, "connected": True, "state": "Idle", "playing": False, "busy": False})

    async def __aenter__(self):
        self.client = TestClient(TestServer(self.app, host="127.0.0.1", port=self.port))
        await self.client.start_server()
        return self

    async def __aexit__(self, *exc):
        await self.client.close()

    def headers(self, json_body=True, **extra):
        h = {"Origin": self.origin, "X-CSRF-Token": self.sec.csrf_token}
        if self.host_header:
            h["Host"] = self.host_header
        if json_body:
            h["Content-Type"] = "application/json"
        h.update(extra)
        return h

    def relay_headers(self, user=None, json_body=True, secret=None, **extra):
        """Headers of a request forwarded by the uplink agent: CSRF headers + X-CW-Relay (+ X-CW-Relay-User
        when `user` = {"email", "name"?} is given)."""
        h = self.headers(json_body=json_body)
        h["X-CW-Relay"] = secret if secret is not None else self.relay_secret
        if user is not None:
            h["X-CW-Relay-User"] = quote(json.dumps(user, ensure_ascii=False), safe="")
        h.update(extra)
        return h

    async def call(self, method, path, body=None, expect=200, headers=None):
        h = headers if headers is not None else self.headers()
        data = None if method == "GET" else json.dumps(body if body is not None else {})
        r = await self.client.request(method, path, data=data, headers=h)
        j = await r.json()
        assert r.status == expect, (r.status, j)
        return j

    async def get(self, path, expect=200):
        r = await self.client.get(path)
        assert r.status == expect, (r.status, await r.text())
        return r

    async def upload(self, job_id, role, file_path, filename=None, expect=200):
        fd = FormData()
        fd.add_field("file", Path(file_path).read_bytes(), filename=filename or Path(file_path).name)
        r = await self.client.post("/api/jobs/%s/files/%s" % (job_id, role), data=fd,
                                   headers=self.headers(json_body=False))
        j = await r.json()
        assert r.status == expect, (r.status, j)
        return j

    async def post_files(self, path, files, fields=None, expect=201, headers=None):
        """Multipart POST: `files` = [(content bytes | Path, filename)] sent as repeated `files` fields
        (a folder upload sends the relative path as the file name)."""
        fd = FormData(default_to_multipart=True)
        for k, v in (fields or {}).items():
            fd.add_field(k, str(v))
        for content, filename in files:
            data = Path(content).read_bytes() if isinstance(content, Path) else content
            fd.add_field("files", data, filename=filename, content_type="application/octet-stream")
        r = await self.client.post(path, data=fd, headers=headers if headers is not None else self.headers(json_body=False))
        j = await r.json()
        assert r.status == expect, (r.status, j)
        return j

    async def wait_generated(self, job_id, timeout=60):
        t0 = time.time()
        while time.time() - t0 < timeout:
            j = await self.call("GET", "/api/jobs/" + job_id)
            if j["status"] != "generating":
                return j
            await asyncio.sleep(0.2)
        raise AssertionError("generation did not finish")


def run(coro):
    return asyncio.run(coro)
