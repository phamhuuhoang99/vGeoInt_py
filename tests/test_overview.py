"""The "Tổng quan" overview: every new layer shows, only visible layers, the basemap under them, usable size."""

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
    name = QgsProject.instance().layerTreeRoot().findLayers()[-1].name()
    assert sorted(_overview(w)) == sorted(["a", "res", "ve", name])  # processing results / drawing layers too


def _square(name, x, y, size):
    from qgis.core import QgsFeature, QgsGeometry, QgsRectangle

    layer = QgsVectorLayer("Polygon?crs=EPSG:4326", name, "memory")
    f = QgsFeature()
    f.setGeometry(QgsGeometry.fromRect(QgsRectangle(x, y, x + size, y + size)))
    layer.dataProvider().addFeatures([f])
    layer.updateExtents()
    return QgsProject.instance().addMapLayer(layer)


def _look(w, *box):
    from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsRectangle

    t = QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:4326"),
                               w.map_canvas.mapSettings().destinationCrs(), QgsProject.instance())
    w.map_canvas.setExtent(t.transformBoundingBox(QgsRectangle(*box)))


def test_basemap_does_not_make_the_overview_the_world(window, qtbot):
    from vgeoint.app.overview import Background

    w = window
    w.show()
    w.resize(1400, 850)
    w.overview_widget.show()
    add_basemap(next(iter(BASEMAPS)))
    qtbot.wait(300)
    ov = w.overview_canvas

    def frame():
        qtbot.wait(200)
        rect = w.overview_marker.panning_widget().geometry()
        assert ov.rect().adjusted(-4, -4, 4, 4).contains(rect), rect  # seen whole
        return rect

    # The basemap alone: what is around the view, standing still while the view moves a little
    _look(w, 104, 11, 105, 12)
    first = frame()
    assert 20 < first.width() < ov.width() / 2
    extent = w.overview_sync._extent
    _look(w, 104.3, 11, 105.3, 12)
    qtbot.waitUntil(lambda: frame().left() > first.left(), timeout=5000)
    assert w.overview_sync._extent == extent

    # With data: the data and the view
    _square("vung", 104, 12.6, 0.6)
    _look(w, 103.8, 12.5, 105.2, 13.3)
    assert frame().width() > ov.width() * 0.8
    _look(w, 104.2, 12.8, 104.3, 12.9)
    near = frame()
    assert near.width() < ov.width() / 2
    _look(w, 109, 15, 110, 16)  # away from the data
    frame()
    assert isinstance(ov.layers()[-1], Background)

    # "Xem tổng quan" of the basemap unticked
    QgsProject.instance().layerTreeRoot().findLayers()[-1].setCustomProperty("overview", 0)
    assert _overview(w) == ["vung"]


def test_overview_after_the_basemap_is_removed(window, qtbot):
    w = window
    w.show()
    w.overview_widget.show()
    add_basemap(next(iter(BASEMAPS)))
    layer = QgsProject.instance().layerTreeRoot().findLayers()[-1].layer()
    w.map_canvas.zoomToFullExtent()
    qtbot.wait(200)
    world = w.overview_sync._extent
    assert layer.extent().width() * 0.5 < world.width() <= layer.extent().width() * 1.01 or world.width() <= 360.1
    QgsProject.instance().removeMapLayer(layer.id())
    qtbot.wait(300)
    assert _overview(w) == []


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


def _zoom(w, qtbot, share):
    from qgis.core import QgsRectangle

    e = w.map_canvas.fullExtent()
    c = e.center()
    w.map_canvas.setExtent(QgsRectangle(c.x() - e.width() * share / 2, c.y() - e.height() * share / 2,
                                        c.x() + e.width() * share / 2, c.y() + e.height() * share / 2))
    qtbot.wait(300)


