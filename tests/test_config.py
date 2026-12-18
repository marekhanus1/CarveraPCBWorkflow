import pytest

from pcbcam import ToolLibrary, ToolSelection, build_config, render_config
from pcbcam.settings import parse_bool, parse_config

# config.cfg as it was in the repo before the tool library (commit 114b901)
LEGACY_CONFIG = """
zsafe=1.5
zchange=30
spinup-time=1
metric=1
metricoutput=1
nog64=1
output-dir=output
mirror-axis=25

milling-overlap=20%
mill-diameters=0.2
zwork=-0.1
isolation-width=5
mill-feed=600
mill-speed=16000

cutter-diameter=0.8
zcut=-1.7
cut-infeed=150
cut-feed=150
cut-speed=16000

zdrill=-2
drill-feed=100
drill-speed=16000
nog91-1=1
nog81=1
zmilldrill=-2
drill-side=front
milldrill-diameter=0.8
min-milldrill-hole-diameter=1.7
"""
# The seed library keeps every value of the legacy config except the spindle speed: 16000 was
# lowered to the Carvera Air maximum of 13000 rpm (the firmware clamped it to 13000 anyway).
EXPECTED_CONFIG = LEGACY_CONFIG.replace("-speed=16000", "-speed=13000")


def _default_values(**kw):
    lib = ToolLibrary.default()
    roles = ToolSelection().resolve(lib)
    return build_config(roles, output_dir="/abs/job", **kw)


def test_default_config_equals_legacy_config():
    build = _default_values()
    generated = parse_config(render_config(build.values))
    legacy = parse_config(EXPECTED_CONFIG)
    assert {k: v for k, v in parse_config(LEGACY_CONFIG).items() if v != legacy[k]} == {
        "mill-speed": "16000", "cut-speed": "16000", "drill-speed": "16000"}
    assert generated.pop("output-dir") == "/abs/job"
    legacy.pop("output-dir")
    assert generated == legacy
    assert build.warnings == []


def test_rendered_text_is_line_identical_except_output_dir():
    text = render_config(_default_values().values)
    legacy = EXPECTED_CONFIG.strip().replace("output-dir=output", "output-dir=/abs/job")
    assert text.strip() == legacy


def test_drills_available_and_overrides():
    build = _default_values(drills_available=[1.0, 0.8, 0.8], settings={"zsafe": 3, "mirror-axis": None,
                                                                          "isolation-width": "2.5"})
    v = parse_config(render_config(build.values))
    # M3: pcb2gcode tolerance syntax, a hole is only snapped to a drill within +-0.15 mm
    assert v["drills-available"] == "0.8:-0.15:+0.15,1:-0.15:+0.15"
    assert v["zsafe"] == "3"
    assert v["isolation-width"] == "2.5"
    assert "mirror-axis" not in v
    tight = _default_values(drills_available=[0.8], drill_tolerance=0.05)
    assert tight.values["drills-available"] == "0.8:-0.05:+0.05"


def test_reserved_and_option_keys_rejected():
    with pytest.raises(ValueError):
        _default_values(settings={"output-dir": "/tmp"})
    with pytest.raises(ValueError):
        _default_values(settings={"auto_ext_out": True})


def test_tool_selection_maps_to_pcb2gcode_keys():
    lib = ToolLibrary.default()
    lib.add({"id": "vbit-30", "name": "V-bit 30deg 0.1 mm", "type": "vbit", "diameter_mm": 0.1,
             "spindle_rpm": 12000, "feed_mm_min": 400, "plunge_mm_min": 100, "depth_mm": -0.05})
    lib.add({"id": "em-1", "name": "End mill 1 mm", "type": "endmill", "diameter_mm": 1,
             "spindle_rpm": 14000, "feed_mm_min": 300, "stepdown_mm": 0.6, "depth_mm": -1.8})
    roles = ToolSelection.coerce({"isolation": "vbit-30", "milldrill": "em-1"}).resolve(lib)
    build = build_config(roles)
    v = parse_config(render_config(build.values))
    assert (v["mill-diameters"], v["zwork"], v["mill-feed"], v["mill-speed"], v["mill-vertfeed"]) == \
        ("0.1", "-0.05", "400", "12000", "100")
    assert v["milldrill-diameter"] == "1"
    assert v["cutter-diameter"] == "0.8"  # outline still the default
    assert any("feed/speed of the outline tool" in w for w in build.warnings)


