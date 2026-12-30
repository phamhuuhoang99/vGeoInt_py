"""Sổ theo dõi mục tiêu: the book in its folder, the pictures cut out, and the dialog."""

import json

import numpy as np
import pytest
from osgeo import gdal, osr
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
)

from vgeoint.app import report_sections
from vgeoint.app import target_book as tb

X, Y = 600000, 2300000  # EPSG:32648; the images go 3 km to the east and to the south of it


def image(folder, name, value=120, empty_from=None, layer_name=None):
    path = str(folder / f"{name.replace('/', '_')}.tif")
    ds = gdal.GetDriverByName("GTiff").Create(path, 300, 300, 3)
    ds.SetGeoTransform((X, 10, 0, Y, 0, -10))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32648)
    ds.SetProjection(srs.ExportToWkt())
    for band in (1, 2, 3):
        a = np.full((300, 300), value, np.uint8)
        a[::7] += 20
        if empty_from is not None:
            a[:, empty_from:] = 0
        ds.GetRasterBand(band).WriteArray(a)
        ds.GetRasterBand(band).SetNoDataValue(0)
    ds = None
    layer = QgsRasterLayer(path, layer_name or name, "gdal")
    assert layer.isValid()
    return layer


def lonlat(x, y):
    from qgis.core import QgsCoordinateTransform

    p = QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:32648"), QgsCoordinateReferenceSystem("EPSG:4326"),
                               QgsProject.instance()).transform(QgsPointXY(x, y))
    return p.x(), p.y()


def seen(day, state=tb.THERE, place=(105.0, 21.0), **more):
    return tb.Sighting(day, state, *place, **more)


# ----------------------------------------------------------------------- book
def test_days():
    assert tb.read_day("5/2/2025") == "2025-02-05" and tb.read_day(" 05.02.2025 ") == "2025-02-05" and tb.read_day("") == ""
    assert tb.read_day("31/02/2025") is None and tb.read_day("2025") is None and tb.read_day("01/01/2999") is None
    assert tb.day_text("2025-02-05") == "05/02/2025" and tb.day_text("") == "chưa rõ ngày"


def test_book_is_kept(tmp_path):
    book = tb.Book(tmp_path / "so")
    assert book.targets == [] and not (tmp_path / "so").exists()  # nothing is written before there is something
    a = book.add("Tàu thuyền", 300, seen("2025-02-05"))
    b = book.add("Nhà", 300, seen(""))
    assert (a.name, b.name) == ("MT-001", "MT-002")
    book.remove(b)
    again = tb.Book(tmp_path / "so")
    assert again.targets == [a] and again.add("Nhà", 300, seen("")).name == "MT-003"  # a number is not used twice
    assert (tmp_path / "so" / "so_muc_tieu.json.bak").exists()


def test_what_another_window_wrote_is_not_lost(tmp_path):
    one, two = tb.Book(tmp_path), tb.Book(tmp_path)
    one.add("Tàu", 300, seen("2025-02-05"))
    with pytest.raises(tb.BookError):
        two.add("Nhà", 300, seen("2025-02-05"))
    assert [t.type for t in two.targets] == ["Tàu"]
    two.add("Nhà", 300, seen("2025-02-05"))
    assert [t.type for t in tb.Book(tmp_path).targets] == ["Tàu", "Nhà"]


def test_a_broken_file_is_left_alone(tmp_path):
    (tmp_path / tb.FILE).write_text('{"targets": [', encoding="utf-8")
    with pytest.raises(tb.BookError):
        tb.Book(tmp_path)
    assert (tmp_path / tb.FILE).read_text(encoding="utf-8") == '{"targets": ['


def test_what_is_said_of_a_target():
    far = (105.1, 21.0)
    t = tb.Target(1, "MT-001", "Tàu", 300, sightings=[seen("2025-03-01", tb.OPEN, far), seen("2024-01-01"), seen("", tb.UNSURE),
                                                      seen("2025-01-01", tb.CHANGED, far), seen("2025-02-01", tb.GONE)])
    t.sort()
    assert [s.date for s in t.sightings] == ["2024-01-01", "2025-01-01", "2025-02-01", "2025-03-01", ""]
    assert (t.first, t.last, t.state, t.open, t.place) == ("2024-01-01", "2025-01-01", tb.GONE, 1, far)
    alone = tb.Target(2, "MT-002", "Tàu", 300, sightings=[seen("", tb.OPEN)])
    assert (alone.first, alone.last, alone.state) == ("", "", tb.OPEN)


