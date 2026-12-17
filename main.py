import json
import logging
import shutil
import sys
import threading
import traceback
from pathlib import Path

from pcbcam import (
    Pcb2GcodeError,
    PcbCamError,
    ToolLibrary,
    ToolLibraryError,
    format_diameter,
    generate_job,
    parse_drill_sizes,
)
from pcbcam.job import TOOLS_NAME

from PyQt6.QtCore import (
    QObject,
    QRectF,
    QRunnable,
    QSize,
    Qt,
    QThread,
    QThreadPool,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QBrush, QColor, QImage, QImageReader, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QDoubleSpinBox,
    QGraphicsPixmapItem,
    QGroupBox,
    QHeaderView,
    QGraphicsScene,
    QGraphicsView,
    QLabel,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

APP_DIR = Path(__file__).resolve().parent
# job directory of the GUI (generated files of the previous run are replaced on each Process)
OUTPUT_DIR = APP_DIR / "output"
TOOLS_JSON = OUTPUT_DIR / TOOLS_NAME
# GUI state: drills the user unchecked or added in the drill list
GUI_SETTINGS_PATH = APP_DIR / "gui_settings.json"
# tool library file; None = pcbcam default (tool_library.json, shared with the web hub)
LIBRARY_PATH = None
# SVGs are rasterized once at this size (longest side, px); higher = sharper zoom, slower render
SVG_RENDER_SIZE = 4000


def load_gui_settings() -> dict:
    try:
        data = json.loads(GUI_SETTINGS_PATH.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_gui_settings(data: dict):
    GUI_SETTINGS_PATH.write_text(json.dumps(data, indent=2) + "\n")


def load_library() -> ToolLibrary:
    """Load the tool library from disk (raises on any problem)."""
    return ToolLibrary.load(LIBRARY_PATH, create=True)


def _excepthook(exc_type, exc, tb):
    """Safety net: PyQt6 aborts the app on an exception escaping a slot unless sys.excepthook is set."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    logging.error("Unhandled exception", exc_info=(exc_type, exc, tb))
    app = QApplication.instance()
    if app is None or threading.current_thread() is not threading.main_thread():
        return
    if getattr(_excepthook, "showing", False):
        return  # an exception while the previous error box is open
    _excepthook.showing = True
    try:
        box = QMessageBox(QMessageBox.Icon.Critical, "Unexpected error",
                          f"{exc_type.__name__}: {exc}", parent=app.activeWindow())
        box.setDetailedText("".join(traceback.format_exception(exc_type, exc, tb)))
        box.exec()
    except Exception:
        logging.exception("Cannot show the error dialog")
    finally:
        _excepthook.showing = False


def install_excepthook():
    sys.excepthook = _excepthook


class FilePickerRow(QWidget):
    path_changed = pyqtSignal(str)

    def __init__(self, label: str, file_filter: str, parent=None):
        super().__init__(parent)
        self.file_filter = file_filter

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.path_edit = QLineEdit()
        self.path_edit.setReadOnly(True)
        self.path_edit.setPlaceholderText(f"Select {label} file...")
        self.path_edit.textChanged.connect(self.path_changed)
        layout.addWidget(self.path_edit)

        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self.browse)
        layout.addWidget(browse_btn)

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select File", "", self.file_filter
        )
        if path:
            self.path_edit.setText(path)

    def get_path(self) -> str:
        return self.path_edit.text()


class DrillListWidget(QGroupBox):
    """Checkable list of drill diameters; the enabled ones are passed to the job as drills_available.

    Unchecked sizes and user-added drills are remembered in gui_settings.json.
    """

    DIAMETER_ROLE = Qt.ItemDataRole.UserRole
    COUNT_ROLE = Qt.ItemDataRole.UserRole + 1
    CUSTOM_ROLE = Qt.ItemDataRole.UserRole + 2

    def __init__(self, parent=None):
        super().__init__("Available Drills", parent)
        layout = QVBoxLayout(self)

        self.info_label = QLabel("Select a drill file to list its hole sizes.")
        layout.addWidget(self.info_label)

        self.list = QListWidget()
        self.list.itemChanged.connect(self._save)
        self.list.currentItemChanged.connect(self._update_buttons)
        layout.addWidget(self.list)

        add_row = QHBoxLayout()
        self.diameter_spin = QDoubleSpinBox()
        self.diameter_spin.setRange(0.05, 10.0)
        self.diameter_spin.setDecimals(2)
        self.diameter_spin.setSingleStep(0.05)
        self.diameter_spin.setValue(1.0)
        self.diameter_spin.setSuffix(" mm")
        add_btn = QPushButton("Add Drill")
        add_btn.clicked.connect(self._add_custom)
        self.remove_btn = QPushButton("Remove")
        self.remove_btn.setEnabled(False)
        self.remove_btn.clicked.connect(self._remove_selected)
        add_row.addWidget(self.diameter_spin)
        add_row.addWidget(add_btn)
        add_row.addWidget(self.remove_btn)
        add_row.addStretch()
        layout.addLayout(add_row)

    def load_drill_file(self, path: str):
        # user-added drills survive loading another drill file
        custom = [e for e in self._entries() if e[3]]
        sizes = {}
        if path:
            try:
                sizes = parse_drill_sizes(path)
            except OSError as e:
                sizes = {}
                QMessageBox.warning(self, "Drill file", f"Cannot read drill file:\n{e}")
            except Exception as e:  # malformed file: ValueError, pcbcam errors, ...
                logging.warning("Cannot parse drill file %s: %s", path, e)
                sizes = {}
                QMessageBox.warning(self, "Drill file", f"Cannot parse drill file {path}:\n{e}")
            if not isinstance(sizes, dict):
                sizes = {}
        if sizes:
            self.info_label.setText(
                f"Found {len(sizes)} hole size(s). Uncheck drills you don't have and add "
                "the ones you do; holes are rounded to the nearest available drill."
            )
        else:
            self.info_label.setText("Select a drill file to list its hole sizes.")

        state = load_gui_settings()
        unchecked = {round(float(d), 3) for d in state.get("unchecked_drills", [])}
        saved_custom = {round(float(d), 3) for d in state.get("custom_drills", [])}
        custom += [(d, None, d not in unchecked, True) for d in sorted(saved_custom)
                   if all(d != c[0] for c in custom)]
        entries = [(d, count, d not in unchecked, False) for d, count in sizes.items()]
        entries += [e for e in custom if e[0] not in sizes]
        self._rebuild(entries)
        self._save()

    def _entries(self) -> list:
        """List of (diameter, hole_count|None, enabled, custom)."""
        result = []
        for i in range(self.list.count()):
            item = self.list.item(i)
            result.append((
                item.data(self.DIAMETER_ROLE),
                item.data(self.COUNT_ROLE),
                item.checkState() == Qt.CheckState.Checked,
                bool(item.data(self.CUSTOM_ROLE)),
            ))
        return result

    def _rebuild(self, entries):
        self.list.blockSignals(True)
        self.list.clear()
        for d, count, enabled, custom in sorted(entries, key=lambda e: e[0]):
            text = f"{format_diameter(d)} mm"
            if custom:
                text += "  (added)"
            elif count is not None:
                text += f"  ({count} hole{'' if count == 1 else 's'})"
            item = QListWidgetItem(text)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if enabled else Qt.CheckState.Unchecked)
            item.setData(self.DIAMETER_ROLE, d)
            item.setData(self.COUNT_ROLE, count)
            item.setData(self.CUSTOM_ROLE, custom)
            self.list.addItem(item)
        self.list.blockSignals(False)
        self._update_buttons()

    def _add_custom(self):
        d = round(self.diameter_spin.value(), 3)
        entries = self._entries()
        for i, (ed, count, _, custom) in enumerate(entries):
            if ed == d:
                entries[i] = (ed, count, True, custom)  # already listed: just re-enable
                break
        else:
            entries.append((d, None, True, True))
        self._rebuild(entries)
        self._save()

    def _remove_selected(self):
        item = self.list.currentItem()
        if item and item.data(self.CUSTOM_ROLE):
            self.list.takeItem(self.list.row(item))
            self._save()

    def _update_buttons(self, *_):
        item = self.list.currentItem()
        self.remove_btn.setEnabled(bool(item and item.data(self.CUSTOM_ROLE)))

    def selected_diameters(self):
        """Checked drill diameters, or None when no drill file is loaded (use the file's sizes).

        An empty list means the user unchecked every drill; the caller must not pass it to the
        job (pcbcam would treat it as "use the holes as they are").
        """
        if self.list.count() == 0:
            return None
        return [e[0] for e in self._entries() if e[2]]

    def _save(self, *_):
        if self.list.count() == 0:
            return  # nothing loaded yet; keep the saved state
        entries = self._entries()
        state = load_gui_settings()
        state["unchecked_drills"] = sorted(e[0] for e in entries if not e[2])
        state["custom_drills"] = sorted(e[0] for e in entries if e[3])
        try:
            save_gui_settings(state)
        except OSError as e:
            QMessageBox.warning(self, "Settings", f"Cannot write {GUI_SETTINGS_PATH}:\n{e}")


class Spinner(QWidget):
    def __init__(self, size: int = 24, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.angle = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._rotate)
        self.hide()

    def start(self):
        self.angle = 0
        self.show()
        self.timer.start(16)

    def stop(self):
        self.timer.stop()
        self.hide()

    def _rotate(self):
        self.angle = (self.angle + 6) % 360
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen_width = max(2, self.width() // 8)
        rect = QRectF(self.rect()).adjusted(
            pen_width / 2, pen_width / 2, -pen_width / 2, -pen_width / 2
        )

        color = self.palette().highlight().color()
        track = QColor(color)
        track.setAlpha(50)
        painter.setPen(QPen(track, pen_width))
        painter.drawEllipse(rect)

        pen = QPen(color, pen_width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        # Qt angles are in 1/16 degree, counter-clockwise; negate for clockwise spin
        painter.drawArc(rect, -self.angle * 16, 90 * 16)


class ProcessWorker(QObject):
    finished = pyqtSignal()
    failed = pyqtSignal(str)
    succeeded = pyqtSignal(object)  # pcbcam.JobResult

    def __init__(self, library, front, back, outline, drill, drills_available):
        super().__init__()
        self.library = library
        self.inputs = dict(front=front or None, back=back or None, outline=outline or None, drill=drill or None)
        self.drills_available = drills_available

    def run(self):
        try:
            result = generate_job(OUTPUT_DIR, library=self.library,
                                  drills_available=self.drills_available, **self.inputs)
            self.succeeded.emit(result)
        except (Pcb2GcodeError, PcbCamError, ToolLibraryError) as e:
            # expected errors (pcb2gcode failure, back side refused, invalid tool library, ...)
            self.failed.emit(str(e))
        except Exception as e:
            logging.exception("Processing failed")
            self.failed.emit(f"{type(e).__name__}: {e}")
        finally:
            self.finished.emit()


def _file_stamp(path):
    """Identity of a file version (mtime_ns, size), None if missing."""
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


class SvgRenderSignals(QObject):
    # path, file stamp the render started from, viewer generation, image
    rendered = pyqtSignal(str, object, int, QImage)


class SvgRenderTask(QRunnable):
    def __init__(self, path: str, stamp, generation: int, signals: SvgRenderSignals):
        super().__init__()
        self.path = path
        self.stamp = stamp
        self.generation = generation
        self.signals = signals

    def run(self):
        # an exception escaping QRunnable.run aborts the app, so nothing may leave this method
        try:
            reader = QImageReader(self.path)
            size = reader.size()
            if size.isValid():
                reader.setScaledSize(
                    size.scaled(
                        QSize(SVG_RENDER_SIZE, SVG_RENDER_SIZE),
                        Qt.AspectRatioMode.KeepAspectRatio,
                    )
                )
            image = reader.read()
            # the file may have been replaced (new Process) while rendering: don't label the old
            # picture with the new file's stamp
            stamp = self.stamp if _file_stamp(self.path) == self.stamp else None
            self.signals.rendered.emit(self.path, stamp, self.generation, image)
        except RuntimeError:
            pass  # the viewer was destroyed (window closed) while rendering
        except Exception:
            logging.exception("Rendering %s failed", self.path)


class ZoomableView(QGraphicsView):
    def __init__(self, scene, parent=None):
        super().__init__(scene, parent)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setBackgroundBrush(QBrush(QColor(80, 80, 80)))

    def wheelEvent(self, event):
        factor = 1.25 ** (event.angleDelta().y() / 120)
        self.scale(factor, factor)

    def fit(self):
        rect = self.scene().itemsBoundingRect()
        if not rect.isEmpty():
            self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)


class SvgViewer(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.cache = {}  # path -> (file stamp, QPixmap)
        # bumped by clear(): renders started for an earlier Process are ignored
        self.generation = 0
        # True once a Process of this session succeeded; outputs of earlier sessions are never shown
        self.has_results = False
        self.last_export = None
        # G-code of the last successful Process in this session; None = nothing to export
        # (a stale merged.nc of an earlier/failed run must never be exported)
        self.gcode_path = None
        self.pending = set()  # (path, stamp) being rendered
        self.signals = SvgRenderSignals()
        self.signals.rendered.connect(self._on_rendered)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)

        toolbar = QHBoxLayout()
        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.refresh)
        fit_btn = QPushButton("Fit")
        fit_btn.clicked.connect(lambda: self.view.fit())
        self.spinner = Spinner(18)
        self.status_label = QLabel()
        toolbar.addWidget(refresh_btn)
        toolbar.addWidget(fit_btn)
        toolbar.addWidget(self.spinner)
        toolbar.addWidget(self.status_label)
        toolbar.addStretch()
        self.export_btn = QPushButton("Export G-code...")
        self.export_btn.clicked.connect(self.export_gcode)
        self.export_btn.setEnabled(False)
        self.export_btn.setToolTip("Run Process first")
        toolbar.addWidget(self.export_btn)
        layout.addLayout(toolbar)

        self.file_list = QListWidget()
        self.file_list.currentTextChanged.connect(self._show)

        self.scene = QGraphicsScene(self)
        self.pixmap_item = QGraphicsPixmapItem()
        self.pixmap_item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.scene.addItem(self.pixmap_item)
        self.view = ZoomableView(self.scene)

        splitter = QSplitter()
        splitter.addWidget(self.file_list)
        splitter.addWidget(self.view)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([200, 500])
        layout.addWidget(splitter)

    def set_gcode(self, path):
        """Allow exporting exactly this G-code file (result of a successful Process), None = disable."""
        self.gcode_path = Path(path) if path else None
        self.export_btn.setEnabled(self.gcode_path is not None)
        self.export_btn.setToolTip("" if self.gcode_path else "Run Process first")

    def clear(self):
        """Forget the previous results (called when a new Process starts)."""
        self.set_gcode(None)
        self.file_list.blockSignals(True)
        self.file_list.clear()
        self.file_list.blockSignals(False)
        self.pixmap_item.setPixmap(QPixmap())
        self.spinner.stop()
        self.status_label.clear()
        self.has_results = False
        self.generation += 1
        self.pending.clear()
        self.cache.clear()

    def show_results(self, gcode_path):
        """Show the outputs of a successful Process."""
        self.has_results = True
        self.refresh()
        self.set_gcode(gcode_path if gcode_path and Path(gcode_path).exists() else None)

    def export_gcode(self):
        source = self.gcode_path
        if source is None or not source.exists():
            self.set_gcode(None)
            QMessageBox.warning(self, "Export G-code", "No G-code to export, run Process first.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export G-code", self.last_export or source.name,
            "G-code (*.nc *.gcode *.ngc);;All Files (*)",
        )
        if not path:
            return
        try:
            shutil.copyfile(source, path)
        except OSError as e:
            QMessageBox.critical(self, "Export G-code", f"Cannot save {path}:\n{e}")
            return
        self.last_export = path
        self.status_label.setText(f"Exported to {path}")

    def refresh(self):
        if not self.has_results:
            self.file_list.clear()
            self.pixmap_item.setPixmap(QPixmap())
            self.status_label.setText("No results in this session yet, run Process first.")
            return
        current = self.file_list.currentItem()
        current_name = current.text() if current else None
        names = sorted(p.name for p in OUTPUT_DIR.glob("*.svg"))

        self.file_list.blockSignals(True)
        self.file_list.clear()
        self.file_list.addItems(names)
        self.file_list.blockSignals(False)

        if not names:
            self.pixmap_item.setPixmap(QPixmap())
            self.status_label.setText(f"No SVG files in {OUTPUT_DIR}/")
            return
        row = names.index(current_name) if current_name in names else 0
        self.file_list.setCurrentRow(row)
        self._show(names[row])

    def _show(self, name: str):
        if not name:
            return
        path = str(OUTPUT_DIR / name)
        stamp = _file_stamp(path)
        if stamp is None:
            return

        cached = self.cache.get(path)
        if cached and cached[0] == stamp:
            self._display(cached[1])
            return

        self.pixmap_item.setPixmap(QPixmap())
        self.status_label.setText(f"Rendering {name}...")
        self.spinner.start()
        if (path, stamp) not in self.pending:
            self.pending.add((path, stamp))
            QThreadPool.globalInstance().start(SvgRenderTask(path, stamp, self.generation, self.signals))

    def _on_rendered(self, path: str, stamp, generation: int, image: QImage):
        if generation != self.generation:
            return  # render of a previous Process' file
        if stamp is None:
            # the file changed while rendering; render the current version again
            self.pending = {p for p in self.pending if p[0] != path}
            current = self.file_list.currentItem()
            if current and str(OUTPUT_DIR / current.text()) == path:
                self._show(current.text())
            return
        self.pending.discard((path, stamp))
        pixmap = QPixmap.fromImage(image)
        if _file_stamp(path) == stamp:
            self.cache[path] = (stamp, pixmap)

        current = self.file_list.currentItem()
        if current and str(OUTPUT_DIR / current.text()) == path and _file_stamp(path) == stamp:
            if image.isNull():
                self.spinner.stop()
                self.status_label.setText(f"Failed to render {current.text()}")
            else:
                self._display(pixmap)

    def _display(self, pixmap: QPixmap):
        self.spinner.stop()
        self.status_label.clear()
        self.pixmap_item.setPixmap(pixmap)
        self.scene.setSceneRect(self.pixmap_item.boundingRect())
        self.view.fit()


class ToolListTab(QWidget):
    """Tool number -> what to put in the spindle; Carvera only shows the number on tool change."""

    COLUMNS = ["Tool", "Name", "Type", "Diameter", "Used in"]

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)

        self.status_label = QLabel()
        layout.addWidget(self.status_label)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        font = self.table.font()
        font.setPointSizeF(font.pointSizeF() * 1.3)
        self.table.setFont(font)
        layout.addWidget(self.table)

    def clear(self, message: str = ""):
        self.table.setRowCount(0)
        self.status_label.setText(message)

    def set_note(self, note: str):
        """Extra line under the status (e.g. the tool library changed since this Process)."""
        text = self.status_label.text().split("\n")[0]
        self.status_label.setText(f"{text}\n{note}" if note else text)

    def refresh(self):
        self.table.setRowCount(0)
        try:
            tools = json.loads(TOOLS_JSON.read_text())
            if not isinstance(tools, list):
                raise ValueError("tools.json is not a list")
        except (OSError, ValueError):
            self.status_label.setText("No tool list yet, run Process first.")
            return
        self.status_label.setText(
            f"{len(tools)} tool(s). When Carvera asks for a tool number, insert the tool listed here."
        )
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            row = self.table.rowCount()
            self.table.insertRow(row)
            number = QTableWidgetItem(f"T{tool.get('number', '?')}")
            bold = number.font()
            bold.setBold(True)
            number.setFont(bold)
            diameter = tool.get("diameter")
            try:
                diameter_text = f"{format_diameter(float(diameter))} mm"
            except (TypeError, ValueError):
                diameter_text = str(diameter or "")
            operations = tool.get("operations") or []
            values = [
                number,
                QTableWidgetItem(str(tool.get("name", ""))),
                QTableWidgetItem(str(tool.get("type", ""))),
                QTableWidgetItem(diameter_text),
                QTableWidgetItem(", ".join(map(str, operations))),
            ]
            for col, item in enumerate(values):
                self.table.setItem(row, col, item)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Carvera PCB Workflow")
        self.resize(900, 600)

        self.library = self._load_library()
        # library snapshot used by the last successful Process (to notice later edits, e.g. in the web hub)
        self.processed_library = None

        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)

        self.last_result = None  # pcbcam.JobResult of the last successful Process
        self._worker_thread = None  # QThread of the running Process
        self.worker = None
        self._close_when_done = False
        self._worker_library = None
        self.tabs.addTab(self._create_gerber_tab(), "Gerber Files")
        self.viewer = SvgViewer()
        self.tabs.addTab(self.viewer, "Results")
        self.tool_list = ToolListTab()
        self.tabs.addTab(self.tool_list, "Tool List")
        # outputs of an earlier session (output/*.svg, tools.json) are not shown as current results
        self.viewer.refresh()
        self.tool_list.clear("No tool list yet, run Process first.")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        app = QApplication.instance()
        if app is not None:
            # app.quit() with a running Process: wait for pcb2gcode instead of destroying a running QThread
            app.aboutToQuit.connect(self._wait_for_worker)

    def _load_library(self) -> ToolLibrary:
        try:
            return load_library()
        except Exception as e:  # OSError, ToolLibraryError, anything else: never crash on start
            logging.warning("Cannot load the tool library: %s", e)
            QMessageBox.warning(self, "Tool library", f"Cannot load the tool library, using defaults:\n{e}")
            return ToolLibrary.default()

    def _reload_library(self) -> bool:
        """Re-read tool_library.json (it may have been edited in the web hub). False = unusable."""
        try:
            self.library = load_library()
            return True
        except Exception as e:
            logging.warning("Cannot reload the tool library: %s", e)
            QMessageBox.critical(
                self, "Tool library",
                f"Cannot load the tool library, fix it (e.g. in the web hub) and try again:\n{e}")
            return False

    @staticmethod
    def _library_snapshot(library):
        try:
            return library.to_dict()
        except Exception:
            return None

    def _on_tab_changed(self, index):
        if self.tabs.widget(index) is not self.tool_list or self.processing:
            return
        try:
            current = self._library_snapshot(load_library())
        except Exception as e:
            self.tool_list.set_note(f"Cannot read the tool library: {e}")
            return
        if self.processed_library is not None and current != self.processed_library:
            self.tool_list.set_note("The tool library changed since this Process, run Process again.")
        else:
            self.tool_list.set_note("")

    @property
    def processing(self) -> bool:
        return self._worker_thread is not None

    def _create_gerber_tab(self) -> QWidget:
        tab = QWidget()
        outer_layout = QVBoxLayout(tab)
        outer_layout.setContentsMargins(16, 16, 16, 16)
        outer_layout.setSpacing(12)

        form_layout = QFormLayout()
        form_layout.setSpacing(12)

        gerber_filter = "Gerber Files (*.gbr *.gtl *.gbl *.gbs *.gts *.gbo *.gto *.gm1 *.gm2);;All Files (*)"
        drill_filter = "Drill Files (*.drl *.xln *.exc);;All Files (*)"

        self.front_copper = FilePickerRow("Front Copper", gerber_filter)
        self.bottom_copper = FilePickerRow("Bottom Copper", gerber_filter)
        self.outline = FilePickerRow("Outline", gerber_filter)
        self.drill = FilePickerRow("Drill", drill_filter)

        form_layout.addRow("Front Copper:", self.front_copper)
        form_layout.addRow("Bottom Copper:", self.bottom_copper)
        # double-sided boards are not supported yet
        self.bottom_copper.setEnabled(False)
        self.bottom_copper.setToolTip("Double-sided boards are not supported yet")
        form_layout.labelForField(self.bottom_copper).setEnabled(False)
        form_layout.addRow("Outline:", self.outline)
        form_layout.addRow("Drill:", self.drill)

        outer_layout.addLayout(form_layout)

        self.drill_list = DrillListWidget()
        self.drill.path_changed.connect(self.drill_list.load_drill_file)
        outer_layout.addWidget(self.drill_list, 1)

        process_row = QHBoxLayout()
        self.spinner = Spinner()
        self.status_label = QLabel()
        process_row.addWidget(self.spinner)
        process_row.addWidget(self.status_label)
        process_row.addStretch()

        self.process_btn = QPushButton("Process")
        self.process_btn.clicked.connect(self.on_process)
        process_row.addWidget(self.process_btn)
        outer_layout.addLayout(process_row)

        return tab

    def on_process(self):
        if self.processing:
            return
        drills = self.drill_list.selected_diameters()
        if drills is not None and not drills and self.drill.get_path():
            QMessageBox.warning(
                self, "Available drills",
                "No drill is checked in Available Drills.\n\n"
                "Check the drills you have (holes are rounded to the nearest checked drill).")
            self.status_label.setText("No drill selected")
            return
        if not drills:
            drills = None  # no drill file / no list: use the file's hole sizes as they are
        if not self._reload_library():
            self.status_label.setText("Tool library error")
            return

        self.process_btn.setEnabled(False)
        self.status_label.setText("Processing...")
        self.status_label.setToolTip("")
        self.spinner.start()
        # drop the previous board's results so they cannot be exported/used after a failed run
        self.last_result = None
        self.processed_library = None
        self.viewer.clear()
        self.tool_list.clear("Processing...")

        thread = QThread(self)
        self.worker = ProcessWorker(
            self.library,
            self.front_copper.get_path(),
            self.bottom_copper.get_path(),
            self.outline.get_path(),
            self.drill.get_path(),
            drills)
        self.worker.moveToThread(thread)
        thread.started.connect(self.worker.run)
        self.worker.failed.connect(self.on_process_failed)
        self.worker.succeeded.connect(self.on_process_succeeded)
        self.worker.finished.connect(self.on_process_finished)
        self.worker.finished.connect(thread.quit)
        self._worker_thread = thread
        self._worker_library = self._library_snapshot(self.library)
        thread.start()

    def _wait_for_worker(self):
        """Block until the running Process (pcb2gcode) ends; the QThread must not be destroyed while running."""
        thread = self._worker_thread
        if thread is None:
            return
        thread.quit()  # leaves the event loop once ProcessWorker.run returns
        thread.wait()

    def on_process_finished(self):
        self._wait_for_worker()
        thread, self._worker_thread = self._worker_thread, None
        if thread is not None:
            thread.deleteLater()
        if self.worker is not None:
            self.worker.deleteLater()
            self.worker = None
        self.spinner.stop()
        self.process_btn.setEnabled(True)
        result = self.last_result
        if result is not None:
            self.processed_library = self._worker_library
            self.viewer.show_results(result.gcode_path)
            self.tool_list.refresh()
            self.tabs.setCurrentWidget(self.viewer)
        else:
            self.tool_list.clear("Processing failed, no tool list.")
        if self._close_when_done:
            self._close_when_done = False
            QTimer.singleShot(0, self.close)

    def closeEvent(self, event):
        if not self.processing:
            event.accept()
            return
        # closing now would destroy the running QThread (abort) or orphan pcb2gcode
        answer = QMessageBox.question(
            self, "Processing in progress",
            "pcb2gcode is still running.\n\nClose the window as soon as processing finishes?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        if answer == QMessageBox.StandardButton.Yes and self.processing:
            self._close_when_done = True
            self.status_label.setText("Processing... (the window closes when done)")
        event.ignore()
        if not self.processing:  # finished while the question was open
            QTimer.singleShot(0, self.close)

    def on_process_succeeded(self, result):
        self.last_result = result
        messages = getattr(result, "messages", None) or [{"level": "warning", "message": w} for w in result.warnings]
        labels = {"error": "CHYBA", "warning": "Varování", "info": "Info"}
        self.status_label.setToolTip("\n".join(f"{labels.get(m['level'], m['level'])}: {m['message']}"
                                                for m in messages))
        n_warn = sum(1 for m in messages if m["level"] != "info")
        n_info = len(messages) - n_warn
        if messages:
            self.status_label.setText(f"Done, {n_warn} warning(s), {n_info} info (hover)")
        else:
            self.status_label.setText("Done")

    def on_process_failed(self, message: str):
        self.status_label.setText("Failed")
        if self._close_when_done:
            logging.error("Processing failed: %s", message)
            return  # the user is closing the window; don't block on a dialog
        QMessageBox.critical(self, "Processing failed", message)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    app = QApplication(sys.argv)
    install_excepthook()
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
