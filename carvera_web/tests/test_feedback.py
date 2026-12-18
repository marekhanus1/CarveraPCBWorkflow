"""„Chyby a nápady“ board, user identification (X-CW-User / relay), job created_by/uploaded_by, operator.
No teams any more: users are {"name", "email"} (email None on the local web); older data with a team loads."""

import json
import os
import threading
from datetime import datetime, timezone
from urllib.parse import quote

import pytest

from carvera_web import core, feedback
from carvera_web.feedback import FeedbackError, FeedbackStore, parse_user

from .helpers import Env, run

SARKA = {"name": "Šárka Nováková", "email": None}
PETR = {"name": "Petr", "email": None}
JANA = {"name": "Jana", "email": None}


def hdr(user) -> str:
    """Like encodeURIComponent(JSON.stringify(user)) in the page."""
    return quote(json.dumps(user, ensure_ascii=False), safe="-_.!~*'()")


def uh(env, user=SARKA, **extra):
    h = env.headers(**extra)
    if user is not None:
        h["X-CW-User"] = hdr(user)
    return h


# ------------------------------------------------------------------ parse_user
@pytest.mark.parametrize("raw,expected", [
    ({"name": "Šárka"}, {"name": "Šárka", "email": None}),
    ({"name": "  Jan   Novák "}, {"name": "Jan Novák", "email": None}),
    ({"name": "Ja\x00n\x1b"}, {"name": "Jan", "email": None}),
    ({"name": "x" * 40}, {"name": "x" * 40, "email": None}),
    # an old page still sends a team: ignored, whatever it is
    ({"name": "Jana", "team": "Elektro"}, {"name": "Jana", "email": None}),
    ({"name": "Jana", "team": 5}, {"name": "Jana", "email": None}),
    ({"name": "Jana", "team": "y" * 99}, {"name": "Jana", "email": None}),
    # the browser's header never sets an e-mail (only the relay is trusted for it)
    ({"name": "Jana", "email": "boss@example.com"}, {"name": "Jana", "email": None}),
])
def test_parse_user_valid(raw, expected):
    assert parse_user(hdr(raw)) == expected


@pytest.mark.parametrize("header", [
    None, "", "not json", quote("{bad"), hdr(["a", "b"]), hdr({"team": "b"}), hdr({"name": "", "team": "b"}),
    hdr({"name": "   "}), hdr({"name": 1, "team": "b"}), hdr({"name": "x" * 41}), hdr({"email": "a@b.c"}),
    hdr({"name": "\x00\x01", "team": "b"}), "%FF%FE", "x" * 2000,
])
def test_parse_user_invalid(header):
    assert parse_user(header) is None


@pytest.mark.parametrize("raw,expected", [
    ({"email": "jan.novak@example.com", "name": "Jan Novák"}, {"name": "Jan Novák", "email": "jan.novak@example.com"}),
    ({"email": "jan.novak@example.com"}, {"name": "Jan Novak", "email": "jan.novak@example.com"}),
    ({"email": "jan.novak@example.com", "name": ""}, {"name": "Jan Novak", "email": "jan.novak@example.com"}),
    ({"email": "eva_marie-svobodova@example.com", "name": None},
     {"name": "Eva Marie Svobodova", "email": "eva_marie-svobodova@example.com"}),
    ({"email": "petr@example.com", "team": "x"}, {"name": "Petr", "email": "petr@example.com"}),
])
def test_parse_relay_user(raw, expected):
    assert feedback.parse_relay_user(hdr(raw)) == expected


@pytest.mark.parametrize("raw", [{"name": "Jan"}, {"email": "no-at-sign"}, {"email": "a b@c.d"}, {"email": 5},
                                 {"email": "x@" + "y" * 300}, ["a"]])
def test_parse_relay_user_needs_email(raw):
    assert feedback.parse_relay_user(hdr(raw)) is None