def test_unknown_role():
    with pytest.raises(ValueError):
        ToolSelection.coerce({"engrave": "x"})


# ---- L6: per-job overrides cannot bypass safety -----------------------------------------

@pytest.mark.parametrize("settings", [
    {"zwork": 0.5},  # tool parameters come from the library
    {"mill-feed": 5000},
    {"zdrill": -1},
    {"metric": 0},
    {"metricoutput": "0"},
    {"metric": None},
    {"nog81": 0},
    {"nom6": 1},
    {"preamble": "/etc/passwd"},
    {"postamble": "x.ngc"},
    {"software": "mach3"},
    {"onedrill": 1},
    {"al-front": 1},
    {"drills-available": "0.1"},
    {"drill-side": "back"},
    {"no-such-option": 1},
    {"zsafe": 0},
    {"zsafe": -1},
    {"zsafe": "abc"},
    {"zsafe": float("nan")},
    {"zchange": 1},  # below zsafe 1.5
    {"zsafe": 40},  # above zchange 30
    {"zmilldrill": 0.5},
    {"zbridges": 1},
    {"min-milldrill-hole-diameter": -1},
    {"milling-overlap": "150%"},
    {"voronoi": "maybe"},
])
def test_l6_dangerous_settings_rejected(settings):
    with pytest.raises(ValueError):
        _default_values(settings=settings)


def test_l6_allowed_settings_normalized():
    v = _default_values(settings={"metric": "1", "zsafe": "2,5", "zchange": 25, "voronoi": "true",
                                  "milling-overlap": "30%", "min-milldrill-hole-diameter": "inf"}).values
    assert (v["metric"], v["zsafe"], v["zchange"], v["voronoi"], v["milling-overlap"]) == (1, 2.5, 25, True, "30%")
    assert render_config(v).count("voronoi=1") == 1
    assert v["min-milldrill-hole-diameter"] == "inf"


# ---- L5: drill list -----------------------------------------------------------------------

@pytest.mark.parametrize("drills", [[float("nan")], [float("inf")], [0], [-1], ["abc"], [True], "0.8", [11]])
def test_l5_bad_drills_rejected(drills):
    with pytest.raises(ValueError):
        _default_values(drills_available=drills)


# ---- M7: milled holes larger than the end mill ----------------------------------------------

def test_m7_min_milldrill_at_least_tool_plus_margin():
    lib = ToolLibrary.default()
    lib.add({"id": "em-2", "name": "End mill 2 mm", "type": "endmill", "diameter_mm": 2,
             "spindle_rpm": 12000, "feed_mm_min": 150, "depth_mm": -1.7})
    roles = ToolSelection.coerce({"milldrill": "em-2"}).resolve(lib)
    build = build_config(roles)
    assert build.values["min-milldrill-hole-diameter"] == 2.1
    assert any("zvětšena z 1,7 na 2,1 mm" in w and "průměr 2 mm" in w for w in build.warnings)
    # small end mill: decimal comma also for the original value (0,5 -> 0,8 mm)
    lib.add({"id": "em-07", "name": "End mill 0.7 mm", "type": "endmill", "diameter_mm": 0.7,
             "spindle_rpm": 12000, "feed_mm_min": 150, "depth_mm": -1.7})
    roles = ToolSelection.coerce({"milldrill": "em-07"}).resolve(lib)
    build = build_config(roles, {"min-milldrill-hole-diameter": 0.5})
    assert build.values["min-milldrill-hole-diameter"] == 0.8
    assert any("zvětšena z 0,5 na 0,8 mm" in w and "průměr 0,7 mm" in w for w in build.warnings)
    # the default 0.8 mm end mill keeps the configured 1.7 mm
    assert _default_values().values["min-milldrill-hole-diameter"] == 1.7


# ---- L9: strict booleans -------------------------------------------------------------------

def test_l9_parse_bool():
    for v in (True, 1, "1", "true", "TRUE", "yes", "on"):
        assert parse_bool(v) is True
    for v in (False, 0, "0", "false", "no", "off", ""):
        assert parse_bool(v) is False
    for v in ("maybe", 2, None, [], "falsch"):
        with pytest.raises(ValueError):
            parse_bool(v)
