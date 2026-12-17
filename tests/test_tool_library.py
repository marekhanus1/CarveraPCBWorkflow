import json

import pytest

from pcbcam import DEFAULT_LIBRARY_PATH, Tool, ToolLibrary, ToolLibraryError


def test_repo_library_matches_seed():
    """tool_library.json in the repo is valid and equals the built-in seed."""
    lib = ToolLibrary.load(DEFAULT_LIBRARY_PATH)
    assert lib.to_dict() == ToolLibrary.default().to_dict()


def test_roundtrip(tmp_path):
    path = tmp_path / "lib.json"
    lib = ToolLibrary.default(path)
    lib.add({"id": "drill-0.6", "name": "Drill 0.6 mm", "type": "drill", "diameter_mm": 0.6,
             "spindle_rpm": 16000, "feed_mm_min": 80, "depth_mm": -2})
    lib.save()
    again = ToolLibrary.load(path)
    assert again.get("drill-0.6").feed_mm_min == 80
    assert again.to_dict() == lib.to_dict()


def test_load_create(tmp_path):
    path = tmp_path / "sub" / "lib.json"
    lib = ToolLibrary.load(path, create=True)
    assert path.exists() and lib.get("vbit-0.2").name == "V-bit 0.2 mm"
    with pytest.raises(ToolLibraryError):
        ToolLibrary.load(tmp_path / "missing.json")


GOOD = {"id": "em-1", "name": "End mill 1 mm", "type": "endmill", "diameter_mm": 1,
        "spindle_rpm": 12000, "feed_mm_min": 200, "depth_mm": -1.8}


@pytest.mark.parametrize("change", [
    {"id": "Bad Id"},
    {"name": ""},
    {"name": "End mill (1 mm)"},  # parentheses would break G-code comments
    {"name": "a|b"},
    {"name": "a;b"},
    {"type": "laser"},
    {"diameter_mm": 0},
    {"diameter_mm": -1},
    {"diameter_mm": "1"},
    {"spindle_rpm": True},
    {"feed_mm_min": float("nan")},
    {"depth_mm": 0.5},
    {"angle_deg": 200},
    {"unknown": 1},
])
def test_validation_rejects(change):
    with pytest.raises(ToolLibraryError):
        Tool.from_dict({**GOOD, **change})


def test_missing_field():
    data = dict(GOOD)
    del data["feed_mm_min"]
    with pytest.raises(ToolLibraryError):
        Tool.from_dict(data)


def test_add_update_remove():
    lib = ToolLibrary.default()
    lib.add(GOOD)
    with pytest.raises(ToolLibraryError):
        lib.add(GOOD)  # duplicate id
    t = lib.update("em-1", feed_mm_min=250, depth_mm=None)
    assert t.feed_mm_min == 250 and t.depth_mm is None
    with pytest.raises(ToolLibraryError):
        lib.update("em-1", id="em-2")
    with pytest.raises(ToolLibraryError):
        lib.update("vbit-0.2", type="drill")  # vbit is the isolation default
    lib.remove("em-1")
    with pytest.raises(ToolLibraryError):
        lib.get("em-1")
    with pytest.raises(ToolLibraryError):
        lib.remove("endmill-0.8")  # used as default


def test_defaults_role_types():
    lib = ToolLibrary.default()
    with pytest.raises(ToolLibraryError):
        lib.set_default("outline", "drill-0.8")
    lib.set_default("isolation", "endmill-0.8")  # end mill may isolate
    with pytest.raises(ToolLibraryError):
        ToolLibrary.from_dict({"version": 1, "tools": [], "defaults": {"drill": "nope"}})
    with pytest.raises(ToolLibraryError):
        ToolLibrary.from_dict({"version": 2, "tools": []})


def test_save_is_atomic_on_invalid(tmp_path):
    path = tmp_path / "lib.json"
    lib = ToolLibrary.default(path)
    lib.save()
    before = path.read_text()
    lib.tools[0].diameter_mm = -1
    with pytest.raises(ToolLibraryError):
        lib.save()
    assert path.read_text() == before
    assert json.loads(before)["version"] == 1


# ---- stable tool numbers (C1) ------------------------------------------------------------

def test_repo_library_numbers():
    lib = ToolLibrary.load(DEFAULT_LIBRARY_PATH)
    assert {t.id: t.number for t in lib.tools} == {"vbit-0.2": 1, "endmill-0.8": 2, "drill-0.8": 3, "drill-1.0": 4}


def test_migration_assigns_lowest_free_numbers_and_saves(tmp_path):
    path = tmp_path / "lib.json"
    data = ToolLibrary.default().to_dict()
    for t in data["tools"]:
        t.pop("number")
    data["tools"][2]["number"] = 1  # one tool already has a number
    path.write_text(json.dumps(data), encoding="utf-8")
    lib = ToolLibrary.load(path)
    assert [t.number for t in lib.tools] == [2, 3, 1, 4]
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert [t["number"] for t in saved["tools"]] == [2, 3, 1, 4]
    assert list(saved["tools"][0])[:2] == ["id", "number"]
    assert ToolLibrary.load(path).to_dict() == lib.to_dict()  # stable on the next load


