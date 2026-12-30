"""Đánh giá độ chính xác: matching with labels, the numbers, and the dialog in which a person marks the objects."""

import json

import numpy as np
import pytest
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

from vgeoint.app import accuracy as ac
from vgeoint.app import intel_report as rep
from vgeoint.app import report_sections


def layer(rows, name="Tàu", crs="EPSG:32648", kind="Polygon", fields="field=ship_id:integer&field=conf:double&field=loai:string"):
    """`rows`: (x, y, confidence, type) of boxes of 40 x 20 m, or points."""
    lyr = QgsVectorLayer(f"{kind}?crs={crs}&{fields}", name, "memory")
    features = []
    for n, (x, y, conf, kind_name) in enumerate(rows, 1):
        f = QgsFeature(lyr.fields())
        f.setAttributes([n, conf, kind_name][:len(lyr.fields())])
        f.setGeometry(QgsGeometry.fromRect(QgsRectangle(x, y, x + 40, y + 20)) if kind == "Polygon" else
                      QgsGeometry.fromPointXY(QgsPointXY(x, y)))
        features.append(f)
    lyr.dataProvider().addFeatures(features)
    lyr.updateExtents()
    return lyr


X, Y = 600000, 2300000
FOUND = [(X, Y, 0.9, None), (X + 500, Y, 0.8, None), (X + 1000, Y, 0.4, None), (X + 1500, Y, 0.3, None)]


def compared(found, labels, least=0.5, distance=20):
    a, b = ac.read_found(found), ac.read_labels(labels, found)
    return ac.compare(a, b, ac.match(a, b, ac.Measure(found), least, distance))


def counts(items):
    s = ac.score(items)
    return s.right, s.wrong, s.missed


# ---------------------------------------------------------------- the numbers
def test_numbers():
    s = ac.Score(8, 2, 4)
    assert (s.precision, round(s.recall, 4), round(s.f1, 4)) == (0.8, 0.6667, 0.7273)
    assert ac.Score().precision is None and ac.Score().recall is None and ac.Score().f1 is None
    assert ac.Score(0, 3, 2).f1 == 0
    low, high = ac.interval(8, 10)  # known values of Wilson's interval
    assert round(low, 3) == 0.490 and round(high, 3) == 0.943
    assert ac.interval(0, 0) is None and ac.interval(5, 5)[1] == 1 and ac.interval(0, 5)[0] == 0


def test_thresholds():
    g = QgsGeometry()
    items = [ac.Item(ac.RIGHT, "a", g, 0.9, fid=1), ac.Item(ac.RIGHT, "a", g, 0.52, fid=2), ac.Item(ac.WRONG, "a", g, 0.5, fid=3),
             ac.Item(ac.MISSED, "a", g)]
    rows = {t: (s.right, s.wrong, s.missed) for t, s in ac.by_threshold(items)}
    assert min(rows) == 0.5 and max(rows) == 0.9
    assert rows[0.5] == (2, 1, 1) and rows[0.55] == (1, 0, 2) and rows[0.9] == (1, 0, 2)
    items[0].confidence = None
    assert ac.by_threshold(items) == []


# ------------------------------------------------------------------- matching
def test_boxes_must_overlap(window):
    labels = layer([(X + 5, Y, None, None), (X + 520, Y, None, None), (X + 3000, Y, None, None)], fields="field=n:integer")
    items = compared(layer(FOUND), labels)
    # 35/45 of the first is shared, a third of the second
    assert counts(items) == (1, 3, 2) and counts(compared(layer(FOUND), labels, least=0.3)) == (2, 2, 1)