def test_name_from_email():
    assert feedback.name_from_email("jan.novak@x") == "Jan Novak"
    assert feedback.name_from_email("JAN_NOVAK@x") == "Jan Novak"
    assert feedback.name_from_email("x--y..z@x") == "X Y Z"
    assert feedback.name_from_email("...@x") == "..."


def test_old_items_with_team_load_without_team(tmp_path):
    fb = FeedbackStore(str(tmp_path))
    it = fb.create("idea", "a", "", SARKA)
    path = tmp_path / (it["id"] + ".json")
    data = json.loads(path.read_text())
    old = {"name": "Petr", "team": "Mechanika"}
    data.update(author={"name": "Šárka", "team": "Elektro"}, votes=[old, {"name": "", "team": "x"}],
                comments=[{"id": "c1", "author": old, "text": "t", "at": "x"}],
                status_history=[{"status": "new", "by": {"name": "Šárka", "team": "Elektro"}, "at": "x", "note": ""}])
    path.write_text(json.dumps(data))
    os.utime(path, ns=(1, 10**18))
    got = fb.get(it["id"])
    assert got["author"] == {"name": "Šárka", "email": None}
    assert got["votes"] == [PETR] and got["comments"][0]["author"] == PETR
    assert got["status_history"][0]["by"] == {"name": "Šárka", "email": None}
    assert "team" not in json.dumps(got) and "team" not in json.dumps(fb.list())
    it = fb.toggle_vote(it["id"], PETR)  # the old vote (name only) is the same person -> removed
    assert it["votes"] == []


# ------------------------------------------------------------------ store
def test_store_create_get_list_filters_counts(tmp_path):
    fb = FeedbackStore(str(tmp_path / "fb"))
    a = fb.create("bug", "Padá generování", "Popis\n\nřádek 2", SARKA,
                  now=datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc))
    b = fb.create("idea", "Tmavý režim", "", PETR, now=datetime(2026, 1, 2, 10, 0, tzinfo=timezone.utc))
    c = fb.create("idea", "Export do PDF", "x" * 500, SARKA, now=datetime(2026, 1, 3, 10, 0, tzinfo=timezone.utc))
    assert feedback.ID_RE.match(a["id"])
    assert a["created_at"] == "2026-01-01T10:00:00Z" and a["status"] == "new" and a["bugreport"] is None
    assert a["status_history"] == [{"status": "new", "by": SARKA, "at": a["created_at"], "note": ""}]
    assert (tmp_path / "fb" / (a["id"] + ".json")).is_file()
    assert fb.get(a["id"]) == a
    res = fb.list()
    assert [i["id"] for i in res["items"]] == [c["id"], b["id"], a["id"]]  # newest first
    assert res["counts"] == {"all": 3, "bug": 1, "idea": 2}
    s = res["items"][0]
    assert set(s) == {"id", "kind", "title", "description_excerpt", "author", "created_at", "status", "votes",
                      "voted", "comments", "bugreport"}
    assert len(s["description_excerpt"]) <= 200 and s["votes"] == 0 and s["voted"] is False
    assert s["bugreport"] is False
    # kind filter does not change counts; status filter does
    res = fb.list(kind="idea")
    assert [i["id"] for i in res["items"]] == [c["id"], b["id"]] and res["counts"]["all"] == 3
    fb.set_status(b["id"], PETR, "done", "hotovo")
    res = fb.list(status="new")
    assert res["counts"] == {"all": 2, "bug": 1, "idea": 1}
    assert {i["id"] for i in res["items"]} == {a["id"], c["id"]}
    res = fb.list(kind="idea", status="done")
    assert [i["id"] for i in res["items"]] == [b["id"]] and res["counts"] == {"all": 1, "bug": 0, "idea": 1}
    with pytest.raises(FeedbackError):
        fb.list(kind="bogus")
    with pytest.raises(FeedbackError):
        fb.list(status="bogus")


