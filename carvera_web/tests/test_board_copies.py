"""Several pieces of one design in a job: POST /api/jobs/{id}/boards/{bid}/copies."""

import json
import re
import shutil

import pytest

from .helpers import DATA, Env, run

needs_pcb2gcode = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")
TEST_FILES = [(DATA / "test-F_Cu.gbr", "test-F_Cu.gbr"), (DATA / "test-Edge_Cuts.gbr", "test-Edge_Cuts.gbr"),
              (DATA / "test-PTH.drl", "test-PTH.drl")]
TWO_BOARDS = [(p, "a/" + n) for p, n in TEST_FILES] + [(p, "b/" + n.replace("test", "druha")) for p, n in TEST_FILES]


def copies_url(jid, bid="b1"):
    return "/api/jobs/%s/boards/%s/copies" % (jid, bid)


def test_create_reduce_and_names(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES, fields={"name": "Panel"})
            jid = job["id"]
            size = job["boards"][0]["size"]
            assert job["boards"][0]["copies"] == 1
            # no stock: copies in a row right of the last board, same rotation
            job = await env.call("POST", copies_url(jid), {"count": 3})
            b1, c2, c3 = job["boards"]
            assert b1["copies"] == 3 and "copy_of" not in b1
            assert (c2["copy_of"], c2["copy_index"], c3["copy_index"]) == ("b1", 2, 3)
            assert c2["name"] == "test (2)" and c3["name"] == "test (3)"
            # copies show the files / size / drill sizes of their design
            assert c2["files"] == b1["files"] and c2["size"] == size and c2["drill_sizes"] == b1["drill_sizes"]
            assert c2["placement"]["x"] == pytest.approx(size["w"] + 3, abs=0.01)
            assert c3["placement"]["x"] == pytest.approx(2 * (size["w"] + 3), abs=0.01)
            assert job["fits"] is True and not [m for m in job["layout_messages"] if m["level"] == "error"]
            assert '"file"' not in json.dumps(job["boards"])
            # copies own no files on disk
            meta = json.loads((env.store.root / jid / "meta.json").read_text())
            assert meta["boards"][1]["files"] == {"front": None, "back": None, "outline": None, "drills": []}
            lst = await env.call("GET", "/api/jobs")
            assert lst[0]["board_count"] == 3 and lst[0]["design_count"] == 1
            # rename of the design renames the copies
            job = await env.call("POST", "/api/jobs/%s/boards/b1/rename" % jid, {"name": "Blik"})
            assert [b["name"] for b in job["boards"]] == ["Blik", "Blik (2)", "Blik (3)"]
            # fewer pieces: the highest-numbered copy goes first
            job = await env.call("POST", copies_url(jid), {"count": 2})
            assert [b["id"] for b in job["boards"]] == ["b1", c2["id"]] and job["boards"][0]["copies"] == 2
            # the same count changes nothing (no invalidation)
            rev = json.loads((env.store.root / jid / "meta.json").read_text())["input_rev"]
            await env.call("POST", copies_url(jid), {"count": 2})
            assert json.loads((env.store.root / jid / "meta.json").read_text())["input_rev"] == rev
            # new ids are never reused
            job = await env.call("POST", copies_url(jid), {"count": 3})
            assert job["boards"][2]["id"] not in (b1["id"], c2["id"], c3["id"])
            # preview / info of a copy = its design
            r = await env.get("/api/jobs/%s/boards/%s/preview.svg" % (jid, c2["id"]))
            assert r.status == 200 and "<svg" in (await r.text())[:300]
            info = await env.call("GET", "/api/jobs/%s/boards/%s/info" % (jid, c2["id"]))
            assert info["w"] == pytest.approx(size["w"], abs=0.01)

    run(main())


