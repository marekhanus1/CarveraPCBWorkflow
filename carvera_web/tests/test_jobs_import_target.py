"""JQ-05: files added to a job that already has the board they belong to (forgotten file, the same
ZIP again, a new export) – POST /api/jobs/{id}/boards with mode=ask | fill | replace | new."""

import io
import zipfile

from .helpers import DATA, Env, run

KICAD = DATA / "import" / "kicad"


def _zip(paths) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p in paths:
            z.writestr("gerber/" + p.name, p.read_bytes())
    return buf.getvalue()


def _files(*names):
    return [(KICAD / n, n) for n in names]


def test_forgotten_file_fills_the_incomplete_board(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", _files("blink-Edge_Cuts.gbr"))
            jid = job["id"]
            url = "/api/jobs/%s/boards" % jid
            # ask: the front copper of the same project -> a choice, the job is not changed
            r = await env.post_files(url, _files("blink-F_Cu.gbr", "blink-PTH.drl"), fields={"mode": "ask"}, expect=200)
            [m] = r["choice"]["matches"]
            assert m["board_id"] == "b1" and m["suggested"] == "fill"
            assert set(m["reasons"]) >= {"same_name", "missing_roles"}
            assert m["fills"] == ["drills", "front"] and m["overlap"] == []
            assert r["choice"]["boards"] == ["blink"]
            job = await env.call("GET", "/api/jobs/" + jid)
            assert len(job["boards"]) == 1 and job["boards"][0]["files"]["front"] is None
            # fill: one board with all three files, no second "blink"
            job = await env.post_files(url, _files("blink-F_Cu.gbr", "blink-PTH.drl"),
                                       fields={"mode": "fill", "target": "b1"})
            [b] = job["boards"]
            assert b["files"]["front"]["name"] == "blink-F_Cu.gbr"
            assert b["files"]["outline"]["name"] == "blink-Edge_Cuts.gbr"
            assert [d["name"] for d in b["files"]["drills"]] == ["blink-PTH.drl"]
            assert b["size"]["w"] > 0 and b["drill_sizes"]
            assert job["added_boards"] == [] and job["into_board"]["roles"] == ["front", "drills"]
            assert job["import_report"]["into"]["board"] == "b1"
            # the forgotten NPTH is added next to the PTH, the PTH kept
            job = await env.post_files(url, _files("blink-NPTH.drl"), fields={"mode": "fill", "target": "b1"})
            assert sorted(d["kind"] for d in job["boards"][0]["files"]["drills"]) == ["npth", "pth"]
            assert not job["unassigned"]

    run(main())


def test_same_zip_again_offers_replace(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            names = ("blink-F_Cu.gbr", "blink-Edge_Cuts.gbr", "blink-PTH.drl")
            z = _zip([KICAD / n for n in names])
            job = await env.post_files("/api/jobs", [(z, "export.zip")])
            jid = job["id"]
            url = "/api/jobs/%s/boards" % jid
            r = await env.post_files(url, [(z, "export.zip")], fields={"mode": "ask"}, expect=200)
            [m] = r["choice"]["matches"]
            assert m["suggested"] == "replace" and m["fills"] == []
            assert "same_files" in m["reasons"] and "missing_roles" not in m["reasons"]
            # fill with nothing missing: the board is unchanged, the files are listed as unused
            job = await env.post_files(url, [(z, "export.zip")], fields={"mode": "fill", "target": "b1"})
            assert len(job["boards"]) == 1 and job["into_board"]["roles"] == []
            assert len(job["unassigned"]) == 3 and all("už má" in u["reason"] for u in job["unassigned"])
            # replace: new files, the old ones unassigned, placement / name kept
            before = job["boards"][0]
            job = await env.post_files(url, [(z, "export.zip")], fields={"mode": "replace", "target": "b1"})
            [b] = job["boards"]
            assert b["name"] == before["name"] and b["placement"] == before["placement"]
            assert b["rev"] > before["rev"]
            assert sorted(job["into_board"]["roles"]) == ["drills", "front", "outline"]
            assert sum(u["reason"] == "Nahrazeno novým souborem" for u in job["unassigned"]) == 3
            # new: a second board on purpose
            job = await env.post_files(url, [(z, "export.zip")], fields={"mode": "new"})
            assert len(job["boards"]) == 2 and len(job["added_boards"]) == 1

    run(main())


def test_ask_without_match_adds_a_board_and_bad_requests(tmp_path):
    async def main():
        async with Env(tmp_path) as env:
            job = await env.post_files("/api/jobs", _files("blink-F_Cu.gbr", "blink-Edge_Cuts.gbr"))
            jid = job["id"]
            url = "/api/jobs/%s/boards" % jid
            # another project with its own outline: no match -> added as a new board right away
            other = [(DATA / "test-F_Cu.gbr", "test-F_Cu.gbr"), (DATA / "test-Edge_Cuts.gbr", "test-Edge_Cuts.gbr")]
            job = await env.post_files(url, other, fields={"mode": "ask"})
            assert [b["name"] for b in job["boards"]] == ["blink", "test"]
            # default (no mode) keeps the old behaviour: always a new board
            job = await env.post_files(url, _files("blink-F_Cu.gbr", "blink-Edge_Cuts.gbr"))
            assert len(job["boards"]) == 3
            await env.post_files(url, _files("blink-PTH.drl"), fields={"mode": "fill"}, expect=400)
            await env.post_files(url, _files("blink-PTH.drl"), fields={"mode": "bogus"}, expect=400)
            await env.post_files(url, _files("blink-PTH.drl"), fields={"mode": "fill", "target": "b9"}, expect=404)
            await env.post_files(url, _files("blink-PTH.drl"), fields={"mode": "fill", "target": "../x"}, expect=400)
            # a copy has no files of its own
            await env.call("POST", "/api/jobs/%s/boards/b1/copies" % jid, {"count": 2})
            job = await env.call("GET", "/api/jobs/" + jid)
            copy = next(b for b in job["boards"] if b.get("copy_of"))
            await env.post_files(url, _files("blink-PTH.drl"), fields={"mode": "fill", "target": copy["id"]}, expect=400)

    run(main())