def test_store_vote_toggle_comment_status(tmp_path):
    fb = FeedbackStore(str(tmp_path))
    it = fb.create("idea", "Nápad", "", SARKA)
    it = fb.toggle_vote(it["id"], PETR)
    assert it["votes"] == [PETR]
    it = fb.toggle_vote(it["id"], {"name": "Šárka Nováková", "email": "sarka@example.com"})  # e-mail identity
    assert len(it["votes"]) == 2
    it = fb.toggle_vote(it["id"], {"name": "jiné jméno", "email": "SARKA@example.com"})  # same e-mail -> removed
    assert it["votes"] == [PETR]
    assert fb.list(user=PETR)["items"][0]["voted"] is True
    assert fb.list(user=SARKA)["items"][0]["voted"] is False
    assert feedback.with_voted(it, PETR)["voted"] is True and feedback.with_voted(it, None)["voted"] is False
    it = fb.add_comment(it["id"], PETR, "  Souhlas\r\n druhý řádek \x00 ")
    assert it["comments"][0]["text"] == "Souhlas\n druhý řádek" and it["comments"][0]["author"] == PETR
    assert it["comments"][0]["id"] and it["comments"][0]["at"].endswith("Z")
    # identity without an e-mail: the casefolded name; a team (old page) changes nothing
    it = fb.toggle_vote(it["id"], JANA)
    assert it["votes"][-1] == JANA and len(it["votes"]) == 2
    assert fb.list(user={"name": "JANA"})["items"][0]["voted"] is True
    it = fb.toggle_vote(it["id"], {"name": "jana", "team": "Elektro"})  # same name -> removed
    assert it["votes"] == [PETR]
    it = fb.set_status(it["id"], SARKA, "in_progress", "beru si to")
    assert it["status"] == "in_progress"
    assert it["status_history"][-1]["by"] == SARKA and it["status_history"][-1]["note"] == "beru si to"
    assert fb.list()["items"][0]["comments"] == 1


@pytest.mark.parametrize("call", [
    lambda fb, i: fb.add_comment(i, PETR, ""),
    lambda fb, i: fb.add_comment(i, PETR, "x" * 2001),
    lambda fb, i: fb.add_comment(i, None, "ok"),
    lambda fb, i: fb.set_status(i, PETR, "bogus"),
    lambda fb, i: fb.set_status(i, PETR, "done", "x" * 501),
    lambda fb, i: fb.set_status(i, PETR, "done", 5),
    lambda fb, i: fb.toggle_vote(i, {"name": "", "team": "x"}),
    lambda fb, i: fb.toggle_vote(i, {"name": "", "email": "bad"}),
])
def test_store_validation_errors(tmp_path, call):
    fb = FeedbackStore(str(tmp_path))
    it = fb.create("idea", "Nápad", "", SARKA)
    with pytest.raises(FeedbackError) as ei:
        call(fb, it["id"])
    assert ei.value.status == 400
    assert ei.value.to_dict()["error"] == ei.value.message  # Czech message in "error"


@pytest.mark.parametrize("body", [
    {"kind": "x", "title": "a"}, {"kind": "bug", "title": ""}, {"kind": "bug", "title": "  \x00 "},
    {"kind": "bug", "title": "x" * 121}, {"kind": "idea", "title": "a", "description": "x" * 5001},
    {"kind": "idea", "title": "a", "description": 5},
])
def test_validate_new_rejects(body):
    with pytest.raises(FeedbackError) as ei:
        FeedbackStore.validate_new(body)
    assert ei.value.status == 400


def test_store_limits(tmp_path, monkeypatch):
    fb = FeedbackStore(str(tmp_path))
    monkeypatch.setattr(feedback, "MAX_ITEMS", 2)
    monkeypatch.setattr(feedback, "MAX_COMMENTS", 2)
    it = fb.create("idea", "a", "", SARKA)
    fb.create("idea", "b", "", SARKA)
    with pytest.raises(FeedbackError) as ei:
        fb.create("idea", "c", "", SARKA)
    assert ei.value.status == 413 and "max" in ei.value.message
    fb.add_comment(it["id"], PETR, "1")
    fb.add_comment(it["id"], PETR, "2")
    with pytest.raises(FeedbackError) as ei:
        fb.add_comment(it["id"], PETR, "3")
    assert ei.value.status == 400


