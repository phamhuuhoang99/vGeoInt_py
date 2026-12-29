"""Lập báo cáo tin: targets from the detection layers, map sheet, DOCX / PDF / PNG."""

import re
import zipfile
from datetime import date
from xml.etree import ElementTree

import pytest
from qgis.core import (
    QgsCoordinateReferenceSystem, QgsFeature, QgsGeometry, QgsPointXY, QgsProject, QgsRasterLayer, QgsRectangle,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QLabel, QMessageBox

from vgeoint.app import intel_report as rep

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _layer(fields: str, rows, crs="EPSG:32648", geometry="Polygon", name="Kết quả"):
    """rows: (x, y, attributes) in the frame of conftest.make_raster (500000..500640, 2299520..2300000)."""
    layer = QgsVectorLayer(f"{geometry}?crs={crs}&{fields}", name, "memory")
    features = []
    for x, y, attributes in rows:
        f = QgsFeature(layer.fields())
        f.setGeometry(QgsGeometry.fromRect(QgsRectangle(x - 10, y - 10, x + 10, y + 10)) if geometry == "Polygon"
                      else QgsGeometry.fromPointXY(QgsPointXY(x, y)))
        f.setAttributes(attributes)
        features.append(f)
    layer.dataProvider().addFeatures(features)
    layer.updateExtents()
    return layer


SHIP_FIELDS = "field=ship_id:integer&field=confidence:double&field=length_m:double"


def _ships():
    return _layer(SHIP_FIELDS, [(500100, 2299900, [1, 0.824, 270.8]), (500300, 2299700, [2, 0.81, None]),
                                (500500, 2299600, [3, None, 100.0])], name="Tàu")


def _docx_text(path) -> str:
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
        root = ElementTree.fromstring(z.read("word/document.xml"))
        ElementTree.fromstring(z.read("word/styles.xml"))
        assert z.read("word/media/map.png").startswith(b"\x89PNG")
    return "\n".join("".join(t.text or "" for t in p.iter(f"{W}t")) for p in root.iter(f"{W}p"))


# ------------------------------------------------------------------ text helpers
def test_dms():
    assert rep.lat_text(5 + 10 / 60 + 0.91 / 3600) == "5°10'00.91\" B"
    assert rep.lon_text(115 + 26 / 60 + 46.23 / 3600) == "115°26'46.23\" Đ"
    assert rep.lat_text(-(10 + 59 / 60 + 59.999 / 3600)) == "11°00'00.00\" N"  # the seconds carry over
    assert rep.lon_text(-0.5) == "0°30'00.00\" T"


@pytest.mark.parametrize("name, expected", [
    ("20260404_031749_59_251f_3B_AnalyticMS_8b.tif", "04/04/2026"), ("S2_2025-12-31.tif", "31/12/2025"),
    ("20261399_x.tif", ""), ("DJI_0260.JPG", ""), ("x120260404.tif", ""), ("20991231.tif", ""),
])
def test_image_date(name, expected):
    assert rep.image_date(name, today=date(2026, 12, 29)) == expected


# ------------------------------------------------------------------------ targets
def test_ship_targets(qgis_app):
    targets = rep.read_targets(_ships())
    assert [t.type for t in targets] == ["Tàu thuyền"] * 3
    assert [t.confidence for t in targets] == [0.824, 0.81, None]
    assert [t.note for t in targets] == ["Dài khoảng 271 m", "", "Dài khoảng 100 m"]
    lat, lon = targets[0].position
    assert re.fullmatch(r"20°\d\d'\d\d\.\d\d\" B", lat) and re.fullmatch(r"105°\d\d'\d\d\.\d\d\" Đ", lon)


def test_types_and_layer_choice(qgis_app):
    objects = _layer("field=class:string&field=loai:string&field=conf:double",
                     [(500100, 2299900, ["armored_vehicle", "Xe tăng/xe bọc thép", 0.9]),
                      (500200, 2299900, ["aircraft", None, 0.8])])
    assert [t.type for t in rep.read_targets(objects)] == ["Xe tăng/xe bọc thép", "Đối tượng"]
    uav = _layer("field=track_id:integer&field=loai:string&field=do_tin:double",
                 [(500100, 2299900, [0, "car", 0.5]), (500110, 2299900, [0, "truck", 0.5])], geometry="Point")
    assert [t.type for t in rep.read_targets(uav)] == ["Ô tô con", "Ô tô tải"]  # track 0: not linked
    plain = _layer("field=name:string", [(500100, 2299900, ["a"])])
    assert rep.is_detection_layer(objects) and rep.is_detection_layer(uav) and not rep.is_detection_layer(plain)
    assert rep.can_report(plain)
    lines = QgsVectorLayer("LineString?crs=EPSG:32648&field=track_id:integer", "l", "memory")
    assert not rep.can_report(lines) and not rep.is_detection_layer(lines)


def test_tracks_reported_once_at_last_position(qgis_app):
    layer = _layer("field=track_id:integer&field=loai:string", [
        (500100, 2299900, [1, "car"]), (500150, 2299900, [2, "car"]), (500300, 2299900, [1, "car"])], geometry="Point")
    targets = rep.read_targets(layer)
    assert [t.geometry.asPoint().x() for t in targets] == [500300, 500150]


def test_positions_without_geographic_coordinates(qgis_app):
    pixel = _layer("field=conf:double", [(120, -45, [0.5])], crs="EPSG:3857")
    pixel.setCustomProperty(rep.PIXEL_PROPERTY, True)
    assert rep.read_targets(pixel)[0].position == ("hàng 45", "cột 120")
    local = _layer("field=conf:double", [(12, 34, [0.5])])
    local.setCrs(QgsCoordinateReferenceSystem())
    assert rep.read_targets(local)[0].position == ("Y 34.00", "X 12.00")
    report = rep.Report(targets=rep.read_targets(pixel))
    table = [b for b in rep.build_blocks(report) if isinstance(b, rep.Table)][-1]
    assert table.headers[2:4] == ["Hàng", "Cột"]
    assert not any("WGS-84" in b.text for b in rep.build_blocks(report) if isinstance(b, rep.Paragraph))


# ------------------------------------------------------------------------- content
def _texts(report):
    return [b.text for b in rep.build_blocks(report) if isinstance(b, rep.Paragraph)]


def test_two_templates(qgis_app):
    targets = rep.read_targets(_ships())
    sea = _texts(rep.Report(targets=targets, source="PlanetScope 8 kênh", image_date="04/04/2026", area="Khu vực A"))
    assert "Kết quả trinh sát, theo dõi các đối tượng di động trên biển" in sea
    assert ("Qua phân tích ảnh PlanetScope 8 kênh chụp 04/04/2026 trên khu vực A, đã phát hiện tổng số 3 đối tượng, "
            "gồm: 3 tàu thuyền. Vị trí chi tiết các đối tượng tại bảng kèm theo.") in sea
    land = _texts(rep.Report(template="land", targets=targets, area="Biên giới", assessment="Dòng 1\n\nDòng 2"))
    assert "Kết quả trinh sát các mục tiêu trên đất liền, khu vực biên giới" in land
    assert any("trên khu vực Biên giới, đã phát hiện tổng số 3 mục tiêu" in t for t in land)
    assert land[-3:] == ["3. Nhận định, kiến nghị", "Dòng 1", "Dòng 2"]


def test_nothing_found(qgis_app):
    report = rep.Report(source="Ảnh UAV")
    assert "Qua phân tích ảnh UAV, chưa phát hiện đối tượng." in _texts(report)
    assert not [b for b in rep.build_blocks(report) if isinstance(b, rep.Table)]
    assert rep.summary(report) == "Chưa phát hiện đối tượng"


def test_pages(qgis_app):
    """Long tables and long texts go on over the pages; nothing is drawn in the bottom margin."""
    from qgis.PyQt.QtGui import QColor, QImage

    sheet = QImage(200, 150, QImage.Format.Format_RGB32)
    sheet.fill(QColor("gray"))
    rows = [(500000 + i, 2299900, [i, 0.5, None]) for i in range(1, 101)]
    targets = rep.read_targets(_layer(SHIP_FIELDS, rows))
    short = rep.page_images(rep.Report(targets=targets[:3]), sheet, 300)
    long = rep.page_images(rep.Report(targets=targets, assessment="Theo dõi khu vực. " * 600), sheet, 300)
    assert len(short) < 3 and len(long) >= 6
    limit = round(300 / rep.PAGE[0] * (rep.PAGE[1] - rep.MARGINS[3])) + 2
    for image in long:
        assert all(image.pixelColor(x, y).lightness() > 200 for x in range(300) for y in range(limit, image.height()))


# -------------------------------------------------------------------------- dialog
@pytest.fixture
def dialog(window, qtbot, sample_raster, tmp_path, no_modal):
    from vgeoint.app.dialogs.intel_report import IntelReportDialog

    project = QgsProject.instance()
    project.addMapLayer(QgsRasterLayer(sample_raster, "20260404_anh", "gdal"))
    project.addMapLayer(_ships())
    window.layer_tree_map_canvas_bridge.setCanvasLayers()
    dlg = IntelReportDialog(window, window.map_canvas, window.layer_tree_view)
    dlg.folder_edit.setText(str(tmp_path / "out"))
    dlg.name_edit.setText("tin")
    dlg.area_edit.setText("Khu vực <A> & B")
    yield dlg
    dlg.close()


def test_export(dialog, tmp_path):
    from vgeoint.app.dialogs.intel_report import COL_TYPE

    dialog.number_edit.setText("01/BC-ĐH")
    dialog.secrecy_combo.setCurrentIndex(dialog.secrecy_combo.findData("MẬT"))
    dialog.table.item(1, COL_TYPE).setCheckState(Qt.CheckState.Unchecked)  # a false alarm
    dialog.table.item(2, COL_TYPE).setText("Tàu hàng")
    paths = dialog.export_report()
    assert [p.name for p in paths] == ["tin.docx", "tin.pdf", "tin_bando.png"]
    text = _docx_text(paths[0])
    for expected in ("MẬT", "Số: 01/BC-ĐH", "PHÒNG ĐỊA HÌNH QUÂN SỰ", "BÁO CÁO TIN", "Khu vực <A> & B",
                     "gồm: 1 tàu thuyền, 1 tàu hàng", "Tổng cộng", "82%", "Dài khoảng 271 m"):
        assert expected in text, expected
    assert "81%" not in text
    pdf = paths[1].read_bytes()
    assert pdf.startswith(b"%PDF") and len(re.findall(rb"/Type\s*/Page\b", pdf)) >= 1


def test_sheet_draws_numbered_targets(dialog):
    from qgis.PyQt.QtGui import QColor

    def red(image):
        return sum(image.pixelColor(x, y) == QColor(255, 0, 0)
                   for x in range(0, image.width(), 3) for y in range(0, image.height(), 3))

    _report, sheet = dialog.make_report()
    dialog.number_check.setChecked(False)
    plain = red(dialog.make_report()[1])
    assert sheet.width() == 2000 and red(sheet) > plain > 0
    for row in range(3):
        dialog.table.item(row, 0).setCheckState(Qt.CheckState.Unchecked)
    assert red(dialog.make_report()[1]) == 0  # targets left out of the report are not on the map


def test_edits_survive_layer_changes(dialog):
    from vgeoint.app.dialogs.intel_report import COL_NOTE, COL_TYPE

    dialog.table.item(0, COL_NOTE).setText("đang neo")
    dialog.table.item(1, COL_TYPE).setCheckState(Qt.CheckState.Unchecked)
    other = _layer("field=tank_id:integer&field=confidence:double", [(500200, 2299800, [1, 0.7])])
    QgsProject.instance().addMapLayer(other)
    assert dialog.table.rowCount() == 4
    targets = dialog.report_targets()
    assert len(targets) == 3 and "đang neo" in [t.note for t in targets]
    QgsProject.instance().removeMapLayer(other.id())
    assert dialog.table.rowCount() == 3 and "Phát hiện 2 đối tượng: 2 tàu thuyền" == dialog.count_label.text()


def test_overwrite_refused_and_locked_file(dialog, tmp_path, monkeypatch):
    paths = dialog.export_report()
    before = paths[0].read_bytes()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    assert dialog.export_report() == [] and paths[0].read_bytes() == before
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    messages = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: messages.append(a[2]))

    def locked(*a):
        raise PermissionError

    monkeypatch.setattr(rep, "write_docx", locked)
    assert dialog.export_report() == [] and "tin.docx" in messages[0]


