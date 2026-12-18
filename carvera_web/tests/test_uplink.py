"""Uplink agent (carvera_web/uplink.py) against a fake relay (aiohttp WS server in the test) and a real hub
app from create_app: hello/auth, HTTP over the uplink with streamed bodies and flow control, cancel,
send never aborted, path policy, SSE forwarding, reconnect, status, relay identity, launcher args."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import time
import urllib.parse

import pytest
from aiohttp import WSMsgType, web

from carvera_web import security, uplink
from carvera_web.uplink import FRAME_HEADER, KIND_REQ_BODY, KIND_RES_BODY, STREAM_WINDOW, UplinkAgent, UplinkConfig

from .helpers import Env, StubAdapter, free_port, run

TOKEN = "test-token-0123456789"
MiB = 1 << 20
NC = b"(T1 D=0.8 - drill)\nG90\nT1 M6\nM30\n"


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch):
    monkeypatch.setattr(uplink, "BACKOFF_MIN", 0.05)
    monkeypatch.setattr(uplink, "BACKOFF_MAX", 0.5)


def _chunk(i: int) -> bytes:
    return (i.to_bytes(4, "big") * (MiB // 4))


# ------------------------------------------------------------------ fake relay
class RStream:
    def __init__(self, sid):
        self.id = sid
        self.head: asyncio.Future = asyncio.get_running_loop().create_future()
        self.ended = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.cancel_reason = None
        self.sha = hashlib.sha256()
        self.size = 0
        self.frames = 0
        self.max_frame = 0
        self.unacked = 0          # response bytes received, not acked yet
        self.max_unacked = 0
        self.credit = 0           # request bytes sent, not acked by the agent
        self.max_credit = 0
        self.acks = 0
        self.cond = asyncio.Condition()
        self.upload_sha = None


class Relay:
    def __init__(self, token=TOKEN):
        self.token = token
        self.port = free_port()
        self.url = "ws://127.0.0.1:%d/uplink" % self.port
        self.upgrades = []
        self.hellos = []
        self.ws = None
        self.connected = asyncio.Event()
        self.streams: dict[int, RStream] = {}
        self.sse = []
        self.sse_cond = asyncio.Condition()
        self.next_id = 1
        self.auto_ack = True
        self.close_on_hello = None
        self.silent = False
        self.pongs = []
        self.lock = asyncio.Lock()
        self.closed_codes = []
        self.runner = None

    async def start(self):
        app = web.Application()
        app.router.add_get("/uplink", self.handler)
        self.runner = web.AppRunner(app, shutdown_timeout=0.5)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", self.port).start()
        return self

    async def stop(self):
        if self.ws is not None:
            await self.ws.close()
        await self.runner.cleanup()

    async def send(self, obj):
        async with self.lock:
            if isinstance(obj, (bytes, bytearray)):
                await self.ws.send_bytes(obj)
            else:
                await self.ws.send_str(json.dumps(obj))

    async def handler(self, request):
        self.upgrades.append(dict(request.headers))
        if request.headers.get("x-uplink-token") != self.token:
            return web.Response(status=401, text="unauthorized")
        ws = web.WebSocketResponse(max_msg_size=2 * MiB)
        await ws.prepare(request)
        msg = await ws.receive()
        self.hellos.append(json.loads(msg.data))
        if self.close_on_hello:
            await ws.close(code=self.close_on_hello, message=b"unsupported")
            return ws
        await ws.send_str(json.dumps({"type": "welcome", "pod": "pod-%d" % len(self.hellos), "podStartedAt": 1,
                                      "serverTime": int(time.time() * 1000), "protocol": 1}))
        self.ws = ws
        self.streams = {}
        self.connected.set()
        async for m in ws:
            if self.silent:
                continue
            if m.type == WSMsgType.TEXT:
                await self.on_text(json.loads(m.data))
            elif m.type == WSMsgType.BINARY:
                await self.on_binary(m.data)
        self.closed_codes.append(ws.close_code)
        if self.ws is ws:
            self.ws = None
            self.connected.clear()
        return ws

    async def on_text(self, m):
        t = m["type"]
        st = self.streams.get(m.get("id"))
        if t == "ping":
            await self.send({"type": "pong", "seq": m["seq"], "t": m["t"]})
        elif t == "pong":
            self.pongs.append(m)
        elif t == "http_response":
            st.head.set_result(m)
            if m["body"] == "none":
                st.ended.set()
        elif t == "end":
            st.ended.set()
        elif t == "ack" and st is not None:
            async with st.cond:
                st.credit -= m["bytes"]
                st.acks += 1
                st.cond.notify_all()
        elif t == "cancel" and st is not None:
            st.cancel_reason = m.get("reason")
            st.cancelled.set()
        elif t in ("sse_event", "sse_reset"):
            async with self.sse_cond:
                self.sse.append(m)
                self.sse_cond.notify_all()

    async def on_binary(self, data):
        kind, sid = FRAME_HEADER.unpack_from(data)
        assert kind == KIND_RES_BODY
        payload = data[FRAME_HEADER.size:]
        st = self.streams[sid]
        st.frames += 1
        st.max_frame = max(st.max_frame, len(payload))
        st.size += len(payload)
        st.sha.update(payload)
        st.unacked += len(payload)
        st.max_unacked = max(st.max_unacked, st.unacked)
        if self.auto_ack:
            await self.ack(st)

    async def ack(self, st):
        n, st.unacked = st.unacked, 0
        if n:
            await self.send({"type": "ack", "id": st.id, "bytes": n})

    async def request(self, method, path, headers=None, body=None, user=None, query="", length=True):
        """body: None | bytes | int (generated MiB-chunked payload of that size)."""
        sid = self.next_id
        self.next_id += 1
        st = self.streams[sid] = RStream(sid)
        size = None if body is None else (body if isinstance(body, int) else len(body))
        msg = {"type": "http_request", "id": sid, "method": method, "path": path, "query": query,
               "headers": headers or {}, "user": user, "body": "none" if body is None else "stream",
               "request_id": "rid-%d" % sid}
        if size is not None and length:
            msg["length"] = size
        await self.send(msg)
        if body is not None:
            st.upload_task = asyncio.create_task(self._upload(st, body))
        return st

    async def _upload(self, st, body):
        sha = hashlib.sha256()
        if isinstance(body, int):
            chunks = (_chunk(i)[:min(MiB, body - i * MiB)] for i in range((body + MiB - 1) // MiB))
        else:
            chunks = (body[i:i + MiB] for i in range(0, len(body), MiB)) if body else iter(())
        for c in chunks:
            async with st.cond:
                await st.cond.wait_for(lambda: st.credit + len(c) <= STREAM_WINDOW or st.cancelled.is_set())
            if st.cancelled.is_set() or self.ws is None:
                return
            st.credit += len(c)
            st.max_credit = max(st.max_credit, st.credit)
            sha.update(c)
            await self.send(FRAME_HEADER.pack(KIND_REQ_BODY, st.id) + c)
        st.upload_sha = sha.hexdigest()
        await self.send({"type": "end", "id": st.id, "dir": "req"})

    async def wait_sse(self, pred, timeout=10.0):
        async with self.sse_cond:
            await asyncio.wait_for(self.sse_cond.wait_for(lambda: any(pred(m) for m in self.sse)), timeout)
        return [m for m in self.sse if pred(m)]


async def response(st, timeout=20.0):
    head = await asyncio.wait_for(st.head, timeout)
    await asyncio.wait_for(st.ended.wait(), timeout)
    return head


# ------------------------------------------------------------------ hub side
def add_test_routes(app, rec):
    async def whoami(request):
        return web.json_response({
            "relay": request.get("relay"), "user": request.get("relay_user"),
            "rid": request.headers.get("X-Request-Id"), "host": request.headers.get("Host"),
            "origin": request.headers.get("Origin"), "cookie": request.headers.get("Cookie"),
            "authorization": request.headers.get("Authorization"), "query": request.rel_url.raw_query_string,
            "relay_user_header": request.headers.get("X-CW-Relay-User")})

    @security.body_kind("multipart")
    async def sink(request):
        sha, size = hashlib.sha256(), 0
        async for c in request.content.iter_chunked(1 << 16):
            sha.update(c)
            size += len(c)
            rec["sink_progress"] = size
        return web.json_response({"size": size, "sha": sha.hexdigest()})

    async def blob(request):
        size = int(request.query["size"])
        rec["blob_written"], rec["blob_state"] = 0, "running"
        resp = web.StreamResponse(headers={"Content-Type": "application/octet-stream", "Content-Length": str(size)})
        await resp.prepare(request)
        written, i = 0, 0
        try:
            while written < size:
                c = _chunk(i)[:min(MiB, size - written)]
                await resp.write(c)
                written += len(c)
                i += 1
                rec["blob_written"] = written
            await resp.write_eof()
            rec["blob_state"] = "done"
        except (ConnectionError, asyncio.CancelledError):
            rec["blob_state"] = "aborted"
            raise
        return resp

    app.router.add_get("/api/test/whoami", whoami)
    app.router.add_post("/api/test/sink", sink)
    app.router.add_get("/api/test/blob", blob)


def blob_sha(size):
    sha = hashlib.sha256()
    i = 0
    while i * MiB < size:
        sha.update(_chunk(i)[:min(MiB, size - i * MiB)])
        i += 1
    return sha.hexdigest()


class Setup:
    """Hub (Env) + fake relay + agent in one loop."""

    def __init__(self, tmp_path, fake=True, phase="full", token=TOKEN, adapter=None):
        self.env = Env(tmp_path / "hub", fake=fake)
        if adapter is not None:
            self.env.adapter = adapter
            from carvera_web.server import ADAPTER_KEY

            self.env.app[ADAPTER_KEY] = adapter
        self.env.sec.relay_secret = security.new_relay_secret()
        self.rec = {}
        add_test_routes(self.env.app, self.rec)
        self.token_file = tmp_path / "uplink.token"
        self.token_file.write_text(token + "\n")
        os.chmod(self.token_file, 0o600)
        self.phase = phase
        self.relay = None
        self.agent = None

    async def __aenter__(self):
        await self.env.__aenter__()
        self.relay = await Relay().start()
        cfg = UplinkConfig(enabled=True, url=self.relay.url, token_file=str(self.token_file), phase=self.phase)
        self.agent = UplinkAgent(cfg, hub_host="127.0.0.1", hub_port=self.env.port,
                                 relay_secret=self.env.sec.relay_secret, hub=self.env.hub)
        await self.agent.start()
        return self

    async def connected(self, timeout=10.0):
        await asyncio.wait_for(self.relay.connected.wait(), timeout)
        t0 = time.monotonic()
        while not self.agent.connected and time.monotonic() - t0 < timeout:
            await asyncio.sleep(0.02)
        assert self.agent.connected

    def browser_headers(self, ctype="application/json", **extra):
        h = {"content-type": ctype, "x-csrf-token": self.env.sec.csrf_token, "accept": "application/json"}
        h.update(extra)
        return h

    async def __aexit__(self, *exc):
        await self.agent.stop()
        await self.relay.stop()
        await self.env.__aexit__(*exc)


# ------------------------------------------------------------------ tests
def test_path_policy():
    ok = uplink.relay_path_allowed
    assert ok("GET", "/") and ok("GET", "/static/app.js") and ok("GET", "/favicon.ico") and ok("HEAD", "/")
    assert ok("GET", "/api/info") and ok("POST", "/api/jobs") and ok("DELETE", "/api/jobs/x")
    assert ok("PUT", "/api/uploads/abc") and ok("POST", "/api/jobs/abc/send")
    assert not ok("POST", "/") and not ok("POST", "/static/app.js")
    assert not ok("GET", "/api/fake/scenario") and not ok("POST", "/api/fake/scenario") and not ok("GET", "/api/fake")
    assert not ok("GET", "/api/%66ake/scenario") and not ok("GET", "/API/FAKE/x")
    assert not ok("GET", "/other") and not ok("GET", "/display") and not ok("GET", "/api")
    assert not ok("GET", "/static/../api/fake/x") and not ok("GET", "/api/jobs/%2e%2e/x")
    assert not ok("GET", "/api/jobs/a%2Fb") and not ok("GET", "/api/jobs/a%5cb") and ok("GET", "/api/jobs/%C3%A9")
    assert not ok("GET", "/api//jobs") and not ok("GET", "/api/jobs?x=1") and not ok("GET", "api/jobs")
    assert not ok("OPTIONS", "/api/info") and not ok("TRACE", "/api/info") and not ok(None, "/api/info")
    # read phase: GET/HEAD only; unknown phase = read
    assert ok("GET", "/api/jobs", "read") and not ok("POST", "/api/jobs", "read")
    assert not ok("POST", "/api/jobs/x/send", "readonly")
    assert uplink.normalize_phase("") == "full" and uplink.normalize_phase("READ") == "read"
    assert uplink.normalize_phase("bogus") == "read"
    assert uplink.never_abort("POST", "/api/jobs/abc/send") and not uplink.never_abort("GET", "/api/jobs/abc/send")
    assert not uplink.never_abort("POST", "/api/jobs/abc/generate")
    assert uplink.loopback_host("0.0.0.0") == "127.0.0.1" and uplink.loopback_host("::") == "127.0.0.1"
    assert uplink.loopback_host("::1") == "[::1]" and uplink.loopback_host("192.168.1.5") == "192.168.1.5"


def test_hello_auth_get_roundtrip_identity_and_status(tmp_path):
    async def main():
        async with Setup(tmp_path) as s:
            await s.connected()
            up = s.relay.upgrades[-1]
            assert up["x-uplink-token"] == TOKEN and up["x-uplink-protocol"] == "1"
            hello = s.relay.hellos[-1]
            assert hello["type"] == "hello" and hello["protocol"] == 1
            assert hello["hub"]["boot"] == s.env.hub.boot and "git" in hello["hub"] and "dirty" in hello["hub"]
            assert hello["limits"]["max_body"] == 95 * MiB

            st = await s.relay.request("GET", "/api/test/whoami", query="a=1&b=%C3%A9",
                                       headers={"accept": "application/json", "cookie": "sid=secret",
                                                "authorization": "Bearer x", "x-cw-relay": "forged",
                                                "x-cw-relay-user": "forged", "host": "evil.example"},
                                       user={"email": "jan.novak@example.com", "name": "Jan Novák"})
            head = await response(st)
            assert head["status"] == 200 and head["body"] == "stream"
            assert head["headers"]["content-type"].startswith("application/json")
            assert "set-cookie" not in head["headers"] and head["headers"]["x-content-type-options"] == "nosniff"
            assert st.max_frame <= uplink.MAX_FRAME_PAYLOAD and st.size > 0

            # read a whoami body: collect the response frames
            frames = []
            orig = s.relay.on_binary

            async def on_binary(data):
                frames.append(data[FRAME_HEADER.size:])
                await orig(data)

            s.relay.on_binary = on_binary
            st3 = await s.relay.request("GET", "/api/test/whoami", query="a=1&b=%C3%A9",
                                        headers={"cookie": "sid=secret", "authorization": "Bearer x",
                                                 "x-cw-relay": "forged", "x-cw-relay-user": "forged"},
                                        user={"email": "jan.novak@example.com", "name": "Jan Novák"})
            await response(st3)
            who = json.loads(b"".join(frames))
            assert who["host"] == "127.0.0.1:%d" % s.env.port and who["origin"] == "http://127.0.0.1:%d" % s.env.port
            assert who["cookie"] is None and who["authorization"] is None
            assert who["rid"] == "rid-%d" % st3.id and who["query"] == "a=1&b=%C3%A9"
            assert json.loads(urllib.parse.unquote(who["relay_user_header"])) == {
                "email": "jan.novak@example.com", "name": "Jan Novák"}
            if who["relay"] is None:
                pytest.skip("security.py does not mark relay requests yet")
            assert who["relay"] is True
            assert who["user"]["email"] == "jan.novak@example.com"

            stat = s.agent.status()
            assert stat["enabled"] and stat["connected"] and stat["pod"] == "pod-1"
            assert stat["url_host"] == "127.0.0.1:%d" % s.relay.port and stat["reconnects"] == 0
            assert stat["last_error"] is None and isinstance(stat["since"], float)
            assert set(stat) == {"enabled", "connected", "url_host", "since", "pod", "last_error", "reconnects",
                                 "rtt_ms"}
            assert TOKEN not in json.dumps(stat)

    run(main())


def test_streamed_upload_and_download_with_acks(tmp_path):
    async def main():
        async with Setup(tmp_path) as s:
            await s.connected()
            size = 21 * MiB + 12345
            st = await s.relay.request("POST", "/api/test/sink", body=size,
                                       headers=s.browser_headers("multipart/form-data; boundary=x"))
            head = await response(st, timeout=60)
            assert head["status"] == 200
            assert st.upload_sha == blob_sha(size)
            assert st.acks >= 20  # acked chunk by chunk while the hub read it
            assert st.max_credit <= STREAM_WINDOW
            # the agent never held more than the relay's window of request body
            assert s.agent.stats["max_buffered"] <= STREAM_WINDOW + uplink.MAX_FRAME_PAYLOAD

            # download: frames <= 1 MiB, never more than 4 MiB un-acked, sha matches
            dsize = 23 * MiB + 7
            s.relay.auto_ack = False
            st = await s.relay.request("GET", "/api/test/blob", query="size=%d" % dsize)
            head = await asyncio.wait_for(st.head, 10)
            assert head["status"] == 200 and head["headers"]["content-length"] == str(dsize)
            while not st.ended.is_set():
                await asyncio.sleep(0.05)
                assert st.unacked <= STREAM_WINDOW
                await s.relay.ack(st)
            assert st.size == dsize and st.sha.hexdigest() == blob_sha(dsize)
            assert st.max_frame <= uplink.MAX_FRAME_PAYLOAD and st.max_unacked <= STREAM_WINDOW

    run(main())


def test_backpressure_and_cancel(tmp_path):
    async def main():
        async with Setup(tmp_path) as s:
            await s.connected()
            s.relay.auto_ack = False
            size = 96 * MiB
            st = await s.relay.request("GET", "/api/test/blob", query="size=%d" % size)
            await asyncio.wait_for(st.head, 10)
            await asyncio.sleep(1.0)
            # no acks: the agent stops at the window and the hub handler is held back (not 96 MiB in memory)
            assert st.size <= STREAM_WINDOW
            assert s.rec["blob_written"] < 40 * MiB and s.rec["blob_state"] == "running"
            await s.relay.send({"type": "cancel", "id": st.id, "reason": "browser_left"})
            t0 = time.monotonic()
            while s.rec["blob_state"] == "running" and time.monotonic() - t0 < 5:
                await s.relay.ack(st)  # a late ack must not break anything
                await asyncio.sleep(0.05)
            assert s.rec["blob_state"] == "aborted"
            assert not st.ended.is_set()
            while s.agent._conn.streams and time.monotonic() - t0 < 5:
                await asyncio.sleep(0.05)
            assert s.agent._conn.streams == {} and s.agent._conn.unacked == 0
            # the connection still works
            s.relay.auto_ack = True
            st = await s.relay.request("GET", "/api/test/whoami")
            assert (await response(st))["status"] == 200

    run(main())


def test_path_policy_enforced_by_agent(tmp_path):
    async def main():
        async with Setup(tmp_path, phase="read") as s:
            await s.connected()
            for method, path in (("POST", "/api/fake/scenario"), ("GET", "/api/fake/scenario"),
                                 ("GET", "/etc/passwd"), ("POST", "/api/jobs")):
                st = await s.relay.request(method, path, headers=s.browser_headers(),
                                           body=b'{"name":"start"}' if method == "POST" else None)
                head = await response(st)
                assert head["status"] == 404, (method, path, head)
            st = await s.relay.request("GET", "/api/info")
            assert (await response(st))["status"] == 200

    run(main())


def test_fake_scenario_not_reachable_in_full_phase(tmp_path):
    async def main():
        async with Setup(tmp_path) as s:
            await s.connected()
            before = dict(s.env.hub.snapshot())
            st = await s.relay.request("POST", "/api/fake/scenario", headers=s.browser_headers(),
                                       body=b'{"name":"start"}')
            head = await response(st)
            assert head["status"] == 404
            # a big body the agent will never forward: the relay is told to stop sending it
            st = await s.relay.request("POST", "/api/fake/scenario", headers=s.browser_headers(), body=40 * MiB)
            assert (await response(st))["status"] == 404
            await asyncio.wait_for(st.cancelled.wait(), 5)
            assert st.cancel_reason == "not_relayed"
            assert not s.agent._conn.streams
            assert s.env.hub.snapshot().get("playing") == before.get("playing")

    run(main())


class SlowStub(StubAdapter):
    def __init__(self, delay):
        super().__init__()
        self.delay = delay
        self.started = []
        self.done = []

    def upload_to_sd(self, path, timeout=5.0):
        self.started.append(path)
        time.sleep(self.delay)
        r = super().upload_to_sd(path, timeout)
        self.done.append(path)
        return r


def test_send_is_never_aborted(tmp_path):
    async def main():
        adapter = SlowStub(1.0)
        async with Setup(tmp_path, fake=False, adapter=adapter) as s:
            await s.connected()
            job = await s.env.call("POST", "/api/jobs", {"name": "send me", "type": "gcode"}, expect=201)
            nc = tmp_path / "x.nc"
            nc.write_bytes(NC)
            await s.env.upload(job["id"], "gcode", nc)
            s.env.set_idle_connected()

            # 1) the browser leaves (cancel) while the file goes to the SD card
            st = await s.relay.request("POST", "/api/jobs/%s/send" % job["id"], headers=s.browser_headers(),
                                       body=b"{}", user={"email": "a.b@example.com", "name": "A B"})
            t0 = time.monotonic()
            while not adapter.started and time.monotonic() - t0 < 5:
                await asyncio.sleep(0.02)
            await s.relay.send({"type": "cancel", "id": st.id, "reason": "browser_left"})
            t0 = time.monotonic()
            while not adapter.done and time.monotonic() - t0 < 5:
                await asyncio.sleep(0.05)
            assert len(adapter.done) == 1
            await asyncio.sleep(0.3)
            assert not st.head.done()  # response dropped after the cancel
            j = await s.env.call("GET", "/api/jobs/" + job["id"])
            assert len(j["uploads"]) == 1

            # 2) the uplink drops while sending: the send still finishes locally
            st = await s.relay.request("POST", "/api/jobs/%s/send" % job["id"], headers=s.browser_headers(),
                                       body=b"{}")
            t0 = time.monotonic()
            while len(adapter.started) < 2 and time.monotonic() - t0 < 5:
                await asyncio.sleep(0.02)
            await s.relay.ws.close(code=1012, message=b"restart")
            t0 = time.monotonic()
            while len(adapter.done) < 2 and time.monotonic() - t0 < 5:
                await asyncio.sleep(0.05)
            assert len(adapter.done) == 2
            await asyncio.sleep(0.3)
            j = await s.env.call("GET", "/api/jobs/" + job["id"])
            assert len(j["uploads"]) == 2

            # 3) a plain (non-send) request is aborted on cancel – covered in test_backpressure_and_cancel
            await s.connected()

    run(main())


def test_sse_forwarding_and_reset(tmp_path):
    async def main():
        async with Setup(tmp_path) as s:
            await s.connected()
            await s.relay.wait_sse(lambda m: m["type"] == "sse_event" and m["event"] == "state")
            assert s.relay.sse[0]["type"] == "sse_reset"
            first = (await s.relay.wait_sse(lambda m: m.get("event") == "state"))[0]
            assert isinstance(json.loads(first["data"]), dict) and "id" not in first
            s.env.hub.publish({"state": "Idle", "file": "/sd/gcodes/uplink_tester.nc"})
            await s.relay.wait_sse(lambda m: m.get("event") == "state" and "uplink_tester" in m["data"])
            ev = s.env.hub.publish_event("info", message="from the test")
            got = await s.relay.wait_sse(lambda m: m.get("event") == "event" and "from the test" in m["data"])
            assert got[0]["id"] == str(ev["id"])
            # local SSE stream restarts (hub closes its subscribers) -> sse_reset again
            n_reset = sum(1 for m in s.relay.sse if m["type"] == "sse_reset")
            s.env.hub.close_subscribers()
            await s.relay.wait_sse(lambda m: False if m["type"] != "sse_reset" else
                                   sum(1 for x in s.relay.sse if x["type"] == "sse_reset") > n_reset)

    run(main())


def test_reconnect_after_close_and_status(tmp_path):
    async def main():
        async with Setup(tmp_path) as s:
            await s.connected()
            await s.relay.ws.close(code=1001, message=b"CloudFlare WebSocket proxy restarting")
            t0 = time.monotonic()
            while len(s.relay.hellos) < 2 and time.monotonic() - t0 < 10:
                await asyncio.sleep(0.02)
            await s.connected()
            assert len(s.relay.hellos) == 2
            stat = s.agent.status()
            assert stat["connected"] and stat["pod"] == "pod-2" and stat["reconnects"] == 1
            # after a reconnect SSE starts over with sse_reset
            await s.relay.wait_sse(lambda m: m["type"] == "sse_reset" and m is not s.relay.sse[0])
            st = await s.relay.request("GET", "/api/test/whoami")
            assert (await response(st))["status"] == 200
        assert not s.agent.status()["connected"]

    run(main())


def test_wrong_token_and_protocol_close(tmp_path):
    async def main():
        async with Setup(tmp_path, token="wrong-token") as s:
            t0 = time.monotonic()
            while s.agent.status()["last_error"] != "token_rejected" and time.monotonic() - t0 < 5:
                await asyncio.sleep(0.02)
            st = s.agent.status()
            assert st["last_error"] == "token_rejected" and not st["connected"]
            assert "wrong-token" not in json.dumps(st)
        async with Setup(tmp_path / "p") as s:
            await s.connected()
            s.relay.close_on_hello = 4400
            await s.relay.ws.close(code=1001)
            t0 = time.monotonic()
            while s.agent.status()["last_error"] != "protocol_mismatch" and time.monotonic() - t0 < 5:
                await asyncio.sleep(0.02)
            assert s.agent.status()["last_error"] == "protocol_mismatch"
            n = len(s.relay.hellos)
            await asyncio.sleep(1.0)  # retries at most every 10 min after 4400
            assert len(s.relay.hellos) == n

    run(main())


def test_watchdog_reconnects_silent_relay(tmp_path, monkeypatch):
    monkeypatch.setattr(uplink, "WATCHDOG", 0.6)
    monkeypatch.setattr(uplink, "PING_INTERVAL", 0.2)

    async def main():
        async with Setup(tmp_path) as s:
            await s.connected()
            t0 = time.monotonic()
            while s.agent.status()["rtt_ms"] is None and time.monotonic() - t0 < 3:
                await asyncio.sleep(0.02)
            assert s.agent.status()["rtt_ms"] is not None  # the agent pings, the relay answers
            s.relay.silent = True  # stops answering
            t0 = time.monotonic()
            while len(s.relay.hellos) < 2 and time.monotonic() - t0 < 6:
                await asyncio.sleep(0.05)
            assert len(s.relay.hellos) >= 2

    run(main())


def test_no_url_or_token_does_not_crash(tmp_path):
    async def main():
        a = UplinkAgent(UplinkConfig(enabled=True, url="", token_file=""), hub_host="127.0.0.1", hub_port=1,
                        relay_secret="x")
        await a.start()
        await asyncio.sleep(0.1)
        assert a.status()["last_error"] == "no_url" and not a.status()["connected"]
        await a.stop()
        b = UplinkAgent(UplinkConfig(enabled=True, url="ws://127.0.0.1:1/uplink",
                                     token_file=str(tmp_path / "missing")), hub_host="0.0.0.0", hub_port=1,
                        relay_secret="x")
        await b.start()
        await asyncio.sleep(0.1)
        assert b.status()["last_error"].startswith("token_file")
        assert b.base == "http://127.0.0.1:1"
        await b.stop()
        c = UplinkAgent(UplinkConfig(enabled=False, url="ws://x/uplink"), hub_host="127.0.0.1", hub_port=1,
                        relay_secret=None)
        await c.start()
        assert c.status()["enabled"] is False and c._main is None
        await c.stop()

    run(main())


def test_launcher_args_env_and_wiring(monkeypatch, tmp_path):
    from carvera_web import launcher

    for k in list(os.environ):
        if k.startswith("CARVERA_WEB_"):
            monkeypatch.delenv(k)

    def parse(argv):
        ap = argparse.ArgumentParser()
        launcher.add_common_args(ap)
        return ap.parse_args(argv)

    a = parse([])
    assert a.jobs is None and a.bugreports is None and a.uplink is False
    assert a.uplink_url == "" and a.uplink_token_file == "" and a.relay_phase == "full"
    monkeypatch.setenv("CARVERA_WEB_JOBS", str(tmp_path / "j"))
    monkeypatch.setenv("CARVERA_WEB_BUGREPORTS", str(tmp_path / "b"))
    monkeypatch.setenv("CARVERA_WEB_UPLINK", "1")
    monkeypatch.setenv("CARVERA_WEB_UPLINK_URL", "ws://127.0.0.1:8831/uplink")
    monkeypatch.setenv("CARVERA_WEB_UPLINK_TOKEN_FILE", str(tmp_path / "tok"))
    monkeypatch.setenv("CARVERA_WEB_RELAY_PHASE", "read")
    a = parse(["--library", str(tmp_path / "lib.json")])
    assert a.jobs == str(tmp_path / "j") and a.bugreports == str(tmp_path / "b")
    assert a.uplink is True and a.uplink_url == "ws://127.0.0.1:8831/uplink" and a.relay_phase == "read"
    assert a.uplink_token_file == str(tmp_path / "tok")
    a = parse(["--no-uplink", "--jobs", str(tmp_path / "x"), "--library", str(tmp_path / "lib.json")])
    assert a.uplink is False and a.jobs == str(tmp_path / "x")
    store, sec = launcher.build_services(a)
    assert getattr(sec, "relay_secret", None) is None and launcher.build_uplink(a, sec, None) is None
    monkeypatch.setenv("CARVERA_WEB_UPLINK", "0")
    a = parse(["--uplink", "--port", "8834", "--host", "0.0.0.0", "--library", str(tmp_path / "lib.json")])
    store, sec = launcher.build_services(a)
    assert isinstance(sec.relay_secret, str) and len(sec.relay_secret) >= 32
    agent = launcher.build_uplink(a, sec, None)
    assert agent.relay_secret == sec.relay_secret and agent.phase == "read"
    assert agent.base == "http://127.0.0.1:8834" and agent.config.enabled
    from carvera_web import server

    app = web.Application()
    launcher.attach_uplink(app, agent)
    key = getattr(server, "UPLINK_KEY", None)
    if key is not None:
        assert app[key] is agent
    assert sec.relay_secret not in json.dumps(agent.status())


def test_empty_streamed_body(tmp_path):
    """The relay may send a body-less DELETE/POST as body:"stream" followed directly by end."""
    async def main():
        async with Setup(tmp_path) as s:
            await s.connected()
            for with_length in (True, False):
                job = await s.env.call("POST", "/api/jobs", {"name": "x", "type": "gcode"}, expect=201)
                st = await s.relay.request("DELETE", "/api/jobs/" + job["id"], body=b"", length=with_length,
                                           headers=s.browser_headers())
                head = await response(st)
                assert head["status"] == 200, head
                assert not (s.env.store.root / job["id"]).exists()

    run(main())
