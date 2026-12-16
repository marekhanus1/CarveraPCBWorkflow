"""Offscreen smoke test of the PyQt6 GUI: Export must only offer the G-code of the last successful Process."""

import os
import shutil
import time

import pytest
from conftest import DATA

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PyQt6.QtWidgets")

import main  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")


@pytest.fixture
def window(tmp_path, monkeypatch, qapp):
    out = tmp_path / "output"
    monkeypatch.setattr(main, "OUTPUT_DIR", out)
    monkeypatch.setattr(main, "TOOLS_JSON", out / main.TOOLS_NAME)
    monkeypatch.setattr(main, "GUI_SETTINGS_PATH", tmp_path / "gui_settings.json")
    errors = []
    monkeypatch.setattr(main.QMessageBox, "critical", lambda *a, **k: errors.append(a[2] if len(a) > 2 else a))
    monkeypatch.setattr(main.QMessageBox, "warning", lambda *a, **k: errors.append(a[2] if len(a) > 2 else a))
    w = main.MainWindow()
    w.errors = errors
    yield w
    main.QThreadPool.globalInstance().waitForDone()  # SVG render tasks
    qapp.processEvents()
    w.close()
    w.deleteLater()
    qapp.processEvents()


@pytest.fixture(scope="module")
def qapp():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app


def _process(w, qapp, front, outline, drill):
    w.front_copper.get_path = lambda: str(front)
    w.outline.get_path = lambda: str(outline)
    w.drill.get_path = lambda: str(drill)
    w.on_process()
    assert not w.viewer.export_btn.isEnabled()  # disabled while processing
    deadline = 600
    from PyQt6.QtCore import QElapsedTimer
    timer = QElapsedTimer()
    timer.start()
    while not w.process_btn.isEnabled():
        qapp.processEvents()
        time.sleep(0.02)
        assert timer.elapsed() < deadline * 1000, "processing timed out"
    qapp.processEvents()


def test_export_only_after_successful_process(window, qapp, tmp_path, monkeypatch):
    w = window
    assert not w.viewer.export_btn.isEnabled()  # nothing processed in this session yet

    _process(w, qapp, DATA / "test-F_Cu.gbr", DATA / "test-Edge_Cuts.gbr", DATA / "test-PTH.drl")
    assert w.status_label.text().startswith("Done"), w.errors
    assert w.viewer.export_btn.isEnabled()
    assert w.viewer.gcode_path == w.last_result.gcode_path
    assert w.tool_list.table.rowCount() > 0

    target = tmp_path / "exported.nc"
    monkeypatch.setattr(main.QFileDialog, "getSaveFileName", lambda *a, **k: (str(target), ""))
    w.viewer.export_gcode()
    assert target.read_bytes() == w.last_result.gcode_path.read_bytes()

    # failed run (missing input): the previous merged.nc stays on disk, but must not be exportable
    _process(w, qapp, tmp_path / "missing-F_Cu.gbr", DATA / "test-Edge_Cuts.gbr", DATA / "test-PTH.drl")
    assert w.status_label.text() == "Failed"
    assert (main.OUTPUT_DIR / "merged.nc").exists()
    assert not w.viewer.export_btn.isEnabled()
    assert w.viewer.gcode_path is None
    assert w.viewer.file_list.count() == 0
    assert w.tool_list.table.rowCount() == 0

    _process(w, qapp, DATA / "test-F_Cu.gbr", DATA / "test-Edge_Cuts.gbr", DATA / "test-PTH.drl")
    assert w.viewer.export_btn.isEnabled()
    assert w.tool_list.table.rowCount() > 0