def test_needs_a_layer_and_basemaps_left_out(dialog, monkeypatch):
    raster = dialog.image_layer()
    raster.setCustomProperty("vgeoint/basemap", "osm")
    dialog.image_combo.setCurrentIndex(dialog.image_combo.findData(""))
    assert dialog.background_layers() == []
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: messages.append(a[2]))
    dialog.layer_list.item(0).setCheckState(Qt.CheckState.Unchecked)
    assert dialog.make_report() is None and messages


def test_preview_and_menu(dialog, window, qtbot):
    shown = dialog.preview()
    assert [label for label in shown.findChildren(QLabel) if not label.pixmap().isNull()]
    shown.close()
    actions = {a.text(): a for a in window.menu_bar_.file_menu.actions()}
    assert actions["Lập báo cáo tin..."] not in window.mainToolBar.actions()  # the classic toolbar is unchanged


# ----------------------------------------------------------- results of the terrain tools
def _with_section(key="route.py", figures=None):
    from vgeoint.app import report_sections

    layer = _layer("field=loai:string", [(500100, 2299900, ["x"])], name="Đường cơ động")
    layer.setCustomProperty("vgeoint/route", "duong")
    report_sections.attach(layer, {
        "key": key, "name": "Đường cơ động: 5 km", "heading": "Đường cơ động", "source": "Copernicus DEM",
        "paragraphs": ["Đi hết 9 phút."],
        "tables": [{"caption": "Các đoạn", "headers": ["STT", "Đi qua"], "rows": [["1", "Quốc lộ 6"]], "widths": [20, 80],
                    "aligns": "cl"}],
        "figures": figures or [
            {"caption": "Sơ đồ", "title": "Sơ đồ", "layers": [layer.id(), "gone"], "background": "", "extent": [105, 20.79, 105.01, 20.8],
             "legend": [["#2a78d6", "line", "Đường có sẵn"], ["#d03b3b", "square", "Đến"]]},
            {"caption": "Độ cao", "profile": {"distances": [0, 1000, 3000], "heights": [10, None, 40]}}]})
    QgsProject.instance().addMapLayer(layer)
    return layer