@pytest.mark.parametrize("bad", ["../x", "..", "20260101-000000-abcd/../x", "20260101-000000-ABCD",
                                 "20260101-000000-abc", "x.json", "", None, "20260101-000000-abcd.json"])
def test_store_id_validation(tmp_path, bad):
    fb = FeedbackStore(str(tmp_path / "fb"))
    (tmp_path / "secret.json").write_text('{"id": "x"}')
    for fn in (lambda: fb.get(bad), lambda: fb.toggle_vote(bad, SARKA), lambda: fb.set_bugreport(bad, "x")):
        with pytest.raises(FeedbackError) as ei:
            fn()
        assert ei.value.status == 404


def test_store_atomic_write_and_corrupt_files(tmp_path, monkeypatch):
    fb = FeedbackStore(str(tmp_path))
    it = fb.create("idea", "a", "", SARKA)
    path = tmp_path / (it["id"] + ".json")
    before = path.read_text()

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(feedback.os, "replace", boom)
    with pytest.raises(OSError):
        fb.add_comment(it["id"], PETR, "nový")
    monkeypatch.undo()
    assert path.read_text() == before  # old content intact
    assert [p.name for p in tmp_path.iterdir()] == [path.name]  # no temp leftovers
    assert fb.get(it["id"])["comments"] == []  # cache not updated with the failed change
    # corrupt / foreign files are skipped by the list
    (tmp_path / "20260101-000000-abcd.json").write_text("{broken")
    (tmp_path / "20260101-000000-abce.json").write_text(json.dumps({"id": "other"}))
    (tmp_path / "notes.txt").write_text("x")
    assert [i["id"] for i in fb.list()["items"]] == [it["id"]]


def test_store_reads_external_change_and_concurrent_votes(tmp_path):
    fb = FeedbackStore(str(tmp_path))
    it = fb.create("idea", "a", "", SARKA)
    users = [{"name": "U%d" % i} for i in range(20)]
    ts = [threading.Thread(target=fb.toggle_vote, args=(it["id"], u)) for u in users]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(fb.get(it["id"])["votes"]) == 20
    # a hand-edited file (new mtime) is re-read
    path = tmp_path / (it["id"] + ".json")
    data = json.loads(path.read_text())
    data["title"] = "ručně"
    path.write_text(json.dumps(data))
    os.utime(path, ns=(1, 10**18))
    assert fb.get(it["id"])["title"] == "ručně"


# ------------------------------------------------------------------ operator (core)
def test_operator_of():
    lu = {"name": "Šárka", "email": "s@x.cz", "job_id": "j", "job_name": "Deska", "file": "deska_1.nc", "at": "x"}
    assert core.operator_of("/sd/gcodes/deska_1.nc", lu, True) == {k: lu[k] for k in ("name", "email", "job_id",
                                                                                         "job_name", "file")}
    assert core.operator_of("/sd/gcodes/deska_1.nc", lu, False) is None  # selected, but no job running
    assert core.operator_of("/sd/gcodes/jiny.nc", lu, True) is None
    assert core.operator_of("", lu, True) is None
    assert core.operator_of("/sd/gcodes/deska_1.nc", None, True) is None
    assert core.operator_of("/sd/gcodes/deska_1.nc", dict(lu, name=None), True) is None
    assert core.operator_of("/sd/gcodes/deska_1.nc", dict(lu, email=None), True)["email"] is None
    assert "team" not in core.operator_of("/sd/gcodes/deska_1.nc", dict(lu, team="E"), True)


def _snap(state, playing, file="/sd/gcodes/a.nc", **kw):
    d = {"ready": True, "connected": True, "state": state, "playing": playing, "file": file}
    d.update(kw)
    return d


