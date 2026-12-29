"""Points, lines and polygons picked on the map for a dialog, which is put away at the corner meanwhile. Not in the C++
app."""

from qgis.core import QgsCoordinateTransform, QgsCsException, QgsPointXY, QgsProject, QgsRectangle, QgsWkbTypes
from qgis.gui import QgsMapTool, QgsMapToolEmitPoint, QgsRubberBand
from qgis.PyQt.QtCore import QObject, Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor

from vgeoint.app.coordinates import VIETNAM, geographic
from vgeoint.app.dialogs._feedback import notify_info
from vgeoint.app.modern.start_screen import StartScreen
from vgeoint.common.minimize import minimize, restore

POINT, LINE, POLYGON = "point", "line", "polygon"
FEWEST = {POINT: 1, LINE: 2, POLYGON: 3}


class PickTool(QgsMapTool):
    """One click (a point), or clicks ended by a right click (a line, a polygon). Escape gives up."""

    picked = pyqtSignal(list)  # [QgsPointXY] in the CRS of the map
    canceled = pyqtSignal()

    def __init__(self, canvas, kind: str):
        super().__init__(canvas)
        self.kind = kind
        self.points = []
        self.finished = False
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.band = QgsRubberBand(canvas, QgsWkbTypes.GeometryType.PolygonGeometry if kind == POLYGON else
                                  QgsWkbTypes.GeometryType.LineGeometry)
        self.band.setColor(QColor("#e34948"))
        if kind == POLYGON:
            self.band.setFillColor(QColor(227, 73, 72, 50))
        self.band.setWidth(2)

    def canvasMoveEvent(self, event):
        if self.points:
            self.band.movePoint(event.mapPoint())

    def canvasReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self.points and self.points[-1] == event.mapPoint():
                return  # the second click of a double click
            self.points.append(event.mapPoint())
            if self.kind == POINT:
                self._finish()
                return
            self.band.addPoint(event.mapPoint())
            if len(self.points) == 1:
                self.band.addPoint(event.mapPoint())  # the end that follows the mouse
        elif event.button() == Qt.MouseButton.RightButton and self.kind != POINT \
                and len(self.points) >= FEWEST[self.kind]:
            self._finish()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.cancel()

    def _finish(self):
        self.finished = True
        self.remove_band()
        self.picked.emit(self.points)

    def cancel(self):
        if not self.finished:
            self.finished = True
            self.remove_band()
            self.canceled.emit()

    def remove_band(self):
        if self.band is not None:
            self.canvas().scene().removeItem(self.band)
            self.band = None

    def deactivate(self):
        super().deactivate()
        self.cancel()  # another tool was chosen


class MapPicker(QObject):
    """Lets a dialog ask for something on the map, and gives back the tool that was in use."""

    def __init__(self, dialog, canvas):
        super().__init__(dialog)
        self.dialog, self.canvas = dialog, canvas
        self._tool: PickTool | None = None
        self._previous = None

    def start(self, kind: str, hint: str, then):
        """`then`: called with the points; it is up to it to bring the dialog back (`restore`)."""
        self.stop()
        self._previous = self.canvas.mapTool()
        self._tool = PickTool(self.canvas, kind)
        self._tool.picked.connect(lambda points: self._picked(points, then))
        self._tool.canceled.connect(self._canceled)
        minimize(self.dialog)
        for screen in self.canvas.window().findChildren(StartScreen):
            screen.hide()  # shown over an empty map; it comes back by itself
        self.canvas.setMapTool(self._tool)
        self.canvas.setFocus()
        notify_info(self.dialog.windowTitle(), hint)

    def _picked(self, points: list, then):
        self.stop()
        then(points)

    def _canceled(self):
        self.stop()
        restore(self.dialog)

    def stop(self):
        tool, self._tool = self._tool, None
        if tool is None:
            return
        tool.finished = True  # not a cancellation
        tool.remove_band()
        if self.canvas.mapTool() is tool:
            if self._previous is not None:
                self.canvas.setMapTool(self._previous)
            else:
                self.canvas.unsetMapTool(tool)
        tool.deleteLater()


class MapClicks(QObject):
    """One click after another on the map, for a dialog that stays open beside it. It can be started again and again; it
    ends when another tool is chosen, or with stop()."""

    pointed = pyqtSignal(float, float, QgsPointXY)  # longitude, latitude (WGS 84), and the point in the CRS of the map
    failed = pyqtSignal(str)  # why there is no position
    changed = pyqtSignal(bool)  # clicks are waited for, or no longer

    def __init__(self, parent, canvas):
        super().__init__(parent)
        self.canvas = canvas
        self.previous = None
        self.tool = QgsMapToolEmitPoint(canvas)
        self.tool.setCursor(Qt.CursorShape.CrossCursor)
        self.tool.canvasClicked.connect(self._clicked)
        canvas.mapToolSet.connect(self._tool_set)

    def active(self) -> bool:
        return self.tool is not None and self.canvas.mapTool() is self.tool

    def start(self):
        self.hide_start_screen()
        view = self.canvas.mapSettings()
        if view.destinationCrs().isValid() and not view.hasValidSettings():
            # An empty map has no extent, and a click on it no position: Viet Nam is shown
            box = QgsCoordinateTransform(geographic(), view.destinationCrs(), QgsProject.instance()).transformBoundingBox(
                QgsRectangle(*VIETNAM))
            self.canvas.setExtent(box)
            self.canvas.refresh()
        if not self.active():
            self.previous = self.canvas.mapTool()
            self.canvas.setMapTool(self.tool)

    def stop(self):
        if self.active():
            if self.previous is not None:
                self.canvas.setMapTool(self.previous)
            else:
                self.canvas.unsetMapTool(self.tool)
                self.changed.emit(False)

    def close(self):
        """For good: the dialog closes."""
        if self.tool is not None:
            self.stop()
            self.canvas.mapToolSet.disconnect(self._tool_set)
            self.tool.deleteLater()
            self.tool = None

    def hide_start_screen(self):
        for screen in self.canvas.window().findChildren(StartScreen):
            screen.hide()  # shown over an empty map; it comes back by itself

    def _tool_set(self, tool, *_):
        self.changed.emit(tool is self.tool)

    def _clicked(self, point: QgsPointXY, *_):
        crs = self.canvas.mapSettings().destinationCrs()
        if not crs.isValid():
            self.failed.emit("Bản đồ không có hệ tọa độ nên không đọc được vị trí. Hãy mở ảnh có tọa độ.")
            return
        try:
            p = QgsCoordinateTransform(crs, geographic(), QgsProject.instance()).transform(point)
        except QgsCsException:
            p = QgsPointXY(999, 999)
        if not (-180 <= p.x() <= 180 and -90 <= p.y() <= 90):
            self.failed.emit("Điểm này không có tọa độ địa lý.")
            return
        self.pointed.emit(p.x(), p.y(), point)
