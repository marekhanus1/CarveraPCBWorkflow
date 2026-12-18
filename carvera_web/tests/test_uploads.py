"""Chunked uploads (/api/uploads + `upload_ref` parts) and the relay identity stored in data."""

import json
import logging

import pytest
from aiohttp import FormData

from carvera_web import jobs as jobs_mod
from carvera_web import uploads

from .helpers import DATA, Env, run

OCTET = {"Content-Type": "application/octet-stream"}
RELAY_USER = {"email": "jan.novak@example.com", "name": "Jan Novák"}
JAN = {"name": "Jan Novák", "email": "jan.novak@example.com"}


@pytest.fixture
def small_chunks(monkeypatch):
    monkeypatch.setattr(uploads, "CHUNK_BYTES", 1000)
    return 1000


async def _put(env, uid, offset, data, expect=200, headers=None):
    r = await env.client.put("/api/uploads/%s?offset=%d" % (uid, offset), data=data,
                             headers=headers or env.headers(**OCTET))
    j = await r.json()
    assert r.status == expect, (r.status, j)
    return j


async def _chunked(env, content: bytes, filename: str, field: str, headers=None) -> str:
    up = await env.call("POST", "/api/uploads", {"filename": filename, "size": len(content), "field": field},
                        expect=201, headers=headers)
    step = up["chunk_bytes"]
    for off in range(0, len(content), step):
        h = None
        if headers is not None:
            h = dict(headers, **OCTET)
        j = await _put(env, up["id"], off, content[off: off + step], headers=h)
        assert j["received"] == min(off + step, len(content))
    return up["id"]


def _staged(env):
    d = env.store.root / uploads.UPLOADS_DIR
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def test_chunk_api_offsets_resend_limits(tmp_path, small_chunks):
    async def main():
        async with Env(tmp_path, True) as env:
            up = await env.call("POST", "/api/uploads", {"filename": "big.nc", "size": 2500, "field": "file"}, expect=201)
            assert up["chunk_bytes"] == 1000
            uid = up["id"]
            assert (await _put(env, uid, 0, b"a" * 1000))["received"] == 1000
            # resend of the last accepted chunk (lost answer) is idempotent
            assert (await _put(env, uid, 0, b"a" * 1000))["received"] == 1000
            # gaps / going back further / ahead are refused with the current position
            for off in (500, 1500, 2000):
                j = await _put(env, uid, off, b"b" * 10, expect=409)
                assert j["error"] == "bad_offset" and j["received"] == 1000
            assert (await _put(env, uid, 1000, b"b" * 1000))["received"] == 2000
            assert (await _put(env, uid, 1000, b"b" * 1000))["received"] == 2000  # resend again
            await _put(env, uid, 0, b"a" * 1000, expect=409)  # only the LAST chunk can be resent
            assert (await _put(env, uid, 2000, b"c" * 1001, expect=413))["error"] == "too_large"  # > chunk_bytes
            assert (await _put(env, uid, 2000, b"c" * 600, expect=413))["error"] == "too_large"  # > declared size
            await _put(env, uid, 2000, b"", expect=400)
            await _put(env, uid, 2000, b"c" * 500)
            staged = env.store.root / uploads.UPLOADS_DIR / (uid + ".part")
            assert staged.read_bytes() == b"a" * 1000 + b"b" * 1000 + b"c" * 500
            r = await env.client.put("/api/uploads/%s?offset=x" % uid, data=b"x", headers=env.headers(**OCTET))
            assert r.status == 400
            await env.call("DELETE", "/api/uploads/" + uid)
            assert not staged.exists()
            await _put(env, uid, 2500, b"x", expect=404)
            await env.call("DELETE", "/api/uploads/" + uid)  # deleting a gone upload = done
            await _put(env, "XYZ", 0, b"x", expect=404)

    run(main())


