"""What the dialogs share in which points are clicked on the map and a script answers at once (Đường cơ động, Nhiều điểm
đứng chân): the place beside the map, the big button, the run, the layers. Not in the C++ app."""

import tempfile

from qgis.core import (
    QgsCoordinateTransform,
    QgsCsException,
    QgsFeature,
    QgsPalLayerSettings,
    QgsProject,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import QPoint, Qt, QTimer
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import QDialog, QLabel, QProgressBar, QPushButton, QWidget

from vgeoint.ai.runner import GUI_ENV, ScriptRunner
from vgeoint.app import coordinates as cd
from vgeoint.app.dialogs.google_earth_engine import explain_error
from vgeoint.app.dialogs.terrain import PICK_STYLE
from vgeoint.app.maptools.pick import MapClicks
from vgeoint.common import theme

RED = "#d03b3b"
OFFLINE_HINT = " Muốn dùng khi không có mạng, hãy tải trước khu vực này trong Ảnh vệ tinh > Bản đồ ngoại tuyến."
_kept: list[tempfile.TemporaryDirectory] = []  # what the map or a report still uses after a dialog; gone with the app


def temporary_folder(prefix: str) -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(prefix=prefix, ignore_cleanup_errors=True)


def keep_folder(folder: tempfile.TemporaryDirectory):
    _kept.append(folder)


class MapRunDialog(QDialog):
    TITLE = SCRIPT = LAYER_PROPERTY = ""
    GROUP = ""  # in the layer panel, for all the layers of the tool; "": none
    RESULT = ""  # the key of the script's result that holds the file for load()
    FAILED = "Không tính được. Hãy thử lại."
    COMPACT, WIDE = (470, 250), (760, 640)

    def __init__(self, parent=None, map_canvas=None):
        super().__init__(parent)
        self.map_canvas = map_canvas
        self.points: list[tuple[float, float]] = []  # (lon, lat)
        self.clicks: MapClicks | None = None
        self._runner: ScriptRunner | None = None
        self._result: dict = {}
        self._errors: list[str] = []
        self._stored: list[str] = []  # days of the offline maps that the last run used
        self._placed = False
        self._again = QTimer(self)  # a change of a setting: when they stop changing
        self._again.setSingleShot(True)
        self._again.setInterval(500)
        self._again.timeout.connect(self.compute)
        self.setWindowTitle(self.TITLE)

        self.pick_btn = QPushButton(self)
        self.pick_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.bind(self.pick_btn, PICK_STYLE.format("#2563EB", "#1D4ED8", "#d9d9d9", "#7a7a7a"),
                   PICK_STYLE.format("${accent}", "${accent_hover}", "${surface_alt}", "${text_disabled}"))
        self.message = QLabel(self)
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.progress_bar = QProgressBar(self)
        self.progress_bar.hide()
        self.details_btn = QPushButton("Chi tiết", self)
        self.details_btn.setCheckable(True)
        self.details_btn.toggled.connect(self._show_details)
        self.report_btn = QPushButton("Báo cáo...", self)
        self.report_btn.setToolTip("Lập báo cáo tin (Word, PDF) từ kết quả này")
        self.report_btn.clicked.connect(self._report_clicked)
        self.details = QWidget(self)
        self.details.hide()

    def _listen(self):
        if self.map_canvas is not None:
            self.clicks = MapClicks(self, self.map_canvas)
            self.clicks.pointed.connect(self._map_clicked)
            self.clicks.failed.connect(lambda text: self._say(text, wrong=True))
            self.clicks.changed.connect(self._update)

    # For the dialogs themselves
    def compute(self, *_):
        raise NotImplementedError

    def load(self, path: str):
        raise NotImplementedError

    def _map_clicked(self, lon: float, lat: float, *_):
        raise NotImplementedError

    def _update(self, *_):
        raise NotImplementedError

    def _shown_layer(self):
        """The layer that the map shows whole beside the dialog."""
        raise NotImplementedError

    def _report_clicked(self, *_):
        from vgeoint.app.dialogs.intel_report import open_section_report

        self.report_dialog = open_section_report(self.parentWidget(), self.map_canvas, [self.SCRIPT])

    def _step(self, step: str) -> str:
        return f"Đang {step}..."

    def showEvent(self, event):
        super().showEvent(event)
        if self._placed:
            return
        self._placed = True
        if self.map_canvas is not None and self.map_canvas.isVisible():  # beside the map, which is clicked meanwhile
            corner = self.map_canvas.mapToGlobal(QPoint(self.map_canvas.width(), 0))
            self.move(corner.x() - self.width() - 24, corner.y() + 48)
        if self.clicks is not None and not self.points:
            self.clicks.start()

    def _show_details(self, shown: bool, *_):
        self.details.setVisible(shown)
        self.details_btn.setText("Thu gọn" if shown else "Chi tiết")
        right = self.geometry().right()
        self.layout().activate()  # the smallest size allowed follows what is shown
        self.resize(*(self.WIDE if shown else self.COMPACT))
        area = self.screen().availableGeometry()  # it stays at the right, and whole on the screen
        self.move(max(area.left(), right - self.width()),
                  max(area.top(), min(self.y(), area.bottom() - self.frameGeometry().height())))
        layer = self._shown_layer()
        if layer is not None and self.map_canvas is not None:
            self._zoom(layer.extent())  # beside the dialog, which has another width now

    def _say(self, text: str, wrong: bool = False, strong: bool = False):
        self.message.setText(text)
        self.message.setStyleSheet(f"color: {RED}; font-weight: 600;" if wrong else "font-size: 11pt;" if strong else "")

    def _running(self) -> bool:
        return self._runner is not None and self._runner.is_running()

    def _start(self, args: list[str], text: str):
        self._result, self._errors, self._stored = {}, [], []
        runner = self._runner = ScriptRunner(self, env=GUI_ENV)
        runner.output_line.connect(self._on_output)
        runner.event_received.connect(self._on_event)
        runner.finished.connect(lambda code, crashed: self._on_finished(runner, code, crashed))
        self._say(text)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.show()
        runner.start_script(self.SCRIPT, args)
        self._update()

    def _stop(self):
        """The run that is no longer wanted; nothing is heard of it."""
        self._again.stop()
        runner, self._runner = self._runner, None
        if runner is not None:
            if runner.is_running():
                runner.kill()
            runner.deleteLater()
        self.progress_bar.hide()

    def _on_output(self, line: str):
        if "[ERROR]" in line:
            self._errors.append(line.split("[ERROR]", 1)[1].strip())
        elif "[OFFLINE]" in line:
            self._stored.append(line.rsplit("|", 1)[-1].strip())

    def _on_event(self, event: dict):
        if self.sender() is not self._runner and self.sender() is not None:
            return
        if event.get("type") == "progress":
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(round(event.get("value", 0)))
            self._say(self._step(str(event.get("message", "")).split(": ", 1)[-1]))
        elif event.get("type") == "result":
            self._result = event

    def _on_finished(self, runner, exit_code: int, crashed: bool):
        if runner is not self._runner:
            return  # stopped for another run
        self.progress_bar.hide()
        if crashed or exit_code != 0 or not self._result.get(self.RESULT):
            text = explain_error(self._errors[-1:] or [self.FAILED], "")
            lost = any(w in text for w in ("Không kết nối được Internet", "không trả lời"))
            self._say(text + (OFFLINE_HINT if lost and self.SCRIPT not in ("offline.py", "similar.py", "ground_change.py") else ""), wrong=True)
            self._update()
            return
        self.load(self._result[self.RESULT])
        if self._stored:
            day = "/".join(reversed(min(self._stored).split("-")))
            self.message.setText(f"{self.message.text()}<br><i>Dùng bản đồ ngoại tuyến, dữ liệu ngày {day}.</i>")

    # ----------------------------------------------------------------- layers
    def _remove_layers(self, *kinds):
        ids = [lyr.id() for lyr in QgsProject.instance().mapLayers().values()
               if lyr.customProperty(self.LAYER_PROPERTY) and (not kinds or lyr.customProperty(self.LAYER_PROPERTY) in kinds)]
        if ids:
            QgsProject.instance().removeMapLayers(ids)
            if self.map_canvas is not None:
                self.map_canvas.refresh()
        group = self._group() if self.GROUP else None
        if group is not None and not group.children():
            group.parent().removeChildNode(group)

    def _group(self, make: bool = False):
        root = QgsProject.instance().layerTreeRoot()
        group = next((g for g in root.findGroups(True) if g.customProperty(self.LAYER_PROPERTY)), None)
        if group is None and make:
            group = root.insertGroup(0, self.GROUP)
            group.setCustomProperty(self.LAYER_PROPERTY, "nhom")
        return group

    def _put(self, layer, kind: str):
        """On top of the other layers of the tool."""
        layer.setCustomProperty(self.LAYER_PROPERTY, kind)
        layer.setCustomProperty("skipMemoryLayersCheck", 1)
        QgsProject.instance().addMapLayer(layer, not self.GROUP)
        if self.GROUP:
            self._group(make=True).insertLayer(0, layer)

    @staticmethod
    def _features(layer, rows):
        features = []
        for attributes, geometry in rows:
            f = QgsFeature(layer.fields())
            f.setAttributes(attributes)
            f.setGeometry(geometry)
            features.append(f)
        layer.dataProvider().addFeatures(features)
        layer.updateExtents()

    @staticmethod
    def _label(layer, field: str):
        text = QgsPalLayerSettings()
        text.fieldName = field
        text.dist = 2
        look = QgsTextFormat()
        look.setFont(QFont("Segoe UI"))
        look.setSize(10)
        halo = QgsTextBufferSettings()
        halo.setEnabled(True)
        halo.setSize(1)
        look.setBuffer(halo)
        text.setFormat(look)
        layer.setLabeling(QgsVectorLayerSimpleLabeling(text))
        layer.setLabelsEnabled(True)

    def _zoom(self, box, room: float = 0.08):
        """`box` in WGS 84, in the part of the map that this dialog leaves free."""
        box.grow(max(box.width(), box.height()) * room + 0.0005)
        try:
            box = QgsCoordinateTransform(cd.geographic(), self.map_canvas.mapSettings().destinationCrs(),
                                         QgsProject.instance()).transformBoundingBox(box)
        except QgsCsException:
            return
        width = self.map_canvas.width()
        free = self.x() - self.map_canvas.mapToGlobal(QPoint(0, 0)).x() if self.isVisible() else width
        if width // 4 < free < width:
            # As wide as the free part shows; the rest of the map goes on at the right
            shown = max(box.width(), box.height() * free / max(1, self.map_canvas.height()))
            middle = box.center().x()
            box.setXMinimum(middle - shown / 2)
            box.setXMaximum(middle - shown / 2 + shown * width / free)
        self.map_canvas.setExtent(box)
        self.map_canvas.refresh()