def _red_pixels(widget, rect=None):
    from qgis.PyQt.QtGui import QColor

    img = widget.grab().toImage()
    r = rect or img.rect()
    return sum(1 for x in range(max(r.left(), 0), min(r.right() + 1, img.width()))
               for y in range(max(r.top(), 0), min(r.bottom() + 1, img.height()))
               if (lambda q: q.red() > 180 and q.green() < 90 and q.blue() < 90)(QColor(img.pixel(x, y))))


def test_view_frame_never_vanishes(window, qtbot, tmp_path):
    """Zoomed in far on a large image the QGIS frame is < 1 px: a fixed-size marker shows the view instead."""
    from qgis.PyQt.QtCore import QPoint, Qt

    from vgeoint.app.overview import MARKER_PX, MIN_FRAME_PX

    w = window
    w.show()
    w.resize(1400, 850)
    w.overview_widget.show()  # an earlier test may have closed the dock
    w.main_controller.add_raster(make_raster(tmp_path / "big.tif", bands=1, width=1000, height=700))
    w.layer_tree_map_canvas_bridge.setCanvasLayers()
    qtbot.wait(300)
    ov, marker = w.overview_canvas, w.overview_marker
    assert marker.parent() is ov and marker.geometry() == ov.rect()
    assert marker.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    _zoom(w, qtbot, 0.3)
    kind, rect = marker.shape()
    panning = marker.panning_widget().geometry()
    assert kind == "frame" and rect.width() >= MIN_FRAME_PX
    assert abs(rect.center().x() - panning.center().x()) <= 1 and abs(rect.center().y() - panning.center().y()) <= 1

    _zoom(w, qtbot, 0.002)  # a few metres: QGIS's frame alone draws nothing
    kind, rect = marker.shape()
    panning = marker.panning_widget().geometry()
    assert kind == "marker" and rect.width() == MARKER_PX
    assert abs(rect.center().x() - panning.center().x()) <= 1 and abs(rect.center().y() - panning.center().y()) <= 1
    around = rect.toRect().adjusted(-MARKER_PX, -MARKER_PX, MARKER_PX, MARKER_PX)
    assert _red_pixels(ov, around) > 4 * MARKER_PX  # drawn on screen

    # clicks go through the marker: the overview still moves the map
    before = w.map_canvas.extent().center()
    qtbot.mouseClick(ov, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    qtbot.wait(300)
    assert w.map_canvas.extent().center().distance(before) > 0
    kind, moved = marker.shape()
    assert kind == "marker" and moved.center().toPoint() != rect.center().toPoint()


def _reproject(path, epsg, origin, pixel):
    from osgeo import gdal, osr

    ds = gdal.Open(path, gdal.GA_Update)
    ds.SetGeoTransform((origin[0], pixel, 0, origin[1], 0, -pixel))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(epsg)
    ds.SetProjection(srs.ExportToWkt())
    ds = None
    return path


def test_view_frame_follows_zoom_after_crs_change(window, qtbot, tmp_path):
    """The first layer sets the map CRS: the overview must recompute its extent in the new CRS, otherwise the
    view frame is computed at ~2^31 px and stays frozen in the corner (Pseudo-Mercator image after a UTM one)."""
    w = window
    w.show()
    w.resize(1400, 850)
    w.overview_widget.show()
    utm = make_raster(tmp_path / "utm.tif", bands=1, width=400, height=300)
    merc = _reproject(make_raster(tmp_path / "merc.tif", bands=1, width=1600, height=1200, seed=3),
                      3857, (12857780.6, 1109788.6), 2.45)
    for path in (utm, merc):
        QgsProject.instance().clear()
        w.main_controller.add_raster(path)  # as the user does: no explicit refresh of the overview
        qtbot.wait(1000)
        ov = w.overview_canvas
        sizes = []
        for share in (0.5, 0.1):
            _zoom(w, qtbot, share)
            frame = w.overview_marker.panning_widget().geometry()
            assert ov.rect().adjusted(-5, -5, 5, 5).contains(frame.center()), (path, share, frame)
            sizes.append(frame.width())
        assert sizes[1] < sizes[0]  # the frame shrinks when zooming in