def test_hub_snapshot_has_operator_and_last_upload():
    t = [1000.0]
    hub = core.Hub(detector=core.EventDetector(clock=lambda: t[0]), clock=lambda: t[0])
    hub.publish(_snap("Idle", False))
    s = hub.snapshot()
    assert s["operator"] is None and s["last_upload"] is None
    lu = {"name": "Petr", "email": None, "job_id": "j", "job_name": "A", "file": "a.nc", "at": "2026-01-01T00:00:00Z"}
    hub.set_last_upload(lu)
    s = hub.snapshot()
    # file uploaded and selected, but nothing runs yet -> only "last upload"
    assert s["last_upload"] == lu and s["operator"] is None
    hub.publish(_snap("Run", True))  # running
    s = hub.snapshot()
    assert s["operator"]["name"] == "Petr" and s["operator"]["file"] == "a.nc"
    t[0] += 1
    hub.publish(_snap("Pause", True))  # paused
    assert hub.snapshot()["operator"]["name"] == "Petr"
    t[0] += 1
    hub.publish(_snap("Tool", True, target_tool=2))  # waiting for a tool change
    assert hub.snapshot()["operator"]["name"] == "Petr"
    t[0] += 1
    hub.publish(_snap("Run", True, percent=100.0))
    t[0] += 1
    hub.publish(_snap("Idle", False, percent=100.0))  # job ended, same file still selected
    t[0] += 30  # past the detector's finish wait
    hub.publish(_snap("Idle", False, percent=100.0))
    s = hub.snapshot()
    assert s["operator"] is None and s["last_upload"] == lu
    hub.publish(_snap("Run", True, file="/sd/gcodes/b.nc"))  # another file runs
    s = hub.snapshot()
    assert s["operator"] is None and s["last_upload"] == lu


# ------------------------------------------------------------------ API
def test_api_requires_identity(tmp_path):
    async def main():
        async with Env(tmp_path, True) as env:
            for path, body in (("/api/feedback", {"kind": "idea", "title": "a"}),
                               ("/api/feedback/20260101-000000-abcd/vote", {}),
                               ("/api/feedback/20260101-000000-abcd/comments", {"text": "x"}),
                               ("/api/feedback/20260101-000000-abcd/status", {"status": "done"})):
                for user_hdr in (None, "garbage", hdr({"name": "", "team": "x"}), hdr({"team": "x"})):
                    h = env.headers()
                    if user_hdr is not None:
                        h["X-CW-User"] = user_hdr
                    j = await env.call("POST", path, body, expect=400, headers=h)
                    assert j["error"] == "Nejdřív vyplň své jméno." and j["code"] == "user_required"
            assert env.feedback.list()["counts"]["all"] == 0

    run(main())


def test_api_idea_flow_and_list(tmp_path):
    async def main():
        async with Env(tmp_path, True) as env:
            j = await env.call("POST", "/api/feedback", {"kind": "idea", "title": "Tmavý režim",
                                                          "description": "Prosím"}, expect=201, headers=uh(env))
            assert j["kind"] == "idea" and j["author"] == SARKA and j["bugreport"] is None and j["voted"] is False
            assert not env.bugreports.root.exists() or not any(env.bugreports.root.iterdir())
            iid = j["id"]
            j = await env.call("POST", "/api/feedback/%s/vote" % iid, {}, headers=uh(env, PETR))
            assert j["votes"] == [PETR] and j["voted"] is True
            j = await env.call("POST", "/api/feedback/%s/comments" % iid, {"text": "Taky chci"}, expect=201,
                               headers=uh(env, PETR))
            assert j["comments"][0]["text"] == "Taky chci"
            j = await env.call("POST", "/api/feedback/%s/status" % iid, {"status": "in_progress", "note": "dělám"},
                               headers=uh(env))
            assert j["status"] == "in_progress" and j["status_history"][-1]["by"] == SARKA
            r = await env.client.get("/api/feedback?kind=idea", headers={"X-CW-User": hdr(PETR)})
            lst = await r.json()
            assert r.status == 200 and lst["counts"] == {"all": 1, "bug": 0, "idea": 1}
            assert lst["items"][0]["voted"] is True and lst["items"][0]["votes"] == 1
            assert lst["items"][0]["comments"] == 1
            r = await env.client.get("/api/feedback/" + iid, headers={"X-CW-User": hdr(PETR)})
            assert (await r.json())["voted"] is True
            r = await env.client.get("/api/feedback/" + iid)  # GET works without identity
            assert r.status == 200 and (await r.json())["voted"] is False
            r = await env.client.get("/api/feedback?status=bogus")
            assert r.status == 400
            # validation errors
            j = await env.call("POST", "/api/feedback", {"kind": "idea", "title": ""}, expect=400, headers=uh(env))
            assert "Název" in j["error"]
            j = await env.call("POST", "/api/feedback/%s/status" % iid, {"status": "x"}, expect=400, headers=uh(env))
            await env.call("POST", "/api/feedback/%s/comments" % iid, {"text": " "}, expect=400, headers=uh(env))

    run(main())