def test_points_and_other_coordinates(window):
    from qgis.core import QgsCoordinateTransform

    move = QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:32648"), QgsCoordinateReferenceSystem("EPSG:4326"),
                                  QgsProject.instance())
    # In the first box, 15 m beside the middle of the second (outside the box), 60 m beside the third
    places = [move.transform(QgsPointXY(x, y)) for x, y in ((X + 1, Y + 1), (X + 520, Y + 25), (X + 1020, Y + 70))]
    labels = layer([(p.x(), p.y(), None, None) for p in places], crs="EPSG:4326", kind="Point", fields="field=n:integer")
    found = layer(FOUND)
    assert counts(compared(found, labels, distance=5)) == (1, 3, 2)
    assert counts(compared(found, labels, distance=20)) == (2, 2, 1)
    assert counts(compared(found, labels, distance=65)) == (3, 1, 0)
    # The other way round: the detected objects are in degrees, the distances still in metres
    assert counts(compared(labels, found, distance=20)) == (2, 1, 2)


def test_a_label_is_used_once(window):
    twice = layer([(X, Y, 0.5, None), (X + 2, Y, 0.9, None)])
    items = compared(twice, layer([(X, Y, None, None)]))
    assert counts(items) == (1, 1, 0) and [i.confidence for i in items if i.state == ac.RIGHT] == [0.9]


def test_the_type_counts(window):
    found = layer([(X, Y, 0.9, "tank"), (X + 500, Y, 0.8, "truck")])
    items = compared(found, layer([(X, Y, None, "tank"), (X + 500, Y, None, "tank")]))
    assert counts(items) == (1, 1, 1)
    wrong = next(i for i in items if i.state == ac.WRONG)
    assert wrong.type == "Ô tô tải" and "Xe tăng" in wrong.note
    assert {name: (s.right, s.wrong, s.missed) for name, s in ac.by_type(items)} == {
        "Ô tô tải": (0, 1, 0), "Xe tăng/xe bọc thép": (1, 0, 1)}


def test_pixels_have_no_metres(window):
    found = layer([(100, -100, 0.9, None)], crs="EPSG:3857")
    found.setCustomProperty(rep.PIXEL_PROPERTY, True)
    measure = ac.Measure(found)
    assert measure.unit == "điểm ảnh" and measure.between(QgsPointXY(0, 0), QgsPointXY(3, 4)) == 5


# --------------------------------------------------------------------- dialog
@pytest.fixture
def dialog(window, monkeypatch):
    from vgeoint.app.dialogs.accuracy import AccuracyDialog
    from vgeoint.common.utils import settings

    settings().remove("Accuracy")
    before = window.map_canvas.mapSettings().destinationCrs()
    window.map_canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:32648"))
    QgsProject.instance().addMapLayer(layer(FOUND))
    d = AccuracyDialog(window, window.map_canvas, window.layer_tree_view)
    d.show()
    d._first()
    yield d
    d.close()
    QgsProject.instance().clear()
    window.map_canvas.setDestinationCrs(before)
    settings().remove("Accuracy")


def click(d, x, y):
    from qgis.PyQt.QtCore import Qt

    d.map_canvas.setExtent(QgsRectangle(x - 300, y - 300, x + 300, y + 300))
    d.clicks.tool.canvasClicked.emit(QgsPointXY(x, y), Qt.MouseButton.LeftButton)


def result_layers():
    return {lyr.customProperty("vgeoint/accuracy"): lyr for lyr in QgsProject.instance().mapLayers().values()
            if lyr.customProperty("vgeoint/accuracy")}


def test_one_object_after_another(dialog):
    assert dialog.current == 0 and "0/4" in dialog.message.text() and "Tàu thuyền" in dialog.message.text()
    assert not dialog.report_btn.isEnabled() and not dialog.save_btn.isEnabled()
    dialog.right_btn.click()
    dialog.next_btn.click()  # the second is left for later
    assert dialog.current == 2
    dialog.wrong_btn.click()
    dialog.right_btn.click()
    assert dialog.current == 1 and "3/4" in dialog.message.text() and not dialog.report_btn.isEnabled()
    dialog.right_btn.click()
    assert dialog.current is None and "Precision 75,0 %, Recall 100,0 %" in dialog.message.text()
    assert "Chưa đánh dấu chỗ bỏ sót" in dialog.message.text()
    assert dialog.report_btn.isEnabled() and not dialog.right_btn.isEnabled() and not dialog.rest_btn.isEnabled()


