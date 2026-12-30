"""Nạp danh sách của đơn vị: reading the file, finding its columns and system, the wrong lines, the map and the book."""

import pytest
from osgeo import gdal, ogr
from qgis.core import QgsCoordinateReferenceSystem, QgsPointXY, QgsProject

from vgeoint.app import coordinates as cd
from vgeoint.app import target_book as tb
from vgeoint.app import unit_list as ul

HANOI = (105.8542, 21.0285)


def sheet(path, *sheets, driver="XLSX"):
    """`sheets`: (name, rows); numbers are written as numbers."""
    ds = gdal.GetDriverByName(driver).Create(str(path), 0, 0, 0, gdal.GDT_Unknown)
    for name, rows in sheets:
        layer = ds.CreateLayer(name)
        width = max(map(len, rows))
        for c in range(width):  # the driver writes a line of headings of its own only when there is a field with a name in use
            kinds = {type(r[c]) for r in rows[1:] if c < len(r) and r[c] is not None}
            layer.CreateField(ogr.FieldDefn(str(rows[0][c]), ogr.OFTReal if kinds == {float} else ogr.OFTString))
        for row in rows[1:]:
            f = ogr.Feature(layer.GetLayerDefn())
            for c, value in enumerate(row):
                if value is not None:
                    f.SetField(c, value)
            layer.CreateFeature(f)
    ds = None
    return str(path)


def text(path, content, encoding="utf-8"):
    path.write_bytes(content.encode(encoding))
    return str(path)


def points(path, **system):
    [table] = ul.read_file(path)
    return ul.read_points(table, ul.find_layout(table), **system)


def near(p, place, metres=3):
    return tb.distance((p.lon, p.lat), place) < metres


# ----------------------------------------------------------------------- file
@pytest.mark.parametrize("name,driver", [("danh sách.xlsx", "XLSX"), ("ds.ods", "ODS")])
def test_spreadsheet(tmp_path, name, driver):
    path = sheet(tmp_path / name, ("Mục tiêu", [["TT", "Tên", "Vĩ độ", "Kinh độ", "Loại"], ["1", "Kho A", 21.0285, 105.8542, "Kho"],
                                               ["2", "Trạm B", 21.1, 105.9, None]]), driver=driver)
    [table] = ul.read_file(path)
    assert table.name == "Mục tiêu" and table.rows[1] == (2, ["1", "Kho A", "21.0285", "105.8542", "Kho"])
    r = ul.read_points(table, ul.find_layout(table))
    assert [(p.line, p.name, p.type) for p in r.points] == [(2, "Kho A", "Kho"), (3, "Trạm B", "Đối tượng")] and not r.wrong
    assert near(r.points[0], HANOI) and r.points[0].note == ""


def test_numbers_and_days_as_excel_keeps_them():
    assert [ul._cell(t) for t in ("21.028500000000001", "1.0585420000000001E2", "2325789", "2023/03/15", "2023/03/15 00:00:00",
                                  " a\n b ", None)] == ["21.0285", "105.8542", "2325789", "15/03/2023", "15/03/2023", "a b", ""]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
@pytest.mark.parametrize("line", ["{};{};{}", "{}\t{}\t{}"])
def test_text_files(tmp_path, encoding, line):
    content = "\r\n".join([line.format("Tên", "Vĩ độ", "Kinh độ"), "", line.format("Đồi 5", "21,0285", "105,8542")])
    [p] = points(text(tmp_path / "a.csv", content, encoding)).points
    assert (p.line, p.name) == (3, "Đồi 5") and near(p, HANOI)


def test_comma_files(tmp_path):
    [p] = points(text(tmp_path / "a.csv", 'Tên,Tọa độ\nA,"21.0285; 105.8542"\n')).points
    assert p.name == "A" and near(p, HANOI)
    [p] = points(text(tmp_path / "b.csv", "sep=;\nTên;Vĩ độ;Kinh độ\nA;21,0285;105,8542\n")).points
    assert p.line == 3 and near(p, HANOI)
    old = "Tên;MGRS\nđôi A;48Q WJ 88135 25789\n"  # Vietnamese Windows writes the marks apart
    [p] = points(text(tmp_path / "c.csv", old.replace("ê", "ê"), "cp1258")).points
    assert p.name == "đôi A"


def test_files_that_cannot_be_read(tmp_path):
    for name, content, said in (("a.pdf", "x", "Chỉ đọc được"), ("a.xlsx", "không phải Excel", "Không đọc được tệp"),
                                ("a.csv", " \n\n", "không có dữ liệu")):
        with pytest.raises(ul.ListError, match=said):
            ul.read_file(text(tmp_path / name, content))
    with pytest.raises(ul.ListError, match="Không mở được"):
        ul.read_file(str(tmp_path / "mat.xlsx"))


