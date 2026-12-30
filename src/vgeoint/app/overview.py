"""Keeps the "Tổng quan" (overview) canvas in step with the layer tree.

QgsLayerTreeMapCanvasBridge only shows layers whose tree node has the "overview" custom property, which the
app set only for files opened with "Thêm raster/vector": results of the processing dialogs, new drawing layers
etc. never appeared. It also kept layers that were switched off. Here:

* every raster/vector layer added to the layer tree gets "overview" = 1 unless the node already says
  otherwise (a project saved with "Xem tổng quan" unticked keeps 0);
* the overview draws only the layers that are visible on the map, in map order;
* an online basemap is drawn under them without a say in the extent: it covers the whole world. The extent is that
  of the data, and always takes in the map view, so that the frame can be seen.

ViewMarker: QGIS's red frame (QgsPanningWidget) has the size of the map view, so zoomed in on a large
image it shrinks below one pixel and disappears. The marker draws the frame with a white halo (visible on
dark images, white clouds and red details alike) and, when the frame would be smaller than
MIN_FRAME_PX, a fixed-size square with a cross at the centre of the view instead.
"""

from qgis.core import QgsLayerTree, QgsMapLayer, QgsPluginLayer, QgsProject, QgsRectangle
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


class Background(QgsPluginLayer):
    """A basemap for the overview: the same picture, with an extent that we choose."""

    def __init__(self, basemap: QgsMapLayer):
        super().__init__("vgeoint_overview", basemap.name())
        self.basemap = basemap.clone()  # may be drawn after the user has removed the layer
        self.setCrs(basemap.crs())
        self.setValid(True)

    def createMapRenderer(self, context):
        return self.basemap.createMapRenderer(context)


AROUND = 5  # with no data, the overview shows this many times the map view...
SMALLEST = 0.04  # ...and is drawn anew when the view is less than this part of it


class OverviewSync(QObject):
    def __init__(self, project: QgsProject, bridge, map_canvas, overview_canvas, parent=None):
        super().__init__(parent)
        self.project = project
        self.map_canvas = map_canvas
        self.overview_canvas = overview_canvas
        self._shown: list[str] = []  # ids of the layers of the tree
        self._backgrounds: list[Background] = []  # the canvas does not keep them alive
        self._extent = QgsRectangle()  # with a basemap, what the overview has to show
        root = project.layerTreeRoot()
        root.addedChildren.connect(self._added)
        root.customPropertyChanged.connect(self._property_changed)
        bridge.canvasLayersChanged.connect(self.update)
        map_canvas.layersChanged.connect(self.update)
        map_canvas.destinationCrsChanged.connect(self.refresh_extent)
        map_canvas.extentsChanged.connect(self._view_moved)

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
            if node is not None and wants_overview(node):
                result.append(layer)
        return result

    def update(self, *_):
        layers = self.layers()
        ids = [lyr.id() for lyr in layers]
        drawn = self.overview_canvas.layers()
        # The bridge puts the layers of the tree themselves there
        if ids != self._shown or len(drawn) != len(ids) or any(
                not isinstance(d, Background) if is_basemap(lyr) else d is not lyr for d, lyr in zip(drawn, layers)):
            self._shown = ids
            layers = [Background(lyr) if is_basemap(lyr) else lyr for lyr in layers]
            self.overview_canvas.setLayers(layers)
            self._backgrounds = [lyr for lyr in layers if isinstance(lyr, Background)]
            self.refresh_extent()

    def _wanted_extent(self) -> QgsRectangle:
        """In the CRS of the map."""
        settings = self.map_canvas.mapSettings()
        basemap = self._backgrounds[0].basemap
        world = settings.layerExtentToOutputExtent(basemap, basemap.extent())
        # Zoomed out all the way, the view is far larger than the world
        view = self.map_canvas.extent().intersect(world)
        if view.isEmpty():
            return world
        data = QgsRectangle()
        for layer in self.overview_canvas.layers():
            if not isinstance(layer, Background) and not layer.extent().isEmpty():
                box = settings.layerExtentToOutputExtent(layer, layer.extent())
                if box.isFinite():
                    data.combineExtentWith(box)
        if not data.isEmpty():
            data.combineExtentWith(view)
            return data
        old = self._extent
        if old.contains(view) and view.width() > old.width() * SMALLEST:
            return old  # stands still while the view moves about in it
        return view.buffered(max(view.width(), view.height()) * (AROUND - 1) / 2).intersect(world)

    def _view_moved(self):
        if self._backgrounds and self._wanted_extent() != self._extent:
            self.refresh_extent()

    def refresh_extent(self, *_):
        """Recompute the overview's full extent and redraw the view frame.

        QgsMapOverviewCanvas takes the new CRS when the map's CRS changes (the first layer added sets it) but
        keeps its full extent in the old CRS: the view frame then lands at ~2^31 px and stays frozen in the
        top-left corner whatever the zoom."""
        if self._backgrounds:
            self._extent = self._wanted_extent()
            settings = self.map_canvas.mapSettings()
            for layer in self._backgrounds:
                layer.setExtent(settings.outputExtentToLayerExtent(layer, self._extent))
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
