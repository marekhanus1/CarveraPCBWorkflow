"""Local access as a fallback: with the relay uplink on (relay secret configured, agent attached) the hub
bound to a LAN address works for browsers in the LAN exactly as without the uplink – no login, name from
X-CW-User, local limits, no relay rules. Relay rules apply only with a valid X-CW-Relay; a forged one is
refused and never trusted."""

import json
from urllib.parse import quote

import pytest
from aiohttp import FormData

from carvera_web import security, uploads, uplink

from .helpers import Env, run

LAN = "192.168.1.50"
OCTET = {"Content-Type": "application/octet-stream"}
RELAY_USER = {"email": "jan.novak@example.com", "name": "Jan Novák"}
GCODE = b"(T1 D=1.0 flat)\nG90\nT1 M6\n" + b"G1 X1 Y1 F100\n" * 250 + b"M30\n"


def _agent(env):
    """A real uplink agent (enabled, never started = relay offline), wired like the launcher does."""
    cfg = uplink.UplinkConfig(enabled=True, url="ws://127.0.0.1:9/uplink", token_file="")
    return uplink.UplinkAgent(cfg, hub_host=LAN, hub_port=env.port, relay_secret=env.relay_secret, hub=env.hub)


def _lan_env(tmp_path, fake=True):
    env = Env(tmp_path, fake, lan_host=LAN)
    from carvera_web import server

    env.app[server.UPLINK_KEY] = _agent(env)
    return env


def _name(name):
    return {"X-CW-User": quote(json.dumps({"name": name}), safe="")}


def test_uplink_agent_targets_an_allowed_host():
    """The agent replays relay requests on the bind address; its Host must pass the allowlist of that bind."""
    for bind, target in ((LAN, LAN), ("0.0.0.0", "127.0.0.1"), ("::", "[::1]"), ("127.0.0.1", "127.0.0.1"),
                         ("localhost", "127.0.0.1"), ("", "127.0.0.1")):
        assert uplink.loopback_host(bind) == target
        a = uplink.UplinkAgent(uplink.UplinkConfig(enabled=True), hub_host=bind, hub_port=8835, relay_secret="s")
        allowed = security.build_allowed_hosts(bind, 8835, discover=lambda: {LAN})
        assert a.hub_hostport == "%s:8835" % target and a.hub_hostport in allowed, bind
        assert a.origin == "http://" + a.hub_hostport


@pytest.mark.parametrize("fake", [True, False], ids=["fake", "normal"])
def test_lan_access_with_uplink_on_works_as_before(tmp_path, fake, monkeypatch):
    monkeypatch.setattr(security, "RELAY_MAX_BODY", 2000)  # a body over the relay limit is still fine locally
    monkeypatch.setattr(uploads, "CHUNK_BYTES", 1000)

    async def main():
        async with _lan_env(tmp_path, fake) as env:
            env.set_idle_connected()
            assert security.RELAY_MAX_BODY < len(GCODE)
            info = await env.call("GET", "/api/info")
            assert info["relay"] is False and info["user"] is None
            assert info["uplink"]["enabled"] is True and info["uplink"]["connected"] is False
            assert info["limits"]["max_request_bytes"] == 200 * 2**20 and info["limits"]["chunk_threshold"] == 190 * 2**20
            health = await env.call("GET", "/api/health")
            assert health["uplink"]["enabled"] is True and health["uplink"]["connected"] is False
            for path in ("/", "/api/state", "/api/jobs", "/api/history", "/api/stats", "/api/feedback"):
                r = await env.client.get(path, headers={"Host": env.host_header})
                assert r.status == 200, (path, r.status)
            # local identity = the name from "Kdo jsi?" (X-CW-User), no e-mail, no login
            h = env.headers(**_name("Jana"))
            r = await env.client.post("/api/jobs", data=json.dumps({"name": "Deska", "type": "gcode"}), headers=h)
            job = await r.json()
            assert r.status == 201 and job["created_by"] == {"name": "Jana", "email": None}
            # direct upload larger than the relay limit
            fd = FormData()
            fd.add_field("file", GCODE, filename="part.nc")
            r = await env.client.post("/api/jobs/%s/files/gcode" % job["id"], data=fd,
                                      headers=env.headers(json_body=False, **_name("Jana")))
            assert r.status == 200, await r.text()
            # chunked upload works locally too
            up = await env.call("POST", "/api/uploads", {"filename": "velky.nc", "size": len(GCODE), "field": "file"},
                                expect=201, headers=h)
            for off in range(0, len(GCODE), up["chunk_bytes"]):
                r = await env.client.put("/api/uploads/%s?offset=%d" % (up["id"], off),
                                         data=GCODE[off: off + up["chunk_bytes"]], headers=env.headers(**OCTET))
                assert r.status == 200, await r.text()
            fd = FormData(default_to_multipart=True)
            fd.add_field("upload_ref", up["id"])
            r = await env.client.post("/api/jobs/%s/files/gcode" % job["id"], data=fd,
                                      headers=env.headers(json_body=False, **_name("Jana")))
            assert r.status == 200, await r.text()
            # send to SD (Idle guard as always), by the local name
            r = await env.client.post("/api/jobs/%s/send" % job["id"], data="{}", headers=h)
            assert r.status == 200, await r.text()
            j = await env.call("GET", "/api/jobs/" + job["id"])
            assert j["uploaded_by"] == {"name": "Jana", "email": None}
            # feedback with the local name
            r = await env.client.post("/api/feedback", data=json.dumps({"kind": "idea", "title": "Nápad"}), headers=h)
            item = await r.json()
            assert r.status == 201 and item["author"] == {"name": "Jana", "email": None}
            # the fake scenario endpoint stays usable locally
            if fake:
                await env.call("POST", "/api/fake/scenario", {"name": "alarm"})

    run(main())


