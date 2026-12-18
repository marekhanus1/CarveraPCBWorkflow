"""Cross-site / DNS-rebinding protection, for both the fake and the normal app construction."""

import json

import pytest

from carvera_web import security

from .helpers import Env, run

BOTH = pytest.mark.parametrize("fake", [True, False], ids=["fake", "normal"])


def _post_create(env, headers, data=None):
    return env.client.post("/api/jobs", data=data if data is not None else json.dumps({"name": "x", "type": "pcb"}),
                           headers=headers)


@BOTH
def test_valid_same_origin_request_accepted(tmp_path, fake):
    async def main():
        async with Env(tmp_path, fake) as env:
            r = await _post_create(env, env.headers())
            assert r.status == 201
            # Origin absent but Sec-Fetch-Site: same-origin (some browsers omit Origin) is accepted
            h = env.headers()
            del h["Origin"]
            h["Sec-Fetch-Site"] = "same-origin"
            r = await _post_create(env, h)
            assert r.status == 201

    run(main())


@BOTH
@pytest.mark.parametrize("origin", ["http://evil.example", "http://127.0.0.1:1", "null", "http://localhost.evil.com:8765"])
def test_cross_origin_post_rejected(tmp_path, fake, origin):
    async def main():
        async with Env(tmp_path, fake) as env:
            r = await _post_create(env, env.headers(Origin=origin))
            assert r.status == 403 and (await r.json())["error"] == "bad_origin"
            assert env.store.list() == []

    run(main())


@BOTH
def test_missing_origin_without_fetch_metadata_rejected(tmp_path, fake):
    async def main():
        async with Env(tmp_path, fake) as env:
            h = env.headers()
            del h["Origin"]
            r = await _post_create(env, h)
            assert r.status == 403 and (await r.json())["error"] == "missing_origin"
            h["Sec-Fetch-Site"] = "cross-site"
            r = await _post_create(env, h)
            assert r.status == 403

    run(main())


@BOTH
def test_text_plain_post_rejected(tmp_path, fake):
    """A <form enctype=text/plain> / simple fetch() from another site would send text/plain."""

    async def main():
        async with Env(tmp_path, fake) as env:
            r = await _post_create(env, env.headers(**{"Content-Type": "text/plain"}))
            assert r.status == 415 and (await r.json())["error"] == "bad_content_type"
            # JSON endpoint with multipart and multipart endpoint with JSON are refused too
            job = await env.call("POST", "/api/jobs", {"name": "x", "type": "pcb"}, expect=201)
            r = await env.client.post("/api/jobs/%s/files/front" % job["id"], data="{}", headers=env.headers())
            assert r.status == 415
            assert len(env.store.list()) == 1

    run(main())


@BOTH
@pytest.mark.parametrize("token", [None, "", "wrong"])
def test_missing_or_bad_csrf_token_rejected(tmp_path, fake, token):
    async def main():
        async with Env(tmp_path, fake) as env:
            h = env.headers()
            if token is None:
                del h["X-CSRF-Token"]
            else:
                h["X-CSRF-Token"] = token
            r = await _post_create(env, h)
            assert r.status == 403 and (await r.json())["error"] == "bad_csrf"
            for method, path in (("DELETE", "/api/jobs/20260101-000000-abcdef"), ("PUT", "/api/library/defaults"),
                                 ("POST", "/api/jobs/20260101-000000-abcdef/send")):
                r = await env.client.request(method, path, data="{}", headers=h)
                assert r.status == 403

    run(main())


@BOTH
@pytest.mark.parametrize("host", ["evil.example:8765", "attacker.com", "127.0.0.1:1", "localhost"])
def test_bad_host_rejected_even_for_get(tmp_path, fake, host):
    """DNS rebinding: attacker's name resolving to 127.0.0.1 -> Host header is the attacker's name."""

    async def main():
        async with Env(tmp_path, fake) as env:
            for path in ("/", "/api/state", "/api/jobs", "/api/library"):
                r = await env.client.get(path, headers={"Host": host})
                assert r.status == 403, path
            r = await _post_create(env, env.headers(Host=host))
            assert r.status == 403

    run(main())


@BOTH
def test_localhost_names_accepted(tmp_path, fake):
    async def main():
        async with Env(tmp_path, fake) as env:
            for name in ("localhost", "127.0.0.1", "[::1]"):
                host = "%s:%d" % (name, env.port)
                r = await env.client.get("/api/state", headers={"Host": host})
                assert r.status == 200, name
                h = env.headers(Host=host, Origin="http://" + host)
                r = await _post_create(env, h)
                assert r.status == 201, name

    run(main())


@BOTH
def test_index_embeds_token_and_security_headers(tmp_path, fake):
    async def main():
        async with Env(tmp_path, fake) as env:
            r = await env.get("/")
            html = await r.text()
            assert env.sec.csrf_token in html and "__CSRF_TOKEN__" not in html
            assert r.headers["X-Frame-Options"] == "DENY"
            assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
            assert r.headers["X-Content-Type-Options"] == "nosniff"
            assert "no-store" in r.headers["Cache-Control"]
            r = await env.get("/static/app.js")
            assert r.headers["X-Content-Type-Options"] == "nosniff"

    run(main())


