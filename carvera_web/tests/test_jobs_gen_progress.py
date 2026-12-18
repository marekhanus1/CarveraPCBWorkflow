"""ER-09: the job API tells how long the generation has been running (server clock) and how long the
last one took, so the web can show "Generuji G-code… 12 s (minule 18 s)"."""

import json
import shutil
import time

from carvera_web.jobs import JobStore, LibraryService

from .helpers import DATA, Env, run

SEL = {"tools": {}, "drills_available": None, "options": {}}


def _store(tmp_path):
    lib = tmp_path / "lib.json"
    shutil.copyfile(DATA.parents[1] / "tool_library.json", lib)
    return JobStore(str(tmp_path / "jobs"), LibraryService(str(lib)))


def _pcb_job(s):
    j = s.create("a", "pcb")
    dest, orig = s.input_target(j["id"], "front", "f.gbr")
    shutil.copyfile(DATA / "test-F_Cu.gbr", dest)
    s.register_input(j["id"], "front", dest, orig, 1)
    return j["id"]


def test_elapsed_while_generating_and_duration_after(tmp_path, monkeypatch):
    import carvera_web.jobs as jobs_mod

    def fake_generate(*a, **k):
        time.sleep(0.05)
        raise jobs_mod.PcbCamError("stub")

    monkeypatch.setattr(jobs_mod, "generate_job", fake_generate)
    s = _store(tmp_path)
    jid = _pcb_job(s)
    assert "generate_elapsed_s" not in s.get(jid)  # draft: nothing runs
    started = s.begin_generate(jid, SEL)
    assert started["status"] == "generating" and started["generate_elapsed_s"] is not None
    # pretend "Vygenerovat" was clicked 12 s ago
    meta = json.loads((s.root / jid / "meta.json").read_text())
    meta["generate_started"] = time.time() - 12
    (s.root / jid / "meta.json").write_text(json.dumps(meta))
    j = s.get(jid)
    assert 11.5 <= j["generate_elapsed_s"] <= 14
    assert jid in {x["id"] for x in s.list()}
    res = s.run_generate(jid)
    assert res["status"] == "error"
    assert "generate_elapsed_s" not in res
    assert 11.5 <= res["generate_duration_s"] <= 14  # finished - started


def test_stale_generating_job_has_no_elapsed(tmp_path):
    s = _store(tmp_path)
    jid = _pcb_job(s)
    s.begin_generate(jid, SEL)
    s._generating.discard(jid)  # the worker died (no live worker)
    j = s.get(jid)
    assert j["status"] == "error" and j["error"]["code"] == "interrupted"
    assert "generate_elapsed_s" not in j


def test_elapsed_missing_start_time_is_null(tmp_path):
    s = _store(tmp_path)
    jid = _pcb_job(s)
    s.begin_generate(jid, SEL)
    meta = json.loads((s.root / jid / "meta.json").read_text())
    meta.pop("generate_started")
    (s.root / jid / "meta.json").write_text(json.dumps(meta))
    assert s.get(jid)["generate_elapsed_s"] is None
    s._generating.discard(jid)


def test_api_job_shows_elapsed(tmp_path):
    async def main():
        async with Env(tmp_path / "e") as env:
            job = await env.call("POST", "/api/jobs", {"name": "p", "type": "pcb"}, expect=201)
            jid = job["id"]
            await env.upload(jid, "front", DATA / "test-F_Cu.gbr")
            env.store.begin_generate(jid, SEL)
            try:
                j = await env.call("GET", "/api/jobs/" + jid)
                assert j["status"] == "generating"
                assert isinstance(j["generate_elapsed_s"], (int, float)) and j["generate_elapsed_s"] >= 0
                assert isinstance(j["generate_started"], (int, float))
            finally:
                env.store._generating.discard(jid)

    run(main())


def test_job_list_has_input_file_names(tmp_path):
    """The job list searches by input file names: /api/jobs returns `input_files` (sorted, unique)."""
    async def main():
        async with Env(tmp_path / "e") as env:
            pcb = await env.call("POST", "/api/jobs", {"name": "p", "type": "pcb"}, expect=201)
            await env.upload(pcb["id"], "front", DATA / "test-F_Cu.gbr")
            await env.upload(pcb["id"], "outline", DATA / "test-Edge_Cuts.gbr")
            gc = await env.call("POST", "/api/jobs", {"name": "g", "type": "gcode"}, expect=201)
            nc = tmp_path / "prog.nc"
            nc.write_bytes(b"G90\nM30\n")
            await env.upload(gc["id"], "gcode", nc)
            empty = await env.call("POST", "/api/jobs", {"name": "e", "type": "pcb"}, expect=201)
            bad = env.store.root / "20200101-000000-deadbe"
            bad.mkdir()
            (bad / "meta.json").write_text("{broken")
            lst = await env.call("GET", "/api/jobs")
            items = lst["jobs"] if isinstance(lst, dict) else lst
            by = {j["id"]: j for j in items}
            assert by[pcb["id"]]["input_files"] == ["test-Edge_Cuts.gbr", "test-F_Cu.gbr"]
            assert by[gc["id"]]["input_files"] == ["prog.nc"]
            assert by[empty["id"]]["input_files"] == []
            corrupt = [j for j in items if j["status"] == "corrupt"]
            assert corrupt and all(j["input_files"] == [] for j in corrupt)

    run(main())


