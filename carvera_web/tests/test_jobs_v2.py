"""Multi-board jobs over HTTP: import of many files / ZIP / folder, boards, role fixes, layout,
options (double-sided), previews, outputs, send of an output, repeat (clone), migration of
single-board jobs of older versions."""

import io
import json
import shutil
import zipfile
from urllib.parse import quote

import pytest

from carvera_web import jobs as jobs_mod

from .helpers import DATA, Env, run

needs_pcb2gcode = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")
KICAD = DATA / "import" / "kicad"
TEST_FILES = [(DATA / "test-F_Cu.gbr", "test-F_Cu.gbr"), (DATA / "test-Edge_Cuts.gbr", "test-Edge_Cuts.gbr"),
              (DATA / "test-PTH.drl", "test-PTH.drl")]
USER = quote(json.dumps({"name": "Šárka", "team": "Elektro"}, ensure_ascii=False), safe="")  # team: ignored

FUSION_NC = b"%\n(T1 D=6. CR=0. - ZMIN=-3. - flat end mill)\nG90 G94\nT1 M6\nS10000 M3\nG0 X0 Y0\nG1 X10 F500\nM30\n%\n"


def _zip(members: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def _no_import_dirs(env):
    return not [p for p in env.store.root.iterdir() if p.name.startswith(jobs_mod.IMPORT_PREFIX)]


async def _gcode_job(env, name="g"):
    job = await env.call("POST", "/api/jobs", {"name": name, "type": "gcode"}, expect=201)
    nc = env.store.root.parent / "x.nc"
    nc.write_bytes(FUSION_NC)
    await env.upload(job["id"], "gcode", nc)
    return job["id"]


# ---- import ------------------------------------------------------------------------------------
def test_create_job_from_files(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES, headers=env.headers(json_body=False, **{"X-CW-User": USER}))
            assert job["kind"] == job["type"] == "pcb" and job["status"] == "draft"
            assert job["name"] == "test" and job["name_auto"] is True
            assert job["created_by"] == {"name": "Šárka", "email": None}
            [b] = job["boards"]
            assert b["id"] == "b1" and b["placement"] == {"x": 0, "y": 0, "rot": 0}
            assert b["files"]["front"]["name"] == "test-F_Cu.gbr"
            assert b["files"]["outline"]["name"] == "test-Edge_Cuts.gbr" and b["files"]["back"] is None
            assert b["files"]["drills"] == [{"name": "test-PTH.drl", "size": (DATA / "test-PTH.drl").stat().st_size,
                                             "kind": "pth"}]
            assert b["size"]["w"] > 0 and b["size"]["h"] > 0
            assert {s["label"]: s["count"] for s in b["drill_sizes"]} == {"0.8": 4, "1": 2, "2": 1}
            assert job["drill_sizes"] == b["drill_sizes"]
            assert job["stock"] is None and job["double_sided"] is False and job["flip_axis"] == "x"
            assert job["outputs"] == [] and job["stats"] is None and job["cloned_from"] is None
            assert job["import_report"]["ignored"] == []
            # stored under input/b1/, no internal paths in the API
            assert '"file"' not in json.dumps(job["boards"])
            assert sorted(p.name for p in (env.store.root / job["id"] / "input" / "b1").iterdir()) == [
                "test-Edge_Cuts.gbr", "test-F_Cu.gbr", "test-PTH.drl"]
            assert _no_import_dirs(env)
            # name given explicitly + listing fields
            job2 = await env.post_files("/api/jobs", TEST_FILES, fields={"name": "Moje deska"})
            assert job2["name"] == "Moje deska" and job2["name_auto"] is False
            lst = await env.call("GET", "/api/jobs")
            assert lst[0]["board_count"] == 1 and lst[0]["kind"] == "pcb" and "est_time_s" in lst[0]

    run(main())


def test_multipart_create_without_files_is_plain_create(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", [], fields={"name": "G", "type": "gcode"})
            assert job["type"] == "gcode" and job["boards"] == []
            await env.post_files("/api/jobs", TEST_FILES, fields={"type": "gcode"}, expect=400)

    run(main())


def test_folder_upload_two_boards_and_ignored_files(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            files = [(p, "projekt/test/" + n) for p, n in TEST_FILES]
            files += [(KICAD / n, "projekt/blink/" + n) for n in
                      ("blink-F_Cu.gbr", "blink-Edge_Cuts.gbr", "blink-PTH.drl", "blink-NPTH.drl", "blink-F_Mask.gbr")]
            files += [(b"hello", "projekt/README.txt"), (b"x", "projekt/.DS_Store"), (b"", "projekt/empty.gbr")]
            job = await env.post_files("/api/jobs", files)
            assert len(job["boards"]) == 2
            by_name = {b["name"]: b for b in job["boards"]}
            assert set(by_name) == {"test", "blink"}
            blink = by_name["blink"]
            assert sorted(d["kind"] for d in blink["files"]["drills"]) == ["npth", "pth"]
            assert blink["files"]["front"]["name"] == "projekt/blink/blink-F_Cu.gbr"
            # second board placed right of the first one
            first, second = job["boards"]
            assert second["placement"]["x"] >= first["size"]["w"] + jobs_mod.DEFAULT_SPACING_MM - 1e-6
            ignored = {i["name"] for i in job["import_report"]["ignored"]}
            assert "projekt/README.txt" in ignored and "projekt/blink/blink-F_Mask.gbr" in ignored
            assert not any(".DS_Store" in n for n in ignored)
            # a Gerber without a role is kept so the user can assign it
            assert [u["name"] for u in job["unassigned"]] == ["projekt/blink/blink-F_Mask.gbr"]
            assert _no_import_dirs(env)

    run(main())


def test_zip_upload_and_zip_slip_rejected(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            data = _zip({"gerber/" + n: p.read_bytes() for p, n in TEST_FILES})
            job = await env.post_files("/api/jobs", [(data, "deska.zip")])
            [b] = job["boards"]
            assert b["files"]["front"]["name"] == "deska.zip/gerber/test-F_Cu.gbr"
            assert not list((env.store.root / job["id"] / "input").rglob("*.zip"))
            evil = _zip({"../evil-F_Cu.gbr": (DATA / "test-F_Cu.gbr").read_bytes()})
            r = await env.post_files("/api/jobs", [(evil, "evil.zip")], expect=400)
            assert r["error"] == "invalid_zip"
            r = await env.post_files("/api/jobs", [(b"not a zip", "bad.zip")], expect=400)
            assert r["error"] == "invalid_zip"
            assert len(env.store.list()) == 1 and _no_import_dirs(env)
            assert not (tmp_path / "jobs" / "evil-F_Cu.gbr").exists() and not (tmp_path / "evil-F_Cu.gbr").exists()

    run(main())


def test_upload_limits(tmp_path, monkeypatch):
    async def main():
        async with Env(tmp_path) as env:
            monkeypatch.setattr(jobs_mod, "MAX_IMPORT_FILE_BYTES", 100)
            r = await env.post_files("/api/jobs", TEST_FILES, expect=413)
            assert r["error"] == "too_large"
            monkeypatch.setattr(jobs_mod, "MAX_IMPORT_FILE_BYTES", 10**8)
            monkeypatch.setattr(jobs_mod, "MAX_IMPORT_BYTES", 500)
            r = await env.post_files("/api/jobs", TEST_FILES, expect=413)
            assert r["error"] == "too_large"
            monkeypatch.setattr(jobs_mod, "MAX_IMPORT_BYTES", 10**8)
            monkeypatch.setattr(jobs_mod, "MAX_IMPORT_FILES", 2)
            r = await env.post_files("/api/jobs", TEST_FILES, expect=413)
            assert r["error"] == "too_many_files"
            assert env.store.list() == [] and _no_import_dirs(env)
            # nothing usable in the upload
            monkeypatch.setattr(jobs_mod, "MAX_IMPORT_FILES", 300)
            r = await env.post_files("/api/jobs", [(b"hello", "readme.txt")], expect=400)
            assert r["error"] == "no_boards" and env.store.list() == []

    run(main())


def test_add_rename_delete_boards(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            jid = job["id"]
            job = await env.post_files("/api/jobs/%s/boards" % jid,
                                       [(KICAD / n, n) for n in ("blink-F_Cu.gbr", "blink-Edge_Cuts.gbr", "blink-PTH.drl")])
            assert [b["id"] for b in job["boards"]] == ["b1", "b2"] and job["added_boards"] == ["b2"]
            job = await env.call("POST", "/api/jobs/%s/boards/b2/rename" % jid, {"name": "  Blikač "})
            assert job["boards"][1]["name"] == "Blikač"
            await env.call("POST", "/api/jobs/%s/boards/b2/rename" % jid, {"name": ""}, expect=400)
            await env.call("POST", "/api/jobs/%s/boards/b9/rename" % jid, {"name": "x"}, expect=404)
            await env.call("POST", "/api/jobs/%s/boards/..%%2Fx/rename" % jid, {"name": "x"}, expect=400)
            job = await env.call("DELETE", "/api/jobs/%s/boards/b1" % jid)
            assert [b["id"] for b in job["boards"]] == ["b2"]
            assert not (env.store.root / jid / "input" / "b1").exists()
            assert {s["label"] for s in job["drill_sizes"]} == {s["label"] for s in job["boards"][0]["drill_sizes"]}
            await env.call("DELETE", "/api/jobs/%s/boards/b1" % jid, expect=404)
            await env.post_files("/api/jobs/%s/boards" % jid, [], expect=400)
            # new ids never reuse a deleted one
            job = await env.post_files("/api/jobs/%s/boards" % jid, TEST_FILES)
            assert [b["id"] for b in job["boards"]] == ["b2", "b3"]
            # boards only for PCB jobs
            gid = await _gcode_job(env)
            await env.post_files("/api/jobs/%s/boards" % gid, TEST_FILES, expect=400)

    run(main())


def test_role_fixes(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            files = [(KICAD / n, n) for n in ("blink-F_Cu.gbr", "blink-Edge_Cuts.gbr", "blink-PTH.drl", "blink-F_Mask.gbr")]
            job = await env.post_files("/api/jobs", files)
            jid = job["id"]
            p = "/api/jobs/%s/boards/b1/roles" % jid
            # the mask file is unassigned -> make it the back copper; the front is ignored
            job = await env.call("POST", p, {"assignments": [{"name": "blink-F_Mask.gbr", "role": "back"},
                                                             {"name": "blink-F_Cu.gbr", "role": "ignore"}]})
            b = job["boards"][0]
            assert b["files"]["back"]["name"] == "blink-F_Mask.gbr" and b["files"]["front"] is None
            assert [(u["name"], u["reason"]) for u in job["unassigned"]] == [("blink-F_Cu.gbr", "Ručně vyřazeno")]
            assert b["rev"] >= 2
            # front again; the drill becomes NPTH
            job = await env.call("POST", p, {"assignments": [{"name": "blink-F_Cu.gbr", "role": "front"},
                                                             {"name": "blink-PTH.drl", "role": "drill", "kind": "npth"}]})
            b = job["boards"][0]
            assert b["files"]["front"]["name"] == "blink-F_Cu.gbr" and job["unassigned"] == []
            assert b["files"]["drills"] == [{"name": "blink-PTH.drl", "size": b["files"]["drills"][0]["size"], "kind": "npth"}]
            # replacing an occupied slot pushes the old file to unassigned
            job = await env.call("POST", p, {"assignments": [{"name": "blink-F_Mask.gbr", "role": "front"}]})
            assert job["boards"][0]["files"]["front"]["name"] == "blink-F_Mask.gbr"
            assert [u["name"] for u in job["unassigned"]] == ["blink-F_Cu.gbr"]
            for body in ({"assignments": []}, {"assignments": [{"name": "nope.gbr", "role": "front"}]},
                         {"assignments": [{"name": "blink-F_Cu.gbr", "role": "laser"}]},
                         {"assignments": [{"name": "blink-F_Cu.gbr", "role": "drill", "kind": "x"}]}, {}):
                await env.call("POST", p, body, expect=400)

    run(main())


def test_replace_single_board_file(tmp_path):
    """POST /boards/{id}/files/{role}: one file for one role ("změnit" / missing NPTH in the page)."""
    async def main():
        async with Env(tmp_path) as env:
            files = [(KICAD / n, n) for n in ("blink-F_Cu.gbr", "blink-Edge_Cuts.gbr", "blink-PTH.drl")]
            job = await env.post_files("/api/jobs", files)
            jid = job["id"]
            base = "/api/jobs/%s/boards/b1/files/" % jid
            # missing NPTH added, PTH kept
            job = await env.post_files(base + "npth", [(KICAD / "blink-NPTH.drl", "blink-NPTH.drl")], expect=200)
            b = job["boards"][0]
            assert sorted((d["name"], d["kind"]) for d in b["files"]["drills"]) == [
                ("blink-NPTH.drl", "npth"), ("blink-PTH.drl", "pth")]
            # back copper added; front replaced -> old front is unassigned
            job = await env.post_files(base + "back", [(KICAD / "blink-B_Cu.gbr", "blink-B_Cu.gbr")], expect=200)
            assert job["boards"][0]["files"]["back"]["name"] == "blink-B_Cu.gbr"
            job = await env.post_files(base + "front", [(KICAD / "blink-F_Cu.gbr", "sub/blink-F_Cu.gbr")], expect=200)
            b = job["boards"][0]
            assert b["files"]["front"]["name"] == "blink-F_Cu (2).gbr"
            assert [(u["name"], u["reason"]) for u in job["unassigned"]] == [("blink-F_Cu.gbr", "Nahrazeno novým souborem")]
            assert b["size"]["w"] > 0 and job["status"] == "draft"
            # PTH replaced
            job = await env.post_files(base + "pth", [(KICAD / "blink-PTH.drl", "new-PTH.drl")], expect=200)
            assert sorted(d["name"] for d in job["boards"][0]["files"]["drills"]) == ["blink-NPTH.drl", "new-PTH.drl"]
            # refused: bad role, wrong extension, two files, unknown board, empty
            await env.post_files(base + "drill", [(KICAD / "blink-PTH.drl", "x.drl")], expect=400)
            await env.post_files(base + "pth", [(KICAD / "blink-F_Cu.gbr", "x.gbr")], expect=400)
            await env.post_files(base + "front", [(KICAD / "blink-PTH.drl", "x.drl")], expect=400)
            await env.post_files(base + "front", [(KICAD / "blink-F_Cu.gbr", "a.gbr"), (KICAD / "blink-F_Cu.gbr", "b.gbr")], expect=400)
            await env.post_files("/api/jobs/%s/boards/b9/files/front" % jid, [(KICAD / "blink-F_Cu.gbr", "a.gbr")], expect=404)
            await env.post_files(base + "front", [], expect=400)
            assert _no_import_dirs(env)

    run(main())


def test_layout_and_auto_layout(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            files = [(p, "a/" + n) for p, n in TEST_FILES] + [(p, "b/" + n.replace("test", "druha")) for p, n in TEST_FILES]
            job = await env.post_files("/api/jobs", files)
            jid = job["id"]
            assert len(job["boards"]) == 2
            w = job["boards"][0]["size"]["w"]
            job = await env.call("POST", "/api/jobs/%s/layout" % jid, {
                "stock": {"w": 100, "h": 80}, "spacing": 2,
                "placements": {"b1": {"x": 0, "y": 0, "rot": 0}, "b2": {"x": 1, "y": 1, "rot": 90}}})
            assert job["stock"] == {"w": 100, "h": 80} and job["spacing"] == 2
            assert job["boards"][1]["placement"] == {"x": 1, "y": 1, "rot": 90}
            assert any(m["code"] == "boards_overlap" and m["level"] == "error" for m in job["layout_messages"])
            # JA-08: GET of the job says it too (step 5 stays blocked after a reload of the page)
            got = await env.call("GET", "/api/jobs/%s" % jid)
            assert any(m["code"] == "boards_overlap" and m["level"] == "error" for m in got["layout_messages"])
            job = await env.call("POST", "/api/jobs/%s/layout" % jid, {
                "placements": {"b2": {"x": w + 5, "y": 0, "rot": 0}}})
            got = await env.call("GET", "/api/jobs/%s" % jid)
            assert not [m for m in got["layout_messages"] if m["level"] == "error"]
            assert job["stock"] == {"w": 100, "h": 80}  # not given -> unchanged
            assert not [m for m in job["layout_messages"] if m["level"] == "error"]
            for body in ({"placements": {"b1": {"x": 0, "y": 0, "rot": 45}}}, {"placements": {"b1": {"x": "a"}}},
                         {"stock": {"w": -1, "h": 5}}, {"stock": {"w": 5}}, {"evil": 1}, {"spacing": 99},
                         {"placements": []}):
                await env.call("POST", "/api/jobs/%s/layout" % jid, body, expect=400)
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"placements": {"b7": {"x": 0, "y": 0}}}, expect=404)
            job = await env.call("POST", "/api/jobs/%s/layout/auto" % jid, {"spacing": 3, "allow_rotate": False})
            assert job["fits"] is True and isinstance(job["layout_messages"], list)
            pl = [b["placement"] for b in job["boards"]]
            assert all(p["rot"] == 0 for p in pl) and pl[0] != pl[1]
            assert not [m for m in job["layout_messages"] if m["level"] == "error"]
            job = await env.call("POST", "/api/jobs/%s/layout/auto" % jid, {"stock": {"w": 10, "h": 10}})
            assert job["fits"] is False and job["stock"] == {"w": 10, "h": 10}
            await env.call("POST", "/api/jobs/%s/layout/auto" % jid, {"allow_rotate": "maybe"}, expect=400)

    run(main())


def test_auto_layout_needs_sizes(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.call("POST", "/api/jobs", {"name": "x", "type": "pcb"}, expect=201)
            r = await env.call("POST", "/api/jobs/%s/layout/auto" % job["id"], {}, expect=400)
            assert r["error"] == "no_sizes"

    run(main())


def test_options(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            p = "/api/jobs/%s/options" % job["id"]
            job = await env.call("POST", p, {"double_sided": True, "flip_axis": "y"})
            assert job["double_sided"] is True and job["flip_axis"] == "y"
            job = await env.call("POST", p, {"double_sided": False})
            assert job["double_sided"] is False and job["flip_axis"] == "y"
            for body in ({}, {"flip_axis": "z"}, {"double_sided": "maybe"}, {"x": 1}):
                await env.call("POST", p, body, expect=400)
            gid = await _gcode_job(env)
            await env.call("POST", "/api/jobs/%s/options" % gid, {"double_sided": True}, expect=400)

    run(main())


# ---- previews ----------------------------------------------------------------------------------
def test_board_preview_headers_cache_and_info(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            jid = job["id"]
            r = await env.get("/api/jobs/%s/boards/b1/preview.svg?layers=outline,front,drills&mirror_back=1" % jid)
            body = await r.text()
            assert r.headers["Content-Type"].startswith("image/svg+xml")
            csp = r.headers["Content-Security-Policy"]
            assert "default-src 'none'" in csp and "style-src 'unsafe-inline'" in csp and "script-src" not in csp
            assert r.headers["X-Content-Type-Options"] == "nosniff"
            assert body.lstrip().startswith("<svg") or "<svg" in body[:200]
            cache = list((env.store.root / jid / jobs_mod.PREVIEW_DIR).glob("board-b1-*.svg"))
            assert len(cache) == 1
            await env.get("/api/jobs/%s/boards/b1/preview.svg" % jid)  # other layers -> other cache file, both kept
            assert len(list((env.store.root / jid / jobs_mod.PREVIEW_DIR).glob("board-b1-*.svg"))) == 2
            for q in ("layers=evil", "layers=front,front", "mirror_back=maybe"):
                r = await env.client.get("/api/jobs/%s/boards/b1/preview.svg?%s" % (jid, q))
                assert r.status == 400, q
            assert (await env.client.get("/api/jobs/%s/boards/b5/preview.svg" % jid)).status == 404
            info = await env.call("GET", "/api/jobs/%s/boards/b1/info" % jid)
            assert info["w"] == job["boards"][0]["size"]["w"] and {"min_x", "max_y"} <= set(info)
            # no generated output yet
            assert (await env.client.get("/api/jobs/%s/outputs/0/preview.svg" % jid)).status == 404
            assert (await env.client.get("/api/jobs/%s/outputs/x/preview.svg" % jid)).status == 400
            # ZIP download does not contain the preview cache
            r = await env.get("/api/jobs/%s/zip" % jid)
            names = zipfile.ZipFile(io.BytesIO(await r.read())).namelist()
            assert any(n.endswith("input/b1/test-F_Cu.gbr") for n in names) and not any(".preview" in n for n in names)

    run(main())


def test_unsafe_svg_is_never_served(tmp_path, monkeypatch):
    from pcbcam import preview

    monkeypatch.setattr(preview, "board_svg", lambda *a, **k: '<svg onload="alert(1)"></svg>')

    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            r = await env.client.get("/api/jobs/%s/boards/b1/preview.svg" % job["id"])
            assert r.status == 500 and (await r.json())["error"] == "preview_unsafe"
            assert not list((env.store.root / job["id"]).rglob("board-*.svg"))

    run(main())


def test_gcode_job_outputs_preview_and_send_output_index(tmp_path):
    async def main():
        async with Env(tmp_path, fake=False) as env:
            gid = await _gcode_job(env, "Hliník")
            job = await env.call("GET", "/api/jobs/" + gid)
            [o] = job["outputs"]
            assert o["index"] == 0 and o["sd_name"] is None and o["file"] == "x.nc"
            # JQ-18: what the G-code job's preview block shows – time estimate and the range of the moves
            b = o["stats"]["bounds"]
            assert o["stats"]["est_time_s"] > 0 and {"min_x", "max_x", "min_y", "max_y", "min_z", "max_z"} <= set(b)
            assert job["stats"] == o["stats"]
            r = await env.get("/api/jobs/%s/outputs/0/preview.svg" % gid)
            assert r.headers["Content-Type"].startswith("image/svg+xml") and "sandbox" in r.headers["Content-Security-Policy"]
            assert (await (await env.get("/api/jobs/%s/outputs/0/gcode" % gid)).read()) == FUSION_NC
            assert (await env.client.get("/api/jobs/%s/gcode?output=1" % gid)).status == 404
            env.set_idle_connected()
            await env.call("POST", "/api/jobs/%s/send" % gid, {"output": 1}, expect=404)
            await env.call("POST", "/api/jobs/%s/send" % gid, {"output": "x"}, expect=400)
            r = await env.call("POST", "/api/jobs/%s/send" % gid, {"output": 0},
                               headers=env.headers(**{"X-CW-User": USER}))
            assert r["output"] == 0 and r["file"].startswith("Hlinik_")
            job = await env.call("GET", "/api/jobs/" + gid)
            assert job["outputs"][0]["sd_name"] == r["file"] and job["uploads"][0]["output"] == 0
            assert job["uploaded_by"]["name"] == "Šárka"

    run(main())


# ---- repeat (clone) ----------------------------------------------------------------------------
def test_clone_copies_inputs_layout_options_and_params(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES, fields={"name": "Originál"})
            jid = job["id"]
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock": {"w": 100, "h": 70},
                                                                 "placements": {"b1": {"x": 5, "y": 6, "rot": 0}}})
            await env.call("POST", "/api/jobs/%s/options" % jid, {"flip_axis": "y"})
            meta = env.store._read(jid)
            meta["selection"] = {"tools": {"isolation": "vbit-0.2"}, "drills_available": [0.8, 1.0],
                                 "options": {"m118_tool_messages": True, "auto_ext_out": False}}
            env.store._write(meta)
            new = await env.call("POST", "/api/jobs/%s/clone" % jid,
                                 {"params": {"options": {"auto_ext_out": True}}},
                                 headers=env.headers(**{"X-CW-User": USER}), expect=201)
            assert new["id"] != jid and new["cloned_from"] == jid and new["name"] == "Originál (kopie)"
            assert new["created_by"] == {"name": "Šárka", "email": None} and new["status"] == "draft"
            assert new["stock"] == {"w": 100, "h": 70} and new["flip_axis"] == "y"
            assert new["boards"][0]["placement"] == {"x": 5, "y": 6, "rot": 0}
            assert new["boards"][0]["files"] == job["boards"][0]["files"]
            assert new["selection"]["tools"] == {"isolation": "vbit-0.2"}
            assert new["selection"]["options"]["auto_ext_out"] is True
            assert new["uploads"] == [] and new["result"] is None
            assert (env.store.root / new["id"] / "input" / "b1" / "test-F_Cu.gbr").is_file()
            # the copy is independent
            await env.call("DELETE", "/api/jobs/" + jid)
            assert (await env.call("GET", "/api/jobs/" + new["id"]))["boards"][0]["files"]["front"]
            new2 = await env.call("POST", "/api/jobs/%s/clone" % new["id"], {"name": "Druhá"}, expect=201)
            assert new2["name"] == "Druhá" and new2["created_by"] is None
            # a copy of a copy: "(kopie 2)", not "(kopie) (kopie)"
            new3 = await env.call("POST", "/api/jobs/%s/clone" % new["id"], {}, expect=201)
            assert new3["name"] == "Originál (kopie 2)"
            for body in ({"params": {"tools": {"laser": "x"}}}, {"params": []}, {"generate": "maybe"}, {"x": 1},
                         {"name": ""}):
                await env.call("POST", "/api/jobs/%s/clone" % new["id"], body, expect=400)
            await env.call("POST", "/api/jobs/20260101-000000-abcdef/clone", {}, expect=404)
            gid = await _gcode_job(env)
            g2 = await env.call("POST", "/api/jobs/%s/clone" % gid, {"generate": True}, expect=201)
            assert g2["status"] == "ready" and g2["ready"] is True and g2["gcode_tools"]

    run(main())


@needs_pcb2gcode
def test_clone_and_generate(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            new = await env.call("POST", "/api/jobs/%s/clone" % job["id"],
                                 {"generate": True, "params": {"drills_available": [0.8, 1.0]}}, expect=201)
            assert new["status"] == "generating"
            done = await env.wait_generated(new["id"])
            assert done["status"] == "ready", done["error"]
            [o] = done["outputs"]
            assert o["file"] == "merged.nc" and o["side"] is None and o["stats"]["est_time_s"] > 0
            assert done["stats"]["est_time_s"] == o["stats"]["est_time_s"] and done["stats"]["tools"]
            r = await env.get("/api/jobs/%s/outputs/0/preview.svg" % new["id"])
            assert "<svg" in (await r.text())[:300]

    run(main())


# ---- generation ------------------------------------------------------------------------------
@needs_pcb2gcode
def test_two_boards_generate_and_send(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            files = [(p, "a/" + n) for p, n in TEST_FILES] + [(p, "b/" + n.replace("test", "druha")) for p, n in TEST_FILES]
            job = await env.post_files("/api/jobs", files, fields={"name": "Panel"})
            jid = job["id"]
            await env.call("POST", "/api/jobs/%s/layout/auto" % jid, {"stock": {"w": 150, "h": 100}})
            await env.call("POST", "/api/jobs/%s/generate" % jid, {"drills_available": [0.8, 1.0]}, expect=202)
            done = await env.wait_generated(jid)
            assert done["status"] == "ready", done["error"]
            assert len(done["outputs"]) == 1 and done["result"]["layout_ok"] is True
            env.set_idle_connected()
            r = await env.call("POST", "/api/jobs/%s/send" % jid, {})
            assert r["file"].startswith("Panel_")
            # a layout change makes the result stale
            job = await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock": {"w": 150, "h": 100}})
            assert job["status"] == "draft" and job["outputs"] == [] and job["ready"] is False

    run(main())


@needs_pcb2gcode
def test_double_sided_two_outputs_sent_separately(tmp_path):
    async def main():
        async with Env(tmp_path, fake=False) as env:
            files = [(KICAD / n, n) for n in ("blink-F_Cu.gbr", "blink-B_Cu.gbr", "blink-Edge_Cuts.gbr",
                                              "blink-PTH.drl", "blink-NPTH.drl")]
            job = await env.post_files("/api/jobs", files, fields={"name": "Oboustranná"})
            jid = job["id"]
            assert job["boards"][0]["files"]["back"]["name"] == "blink-B_Cu.gbr"
            await env.call("POST", "/api/jobs/%s/options" % jid, {"double_sided": True})
            await env.call("POST", "/api/jobs/%s/layout/auto" % jid, {"stock": {"w": 100, "h": 80}})
            await env.call("POST", "/api/jobs/%s/generate" % jid, {}, expect=202)
            done = await env.wait_generated(jid, timeout=120)
            assert done["status"] == "ready", done["error"]
            assert [o["side"] for o in done["outputs"]] == ["top", "bottom"]
            # JA-01: the side B toolpath preview shows the alignment pins, side A does not mark them
            assert len(done["result"]["alignment_pins"]) == 2
            b_svg = await (await env.get("/api/jobs/%s/outputs/1/preview.svg" % jid)).text()
            a_svg = await (await env.get("/api/jobs/%s/outputs/0/preview.svg" % jid)).text()
            assert b_svg.count('class="pin"') == 2 and "zarovnávací kolíky" in b_svg
            assert 'class="pins"' not in a_svg
            env.set_idle_connected()
            r0 = await env.call("POST", "/api/jobs/%s/send" % jid, {"output": 0})
            r1 = await env.call("POST", "/api/jobs/%s/send" % jid, {"output": 1})
            assert "_top_" in r0["file"] and "_bottom_" in r1["file"]
            job = await env.call("GET", "/api/jobs/" + jid)
            assert [o["sd_name"] for o in job["outputs"]] == [r0["file"], r1["file"]]
            # V7-02: the job list says per side what is on the SD
            [item] = [x for x in await env.call("GET", "/api/jobs") if x["id"] == jid]
            assert item["outputs_sent"] == [o["sent_current"] for o in job["outputs"]] and len(item["outputs_sent"]) == 2
            meta = env.store._read(jid)  # side A finished uploading (the hub event in real life)
            next(u for u in meta["uploads"] if u["file"] == r0["file"])["status"] = "done"
            env.store._write(meta)
            [item] = [x for x in await env.call("GET", "/api/jobs") if x["id"] == jid]
            assert item["outputs_sent"] == [True, False] and item["sent_current"] is False
            r = await env.get("/api/jobs/%s/outputs/1/gcode" % jid)
            assert "bottom" in r.headers["Content-Disposition"]
            # V7-01: back to single-sided and generated again – the one program is NOT the old side A file
            await env.call("POST", "/api/jobs/%s/options" % jid, {"double_sided": False})
            await env.call("POST", "/api/jobs/%s/generate" % jid, {}, expect=202)
            done = await env.wait_generated(jid, timeout=120)
            assert done["status"] == "ready", done["error"]
            [o] = done["outputs"]
            assert o["sd_name"] is None and o["sd_name_old"] == r0["file"]
            assert "_top_" not in o["sd_pattern"] and o["last_send"] is None
            [item] = [x for x in await env.call("GET", "/api/jobs") if x["id"] == jid]
            assert item["outputs_sent"] == [False] and item["sent_current"] is False
            # and sending it gives the new name to this program only
            r2 = await env.call("POST", "/api/jobs/%s/send" % jid, {"output": 0})
            job = await env.call("GET", "/api/jobs/" + jid)
            assert job["outputs"][0]["sd_name"] == r2["file"] and "_top_" not in r2["file"]
            assert job["outputs"][0]["sd_name_old"] is None
            # V7-09: the history marks the sends of the older (double-sided) program
            assert [u["current"] for u in job["uploads"]] == [False, False, True]

    run(main())


# ---- migration of single-board jobs of older versions -------------------------------------------
def _legacy_job(env, tmp_path):
    j = env.store.create("Stará deska", "pcb")
    d = env.store.root / j["id"]
    for src, role in ((DATA / "test-F_Cu.gbr", "front"), (DATA / "test-Edge_Cuts.gbr", "outline"),
                      (DATA / "test-PTH.drl", "drill")):
        shutil.copyfile(src, d / "input" / (role + src.suffix))
    meta = json.loads((d / "meta.json").read_text())
    for k in ("boards", "board_seq", "unassigned", "stock", "double_sided", "flip_axis", "spacing", "cloned_from",
              "import_report"):
        meta.pop(k, None)
    meta["inputs"] = {r: {"file": r + ext, "original": "old-" + n, "size": 10, "ts": 0}
                      for r, ext, n in (("front", ".gbr", "F_Cu.gbr"), ("outline", ".gbr", "Edge_Cuts.gbr"),
                                        ("drill", ".drl", "PTH.drl"))}
    meta["drill_sizes"] = [{"diameter": 0.8, "label": "0.8", "count": 4}]
    meta["result"] = {"tools": [], "sections": [], "svgs": [], "stderr": "", "warnings": [], "gcode": "out/merged.nc"}
    meta["status"] = "ready"
    (d / "meta.json").write_text(json.dumps(meta))
    (d / "out").mkdir()
    (d / "out" / "merged.nc").write_text("G0 X0\n")
    return j["id"]


def test_legacy_job_is_migrated_on_read(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            jid = _legacy_job(env, tmp_path)
            job = await env.call("GET", "/api/jobs/" + jid)
            [b] = job["boards"]
            assert b["id"] == "b1" and b["name"] == "Stará deska"
            assert b["files"]["front"]["name"] == "old-F_Cu.gbr" and b["files"]["outline"]["name"] == "old-Edge_Cuts.gbr"
            assert b["files"]["drills"][0]["name"] == "old-PTH.drl" and b["files"]["drills"][0]["kind"] == "pth"
            assert job["outputs"][0]["file"] == "merged.nc" and job["outputs"][0]["index"] == 0
            assert job["stock"] is None and job["double_sided"] is False and job["cloned_from"] is None
            assert "boards" not in json.loads((env.store.root / jid / "meta.json").read_text())  # read-only
            # preview of the migrated board works on the old file layout
            r = await env.get("/api/jobs/%s/boards/b1/preview.svg" % jid)
            assert "<svg" in (await r.text())[:300]
            # a change persists the board; old per-role upload replaces board 1's file
            job = await env.upload(jid, "front", DATA / "test-F_Cu.gbr", filename="nova-F_Cu.gbr")
            assert job["boards"][0]["files"]["front"]["name"] == "nova-F_Cu.gbr" and job["status"] == "draft"
            assert json.loads((env.store.root / jid / "meta.json").read_text())["boards"][0]["id"] == "b1"
            # role fix on the migrated board keeps the legacy inputs consistent
            job = await env.call("POST", "/api/jobs/%s/boards/b1/roles" % jid,
                                 {"assignments": [{"name": "old-Edge_Cuts.gbr", "role": "ignore"}]})
            assert "outline" not in job["inputs"] and job["boards"][0]["files"]["outline"] is None
            # adding a board to a migrated job
            job = await env.post_files("/api/jobs/%s/boards" % jid, TEST_FILES)
            assert [b["id"] for b in job["boards"]] == ["b1", "b2"]

    run(main())


def test_old_per_role_upload_creates_board(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.call("POST", "/api/jobs", {"name": "nová", "type": "pcb"}, expect=201)
            assert job["boards"] == []
            jid = job["id"]
            await env.upload(jid, "front", DATA / "test-F_Cu.gbr")
            await env.upload(jid, "outline", DATA / "test-Edge_Cuts.gbr")
            job = await env.upload(jid, "drill", DATA / "test-PTH.drl")
            [b] = job["boards"]
            assert b["files"]["front"]["name"] == "test-F_Cu.gbr" and b["files"]["drills"][0]["name"] == "test-PTH.drl"
            assert b["size"] and b["drill_sizes"] == job["drill_sizes"]
            # replacing the drill file removes the old one
            job = await env.upload(jid, "drill", DATA / "test-PTH.drl", filename="x-NPTH.drl")
            assert [d["kind"] for d in job["boards"][0]["files"]["drills"]] == ["npth"]
            assert sorted(p.name for p in (env.store.root / jid / "input").iterdir()) == ["drill.drl", "front.gbr", "outline.gbr"]

    run(main())


@needs_pcb2gcode
def test_legacy_job_still_generates(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            jid = _legacy_job(env, tmp_path)
            await env.call("POST", "/api/jobs/%s/generate" % jid, {"drills_available": [0.8, 1.0]}, expect=202)
            done = await env.wait_generated(jid)
            assert done["status"] == "ready", done["error"]
            assert done["outputs"][0]["file"] == "merged.nc" and done["result"]["gcode"] == "out/merged.nc"

    run(main())


def test_busy_job_refuses_board_changes(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            jid = job["id"]
            env.store._generating.add(jid)
            meta = env.store._read(jid)
            meta["status"] = "generating"
            env.store._write(meta)
            for path, body in (("/layout", {"stock": None}), ("/options", {"flip_axis": "y"}),
                               ("/boards/b1/rename", {"name": "x"}),
                               ("/boards/b1/roles", {"assignments": [{"name": "test-F_Cu.gbr", "role": "ignore"}]})):
                r = await env.call("POST", "/api/jobs/" + jid + path, body, expect=409)
                assert r["error"] == "busy"
            await env.call("DELETE", "/api/jobs/%s/boards/b1" % jid, expect=409)
            await env.post_files("/api/jobs/%s/boards" % jid, TEST_FILES, expect=409)
            assert _no_import_dirs(env)

    run(main())


# ---- integration fixes ---------------------------------------------------------------------------
def test_concurrent_previews_of_one_board_all_served(tmp_path):
    """The page asks for several layer sets of one board at once: no request may delete the file
    another one is about to serve (was: 404 from the cache clean-up)."""
    import asyncio

    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            jid = job["id"]
            queries = ["", "layers=outline", "layers=front", "layers=drills", "layers=outline,front",
                       "layers=outline,drills", "mirror_back=1", "layers=front,drills&mirror_back=1"] * 3

            async def one(q):
                r = await env.client.get("/api/jobs/%s/boards/b1/preview.svg?%s" % (jid, q))
                return r.status, await r.text()

            res = await asyncio.gather(*(one(q) for q in queries))
            assert all(st == 200 and "<svg" in body for st, body in res), [st for st, _ in res]
            pdir = env.store.root / jid / jobs_mod.PREVIEW_DIR
            assert len(list(pdir.glob("board-b1-*.svg"))) == 8
            assert not list(pdir.glob(".svg-*"))  # no temp files left
            # a new revision of the board (file replaced) drops the old previews
            st = env.store
            with st._lock:
                meta = st._read(jid)
                meta["boards"][0]["rev"] = int(meta["boards"][0].get("rev") or 0) + 1
                st._write(meta)
            r = await env.client.get("/api/jobs/%s/boards/b1/preview.svg" % jid)
            assert r.status == 200
            assert len(list(pdir.glob("board-b1-*.svg"))) == 1

    run(main())


def test_panel_svgs_have_unique_names(tmp_path):
    """Panel / double-sided jobs: pcb2gcode writes one SVG set per board in _pcbcam_boards/bN/ –
    the result lists them with unique names and every one is served."""
    async def main():
        async with Env(tmp_path) as env:
            files = [(p, "a/" + n) for p, n in TEST_FILES] + [(p, "b/" + n.replace("test", "druha")) for p, n in TEST_FILES]
            job = await env.post_files("/api/jobs", files, fields={"name": "Panel"})
            jid = job["id"]
            await env.call("POST", "/api/jobs/%s/layout/auto" % jid, {"stock": {"w": 150, "h": 100}})
            await env.call("POST", "/api/jobs/%s/generate" % jid, {"drills_available": [0.8, 1.0]}, expect=202)
            done = await env.wait_generated(jid)
            assert done["status"] == "ready", done["error"]
            svgs = done["result"]["svgs"]
            assert svgs and len(svgs) == len(set(svgs))
            assert any(n.startswith("_pcbcam_boards__b1__") for n in svgs)
            assert any(n.startswith("_pcbcam_boards__b2__") for n in svgs)
            for n in svgs:
                r = await env.client.get("/api/jobs/%s/svg/%s" % (jid, n))
                assert r.status == 200, n
                assert r.headers["Content-Type"].startswith("image/svg+xml")
            for bad in ("_pcbcam_boards__..__meta.svg", "..__x.svg", "_pcbcam_boards____x.svg", "nope.svg",
                        "_pcbcam_boards__b1.svg"):
                r = await env.client.get("/api/jobs/%s/svg/%s" % (jid, bad))
                assert r.status in (400, 404), bad

    run(main())


def test_svg_names_helper():
    from pathlib import Path

    out = Path("/j/out")
    assert jobs_mod._svg_names([out / "front.svg", out / "_pcbcam_boards/b1/front.svg",
                                out / "_pcbcam_boards/b1/back/front.svg", out / "front.svg"], out) == [
        "front.svg", "_pcbcam_boards__b1__front.svg", "_pcbcam_boards__b1__back__front.svg"]
    assert jobs_mod._svg_names(["outline.svg", Path("/elsewhere/x.svg")], out) == ["outline.svg", "x.svg"]


def test_invalid_layout_is_a_validation_error_not_500(tmp_path):
    """Overlapping boards: generation ends as job error "validation" with the layout messages."""
    async def main():
        async with Env(tmp_path) as env:
            files = [(p, "a/" + n) for p, n in TEST_FILES] + [(p, "b/" + n.replace("test", "druha")) for p, n in TEST_FILES]
            job = await env.post_files("/api/jobs", files, fields={"name": "Překryv"})
            jid = job["id"]
            await env.call("POST", "/api/jobs/%s/layout" % jid, {
                "stock": {"w": 100, "h": 80},
                "placements": {"b1": {"x": 0, "y": 0, "rot": 0}, "b2": {"x": 1, "y": 1, "rot": 0}}})
            await env.call("POST", "/api/jobs/%s/generate" % jid, {"drills_available": [0.8, 1.0]}, expect=202)
            done = await env.wait_generated(jid)
            assert done["status"] == "error"
            assert done["error"]["code"] == "validation"
            msgs = done["error"]["messages"]
            assert any(m["level"] == "error" and m["code"] == "boards_overlap" for m in msgs), msgs
            # outside the stock
            await env.call("POST", "/api/jobs/%s/layout" % jid, {
                "placements": {"b1": {"x": 0, "y": 0, "rot": 0}, "b2": {"x": 95, "y": 0, "rot": 0}}})
            await env.call("POST", "/api/jobs/%s/generate" % jid, {"drills_available": [0.8, 1.0]}, expect=202)
            done = await env.wait_generated(jid)
            assert done["status"] == "error" and done["error"]["code"] == "validation"
            assert [m for m in done["error"]["messages"] if m["level"] == "error"]

    run(main())


def test_tool_wear_limit_in_library_api(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            lib = await env.call("GET", "/api/library")
            t = dict(lib["tools"][0])
            t.pop("id")
            t["wear_limit_m"] = "12,5"
            lib = await env.call("PUT", "/api/library/tools/%s" % lib["tools"][0]["id"], t)
            assert lib["tools"][0]["wear_limit_m"] == 12.5
            raw = json.loads(env.store.library.path.read_text())
            assert raw["tools"][0]["wear_limit_m"] == 12.5
            t["wear_limit_m"] = None
            lib = await env.call("PUT", "/api/library/tools/%s" % lib["tools"][0]["id"], t)
            assert "wear_limit_m" not in lib["tools"][0]
            t["wear_limit_m"] = -1
            await env.call("PUT", "/api/library/tools/%s" % lib["tools"][0]["id"], t, expect=400)

    run(main())


def test_drill_sizes_carry_slots(tmp_path):
    """VAL-05: drill_sizes rows say how many of the holes are slots (G85) and the longest slot length."""
    async def main():
        async with Env(tmp_path) as env:
            files = [(KICAD / n, n) for n in ("blink-F_Cu.gbr", "blink-Edge_Cuts.gbr", "blink-PTH.drl", "blink-NPTH.drl")]
            job = await env.post_files("/api/jobs", files)
            job = await env.call("GET", "/api/jobs/" + job["id"])
            for rows in (job["drill_sizes"], job["boards"][0]["drill_sizes"]):
                slot = [r for r in rows if r.get("slots")]
                assert len(slot) == 1 and slot[0]["slots"] == 1 and abs(slot[0]["diameter"] - 1.0) < 0.01
                assert slot[0]["slot_len_mm"] == 2.0  # 1 mm between the centres + 1 mm cutter (KiCad oval 2 × 1 mm)
                assert all("slots" not in r for r in rows if r is not slot[0])

    run(main())


def test_number_messages_use_field_names():
    """ER-11: no internal field names (stock / spacing / placement) and a decimal-comma example."""
    from carvera_web import core
    cases = [(lambda: jobs_mod.validate_spacing(99), "Mezera: zadej číslo 0 až 50 mm (např. 3,5"),
             (lambda: jobs_mod.validate_stock({"w": 5000, "h": 70}), "Šířka cuprextitu: zadej číslo 1 až 1 000 mm"),
             (lambda: jobs_mod.validate_stock({"w": 100, "h": "a"}), "Výška cuprextitu:"),
             (lambda: jobs_mod.validate_placement({"x": "a"}), "X desky: zadej číslo −")]
    for fn, text in cases:
        with pytest.raises(core.ActionError) as e:
            fn()
        assert e.value.message.startswith(text), e.value.message
        assert "Pole " not in e.value.message
