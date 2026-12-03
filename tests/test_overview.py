"""The "Tổng quan" overview: every new layer shows, only visible layers, no basemap, usable size."""

from qgis.core import QgsProject, QgsRasterLayer, QgsVectorLayer

from tests.conftest import make_raster
from vgeoint.app.basemaps import BASEMAPS, add_basemap


def _overview(w):
    w.layer_tree_map_canvas_bridge.setCanvasLayers()
    return [lyr.name() for lyr in w.overview_canvas.layers()]


def _node(name):
    layer = QgsProject.instance().mapLayersByName(name)[0]
    return QgsProject.instance().layerTreeRoot().findLayer(layer.id())


def test_every_new_layer_in_overview(window, tmp_path):
    w = window
    w.main_controller.add_raster(make_raster(tmp_path / "a.tif", seed=1))
    QgsProject.instance().addMapLayer(QgsRasterLayer(make_raster(tmp_path / "res.tif", seed=2), "res"))
    QgsProject.instance().addMapLayer(QgsVectorLayer("Polygon?crs=EPSG:32648", "ve", "memory"))
    add_basemap(next(iter(BASEMAPS)))
    assert sorted(_overview(w)) == ["a", "res", "ve"]  # processing results / drawing layers too, no basemap


def test_overview_only_visible_layers(window, tmp_path):
    w = window
    w.main_controller.add_raster(make_raster(tmp_path / "a.tif", seed=1))
    w.main_controller.add_raster(make_raster(tmp_path / "b.tif", seed=2))
    _node("b").setItemVisibilityChecked(False)
    assert _overview(w) == ["a"]
    _node("b").setItemVisibilityChecked(True)
    assert sorted(_overview(w)) == ["a", "b"]
    _node("a").setCustomProperty("overview", 0)  # "Xem tổng quan" unticked
    assert _overview(w) == ["b"]


def test_overview_choice_survives_project_reload(window, tmp_path):
    w = window
    w.main_controller.add_raster(make_raster(tmp_path / "a.tif", seed=1))
    w.main_controller.add_raster(make_raster(tmp_path / "b.tif", seed=2))
    _node("a").setCustomProperty("overview", 0)
    path = str(tmp_path / "p.qgz")
    QgsProject.instance().write(path)
    QgsProject.instance().clear()
    QgsProject.instance().read(path)
    assert _overview(w) == ["b"]


def test_overview_has_usable_height(window, qtbot):
    window.resize(1200, 800)
    window.show()
    qtbot.wait(50)
    assert window.overview_canvas.height() >= 120
    window.overview_widget.hide()
