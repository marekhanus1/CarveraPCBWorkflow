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
