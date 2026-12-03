"""Keeps the "Tổng quan" (overview) canvas in step with the layer tree.

QgsLayerTreeMapCanvasBridge only shows layers whose tree node has the "overview" custom property, which the
app set only for files opened with "Thêm raster/vector": results of the processing dialogs, new drawing layers
etc. never appeared. It also kept layers that were switched off. Here:

* every raster/vector layer added to the layer tree gets "overview" = 1 unless the node already says
  otherwise (a project saved with "Xem tổng quan" unticked keeps 0);
* the overview draws only the layers that are visible on the map, in map order, without online basemaps.
"""

from qgis.core import QgsLayerTree, QgsMapLayer, QgsProject
from qgis.PyQt.QtCore import QObject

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
