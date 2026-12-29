"""Tọa độ: conversions against values from elsewhere, what people type, and the dialog."""

import math

import pytest
from qgis.core import QgsCoordinateReferenceSystem, QgsPointXY
from qgis.PyQt.QtCore import Qt

from vgeoint.app import coordinates as cd

HANOI = (105.8542, 21.0285)
SAIGON = (106.7009, 10.7769)
TRUONG_SA = (114.33, 10.18)


def metres(a, b) -> float:
    return math.hypot((a[0] - b[0]) * 111320 * math.cos(math.radians(a[1])), (a[1] - b[1]) * 110600)


def helmert(lon, lat):
    """WGS 84 to VN-2000 by hand: the inverse of the 7 national parameters (position vector), without PROJ."""
    a, f = 6378137.0, 1 / 298.257223563
    e2 = f * (2 - f)
    lo, la = math.radians(lon), math.radians(lat)
    n = a / math.sqrt(1 - e2 * math.sin(la) ** 2)
    p = [n * math.cos(la) * math.cos(lo) + 191.90441429, n * math.cos(la) * math.sin(lo) + 39.30318279,
         n * (1 - e2) * math.sin(la) + 111.45032835]
    rx, ry, rz = (math.radians(v / 3600) for v in (0.00928836, -0.01975479, 0.00427372))
    k = 1 + 0.252906278e-6
    x, y, z = ((p[0] + rz * p[1] - ry * p[2]) / k, (-rz * p[0] + p[1] + rx * p[2]) / k, (ry * p[0] - rx * p[1] + p[2]) / k)
    r, la = math.hypot(x, y), math.atan2(z, math.hypot(x, y))
    for _ in range(8):
        n = a / math.sqrt(1 - e2 * math.sin(la) ** 2)
        la = math.atan2(z + e2 * n * math.sin(la), r)
    return math.degrees(math.atan2(y, x)), math.degrees(la)


# --------------------------------------------------------------- conversions
@pytest.mark.parametrize("position", [HANOI, SAIGON, TRUONG_SA, (102.2, 22.4), (108.2, 16.07)])
def test_vn2000_is_the_7_parameters(window, position):
    ours = cd.convert(*position, cd.geographic(), cd.geographic(True))
    assert metres(ours, helmert(*position)) < 0.05
    assert 150 < metres(ours, position) < 300  # what goes wrong when the two systems are mixed up


@pytest.mark.parametrize("position", [HANOI, SAIGON, TRUONG_SA, (108.2, 16.07)])
def test_there_and_back(window, position):
    zone = cd.utm_zone(position[0], position[1])
    assert metres(cd.from_plane(*cd.to_vn_utm(*position, zone), "vn_utm", zone), position) < 0.01
    for meridian in cd.MERIDIANS:
        plane = cd.convert(*position, cd.geographic(), cd.tm3(meridian))
        assert metres(cd.from_plane(*plane, "tm3", meridian), position) < 0.01


def test_the_codes_are_those_of_the_meridians(window):
    for meridian, code in cd.MERIDIANS.items():
        proj = QgsCoordinateReferenceSystem(f"EPSG:{code}").toProj()
        assert f"+lon_0={meridian:g} " in proj and "+k=0.9999 " in proj and "+towgs84=-191.9" in proj
    # The EPSG systems of zones 48 and 49 agree with the way that also serves zone 50
    for zone, code, position in ((48, 3405, HANOI), (49, 3406, (108.5, 16))):
        x, y = cd.convert(*position, cd.geographic(), QgsCoordinateReferenceSystem(f"EPSG:{code}"))
        assert math.dist((x, y), cd.to_vn_utm(*position, zone)) < 0.01


@pytest.mark.parametrize(("position", "text"), [
    ((-157.916861, 21.309444), "04Q FJ 1234 5678"),  # Honolulu, the usual example of the grid
    ((-77.0353, 38.8895), "18S UJ 2347 0648"),  # Washington Monument
    ((5.33, 60.39), "32V KN 9778 0047"),  # Bergen: zone 32 is wider there
    ((151.215, -33.857), "56H LH 3487 5226"),
])
def test_mgrs(window, position, text):
    assert cd.mgrs(*position, 4) == text


def test_mgrs_there_and_back(window):
    for lon in (-179.9, -60.1, 0.1, 44.4, 102.3, 105.85, 107.99, 108.01, 114.3):
        for lat in (-79, -35.2, -0.01, 0.01, 7.99, 8.01, 15.99, 16.01, 21.03, 23.3, 71.9, 83.9):
            text = cd.mgrs(lon, lat)
            kind, *back = cd.read(text)
            assert kind == "mgrs" and metres(back, (lon, lat)) < 1.6, text
    assert metres(cd.read("48Q WJ 88 25")[1:], cd.read("48Q WJ 88500 25500")[1:]) < 1  # the middle of the square
    for wrong in ("48Q WJ 881 25", "48Q AJ 88135 25789", "61Q WJ 88135 25789", "48C WJ 88135 25789"):
        with pytest.raises(cd.CoordinateError):
            cd.read(wrong)


