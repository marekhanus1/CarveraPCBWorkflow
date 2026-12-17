"""pcbcam.importer: safe ZIP extraction and automatic layer roles / board grouping."""

import re
import stat
import zipfile
from pathlib import Path

import pytest

from conftest import DATA
from pcbcam.importer import (IGNORE_REASONS, NON_CAM_SUFFIXES, ImportError_, ImportProblem, classify, detect_file,
                             extract_zip, non_cam_reason)

KICAD = DATA / "import" / "kicad"


def codes(res, level=None):
    return [m["code"] for m in res["messages"] if level is None or m["level"] == level]


def strip_x2(src: Path, dst: Path):
    dst.write_text("".join(l for l in src.read_text().splitlines(True) if "#@!" not in l and "%TF" not in l))


def test_alias():
    assert ImportError_ is ImportProblem and issubclass(ImportProblem, ValueError)


def test_classify_kicad_folder():
    res = classify([KICAD])
    assert len(res["boards"]) == 1
    b = res["boards"][0]
    assert b["name"] == "blink"
    f = b["files"]
    assert f["front"].name == "blink-F_Cu.gbr"
    assert f["back"].name == "blink-B_Cu.gbr"
    assert f["outline"].name == "blink-Edge_Cuts.gbr"
    assert [(d["path"].name, d["kind"]) for d in f["drills"]] == [("blink-PTH.drl", "pth"), ("blink-NPTH.drl", "npth")]
    ignored = {i["path"].name: i["reason"] for i in res["ignored"]}
    assert set(ignored) == {"blink-F_Mask.gbr", "blink-F_Silkscreen.gbr", "blink-job.gbrjob", "blink-all-pos.csv"}
    assert "maska" in ignored["blink-F_Mask.gbr"]
    assert not codes(res, "error")
    assert "import_double_sided" in codes(res)


def test_x2_wins_over_name(tmp_path):
    (tmp_path / "weird_name.gbr").write_text((KICAD / "blink-F_Cu.gbr").read_text())
    (tmp_path / "proj-F_Cu.gbr").write_text((KICAD / "blink-B_Cu.gbr").read_text())  # X2 says Bot
    assert detect_file(tmp_path / "weird_name.gbr")["role"] == "front"
    info = detect_file(tmp_path / "proj-F_Cu.gbr")
    assert info["role"] == "back" and info["how"] == "x2" and info["project"] == "blink"


def test_protel_names_and_content_sniffing(tmp_path):
    strip_x2(KICAD / "blink-F_Cu.gbr", tmp_path / "BOARD.GTL")
    strip_x2(KICAD / "blink-Edge_Cuts.gbr", tmp_path / "BOARD.GKO")
    strip_x2(KICAD / "blink-B_Cu.gbr", tmp_path / "BOARD.GBL")
    strip_x2(KICAD / "blink-F_Mask.gbr", tmp_path / "BOARD.GTS")
    (tmp_path / "BOARD.TXT").write_text((DATA / "test-PTH.drl").read_text())  # Excellon by content
    (tmp_path / "readme.txt").write_text("Board made in some CAD\n")
    res = classify([tmp_path])
    assert len(res["boards"]) == 1
    f = res["boards"][0]["files"]
    assert f["front"].name == "BOARD.GTL" and f["outline"].name == "BOARD.GKO" and f["back"].name == "BOARD.GBL"
    assert [(d["path"].name, d["kind"]) for d in f["drills"]] == [("BOARD.TXT", "mixed")]
    assert {i["path"].name for i in res["ignored"]} == {"BOARD.GTS", "readme.txt"}


def test_unknown_gerber_is_ignored_with_warning(tmp_path):
    strip_x2(KICAD / "blink-F_Cu.gbr", tmp_path / "mystery.gbr")
    (tmp_path / "x-Edge_Cuts.gbr").write_text((KICAD / "blink-Edge_Cuts.gbr").read_text())
    res = classify([tmp_path])
    assert "import_unknown_layer" in codes(res, "warning")
    assert "import_front_missing" in codes(res, "warning")


def test_duplicate_role_is_error_naming_both(tmp_path):
    for n in ("a-F_Cu.gbr", "a-Edge_Cuts.gbr"):
        (tmp_path / n).write_text((DATA / ("test-F_Cu.gbr" if "Cu" in n else "test-Edge_Cuts.gbr")).read_text())
    (tmp_path / "a.gtl").write_text((DATA / "test-F_Cu.gbr").read_text())
    res = classify([tmp_path])
    errs = [m["message"] for m in res["messages"] if m["code"] == "import_duplicate_role"]
    assert errs and "a-F_Cu.gbr" in errs[0] and "a.gtl" in errs[0]


