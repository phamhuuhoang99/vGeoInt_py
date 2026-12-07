"""Tạo lớp mới (Thêm đối tượng điểm/đường/vùng): Shapefile / GeoPackage / temporary layer, CRS, fields."""

import pytest
from qgis.core import Qgis, QgsCoordinateReferenceSystem, QgsFeature, QgsGeometry, QgsPointXY, QgsProject, \
    QgsVectorLayer
from qgis.PyQt.QtCore import QMetaType
from qgis.PyQt.QtWidgets import QMessageBox

from vgeoint.app.dialogs import new_layer as nl

CRS = QgsCoordinateReferenceSystem("EPSG:32648")
FIELDS = [nl.FieldSpec("ten", "string", 50), nl.FieldSpec("so_luong", "integer", 10),
          nl.FieldSpec("dien_tich", "double", 12, 2), nl.FieldSpec("ngay", "date")]


@pytest.mark.parametrize("storage, geometry", [("shp", Qgis.GeometryType.Point), ("gpkg", Qgis.GeometryType.Line),
                                               ("memory", Qgis.GeometryType.Polygon)])
def test_create_layer(qgis_app, tmp_path, storage, geometry):
    path = str(tmp_path / ("lop" + nl.STORAGES[storage][2]))
    layer = nl.create_layer(nl.LayerSpec("Mục tiêu", geometry, CRS, storage, path, FIELDS))
    assert layer.isValid() and layer.geometryType() == geometry and layer.crs().authid() == "EPSG:32648"
    assert layer.name() == "Mục tiêu"
    types = {f.name(): f.type() for f in layer.fields()}
    assert types["ten"] == QMetaType.Type.QString and types["dien_tich"] == QMetaType.Type.Double
    assert types["so_luong"] in (QMetaType.Type.Int, QMetaType.Type.LongLong) and "ngay" in types
    assert layer.providerType() == ("memory" if storage == "memory" else "ogr")
    if storage == "shp":
        assert next(f for f in layer.fields() if f.name() == "ten").length() == 50


def test_gpkg_gets_a_second_layer(qgis_app, tmp_path):
    path = str(tmp_path / "du_lieu.gpkg")
    nl.create_layer(nl.LayerSpec("diem", Qgis.GeometryType.Point, CRS, "gpkg", path, FIELDS[:1]))
    nl.create_layer(nl.LayerSpec("vung", Qgis.GeometryType.Polygon, CRS, "gpkg", path, FIELDS[:1]))
    assert {"diem", "vung"} <= set(nl.gpkg_layer_names(path))


@pytest.mark.parametrize("storage, fields, path, message", [
    ("shp", [nl.FieldSpec("ten_qua_dai_11")], "x.shp", "dài quá 10"),
    ("shp", [nl.FieldSpec("tên")], "x.shp", "không dấu"),
    ("shp", [nl.FieldSpec("a"), nl.FieldSpec("A")], "x.shp", "trùng"),
    ("shp", [nl.FieldSpec("")], "x.shp", "chưa đặt tên"),
    ("gpkg", [nl.FieldSpec("fid", "integer")], "x.gpkg", "fid"),
    ("shp", [], "", "Chưa chọn nơi lưu"),
    ("shp", [], "khong_co/x.shp", "Thư mục không tồn tại"),
])
def test_validation(qgis_app, tmp_path, storage, fields, path, message):
    spec = nl.LayerSpec("L", Qgis.GeometryType.Point, CRS, storage, str(tmp_path / path) if path else "", fields)
    with pytest.raises(nl.LayerError, match=message):
        nl.validate(spec)