def test_describe(window):
    rows = cd.describe(*TRUONG_SA)
    assert "múi 50" in rows["vn_utm"][0] and rows["vn_utm"][1] != rows["utm"][1] and rows["vn_tm3"][1] == ""
    rows = cd.describe(*HANOI, 105.0)
    assert "105°00'" in rows["vn_tm3"][0] and rows["mgrs"][1].startswith("48Q WJ")
    assert cd.describe(*HANOI)["vn_tm3"][0].endswith("105°45'")
    rows = cd.describe(-77.0353, 38.8895)
    assert rows["vn_utm"][1] == "" and rows["utm"][1] and cd.describe(10, 89)["mgrs"][1] == ""
    with pytest.raises(cd.CoordinateError):
        cd.describe(5000, 3000)
    assert cd.dms(20.99999999, "B", "N") == "21°00'00.00\"B" and cd.dms(-0.5, "B", "N") == "0°30'00.00\"N"


@pytest.mark.parametrize("text", [
    "21.0285, 105.8542", "21.0285,105.8542", "21,0285 105,8542", "105.8542 21.0285", "21.0285; 105.8542",
    "21°01'42.6\"B 105°51'15.12\"Đ", "21°01'42.6\"N, 105°51'15.12\"E", "105°51'15.12\"Đ 21°01'42.6\"B",
    "21 01 42.6 105 51 15.12", "21° 1.71' N 105° 51.252' E", "21°01′42.6″B 105°51′15.12″Đ", "N 21.0285 E 105.8542",
    "Vĩ độ: 21.0285, Kinh độ: 105.8542", "Vĩ độ 21.0285 Bắc, Kinh độ 105.8542 Đông"])
def test_reads_degrees(text):
    kind, lon, lat = cd.read(text)
    assert kind == "geo" and (lon, lat) == pytest.approx(HANOI, abs=1e-6)


@pytest.mark.parametrize("text", ["2325789 588135", "588135 2325789", "2325789,588135", "X = 2325789  Y = 588135",
                                  "X=2325789.00 Y=588135.00", "2.325.789 588.135", "2 325 789 588 135",
                                  "2,325,789.0 588,135.0", "2325789 mN 588135 mE"])
def test_reads_metres(text):
    assert cd.read(text) == ("plane", 588135, 2325789, None)


def test_reads_the_zone_and_the_south(window):
    assert cd.read("2325789 48588135") == ("plane", 588135, 2325789, 48)
    assert cd.read("10°N 105°Đ") == ("geo", 105, -10)  # N beside Đ is Nam
    assert cd.read("-33.857, 151.215") == ("geo", 151.215, -33.857)
    assert cd.read(cd.dms_pair(*SAIGON))[1:] == pytest.approx(SAIGON, abs=1e-5)
    assert cd.read(cd.plane(588135.25, 2325789.5)) == ("plane", 588135.25, 2325789.5, None)


@pytest.mark.parametrize("text", ["", "abc", "21", "21 70 105 20", "5 6 7", "95 200", "21 B 105 B", "2325789 12", "48Q",
                                  "1.2.3 4", "21,5"])
def test_refuses(text):
    with pytest.raises(cd.CoordinateError):
        cd.read(text)


# -------------------------------------------------------------------- dialog
@pytest.fixture
def dialog(window):
    from vgeoint.app.dialogs.coordinates import CoordinatesDialog
    from vgeoint.common.utils import settings

    settings().remove("Coordinates")
    before = window.map_canvas.mapSettings().destinationCrs()
    window.map_canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
    d = CoordinatesDialog(window, window.map_canvas, window.layer_tree_view)
    d.show()
    yield d
    d.close()
    window.map_canvas.setDestinationCrs(before)
    settings().remove("Coordinates")


class Clipboard:
    """Not the one of the user."""

    def __init__(self, busy=0):
        self.busy, self.content = busy, ""

    def setText(self, text):
        self.busy -= 1
        if self.busy < 0:
            self.content = text

    def text(self):
        return self.content


@pytest.fixture
def clipboard(monkeypatch):
    from vgeoint.app.dialogs import coordinates

    board = Clipboard()
    monkeypatch.setattr(coordinates.QApplication, "clipboard", lambda: board)
    return board


def _value(d, key):
    return d.rows[key][1].text()