@pytest.mark.parametrize("bad", ["20260101-000000-abcd", "..", "..%2F..%2Fjobs", "abc", "20260101-000000-ABCD"])
def test_api_unknown_or_invalid_id_404(tmp_path, bad):
    async def main():
        async with Env(tmp_path, True) as env:
            r = await env.client.get("/api/feedback/" + bad)
            assert r.status == 404
            if r.content_type == "application/json":
                assert (await r.json())["error"] == "Položka neexistuje."
            r = await env.client.post("/api/feedback/%s/vote" % bad, data="{}", headers=uh(env))
            assert r.status == 404

    run(main())


def test_api_bug_creates_bugreport_with_author(tmp_path):
    async def main():
        async with Env(tmp_path, True) as env:
            env.adapter.step(0)
            client = {"url": "http://x/#feedback", "js_errors": [{"kind": "error", "message": "boom"}]}
            j = await env.call("POST", "/api/feedback", {"kind": "bug", "title": "Výměna nástroje chybí",
                                                          "description": "Karta se neukázala.", "client": client},
                               expect=201, headers=uh(env, **{"User-Agent": "TB/1"}))
            assert j["bugreport"], j
            folder = env.bugreports.root / j["bugreport"]
            assert folder.is_dir() and "vymena-nastroje-chybi" in j["bugreport"]
            md = (folder / "report.md").read_text(encoding="utf-8")
            assert "Šárka Nováková" in md and "tým" not in md and j["id"] in md
            assert "- **Přes relay:** ne" in md
            assert "Karta se neukázala." in md and "boom" in (folder / "client.json").read_text(encoding="utf-8")
            meta = json.loads((folder / "bugreport.json").read_text(encoding="utf-8"))
            assert meta["author"] == SARKA and meta["feedback_id"] == j["id"]
            assert env.feedback.get(j["id"])["bugreport"] == j["bugreport"]
            lst = await env.call("GET", "/api/feedback")
            assert lst["items"][0]["bugreport"] is True

    run(main())


def test_api_bug_survives_diagnostics_failure(tmp_path, monkeypatch):
    async def main():
        async with Env(tmp_path, True) as env:
            def boom(*a, **k):
                raise RuntimeError("disk")

            monkeypatch.setattr(env.bugreports, "create", boom)
            j = await env.call("POST", "/api/feedback", {"kind": "bug", "title": "X"}, expect=201, headers=uh(env))
            assert j["bugreport"] is None and env.feedback.get(j["id"])["kind"] == "bug"

    run(main())


def test_old_bugreport_endpoint_with_and_without_user(tmp_path):
    async def main():
        async with Env(tmp_path, True) as env:
            r = await env.client.post("/api/bugreport", data=json.dumps({"description": "Bez jména"}),
                                      headers=env.headers())
            j = await r.json()
            assert r.status == 201 and j["feedback_id"] is None
            md = (env.bugreports.root / j["name"] / "report.md").read_text(encoding="utf-8")
            assert "Nahlásil:** neznámý" in md
            r = await env.client.post("/api/bugreport", data=json.dumps({"description": "Se jménem\nvíc"}),
                                      headers=uh(env, PETR))
            j = await r.json()
            assert r.status == 201 and j["feedback_id"]
            item = env.feedback.get(j["feedback_id"])
            assert item["kind"] == "bug" and item["title"] == "Se jménem" and item["bugreport"] == j["name"]
            assert "Petr" in (env.bugreports.root / j["name"] / "report.md").read_text(encoding="utf-8")

    run(main())


