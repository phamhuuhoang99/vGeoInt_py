"""So sánh ảnh trước/sau: choice of the images, the line on the map, the double picture."""

import numpy as np
import pytest
from osgeo import gdal, osr
from qgis.core import QgsFeature, QgsGeometry, QgsPointXY, QgsProject, QgsRasterLayer, QgsRectangle, QgsVectorLayer
from qgis.PyQt.QtCore import QPoint, Qt
from qgis.PyQt.QtTest import QTest

RED, GREEN, BLUE = (220, 0, 0), (0, 200, 0), (0, 0, 220)


@pytest.fixture
def add(tmp_path, window):
    """An image of one color, 2 x 2 km, on the map."""
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32648)

    def make(name, color, x=600000, file="anh"):
        path = str(tmp_path / f"{file}_{len(QgsProject.instance().mapLayers())}.tif")
        ds = gdal.GetDriverByName("GTiff").Create(path, 200, 200, 3, gdal.GDT_Byte)
        ds.SetGeoTransform((x, 10, 0, 2300000, 0, -10))
        ds.SetProjection(srs.ExportToWkt())
        for i, value in enumerate(color, 1):
            ds.GetRasterBand(i).WriteArray(np.full((200, 200), value, np.uint8))
        ds = None
        layer = QgsRasterLayer(path, name)
        assert layer.isValid()
        QgsProject.instance().addMapLayer(layer)
        return layer
    return make


@pytest.fixture
def view(window, qtbot):
    window.show()
    qtbot.waitExposed(window)
    return window.compare_view


def _near(color, expected):
    return all(abs(a - b) < 30 for a, b in zip(color.getRgb(), expected))


def _drawn(view, qtbot):
    qtbot.wait(120)  # the wait after the last movement of the map
    qtbot.waitUntil(lambda: not view._timer.isActive() and not view._jobs and view.sides.pictures[0] is not None, timeout=8000)


def _seen(view, share):
    canvas = view.canvas
    return canvas.grab().toImage().pixelColor(int(canvas.width() * share), int(canvas.height() * 0.7))


def test_which_images_are_chosen(window, add):
    from vgeoint.app.compare_view import choose, images

    crs = window.map_canvas.mapSettings().destinationCrs()
    assert choose(images(), crs) is None
    old = add("Sentinel-2 19/12/2022 10:31", RED)
    assert choose(images(), crs) is None
    add("Xa 01/01/2020", GREEN, x=700000)  # another place
    middle = add("Sentinel-2 01/06/2023", GREEN)
    new = add("Sentinel-2 19/11/2023 10:30", BLUE)
    assert choose(images(), crs) == (old, new)
    root = QgsProject.instance().layerTreeRoot()
    root.findLayer(new.id()).setItemVisibilityChecked(False)  # the one that is seen
    assert choose(images(), crs) == (old, middle)


def test_date_from_the_file_name(add):
    from vgeoint.app.compare_view import taken

    assert f"{taken(add('ảnh', RED, file='S2_20240305')):%d/%m/%Y}" == "05/03/2024"
    assert taken(add("ảnh", RED)) is None and taken(add("Ảnh 45/13/2024", RED)) is None


def test_too_few_images(window, view, add):
    add("một", RED)
    window.menu_bar_.compare_act.trigger()
    assert not view.active and "hai ảnh" in window.message_bar.currentItem().text()


