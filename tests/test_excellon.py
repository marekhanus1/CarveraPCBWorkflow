from conftest import DATA

from pcbcam import format_diameter, parse_drill_sizes


def test_parse_sample_drill_file():
    assert parse_drill_sizes(DATA / "test-PTH.drl") == {0.8: 4, 1.0: 2, 2.0: 1}


def test_parse_inch_and_merge_same_sizes(tmp_path):
    f = tmp_path / "x.drl"
    f.write_text("M48\nINCH\nT1C0.0315\nT2C0.0315\nT3C0.0\n%\nT1\nX1Y1\nX2Y2\nT2\nX3Y3\nT3\nX4Y4\nM30\n")
    # 0.0315" = 0.8001 mm -> rounded to 0.8; both tools merged; zero diameter ignored
    assert parse_drill_sizes(f) == {0.8: 3}


def test_parse_kicad_style_header(tmp_path):
    f = tmp_path / "k.drl"
    f.write_text("M48\n; DRILL file {KiCad 9}\nFMAT,2\nMETRIC\nT1C0.600\nT2C2.300\n%\nG90\nG05\nT1\n"
                 "X18.55Y14.3\nX18.55Y10.7\nT2\nX10.55Y15.6\nM30\n")
    assert parse_drill_sizes(f) == {0.6: 2, 2.3: 1}


def test_format_diameter():
    assert format_diameter(1.0) == "1"
    assert format_diameter(0.8) == "0.8"
    assert format_diameter(0.12345) == "0.123"