@pytest.mark.parametrize("body,status", [
    ({"filename": "a.nc", "size": 200 * 2**20 + 1, "field": "file"}, 413),
    ({"filename": "a.nc", "size": 0, "field": "file"}, 400),
    ({"filename": "a.nc", "size": True, "field": "file"}, 400),
    ({"filename": "a.nc", "size": "10", "field": "file"}, 400),
    ({"filename": "", "size": 10, "field": "file"}, 400),
    ({"filename": "a.nc", "size": 10, "field": "bad field"}, 400),
    ({"filename": "a.nc", "size": 10, "field": "upload_ref"}, 400),
    ({"filename": "a.nc", "size": 10, "field": "file", "extra": 1}, 400),
])
def test_chunk_api_create_validation(tmp_path, body, status):
    async def main():
        async with Env(tmp_path, True) as env:
            await env.call("POST", "/api/uploads", body, expect=status)
            assert _staged(env) == []

    run(main())


def test_chunk_sessions_limit_and_expiry(tmp_path, small_chunks, monkeypatch):
    monkeypatch.setattr(uploads, "MAX_SESSIONS", 2)

    async def main():
        async with Env(tmp_path, True) as env:
            store = env.app[uploads.UPLOADS_KEY]
            t = [1000.0]
            store.clock = lambda: t[0]
            a = await env.call("POST", "/api/uploads", {"filename": "a.nc", "size": 10, "field": "file"}, expect=201)
            await env.call("POST", "/api/uploads", {"filename": "b.nc", "size": 10, "field": "file"}, expect=201)
            await env.call("POST", "/api/uploads", {"filename": "c.nc", "size": 10, "field": "file"}, expect=429)
            await _put(env, a["id"], 0, b"0123456789")
            t[0] += 3000  # activity keeps a session alive
            await _put(env, a["id"], 0, b"0123456789")
            t[0] += 1000  # b: 4000 s idle -> expired; a: 1000 s
            await env.call("POST", "/api/uploads", {"filename": "c.nc", "size": 10, "field": "file"}, expect=201)
            assert len(_staged(env)) == 2
            t[0] += 3601
            await _put(env, a["id"], 10, b"x", expect=404)
            # an expired session cannot be used
            job = await env.call("POST", "/api/jobs", {"name": "G", "type": "gcode"}, expect=201)
            fd = FormData(default_to_multipart=True)
            fd.add_field("upload_ref", a["id"])
            r = await env.client.post("/api/jobs/%s/files/gcode" % job["id"], data=fd, headers=env.headers(json_body=False))
            assert r.status == 400 and (await r.json())["error"] == "invalid_upload_ref"
            await env.call("POST", "/api/uploads", {"filename": "d.nc", "size": 10, "field": "file"}, expect=201)
            assert len(_staged(env)) == 1  # the sweep removed the expired files

    run(main())


def test_gcode_job_from_chunks(tmp_path, small_chunks):
    """A G-code larger than one chunk, sent in 4 pieces, then used by upload_input via `upload_ref`."""
    gcode = b"(T1 D=1.0 flat)\nG90\nT1 M6\n" + b"G1 X1 Y1 F100\n" * 250 + b"M30\n"
    assert len(gcode) > 3 * 1000

    async def main():
        async with Env(tmp_path, True) as env:
            job = await env.call("POST", "/api/jobs", {"name": "Velký", "type": "gcode"}, expect=201)
            # incomplete upload -> 409, the session stays
            up = await env.call("POST", "/api/uploads", {"filename": "velky.nc", "size": len(gcode), "field": "file"},
                                expect=201)
            await _put(env, up["id"], 0, gcode[:1000])
            fd = FormData(default_to_multipart=True)
            fd.add_field("upload_ref", up["id"])
            r = await env.client.post("/api/jobs/%s/files/gcode" % job["id"], data=fd, headers=env.headers(json_body=False))
            assert r.status == 409 and (await r.json())["error"] == "upload_incomplete"
            await env.call("DELETE", "/api/uploads/" + up["id"])

            uid = await _chunked(env, gcode, "velky.nc", "file")
            fd = FormData(default_to_multipart=True)
            fd.add_field("upload_ref", uid)
            r = await env.client.post("/api/jobs/%s/files/gcode" % job["id"], data=fd, headers=env.headers(json_body=False))
            res = await r.json()
            assert r.status == 200, res
            j = env.store.get(job["id"])
            assert j["inputs"]["gcode"]["file"] == "velky.nc"
            assert (env.store.job_dir(job["id"]) / "input" / "velky.nc").read_bytes() == gcode
            assert _staged(env) == []  # consumed
            r = await env.client.post("/api/jobs/%s/files/gcode" % job["id"], data=fd, headers=env.headers(json_body=False))
            assert r.status == 400 and (await r.json())["error"] == "invalid_upload_ref"  # used only once

    run(main())