def test_lan_relay_rules_only_with_valid_secret(tmp_path, monkeypatch):
    monkeypatch.setattr(security, "RELAY_MAX_BODY", 2000)
    forged_user = quote(json.dumps({"email": "boss@example.com", "name": "Boss"}), safe="")

    async def main():
        async with _lan_env(tmp_path) as env:
            # a valid relay request: relay identity, X-CW-User ignored, relay limits, no /api/fake
            r = await env.client.get("/api/info", headers=env.relay_headers(RELAY_USER, **_name("Podvodník")))
            info = await r.json()
            assert info["relay"] is True and info["user"] == {"name": "Jan Novák", "email": "jan.novak@example.com"}
            assert info["limits"]["max_request_bytes"] == security.RELAY_MAX_BODY == 2000
            r = await env.client.post("/api/fake/scenario", data=json.dumps({"name": "alarm"}),
                                      headers=env.relay_headers(RELAY_USER))
            assert r.status == 404 and (await r.json())["error"] == "not_relayed"
            fd = FormData()
            fd.add_field("files", GCODE, filename="x-F_Cu.gbr", content_type="application/octet-stream")
            r = await env.client.post("/api/jobs", data=fd, headers=env.relay_headers(RELAY_USER, json_body=False))
            assert r.status == 413 and (await r.json())["error"] == "too_large"
            # a LAN browser forging X-CW-Relay (none / wrong secret) is refused, never trusted as the relay
            for secret in ("", "wrong", security.new_relay_secret()):
                h = env.relay_headers(RELAY_USER, secret=secret)
                for method, path, body in (("GET", "/api/info", None), ("POST", "/api/jobs", '{"name":"x","type":"pcb"}')):
                    r = await env.client.request(method, path, data=body, headers=h)
                    assert r.status == 403 and (await r.json())["error"] == "bad_relay", (secret, path)
            assert env.store.list() == []
            # X-CW-Relay-User alone is ignored: local request, local name
            h = env.headers(**{"X-CW-Relay-User": forged_user}, **_name("Jana"))
            r = await env.client.get("/api/info", headers=h)
            assert (await r.json())["relay"] is False and (await r.json())["user"] is None
            r = await env.client.post("/api/jobs", data=json.dumps({"name": "x", "type": "pcb"}), headers=h)
            assert r.status == 201 and (await r.json())["created_by"] == {"name": "Jana", "email": None}
            # local Host / Origin / CSRF checks are unchanged
            for extra, err in (({"Origin": "http://evil.example"}, "bad_origin"), ({"X-CSRF-Token": "x"}, "bad_csrf"),
                               ({"Host": "evil.example:%d" % env.port}, "bad_host")):
                r = await env.client.post("/api/jobs", data=json.dumps({"name": "y", "type": "pcb"}),
                                          headers=env.headers(**extra))
                assert r.status == 403 and (await r.json())["error"] == err, extra

    run(main())
