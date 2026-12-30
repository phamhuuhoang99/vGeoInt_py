"""So sánh ảnh trước/sau: two images of the map on the two sides of a line that is dragged. Not in the C++ app.

Everything is on the map itself: the line, the names of the two images, and a bar with the choices. The two sides are
drawn over the map, so the layers, their order and their ticks are left as they are; the map is moved and zoomed as usual.
"""

import re
from datetime import datetime
from pathlib import Path

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsMapLayer,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.gui import QgsMapCanvasItem
from qgis.PyQt.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QImage, QPainter, QPen
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QWidget,
)

from vgeoint.app import intel_report as rep
from vgeoint.app import report_sections
from vgeoint.app.dialogs._feedback import notify_failure, notify_info, notify_success

TITLE = "So sánh ảnh trước/sau"
WAIT = 80  # ms after the last movement of the map
HANDLE = 26  # width of what can be grabbed
MARGIN = 12
WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
FIGURE_WIDTH, GAP = 1000, 24  # pixels of each half of the picture


# ------------------------------------------------------------------- images
def images() -> list[QgsRasterLayer]:
    """In the order of the layer panel, without the results of the terrain tools."""
    return [lyr for lyr in (n.layer() for n in QgsProject.instance().layerTreeRoot().findLayers())
            if isinstance(lyr, QgsRasterLayer) and lyr.isValid() and not report_sections.of_a_tool(lyr)]


def is_online(layer) -> bool:
    """A basemap: may be looked at, not saved nor printed."""
    return layer.providerType() == "wms"


def taken(layer) -> datetime | None:
    """When the image was taken, as its name says ("Sentinel-2 19/11/2023 10:30"), or that of its file."""
    found = re.search(r"(\d\d/\d\d/20\d\d)(?: (\d\d:\d\d))?", layer.name())
    text = found[0] if found else rep.image_date(Path(layer.source().split("|")[0]).name)
    try:
        return datetime.strptime(text, "%d/%m/%Y %H:%M" if ":" in text else "%d/%m/%Y")
    except ValueError:
        return None


def extent_in(layer, crs) -> QgsRectangle:
    try:
        return QgsCoordinateTransform(layer.crs(), crs, QgsProject.instance()).transformBoundingBox(layer.extent())
    except QgsCsException:
        return QgsRectangle()


def choose(layers: list, crs) -> tuple | None:
    """(before, after): the image that is seen on the map (the top one), and the oldest other image of the same place."""
    if len(layers) < 2:
        return None
    root = QgsProject.instance().layerTreeRoot()

    def visible(layer):
        node = root.findLayer(layer.id())
        return node is not None and node.isVisible()

    real = [lyr for lyr in layers if not is_online(lyr)]
    first = next((lyr for lyr in real if visible(lyr)), (real or layers)[0])
    others = [lyr for lyr in layers if lyr is not first and
              (is_online(lyr) or extent_in(lyr, crs).intersects(extent_in(first, crs)))]
    if not others:
        return None
    dated = [lyr for lyr in others if taken(lyr) is not None]
    if taken(first) is None or not dated:
        other = next((lyr for lyr in others if not is_online(lyr)), others[0])
        return other, first
    oldest = min(dated, key=taken)
    return (oldest, first) if taken(oldest) <= taken(first) else (first, oldest)


def render(layers: list, settings: QgsMapSettings) -> QgsMapRendererParallelJob:
    """A job, not started, with the settings of the map but these layers."""
    ms = QgsMapSettings(settings)
    ms.setLayers(layers)
    return QgsMapRendererParallelJob(ms)


# ------------------------------------------------------------------ on the map
class _Sides(QgsMapCanvasItem):
    """The two pictures. They keep their place while the map is moved, until the new ones are drawn."""

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas = canvas
        self.pictures: list[QImage | None] = [None, None]
        self.extent = QgsRectangle()
        self.split = 0.0  # pixels from the left of the map
        self.setZValue(50)  # over the layers, under the rubber bands of the tools

    def show_pictures(self, pictures: list, extent: QgsRectangle):
        self.pictures, self.extent = pictures, extent
        self.updatePosition()
        self.update()

    def updatePosition(self):
        if not self.extent.isEmpty():
            self.setRect(self.extent)

    def paint(self, painter, option=None, widget=None):
        area = self.boundingRect()
        middle = self.split - self.pos().x()
        for picture, left, right in ((self.pictures[0], area.left(), min(middle, area.right())),
                                     (self.pictures[1], max(middle, area.left()), area.right())):
            if picture is not None and right > left:
                painter.save()
                painter.setClipRect(QRectF(left, area.top(), right - left, area.height()))
                painter.drawImage(area, picture)
                painter.restore()


