"""UX of step 1 (import) and step 5 (summary) of the PCB job wizard: files left out of an upload
with a reason (ER-02, ER-03, ER-04), the real order of tool changes (N1), which part of the
selection made a result outdated (N5) and the "sent" fields of the job list (JQ-12)."""

import io
import re
import shutil
import zipfile
from pathlib import Path

import pytest

from carvera_web import jobs as jobs_mod
from pcbcam import importer

from .helpers import DATA, Env, run

needs_pcb2gcode = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")
KICAD = DATA / "import" / "kicad"
TEST_FILES = [(DATA / "test-F_Cu.gbr", "test-F_Cu.gbr"), (DATA / "test-Edge_Cuts.gbr", "test-Edge_Cuts.gbr"),
              (DATA / "test-PTH.drl", "test-PTH.drl")]
STATIC = Path(jobs_mod.__file__).parent / "static"


def _zip(members: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def _no_import_dirs(env):
    return not [p for p in env.store.root.iterdir() if p.name.startswith(jobs_mod.IMPORT_PREFIX)]


def _ignored(job) -> dict:
    return {i["name"]: i["reason"] for i in job["import_report"]["ignored"]}


# ---- ER-03: empty / hidden files ----------------------------------------------------------------
def test_empty_file_gives_empty_file_error(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            r = await env.post_files("/api/jobs", [(b"", "prazdny-F_Cu.gbr")], expect=400)
            assert r["error"] == "empty_file"
            assert "prazdny-F_Cu.gbr" in r["message"] and "0 B" in r["message"] and "pole" not in r["message"]
            assert env.store.list() == []  # no empty job left behind
            job = await env.call("POST", "/api/jobs", {"name": "x", "type": "pcb"}, expect=201)
            r = await env.post_files("/api/jobs/%s/boards" % job["id"], [(b"", "a-F_Cu.gbr"), (b"", "a-Edge_Cuts.gbr")],
                                     expect=400)
            assert r["error"] == "empty_file" and "a-F_Cu.gbr" in r["message"] and "1 další" in r["message"]
            # replacing one file of a board with an empty one
            r = await env.post_files("/api/jobs/%s/boards/b1/files/front" % job["id"], [(b"", "e.gbr")], expect=400)
            assert r["error"] in ("empty_file", "board_not_found")
            assert _no_import_dirs(env)

    run(main())


def test_empty_file_next_to_real_ones_is_listed(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES + [(b"", "test-B_Cu.gbr")])
            assert len(job["boards"]) == 1
            assert _ignored(job)["test-B_Cu.gbr"].startswith("prázdný soubor")

    run(main())


def test_hidden_files_only(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.call("POST", "/api/jobs", {"name": "x", "type": "pcb"}, expect=201)
            r = await env.post_files("/api/jobs/%s/boards" % job["id"], [(b"x", ".DS_Store"), (b"y", "deska.kicad_pcb~")],
                                     expect=400)
            assert r["error"] == "no_files" and "skryté" in r["message"] and "pole" not in r["message"]
            r = await env.post_files("/api/jobs/%s/boards" % job["id"], [], expect=400)
            assert r["error"] == "no_files" and "pole" not in r["message"]

    run(main())


# ---- ER-02: non-CAM files only --------------------------------------------------------------------
def test_picture_only_is_listed_with_reason(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.call("POST", "/api/jobs", {"name": "x", "type": "pcb"}, expect=201)
            png = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
            j = await env.post_files("/api/jobs/%s/boards" % job["id"],
                                     [(png, "obrazek.png"), (_zip({"readme.txt": b"hello"}), "bez_gerberu.zip")])
            assert j["added_boards"] == [] and j["boards"] == []
            ign = _ignored(j)
            assert "obrazek.png" in ign and ign["obrazek.png"]
            assert "bez_gerberu.zip/readme.txt" in ign
            # nothing of it is kept as an assignable file (the client shows it read-only)
            assert j["unassigned"] == []

    run(main())


# ---- ER-04: KiCad project folder / ZIP with 3D models ---------------------------------------------
def test_oversized_non_cam_file_is_skipped_not_413(tmp_path, monkeypatch):
    async def main():
        async with Env(tmp_path) as env:
            limit = max(p.stat().st_size for p, _ in TEST_FILES) + 10
            monkeypatch.setattr(jobs_mod, "MAX_IMPORT_FILE_BYTES", limit)
            big = b"ISO-10303-21;\n" + b"x" * (limit * 3)
            files = [(p, "projekt/" + n) for p, n in TEST_FILES] + [(big, "projekt/3d/konektor.step")]
            job = await env.post_files("/api/jobs", files)
            assert len(job["boards"]) == 1
            ign = _ignored(job)
            assert "3D model" in ign["projekt/3d/konektor.step"] and "nenahráno" in ign["projekt/3d/konektor.step"]
            assert not list((env.store.root / job["id"]).rglob("*.step"))
            # an oversized Gerber still fails the upload
            r = await env.post_files("/api/jobs", [(b"G04 x*\n" * limit, "velky-F_Cu.gbr")], expect=413)
            assert r["error"] == "too_large"
            # only an oversized non-CAM file: a clear error, no job
            n = len(env.store.list())
            r = await env.post_files("/api/jobs", [(big, "konektor.step")], expect=400)
            assert r["error"] == "no_boards" and "konektor.step" in r["message"]
            assert len(env.store.list()) == n and _no_import_dirs(env)

    run(main())


def test_zip_with_3d_model_lists_it_as_ignored(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            members = {"gerber/" + n: p.read_bytes() for p, n in TEST_FILES}
            members["3d/konektor.step"] = b"ISO-10303-21;\n" + b"x" * 1000
            members["doc/navod.pdf"] = b"%PDF-1.4\n"
            job = await env.post_files("/api/jobs", [(_zip(members), "projekt.zip")])
            assert len(job["boards"]) == 1
            ign = _ignored(job)
            assert "3D model" in ign["projekt.zip/3d/konektor.step"]
            assert "projekt.zip/doc/navod.pdf" in ign
            assert not list((env.store.root / job["id"]).rglob("*.step"))

    run(main())


def test_client_non_cam_list_mirrors_importer():
    """jobs-board.js pre-filters folder uploads with a copy of importer.NON_CAM_SUFFIXES."""
    src = (STATIC / "jobs-board.js").read_text(encoding="utf-8")
    block = re.search(r"const JB_NON_CAM_GROUPS = \{(.*?)\n\};", src, re.S).group(1)
    exts = set()
    for line in re.findall(r':\s*"([^"]*)"', block):
        exts.update(line.split())
    assert exts | {".zip"} == set(importer.NON_CAM_SUFFIXES)


# ---- N1: order of tool changes ---------------------------------------------------------------------
NC = """(@FC|TOOL|number=1|name=V-bit 0.2 mm|type=VBit|diameter=0.2)
(@FC|TOOL|number=2|name=End mill 0.8 mm|type=Endmill|diameter=0.8)
(@FC|TOOL|number=3|name=Drill 0.8 mm|type=Drill|diameter=0.8)
(@FC|TOOL|number=4|name=Drill 1.0 mm|type=Drill|diameter=1)
G21
( drill.ngc )
M6 T3
G81 X1 Y1 Z-1 R1
M6 T4
G81 X2 Y2 Z-1 R1
( drill.ngc end )
( front.ngc )
M6 T1
G1 X5 Y5
( front.ngc end )
( milldrill.ngc )
M6 T2
G1 X6
( milldrill.ngc end )
( outline.ngc )
G1 X0 Y0
( outline.ngc end )
M30
"""


def test_tool_order_parser(tmp_path):
    p = tmp_path / "merged.nc"
    p.write_text(NC)
    order = jobs_mod._tool_order(p)
    assert [t["number"] for t in order] == [3, 4, 1, 2]
    assert order[0] == {"number": 3, "name": "Drill 0.8 mm", "type": "Drill", "operations": ["Drilling"]}
    assert order[2]["operations"] == ["Isolation (front)"]
    assert order[3]["operations"] == ["Milled holes", "Outline"]
    # consecutive changes to the same tool are one entry
    p.write_text(NC.replace("( front.ngc )\nM6 T1", "( front.ngc )\nM6 T4"))
    assert [t["number"] for t in jobs_mod._tool_order(p)] == [3, 4, 2]
    assert jobs_mod._tool_order(tmp_path / "missing.nc") == []


def test_tool_order_of_an_older_result_from_the_program(tmp_path):
    """V8b-05: a result generated before outputs stored `tool_order` gets it from its program file."""
    import json

    lib = tmp_path / "lib.json"
    shutil.copyfile(DATA.parents[1] / "tool_library.json", lib)
    s = jobs_mod.JobStore(str(tmp_path / "jobs"), jobs_mod.LibraryService(str(lib)))
    jid = s.create("a", "pcb")["id"]
    out = s.root / jid / "out"
    out.mkdir(exist_ok=True)
    (out / "merged.nc").write_text(NC)
    meta = json.loads((s.root / jid / "meta.json").read_text())
    meta.update(status="ready", result={"outputs": [{"file": "merged.nc", "side": None, "title": "Program"}]})
    meta["result_selection"] = meta.get("selection")
    (s.root / jid / "meta.json").write_text(json.dumps(meta))
    [o] = s.get(jid)["outputs"]
    assert [t["number"] for t in o["tool_order"]] == [3, 4, 1, 2]
    o["tool_order"][0]["operations"].append("x")  # the cache is not shared with callers
    assert s.get(jid)["outputs"][0]["tool_order"][0]["operations"] == ["Drilling"]


@needs_pcb2gcode
def test_generated_outputs_have_tool_order_and_outdated_by(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", TEST_FILES)
            jid = job["id"]
            await env.call("POST", "/api/jobs/%s/generate" % jid,
                           {"drills_available": [0.8, 1.0], "options": {"auto_ext_out": False}}, expect=202)
            done = await env.wait_generated(jid)
            assert done["status"] == "ready", done["error"]
            [o] = done["outputs"]
            nc = (env.store.root / jid / "out" / o["file"]).read_text()
            m6 = []
            for n in re.findall(r"^M6 T(\d+)", nc, re.M):
                if not m6 or m6[-1] != int(n):
                    m6.append(int(n))
            assert [t["number"] for t in o["tool_order"]] == m6
            assert all(t["operations"] for t in o["tool_order"])
            assert done["outdated_by"] == []
            j = await env.call("POST", "/api/jobs/%s/selection" % jid, {"options": {"auto_ext_out": True}})
            assert j["outdated"] is True and j["outdated_by"] == ["options"]
            lst = {x["id"]: x for x in await env.call("GET", "/api/jobs")}
            assert lst[jid]["sent"] is False and lst[jid]["last_upload_at"] is None

    run(main())


def test_copper_named_front_but_x2_bottom_says_why(tmp_path):
    """JQ-11: a file named *-F_Cu.gbr whose content says Copper,L2,Bot is the back copper – and the job says
    why (role_note), so "Přední měď chybí" is not a riddle."""
    async def main():
        async with Env(tmp_path) as env:
            v = DATA / "validate"
            job = await env.post_files("/api/jobs", [(v / "x2-bottom.gbr", "deska-F_Cu.gbr"),
                                                     (DATA / "test-Edge_Cuts.gbr", "deska-Edge_Cuts.gbr")])
            [b] = job["boards"]
            assert b["files"]["front"] is None and b["files"]["back"]["name"] == "deska-F_Cu.gbr"
            note = b["files"]["back"]["role_note"]
            assert "X2: Copper,L2,Bot" in note and "zadní měď" in note and "přední" in note
            assert "role_note" not in (b["files"]["outline"] or {})

    run(main())
    from carvera_web.jobs import _copper_role_note
    assert _copper_role_note(DATA / "validate" / "x2-top-F_Cu.gbr", "x-F_Cu.gbr", "front") == ""  # name agrees
    assert _copper_role_note(DATA / "test-F_Cu.gbr", "test-B_Cu.gbr", "front") == ""  # no X2: a manual role