def test_merge_and_remove(tmp_path):
    book = tb.Book(tmp_path)
    (tmp_path / "a.png").write_bytes(b"x")
    (tmp_path / "other.txt").write_text("x")
    a, b = book.add("Tàu", 300, seen("2025-02-05")), book.add("Tàu", 300, seen("2024-02-05", picture="a.png"))
    b.note = "cũ"
    book.merge(b, a)
    assert [s.date for s in a.sightings] == ["2024-02-05", "2025-02-05"] and a.note == "cũ" and (tmp_path / "a.png").exists()
    a.sightings[1].picture = "../other.txt"
    book.remove(a)
    assert not (tmp_path / "a.png").exists() and (tmp_path / "other.txt").exists() and tb.Book(tmp_path).targets == []


# --------------------------------------------------------------------- images
def test_day_of_an_image(window, tmp_path):
    for name, layer_name, day in (("a", "2016 – Sentinel-2 15/02/2016 10:00", "2016-02-15"), ("20260404_031749_59_251f", "tàu",
                                                                                          "2026-04-04"), ("anh", "không có", "")):
        assert tb.image_day(image(tmp_path, name, layer_name=layer_name)) == day


def test_cut_out(window, tmp_path):
    book, layer = tb.Book(tmp_path / "so"), image(tmp_path, "a", empty_from=150)
    lon, lat = lonlat(X + 700, Y - 700)
    assert 590 <= tb.fitting_window(layer, lon, lat) <= 610 and tb.fitting_window(layer, lon, lat, 200) == 1200
    assert tb.fitting_window(None, lon, lat) == 100
    name = tb.cut_out(book, layer, lon, lat, 600)
    ds = gdal.Open(str(book.folder / name))
    left, size, _, top, *_ = ds.GetGeoTransform()
    box = tb.window_box(lon, lat, 600)
    assert abs(left - box.xMinimum()) < 0.01 and abs(size * tb.PICTURE - box.width()) < 0.01 and "3857" in ds.GetProjection()
    assert tb.distance(lonlat(X, Y), lonlat(X + 600, Y)) == pytest.approx(600, abs=3)
    assert tb.cut_out(book, layer, *lonlat(X + 2500, Y - 700), 600) is None  # the empty part
    assert tb.covers(layer, lon, lat) and not tb.covers(layer, 100, 10)


# --------------------------------------------------------------------- dialog
@pytest.fixture
def dialog(window, tmp_path):
    from vgeoint.app.dialogs.target_book import SETTINGS_KEY, TargetBookDialog
    from vgeoint.common.utils import settings

    settings().setValue(SETTINGS_KEY, str(tmp_path / "so"))
    before = window.map_canvas.mapSettings().destinationCrs()
    window.map_canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:32648"))
    d = TargetBookDialog(window, window.map_canvas, window.layer_tree_view)
    d.show()
    yield d
    d.close()
    QgsProject.instance().clear()
    window.map_canvas.setDestinationCrs(before)
    settings().remove("TargetBook")


def put(d, *layers):
    for layer in layers:
        QgsProject.instance().addMapLayer(layer)
    d.map_canvas.setLayers([*reversed(layers), *d.map_canvas.layers()])


def click(d, x, y):
    from qgis.PyQt.QtCore import Qt

    d.map_canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:32648"))
    d.map_canvas.setExtent(QgsRectangle(x - 20, y - 20, x + 20, y + 20))
    assert d.map_canvas.mapUnitsPerPixel() < 3  # so that a click means only what is within some metres
    d.clicks.tool.canvasClicked.emit(QgsPointXY(x, y), Qt.MouseButton.LeftButton)


def test_a_click_puts_it_into_the_book(dialog, tmp_path):
    assert dialog.clicks.active() and not dialog.report_btn.isEnabled() and not dialog.images_btn.isEnabled()
    assert not dialog.details_btn.isEnabled() and "Sổ chưa có mục tiêu" in dialog.message.text()
    put(dialog, image(tmp_path, "S2 05/02/2025"))
    click(dialog, X + 1000, Y - 1000)
    [t] = tb.Book(tmp_path / "so").targets
    assert (t.name, t.sightings[0].date, t.sightings[0].state) == ("MT-001", "2025-02-05", tb.THERE)
    assert (tmp_path / "so" / t.sightings[0].picture).exists() and tb.distance(t.place, lonlat(X + 1000, Y - 1000)) < 1
    assert dialog.report_btn.isEnabled() and dialog.table.rowCount() == 1
    click(dialog, X + 1002, Y - 1000)  # its sign: nothing is added
    assert len(dialog.book.targets) == 1 and len(dialog.book.targets[0].sightings) == 1
    click(dialog, X + 2000, Y - 1000)
    assert [t.name for t in dialog.book.targets] == ["MT-001", "MT-002"]