def test_copies_with_stock_are_auto_arranged(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            jid = job["id"]
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock": {"w": 100, "h": 70}, "spacing": 3})
            job = await env.call("POST", copies_url(jid), {"count": 4})
            assert len(job["boards"]) == 4 and job["fits"] is True
            assert not [m for m in job["layout_messages"] if m["level"] == "error"]
            pl = {(b["placement"]["x"], b["placement"]["y"]) for b in job["boards"]}
            assert len(pl) == 4 and job["spacing"] == 3
            # does not fit: saved anyway, fits false + messages
            job = await env.call("POST", copies_url(jid), {"count": 20})
            assert len(job["boards"]) == 20 and job["fits"] is False
            assert any(m["level"] == "error" for m in job["layout_messages"])
            # a copy can be moved / rotated on its own
            cid = job["boards"][1]["id"]
            job = await env.call("POST", "/api/jobs/%s/layout" % jid,
                                 {"placements": {cid: {"x": 50, "y": 40, "rot": 90}}})
            assert next(b for b in job["boards"] if b["id"] == cid)["placement"] == {"x": 50, "y": 40, "rot": 90}

    run(main())


def test_delete_copy_and_design_cascade(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TWO_BOARDS)
            jid = job["id"]
            job = await env.call("POST", copies_url(jid, "b1"), {"count": 4})
            job = await env.call("POST", copies_url(jid, "b2"), {"count": 2})
            ids = [b["id"] for b in job["boards"]]
            copies1 = [b["id"] for b in job["boards"] if b.get("copy_of") == "b1"]
            assert len(ids) == 6 and len(copies1) == 3
            # deleting copy (2) renumbers the others
            job = await env.call("DELETE", "/api/jobs/%s/boards/%s" % (jid, copies1[0]))
            left = [b for b in job["boards"] if b.get("copy_of") == "b1"]
            assert [b["copy_index"] for b in left] == [2, 3] and job["boards"][0]["copies"] == 3
            assert (env.store.root / jid / "input" / "b1").is_dir()  # the design's files stay
            # deleting the design deletes its copies
            job = await env.call("DELETE", "/api/jobs/%s/boards/b1" % jid)
            assert [b["id"] for b in job["boards"]][0] == "b2"
            assert not [b for b in job["boards"] if b.get("copy_of") == "b1"]
            assert len(job["boards"]) == 2 and job["boards"][0]["copies"] == 2

    run(main())


def test_file_change_invalidates_and_copies_follow(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            jid = job["id"]
            job = await env.call("POST", copies_url(jid), {"count": 2})
            rev = job["boards"][1]["rev"]
            meta = env.store._read(jid)
            meta.update(status="ready", result={"outputs": []})
            env.store._write(meta)
            job = await env.post_files("/api/jobs/%s/boards/b1/files/front" % jid,
                                       [(DATA / "test-F_Cu.gbr", "nova-F_Cu.gbr")], expect=200)
            assert job["status"] == "draft" and job["result"] is None
            c = job["boards"][1]
            assert c["rev"] > rev and c["files"]["front"]["name"] == "nova-F_Cu.gbr"
            # copies cannot be renamed / changed / multiplied themselves
            cid = c["id"]
            for path, body in (("/rename", {"name": "x"}), ("/copies", {"count": 2}),
                               ("/roles", {"assignments": [{"name": "nova-F_Cu.gbr", "role": "ignore"}]})):
                r = await env.call("POST", "/api/jobs/%s/boards/%s%s" % (jid, cid, path), body, expect=400)
                assert r["error"] == "board_is_copy"
            await env.post_files("/api/jobs/%s/boards/%s/files/front" % (jid, cid),
                                 [(DATA / "test-F_Cu.gbr", "x-F_Cu.gbr")], expect=400)

    run(main())


def test_validation_busy_and_gcode_job(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            jid = job["id"]
            for body in ({"count": 0}, {"count": 51}, {"count": "3"}, {"count": 2.5}, {"count": True}, {}):
                r = await env.call("POST", copies_url(jid), body, expect=400)
                assert r["error"] == "invalid_count"
            await env.call("POST", copies_url(jid, "b9"), {"count": 2}, expect=404)
            await env.call("POST", copies_url(jid, "x"), {"count": 2}, expect=400)
            await env.call("POST", copies_url(jid), {"count": 50})
            g = await env.call("POST", "/api/jobs", {"name": "g", "type": "gcode"}, expect=201)
            r = await env.call("POST", copies_url(g["id"]), {"count": 2}, expect=400)
            assert r["error"] == "invalid_type"
            env.store._generating.add(jid)
            meta = env.store._read(jid)
            meta["status"] = "generating"
            env.store._write(meta)
            r = await env.call("POST", copies_url(jid), {"count": 2}, expect=409)
            assert r["error"] == "busy"

    run(main())


def test_orphan_copy_in_meta_is_dropped(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            jid = job["id"]
            meta = env.store._read(jid)
            meta["boards"].append({"id": "b7", "name": "x", "copy_of": "b5", "copy_index": 2, "rev": 0,
                                   "files": {"front": None, "back": None, "outline": None, "drills": []},
                                   "placement": {"x": 0, "y": 0, "rot": 0}})
            env.store._write(meta)
            job = await env.call("GET", "/api/jobs/%s" % jid)
            assert [b["id"] for b in job["boards"]] == ["b1"]

    run(main())


@needs_pcb2gcode
def test_generate_copies_one_design(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            single = await env.post_files("/api/jobs", TEST_FILES, fields={"name": "Jedna"})
            await env.call("POST", "/api/jobs/%s/generate" % single["id"], {"drills_available": [0.8, 1.0]}, expect=202)
            one = await env.wait_generated(single["id"])
            job = await env.post_files("/api/jobs", TEST_FILES, fields={"name": "Ctyri"})
            jid = job["id"]
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock": {"w": 100, "h": 70}})
            await env.call("POST", copies_url(jid), {"count": 4})
            await env.call("POST", "/api/jobs/%s/generate" % jid, {"drills_available": [0.8, 1.0]}, expect=202)
            done = await env.wait_generated(jid)
            assert done["status"] == "ready", done["error"]
            assert len(done["result"]["boards"]) == 4 and done["result"]["layout_ok"] is True
            # pcb2gcode ran once: one board directory
            bdirs = sorted(p.name for p in (env.store.root / jid / "out" / "_pcbcam_boards").iterdir()
                           if re.match(r"^b\d+$", p.name))
            assert bdirs == ["b1"]
            m6 = [ln for ln in (env.store.root / jid / "out" / "merged.nc").read_text().splitlines() if ln.startswith("M6")]
            m6_one = [ln for ln in (env.store.root / single["id"] / "out" / "merged.nc").read_text().splitlines()
                      if ln.startswith("M6")]
            assert m6 == m6_one
            assert done["boards"][0]["copies"] == 4

    run(main())


def _inside(job, stock):
    out = []
    for b in job["boards"]:
        p, s = b["placement"], b["size"]
        w, h = (s["h"], s["w"]) if p["rot"] in (90, 270) else (s["w"], s["h"])
        out.append(p["x"] >= -1e-6 and p["y"] >= -1e-6 and p["x"] + w <= stock["w"] + 1e-6
                   and p["y"] + h <= stock["h"] + 1e-6)
    return out


def test_user_job_copies_and_auto_layout_stay_inside_stock(tmp_path):
    """Regression: hub 88x82 + relay 49x31 x3 on 160x100 (spacing 2) - the 3rd relay went above the stock."""
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TWO_BOARDS)
            jid = job["id"]
            meta = env.store._read(jid)
            meta["boards"][0]["size"] = {"w": 49.0, "h": 31.0}
            meta["boards"][1]["size"] = {"w": 88.0, "h": 82.0}
            env.store._write(meta)
            stock = {"w": 160, "h": 100}
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock": stock, "spacing": 2})
            job = await env.call("POST", copies_url(jid, "b1"), {"count": 3})
            assert len(job["boards"]) == 4 and job["fits"] is True and job["overflow"] == []
            assert all(_inside(job, stock))
            assert not [m for m in job["layout_messages"] if m["level"] == "error"]
            job = await env.call("POST", "/api/jobs/%s/layout/auto" % jid, {"stock": stock, "spacing": 2})
            assert job["fits"] is True and all(_inside(job, stock))
            assert not [m for m in job["layout_messages"] if m["level"] == "error"]
            # a smaller stock: does not fit -> placements unchanged, stock saved, fits false + overflow
            before = {b["id"]: b["placement"] for b in job["boards"]}
            small = {"w": 120, "h": 100}
            job = await env.call("POST", "/api/jobs/%s/layout/auto" % jid, {"stock": small, "spacing": 2})
            assert job["fits"] is False and job["overflow"] and job["stock"] == small
            assert {b["id"]: b["placement"] for b in job["boards"]} == before
            # more copies than fit: the ones that do not fit lie right of the stock (visible, flagged)
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock": stock})
            job = await env.call("POST", copies_url(jid, "b1"), {"count": 8})
            assert job["fits"] is False and job["overflow"]
            by_id = {b["id"]: b for b in job["boards"]}
            for bid in job["overflow"]:
                assert by_id[bid]["placement"]["x"] >= stock["w"]
            assert any(m["code"] == "board_outside_stock" for m in job["layout_messages"])

    run(main())
