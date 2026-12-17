"""pcbcam.importer: safe ZIP extraction and automatic layer roles / board grouping."""

import re
import stat
import zipfile
from pathlib import Path

import pytest

from conftest import DATA
from pcbcam.importer import ImportError_, ImportProblem, classify, detect_file, extract_zip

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
