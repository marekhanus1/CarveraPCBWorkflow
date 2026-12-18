"""pcbcam.preview: board_info, board_svg, gcode_svg, gcode_stats."""

import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from conftest import DATA, ROOT
from pcbcam.importer import classify
from pcbcam.preview import board_info, board_svg, gcode_stats, gcode_svg

KICAD = DATA / "import" / "kicad"
NS = {"s": "http://www.w3.org/2000/svg"}
PCB2GCODE = shutil.which("pcb2gcode") or ("/usr/local/bin/pcb2gcode"
                                           if shutil.os.path.exists("/usr/local/bin/pcb2gcode") else None)


def kicad_files():
    return classify([KICAD])["boards"][0]["files"]


def parse(svg: str):
    return ET.fromstring(svg)


def group(root, layer):
    return root.find(f".//s:g[@id='layer-{layer}']", NS)


def test_board_info_outline():
    assert board_info(kicad_files()) == {"min_x": 0.0, "min_y": 0.0, "max_x": 20.0, "max_y": 15.0,
                                         "w": 20.0, "h": 15.0, "source": "outline"}
    info = board_info({"outline": str(DATA / "validate" / "offset" / "test-Edge_Cuts.gbr")})
    assert (info["min_x"], info["min_y"], info["w"], info["h"]) == (-37.3, -12.1, 20.0, 15.0)


def test_board_info_fallback_copper_and_holes():
    info = board_info({"front": DATA / "test-F_Cu.gbr", "drills": [DATA / "test-PTH.drl"]})
    assert info["source"] == "copper"
    assert info["min_x"] == pytest.approx(2.2) and info["max_x"] == pytest.approx(17.85)
    with pytest.raises(ValueError):
        board_info({"front": None, "drills": []})


def test_board_svg_layers_and_classes():
    root = parse(board_svg(kicad_files()))
    for layer in ("outline", "front", "back", "drills"):
        g = group(root, layer)
        assert g is not None and f"layer-{layer}" in g.get("class")
    drills = group(root, "drills")
    holes = drills.findall("s:circle", NS)
    assert len(holes) == 6
    assert sum("npth" in h.get("class") for h in holes) == 1
    assert drills.find("s:path[@class='slot npth']", NS) is not None
    # RoundRect macro -> polygon + rounding (circles and lines), arc track, region
    defs = root.find("s:defs", NS)
    assert defs.find(".//s:polygon", NS) is not None
    front = group(root, "front")
    assert any("A5 5 0" in (p.get("d") or "") for p in front.iter(f"{{{NS['s']}}}path"))
    assert len(front.findall("s:use", NS)) == 7
    vb = [float(v) for v in root.get("viewBox").split()]
    assert vb[0] < 0 and vb[0] + vb[2] > 20 and -vb[1] > 15  # board 0..20 x 0..15 inside, y flipped
    assert root.find("s:g[@class='flip']", NS).get("transform") == "scale(1 -1)"


def test_board_svg_normalize_offset_board():
    off = DATA / "validate" / "offset"
    files = {"front": off / "test-F_Cu.gbr", "outline": off / "test-Edge_Cuts.gbr", "drills": [off / "test-PTH.drl"]}
    root = parse(board_svg(files))
    assert root.get("data-offset-x") == "-37.3" and root.get("data-offset-y") == "-12.1"
    assert "translate(37.3 12.1)" in root.find("s:g[@class='flip']", NS).get("transform")
    vb = [float(v) for v in root.get("viewBox").split()]
    assert -2 < vb[0] < 0 and vb[0] + vb[2] > 20
    raw = parse(board_svg(files, normalize=False))
    assert raw.get("data-offset-x") == "0"


def test_board_svg_subset_mirror_and_bad_layer(tmp_path):
    bad = tmp_path / "bad-B_Cu.gbr"
    bad.write_text("%FSLAX46Y46*%\n%MOMM*%\nG04 broken*\n%ADD10C,0.1*%\nD10*\nX1Y1D02*\n%garbage")
    files = dict(kicad_files(), back=bad)
    root = parse(board_svg(files, layers=("outline", "back"), mirror_back=True))
    assert group(root, "front") is None and group(root, "drills") is None
    assert group(root, "back").get("data-error")
    root = parse(board_svg(kicad_files(), mirror_back=True))
    assert "scale(-1 1)" in group(root, "back").get("transform")


def test_board_svg_clear_polarity(tmp_path):
    g = tmp_path / "clear-F_Cu.gbr"
    g.write_text("%FSLAX46Y46*%\n%MOMM*%\n%LPD*%\n%ADD10C,5.0*%\n%ADD11C,1.0*%\nD10*\nX5000000Y5000000D03*\n"
                 "%LPC*%\nD11*\nX5000000Y5000000D03*\n%LPD*%\nM02*\n")
    root = parse(board_svg({"front": g}))
    assert root.find(".//s:mask", NS) is not None
    assert group(root, "front").find("s:g[@mask]", NS) is not None


GCODE = """(@FC|TOOL|number=1|name=V-bit 0.2 mm|type=VBit|diameter=0.2)
(@FC|TOOL|number=3|name=Drill 0.8 mm|type=Drill|diameter=0.8)
G21 G90
M6 T3
G0 Z5
G0 X10 Y0
G1 Z-1 F100
G1 Z5
G81 X20 Y0 Z-1 R1 F100
X30
G80
T1
M6
G0 X0 Y0
G1 Z-0.1 F100
G1 X10 Y0 F600
G1 X20 Y0
G1 X20 Y10
G3 X10 Y20 I-10 J0
G91
G1 X-10
G90
G0 Z5
G20
G0 X1 Y1
G4 P2
M30
"""