class _Handle(QWidget):
    """The line. Only a narrow strip takes the mouse: beside it the tools of the map work as usual."""

    def __init__(self, view: "CompareView"):
        super().__init__(view.canvas)
        self.view = view
        self.setFixedWidth(HANDLE)
        self.setCursor(Qt.CursorShape.SplitHCursor)
        self.setToolTip("Kéo sang trái, phải để so sánh hai ảnh")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        x, y = self.width() / 2, self.height() / 2
        p.setPen(QPen(QColor(0, 0, 0, 110), 4))
        p.drawLine(QPointF(x, 0), QPointF(x, self.height()))
        p.setPen(QPen(QColor("white"), 2))
        p.drawLine(QPointF(x, 0), QPointF(x, self.height()))
        p.setPen(QPen(QColor(0, 0, 0, 110), 1))
        p.setBrush(QColor("white"))
        p.drawEllipse(QPointF(x, y), 12, 12)
        p.setPen(QPen(QColor("#2563eb"), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        for side in (-1, 1):
            p.drawPolyline([QPointF(x + side * 4, y - 4), QPointF(x + side * 8, y), QPointF(x + side * 4, y + 4)])

    def mousePressEvent(self, event):
        event.accept()  # not for the tool of the map

    def mouseReleaseEvent(self, event):
        event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.view.move_line(self.mapTo(self.view.canvas, event.position().toPoint()).x())


class _Bar(QFrame):
    def __init__(self, view: "CompareView"):
        super().__init__(view.canvas)
        self.setObjectName("vgCompareBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("#vgCompareBar { background: palette(window); border: 1px solid palette(mid); border-radius: 6px; }")
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.before_combo, self.after_combo = QComboBox(self), QComboBox(self)
        for combo in (self.before_combo, self.after_combo):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(20)
            combo.currentIndexChanged.connect(view._images_chosen)
        self.results_check = QCheckBox("Vẽ kết quả", self)
        self.results_check.setToolTip("Vẽ các lớp kết quả đang hiện trên bản đồ (vùng, điểm phát hiện) lên cả hai ảnh")
        self.results_check.setChecked(True)
        self.results_check.toggled.connect(view.redraw)
        self.save_btn = QPushButton("Lưu hình đôi...", self)
        self.save_btn.setToolTip("Hai ảnh đặt cạnh nhau, đúng phần bản đồ đang xem")
        self.save_btn.clicked.connect(view.save_clicked)
        self.report_btn = QPushButton("Vào báo cáo tin...", self)
        self.report_btn.setToolTip("Lập báo cáo tin có hình đôi của phần bản đồ đang xem")
        self.report_btn.clicked.connect(view.report_clicked)
        self.close_btn = QToolButton(self)
        self.close_btn.setText("✕")
        self.close_btn.setAutoRaise(True)
        self.close_btn.setToolTip("Thôi so sánh")
        self.close_btn.setAccessibleName("Thôi so sánh")
        self.close_btn.clicked.connect(view.close_clicked)
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 6, 6)
        for widget in (QLabel("Trước:", self), self.before_combo, QLabel("Sau:", self), self.after_combo,
                       self.results_check, self.save_btn, self.report_btn, self.close_btn):
            row.addWidget(widget)

    def mousePressEvent(self, event):
        event.accept()

    def mouseReleaseEvent(self, event):
        event.accept()

    def wheelEvent(self, event):
        event.accept()


class CompareView(QObject):
    """One per main window; `active` between start() and stop()."""

    def __init__(self, window):
        super().__init__(window)
        self.window_, self.canvas = window, window.map_canvas
        self.active = False
        self.share = 0.5  # of the width of the map, left of the line
        self._jobs: list[QgsMapRendererParallelJob] = []
        self._filling = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(WAIT)
        self._timer.timeout.connect(self._render)

    # -------------------------------------------------------------- start, stop
    def start(self, before=None, after=None) -> bool:
        """Without images: those that choose() finds."""
        if before is None or after is None:
            pair = choose(images(), self.canvas.mapSettings().destinationCrs())
            if pair is None:
                notify_info(TITLE, "Cần ít nhất hai ảnh cùng khu vực trên bản đồ. Hãy thêm ảnh, hoặc mở kết quả của một "
                                   "công cụ giám sát rồi bấm “So sánh”.")
                return False
            before, after = pair
        if not self.active:
            self.active = True
            self.sides = _Sides(self.canvas)
            self.handle = _Handle(self)
            self.names = [QLabel(self.canvas), QLabel(self.canvas)]
            for label in self.names:
                label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                label.setStyleSheet("background: rgba(20, 24, 32, 190); color: white; padding: 4px 8px; border-radius: 4px;"
                                    " font-weight: bold;")
            self.bar = _Bar(self)
            project = QgsProject.instance()
            self.canvas.extentsChanged.connect(self.redraw)
            self.canvas.layersChanged.connect(self.redraw)
            self.canvas.destinationCrsChanged.connect(self.redraw)
            project.layersAdded.connect(self._layers_changed)
            project.layersRemoved.connect(self._layers_changed)
            self.canvas.installEventFilter(self)
        self._fill(before, after)
        self._look_at_both()
        for widget in (*self.names, self.handle, self.bar):
            widget.show()
            widget.raise_()
        self._images_chosen()
        return True

    def stop(self):
        if not self.active:
            return
        self.active = False
        self._timer.stop()
        self._cancel()
        for signal in (self.canvas.extentsChanged, self.canvas.layersChanged, self.canvas.destinationCrsChanged):
            signal.disconnect(self.redraw)
        for signal in (QgsProject.instance().layersAdded, QgsProject.instance().layersRemoved):
            signal.disconnect(self._layers_changed)
        self.canvas.removeEventFilter(self)
        self.canvas.scene().removeItem(self.sides)
        for widget in (*self.names, self.handle, self.bar):
            widget.hide()
            widget.deleteLater()
        self.sides = self.handle = self.bar = None

    def close_clicked(self, *_):
        self.stop()

    def set_after(self, layer):
        """Another image of a monitoring tool is looked at: it takes the right side."""
        if self.active and layer.id() != self.bar.after_combo.currentData():
            before = self.pair()[0]
            self._fill(before if before is not None and before.id() != layer.id() else None, layer)
            self._images_chosen()

    # ------------------------------------------------------------------ choices
    def _fill(self, before, after):
        self._filling = True
        found = images()
        for combo, chosen in ((self.bar.before_combo, before), (self.bar.after_combo, after)):
            combo.clear()
            for layer in found:
                combo.addItem(layer.name(), layer.id())
                combo.setItemData(combo.count() - 1, layer.name(), Qt.ItemDataRole.ToolTipRole)
            row = combo.findData(chosen.id()) if chosen is not None else -1
            combo.setCurrentIndex(row)
        if self.bar.before_combo.currentIndex() < 0 and len(found) > 1:  # the image left out: any other
            row = next(i for i in range(len(found)) if i != self.bar.after_combo.currentIndex())
            self.bar.before_combo.setCurrentIndex(row)
        self._filling = False

    def _layers_changed(self, *_):
        QTimer.singleShot(0, self._refill)  # the layer tree follows the project a moment later

    def _refill(self):
        if not self.active:
            return
        before, after = self.pair()
        if len(images()) < 2 or after is None:
            self.stop()
            return
        self._fill(before, after)
        self._images_chosen()

    def pair(self) -> tuple:
        """The two layers; None for one that is gone."""
        project = QgsProject.instance()
        return tuple(project.mapLayer(c.currentData() or "") for c in (self.bar.before_combo, self.bar.after_combo))

    def _images_chosen(self, *_):
        if self._filling or not self.active:
            return
        pair = self.pair()
        for combo in (self.bar.before_combo, self.bar.after_combo):
            combo.setToolTip(combo.currentText())
        for label, layer, side in zip(self.names, pair, ("Trước", "Sau")):
            label.setText(f"{side}: {layer.name()}" if layer is not None else "")
            label.adjustSize()
        printable = all(layer is not None and not is_online(layer) for layer in pair)
        for button in (self.bar.save_btn, self.bar.report_btn):
            button.setEnabled(printable)
        self._place()
        self.redraw()

    def _look_at_both(self):
        """Go to the images when the map shows another place."""
        crs, seen = self.canvas.mapSettings().destinationCrs(), self.canvas.extent()
        common = None
        for layer in self.pair():
            if layer is not None and not is_online(layer):
                extent = extent_in(layer, crs)
                common = extent if common is None or not common.intersects(extent) else common.intersect(extent)
        if common is not None and not common.isEmpty() and not common.intersects(seen):
            self.canvas.setExtent(common)
            self.canvas.refresh()

    # -------------------------------------------------------------------- place
    def eventFilter(self, obj, event):
        if obj is self.canvas and event.type() == QEvent.Type.Resize and self.active:
            QTimer.singleShot(0, self._place)
            self.redraw()
        return False

    def move_line(self, x: int):
        self.share = min(max(x / max(1, self.canvas.width()), 0.0), 1.0)
        self._place()

    def _place(self):
        if not self.active:
            return
        width, height = self.canvas.width(), self.canvas.height()
        x = round(width * self.share)
        self.handle.setFixedHeight(height)
        self.handle.move(min(max(x - HANDLE // 2, 0), width - HANDLE), 0)
        # At the top: the results of the monitoring tools, made small, are in the corner at the bottom
        self.bar.adjustSize()
        wide = min(self.bar.sizeHint().width(), width - 2 * MARGIN)
        self.bar.resize(wide, self.bar.sizeHint().height())
        self.bar.move((width - wide) // 2, MARGIN)
        self.bar.raise_()
        top = self.bar.geometry().bottom() + 8
        self.names[0].move(MARGIN, top)
        self.names[1].move(width - self.names[1].width() - MARGIN, top)
        # A name does not lie over the image of the other side
        self.names[0].setVisible(x > MARGIN + self.names[0].width())
        self.names[1].setVisible(x < width - MARGIN - self.names[1].width())
        self.sides.split = x
        self.sides.update()

    # --------------------------------------------------------------------- draw
    def results(self) -> list[QgsVectorLayer]:
        """The vector layers that the map shows."""
        if not self.bar.results_check.isChecked():
            return []
        return [lyr for lyr in self.canvas.layers() if lyr.type() == QgsMapLayer.LayerType.VectorLayer]

    def redraw(self, *_):
        if self.active:
            self._timer.start()

    def _cancel(self):
        for job in self._jobs:
            job.finished.disconnect(self._drawn)
            job.cancelWithoutBlocking()
            job.finished.connect(job.deleteLater)
        self._jobs = []

    def _render(self):
        if not self.active:
            return
        self._cancel()
        settings = self.canvas.mapSettings()
        if not settings.hasValidSettings():
            return
        self._jobs = [render([*self.results(), *([layer] if layer is not None else [])], settings) for layer in self.pair()]
        for job in self._jobs:
            job.setParent(self)
            job.finished.connect(self._drawn)
        for job in list(self._jobs):
            job.start()

    def _drawn(self, *_):
        if self._jobs and not any(job.isActive() for job in self._jobs):
            jobs, self._jobs = self._jobs, []
            self.sides.show_pictures([job.renderedImage() for job in jobs], jobs[0].mapSettings().visibleExtent())
            for job in jobs:
                job.deleteLater()

    # ------------------------------------------------------------------- figure
    def figure(self) -> dict:
        """The pair as the figure of a report section: the part of the map that is seen now."""
        before, after = self.pair()
        crs = self.canvas.mapSettings().destinationCrs()
        box = QgsCoordinateTransform(crs, WGS84, QgsProject.instance()).transformBoundingBox(self.canvas.extent())
        return {"caption": f"Ảnh trước ({before.name()}) và ảnh sau ({after.name()})",
                "pair": [before.id(), after.id()], "names": [before.name(), after.name()],
                "layers": [lyr.id() for lyr in self.results()],
                "extent": [box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()]}

    def save_clicked(self, *_):
        dates = [f"{taken(lyr):%Y%m%d}" if taken(lyr) else "anh" for lyr in self.pair()]
        path, _ = QFileDialog.getSaveFileName(self.window_, "Lưu hình đôi", f"so_sanh_{dates[0]}_{dates[1]}.png",
                                              "Ảnh PNG (*.png);;Ảnh JPEG (*.jpg)")
        if not path:
            return
        if report_sections.pair_picture(self.figure()).save(path):
            notify_success(TITLE, "Đã lưu hình đôi", path)
        else:
            notify_failure(TITLE, f"Không ghi được file {path}")

    def report_clicked(self, *_):
        """The pair goes with the layer of the second image: it is offered to every report until that layer is removed."""
        from vgeoint.app.dialogs.intel_report import open_section_report

        before, after = self.pair()
        key = f"compare|{after.id()}"
        sources = " và ".join(dict.fromkeys(re.sub(r"\s*\d\d/\d\d/20\d\d.*", "", lyr.name()) for lyr in (before, after)))
        report_sections.attach(after, {
            "key": key, "name": f"So sánh ảnh: {before.name()} và {after.name()}", "heading": "So sánh ảnh trước và sau",
            "source": f"Ảnh vệ tinh {sources}",
            "paragraphs": [f"Hình đôi đặt cạnh nhau ảnh trước ({before.name()}) và ảnh sau ({after.name()}) của cùng một "
                           "khu vực, cùng tỉ lệ, để đối chiếu bằng mắt."],
            "figures": [self.figure()]})
        self.report_dialog = open_section_report(self.window_, self.canvas, [key], "compare")