def test_drill_sizes_snap_to_library_drill():
    """V5-09: 0.0394" NPTH = 1.001 mm is the 1 mm library drill (one row, counts merged), not a separate
    "není v knihovně" size; sizes further than 0.01 mm stay as measured."""
    from carvera_web.jobs import _snap_drill_sizes

    sizes = [{"diameter": 0.8, "label": "0.8", "count": 4}, {"diameter": 1.0, "label": "1", "count": 2},
             {"diameter": 1.001, "label": "1.001", "count": 3}, {"diameter": 1.1, "label": "1.1", "count": 1}]
    out = _snap_drill_sizes(sizes, [0.8, 1.0, 3.0])
    assert [(s["diameter"], s["label"], s["count"]) for s in out] == [(0.8, "0.8", 4), (1.0, "1", 5), (1.1, "1.1", 1)]
    assert out[1]["measured"] == [1.0, 1.001]
    assert _snap_drill_sizes(None, [1.0]) is None
    assert [s["label"] for s in _snap_drill_sizes(sizes, [])] == ["0.8", "1", "1.001", "1.1"]


def test_job_api_drill_sizes_snapped(tmp_path):
    async def main():
        async with Env(tmp_path / "e") as env:
            job = await env.call("POST", "/api/jobs", {"name": "p", "type": "pcb"}, expect=201)
            jid = job["id"]
            meta_path = env.store.root / jid / "meta.json"
            await env.upload(jid, "front", DATA / "test-F_Cu.gbr")
            meta = json.loads(meta_path.read_text())
            meta["drill_sizes"] = [{"diameter": 1.001, "label": "1.001", "count": 2}]
            meta["boards"][0]["drill_sizes"] = meta["drill_sizes"]
            meta_path.write_text(json.dumps(meta))
            lib_drills = [t.diameter_mm for t in env.store.library.load().by_type("drill")]
            assert 1.0 in lib_drills
            j = await env.call("GET", "/api/jobs/" + jid)
            assert [(s["diameter"], s["label"]) for s in j["drill_sizes"]] == [(1.0, "1")]
            assert j["boards"][0]["drill_sizes"] == j["drill_sizes"]

    run(main())


def test_added_board_with_a_taken_name_gets_a_number(tmp_path):
    """V5-10: two boards "test" in one job -> the new one is "test 2" (then "test 3"); copies keep "(n)"."""
    files = [(DATA / "test-F_Cu.gbr", "test-F_Cu.gbr"), (DATA / "test-Edge_Cuts.gbr", "test-Edge_Cuts.gbr"),
             (DATA / "test-PTH.drl", "test-PTH.drl")]

    async def main():
        async with Env(tmp_path / "e") as env:
            job = await env.post_files("/api/jobs", files)
            jid = job["id"]
            first = job["boards"][0]["name"]
            job = await env.post_files("/api/jobs/%s/boards" % jid, files)
            job = await env.post_files("/api/jobs/%s/boards" % jid, files)
            assert [b["name"] for b in job["boards"]] == [first, first + " 2", first + " 3"]
            # a rename by the user may repeat a name (only new boards are numbered)
            job = await env.call("POST", "/api/jobs/%s/boards/b3/rename" % jid, {"name": first})
            assert job["boards"][2]["name"] == first

    run(main())


def test_unique_board_name_helper():
    from carvera_web.jobs import _unique_board_name

    meta = {"boards": [{"name": "Test"}, {"name": "test 2"}, {"name": "x", "copy_of": "b1"}]}
    assert _unique_board_name(meta, "test") == "test 3"
    assert _unique_board_name(meta, "x") == "x"  # copies do not count
    assert _unique_board_name(meta, "jiná") == "jiná"
    assert len(_unique_board_name({"boards": [{"name": "a" * 80}]}, "a" * 80)) <= 80