def test_near_another_one_a_person_decides(dialog, tmp_path):
    put(dialog, image(tmp_path, "S2 05/02/2025"))
    click(dialog, X + 1000, Y - 1000)
    click(dialog, X + 1070, Y - 1000)
    assert len(dialog.book.targets) == 1 and not dialog.question.isHidden() and "MT-001" in dialog.same_btn.text()
    dialog.new_btn.click()
    assert len(dialog.book.targets) == 2 and dialog.question.isHidden()
    click(dialog, X + 1000, Y - 1070)
    dialog.same_btn.click()
    assert [len(t.sightings) for t in dialog.book.targets] == [2, 1]


def test_a_detected_object(dialog, tmp_path):
    layer = QgsVectorLayer("Polygon?crs=EPSG:32648&field=ship_id:integer&field=confidence:double", "Tàu", "memory")
    f = QgsFeature(layer.fields())
    f.setAttributes([1, 0.9])
    f.setGeometry(QgsGeometry.fromRect(QgsRectangle(X + 1000, Y - 1040, X + 1200, Y - 1000)))
    layer.dataProvider().addFeatures([f])
    layer.updateExtents()
    put(dialog, image(tmp_path, "S2 05/02/2025"), layer)
    click(dialog, X + 1010, Y - 1010)
    [t] = dialog.book.targets
    assert t.type == "Tàu thuyền" and t.window == pytest.approx(6 * 204, abs=8)
    assert tb.distance(t.place, lonlat(X + 1100, Y - 1020)) < 1  # its middle


def test_without_an_image(dialog):
    click(dialog, X + 1000, Y - 1000)
    [t] = dialog.book.targets
    assert t.sightings[0].picture == "" and t.sightings[0].date == "" and "Chưa có ảnh" in dialog.message.text()
    assert "Không có ảnh" in dialog.picture.text()
    dialog.day_edit.setText("1/2/2025")
    dialog.day_edit.editingFinished.emit()
    assert dialog.book.targets[0].first == "2025-02-01"
    dialog.day_edit.setText("hôm qua")
    dialog.day_edit.editingFinished.emit()
    assert dialog.day_edit.text() == "01/02/2025" and "Ngày ảnh phải" in dialog.message.text()


def test_new_image_for_every_target(dialog, tmp_path):
    put(dialog, image(tmp_path, "S2 05/02/2025"))
    for dx in (500, 1000, 2500):
        click(dialog, X + dx, Y - 1000)
    new = image(tmp_path, "S2 05/03/2026", 60, empty_from=200)
    put(dialog, new)
    dialog._fill_images_menu()
    texts = {a.text(): a.isEnabled() for a in dialog.images_menu.actions()}
    assert texts == {"S2 05/03/2026 (05/03/2026): 3 mục tiêu": True, "S2 05/02/2025 (05/02/2025): 0 mục tiêu": False}
    dialog.add_images(new.id())
    assert [t.open for t in dialog.book.targets] == [1, 1, 0] and "1 mục tiêu nằm ở phần ảnh trống" in dialog.message.text()
    assert dialog.details_btn.isChecked() and dialog.target().name == "MT-001" and dialog.sighting().state == tb.OPEN
    dialog.answer_btns[tb.THERE].click()  # on to the next target
    assert dialog.target().name == "MT-002" and dialog.sighting().date == "2026-03-05"
    dialog.answer_btns[tb.GONE].click()
    states = [(t.state, t.last) for t in tb.Book(tmp_path / "so").targets]
    assert states == [(tb.THERE, "2026-03-05"), (tb.GONE, "2025-02-05"), (tb.THERE, "2025-02-05")]
    assert dialog.answer_btns[tb.GONE].text().startswith("✓")
    dialog.add_images(new.id())  # not twice
    assert [len(t.sightings) for t in dialog.book.targets] == [2, 2, 1]


