"""Thanh Vector: typed attributes of new features, "Thoát" drops the feature, saving keeps edit mode and tells
why it failed, temporary layers warn, undo / redo (Ctrl+Z / Ctrl+Y)."""

import pytest
from qgis.core import (Qgis, QgsCoordinateReferenceSystem, QgsCoordinateTransformContext, QgsFeature, QgsField,
                       QgsFields, QgsGeometry, QgsPointXY, QgsProject, QgsRectangle, QgsVectorFileWriter,
                       QgsVectorLayer, QgsWkbTypes)
from qgis.PyQt.QtCore import QMetaType, Qt
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import QApplication, QMessageBox

from vgeoint.app.maptools.add_feature import EditAttributeDialog, parse_value


@pytest.fixture
def shp(window, tmp_path):
    """An edited Shapefile with String / Integer / Real fields, the map showing (0,0)-(100,100)."""
    fields = QgsFields()
    fields.append(QgsField("ten", QMetaType.Type.QString, len=10))
    fields.append(QgsField("so_luong", QMetaType.Type.Int))
    fields.append(QgsField("dien_tich", QMetaType.Type.Double, len=12, prec=2))
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.driverName = "ESRI Shapefile"
    opts.fileEncoding = "UTF-8"
    path = str(tmp_path / "muc_tieu.shp")
    writer = QgsVectorFileWriter.create(path, fields, QgsWkbTypes.Type.Point, QgsCoordinateReferenceSystem("EPSG:3857"),
                                        QgsCoordinateTransformContext(), opts)
    del writer
    layer = QgsVectorLayer(path, "muc_tieu", "ogr")
    window.project.setCrs(layer.crs())
    window.main_controller.vector_model.add_vector_layer(layer)
    window.map_canvas.setDestinationCrs(layer.crs())
    window.map_canvas.setExtent(QgsRectangle(0, 0, 100, 100))
    window.start_creating(layer)
    assert layer.isEditable()
    return layer


def _draw(window, layer, values, button="ok", x=50, y=50):
    """Digitize a point; the attribute dialog gets `values`, then OK / Thoát. Returns the dialog's error text."""
    seen = {}

    def fake_exec(dialog):
        for edit, value in zip(dialog.line_edits, values):
            edit.setText(value)
        if button == "ok":
            dialog._accept()
        else:
            dialog.reject()
        seen["error"] = dialog.error_lbl.text() if not dialog.error_lbl.isHidden() else ""
        return dialog.result()

    import pytest as _pytest
    mp = _pytest.MonkeyPatch()
    mp.setattr(EditAttributeDialog, "exec", fake_exec)
    try:
        f = QgsFeature(layer.fields())
        f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, y)))
        window.tool_add_point_feature.digitized(f)
    finally:
        mp.undo()
    return seen.get("error", "")


def _on_disk(layer):
    return [[f[i] for i in range(3)] for f in QgsVectorLayer(layer.source(), "disk", "ogr").getFeatures()]


def _save(window, monkeypatch, answer=QMessageBox.StandardButton.Yes):
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: answer)
    next(a for a in window.menu_bar_.vector_menu.actions() if a.text() == "Lưu thay đổi").trigger()


@pytest.mark.parametrize("ftype, text, expected", [
    (QMetaType.Type.Int, "12", 12), (QMetaType.Type.Int, "12.0", 12), (QMetaType.Type.Double, "3,5", 3.5),
    (QMetaType.Type.Double, "3.5", 3.5), (QMetaType.Type.QString, "Kho", "Kho"),
])
def test_parse_value(ftype, text, expected):
    assert parse_value(QgsField("a", ftype), text) == expected


@pytest.mark.parametrize("text", ["1.5", "abc", "1,5"])  # QgsField.convertCompatible("1.5") gives 15
def test_parse_value_rejects_non_integer(text):
    with pytest.raises(ValueError):
        parse_value(QgsField("a", QMetaType.Type.Int), text)


def test_typed_and_blank_values_save(window, shp, monkeypatch):
    assert _draw(window, shp, ["Kho xăng", "12", "3,5"]) == ""
    assert _draw(window, shp, ["Trống", "", ""]) == ""  # blank number fields -> NULL, not ""
    assert [[f[i] for i in range(3)] for f in shp.getFeatures()] == [["Kho xăng", 12, 3.5], ["Trống", None, None]]
    _save(window, monkeypatch)
    assert _on_disk(shp) == [["Kho xăng", 12, 3.5], ["Trống", None, None]]
    assert shp.isEditable() and window.toggle_editing_act.isChecked()  # D: still editing after saving
    assert window.message_bar.currentItem().text() == "Đã lưu thay đổi"
    _save(window, monkeypatch)  # nothing to save: no duplicates
    assert len(_on_disk(shp)) == 2


def test_wrong_value_keeps_dialog_open_and_cancel_drops(window, shp):
    error = _draw(window, shp, ["A", "abc", ""])
    assert "so_luong" in error and "abc" in error
    assert shp.featureCount() == 0  # the dialog was not accepted: nothing added
    assert "tối đa 10" in _draw(window, shp, ["quá mười ký tự", "", ""])
    _draw(window, shp, ["Bỏ", "1", "1"], button="cancel")  # Thoát
    assert shp.featureCount() == 0


def test_failed_save_tells_why(window, shp, monkeypatch):
    f = QgsFeature(shp.fields())
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(10, 10)))
    f.setAttributes(["X", "abc", None])  # what the old dialog produced
    shp.addFeature(f)
    _save(window, monkeypatch)
    text = window.message_bar.currentItem().text()
    assert text.startswith("Lưu thất bại:") and "so_luong" in text
    assert shp.isEditable()


def test_discard_keeps_editing(window, shp, monkeypatch):
    _draw(window, shp, ["A", "1", "1"])
    _save(window, monkeypatch, QMessageBox.StandardButton.No)
    assert shp.featureCount() == 0 and shp.isEditable() and window.toggle_editing_act.isChecked()


def test_memory_layer_warns(window, monkeypatch):
    layer = window.add_geometry_layer(Qgis.GeometryType.Point)
    window.start_creating(layer)
    f = QgsFeature(layer.fields())
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(1, 1)))
    window.tool_add_point_feature.digitized(f)
    _save(window, monkeypatch)
    item = window.message_bar.currentItem()
    assert "lớp tạm" in item.text() and "Export" in item.text() and item.level() == Qgis.MessageLevel.Warning
    # also when leaving edit mode with "Yes"
    window.tool_add_point_feature.digitized(QgsFeature(f))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    window.toggle_editing_act.trigger()
    assert not layer.isEditable() and "lớp tạm" in window.message_bar.currentItem().text()


def test_undo_redo_buttons_and_shortcuts(window, shp, qtbot):
    undo, redo = window.undo_act, window.redo_act
    assert undo in window.menu_bar_.vector_menu.actions() and not undo.isEnabled() and not redo.isEnabled()
    _draw(window, shp, ["A", "1", "1"])
    assert undo.isEnabled() and not redo.isEnabled()
    undo.trigger()
    assert shp.featureCount() == 0 and redo.isEnabled()
    redo.trigger()
    assert shp.featureCount() == 1
    window.show()
    window.activateWindow()
    qtbot.waitUntil(lambda: QApplication.activeWindow() is window, timeout=3000)
    window.map_canvas.setFocus()
    QTest.keyClick(window.map_canvas, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert shp.featureCount() == 0
    QTest.keyClick(window.map_canvas, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    assert shp.featureCount() == 1
    # leaving edit mode disables both
    shp.rollBack()
    assert not undo.isEnabled() and not redo.isEnabled()