# -------------------------------------------------------------------- columns
def layout_of(tmp_path, content):
    [table] = ul.read_file(text(tmp_path / "a.csv", content))
    return ul.find_layout(table), table


def test_title_and_two_lines_of_headings(tmp_path):
    f, table = layout_of(tmp_path, "DANH SÁCH TỌA ĐỘ;;;;\n;;;;\nSTT;Tên mục tiêu;Tọa độ VN-2000 múi 48;;Ghi chú\n;;X;Y;\n"
                                   "1;Kho;2325789;588135;gần sông\n")
    assert (f.name, f.first, f.second, f.note, f.start) == (1, 2, 3, 4, 3)
    assert ul.stated_system(table, f) == ("vn", "vn_utm:48")
    assert ul.column_names(table, f)[:3] == ["A: STT", "B: Tên mục tiêu", "C: X"]


def test_without_headings(tmp_path):
    f, _ = layout_of(tmp_path, "1;Kho A;105.8542;21.0285\n2;Kho B;105.9;21.1\n")
    assert (f.name, {f.first, f.second}, f.start) == (1, {2, 3}, 0)
    f, _ = layout_of(tmp_path, "Kho A;48Q WJ 88135 25789\nKho B;48Q WJ 88235 25789\n")
    assert (f.name, f.first, f.second) == (0, 1, None)
    f, _ = layout_of(tmp_path, "Kho A;5\nKho B;6\n")
    assert f.first is None


def test_more_than_one_position(tmp_path):
    """Degrees rather than metres, whose zone is not said; a column that only has the name of a position is passed over."""
    f, _ = layout_of(tmp_path, "Tên;X;Y;Vĩ độ;Kinh độ\nA;2325789;588135;21.0285;105.8542\n")
    assert (f.first, f.second) == (3, 4)
    f, _ = layout_of(tmp_path, "Tên;Vị trí;MGRS\nA;xã B;48Q WJ 88135 25789\n")
    assert (f.first, f.second) == (2, None)


# --------------------------------------------------------------------- system
@pytest.mark.parametrize("heading,system", [
    ("Tọa độ VN-2000 múi 48", ("vn", "vn_utm:48")), ("Tọa độ VN2000, kinh tuyến trục 105°45'", ("vn", "tm3:105.75")),
    ("KTT 107,75", (None, "tm3:107.75")), ("Tọa độ WGS-84 UTM 49N", ("wgs", "utm:49")), ("Tọa độ VN 2000", ("vn", None)),
    ("Tọa độ UTM múi 48", (None, None)), ("Tọa độ", (None, None)), ("kinh tuyến trục 105 độ 30", (None, "tm3:105.5"))])
def test_stated_system(tmp_path, heading, system):
    f, table = layout_of(tmp_path, f"Tên;{heading};\n;X;Y\nA;2325789;588135\n")
    assert ul.stated_system(table, f) == system


def test_every_system_gives_the_same_place(tmp_path):
    lon, lat = HANOI
    e6, n6 = cd.to_vn_utm(lon, lat, 48)
    e3, n3 = cd.convert(lon, lat, cd.geographic(), cd.tm3(105.0))
    eu, nu = cd.convert(lon, lat, cd.geographic(), cd.utm(48))
    vlon, vlat = cd.convert(lon, lat, cd.geographic(), cd.geographic(True))
    for x, y, more in ((f"{n6:.2f}", f"{e6:.2f}", {"plane": "vn_utm:48"}), (f"{n3:.2f}", f"{e3:.2f}", {"plane": "tm3:105.0"}),
                       (f"{e3:.2f}", f"{n3:.2f}", {"plane": "tm3:105.0"}), (f"{nu:.2f}", f"{eu:.2f}", {"plane": "utm:48"}),
                       (f"{vlat:.7f}", f"{vlon:.7f}", {"datum": "vn"}), (cd.dms(lat, "B", "N"), cd.dms(lon, "Đ", "T"), {}),
                       (cd.mgrs(lon, lat), "", {})):
        [p] = points(text(tmp_path / "a.csv", f"Tên;X;Y\nA;{x};{y}\n"), **more).points
        assert near(p, HANOI, 2), (x, y)


# ---------------------------------------------------------------- wrong lines
BAD = ("Tên;Vĩ độ;Kinh độ;Ngày;Số lượng\nA;21.0285;105.8542;5/2/2025;12\nB;21.0285;;;\nC;hai mốt;105.8;;\nD;0;0;;\nE;;;;\n"
       "A;21.0285;105.8542;;\nF;21°75'00\";105°10'00\";;\nG;21.0285;10.58542;;\n;21.2;105.8;hôm qua;\nH;95;200;;\n")