async def _gcode_job(env, user=SARKA):
    h = uh(env, user) if user else env.headers()
    job = await env.call("POST", "/api/jobs", {"name": "Deska", "type": "gcode"}, expect=201, headers=h)
    p = env.tmp / "part.nc"
    p.write_bytes(b"(T1 D=1.0 flat)\nG90\nT1 M6\nG0 X0\nM30\n")
    await env.upload(job["id"], "gcode", p)
    return job


def test_job_created_by_uploaded_by_operator_and_restart(tmp_path):
    async def main():
        env = Env(tmp_path, True)
        env.tmp = tmp_path
        async with env:
            env.set_idle_connected()
            job = await _gcode_job(env)
            assert job["created_by"] == SARKA and job["uploaded_by"] is None and job["uploaded_at"] is None
            anon = await _gcode_job(env, user=None)
            assert anon["created_by"] is None
            lst = await env.call("GET", "/api/jobs")
            by_id = {j["id"]: j for j in lst}
            assert by_id[job["id"]]["created_by"] == SARKA and by_id[anon["id"]]["created_by"] is None
            assert (await env.call("GET", "/api/state"))["operator"] is None
            res = await env.call("POST", "/api/jobs/%s/send" % job["id"], {}, headers=uh(env, PETR))
            j = await env.call("GET", "/api/jobs/" + job["id"])
            assert j["uploaded_by"] == PETR and j["uploaded_at"].endswith("Z")
            assert j["uploads"][-1]["by"] == PETR
            st = await env.call("GET", "/api/state")
            assert st["last_upload"]["name"] == "Petr" and st["last_upload"]["file"] == res["file"]
            assert st["last_upload"]["job_id"] == job["id"] and st["last_upload"]["job_name"] == "Deska"
            assert st["operator"] is None  # machine still has the old file selected
            env.adapter.step(0)  # fake upload finishes -> the file is selected in the "Controller"
            st = await env.call("GET", "/api/state")
            assert st["operator"] is None  # selected, but not running
            env.adapter.set_scenario("start")  # the user starts the job in the Controller
            env.adapter.step(0)
            st = await env.call("GET", "/api/state")
            assert st["operator"] == {"name": "Petr", "email": None, "job_id": job["id"], "job_name": "Deska",
                                      "file": res["file"]}
            assert (await env.client.get("/api/teams")).status == 404  # teams are gone
        # restart: last upload is read back from the jobs dir
        env2 = Env(tmp_path, True)
        assert env2.hub.snapshot()["last_upload"]["name"] == "Petr"
        env2.hub.publish({"ready": True, "connected": True, "state": "Run", "playing": True,
                          "file": "/sd/gcodes/" + res["file"]})
        assert env2.hub.snapshot()["operator"]["job_id"] == job["id"]

    run(main())


def test_send_without_user_records_null(tmp_path):
    async def main():
        env = Env(tmp_path, False)
        env.tmp = tmp_path
        async with env:
            env.set_idle_connected()
            job = await _gcode_job(env, user=None)
            await env.call("POST", "/api/jobs/%s/send" % job["id"], {})
            j = await env.call("GET", "/api/jobs/" + job["id"])
            assert j["uploaded_by"] is None and j["uploaded_at"]
            st = await env.call("GET", "/api/state")
            assert st["last_upload"]["name"] is None and st["operator"] is None

    run(main())