def test_duplicate_drill_kind_is_error(tmp_path):
    for n in ("b-F_Cu.gbr", "b-PTH.drl", "b-PTH-copy.drl"):
        (tmp_path / n).write_text((DATA / ("test-F_Cu.gbr" if n.endswith("gbr") else "test-PTH.drl")).read_text())
    res = classify([tmp_path])
    assert "import_duplicate_role" in codes(res, "error")


def test_no_board(tmp_path):
    (tmp_path / "notes.md").write_text("x")
    res = classify([tmp_path])
    assert res["boards"] == [] and "import_no_board" in codes(res, "error")


def test_generic_drill_name_joins_board(tmp_path):
    (tmp_path / "robot-F_Cu.gbr").write_text((DATA / "test-F_Cu.gbr").read_text())
    (tmp_path / "robot-Edge_Cuts.gbr").write_text((DATA / "test-Edge_Cuts.gbr").read_text())
    (tmp_path / "holes.drl").write_text((DATA / "test-PTH.drl").read_text())
    res = classify([tmp_path])
    assert len(res["boards"]) == 1 and res["boards"][0]["name"] == "robot"
    assert [d["path"].name for d in res["boards"][0]["files"]["drills"]] == ["holes.drl"]


def test_original_names_split_same_prefix_by_folder(tmp_path):
    names = {}
    for i, folder in enumerate(("v1", "v2")):
        for src, n in ((DATA / "test-F_Cu.gbr", "board-F_Cu.gbr"), (DATA / "test-Edge_Cuts.gbr", "board-Edge_Cuts.gbr")):
            p = tmp_path / f"upload{i}_{n}"  # flat storage, folder only in the original name
            p.write_text(src.read_text())
            names[p] = f"{folder}/{n}"
    res = classify(list(names), original_names=names)
    assert len(res["boards"]) == 2
    assert len({b["name"] for b in res["boards"]}) == 2
    assert "import_multiple_boards" in codes(res)


def make_zip(path: Path, entries):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            z.writestr(name, data)
    return path


def test_zip_two_boards_nested_with_junk(tmp_path):
    entries = [(f"export/blink/gerbers/{p.name}", p.read_bytes()) for p in KICAD.iterdir()]
    entries += [(f"export/test/{n}", (DATA / n).read_bytes())
                for n in ("test-F_Cu.gbr", "test-Edge_Cuts.gbr", "test-PTH.drl")]
    entries += [("__MACOSX/export/._blink-F_Cu.gbr", b"\0\0junk"), ("export/.DS_Store", b"\0junk"),
                ("export/Thumbs.db", b"x"), ("export/README.txt", b"hello")]
    z = make_zip(tmp_path / "in.zip", entries)
    files = extract_zip(z, tmp_path / "out")
    names = [p.relative_to(tmp_path / "out").as_posix() for p in files]
    assert not any("__MACOSX" in n or ".DS_Store" in n or "Thumbs" in n for n in names)
    assert "export/test/test-PTH.drl" in names
    res = classify(files)
    boards = {b["name"]: b["files"] for b in res["boards"]}
    assert set(boards) == {"blink", "test"}
    assert boards["test"]["front"].name == "test-F_Cu.gbr"
    assert len(boards["blink"]["drills"]) == 2
    assert not codes(res, "error")


@pytest.mark.parametrize("name", ["../evil.drl", "a/../../evil.drl", "/etc/evil.drl", "C:/evil.drl"])
def test_zip_slip_rejected(tmp_path, name):
    z = make_zip(tmp_path / "bad.zip", [("ok.gbr", b"G04 x*\n"), (name, b"x")])
    with pytest.raises(ImportProblem):
        extract_zip(z, tmp_path / "out")
    assert not (tmp_path / "evil.drl").exists()


def test_zip_symlink_rejected(tmp_path):
    zp = tmp_path / "link.zip"
    with zipfile.ZipFile(zp, "w") as z:
        info = zipfile.ZipInfo("link.gbr")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(info, "/etc/passwd")
    with pytest.raises(ImportProblem, match="symbolický"):
        extract_zip(zp, tmp_path / "out")


