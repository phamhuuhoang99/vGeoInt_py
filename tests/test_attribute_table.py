"""Bảng thuộc tính (Layers right-click "Mở bảng thuộc tính", like ArcMap's Open Attribute Table)."""

from qgis.core import QgsFeature, QgsField, QgsGeometry, QgsPointXY, QgsProject, QgsVectorLayer
from qgis.PyQt.QtCore import QMetaType


def _points(window, n=3):
    layer = QgsVectorLayer("Point?crs=EPSG:4326", "tau", "memory")
    layer.dataProvider().addAttributes([QgsField("ten", QMetaType.Type.QString), QgsField("dai", QMetaType.Type.Double)])
    layer.updateFields()
    feats = []
    for i in range(n):
        f = QgsFeature(layer.fields())
        f.setAttributes([f"Tàu {i + 1}", 100.0 + i])
        f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(105 + i, 21)))
        feats.append(f)
    layer.dataProvider().addFeatures(feats)
    layer.updateExtents()
    window.main_controller.vector_model.add_vector_layer(layer)
    return layer


def _open(window):
    menu = window.layer_panel_menu.createContextMenu()
    act = next(a for a in menu.actions() if a.text() == "Mở bảng thuộc tính")
    act.trigger()
    from vgeoint.app.dialogs.attribute_table import AttributeTableDialog

    return [d for d in window.findChildren(AttributeTableDialog) if d.isVisible()]


def test_open_table_selection_and_filter(qtbot, window):
    layer = _points(window)
    dialogs = _open(window)
    assert len(dialogs) == 1
    dlg = dialogs[0]
    model = dlg.view.tableView().model()
    assert model.rowCount() == 3 and model.columnCount() == 2
    assert dlg.count_label.text() == "0 / 3 đối tượng được chọn"
    assert not dlg.zoom_act.isEnabled()

    # map selection -> table, and the ArcMap-like tools
    layer.selectByIds([next(layer.getFeatures()).id()])
    assert dlg.count_label.text() == "1 / 3 đối tượng được chọn" and dlg.zoom_act.isEnabled()
    dlg.show_selected_act.setChecked(True)
    qtbot.waitUntil(lambda: dlg.view.tableView().model().rowCount() == 1)
    dlg.show_selected_act.setChecked(False)
    qtbot.waitUntil(lambda: dlg.view.tableView().model().rowCount() == 3)
    for text, expected in (("Đảo chọn", 2), ("Chọn tất cả", 3), ("Bỏ chọn", 0)):
        next(a for a in dlg.findChildren(type(dlg.zoom_act)) if a.text() == text).trigger()
        assert layer.selectedFeatureCount() == expected
    layer.selectAll()
    dlg.zoom_to_selected()  # must not raise

    # opening again brings the same table forward
    assert _open(window) == [dlg]

    # removing the layer closes its table
    QgsProject.instance().removeMapLayer(layer.id())
    qtbot.waitUntil(lambda: _deleted(dlg) or not dlg.isVisible())


def _deleted(widget) -> bool:
    try:
        widget.isVisible()
        return False
    except RuntimeError:
        return True


def test_raster_has_no_table_entry(window, tmp_path):
    from tests.conftest import make_raster

    path = make_raster(tmp_path / "r.tif", width=8, height=8)
    window.main_controller.add_raster(str(path))
    menu = window.layer_panel_menu.createContextMenu()
    assert "Mở bảng thuộc tính" not in [a.text() for a in menu.actions()]