def test_upload_input_limit_applies_to_chunked_file(tmp_path, small_chunks, monkeypatch):
    from carvera_web import core

    monkeypatch.setitem(core.INPUT_ROLES, "gcode", (core.GCODE_EXT, 1500))

    async def main():
        async with Env(tmp_path, True) as env:
            job = await env.call("POST", "/api/jobs", {"name": "G", "type": "gcode"}, expect=201)
            uid = await _chunked(env, b"G0 X0\n" * 400, "a.nc", "file")
            fd = FormData(default_to_multipart=True)
            fd.add_field("upload_ref", uid)
            r = await env.client.post("/api/jobs/%s/files/gcode" % job["id"], data=fd, headers=env.headers(json_body=False))
            assert r.status == 413 and (await r.json())["error"] == "too_large"
            assert _staged(env) == []
            assert env.store.get(job["id"])["inputs"] == {}

    run(main())


def test_create_job_and_add_boards_with_upload_refs(tmp_path, monkeypatch):
    """create_job (multipart `files`) with one Gerber sent in chunks + normal file parts, and the board
    file replacement (`file`) from a chunked upload."""
    monkeypatch.setattr(uploads, "CHUNK_BYTES", 100)
    front = (DATA / "test-F_Cu.gbr").read_bytes()
    assert len(front) > 300

    async def main():
        async with Env(tmp_path, True) as env:
            uid = await _chunked(env, front, "test-F_Cu.gbr", "files")
            fd = FormData(default_to_multipart=True)
            fd.add_field("upload_ref", uid)
            for n in ("test-Edge_Cuts.gbr", "test-PTH.drl"):
                fd.add_field("files", (DATA / n).read_bytes(), filename=n, content_type="application/octet-stream")
            r = await env.client.post("/api/jobs", data=fd, headers=env.headers(json_body=False))
            job = await r.json()
            assert r.status == 201, job
            [b] = job["boards"]
            assert b["files"]["front"]["name"] == "test-F_Cu.gbr"
            assert _staged(env) == [] and not [x for x in env.store.root.iterdir() if x.name.startswith(".import-")]
            # replace one board file from a chunked upload (field `file`)
            uid = await _chunked(env, front, "new-F_Cu.gbr", "file")
            fd = FormData(default_to_multipart=True)
            fd.add_field("upload_ref", uid)
            r = await env.client.post("/api/jobs/%s/boards/b1/files/front" % job["id"], data=fd,
                                      headers=env.headers(json_body=False))
            assert r.status == 200, await r.text()
            assert (await r.json())["boards"][0]["files"]["front"]["name"] == "new-F_Cu.gbr"
            # unknown ref -> 400, nothing created
            fd = FormData(default_to_multipart=True)
            fd.add_field("upload_ref", "0" * 32)
            r = await env.client.post("/api/jobs", data=fd, headers=env.headers(json_body=False))
            assert r.status == 400 and (await r.json())["error"] == "invalid_upload_ref"
            assert len(env.store.list()) == 1

    run(main())


def test_import_file_limit_applies_to_chunked_file(tmp_path, small_chunks, monkeypatch):
    monkeypatch.setattr(jobs_mod, "MAX_IMPORT_FILE_BYTES", 1500)

    async def main():
        async with Env(tmp_path, True) as env:
            uid = await _chunked(env, b"G04 x*\n" * 400, "big-F_Cu.gbr", "files")
            fd = FormData(default_to_multipart=True)
            fd.add_field("upload_ref", uid)
            r = await env.client.post("/api/jobs", data=fd, headers=env.headers(json_body=False))
            assert r.status == 413 and (await r.json())["error"] == "too_large"
            assert env.store.list() == [] and _staged(env) == []

    run(main())