def test_dialog_creates_layer_and_starts_drawing(window, tmp_path, monkeypatch):
    w = window
    w.project.setCrs(QgsCoordinateReferenceSystem("EPSG:32649"))
    seen = {}

    def fake_exec(dialog):
        seen["title"], seen["name"] = dialog.windowTitle(), dialog.name_edit.text()
        seen["crs"] = dialog.crs_widget.crs().authid()
        dialog.set_storage("shp")
        dialog.path_edit.setText(str(tmp_path / "kho"))  # extension added
        dialog.crs_widget.setCrs(CRS)
        r = dialog.add_field("so_luong", "integer")
        assert dialog.table.cellWidget(r, 2).value() == 10 and not dialog.table.cellWidget(r, 3).isEnabled()
        return dialog.apply()

    monkeypatch.setattr(nl.NewLayerDialog, "exec", fake_exec)
    layer = w.new_geometry_layer(Qgis.GeometryType.Point)
    assert seen == {"title": "Tạo lớp điểm mới", "name": "Điểm", "crs": "EPSG:32649"}
    assert layer.source().replace("\\", "/").endswith("kho.shp") and layer.crs().authid() == "EPSG:32648"
    assert [f.name() for f in layer.fields()] == ["ten", "so_luong"]
    assert layer in QgsProject.instance().mapLayers().values()
    assert layer.isEditable() and w.map_canvas.mapTool() is w.tool_add_point_feature  # "Vẽ ngay"
    assert w.create_features_panel.isVisibleTo(w)

    # the attribute dialog of a new point asks exactly these fields; saving writes the file
    from vgeoint.app.maptools.add_feature import EditAttributeDialog

    def fill(dialog):
        assert [e.parent() is dialog for e in dialog.line_edits] and len(dialog.line_edits) == 2
        dialog.line_edits[0].setText("Kho A")
        dialog.line_edits[1].setText("7")
        dialog._accept()
        return dialog.result()

    monkeypatch.setattr(EditAttributeDialog, "exec", fill)
    f = QgsFeature(layer.fields())
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(500000, 2300000)))
    w.tool_add_point_feature.digitized(f)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    next(a for a in w.menu_bar_.vector_menu.actions() if a.text() == "Lưu thay đổi").trigger()
    disk = list(QgsVectorLayer(str(tmp_path / "kho.shp"), "d", "ogr").getFeatures())
    assert [(d["ten"], d["so_luong"]) for d in disk] == [("Kho A", 7)]


def test_dialog_errors_and_cancel(window, tmp_path, monkeypatch):
    w = window
    errors = []

    def fake_exec(dialog):
        dialog.set_storage("shp")
        dialog.path_edit.setText(str(tmp_path / "x.shp"))
        dialog.add_field("ten_rat_dai_qua")
        errors.append(dialog.apply())
        errors.append(dialog.notice.text())
        return 0  # Hủy

    monkeypatch.setattr(nl.NewLayerDialog, "exec", fake_exec)
    n = len(QgsProject.instance().mapLayers())
    assert w.new_geometry_layer(Qgis.GeometryType.Line) is None
    assert errors[0] is False and "dài quá 10" in errors[1] and len(QgsProject.instance().mapLayers()) == n


def test_dialog_memory_without_drawing(window, monkeypatch):
    def fake_exec(dialog):
        dialog.set_storage("memory")
        assert not dialog.path_row.isVisibleTo(dialog) and "bộ nhớ" in dialog.storage_note.text()
        dialog.start_drawing_chk.setChecked(False)
        dialog.remove_selected_fields()  # no field selected: removes the last one ("ten")
        return dialog.apply()

    monkeypatch.setattr(nl.NewLayerDialog, "exec", fake_exec)
    layer = window.new_geometry_layer(Qgis.GeometryType.Polygon)
    assert layer.providerType() == "memory" and layer.fields().count() == 0 and not layer.isEditable()


def test_overwrite_asks(window, tmp_path, monkeypatch):
    path = str(tmp_path / "a.shp")
    nl.create_layer(nl.LayerSpec("a", Qgis.GeometryType.Point, CRS, "shp", path, []))
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.StandardButton.No)
    dlg = nl.NewLayerDialog(window, Qgis.GeometryType.Point, CRS)
    dlg.path_edit.setText(path)
    assert not dlg.apply() and "Ghi đè" in asked[0]
