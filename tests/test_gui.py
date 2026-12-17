"""Offscreen tests of the PyQt6 GUI (main.py)."""

import json
import os
import shutil
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from conftest import DATA

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PyQt6.QtWidgets")

import main  # noqa: E402
from PyQt6.QtCore import QElapsedTimer, Qt, QTimer  # noqa: E402
from PyQt6.QtGui import QImage  # noqa: E402

from pcbcam import PcbCamError, ToolLibrary  # noqa: E402

needs_pcb2gcode = pytest.mark.skipif(shutil.which("pcb2gcode") is None, reason="pcb2gcode not installed")


@pytest.fixture(scope="module")
def qapp():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated output dir, GUI settings and tool library; message boxes recorded instead of shown."""
    out = tmp_path / "output"
    library = tmp_path / "tool_library.json"
    ToolLibrary.default(library).save()
    monkeypatch.setattr(main, "OUTPUT_DIR", out)
    monkeypatch.setattr(main, "TOOLS_JSON", out / main.TOOLS_NAME)
    monkeypatch.setattr(main, "GUI_SETTINGS_PATH", tmp_path / "gui_settings.json")
    monkeypatch.setattr(main, "LIBRARY_PATH", library)
    errors = []
    monkeypatch.setattr(main.QMessageBox, "critical", lambda *a, **k: errors.append(a[2] if len(a) > 2 else a))
    monkeypatch.setattr(main.QMessageBox, "warning", lambda *a, **k: errors.append(a[2] if len(a) > 2 else a))
    return SimpleNamespace(out=out, library=library, errors=errors, tmp=tmp_path)


@pytest.fixture
def window(env, qapp):
    w = main.MainWindow()
    w.errors = env.errors
    yield w
    w._wait_for_worker()
    main.QThreadPool.globalInstance().waitForDone()  # SVG render tasks
    qapp.processEvents()
    w._close_when_done = False
    w._worker_thread = None
    w.close()
    w.deleteLater()
    qapp.processEvents()


def _wait(qapp, cond, timeout_s=600):
    timer = QElapsedTimer()
    timer.start()
    while not cond():
        qapp.processEvents()
        time.sleep(0.02)
        assert timer.elapsed() < timeout_s * 1000, "timed out"
    qapp.processEvents()


def _process(w, qapp, front, outline, drill):
    w.front_copper.get_path = lambda: str(front)
    w.outline.get_path = lambda: str(outline)
    w.drill.get_path = lambda: str(drill)
    w.on_process()
    assert not w.viewer.export_btn.isEnabled()  # disabled while processing
    _wait(qapp, lambda: w.process_btn.isEnabled())


class FakeJob:
    """Stand-in for pcbcam.generate_job: records calls, optionally blocks until released."""

    def __init__(self, block=False, error=None):
        self.calls = []
        self.release = threading.Event()
        if not block:
            self.release.set()
        self.error = error

    def __call__(self, job_dir, **kwargs):
        self.calls.append(kwargs)
        self.release.wait(30)
        if self.error:
            raise self.error
        job_dir.mkdir(parents=True, exist_ok=True)
        gcode = job_dir / "merged.nc"
        gcode.write_text("G0 X0\n")
        (job_dir / main.TOOLS_NAME).write_text(json.dumps(
            [{"number": 1, "name": "Fake", "type": "vbit", "diameter": 0.1, "operations": ["isolation"]}]))
        return SimpleNamespace(gcode_path=gcode, warnings=[])


def _start_fake(w, monkeypatch, job):
    monkeypatch.setattr(main, "generate_job", job)
    w.front_copper.get_path = lambda: str(DATA / "test-F_Cu.gbr")
    w.on_process()


@needs_pcb2gcode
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


# ---- M5: closing the window during Process ---------------------------------------------------

def test_close_during_process_refused_then_closes_when_done(window, qapp, monkeypatch):
    w = window
    w.show()
    asked = []
    answer = [main.QMessageBox.StandardButton.No]
    monkeypatch.setattr(main.QMessageBox, "question", lambda *a, **k: asked.append(a) or answer[0])
    job = FakeJob(block=True)
    _start_fake(w, monkeypatch, job)
    assert w.processing

    w.close()  # "No": stay open, keep processing
    qapp.processEvents()
    assert len(asked) == 1
    assert w.isVisible() and w.processing

    answer[0] = main.QMessageBox.StandardButton.Yes
    w.close()  # "Yes": close once pcb2gcode is done
    qapp.processEvents()
    assert w.isVisible() and w.processing

    job.release.set()
    _wait(qapp, lambda: not w.isVisible(), 30)
    assert not w.processing


def test_quit_during_process_waits_for_worker(window, qapp, monkeypatch):
    """app.quit() while processing: aboutToQuit waits for the worker, the QThread is never destroyed running."""
    w = window
    job = FakeJob(block=True)
    _start_fake(w, monkeypatch, job)
    thread = w._worker_thread
    assert thread.isRunning()
    threading.Timer(0.2, job.release.set).start()  # main thread is blocked in wait()
    w._wait_for_worker()  # what aboutToQuit runs
    assert thread.isFinished()
    _wait(qapp, lambda: not w.processing, 30)
    assert w.status_label.text() == "Done"


# ---- M6: malformed drill file / safety net ---------------------------------------------------

def test_malformed_drill_file_shows_message(window, env):
    bad = env.tmp / "bad.drl"
    bad.write_text("M48\nMETRIC\nT1C0..8\n%\nT1\nX1Y1\nM30\n")
    window.drill.path_edit.setText(str(bad))  # used to abort the app (ValueError in a slot)
    assert any("Cannot parse drill file" in str(e) for e in env.errors), env.errors
    assert window.drill_list.list.count() == 0


def test_drill_parse_pcbcam_error_shows_message(window, env, monkeypatch):
    def boom(path):
        raise PcbCamError("bad excellon")
    monkeypatch.setattr(main, "parse_drill_sizes", boom)
    window.drill.path_edit.setText(str(DATA / "test-PTH.drl"))
    assert any("bad excellon" in str(e) for e in env.errors), env.errors


def test_excepthook_catches_slot_exceptions(qapp, monkeypatch):
    shown = []
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)  # restored after the test
    monkeypatch.setattr(main.QMessageBox, "exec", lambda self: shown.append(self.text()))
    main.install_excepthook()
    assert sys.excepthook is main._excepthook

    def bad_slot():
        raise ValueError("slot exploded")
    QTimer.singleShot(0, bad_slot)  # without the hook PyQt6 would abort the process here
    _wait(qapp, lambda: shown, 10)
    assert "slot exploded" in shown[0]


# ---- L1: all drills unchecked ----------------------------------------------------------------

def test_all_drills_unchecked_blocks_process(window, env, monkeypatch):
    w = window
    job = FakeJob()
    monkeypatch.setattr(main, "generate_job", job)
    w.drill.path_edit.setText(str(DATA / "test-PTH.drl"))
    assert w.drill_list.list.count() > 0
    for i in range(w.drill_list.list.count()):
        w.drill_list.list.item(i).setCheckState(Qt.CheckState.Unchecked)
    assert w.drill_list.selected_diameters() == []
    w.front_copper.get_path = lambda: str(DATA / "test-F_Cu.gbr")
    w.on_process()
    assert not w.processing
    assert job.calls == []
    assert any("No drill is checked" in str(e) for e in env.errors), env.errors
    assert w.process_btn.isEnabled()


def test_checked_drills_are_passed(window, qapp, monkeypatch):
    w = window
    job = FakeJob()
    w.drill.path_edit.setText(str(DATA / "test-PTH.drl"))
    expected = w.drill_list.selected_diameters()
    assert expected
    _start_fake(w, monkeypatch, job)
    _wait(qapp, lambda: not w.processing, 30)
    assert job.calls[0]["drills_available"] == expected


# ---- L5: any library error at startup --------------------------------------------------------

def test_startup_library_unexpected_error(env, qapp, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("weird failure")
    monkeypatch.setattr(main.ToolLibrary, "load", classmethod(lambda cls, *a, **k: boom()))
    w = main.MainWindow()
    try:
        assert any("weird failure" in str(e) for e in env.errors), env.errors
        assert w.library.to_dict() == ToolLibrary.default().to_dict()
    finally:
        w.deleteLater()
        qapp.processEvents()


# ---- R1: SVG preview cache race --------------------------------------------------------------

def _svg(path, w, h):
    path.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}">'
                    f'<rect width="{w}" height="{h}" fill="red"/></svg>')


def test_stale_svg_render_is_ignored(window, env, qapp):
    v = window.viewer
    env.out.mkdir(parents=True)
    svg = env.out / "board.svg"
    _svg(svg, 200, 100)  # old board: landscape
    v.show_results(None)
    old_stamp = main._file_stamp(svg)
    old_gen = v.generation
    old_image = QImage(200, 100, QImage.Format.Format_RGB32)

    # new Process: results cleared, same file name rewritten with different content
    v.clear()
    assert not v.pending and not v.cache
    time.sleep(0.01)
    _svg(svg, 100, 300)  # new board: portrait
    v.show_results(None)
    # the old render finishes late; it must neither be displayed nor cached for the new file
    v._on_rendered(str(svg), old_stamp, old_gen, old_image)
    main.QThreadPool.globalInstance().waitForDone()
    _wait(qapp, lambda: not v.pixmap_item.pixmap().isNull(), 10)
    pix = v.pixmap_item.pixmap()
    assert pix.height() > pix.width()
    assert v.cache[str(svg)][0] == main._file_stamp(svg)


# ---- R2: library reload, no stale outputs ----------------------------------------------------

def test_stale_outputs_not_shown_at_startup(env, qapp):
    env.out.mkdir(parents=True)
    _svg(env.out / "old.svg", 10, 10)
    (env.out / main.TOOLS_NAME).write_text(json.dumps(
        [{"number": 1, "name": "Old", "type": "vbit", "diameter": 0.1, "operations": ["isolation"]}]))
    w = main.MainWindow()
    try:
        assert w.viewer.file_list.count() == 0
        assert w.tool_list.table.rowCount() == 0
        assert not w.viewer.export_btn.isEnabled()
        w.viewer.refresh()  # Refresh button
        assert w.viewer.file_list.count() == 0
    finally:
        w.deleteLater()
        qapp.processEvents()


def _rename_first_tool(library_path, name):
    data = json.loads(library_path.read_text())
    data["tools"][0]["name"] = name
    library_path.write_text(json.dumps(data, indent=2))
    return data["tools"][0]["id"]


def test_library_reloaded_before_each_process(window, env, qapp, monkeypatch):
    w = window
    tool_id = _rename_first_tool(env.library, "Edited in hub")  # after the window started
    job = FakeJob()
    _start_fake(w, monkeypatch, job)
    _wait(qapp, lambda: not w.processing, 30)
    assert job.calls[0]["library"].get(tool_id).name == "Edited in hub"

    # a later edit is noticed when the Tool List is shown
    _rename_first_tool(env.library, "Edited again")
    w.tabs.setCurrentWidget(w.tool_list)
    assert "changed since this Process" in w.tool_list.status_label.text()


def test_broken_library_refuses_process(window, env, monkeypatch):
    w = window
    env.library.write_text("{not json")
    job = FakeJob()
    _start_fake(w, monkeypatch, job)
    assert not w.processing
    assert job.calls == []
    assert any("tool library" in str(e).lower() for e in env.errors), env.errors


# ---- back side refused by pcbcam -------------------------------------------------------------

def test_pcbcam_error_is_shown(window, env, qapp, monkeypatch):
    w = window
    assert not w.bottom_copper.isEnabled()  # double-sided boards are not supported
    job = FakeJob(error=PcbCamError("Back side jobs are not supported"))
    _start_fake(w, monkeypatch, job)
    _wait(qapp, lambda: not w.processing, 30)
    assert w.status_label.text() == "Failed"
    assert any("Back side" in str(e) for e in env.errors), env.errors
    assert not w.viewer.export_btn.isEnabled()