@BOTH
def test_static_urls_versioned_and_revalidated(tmp_path, fake):
    """After a deploy no cache (browser, proxy, relay) may keep the old frontend: index.html is never stored,
    every /static JS/CSS URL in it carries ?v=<hash of static/> and the files themselves are revalidated."""
    import re as _re

    from carvera_web import server

    async def main():
        async with Env(tmp_path, fake) as env:
            r = await env.get("/")
            html = await r.text()
            assert r.headers["Cache-Control"] == "no-store"
            ver = server.static_version()
            refs = _re.findall(r'(?:src|href)="(/static/[^"]+\.(?:js|css)[^"]*)"', html)
            assert refs and all(u.endswith("?v=" + ver) for u in refs), refs
            assert any(u.startswith("/static/app.js?v=") for u in refs)
            r = await env.get(f"/static/app.js?v={ver}")
            assert r.status == 200 and r.headers["Cache-Control"] == "no-cache"
            assert r.headers.get("ETag") and r.headers.get("Last-Modified")
            r2 = await env.client.get(f"/static/app.js?v={ver}", headers={"If-None-Match": r.headers["ETag"]})
            assert r2.status == 304

    run(main())


def test_static_version_changes_with_files(tmp_path, monkeypatch):
    from carvera_web import server

    (tmp_path / "app.js").write_text("a")
    monkeypatch.setattr(server, "STATIC_DIR", str(tmp_path))
    v1 = server.static_version()
    assert v1 == server.static_version() and len(v1) == 12
    (tmp_path / "app.js").write_text("ab")
    assert server.static_version() != v1


def test_tokens_differ_per_process_config():
    a = security.SecurityConfig.for_bind("127.0.0.1", 8765)
    b = security.SecurityConfig.for_bind("127.0.0.1", 8765)
    assert a.csrf_token != b.csrf_token and len(a.csrf_token) >= 32


def test_allowed_hosts_loopback_only_by_default():
    hosts = security.build_allowed_hosts("127.0.0.1", 8765, discover=lambda: {"192.168.1.5", "laptop"})
    assert hosts == {"localhost:8765", "127.0.0.1:8765", "[::1]:8765"}


def test_allowed_hosts_lan_adds_own_addresses_and_extra():
    hosts = security.build_allowed_hosts("0.0.0.0", 8765, extra=["carvera.lan"],
                                         discover=lambda: {"192.168.1.5", "Laptop", "fe80::1"})
    assert {"192.168.1.5:8765", "laptop:8765", "[fe80::1]:8765", "carvera.lan:8765", "localhost:8765"} <= hosts
    assert "evil.example:8765" not in hosts


def test_allow_host_env(monkeypatch):
    monkeypatch.setenv("CARVERA_WEB_ALLOW_HOSTS", "a.lan, b.lan")
    cfg = security.SecurityConfig.for_bind("127.0.0.1", 9000, ["c.lan"])
    assert {"a.lan:9000", "b.lan:9000", "c.lan:9000"} <= cfg.allowed_hosts


def test_local_addresses_contains_something():
    assert isinstance(security.local_addresses(), set)


def test_startup_warning_only_for_non_loopback():
    from carvera_web.server import startup_warning

    assert startup_warning("127.0.0.1") is None and startup_warning("localhost") is None
    assert "PŘIHLÁŠENÍ" in startup_warning("0.0.0.0")