def test_clicks_on_the_map(dialog):
    dialog.rest_btn.click()
    assert counts(dialog.items) == (4, 0, 0)
    click(dialog, X + 1020, Y + 10)  # on an object: the answer changes, and back
    assert counts(dialog.items) == (3, 1, 0)
    click(dialog, X + 1020, Y + 10)
    assert counts(dialog.items) == (4, 0, 0)
    click(dialog, X + 2500, Y + 900)  # nothing was detected here
    assert counts(dialog.items) == (4, 0, 1) and "Recall 80,0 %" in dialog.message.text()
    click(dialog, X + 2501, Y + 900)  # taken back
    assert counts(dialog.items) == (4, 0, 0)


def test_a_click_answers_for_the_object_looked_at(dialog):
    click(dialog, X + 20, Y + 10)
    assert dialog.current == 1 and dialog.marks == {dialog.found[0].fid: True}


def test_marks_stay_with_the_layer(dialog, window):
    from vgeoint.app.dialogs.accuracy import AccuracyDialog

    dialog.wrong_btn.click()
    click(dialog, X + 2500, Y + 900)
    dialog.close()
    assert not result_layers()  # not finished: nothing half done is left on the map
    again = AccuracyDialog(window, window.map_canvas, window.layer_tree_view)
    assert "1/4" in again.message.text() and counts(again.items) == (0, 1, 1)
    again.rest_btn.click()
    again.close()
    assert set(result_layers()) == {"ket_qua"}


def test_boxes_do_not_hide_the_objects(dialog):
    node = QgsProject.instance().layerTreeRoot().findLayer(dialog.layer().id())
    assert not node.itemVisibilityChecked()
    labels = layer([(X, Y, None, None)], "Nhãn", fields="field=n:integer")
    QgsProject.instance().addMapLayer(labels)
    dialog.reload_sources()
    dialog.label_combo.setCurrentIndex(dialog.label_combo.findData(labels.id()))
    assert node.itemVisibilityChecked()
    dialog.label_combo.setCurrentIndex(0)
    assert not node.itemVisibilityChecked()
    dialog.close()
    assert node.itemVisibilityChecked()


def test_only_the_part_looked_at(dialog):
    dialog.map_canvas.setExtent(QgsRectangle(X - 100, Y - 100, X + 700, Y + 100))
    dialog.area_check.setChecked(True)
    dialog.rest_btn.click()
    inside = [i for i in dialog.found if dialog._inside(i)]
    assert 2 <= len(inside) < 4 and counts(dialog.items) == (len(inside), 0, 0)
    assert len(dialog.marks) == len(inside) and set(result_layers()) == {"ket_qua", "khung"}
    dialog.area_check.setChecked(False)
    assert not dialog.all_answered()


def test_with_a_layer_of_labels(dialog):
    labels = layer([(X, Y, None, None), (X + 500, Y, None, None), (X + 4000, Y, None, None)], "Nhãn", fields="field=n:integer")
    QgsProject.instance().addMapLayer(labels)
    dialog.reload_sources()
    assert dialog.source_combo.count() == 1 and dialog.by_hand()  # a new layer changes nothing by itself
    dialog.label_combo.setCurrentIndex(dialog.label_combo.findData(labels.id()))
    assert dialog.match_spin.value() == 50 and "%" in dialog.match_spin.suffix() and dialog.hand.isHidden()
    assert counts(dialog.items) == (2, 2, 1) and dialog.report_btn.isEnabled() and not dialog.clicks.active()
    assert dialog.mistake_table.rowCount() == 3 and dialog.threshold_table.rowCount() == 13
    # The labels are taken away: by hand again
    QgsProject.instance().removeMapLayer(labels.id())
    dialog.reload_sources()
    assert dialog.by_hand() and "0/4" in dialog.message.text()


def test_labels_of_another_place(dialog):
    labels = layer([(X + 90000, Y, None, None)], "Nhãn", fields="field=n:integer")
    QgsProject.instance().addMapLayer(labels)
    dialog.reload_sources()
    dialog.label_combo.setCurrentIndex(dialog.label_combo.findData(labels.id()))
    assert "không có kết quả nào khớp" in dialog.message.text().lower() and not dialog.report_btn.isEnabled()