def test_click_on_the_map(dialog, window, clipboard):
    assert "Đang bật" in dialog.pick_btn.text() and window.map_canvas.mapTool() is dialog.clicks.tool  # nothing to press first
    before = dialog.clicks.previous
    point = cd.convert(*HANOI, cd.geographic(), QgsCoordinateReferenceSystem("EPSG:3857"))
    dialog.clicks.tool.canvasClicked.emit(QgsPointXY(*point), Qt.MouseButton.LeftButton)
    assert _value(dialog, "mgrs") == "48Q WJ 88761 25539" and _value(dialog, "vn_utm") == "X = 2325647.34  Y = 588565.36"
    dialog.rows["mgrs"][2].click()
    assert clipboard.text() == "48Q WJ 88761 25539"
    dialog.copy_all_btn.click()
    assert len(clipboard.text().splitlines()) == 7
    clipboard.busy = 2
    dialog.rows["degrees"][2].click()
    assert clipboard.text() == "21.028500, 105.854200" and "Đã chép" in dialog.message.text()
    clipboard.busy = 99
    dialog.rows["mgrs"][2].click()
    assert "Chưa chép được" in dialog.message.text()
    dialog.meridian_combo.setCurrentText("105°00'")
    assert "105°00'" in dialog.rows["vn_tm3"][0].text()
    dialog.close()
    assert window.map_canvas.mapTool() is before and dialog._marker is None


def test_the_button_only_turns_on(dialog, window):
    dialog.pick_btn.click()  # it is on already: people press it to begin
    assert window.map_canvas.mapTool() is dialog.clicks.tool
    window.map_canvas.setMapTool(dialog.clicks.previous)
    assert "Đang bật" not in dialog.pick_btn.text()
    dialog.pick_btn.click()
    assert window.map_canvas.mapTool() is dialog.clicks.tool and "Đang bật" in dialog.pick_btn.text()


def test_real_click_on_an_empty_map(dialog, window, qtbot):
    canvas = window.map_canvas
    assert canvas.layers() == [] and "đang trống" in dialog.message.text()
    qtbot.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=canvas.viewport().rect().center())
    assert dialog.position is not None and cd.in_vietnam(*dialog.position) and _value(dialog, "mgrs")


def test_type_and_go(dialog, window):
    canvas = window.map_canvas

    def go(text):
        dialog.input_edit.setText(text)
        dialog.input_edit.returnPressed.emit()

    def seen():
        """Where the map is centred: on an empty map too, which has no extent at first."""
        return cd.convert(canvas.center().x(), canvas.center().y(), QgsCoordinateReferenceSystem("EPSG:3857"), cd.geographic())

    dialog._covered = lambda: 0
    go("21.0285, 105.8542")
    assert metres(seen(), HANOI) < 5 and canvas.scale() <= 25001
    dialog._covered = lambda: 40  # the dialog lies over the right of the map: the point goes to the left
    go("21.0285, 105.8542")
    east = cd.convert(*seen(), cd.geographic(), QgsCoordinateReferenceSystem("EPSG:3857"))[0]
    west = cd.convert(*HANOI, cd.geographic(), QgsCoordinateReferenceSystem("EPSG:3857"))[0]
    assert (east - west) / canvas.mapUnitsPerPixel() == pytest.approx(20, abs=0.5)
    assert dialog.degree_combo.isVisible() and not dialog.plane_combo.isVisible()
    dialog.degree_combo.setCurrentIndex(1)
    go("21.0285, 105.8542")
    assert 150 < metres(dialog.position, HANOI) < 300
    # What is shown in each row brings back to the same place
    dialog.set_position(HANOI)
    rows = {key: _value(dialog, key) for key in dialog.rows}
    for key, system in (("vn_utm", "vn_utm:48"), ("utm", "utm:48"), ("vn_tm3", "tm3:105.75"), ("mgrs", None)):
        dialog.input_edit.setText(rows[key])
        assert dialog.plane_combo.isVisible() == (system is not None) and not dialog.degree_combo.isVisible()
        if system:
            dialog.plane_combo.setCurrentIndex(dialog.plane_combo.findData(system))
        dialog.go_btn.click()
        assert metres(dialog.position, HANOI) < 1.6, key
    dialog.plane_combo.setCurrentIndex(0)
    go("1773000 49200000")  # the zone in front of the easting
    assert dialog.plane_combo.currentData() == "vn_utm:49" and 107 < dialog.position[0] < 109


def test_says_what_is_wrong(dialog, window):
    dialog.input_edit.setText("linh tinh")
    dialog.go_btn.click()
    assert "Không đọc được" in dialog.message.text() and dialog.position is None
    dialog.set_position((-77.0353, 38.8895))
    assert "ngoài Việt Nam" in dialog.message.text() and not dialog.rows["vn_utm"][2].isEnabled()
    window.map_canvas.setDestinationCrs(QgsCoordinateReferenceSystem())
    dialog.clicks.tool.canvasClicked.emit(QgsPointXY(10, 10), Qt.MouseButton.LeftButton)
    assert "không có hệ tọa độ" in dialog.message.text()