def test_wrong_lines_are_told(tmp_path):
    r = points(text(tmp_path / "a.csv", BAD))
    assert [(w.line, w.reason) for w in r.wrong] == [
        (3, "Thiếu một trong hai số tọa độ"), (4, "Không đọc được tọa độ"), (5, "Tọa độ bằng 0"), (6, "Không có tọa độ"),
        (7, "Trùng với dòng 2"), (8, "Phút và giây phải nhỏ hơn 60"), (11, "Vĩ độ phải trong ±90°, kinh độ trong ±180°")]
    assert r.wrong[1].written == "hai mốt; 105.8"
    assert [(p.line, p.name, p.outside, p.day, p.note) for p in r.points] == [
        (2, "A", False, "2025-02-05", "Số lượng: 12"), (9, "G", True, "", ""), (10, "Dòng 10", False, "", "Ngày: hôm qua")]


# ----------------------------------------------------------------------- book
def test_into_the_book_once(tmp_path):
    book = tb.Book(tmp_path / "so")
    book.add("Nhà", 300, tb.Sighting("", tb.THERE, 105, 21))
    r = points(text(tmp_path / "a.csv", BAD))
    assert ul.add_to_book(book, r.points, "a.csv") == (3, 0)
    book = tb.Book(tmp_path / "so")
    assert [(t.id, t.name, t.state, t.first) for t in book.targets[1:]] == [
        (2, "A", tb.THERE, "2025-02-05"), (3, "G", tb.UNSURE, ""), (4, "Dòng 10", tb.UNSURE, "")]
    assert book.targets[1].note == "Số lượng: 12" and book.targets[1].sightings[0].source == "a.csv" and book.next == 5
    assert ul.add_to_book(book, r.points, "a.csv") == (0, 3) and len(tb.Book(tmp_path / "so").targets) == 4


# --------------------------------------------------------------------- dialog
@pytest.fixture
def dialog(window, tmp_path):
    from vgeoint.app.dialogs.target_book import SETTINGS_KEY
    from vgeoint.app.dialogs.unit_list import UnitListDialog
    from vgeoint.common.utils import settings

    settings().setValue(SETTINGS_KEY, str(tmp_path / "so"))
    settings().remove("UnitList")
    before = window.map_canvas.mapSettings().destinationCrs()
    window.map_canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
    d = UnitListDialog(window, window.map_canvas, window.layer_tree_view)
    d.show()
    yield d
    d.close()
    QgsProject.instance().clear()
    window.map_canvas.setDestinationCrs(before)
    settings().remove("TargetBook")
    settings().remove("UnitList")


def layers():
    return [n.layer() for g in QgsProject.instance().layerTreeRoot().findGroups() for n in g.findLayers()]


def test_nothing_can_be_pressed_before_a_file(dialog):
    assert dialog.pick_btn.isEnabled() and dialog.tabs.isHidden() and dialog.again_btn.isHidden() and dialog.report_btn.isHidden()
    assert not any(b.isEnabled() for b in (dialog.details_btn, dialog.copy_btn, dialog.book_btn))


def test_file_goes_on_the_map(dialog, tmp_path):
    from qgis.PyQt.QtWidgets import QApplication

    path = text(tmp_path / "ds.csv", BAD)
    dialog.open_file(path)
    [layer] = layers()
    assert layer.name() == "ds" and layer.featureCount() == 2
    assert dialog.tabs.tabText(0) == "Lên bản đồ (2)" and dialog.tabs.tabText(1) == "Dòng sai (8)"
    assert "8 dòng bị bỏ lại" in dialog.message.text() and "đang hiểu là WGS 84" in dialog.message.text()
    assert dialog.degree_combo.isVisible() and not dialog.plane_combo.isVisible() and not dialog.sheet_combo.isVisible()
    dialog.outside_check.setChecked(True)
    assert layers()[0].featureCount() == 3 and dialog.tabs.tabText(1) == "Dòng sai (7)"
    dialog.outside_check.setChecked(False)
    dialog.copy_btn.click()
    assert "9\tG\t21.0285; 10.58542\tNằm ngoài Việt Nam" in QApplication.clipboard().text().replace("\r", "")
    text(tmp_path / "ds.csv", "Tên;Vĩ độ;Kinh độ\nA;21.0285;105.8542\nB;21.1;105.9\nC;21.2;105.9\n")
    dialog.again_btn.click()
    [layer] = layers()
    assert layer.featureCount() == 3 and not dialog.copy_btn.isEnabled()
    dialog.open_file(text(tmp_path / "khac.csv", "Kho A;48Q WJ 88135 25789\n"))
    assert sorted(x.name() for x in layers()) == ["ds", "khac"] and not dialog.system_label.isVisible()