def test_migration_read_only_file_still_loads(tmp_path, monkeypatch):
    path = tmp_path / "lib.json"
    data = ToolLibrary.default().to_dict()
    for t in data["tools"]:
        t.pop("number")
    path.write_text(json.dumps(data), encoding="utf-8")

    def fail(*a, **k):
        raise PermissionError("read-only")

    monkeypatch.setattr(ToolLibrary, "save", fail)
    assert [t.number for t in ToolLibrary.load(path).tools] == [1, 2, 3, 4]


@pytest.mark.parametrize("number", [0, 100, -1, 1.5, "3", True])
def test_number_validation(number):
    with pytest.raises(ToolLibraryError, match="číslo nástroje"):
        Tool.from_dict({**GOOD, "number": number})


def test_duplicate_numbers_rejected():
    lib = ToolLibrary.default()
    with pytest.raises(ToolLibraryError, match="T2 už má nástroj 'endmill-0.8'"):
        lib.add({**GOOD, "number": 2})
    added = lib.add(GOOD)  # no number -> lowest free
    assert added.number == 5
    with pytest.raises(ToolLibraryError, match="T1 už má"):
        lib.update("em-1", number=1)
    assert lib.update("em-1", number=42).number == 42
    assert lib.update("em-1", feed_mm_min=111).number == 42  # number kept when not given
    data = ToolLibrary.default().to_dict()
    data["tools"][1]["number"] = 1
    with pytest.raises(ToolLibraryError, match="T1"):
        ToolLibrary.from_dict(data)
    lib.tools[0].number = 42
    with pytest.raises(ToolLibraryError):
        lib.validate()  # em-1 and vbit-0.2 both T42


def test_free_number_fills_gaps_and_library_full():
    lib = ToolLibrary.default()
    lib.update("endmill-0.8", number=50)
    assert lib.free_number() == 2
    full = ToolLibrary(tools=[Tool.from_dict({**GOOD, "id": f"t{n}", "number": n}) for n in range(1, 100)])
    with pytest.raises(ToolLibraryError, match="plná"):
        full.add({**GOOD, "id": "one-more"})


# ---- plausibility limits (M4) ------------------------------------------------------------

@pytest.mark.parametrize("change, text", [
    ({"depth_mm": -6}, "hloubka"),
    ({"depth_mm": 0}, "hloubka"),
    ({"diameter_mm": 11}, "průměr"),
    ({"feed_mm_min": 6000}, "posuv"),
    ({"plunge_mm_min": 0}, "posuv zanoření"),
    ({"plunge_mm_min": 9000}, "posuv zanoření"),
    ({"spindle_rpm": 25000}, "otáčky"),
    ({"spindle_rpm": 0}, "otáčky"),
    ({"name": "x" * 61}, "název"),
    ({"id": "a" * 41}, "ID"),
])
def test_m4_limits(change, text):
    with pytest.raises(ToolLibraryError) as e:
        Tool.from_dict({**GOOD, **change})
    msg = str(e.value)
    assert text in msg
    value = next(iter(change.values()))
    if isinstance(value, (int, float)):
        assert repr(value) in msg or f"{value:g}" in msg  # the bad value is shown


def test_m4_limits_accept_boundaries():
    Tool.from_dict({**GOOD, "depth_mm": -5, "diameter_mm": 10, "feed_mm_min": 5000, "spindle_rpm": 20000,
                    "name": "x" * 60, "id": "a" * 40})


# ---- broken files (L5) -------------------------------------------------------------------

@pytest.mark.parametrize("data", [
    {"version": 1, "tools": ["x"]},
    {"version": 1, "tools": [{**GOOD, "number": "1"}]},
    {"version": 1, "tools": [], "defaults": ["drill"]},
    {"version": 1, "tools": [], "defaults": {"drill": 5}},
    {"version": 1, "tools": [{**GOOD, "name": 5}]},
    {"version": 1, "tools": [{**GOOD, "id": 5}]},
    {"version": 1, "tools": {}},
    [],
])
def test_l5_bad_types_raise_library_error(tmp_path, data):
    path = tmp_path / "lib.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ToolLibraryError):
        ToolLibrary.load(path)


def test_l5_non_utf8_file(tmp_path):
    path = tmp_path / "lib.json"
    path.write_bytes(b'{"version": 1, "tools": [], "x": "\xff\xfe"}')
    with pytest.raises(ToolLibraryError, match="UTF-8"):
        ToolLibrary.load(path)


def test_l7_find_tolerates_inch_rounding():
    lib = ToolLibrary.default()
    assert lib.find("drill", 1.001).id == "drill-1.0"  # 0.0394" = 1.0008 mm
    assert lib.find("drill", 0.8001).id == "drill-0.8"
    assert lib.find("drill", 1.05) is None


def test_wear_limit_optional_round_trip(tmp_path):
    lib = ToolLibrary.default()
    data = lib.to_dict()
    assert all("wear_limit_m" not in t for t in data["tools"])  # old files stay unchanged
    data["tools"][0]["wear_limit_m"] = 25
    path = tmp_path / "lib.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    loaded = ToolLibrary.load(path)
    assert loaded.tools[0].wear_limit_m == 25
    assert loaded.to_dict()["tools"][0]["wear_limit_m"] == 25
    for bad in (0, -1, "x", 1e9):
        d = json.loads(json.dumps(data))
        d["tools"][0]["wear_limit_m"] = bad
        with pytest.raises(ToolLibraryError):
            ToolLibrary.from_dict(d)