def test_saved_result_is_the_labels_of_another_model(dialog, tmp_path):
    dialog.wrong_btn.click()
    dialog.rest_btn.click()
    click(dialog, X + 2500, Y + 900)
    assert dialog.save(str(tmp_path / "a.csv")) and dialog.save(str(tmp_path / "a.gpkg"))
    text = (tmp_path / "a.csv").read_text(encoding="utf-8-sig")
    assert text.startswith("stt,loai,ket_qua") and "báo nhầm" in text and text.count("đúng") == 3
    other = layer([(X, Y, 0.9, None), (X + 500, Y, 0.9, None), (X + 2480, Y + 890, 0.9, None)], "Mô hình mới")
    QgsProject.instance().addMapLayer(other)
    dialog.reload_sources()
    dialog.source_combo.setCurrentIndex(dialog.source_combo.findData(other.id()))
    assert dialog.open_labels(str(tmp_path / "a.gpkg"))
    assert "m" in dialog.match_spin.suffix() and counts(dialog.items) == (2, 1, 2)


def test_report(dialog, tmp_path):
    from osgeo import gdal, osr

    path = str(tmp_path / "anh.tif")
    ds = gdal.GetDriverByName("GTiff").Create(path, 60, 40, 1)
    ds.SetGeoTransform((X - 500, 100, 0, Y + 2000, 0, -100))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32648)
    ds.SetProjection(srs.ExportToWkt())
    ds.GetRasterBand(1).WriteArray(np.full((40, 60), 90, np.uint8))
    ds = None
    image = QgsRasterLayer(path, "Ảnh tàu", "gdal")
    QgsProject.instance().addMapLayer(image)
    assert not [s for s in report_sections.on_map()]
    dialog.wrong_btn.click()
    dialog.rest_btn.click()
    [section] = report_sections.on_map()
    assert section.source == "Ảnh tàu" and image.id() in section.figures[0]["layers"] and not section.figures[0]["pixel"]
    assert "Precision 75,0 %" in section.paragraphs[1] and "không đánh dấu đối tượng bỏ sót" in section.paragraphs[0]
    for table in section.tables:
        assert len(table["headers"]) == len(table["widths"]) == len(table["aligns"]) == len(table["rows"][0])
    assert section.tables[0]["rows"][0][:5] == ["Tàu thuyền", "4", "3", "1", "0"]
    assert not report_sections.draw(section, []).images[0][1].isNull()
    dialog.report_btn.click()
    assert dialog.report_dialog.template_combo.currentData() == "accuracy"
    dialog.report_dialog.close()
    assert report_sections.of_a_tool(result_layers()["ket_qua"])


def test_image_without_position(dialog):
    found = layer([(100, -100, 0.9, None), (300, -300, 0.8, None)], "Ảnh UAV", crs="EPSG:3857")
    found.setCustomProperty(rep.PIXEL_PROPERTY, True)
    QgsProject.instance().addMapLayer(found)
    dialog.map_canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
    dialog.reload_sources()
    dialog.source_combo.setCurrentIndex(dialog.source_combo.findData(found.id()))
    dialog.rest_btn.click()
    click(dialog, 600, -700)
    assert dialog.items[-1].position == "hàng 700, cột 600" and counts(dialog.items) == (2, 0, 1)
    section = json.loads(result_layers()["ket_qua"].customProperty(report_sections.PROPERTY))
    assert section["figures"][0]["pixel"]


def test_empty_map_and_a_layer_that_goes(dialog, window):
    QgsProject.instance().clear()
    dialog.reload_sources()
    assert "Chưa có kết quả phát hiện" in dialog.message.text()
    for button in (dialog.report_btn, dialog.save_btn, dialog.right_btn, dialog.rest_btn, dialog.area_check, dialog.details_btn):
        assert not button.isEnabled()
    assert dialog.hand.isHidden()
