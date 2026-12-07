"""Keeps the "Tổng quan" (overview) canvas in step with the layer tree.

QgsLayerTreeMapCanvasBridge only shows layers whose tree node has the "overview" custom property, which the
app set only for files opened with "Thêm raster/vector": results of the processing dialogs, new drawing layers
etc. never appeared. It also kept layers that were switched off. Here:

* every raster/vector layer added to the layer tree gets "overview" = 1 unless the node already says
  otherwise (a project saved with "Xem tổng quan" unticked keeps 0);
* the overview draws only the layers that are visible on the map, in map order, without online basemaps.

ViewMarker: QGIS's red frame (QgsPanningWidget) has the size of the map view, so zoomed in on a large
image it shrinks below one pixel and disappears. The marker draws the frame with a white halo (visible on
dark images, white clouds and red details alike) and, when the frame would be smaller than
MIN_FRAME_PX, a fixed-size square with a cross at the centre of the view instead.
"""

from qgis.core import QgsLayerTree, QgsMapLayer, QgsProject
from qgis.PyQt.QtCore import QEvent, QObject, QPointF, QRectF, Qt
from qgis.PyQt.QtGui import QColor, QPainter, QPen
from qgis.PyQt.QtWidgets import QWidget

OVERVIEW = "overview"


def wants_overview(node) -> bool:
    value = node.customProperty(OVERVIEW, 0)
    try:
        return int(value) != 0
    except (TypeError, ValueError):
        return str(value).lower() == "true"


def is_basemap(layer: QgsMapLayer) -> bool:
    return bool(layer.customProperty("vgeoint/basemap"))


class OverviewSync(QObject):
    def __init__(self, project: QgsProject, bridge, map_canvas, overview_canvas, parent=None):
        super().__init__(parent)
        self.project = project
        self.map_canvas = map_canvas
        self.overview_canvas = overview_canvas
        root = project.layerTreeRoot()
        root.addedChildren.connect(self._added)
        root.customPropertyChanged.connect(self._property_changed)
        bridge.canvasLayersChanged.connect(self.update)
        map_canvas.layersChanged.connect(self.update)
        map_canvas.destinationCrsChanged.connect(self.refresh_extent)

    def _added(self, parent, first: int, last: int):
        for i in range(first, last + 1):
            child = parent.children()[i]
            nodes = child.findLayers() if QgsLayerTree.isGroup(child) else [child]
            for node in nodes:
                if node.customProperty(OVERVIEW) is None:
                    node.setCustomProperty(OVERVIEW, 1)

    def _property_changed(self, node, key: str):
        if key == OVERVIEW:
            self.update()

    def layers(self) -> list[QgsMapLayer]:
        root = self.project.layerTreeRoot()
        result = []
        for layer in self.map_canvas.layers():  # visible layers, in drawing order
            node = root.findLayer(layer.id())
            if node is not None and wants_overview(node) and not is_basemap(layer):
                result.append(layer)
        return result

    def update(self, *_):
        layers = self.layers()
        if [lyr.id() for lyr in self.overview_canvas.layers()] != [lyr.id() for lyr in layers]:
            self.overview_canvas.setLayers(layers)
            self.refresh_extent()

    def refresh_extent(self, *_):
        """Recompute the overview's full extent and redraw the view frame.

        QgsMapOverviewCanvas takes the new CRS when the map's CRS changes (the first layer added sets it) but
        keeps its full extent in the old CRS: the view frame then lands at ~2^31 px and stays frozen in the
        top-left corner whatever the zoom."""
        self.overview_canvas.updateFullExtent()
        self.overview_canvas.refresh()
        self.overview_canvas.drawExtentRect()


MIN_FRAME_PX = 10  # below this (width or height) the view is shown as a fixed-size marker
MARKER_PX = 14
FRAME_INSET = 2  # QgsPanningWidget is 1-2 px larger than the frame it draws
RED = QColor(220, 0, 0)
HALO = QColor(255, 255, 255)


def view_rect(panning: QWidget) -> QRectF:
    """The map view in overview pixels, from the geometry of QGIS's panning widget."""
    g = QRectF(panning.geometry())
    return g.adjusted(FRAME_INSET, FRAME_INSET, -FRAME_INSET, -FRAME_INSET) if g.width() > 2 * FRAME_INSET else         QRectF(g.center(), g.center())


def marker_shape(rect: QRectF) -> tuple[str, QRectF]:
    """("frame", rect) or ("marker", fixed-size square centred on the view)."""
    if rect.width() >= MIN_FRAME_PX and rect.height() >= MIN_FRAME_PX:
        return "frame", rect
    c = rect.center()
    half = MARKER_PX / 2
    return "marker", QRectF(c.x() - half, c.y() - half, MARKER_PX, MARKER_PX)


class ViewMarker(QWidget):
    """Transparent layer over the overview canvas drawing where the map view is."""

    def __init__(self, overview_canvas):
        super().__init__(overview_canvas)
        self.overview_canvas = overview_canvas
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)  # the overview keeps click/drag panning
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self._panning = None
        overview_canvas.installEventFilter(self)
        self._follow_panning()
        self.setGeometry(overview_canvas.rect())
        self.raise_()
        self.show()

    def panning_widget(self):
        if self._panning is None:
            self._follow_panning()
        return self._panning

    def _follow_panning(self):
        for child in self.overview_canvas.findChildren(QWidget):
            if child.metaObject().className() == "QgsPanningWidget":
                self._panning = child
                child.installEventFilter(self)
                return

    def eventFilter(self, obj, event):
        kind = event.type()
        if obj is self.overview_canvas and kind == QEvent.Type.Resize:
            self.setGeometry(self.overview_canvas.rect())
        if kind in (QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Hide):
            if obj is self._panning:
                self.raise_()
            self.update()
        return False

    def shape(self):
        """("frame" | "marker", rect) currently drawn, or None when the view frame is hidden."""
        panning = self.panning_widget()
        if panning is None or not panning.isVisible():
            return None
        return marker_shape(view_rect(panning))

    def paintEvent(self, _event):
        shape = self.shape()
        if shape is None:
            return
        kind, rect = shape
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        lines = []
        if kind == "marker":
            c, arm = rect.center(), MARKER_PX
            lines = [(QPointF(c.x() - arm, c.y()), QPointF(rect.left(), c.y())),
                     (QPointF(rect.right(), c.y()), QPointF(c.x() + arm, c.y())),
                     (QPointF(c.x(), c.y() - arm), QPointF(c.x(), rect.top())),
                     (QPointF(c.x(), rect.bottom()), QPointF(c.x(), c.y() + arm))]
        for color, width in ((HALO, 4.0), (RED, 2.0)):
            painter.setPen(QPen(color, width))
            painter.drawRect(rect)
            for a, b in lines:
                painter.drawLine(a, b)
        painter.end()