def test_zip_limits(tmp_path):
    z = make_zip(tmp_path / "many.zip", [(f"f{i}.gbr", b"x") for i in range(5)])
    with pytest.raises(ImportProblem, match="mnoho"):
        extract_zip(z, tmp_path / "o1", max_files=4)
    z = make_zip(tmp_path / "big.zip", [("big.gbr", b"0" * 200_000)])
    with pytest.raises(ImportProblem, match="velký"):
        extract_zip(z, tmp_path / "o2", max_total_bytes=100_000)
    z = make_zip(tmp_path / "bomb.zip", [("bomb.gbr", b"\0" * (5 * 1024 * 1024))])
    with pytest.raises(ImportProblem, match="bomba"):
        extract_zip(z, tmp_path / "o3")


def test_bad_zip(tmp_path):
    p = tmp_path / "x.zip"
    p.write_bytes(b"not a zip")
    with pytest.raises(ImportProblem):
        extract_zip(p, tmp_path / "o")


def test_messages_shape():
    res = classify([DATA / "test-F_Cu.gbr"])
    for m in res["messages"]:
        assert set(m) == {"level", "code", "message"} and m["level"] in ("error", "warning", "info")
        assert re.search(r"[a-zá-ž]", m["message"])


# ---- ER-04: KiCad project ZIP with non-CAM extras -------------------------------------------

def test_kicad_project_zip_with_extras_skips_them(tmp_path):
    big_step = b"ISO-10303-21;\nHEADER;\n" + bytes(range(256)) * (55 * 4096)  # ~55 MB
    entries = [(f"blink/gerbers/{p.name}", p.read_bytes()) for p in KICAD.iterdir()]
    entries += [("blink/blink.step", big_step), ("blink/blink.kicad_pcb", b"(kicad_pcb (version 20240108))\n"),
                ("blink/blink.kicad_sch", b"(kicad_sch)\n"), ("blink/blink.kicad_pro", b"{}\n"),
                ("blink/blink.kicad_pcb-bak", b"(kicad_pcb)\n"), ("blink/docs/schema.pdf", b"%PDF-1.7\n\0\0"),
                ("blink/docs/foto.JPG", b"\xff\xd8\xff\0"), ("blink/3d/con.wrl", b"#VRML V2.0 utf8\n"),
                ("blink/3d/con.STP", b"ISO-10303-21;\n"), ("blink/bom.csv", b"Ref,Value\nR1,1k\n"),
                ("blink/old.zip", b"PK\x05\x06" + b"\0" * 18), ("blink/README", b"Blink board, rev A\n"),
                ("blink/drc.rpt", b"** Drc report **\n")]
    z = make_zip(tmp_path / "project.zip", entries)
    assert len(big_step) > 50 * 1024 * 1024  # over the default max_total_bytes
    skipped = []
    files = extract_zip(z, tmp_path / "out", skipped=skipped)
    names = {p.relative_to(tmp_path / "out").as_posix() for p in files}
    # non-CAM files are not written at all (the 55 MB STEP did not hit the 50 MB limit)
    assert not any(n.lower().endswith((".step", ".stp", ".wrl", ".pdf", ".jpg", ".kicad_pcb", ".kicad_sch",
                                       ".kicad_pro", ".kicad_pcb-bak", ".csv", ".zip", ".rpt", ".gbrjob"))
                   for n in names)
    assert not (tmp_path / "out" / "blink" / "blink.step").exists()
    assert "blink/README" in names and "blink/gerbers/blink-F_Cu.gbr" in names
    sk = {s["name"]: s for s in skipped}
    assert sk["blink/blink.step"]["size"] == len(big_step)
    assert sk["blink/blink.step"]["reason"] == IGNORE_REASONS["3d"] and "3D model" in sk["blink/blink.step"]["reason"]
    assert "projekt KiCadu" in sk["blink/blink.kicad_pcb"]["reason"]
    assert "dokumentace / obrázek" in sk["blink/docs/schema.pdf"]["reason"]
    assert "soupiska / osazovací soubor" in sk["blink/bom.csv"]["reason"]

    res = classify(files, skipped=skipped)
    assert len(res["boards"]) == 1 and res["boards"][0]["name"] == "blink"
    f = res["boards"][0]["files"]
    assert f["front"].name == "blink-F_Cu.gbr" and f["back"].name == "blink-B_Cu.gbr"
    assert f["outline"].name == "blink-Edge_Cuts.gbr"
    assert [(d["path"].name, d["kind"]) for d in f["drills"]] == [("blink-PTH.drl", "pth"), ("blink-NPTH.drl", "npth")]
    assert not codes(res, "error") and not codes(res, "warning")
    ign = {i["name"].split("/")[-1]: i for i in res["ignored"]}
    for n in ("blink.step", "con.STP", "con.wrl"):
        assert ign[n]["reason"].startswith("3D model") and ign[n]["path"] is None
    for n in ("blink.kicad_pcb", "blink.kicad_sch", "blink.kicad_pro"):
        assert ign[n]["reason"].startswith("projekt KiCadu")
    assert ign["blink.kicad_pcb-bak"]["reason"].startswith("záloha")
    assert ign["schema.pdf"]["reason"].startswith("dokumentace") and ign["foto.JPG"]["reason"].startswith("dokumentace")
    assert ign["bom.csv"]["reason"].startswith("soupiska") and ign["blink-all-pos.csv"]["reason"].startswith("soupiska")
    assert ign["README"]["reason"].startswith("dokumentace") and ign["README"]["path"] is not None
    assert ign["old.zip"]["reason"].startswith("vnořený archiv")
    for i in res["ignored"]:  # friendly: never the generic "unknown"
        assert i["reason"] != IGNORE_REASONS["unknown"]