def test_api_old_page_sending_team(tmp_path):
    """An old page still sends {"name", "team"}: everything works with the name, the team is dropped."""
    async def main():
        env = Env(tmp_path, True)
        env.tmp = tmp_path
        old = {"name": "Jana", "team": "Elektro"}
        async with env:
            env.set_idle_connected()
            j = await env.call("POST", "/api/feedback", {"kind": "idea", "title": "Bez týmu"}, expect=201,
                               headers=uh(env, old))
            assert j["author"] == JANA
            j = await env.call("POST", "/api/feedback/%s/vote" % j["id"], {}, headers=uh(env, old))
            assert j["votes"] == [JANA] and j["voted"] is True
            j = await env.call("POST", "/api/feedback", {"kind": "bug", "title": "Chyba"}, expect=201,
                               headers=uh(env, old))
            md = (env.bugreports.root / j["bugreport"] / "report.md").read_text(encoding="utf-8")
            assert "- **Nahlásil:** Jana\n" in md and "tým" not in md
            job = await _gcode_job(env, user=old)
            assert job["created_by"] == JANA
            res = await env.call("POST", "/api/jobs/%s/send" % job["id"], {}, headers=uh(env, old))
            j = await env.call("GET", "/api/jobs/" + job["id"])
            assert j["uploaded_by"] == JANA
            env.adapter.step(0)
            env.adapter.set_scenario("start")
            env.adapter.step(0)
            st = await env.call("GET", "/api/state")
            assert st["last_upload"]["name"] == "Jana" and "team" not in st["last_upload"]
            assert st["operator"] == {"name": "Jana", "email": None, "job_id": job["id"], "job_name": "Deska",
                                      "file": res["file"]}
        env2 = Env(tmp_path, True)
        assert env2.hub.snapshot()["last_upload"]["email"] is None

    run(main())


def test_old_job_meta_and_last_upload_with_team_load(tmp_path):
    """meta.json / last_upload.json written by an older version (with team) still load, without team."""
    async def main():
        env = Env(tmp_path, True)
        env.tmp = tmp_path
        async with env:
            job = await _gcode_job(env)
        meta_p = env.store.root / job["id"] / "meta.json"
        meta = json.loads(meta_p.read_text())
        meta["created_by"] = {"name": "Šárka", "team": "Elektro"}
        meta["uploaded_by"] = {"name": "Petr", "team": ""}
        meta["uploads"] = [{"ts": 1, "file": "deska_1.nc", "remote": "/sd/gcodes/deska_1.nc", "status": "done",
                            "by": {"name": "Petr", "team": "M"}}]
        meta_p.write_text(json.dumps(meta))
        (env.store.root / "last_upload.json").write_text(json.dumps(
            {"name": "Petr", "team": "M", "job_id": job["id"], "job_name": "Deska", "file": "deska_1.nc", "at": "x"}))
        env2 = Env(tmp_path, True)
        lu = env2.hub.snapshot()["last_upload"]
        assert lu == {"name": "Petr", "email": None, "job_id": job["id"], "job_name": "Deska", "file": "deska_1.nc",
                      "at": "x"}
        j = env2.store.get(job["id"])
        assert j["created_by"] == {"name": "Šárka", "email": None} and j["uploaded_by"] == PETR
        assert j["uploads"][0]["by"] == PETR
        lst = env2.store.list()
        assert "team" not in json.dumps(lst) and "team" not in json.dumps(j)

    run(main())


def test_bugreport_md_author_wording(tmp_path):
    async def main():
        async with Env(tmp_path, True) as env:
            for user, line in (({"name": "Petr", "team": "Mechanika"}, "- **Nahlásil:** Petr\n"),
                               (JANA, "- **Nahlásil:** Jana\n")):
                r = await env.client.post("/api/bugreport", data=json.dumps({"description": "x"}),
                                          headers=uh(env, user))
                j = await r.json()
                assert r.status == 201
                assert line in (env.bugreports.root / j["name"] / "report.md").read_text(encoding="utf-8")
            r = await env.client.post("/api/bugreport", data=json.dumps({"description": "y"}), headers=env.headers())
            j = await r.json()
            md = (env.bugreports.root / j["name"] / "report.md").read_text(encoding="utf-8")
            assert "- **Nahlásil:** neznámý (uživatel nevyplnil jméno)\n" in md

    run(main())
