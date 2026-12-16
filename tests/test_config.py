import pytest

from pcbcam import ToolLibrary, ToolSelection, build_config, render_config
from pcbcam.settings import parse_config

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


def _default_values(**kw):
    lib = ToolLibrary.default()
    roles = ToolSelection().resolve(lib)
    return build_config(roles, output_dir="/abs/job", **kw)


def test_default_config_equals_legacy_config():
    build = _default_values()
    generated = parse_config(render_config(build.values))
    legacy = parse_config(LEGACY_CONFIG)
    assert generated.pop("output-dir") == "/abs/job"
    legacy.pop("output-dir")
    assert generated == legacy
    assert build.warnings == []


def test_rendered_text_is_line_identical_except_output_dir():
    text = render_config(_default_values().values)
    legacy = LEGACY_CONFIG.strip().replace("output-dir=output", "output-dir=/abs/job")
    assert text.strip() == legacy


def test_drills_available_and_overrides():
    build = _default_values(drills_available=[1.0, 0.8, 0.8], settings={"zsafe": 3, "nog81": None,
                                                                          "isolation-width": 2.5})
    v = parse_config(render_config(build.values))
    assert v["drills-available"] == "0.8,1"
    assert v["zsafe"] == "3"
    assert v["isolation-width"] == "2.5"
    assert "nog81" not in v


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