def test_non_cam_files_do_not_count_against_file_limit(tmp_path):
    entries = [(f"p/{n}", (DATA / n).read_bytes()) for n in ("test-F_Cu.gbr", "test-Edge_Cuts.gbr", "test-PTH.drl")]
    entries += [(f"p/3dshapes/part{i}.wrl", b"#VRML V2.0 utf8\n") for i in range(30)]
    z = make_zip(tmp_path / "p.zip", entries)
    skipped = []
    files = extract_zip(z, tmp_path / "out", max_files=5, skipped=skipped)
    assert len(files) == 3 and len(skipped) == 30
    # without a collector the skipped files are simply left out
    assert len(extract_zip(z, tmp_path / "out2", max_files=5)) == 3


def test_skipped_member_still_path_checked(tmp_path):
    z = make_zip(tmp_path / "bad.zip", [("ok.gbr", b"G04 x*\n"), ("../evil.step", b"x")])
    with pytest.raises(ImportProblem):
        extract_zip(z, tmp_path / "out", skipped=[])
    assert not (tmp_path / "evil.step").exists()


def test_cam_files_still_hit_size_limit(tmp_path):
    z = make_zip(tmp_path / "big.zip", [("big.gbr", bytes(range(256)) * 1000), ("m.step", b"x" * 10)])
    with pytest.raises(ImportProblem, match="velký"):
        extract_zip(z, tmp_path / "o", max_total_bytes=100_000)


def test_non_cam_suffixes_constant():
    assert NON_CAM_SUFFIXES == tuple(sorted(NON_CAM_SUFFIXES))
    for ext in (".step", ".stp", ".wrl", ".kicad_pcb", ".kicad_sch", ".kicad_pro", ".pdf", ".png", ".jpg",
                ".csv", ".pos", ".zip", ".gbrjob", ".rpt"):
        assert ext in NON_CAM_SUFFIXES
    # never a possible Gerber / Excellon extension
    for ext in (".gbr", ".ger", ".drl", ".xln", ".txt", ".nc", ".tap", ".gtl", ".gbl", ".gko", ".gm1", ".exc", ".cnc"):
        assert ext not in NON_CAM_SUFFIXES
    for ext in NON_CAM_SUFFIXES:
        assert ext.startswith(".") and ext == ext.lower()
        assert non_cam_reason("x" + ext.upper()) in IGNORE_REASONS


def test_real_cam_files_unaffected_by_name_rules(tmp_path):
    for n in ("blink-F_Cu.gbr", "blink-B_Cu.gbr", "blink-Edge_Cuts.gbr", "blink-PTH.drl", "blink-NPTH.drl"):
        assert non_cam_reason(n) is None
        assert detect_file(KICAD / n)["role"] is not None
    (tmp_path / "BOARD.TXT").write_text((DATA / "test-PTH.drl").read_text())
    assert detect_file(tmp_path / "BOARD.TXT")["role"] == "drill"
    (tmp_path / "readme.txt").write_text("Board made in some CAD\n")
    assert detect_file(tmp_path / "readme.txt")["reason"] == "doc"
    assert non_cam_reason("proj/fp-info-cache") == non_cam_reason("sym-lib-table") == "source"