def test_the_empty_map_shows_every_point(dialog, qtbot, tmp_path):
    dialog.open_file(text(tmp_path / "ds.csv", "Tên;Vĩ độ;Kinh độ\nA;21.0285;105.8542\nB;21.3;105.4\nC;20.7;106.1\n"))
    qtbot.wait(200)
    canvas = dialog.map_canvas
    crs, extent = canvas.mapSettings().destinationCrs(), canvas.extent()
    assert all(extent.contains(QgsPointXY(*cd.convert(p.lon, p.lat, cd.geographic(), crs))) for p in dialog.points_taken())
    west, east = (cd.convert(lon, 21, cd.geographic(), crs)[0] for lon in (105.4, 106.1))
    assert extent.width() < 5 * (east - west)  # and not the whole country (the canvas of this window is very small)


def test_system_that_is_not_said_is_asked(dialog, tmp_path):
    lon, lat = 108.2, 16.05
    x, y = cd.convert(lon, lat, cd.geographic(), cd.tm3(107.75))
    path = text(tmp_path / "ds.csv", f"Tên;X;Y\nA;{y:.2f};{x:.2f}\n")
    dialog.open_file(path)
    assert dialog.plane_combo.currentData() == "vn_utm:48" and "không ghi rõ hệ" in dialog.message.text()
    dialog.plane_combo.setCurrentIndex(dialog.plane_combo.findData("tm3:107.75"))
    dialog.plane_combo.activated.emit(dialog.plane_combo.currentIndex())
    [p] = dialog.points_taken()
    assert near(p, (lon, lat)) and "không ghi" not in dialog.message.text()
    dialog.again_btn.click()
    assert near(dialog.points_taken()[0], (lon, lat))


def test_columns_can_be_corrected(dialog, tmp_path):
    dialog.open_file(text(tmp_path / "ds.csv", "cột 1;cột 2;Mã\nxa;21.0285, 105.8542;K1\n"))
    assert dialog.points_taken()[0].name == "xa"
    dialog.column_combos["name"].setCurrentIndex(3)
    dialog.column_combos["name"].activated.emit(3)
    assert dialog.points_taken()[0].name == "K1"
    dialog.open_file(text(tmp_path / "khong.csv", "Tên;Số\nA;5\n"))
    assert dialog.details_btn.isChecked() and "Không tìm thấy cột tọa độ" in dialog.message.text() and not dialog.book_btn.isEnabled()


def test_the_sheet_with_positions_is_taken(dialog, tmp_path):
    path = sheet(tmp_path / "ds.xlsx", ("Bìa", [["Nội dung", "Số"], ["Danh sách", "3"]]),
                 ("Điểm", [["Tên", "Vĩ độ", "Kinh độ"], ["A", 21.0285, 105.8542]]))
    dialog.open_file(path)
    assert dialog.sheet_combo.isVisible() and dialog.sheet_combo.currentText() == "Điểm" and len(dialog.points_taken()) == 1
    dialog.sheet_combo.setCurrentIndex(0)
    assert dialog.points_taken() == [] and layers() == []


def test_a_broken_file_keeps_what_was_read(dialog, tmp_path):
    dialog.open_file(text(tmp_path / "ds.csv", BAD))
    dialog.open_file(text(tmp_path / "hong.xlsx", "x"))
    assert "Không đọc được tệp" in dialog.message.text() and len(dialog.points_taken()) == 2 and dialog.path.endswith("ds.csv")


def test_button_of_the_book(dialog, window, tmp_path):
    from vgeoint.app.dialogs.target_book import TargetBookDialog

    book = TargetBookDialog(window, window.map_canvas, window.layer_tree_view)
    book.show()
    dialog.open_file(text(tmp_path / "ds.csv", BAD))
    dialog.book_btn.click()
    assert "Đã đưa 2 mục tiêu" in dialog.message.text() and dialog.book_btn.text() == "Mở Sổ mục tiêu"
    assert book.table.rowCount() == 2  # the open book shows them at once
    [layer] = [x for x in layers() if x.name() == "ds"]
    assert not layer.labelsEnabled()  # the book writes the names
    book.close()
    dialog.open_file(dialog.path)
    dialog.book_btn.click()
    assert "2 mục tiêu đã có trong sổ" in dialog.message.text() and len(tb.Book(tmp_path / "so").targets) == 2