def test_double_sided_sd_names_have_the_side(tmp_path):
    """V5-08: the SD files of a double-sided job are <name>_A_top_<time>.nc / <name>_B_bottom_<time>.nc and
    every output says so before the first send (`sd_pattern`)."""
    s = _store(tmp_path)
    jid = _pcb_job(s)
    meta = json.loads((s.root / jid / "meta.json").read_text())
    out = s.root / jid / "out"
    out.mkdir(exist_ok=True)
    for f in ("Blikac_A_top.nc", "Blikac_B_bottom.nc"):
        (out / f).write_bytes(b"G90\nM30\n")
    meta.update(name="Blikač", status="ready", double_sided=True, result={"outputs": [
        {"file": "Blikac_A_top.nc", "side": "top", "title": "A"}, {"file": "Blikac_B_bottom.nc", "side": "bottom", "title": "B"}]})
    meta["result_selection"] = meta.get("selection")
    (s.root / jid / "meta.json").write_text(json.dumps(meta))
    j = s.get(jid)
    assert [o["sd_pattern"] for o in j["outputs"]] == ["Blikac_A_top_RRRRMMDD-HHMMSS.nc", "Blikac_B_bottom_RRRRMMDD-HHMMSS.nc"]
    for i, o in enumerate(j["outputs"]):
        _p, name, _info = s.stage_for_sd(jid, i)
        assert name.startswith(o["sd_pattern"].split("RRRR")[0]) and name.endswith(".nc")


def test_planned_sd_patterns_follow_the_double_sided_option(tmp_path):
    """V8a-04: before (and without) a generation the job says the SD names the next generation will send –
    a double-sided job <name>_A_top_… / <name>_B_bottom_…, never the single-sided <name>_…"""
    s = _store(tmp_path)
    jid = _pcb_job(s)
    s.rename(jid, "Blikač")
    stem = s.get(jid)["sd_stem"]
    assert stem == "Blikac"
    assert s.get(jid)["sd_patterns"] == [stem + "_RRRRMMDD-HHMMSS.nc"]
    s.set_options(jid, {"double_sided": True})
    j = s.get(jid)
    assert j["outputs"] == [] and j["sd_patterns"] == [stem + "_A_top_RRRRMMDD-HHMMSS.nc", stem + "_B_bottom_RRRRMMDD-HHMMSS.nc"]
    s.set_options(jid, {"double_sided": False})
    assert s.get(jid)["sd_patterns"] == [stem + "_RRRRMMDD-HHMMSS.nc"]


def test_single_output_sd_pattern(tmp_path):
    from carvera_web.jobs import _sd_base

    assert _sd_base({"name": "Deska"}, [{"side": None}], 0) == "Deska"
    assert _sd_base({"name": "x", "id": "j"}, [{"side": None}, {"side": None}, {"side": None}], 2).endswith(" 3")


def test_upload_current_only_for_the_current_program(tmp_path):
    """V6-01: an SD upload of an older program version (G-code replaced / generated again) is not "sent"."""
    async def main():
        async with Env(tmp_path / "e", fake=True) as env:
            job = await env.call("POST", "/api/jobs", {"name": "g", "type": "gcode"}, expect=201)
            jid = job["id"]
            nc = tmp_path / "x.nc"
            nc.write_bytes(b"(T1 D=0.8 - drill)\nG90\nT1 M6\nM30\n")
            await env.upload(jid, "gcode", nc)
            j = await env.call("GET", "/api/jobs/" + jid)
            assert j["upload_current"] is False and j["upload_stale"] is None and j["outputs"][0]["last_send"] is None
            env.set_idle_connected()
            r = await env.call("POST", "/api/jobs/%s/send" % jid, {})
            entry = (await env.call("GET", "/api/jobs/" + jid))["uploads"][-1]
            assert isinstance(entry["program_rev"], float)
            j = await env.call("GET", "/api/jobs/" + jid)
            assert j["outputs"][0]["last_send"]["status"] == "uploading" and j["upload_current"] is False
            env.adapter.step(0)
            j = await env.call("GET", "/api/jobs/" + jid)
            assert j["upload_current"] is True and j["outputs"][0]["sent_current"] is True
            assert j["outputs"][0]["last_send"]["file"] == r["file"]
            lst = {x["id"]: x for x in await env.call("GET", "/api/jobs")}
            assert lst[jid]["sent_current"] is True and lst[jid]["upload_stale"] is None
            # a new version of the program: the SD has the old one
            time.sleep(0.01)
            nc.write_bytes(b"(T1 D=0.8 - drill)\nG90\nT1 M6\nG0 X1\nM30\n")
            await env.upload(jid, "gcode", nc)
            j = await env.call("GET", "/api/jobs/" + jid)
            assert j["upload_current"] is False and j["outputs"][0]["last_send"] is None
            assert j["upload_stale"]["file"] == r["file"] and j["upload_stale"]["output"] == 0
            lst = {x["id"]: x for x in await env.call("GET", "/api/jobs")}
            assert lst[jid]["sent_current"] is False and lst[jid]["upload_stale"]["file"] == r["file"]

    run(main())