def test_gcode_stats_handwritten(tmp_path):
    nc = tmp_path / "t.nc"
    nc.write_text(GCODE)
    st = gcode_stats(nc)
    tools = {t["number"]: t for t in st["tools"]}
    assert tools[3]["name"] == "Drill 0.8 mm" and tools[3]["plunges"] == 3
    t1 = tools[1]
    import math
    assert t1["cut_length_mm"] == pytest.approx(20 + 10 + 10 * math.pi / 2 + 10, abs=0.05)
    assert t1["plunges"] == 1
    b = st["bounds"]
    assert b["max_x"] == pytest.approx(30) and b["max_y"] == pytest.approx(25.4)  # G81 X30, G20 X1 Y1
    assert b["min_z"] == -1 and b["max_z"] == 5
    assert st["cut_bounds"]["max_y"] == pytest.approx(20)
    assert st["tool_changes"] == 2
    assert 5 < st["est_time_s"] < 60


def test_gcode_svg_handwritten(tmp_path):
    nc = tmp_path / "t.nc"
    nc.write_text(GCODE)
    root = parse(gcode_svg(nc, stock={"w": 40, "h": 30}))
    assert root.find(".//s:rect[@class='stock']", NS) is not None
    t3 = root.find(".//s:g[@data-tool='3']", NS)
    assert len(t3.findall("s:circle[@class='drill']", NS)) == 3
    t1 = root.find(".//s:g[@data-tool='1']", NS)
    d = t1.find("s:path[@class='cut']", NS).get("d")
    assert d.startswith("M0 0L20 0") and "A10 10 0 0 1 10 20" in d  # collinear X10, X20 merged
    assert root.find(".//s:path[@class='rapid']", NS) is not None
    assert root.find(".//s:g[@class='origin']", NS) is not None
    labels = [t.text for t in root.iter(f"{{{NS['s']}}}text")]
    assert "T1 V-bit 0.2 mm" in labels and "T3 Drill 0.8 mm" in labels
    root = parse(gcode_svg(nc, show_rapids=False))
    assert root.find(".//s:path[@class='rapid']", NS) is None


def test_gcode_svg_alignment_pins(tmp_path):
    """JA-01: side B preview draws the alignment pins (rings + legend line); without pins nothing."""
    nc = tmp_path / "t.nc"
    nc.write_text(GCODE)
    pins = [{"x": 20, "y": 3, "diameter": 3.0, "depth": -3.6}, {"x": 20, "y": 67, "diameter": 3.0}]
    root = parse(gcode_svg(nc, stock={"w": 40, "h": 70}, pins=pins))
    rings = root.findall(".//s:g[@class='pins']/s:g[@class='pin']/s:circle", NS)
    assert [(c.get("cx"), c.get("cy"), c.get("r")) for c in rings] == [("20", "3", "1.5"), ("20", "67", "1.5")]
    labels = [t.text for t in root.iter(f"{{{NS['s']}}}text")]
    assert "zarovnávací kolíky ⌀3 mm" in labels
    plain = parse(gcode_svg(nc, stock={"w": 40, "h": 70}, pins=[{"x": "bad"}]))
    assert plain.find(".//s:g[@class='pins']", NS) is None


def test_gcode_svg_truncates_large_program(tmp_path):
    nc = tmp_path / "big.nc"
    lines = ["G21 G90 M6 T1", "G0 X0 Y0", "G1 Z-0.1 F500"]
    lines += [f"G1 X{i % 2 * 50} Y{i * 0.01:.2f}" for i in range(30000)]
    nc.write_text("\n".join(lines) + "\n")
    root = parse(gcode_svg(nc, max_segments=1000))
    assert root.get("data-truncated") == "1"
    st = gcode_stats(nc)
    assert st["tools"][0]["cut_length_mm"] > 30000 * 50 * 0.99


@pytest.mark.skipif(PCB2GCODE is None, reason="pcb2gcode není nainstalovaný")
def test_gcode_stats_real_job(tmp_path):
    r = subprocess.run([sys.executable, "-m", "pcbcam", "--job-dir", str(tmp_path), "--front",
                        str(DATA / "test-F_Cu.gbr"), "--outline", str(DATA / "test-Edge_Cuts.gbr"),
                        "--drill", str(DATA / "test-PTH.drl")], cwd=ROOT, capture_output=True, text=True,
                       timeout=300)
    assert r.returncode == 0, r.stderr[-2000:]
    nc = tmp_path / "merged.nc"
    st = gcode_stats(nc)
    numbers = [t["number"] for t in st["tools"]]
    assert len(numbers) >= 3
    assert all(t["name"] for t in st["tools"])
    drills = [t for t in st["tools"] if "Drill" in t["name"]]
    assert sum(t["plunges"] for t in drills) >= 6
    assert st["cut_bounds"]["min_x"] < 0 < st["cut_bounds"]["max_x"]  # outline cut outside the edge
    assert st["est_time_s"] > 60
    root = parse(gcode_svg(nc, stock={"x": 0, "y": 0, "w": 30, "h": 25}))
    assert len(root.findall(".//s:g[@class='legend']/s:g", NS)) == len(st["tools"])