def test_line_on_the_map(window, view, add, qtbot):
    before, after = add("A 01/01/2023", RED), add("B 01/01/2024", BLUE)
    canvas = window.map_canvas
    canvas.setExtent(QgsRectangle(0, 0, 10, 10))  # elsewhere
    window.menu_bar_.compare_act.trigger()
    assert view.active and view.pair() == (before, after)
    box = after.extent()
    canvas.setExtent(QgsRectangle(box.xMinimum() + 600, box.yMinimum() + 600, box.xMaximum() - 600, box.yMaximum() - 600))
    _drawn(view, qtbot)
    assert _near(_seen(view, 0.2), RED) and _near(_seen(view, 0.8), BLUE)
    # Dragged with the mouse, the map stays
    extent, handle = canvas.extent(), view.handle
    middle = QPoint(handle.width() // 2, handle.height() // 2)
    QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=middle)
    QTest.mouseMove(handle, middle + QPoint(int(canvas.width() * 0.4), 0))
    from qgis.PyQt.QtCore import QEvent, QPointF
    from qgis.PyQt.QtGui import QMouseEvent
    from qgis.PyQt.QtWidgets import QApplication

    if view.share == 0.5:  # QTest does not say which button is down on every platform
        at = QPointF(middle) + QPointF(canvas.width() * 0.4, 0)
        QApplication.sendEvent(handle, QMouseEvent(QEvent.Type.MouseMove, at, handle.mapToGlobal(at), Qt.MouseButton.NoButton,
                                                   Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
    assert view.share == pytest.approx(0.9, abs=0.02) and canvas.extent() == extent
    assert _near(_seen(view, 0.8), RED) and view.names[0].isVisible() and not view.names[1].isVisible()
    view.move_line(-50)
    assert view.share == 0 and handle.x() == 0 and _near(_seen(view, 0.2), BLUE)
    # The layers of the project are as they were
    root = QgsProject.instance().layerTreeRoot()
    assert [n.isVisible() for n in root.findLayers()] == [True, True] and len(root.children()) == 2
    # A second click puts everything away
    items = len(canvas.scene().items())
    window.menu_bar_.compare_act.trigger()
    assert not view.active and len(canvas.scene().items()) == items - 1


def test_other_image_and_removed_image(window, view, add, qtbot):
    a, b, c = add("A 01/01/2022", RED), add("B 01/01/2023", GREEN), add("C 01/01/2024", BLUE)
    assert view.start(a, c)
    view.bar.before_combo.setCurrentIndex(view.bar.before_combo.findData(b.id()))
    _drawn(view, qtbot)
    assert view.pair() == (b, c) and "B 01/01/2023" in view.names[0].text() and _near(_seen(view, 0.45), GREEN)
    view.set_after(b)  # the image of both sides: the other side takes another one
    assert view.pair()[1] is b and view.pair()[0] is not b
    view.start(a, c)
    QgsProject.instance().removeMapLayer(a.id())
    qtbot.wait(50)
    assert view.active and view.pair() == (b, c)
    QgsProject.instance().removeMapLayer(c.id())
    qtbot.wait(50)
    assert not view.active


def test_double_picture_and_report(window, view, add, qtbot, tmp_path, monkeypatch):
    from qgis.PyQt.QtWidgets import QFileDialog

    from vgeoint.app import compare_view, report_sections

    before, after = add("Sentinel-2 01/01/2023 10:00", RED), add("Sentinel-2 01/01/2024 10:00", BLUE)
    zone = QgsVectorLayer("Point?crs=EPSG:32648", "vùng", "memory")
    feature = QgsFeature()
    feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(601000, 2299000)))
    zone.dataProvider().addFeatures([feature])
    QgsProject.instance().addMapLayer(zone)
    assert view.start(before, after)
    box = after.extent()
    window.map_canvas.setExtent(QgsRectangle(box.xMinimum() + 700, box.yMinimum() + 700, box.xMaximum() - 700, box.yMaximum() - 700))
    window.map_canvas.refresh()
    _drawn(view, qtbot)
    assert view.figure()["layers"] == [zone.id()]
    view.bar.results_check.setChecked(False)
    assert view.figure()["layers"] == []
    path = tmp_path / "doi.png"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda parent, title, name, *a: (
        str(path) if name == "so_sanh_20230101_20240101.png" else "", ""))
    view.bar.save_btn.click()
    image = report_sections.QImage(str(path))
    assert image.width() == 2000
    y = image.height() // 2
    assert _near(image.pixelColor(400, y), RED) and _near(image.pixelColor(1600, y), BLUE)
    # In the report
    view.bar.report_btn.click()
    dialog = view.report_dialog
    report, sheet = dialog.make_report()
    assert sheet is None and [s.heading for s in report.sections] == ["So sánh ảnh trước và sau"]
    assert report.sections[0].images[0][1].width() == 2000 and report.template == "compare"
    assert report.sections[0].source == "Ảnh vệ tinh Sentinel-2"
    dialog.close()
    # A basemap can be looked at, not printed
    monkeypatch.setattr(compare_view, "is_online", lambda layer: layer.id() == before.id())
    view._images_chosen()
    assert not view.bar.save_btn.isEnabled() and not view.bar.report_btn.isEnabled()