def test_sections_beside_the_targets(dialog):
    assert dialog.sections_box.isHidden()
    layer = _with_section()
    assert not dialog.sections_box.isHidden() and dialog.layer_list.count() == 1  # the way is not a detected target
    paths = dialog.export_report()
    assert [p.name for p in paths] == ["tin.docx", "tin.pdf", "tin_bando.png", "tin_bando_2.png"]
    text = _docx_text(paths[0])
    for expected in ("2. Kết quả phát hiện", "3. Đường cơ động", "Đi hết 9 phút.", "Quốc lộ 6", "Sơ đồ", "Độ cao"):
        assert expected in text, expected
    with zipfile.ZipFile(paths[0]) as z:
        assert sum(n.startswith("word/media/") for n in z.namelist()) == 3
    dialog.section_list.item(0).setCheckState(Qt.CheckState.Unchecked)
    assert dialog.make_report()[0].sections == []
    QgsProject.instance().removeMapLayer(layer.id())
    assert dialog.sections_box.isHidden()


def test_section_alone(dialog):
    from vgeoint.common.utils import settings

    layer = _with_section()
    dialog.prefill_sections(["route.py"])
    assert dialog.checked_layers() == [] and not dialog.table.isEnabled() and "Đường cơ động: 5 km" in dialog.count_label.text()
    paths = dialog.export_report()
    text = _docx_text(paths[0])
    assert "phát hiện" not in text and "2. Đường cơ động" in text and "Nguồn dữ liệu: Copernicus DEM" in text
    assert paths[1].read_bytes().startswith(b"%PDF") and [p.name for p in paths[2:]] == ["tin_bando.png"]
    assert "terrain" not in [settings().value(k) for k in settings().allKeys() if k.endswith("Template")]
    dialog.preview().close()
    # A layer that was hidden or removed is only missing in the picture
    QgsProject.instance().layerTreeRoot().findLayer(layer.id()).setItemVisibilityChecked(False)
    assert dialog.make_report()[0].sections


def test_unreadable_section_is_skipped(qgis_app):
    from vgeoint.app import report_sections

    layer = _ships()
    layer.setCustomProperty(report_sections.PROPERTY, "{not json")
    QgsProject.instance().addMapLayer(layer)
    assert report_sections.on_map() == []
    QgsProject.instance().removeMapLayer(layer.id())


def test_thinned_keeps_the_ends():
    from vgeoint.app.report_sections import thinned

    got = thinned(list(range(5000)))
    assert len(got) <= 401 and got[0] == 0 and got[-1] == 4999 and thinned([1, float("nan")])[0] == 1
