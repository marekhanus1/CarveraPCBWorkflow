"""Bug reports: folder contents, security layer, slug/path safety, job attachment caps, list."""

import json
import os
import re

import pytest

from carvera_web import bugreport
from carvera_web.bugreport import BugReportStore, slugify

from .helpers import Env, run

FUSION_NC = b"(T1 D=6. CR=0. - ZMIN=-3. - flat end mill)\nG90\nT1 M6\nS10000 M3\nG0 X0 Y0\nM30\n" + b"G1 X1\n" * 200


async def _gcode_job(env, name="Hliník"):
    job = await env.call("POST", "/api/jobs", {"name": name, "type": "gcode"}, expect=201)
    p = env.tmp / "part.nc"
    p.write_bytes(FUSION_NC)
    await env.upload(job["id"], "gcode", p)
    return job["id"]


def _env(tmp_path):
    env = Env(tmp_path, fake=True)
    env.tmp = tmp_path
    return env


def _all_text(folder):
    out = []
    for root, _dirs, files in os.walk(folder):
        for f in files:
            with open(os.path.join(root, f), "rb") as fh:
                out.append(fh.read().decode("utf-8", errors="replace"))
    return "\n".join(out)


def test_bugreport_created_with_all_files_and_listed(tmp_path):
    async def main():
        async with _env(tmp_path) as env:
            env.adapter.step(0)
            env.hub.publish_line("Playing /sd/gcodes/x.nc", kind=0)
            env.adapter.set_scenario("start")
            for _ in range(5):
                env.adapter.step(1.0)
            client = {"url": "http://127.0.0.1/#status", "viewport": "800x600",
                      "js_errors": [{"kind": "error", "message": "TypeError: x is undefined " + env.sec.csrf_token,
                                     "source": "/static/app.js", "line": 10, "col": 3, "stack": "at f"}],
                      "ui_log": ["12:00 Spojení OK"]}
            r = await env.client.post("/api/bugreport", data=json.dumps(
                {"description": "Výměna nástroje se neukázala\nDruhý řádek", "client": client}),
                headers=env.headers(**{"User-Agent": "TestBrowser/1.0"}))
            j = await r.json()
            assert r.status == 201, j
            name = j["name"]
            assert re.match(r"^\d{8}-\d{6}-vymena-nastroje-se-neukazala$", name), name
            assert "oprav bugreport %s" % name in j["message"]
            folder = env.bugreports.root / name
            for f in ("report.md", "bugreport.json", "state_history.jsonl", "events.jsonl", "serial_tail.log",
                      "client.json"):
                assert (folder / f).is_file(), f
            assert not (folder / "job").exists()
            report = (folder / "report.md").read_text(encoding="utf-8")
            assert "Výměna nástroje se neukázala" in report
            assert "TestBrowser/1.0" in report
            assert "fake-2.2.0c" in report  # firmware version from adapter.machine_info()
            assert "TypeError: x is undefined" in report
            assert "carvera_web.log: logování do souboru není aktivní" in report
            assert "Playing /sd/gcodes/x.nc" in (folder / "serial_tail.log").read_text(encoding="utf-8")
            hist = [json.loads(ln) for ln in (folder / "state_history.jsonl").read_text().splitlines()]
            assert "full" in hist[0] and all("changed" in h for h in hist[1:])
            evs = [json.loads(ln)["type"] for ln in (folder / "events.jsonl").read_text().splitlines()]
            assert "job_started" in evs
            # the CSRF token never ends up in the report
            assert env.sec.csrf_token not in _all_text(folder)
            assert "[CSRF-REDACTED]" in (folder / "client.json").read_text(encoding="utf-8")
            # no temp dirs left
            assert [p.name for p in env.bugreports.root.iterdir()] == [name]

            lst = await env.call("GET", "/api/bugreports")
            assert lst[0]["name"] == name and lst[0]["summary"] == "Výměna nástroje se neukázala"

    run(main())


def test_bugreport_requires_csrf_origin_and_json(tmp_path):
    async def main():
        async with _env(tmp_path) as env:
            body = json.dumps({"description": "x"})
            h = env.headers()
            del h["X-CSRF-Token"]
            r = await env.client.post("/api/bugreport", data=body, headers=h)
            assert r.status == 403 and (await r.json())["error"] == "bad_csrf"
            r = await env.client.post("/api/bugreport", data=body, headers=env.headers(Origin="http://evil.example"))
            assert r.status == 403
            r = await env.client.post("/api/bugreport", data=body,
                                      headers=env.headers(**{"Content-Type": "text/plain"}))
            assert r.status == 415
            assert not env.bugreports.root.exists() or not list(env.bugreports.root.iterdir())

    run(main())