def test_file_of_a_target(dialog, tmp_path, monkeypatch):
    from qgis.PyQt.QtWidgets import QMessageBox

    put(dialog, image(tmp_path, "S2 05/02/2025"))
    click(dialog, X + 1000, Y - 1000)
    click(dialog, X + 2000, Y - 1000)
    dialog.name_edit.setText("Kho phía nam")
    dialog.name_edit.editingFinished.emit()
    dialog.type_combo.setEditText("Kho")
    dialog.type_combo.lineEdit().editingFinished.emit()
    assert [(t.name, t.type) for t in tb.Book(tmp_path / "so").targets][1] == ("Kho phía nam", "Kho")
    dialog.table.setCurrentCell(0, 0)
    assert dialog.name_edit.text() == "MT-001" and not dialog.drop_btn.isEnabled()  # the only picture stays
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    dialog.remove_btn.click()
    assert len(dialog.book.targets) == 2
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    dialog.remove_btn.click()
    assert [t.name for t in dialog.book.targets] == ["Kho phía nam"] and dialog.target().name == "Kho phía nam"
    click(dialog, X + 1000, Y - 1000)
    dialog.merge(dialog.book.targets[0].id)
    assert [len(t.sightings) for t in dialog.book.targets] == [2] and dialog.drop_btn.isEnabled()
    dialog.drop_btn.click()
    assert [len(t.sightings) for t in dialog.book.targets] == [1]


def test_image_without_position_is_refused(dialog):
    from vgeoint.app.intel_report import PIXEL_PROPERTY

    layer = QgsVectorLayer("Point?crs=EPSG:32648&field=conf:double", "UAV", "memory")
    f = QgsFeature(layer.fields())
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(X + 5, Y)))
    layer.dataProvider().addFeatures([f])
    layer.updateExtents()
    layer.setCustomProperty(PIXEL_PROPERTY, True)
    put(dialog, layer)
    click(dialog, X + 5, Y)
    assert dialog.book.targets == [] and "không có tọa độ" in dialog.message.text()


def test_broken_book_is_said(window, tmp_path):
    from vgeoint.app.dialogs.target_book import SETTINGS_KEY, TargetBookDialog
    from vgeoint.common.utils import settings

    (tmp_path / tb.FILE).write_text("{", encoding="utf-8")
    settings().setValue(SETTINGS_KEY, str(tmp_path))
    d = TargetBookDialog(window, window.map_canvas, window.layer_tree_view)
    assert "Không đọc được sổ" in d.message.text() and not d.pick_btn.isEnabled() and not d.report_btn.isEnabled()
    d.close()
    settings().remove("TargetBook")


def test_report(dialog, tmp_path):
    put(dialog, image(tmp_path, "S2 05/02/2025"))
    click(dialog, X + 1000, Y - 1000)
    click(dialog, X + 2000, Y - 1000)
    new = image(tmp_path, "S2 05/03/2026", 60)
    put(dialog, new)
    dialog.add_images(new.id())
    dialog._fill_report_menu()
    assert [a.text() for a in dialog.report_menu.actions()] == ["Hồ sơ MT-001", "Cả sổ (2 mục tiêu)"]
    parts = tb.sections(dialog.book, dialog.book.targets)
    assert [p.heading for p in parts] == ["Tổng hợp mục tiêu", "MT-001: Đối tượng", "MT-002: Đối tượng"]
    assert "Còn 2 ảnh chưa xem" in parts[0].paragraphs[0]
    for part in parts:
        for t in part.tables:
            assert len(t["headers"]) == len(t["widths"]) == len(t["aligns"]) == len(t["rows"][0])
    [(caption, picture)] = report_sections.draw(parts[1], []).images
    assert not picture.isNull() and len(parts[1].figures[0]["grid"]) == 2
    colours = {picture.pixelColor(x, picture.height() // 2).red() for x in range(0, picture.width(), 7)}
    assert len(colours) > 3  # both pictures are drawn, each at its own place
    json.dumps(parts[1].figures)
    [one] = tb.sections(dialog.book, dialog.book.targets[:1])
    assert "người xác nhận" in one.paragraphs[-1]
    dialog.open_report(dialog.book.targets)
    assert dialog.report_dialog.template_combo.currentData() == "targets"
    dialog.report_dialog.close()


def test_signs_on_the_map(dialog, tmp_path):
    put(dialog, image(tmp_path, "S2 05/02/2025"))
    click(dialog, X + 1000, Y - 1000)
    put(dialog, image(tmp_path, "S2 05/03/2026"))
    dialog._refresh()
    root = QgsProject.instance().layerTreeRoot()
    assert root.children()[0].name() == "Sổ mục tiêu" and len(root.findGroups()) == 1  # over the new image
    [layer] = [n.layer() for n in root.findGroups()[0].findLayers()]
    assert report_sections.of_a_tool(layer) and layer.featureCount() == 1
    dialog.close()
    assert len(root.findGroups()) == 1  # the signs stay
