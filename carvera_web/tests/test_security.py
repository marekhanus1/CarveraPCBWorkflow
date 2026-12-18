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
def test_feedback_gets_and_teams_have_security_headers(tmp_path, fake):
    async def main():
        async with Env(tmp_path, fake) as env:
            for path in ("/api/feedback", "/api/teams"):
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
                    (env.headers(Host="evil.example:%d" % env.port), 403, "bad_host")):
                r = await env.client.request(method, p, data=data, headers=h)
                assert r.status == status and (await r.json())["error"] == err, (p, h)
            assert env.store.stocks.path.read_text() == before
            r = await env.client.request(method, p, data=data, headers=env.headers())
            assert r.status in (200, 201), await r.text()
            # the GET is same-origin only and has the security headers
            r = await env.client.get("/api/stocks", headers={"Host": "evil.example:%d" % env.port})
            assert r.status == 403
            r = await env.client.get("/api/stocks")
            assert r.status == 200 and r.headers.get("X-Frame-Options") == "DENY"

    run(main())