@pytest.mark.parametrize("body,code", [
    ({"description": "   "}, "invalid_description"),
    ({}, "invalid_description"),
    ({"description": "x", "attach_job": True}, "invalid_attach"),
    ({"description": "x", "job_id": "../../etc"}, "invalid_job_id"),
    ({"description": "x" * 20001}, "invalid_description"),
])
def test_bugreport_validation(tmp_path, body, code):
    async def main():
        async with _env(tmp_path) as env:
            j = await env.call("POST", "/api/bugreport", body, expect=400)
            assert j["error"] == code

    run(main())


def test_bugreport_unknown_job_404(tmp_path):
    async def main():
        async with _env(tmp_path) as env:
            await env.call("POST", "/api/bugreport", {"description": "x", "job_id": "20260101-000000-abcdef"},
                           expect=404)

    run(main())


@pytest.mark.parametrize("text,slug", [
    ("../../etc/passwd", "etc-passwd"),
    ("..", "report"),
    ("", "report"),
    ("/", "report"),
    ("Výměna nástroje T2 – žádná notifikace!", "vymena-nastroje-t2-zadna-notifikace"),
    ("a" * 100, "a" * 40),
    ("\x00\n<script>", "script"),
])
def test_slugify_is_path_safe(text, slug):
    s = slugify(text)
    assert s == slug
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", s) and len(s) <= 40


def test_bugreport_names_unique_and_inside_root(tmp_path):
    store = BugReportStore(str(tmp_path / "br"), log_file_fn=lambda: None)
    from datetime import datetime

    from carvera_web import core
    from carvera_web.fake_adapter import FakeAdapter

    hub = core.Hub()
    ad = FakeAdapter(hub)
    now = datetime(2026, 12, 16, 10, 0, 0)
    req = store.validate({"description": "../../../tmp/evil"})
    a = store.create(req, hub=hub, jobs=None, adapter=ad, now=now)
    b = store.create(req, hub=hub, jobs=None, adapter=ad, now=now)
    assert a["name"] == "20261216-100000-tmp-evil" and b["name"] == "20261216-100000-tmp-evil-2"
    for r in (a, b):
        assert os.path.dirname(r["path"]) == str((tmp_path / "br").resolve()) or \
            os.path.dirname(r["path"]) == str(tmp_path / "br")
    assert [x["name"] for x in store.list()] == [b["name"], a["name"]]


def test_bugreport_job_attachment_and_size_cap(tmp_path, monkeypatch):
    async def main():
        async with _env(tmp_path) as env:
            jid = await _gcode_job(env)
            jdir = env.store.job_dir(jid)
            big = jdir / "input" / "huge.gbr"
            big.write_bytes(b"x" * 5000)
            (jdir / "sd").mkdir(exist_ok=True)
            (jdir / "sd" / "copy.nc").write_bytes(b"G0\n")
            os.symlink("/etc/passwd", jdir / "out_link")
            monkeypatch.setattr(bugreport, "MAX_ATTACH_FILE", 4000)
            j = await env.call("POST", "/api/bugreport",
                               {"description": "Job nejde odeslat", "job_id": jid, "attach_job": True}, expect=201)
            folder = env.bugreports.root / j["name"]
            assert (folder / "job" / "meta.json").is_file()
            gcode = [p for p in (folder / "job" / "input").iterdir() if p.suffix == ".nc"]
            assert gcode and gcode[0].read_bytes() == FUSION_NC
            assert not (folder / "job" / "input" / "huge.gbr").exists()
            assert not (folder / "job" / "sd").exists()
            report = (folder / "report.md").read_text(encoding="utf-8")
            assert "huge.gbr vynechán" in report
            assert jid in report
            # without attach_job: only referenced, nothing copied
            j2 = await env.call("POST", "/api/bugreport", {"description": "jen odkaz", "job_id": jid}, expect=201)
            assert not (env.bugreports.root / j2["name"] / "job").exists()

    run(main())


def test_bugreport_includes_log_tail(tmp_path):
    log = tmp_path / "carvera_web.log"
    log.write_text("".join("line %d\n" % i for i in range(3000)))
    from carvera_web import core
    from carvera_web.fake_adapter import FakeAdapter

    store = BugReportStore(str(tmp_path / "br"), log_file_fn=lambda: str(log))
    hub = core.Hub()
    res = store.create(store.validate({"description": "log"}), hub=hub, jobs=None, adapter=FakeAdapter(hub))
    lines = (tmp_path / "br" / res["name"] / "carvera_web.log").read_text().splitlines()
    assert len(lines) == 2000 and lines[0] == "line 1000" and lines[-1] == "line 2999"


def test_info_reports_bugreports_dir_without_absolute_paths(tmp_path):
    async def main():
        async with _env(tmp_path) as env:
            info = await env.call("GET", "/api/info")
            assert info["bugreports_dir"] == "bugreports"
            assert info["boot"] == env.hub.boot
            # no absolute filesystem path anywhere in /api/info
            for k, v in info.items():
                assert not (isinstance(v, str) and v.startswith("/")), (k, v)
            assert str(tmp_path) not in json.dumps(info)

    run(main())