def test_jobs_listing_ignores_staging(tmp_path, small_chunks):
    async def main():
        async with Env(tmp_path, True) as env:
            await env.call("POST", "/api/uploads", {"filename": "a.nc", "size": 10, "field": "file"}, expect=201)
            assert len(_staged(env)) == 1
            assert await env.call("GET", "/api/jobs") == []

    run(main())


# ---- relay identity stored in data --------------------------------------------------------------
def test_relay_identity_stored_in_job_send_feedback_and_logs(tmp_path, caplog):
    async def main():
        env = Env(tmp_path, True)
        async with env:
            env.set_idle_connected()
            rh = env.relay_headers(RELAY_USER)
            r = await env.client.post("/api/jobs", data=json.dumps({"name": "Deska", "type": "gcode"}), headers=rh)
            job = await r.json()
            assert job["created_by"] == JAN
            fd = FormData()
            fd.add_field("file", b"(T1 D=1.0 flat)\nG90\nT1 M6\nG0 X0\nM30\n", filename="part.nc")
            r = await env.client.post("/api/jobs/%s/files/gcode" % job["id"], data=fd,
                                      headers=env.relay_headers(RELAY_USER, json_body=False))
            assert r.status == 200
            with caplog.at_level(logging.INFO, logger="carvera_web"):
                r = await env.client.post("/api/jobs/%s/send" % job["id"], data="{}", headers=rh)
                res = await r.json()
            assert r.status == 200, res
            assert "relay SEND job=%s" % job["id"] in caplog.text and "by=jan.novak@example.com" in caplog.text
            j = await env.call("GET", "/api/jobs/" + job["id"])
            assert j["uploaded_by"] == JAN and j["uploads"][-1]["by"] == JAN
            st = await env.call("GET", "/api/state")
            assert st["last_upload"]["name"] == "Jan Novák" and st["last_upload"]["email"] == "jan.novak@example.com"
            # feedback via the relay: author / vote / comment with the e-mail
            r = await env.client.post("/api/feedback", data=json.dumps({"kind": "bug", "title": "Chyba"}), headers=rh)
            item = await r.json()
            assert r.status == 201 and item["author"] == JAN
            md = (env.bugreports.root / item["bugreport"] / "report.md").read_text(encoding="utf-8")
            assert "- **Nahlásil:** Jan Novák <jan.novak@example.com>" in md and "- **Přes relay:** ano" in md
            r = await env.client.post("/api/feedback/%s/vote" % item["id"], data="{}", headers=rh)
            assert (await r.json())["votes"] == [JAN]
            r = await env.client.post("/api/feedback/%s/comments" % item["id"], data=json.dumps({"text": "x"}), headers=rh)
            assert (await r.json())["comments"][0]["author"] == JAN
            # the same person's name on the local web without the e-mail is a different voter
            from urllib.parse import quote

            lh = env.headers(**{"X-CW-User": quote(json.dumps({"name": "Jan Novák"}), safe="")})
            r = await env.client.post("/api/feedback/%s/vote" % item["id"], data="{}", headers=lh)
            assert len((await r.json())["votes"]) == 2
        env2 = Env(tmp_path, True)  # restart keeps the e-mail of the last upload
        assert env2.hub.snapshot()["last_upload"]["email"] == "jan.novak@example.com"

    run(main())


def test_history_operator_with_email(tmp_path):
    from carvera_web import history

    async def main():
        async with Env(tmp_path, True) as env:
            rec = env.app[history.HISTORY_KEY]
            rec.store.save({"id": "r1", "started_ts": 1.0, "started_at": history.iso(1.0), "result": "completed",
                            "operator": {"name": "Jan Novák", "email": "jan.novak@example.com"}, "tools": []})
            rec.store.save({"id": "r2", "started_ts": 2.0, "started_at": history.iso(2.0), "result": "completed",
                            "operator": {"name": "Eva", "team": "R&D"}, "tools": []})  # older record
            j = await env.call("GET", "/api/history")
            ops = {i["id"]: i["operator"] for i in j["items"]}
            assert ops == {"r1": JAN, "r2": {"name": "Eva", "email": None}}
            j = await env.call("GET", "/api/history?user=jan.novak%40example.com")
            assert [i["id"] for i in j["items"]] == ["r1"]

    run(main())