def test_send_state_double_sided_and_legacy_records():
    from carvera_web.jobs import _send_state

    meta = {"type": "pcb", "generate_finished": 100.0, "uploads": [
        {"file": "old_A.nc", "output": 0, "status": "done", "ts": 50.0, "program_rev": 40.0},
        {"file": "a.nc", "output": 0, "status": "done", "ts": 120.0, "program_rev": 100.0},
    ]}
    st = _send_state(meta, 2)
    assert [o["sent_current"] for o in st["outputs"]] == [True, False]
    assert st["upload_current"] is False and st["upload_stale"] is None  # side B was never sent
    meta["uploads"].append({"file": "b.nc", "output": 1, "status": "done", "ts": 130.0, "program_rev": 100.0})
    assert _send_state(meta, 2)["upload_current"] is True
    assert _send_state(meta, 2, outdated=True)["upload_current"] is False  # settings changed since
    # generated again: both sides are older versions
    meta["generate_finished"] = 200.0
    st = _send_state(meta, 2)
    assert st["upload_current"] is False and st["upload_stale"]["file"] == "b.nc"
    # records before V6-01 (no program_rev): sent after the generation = current
    legacy = {"type": "pcb", "generate_finished": 100.0, "uploads": [
        {"file": "x.nc", "output": 0, "status": "done", "ts": 90.0}, {"file": "y.nc", "output": 0, "status": "done", "ts": 110.0}]}
    st = _send_state(legacy, 1)
    assert st["upload_current"] is True and st["outputs"][0]["last_send"]["file"] == "y.nc"


def test_more_copies_keep_the_boards_placed_by_hand(tmp_path):
    """V6-07: a new copy goes into free space; a board dragged by hand stays where it is. Only when the
    copies do not fit beside it is everything re-arranged, and the answer says so (`rearranged`)."""
    files = [(DATA / "test-F_Cu.gbr", "test-F_Cu.gbr"), (DATA / "test-Edge_Cuts.gbr", "test-Edge_Cuts.gbr"),
             (DATA / "test-PTH.drl", "test-PTH.drl")]

    async def main():
        async with Env(tmp_path / "e") as env:
            job = await env.post_files("/api/jobs", files)
            jid = job["id"]
            meta = env.store._read(jid)
            meta["boards"][0]["size"] = {"w": 30.0, "h": 20.0}
            env.store._write(meta)
            await env.call("POST", "/api/jobs/%s/layout" % jid, {"stock": {"w": 100, "h": 70}, "spacing": 3,
                                                               "placements": {"b1": {"x": 40, "y": 30, "rot": 0}}})
            job = await env.call("POST", "/api/jobs/%s/boards/b1/copies" % jid, {"count": 3})
            by = {b["id"]: b for b in job["boards"]}
            assert by["b1"]["placement"] == {"x": 40, "y": 30, "rot": 0}
            assert job["rearranged"] is False and job["fits"] is True
            rects = []
            for b in job["boards"]:
                p = b["placement"]
                w, h = (20, 30) if p["rot"] % 180 else (30, 20)
                assert 0 <= p["x"] and p["x"] + w <= 100 and 0 <= p["y"] and p["y"] + h <= 70
                for (x, y, rw, rh) in rects:  # apart by the spacing
                    assert p["x"] >= x + rw + 3 - 1e-6 or x >= p["x"] + w + 3 - 1e-6 \
                        or p["y"] >= y + rh + 3 - 1e-6 or y >= p["y"] + h + 3 - 1e-6
                rects.append((p["x"], p["y"], w, h))
            # 9 pieces do not fit around the board in the middle -> all re-arranged (and said so)
            job = await env.call("POST", "/api/jobs/%s/boards/b1/copies" % jid, {"count": 9})
            assert job["rearranged"] is True and len(job["boards"]) == 9

    run(main())


def test_place_free_helper():
    from carvera_web.jobs import _layout_ok, _place_free

    stock = {"w": 100, "h": 50}
    assert _place_free([], 30, 20, [0], stock, 2) == {"x": 0.0, "y": 0.0, "rot": 0}
    assert _place_free([(0, 0, 30, 20)], 30, 20, [0], stock, 2) == {"x": 32.0, "y": 0.0, "rot": 0}
    assert _place_free([(0, 0, 100, 40)], 30, 20, [0, 90], stock, 2) is None
    assert _place_free([(0, 0, 90, 50)], 30, 5, [0, 90], {"w": 100, "h": 50}, 2) == {"x": 92.0, "y": 0.0, "rot": 90}
    assert _layout_ok([(0, 0, 10, 10), (10, 0, 10, 10)], stock, 2) is True
    assert _layout_ok([(0, 0, 10, 10), (5, 5, 10, 10)], stock, 2) is False
    assert _layout_ok([(95, 0, 10, 10)], stock, 2) is False