@BOTH
def test_csrf_endpoint_same_origin_get_only(tmp_path, fake):
    async def main():
        async with Env(tmp_path, fake) as env:
            r = await env.client.get("/api/csrf")
            assert r.status == 200 and (await r.json()) == {"token": env.sec.csrf_token}
            assert r.headers["Cache-Control"] == "no-store"
            for h in ({"Sec-Fetch-Site": "same-origin"}, {"Sec-Fetch-Site": "none"}, {"Origin": env.origin}):
                assert (await env.client.get("/api/csrf", headers=h)).status == 200
            # cross-site fetch metadata / foreign Origin -> 403 (token never leaves for another site)
            for h in ({"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
                      {"Origin": "http://evil.example"}):
                r = await env.client.get("/api/csrf", headers=h)
                assert r.status == 403 and "token" not in (await r.json())
            # DNS rebinding: foreign Host
            r = await env.client.get("/api/csrf", headers={"Host": "evil.example:%d" % env.port})
            assert r.status == 403
            # not a state-changing endpoint
            r = await env.client.post("/api/csrf", data="{}", headers=env.headers())
            assert r.status == 405

    run(main())


@BOTH
def test_unexpected_error_is_json_and_still_behind_security(tmp_path, fake, monkeypatch):
    async def main():
        async with Env(tmp_path, fake) as env:
            monkeypatch.setattr(env.store, "create", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
            r = await _post_create(env, env.headers(Origin="http://evil.example"))
            assert r.status == 403  # middleware runs before the handler
            r = await _post_create(env, env.headers())
            assert r.status == 500 and (await r.json())["error"] == "internal"

    run(main())


@BOTH
def test_rename_and_auto_name_create_behind_security(tmp_path, fake):
    """Job name dialog uses POST /api/jobs (auto_name) and POST /api/jobs/{id}/rename: both JSON + CSRF."""

    async def main():
        async with Env(tmp_path, fake) as env:
            job = await env.call("POST", "/api/jobs", {"name": "Deska", "type": "pcb", "auto_name": True}, expect=201)
            path = "/api/jobs/%s/rename" % job["id"]
            body = json.dumps({"name": "evil"})
            h = env.headers()
            del h["X-CSRF-Token"]
            assert (await env.client.post(path, data=body, headers=h)).status == 403
            assert (await env.client.post(path, data=body, headers=env.headers(Origin="http://evil.example"))).status == 403
            assert (await env.client.post(path, data=body, headers=env.headers(**{"Content-Type": "text/plain"}))).status == 415
            h = env.headers()
            del h["X-CSRF-Token"]
            r = await env.client.post("/api/jobs", data=json.dumps({"name": "x", "type": "pcb", "auto_name": True}), headers=h)
            assert r.status == 403
            assert env.store.get(job["id"])["name"] == "Deska"

    run(main())


FEEDBACK_POSTS = [
    ("/api/feedback", {"kind": "idea", "title": "x"}),
    ("/api/feedback/{id}/vote", {}),
    ("/api/feedback/{id}/comments", {"text": "x"}),
    ("/api/feedback/{id}/status", {"status": "done"}),
]


@BOTH
@pytest.mark.parametrize("path,body", FEEDBACK_POSTS)
def test_feedback_posts_behind_security(tmp_path, fake, path, body):
    """Every new board POST: foreign Origin / missing Origin / bad CSRF -> 403, wrong Content-Type -> 415;
    the X-CW-User identity header passes the middleware and changes nothing about these checks."""
    from urllib.parse import quote

    user = quote(json.dumps({"name": "Šárka", "team": "Elektro"}, ensure_ascii=False), safe="")

    async def main():
        async with Env(tmp_path, fake) as env:
            item = env.feedback.create("idea", "seed", "", {"name": "A", "team": "B"})
            p = path.format(id=item["id"])
            data = json.dumps(body)
            before = json.dumps(env.feedback.get(item["id"]))
            for h, status, err in (
                    (env.headers(**{"X-CW-User": user, "Origin": "http://evil.example"}), 403, "bad_origin"),
                    ({k: v for k, v in env.headers(**{"X-CW-User": user}).items() if k != "Origin"}, 403,
                     "missing_origin"),
                    (env.headers(**{"X-CW-User": user, "X-CSRF-Token": "wrong"}), 403, "bad_csrf"),
                    (env.headers(**{"X-CW-User": user, "Content-Type": "text/plain"}), 415, "bad_content_type"),
                    (env.headers(**{"X-CW-User": user, "Host": "evil.example:%d" % env.port}), 403, "bad_host")):
                r = await env.client.post(p, data=data, headers=h)
                assert r.status == status and (await r.json())["error"] == err, (p, h)
            assert env.feedback.list()["counts"]["all"] == 1
            assert json.dumps(env.feedback.get(item["id"])) == before
            r = await env.client.post(p, data=data, headers=env.headers(**{"X-CW-User": user}))
            assert r.status in (200, 201), await r.text()

    run(main())


@BOTH
def test_feedback_gets_have_security_headers(tmp_path, fake):
    async def main():
        async with Env(tmp_path, fake) as env:
            assert (await env.client.get("/api/teams")).status == 404  # teams removed
            for path in ("/api/feedback", "/api/health", "/api/info"):
                r = await env.client.get(path, headers={"X-CW-User": "%7B%7D"})
                assert r.status == 200 and r.headers["X-Content-Type-Options"] == "nosniff"
                r = await env.client.get(path, headers={"Host": "evil.example"})
                assert r.status == 403

    run(main())


# ---- multi-board jobs: every new endpoint behind the middleware ----------------------------------
JOB_JSON_POSTS = [
    ("POST", "/api/jobs/{id}/boards/b1/roles", {"assignments": [{"name": "test-F_Cu.gbr", "role": "ignore"}]}),
    ("POST", "/api/jobs/{id}/boards/b1/rename", {"name": "evil"}),
    ("POST", "/api/jobs/{id}/boards/b1/copies", {"count": 3}),
    ("POST", "/api/jobs/{id}/layout", {"stock": {"w": 10, "h": 10}}),
    ("POST", "/api/jobs/{id}/layout/auto", {}),
    ("POST", "/api/jobs/{id}/options", {"double_sided": True}),
    ("POST", "/api/jobs/{id}/selection", {"options": {"auto_ext_out": True}}),
    ("POST", "/api/jobs/{id}/clone", {}),
    ("DELETE", "/api/jobs/{id}/boards/b1", {}),
]


def _test_files():
    from .helpers import DATA

    return [(DATA / n).read_bytes() for n in ("test-F_Cu.gbr", "test-Edge_Cuts.gbr", "test-PTH.drl")], \
        ["test-F_Cu.gbr", "test-Edge_Cuts.gbr", "test-PTH.drl"]


def _form():
    from aiohttp import FormData

    fd = FormData(default_to_multipart=True)
    for data, name in zip(*_test_files()):
        fd.add_field("files", data, filename=name)
    return fd


@BOTH
@pytest.mark.parametrize("method,path,body", JOB_JSON_POSTS)
def test_board_layout_clone_endpoints_behind_security(tmp_path, fake, method, path, body):
    async def main():
        async with Env(tmp_path, fake) as env:
            job = await env.post_files("/api/jobs", list(zip(*_test_files())))
            p = path.format(id=job["id"])
            data = json.dumps(body)
            before = (env.store.root / job["id"] / "meta.json").read_text()
            for h, status, err in (
                    (env.headers(Origin="http://evil.example"), 403, "bad_origin"),
                    ({k: v for k, v in env.headers().items() if k != "Origin"}, 403, "missing_origin"),
                    (env.headers(**{"X-CSRF-Token": "wrong"}), 403, "bad_csrf"),
                    (env.headers(**{"Content-Type": "text/plain"}), 415, "bad_content_type"),
                    (env.headers(**{"Content-Type": "multipart/form-data; boundary=x"}), 415, "bad_content_type"),
                    (env.headers(Host="evil.example:%d" % env.port), 403, "bad_host")):
                r = await env.client.request(method, p, data=data, headers=h)
                assert r.status == status and (await r.json())["error"] == err, (p, h)
            assert (env.store.root / job["id"] / "meta.json").read_text() == before
            assert len(env.store.list()) == 1
            r = await env.client.request(method, p, data=data, headers=env.headers())
            assert r.status in (200, 201), await r.text()

    run(main())


@BOTH
@pytest.mark.parametrize("target", ["create", "boards", "board_file"])
def test_multipart_file_uploads_behind_security(tmp_path, fake, target):
    """POST /api/jobs (multipart) and POST /api/jobs/{id}/boards: cross-site / no CSRF -> 403,
    JSON or text/plain to the multipart-only endpoint -> 415; nothing is stored."""

    async def main():
        async with Env(tmp_path, fake) as env:
            jid = (await env.call("POST", "/api/jobs", {"name": "x", "type": "pcb"}, expect=201))["id"]
            if target == "board_file":  # needs a board: create it from files
                jid = (await env.post_files("/api/jobs", list(zip(*_test_files()))))["id"]
            p = {"create": "/api/jobs", "boards": "/api/jobs/%s/boards" % jid,
                 "board_file": "/api/jobs/%s/boards/b1/files/front" % jid}[target]
            before = json.dumps(env.store.get(jid)["boards"], sort_keys=True)
            njobs = len(env.store.list())
            for h, status in ((env.headers(json_body=False, Origin="http://evil.example"), 403),
                              ({k: v for k, v in env.headers(json_body=False).items() if k != "Origin"}, 403),
                              (env.headers(json_body=False, **{"X-CSRF-Token": ""}), 403),
                              (env.headers(json_body=False, Host="evil.example:%d" % env.port), 403)):
                r = await env.client.post(p, data=_form(), headers=h)
                assert r.status == status, (p, h)
            r = await env.client.post(p, data="x", headers=env.headers(**{"Content-Type": "text/plain"}))
            assert r.status == 415
            if target != "create":
                r = await env.client.post(p, data="{}", headers=env.headers())  # JSON to a multipart endpoint
                assert r.status == 415
            assert len(env.store.list()) == njobs and json.dumps(env.store.get(jid)["boards"], sort_keys=True) == before
            assert not [x for x in env.store.root.iterdir() if x.name.startswith(".import-")]
            if target == "board_file":
                from aiohttp import FormData

                fd = FormData(default_to_multipart=True)
                fd.add_field("file", _test_files()[0][0], filename="new-F_Cu.gbr")
                r = await env.client.post(p, data=fd, headers=env.headers(json_body=False))
                assert r.status == 200, await r.text()
            else:
                r = await env.client.post(p, data=_form(), headers=env.headers(json_body=False))
                assert r.status == 201, await r.text()

    run(main())


@BOTH
def test_preview_and_info_gets_security_headers(tmp_path, fake):
    async def main():
        async with Env(tmp_path, fake) as env:
            job = await env.post_files("/api/jobs", list(zip(*_test_files())))
            for path in ("/api/jobs/%s/boards/b1/preview.svg" % job["id"], "/api/jobs/%s/boards/b1/info" % job["id"]):
                r = await env.client.get(path)
                assert r.status == 200 and r.headers["X-Content-Type-Options"] == "nosniff", path
                r = await env.client.get(path, headers={"Host": "evil.example"})
                assert r.status == 403, path
            r = await env.client.get("/api/jobs/%s/boards/b1/preview.svg" % job["id"])
            assert r.headers["Content-Security-Policy"].startswith("default-src 'none'")
            for path in ("/api/jobs/%s/boards/b1/preview.svg" % job["id"], "/api/jobs/%s/outputs/0/preview.svg" % job["id"]):
                r = await env.client.post(path, data="{}", headers=env.headers())
                assert r.status == 405, path

    run(main())


def test_body_kind_accepts_several_kinds():
    @security.body_kind("json", "multipart")
    async def h(request):
        pass

    assert h.body_kind == ("json", "multipart")
    with pytest.raises(ValueError):
        security.body_kind("text")


@BOTH
def test_sample_job_endpoint_behind_security(tmp_path, fake):
    """FT-02: POST /api/jobs/sample creates a job from fixed server files – same guards as every POST."""
    async def main():
        async with Env(tmp_path, fake) as env:
            data = json.dumps({})
            for h, status, err in (
                    (env.headers(Origin="http://evil.example"), 403, "bad_origin"),
                    ({k: v for k, v in env.headers().items() if k != "Origin"}, 403, "missing_origin"),
                    (env.headers(**{"X-CSRF-Token": "wrong"}), 403, "bad_csrf"),
                    (env.headers(**{"Content-Type": "text/plain"}), 415, "bad_content_type"),
                    (env.headers(**{"Content-Type": "multipart/form-data; boundary=x"}), 415, "bad_content_type"),
                    (env.headers(Host="evil.example:%d" % env.port), 403, "bad_host")):
                r = await env.client.post("/api/jobs/sample", data=data, headers=h)
                assert r.status == status and (await r.json())["error"] == err, h
            assert env.store.list() == []
            r = await env.client.post("/api/jobs/sample", data=data, headers=env.headers())
            assert r.status == 201, await r.text()

    run(main())


# ---- relay identity (X-CW-Relay / X-CW-Relay-User), limits, request id ------------------------------
RELAY_USER = {"email": "jan.novak@example.com", "name": "Jan Novák"}


def test_relay_secret_config():
    a, b = security.new_relay_secret(), security.new_relay_secret()
    assert a != b and len(a) >= 32
    assert security.SecurityConfig({"localhost:1"}).relay_secret is None
    assert security.SecurityConfig({"localhost:1"}, relay_secret=a).relay_secret == a
    assert security.SecurityConfig.for_bind("127.0.0.1", 8765, relay_secret=b).relay_secret == b
    assert security.SecurityConfig.for_bind("127.0.0.1", 8765).relay_secret is None


def test_body_kind_octet():
    @security.body_kind("octet")
    async def h(request):
        pass

    assert h.body_kind == "octet"


@BOTH
def test_relay_identity_and_info(tmp_path, fake):
    """A valid relay secret marks the request as relayed and carries the login; the browser's
    X-CW-User is ignored for relay requests."""
    from urllib.parse import quote

    local_user = quote(json.dumps({"name": "Podvodník"}), safe="")

    async def main():
        async with Env(tmp_path, fake) as env:
            info = await env.call("GET", "/api/info")
            assert info["relay"] is False and info["user"] is None
            lim = info["limits"]
            assert lim["max_request_bytes"] == 200 * 2**20 and lim["chunk_threshold"] == 190 * 2**20
            assert lim["chunk_bytes"] == 8 * 2**20 and lim["gcode_bytes"] == 200 * 2**20
            assert lim["import_bytes"] == 100 * 2**20 and lim["gerber_bytes"] == 20 * 2**20
            assert set(info["git"]) == {"commit", "dirty"} and info["uplink"] is None
            r = await env.client.get("/api/info", headers=env.relay_headers(RELAY_USER, **{"X-CW-User": local_user}))
            info = await r.json()
            assert r.status == 200 and info["relay"] is True
            assert info["user"] == {"name": "Jan Novák", "email": "jan.novak@example.com"}
            assert info["limits"]["max_request_bytes"] == 95 * 2**20 and info["limits"]["chunk_threshold"] == 64 * 2**20
            # name derived from the e-mail when the relay has none
            r = await env.client.get("/api/info", headers=env.relay_headers({"email": "eva.svobodova@example.com"}))
            assert (await r.json())["user"] == {"name": "Eva Svobodova", "email": "eva.svobodova@example.com"}
            # relay request without a user: no identity, X-CW-User still ignored
            r = await env.client.post("/api/jobs", data=json.dumps({"name": "x", "type": "pcb"}),
                                      headers=env.relay_headers(None, **{"X-CW-User": local_user}))
            assert r.status == 201 and (await r.json())["created_by"] is None
            r = await env.client.post("/api/jobs", data=json.dumps({"name": "y", "type": "pcb"}),
                                      headers=env.relay_headers(RELAY_USER, **{"X-CW-User": local_user}))
            assert (await r.json())["created_by"] == {"name": "Jan Novák", "email": "jan.novak@example.com"}

    run(main())


@BOTH
def test_forged_relay_user_without_secret_ignored(tmp_path, fake):
    from urllib.parse import quote

    forged = quote(json.dumps({"email": "boss@example.com", "name": "Boss"}), safe="")

    async def main():
        async with Env(tmp_path, fake) as env:
            h = env.headers(**{"X-CW-Relay-User": forged})
            r = await env.client.get("/api/info", headers=h)
            info = await r.json()
            assert info["relay"] is False and info["user"] is None
            r = await env.client.post("/api/jobs", data=json.dumps({"name": "x", "type": "pcb"}), headers=h)
            assert r.status == 201 and (await r.json())["created_by"] is None
            h["X-CW-User"] = quote(json.dumps({"name": "Jana"}), safe="")
            r = await env.client.post("/api/jobs", data=json.dumps({"name": "x", "type": "pcb"}), headers=h)
            assert (await r.json())["created_by"] == {"name": "Jana", "email": None}

    run(main())


@BOTH
@pytest.mark.parametrize("configured", [True, False])
def test_wrong_or_unconfigured_relay_secret_403(tmp_path, fake, configured):
    async def main():
        async with Env(tmp_path, fake, relay_secret="auto" if configured else None) as env:
            for secret in ("wrong", "", "x" * 64, security.new_relay_secret()):
                h = env.relay_headers(RELAY_USER, secret=secret)
                r = await env.client.get("/api/state", headers=h)
                assert r.status == 403 and (await r.json())["error"] == "bad_relay", secret
                r = await env.client.post("/api/jobs", data=json.dumps({"name": "x", "type": "pcb"}), headers=h)
                assert r.status == 403 and (await r.json())["error"] == "bad_relay"
            assert env.store.list() == []

    run(main())


@BOTH
def test_relay_requests_keep_host_origin_csrf_checks(tmp_path, fake):
    async def main():
        async with Env(tmp_path, fake) as env:
            data = json.dumps({"name": "x", "type": "pcb"})
            for h, status, err in ((env.relay_headers(RELAY_USER, Origin="http://evil.example"), 403, "bad_origin"),
                                   (env.relay_headers(RELAY_USER, **{"X-CSRF-Token": "x"}), 403, "bad_csrf"),
                                   (env.relay_headers(RELAY_USER, **{"Content-Type": "text/plain"}), 415,
                                    "bad_content_type"),
                                   (env.relay_headers(RELAY_USER, Host="carvera-hub.example.com"), 403, "bad_host")):
                r = await env.client.post("/api/jobs", data=data, headers=h)
                assert r.status == status and (await r.json())["error"] == err, h
            assert env.store.list() == []

    run(main())


def test_relay_never_reaches_fake_endpoints(tmp_path):
    async def main():
        async with Env(tmp_path, True) as env:
            r = await env.client.post("/api/fake/scenario", data=json.dumps({"name": "alarm"}),
                                      headers=env.relay_headers(RELAY_USER))
            assert r.status == 404 and (await r.json())["error"] == "not_relayed"
            r = await env.client.post("/api/fake/scenario", data=json.dumps({"name": "alarm"}), headers=env.headers())
            assert r.status == 200

    run(main())


@BOTH
@pytest.mark.parametrize("streamed", [False, True], ids=["content_length", "chunked"])
def test_relay_body_over_limit_413(tmp_path, fake, streamed, monkeypatch):
    """Relay requests over RELAY_MAX_BODY: refused from Content-Length, or while reading a streamed body;
    nothing is stored. The same body on the local web passes."""
    monkeypatch.setattr(security, "RELAY_MAX_BODY", 4000)
    from aiohttp import FormData

    big = b"G0 X0\n" * 2000  # 12 kB

    def body():
        fd = FormData(default_to_multipart=True)
        fd.add_field("files", big, filename="x-F_Cu.gbr", content_type="application/octet-stream")
        payload = fd()
        if not streamed:
            return payload, payload.headers["Content-Type"]

        async def gen():
            class W:
                def __init__(self):
                    self.parts = []

                async def write(self, b):
                    self.parts.append(bytes(b))

            w = W()
            await payload.write(w)
            for chunk in w.parts:
                yield chunk

        return gen(), payload.headers["Content-Type"]

    async def main():
        async with Env(tmp_path, fake) as env:
            data, ctype = body()
            r = await env.client.post("/api/jobs", data=data,
                                      headers=env.relay_headers(RELAY_USER, json_body=False, **{"Content-Type": ctype}))
            assert r.status == 413, await r.text()
            assert (await r.json())["error"] == "too_large"
            assert env.store.list() == []
            assert not [x for x in env.store.root.iterdir() if x.name.startswith(".import-")]
            data, ctype = body()
            r = await env.client.post("/api/jobs", data=data,
                                      headers=env.headers(json_body=False, **{"Content-Type": ctype}))
            assert r.status != 413, await r.text()

    run(main())


def test_request_id_on_response_and_relay_log(tmp_path, caplog):
    import logging

    async def main():
        async with Env(tmp_path, True) as env:
            r = await env.client.get("/api/state")
            assert len(r.headers["X-Request-Id"]) == 8  # generated short id
            with caplog.at_level(logging.INFO, logger="carvera_web"):
                r = await env.client.get("/api/state", headers=env.relay_headers(RELAY_USER, **{"X-Request-Id": "abc-123"}))
            assert r.status == 200 and r.headers["X-Request-Id"] == "abc-123"
            assert "relay GET /api/state rid=abc-123 user=jan.novak@example.com" in caplog.text
            r = await env.client.get("/api/state", headers={"X-Request-Id": "bad id\twith spaces"})
            assert r.headers["X-Request-Id"] != "bad id\twith spaces"

    run(main())


def test_log_format_has_request_id():
    import logging

    from carvera_web import logsetup

    f = logsetup.RequestIdFilter()
    rec = logging.LogRecord("carvera_web.x", logging.INFO, __file__, 1, "msg", (), None)
    f.filter(rec)
    assert rec.rid == ""
    tok = logsetup.REQUEST_ID.set("r1")
    try:
        f.filter(rec)
    finally:
        logsetup.REQUEST_ID.reset(tok)
    assert rec.rid == " rid=r1"
    line = logging.Formatter(logsetup.FORMAT, defaults={"rid": ""}).format(rec)
    assert "carvera_web.x rid=r1: msg" in line


class _Uplink:
    def __init__(self, fail=False):
        self.fail = fail

    def status(self):
        if self.fail:
            raise RuntimeError("x")
        return {"enabled": True, "connected": True, "url_host": "relay.example", "since": 1.0, "pod": "p1",
                "last_error": None, "reconnects": 0, "rtt_ms": 12}


@BOTH
@pytest.mark.parametrize("uplink", [None, "ok", "fail"])
def test_health_and_info_uplink(tmp_path, fake, uplink):
    agent = {"ok": _Uplink(), "fail": _Uplink(fail=True), None: None}[uplink]

    async def main():
        async with Env(tmp_path, fake, uplink=agent) as env:
            h = await env.call("GET", "/api/health")
            assert set(h) == {"ok", "boot", "uplink"} and h["ok"] is True and h["boot"] == env.hub.boot
            info = await env.call("GET", "/api/info")
            want = _Uplink().status() if uplink == "ok" else None
            assert h["uplink"] == want and info["uplink"] == want
            r = await env.client.get("/api/health", headers={"Host": "evil.example"})
            assert r.status == 403
            r = await env.client.post("/api/health", data="{}", headers=env.headers())
            assert r.status == 405

    run(main())


# ---- chunked uploads: every endpoint behind the middleware ----------------------------------------
@BOTH
def test_upload_endpoints_behind_security(tmp_path, fake):
    async def main():
        async with Env(tmp_path, fake) as env:
            body = json.dumps({"filename": "a.nc", "size": 10, "field": "file"})
            for h, status, err in (
                    (env.headers(Origin="http://evil.example"), 403, "bad_origin"),
                    ({k: v for k, v in env.headers().items() if k != "Origin"}, 403, "missing_origin"),
                    (env.headers(**{"X-CSRF-Token": "wrong"}), 403, "bad_csrf"),
                    (env.headers(**{"Content-Type": "text/plain"}), 415, "bad_content_type"),
                    (env.headers(**{"Content-Type": "application/octet-stream"}), 415, "bad_content_type"),
                    (env.headers(Host="evil.example:%d" % env.port), 403, "bad_host")):
                r = await env.client.post("/api/uploads", data=body, headers=h)
                assert r.status == status and (await r.json())["error"] == err, h
            up = await env.call("POST", "/api/uploads", json.loads(body), expect=201)
            assert set(up) == {"id", "chunk_bytes"}
            p = "/api/uploads/%s?offset=0" % up["id"]
            octet = {"Content-Type": "application/octet-stream"}
            for h, status, err in (
                    (env.headers(Origin="http://evil.example", **octet), 403, "bad_origin"),
                    (env.headers(**{"X-CSRF-Token": "", **octet}), 403, "bad_csrf"),
                    (env.headers(), 415, "bad_content_type"),  # PUT with JSON
                    (env.headers(**{"Content-Type": "multipart/form-data; boundary=x"}), 415, "bad_content_type"),
                    (env.headers(Host="evil.example:%d" % env.port, **octet), 403, "bad_host")):
                r = await env.client.put(p, data=b"0123456789", headers=h)
                assert r.status == status and (await r.json())["error"] == err, h
            r = await env.client.put(p, data=b"0123456789", headers=env.headers(**octet))
            assert r.status == 200 and (await r.json())["received"] == 10
            dp = "/api/uploads/%s" % up["id"]
            for h, status in ((env.headers(Origin="http://evil.example"), 403), (env.headers(**{"X-CSRF-Token": ""}), 403),
                              (env.headers(**octet), 415)):
                assert (await env.client.delete(dp, data="{}", headers=h)).status == status
            r = await env.client.delete(dp, data="{}", headers=env.headers())
            assert r.status == 200
            # through the relay too (same checks + relay secret)
            r = await env.client.post("/api/uploads", data=body, headers=env.relay_headers(RELAY_USER))
            assert r.status == 201
            rid = (await r.json())["id"]
            r = await env.client.put("/api/uploads/%s?offset=0" % rid, data=b"0123456789",
                                     headers=env.relay_headers(RELAY_USER, json_body=False, **octet))
            assert r.status == 200
            r = await env.client.put("/api/uploads/%s?offset=0" % rid, data=b"0123456789",
                                     headers=env.relay_headers(RELAY_USER, secret="bad", json_body=False, **octet))
            assert r.status == 403

    run(main())


@BOTH
@pytest.mark.parametrize("method,path,body", [
    ("POST", "/api/stocks", {"w": 100, "h": 160}),
    ("POST", "/api/stocks/{id}", {"name": "Jiný"}),
    ("POST", "/api/stocks/{id}/areas/a1", {"status": "used"}),
    ("DELETE", "/api/stocks/{id}/areas/a1", {}),
    ("DELETE", "/api/stocks/{id}", {}),
])
def test_stock_endpoints_behind_security(tmp_path, fake, method, path, body):
    async def main():
        async with Env(tmp_path, fake) as env:
            rec = env.store.stocks.create({"w": 100, "h": 160})
            env.store.stocks.record_run({"mode": "used", "stock_id": rec["id"],
                                         "areas": [{"x0": 0, "y0": 0, "x1": 10, "y1": 10, "kind": "board", "label": "a"}]},
                                        job_id="20260101-000000-abcdef", job_name="j", program_rev=1.0, run_id="r",
                                        result="aborted")
            p = path.format(id=rec["id"])
            data = json.dumps(body)
            before = env.store.stocks.path.read_text()
            for h, status, err in (
                    (env.headers(Origin="http://evil.example"), 403, "bad_origin"),
                    ({k: v for k, v in env.headers().items() if k != "Origin"}, 403, "missing_origin"),
                    (env.headers(**{"X-CSRF-Token": "wrong"}), 403, "bad_csrf"),
                    (env.headers(**{"Content-Type": "text/plain"}), 415, "bad_content_type"),
                    (env.headers(Host="evil.example:%d" % env.port), 403, "bad_host"),
                    # relay: a wrong secret is refused, the relay keeps the Origin check
                    (env.relay_headers(RELAY_USER, secret="bad"), 403, "bad_relay"),
                    (env.relay_headers(RELAY_USER, Origin="http://evil.example"), 403, "bad_origin")):
                r = await env.client.request(method, p, data=data, headers=h)
                assert r.status == status and (await r.json())["error"] == err, (p, h)
            assert env.store.stocks.path.read_text() == before
            # a valid relay request goes through like a local one (and carries a request id)
            r = await env.client.request(method, p, data=data, headers=env.relay_headers(RELAY_USER))
            assert r.status in (200, 201), await r.text()
            assert r.headers.get("X-Request-Id")
            # the GET is same-origin only and has the security headers
            r = await env.client.get("/api/stocks", headers={"Host": "evil.example:%d" % env.port})
            assert r.status == 403
            r = await env.client.get("/api/stocks")
            assert r.status == 200 and r.headers.get("X-Frame-Options") == "DENY"
            r = await env.client.get("/api/stocks", headers=env.relay_headers(RELAY_USER, secret="bad"))
            assert r.status == 403

    run(main())


@BOTH
def test_favicon_served_and_linked(tmp_path, fake):
    """Tab icon: SVG (versioned link in index.html) + /favicon.ico fallback, both plain GETs through the middleware."""
    async def main():
        async with Env(tmp_path, fake) as env:
            html = await (await env.get("/")).text()
            assert 'rel="icon" href="/static/favicon.svg?v=' in html and 'type="image/svg+xml"' in html
            assert 'rel="icon" href="/favicon.ico"' in html
            r = await env.get("/static/favicon.svg")
            assert r.status == 200 and r.content_type == "image/svg+xml"
            assert r.headers["X-Content-Type-Options"] == "nosniff"
            assert b"<svg" in await r.read()
            r = await env.get("/favicon.ico")
            assert r.status == 200 and r.content_type == "image/x-icon"
            assert r.headers["Cache-Control"] == "no-cache"
            assert (await r.read())[:4] == b"\x00\x00\x01\x00"  # ICO header
            # a cross-site page may not get anything more than any other static GET
            r = await env.client.get("/favicon.ico", headers={"Host": "evil.example:%d" % env.port})
            assert r.status == 403

    run(main())
