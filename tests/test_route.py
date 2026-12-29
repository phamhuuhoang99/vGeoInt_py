"""Đường cơ động: the search on made-up ground (no network), and the dialog with a stand-in for the script."""

import json
import math
from types import SimpleNamespace

import numpy as np
import pytest
from osgeo import osr
from qgis.core import QgsCoordinateReferenceSystem, QgsPointXY, QgsProject, QgsVectorLayer

from vgeoint.ai.scripts import route, terrain

SCALE, SIZE = 30, 60
X0, Y1 = 600000, 2320000


def ground(roads=(), dem=None):
    """60 x 60 cells of grass, on which the tests put what they need."""
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32648)
    grid = SimpleNamespace(srs=srs, wkt=srs.ExportToWkt(), scale=SCALE, width=SIZE, height=SIZE,
                           transform=(X0, SCALE, 0, Y1, 0, -SCALE))
    return SimpleNamespace(grid=grid, dem=np.full((SIZE, SIZE), 10.0) if dem is None else dem,
                           cover=np.full((SIZE, SIZE), route.GRASS, np.uint8), water=np.zeros((SIZE, SIZE), np.float32),
                           roads=list(roads))


def at(column, row):
    return X0 + (column + 0.5) * SCALE, Y1 - (row + 0.5) * SCALE


def road(cells, kind="primary", name="Đường 1", bridge=False, first=0):
    return {"kind": kind, "name": name, "bridge": bridge, "nodes": list(range(first, first + len(cells))),
            "xy": [at(*c) for c in cells]}


def river(area, column=30, wide=2):
    area.water[:, column:column + wide] = 1
    area.cover[:, column:column + wide] = route.WATER
    return area


def cells_of(found):
    """(column, row) under the way, off the roads."""
    out = set()
    for s in found["sections"]:
        if s["kind"] == "ground":
            for a, b in zip(s["xy"], s["xy"][1:]):
                for t in np.linspace(0, 1, 50):
                    x, y = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
                    out.add((int((x - X0) / SCALE), int((Y1 - y) / SCALE)))
    return out


def find(area, a, b, mode="wheeled", slope=None):
    return route.find(area, mode, slope or route.MODES[mode]["slope"], at(*a), at(*b))


def test_open_ground_is_crossed_straight(window):
    found = find(ground(), (5, 5), (50, 38))
    straight = math.dist(at(5, 5), at(50, 38))
    assert straight - 1 <= found["length"] < straight * 1.03
    assert found["seconds"] == pytest.approx(found["length"] / (12 / 3.6), rel=0.01)
    assert found["road"] == 0 and found["bridges"] == 0 and found["gaps"] == [0, 0]
    # Back to degrees at the right place
    to = osr.CoordinateTransformation(terrain.wgs84(), ground().grid.srs)
    x, y, _ = to.TransformPoint(*found["sections"][0]["points"][0])
    assert math.dist((x, y), at(5, 5)) < 0.1


def test_a_river_is_crossed_on_the_bridge_only(window):
    area = river(ground())
    with pytest.raises(RuntimeError, match="Không có lối đi"):
        find(area, (10, 10), (50, 10))
    area.roads = [road([(20, 50), (28, 50)], first=0), road([(28, 50), (33, 50)], bridge=True, name="Cầu A", first=1),
                  road([(33, 50), (45, 50)], first=2)]
    found = find(area, (10, 10), (50, 10))
    assert found["bridges"] == 1 and [s["name"] for s in found["sections"] if s["kind"] == "bridge"] == ["Cầu A"]
    assert not any(c in (30, 31) for c, _ in cells_of(found))
    # On foot too: the river is not waded
    assert find(area, (10, 10), (50, 10), "foot")["bridges"] == 1


def test_roads_on_both_banks_are_not_a_bridge(window):
    area = river(ground(), wide=1)
    area.roads = [road([(29, r) for r in range(5, 55)], first=0), road([(31, r) for r in range(5, 55)], first=100)]
    with pytest.raises(RuntimeError, match="Không có lối đi"):
        find(area, (29, 10), (31, 10))
    # A river that runs diagonally does not leak between two cells that touch by a corner
    area = ground()
    for i in range(SIZE):
        area.water[i, i] = 1
    with pytest.raises(RuntimeError, match="Không có lối đi"):
        find(area, (40, 10), (10, 40))


def test_a_road_is_worth_a_detour(window):
    around = road([(5, 30), (5, 20), (55, 20), (55, 30)])
    found = find(ground([around]), (5, 30), (55, 30))
    assert found["road"] > 0.95 * found["length"] and found["length"] > 1.3 * math.dist(at(5, 30), at(55, 30))
    assert find(ground([around]), (5, 30), (55, 30), "foot")["road"] < 0.2 * found["length"]  # but not on foot
    path = road([(5, 30), (55, 30)], kind="path")  # vehicles do not use paths
    assert find(ground([path]), (5, 30), (55, 30))["road"] == 0
    assert find(ground([path]), (5, 30), (55, 30), "foot")["road"] >= 0


def test_steep_ground_and_woods(window):
    rows, columns = np.mgrid[0:SIZE, 0:SIZE]
    ridge = 80 * np.exp(-((columns - 30) / 6.0) ** 2) * (rows < 45)  # a ridge with a gap at the south
    area = ground(dem=10 + ridge)
    found = find(area, (8, 10), (52, 10))
    assert max(r for _, r in cells_of(found)) >= 44 and found["slope"] <= 15
    assert find(area, (8, 10), (52, 10), "foot")["length"] < found["length"]  # straight over
    woods = ground()
    woods.cover[:50, 30] = route.TREES
    assert max(r for _, r in cells_of(find(woods, (20, 10), (40, 10)))) >= 50
    assert max(r for _, r in cells_of(find(woods, (20, 10), (40, 10), "tracked"))) < 15


def test_points_in_closed_places(window):
    area = ground([road([(5, 10), (55, 10)])])
    area.cover[:, :] = route.TREES
    found = find(area, (10, 13), (50, 10))  # a wood, 90 m from the road
    assert found["gaps"][0] == pytest.approx(90, abs=31) and found["gaps"][1] == 0
    # On foot the wood is open: the way goes to the point itself, however slow that is
    rows = np.mgrid[0:SIZE, 0:SIZE][0]
    hill = ground([road([(5, 10), (55, 10)])], dem=np.maximum(0, rows - 10) * 18.0)
    hill.cover[:, :] = route.TREES
    assert find(hill, (10, 10), (50, 20), "foot")["gaps"] == [0, 0]
    with pytest.raises(RuntimeError, match="Điểm đến"):
        find(area, (10, 10), (50, 40))  # 900 m from it
    with pytest.raises(RuntimeError, match="Điểm xuất phát nằm trên mặt nước"):
        find(river(ground(), 10, 45), (32, 10), (5, 10))
    # Near the bank: from the bank
    assert find(river(ground()), (30, 10), (5, 10))["gaps"][0] <= 60


def test_cover_and_queries():
    fine = np.full((6, 6), route.CROPS, np.uint8)
    fine[:3, :3] = route.TREES
    fine[0, 3:6] = route.WATER  # a third of the cell
    fine[3:, 3:] = 0  # open sea
    cover, water = route.summarize_cover(fine)
    assert cover.tolist() == [[route.TREES, route.CROPS], [route.CROPS, route.WATER]]
    assert water[0, 1] == pytest.approx(1 / 3) and water[1, 1] == 1 and water[0, 0] == 0
    assert "residential" in route.road_query((1, 2, 3, 4), 1000) and "footway" not in route.road_query((1, 2, 3, 4), 1000)
    assert "residential" not in route.road_query((1, 2, 3, 4), 2000) and "(2.00000,1.00000,4.00000,3.00000)" in route.road_query(
        (1, 2, 3, 4), 100)
    with pytest.raises(RuntimeError, match="tối đa 60 km"):
        route.region_of((105, 21), (106, 21))
    with pytest.raises(RuntimeError, match="trùng nhau"):
        route.region_of((105, 21), (105, 21))


def test_private_roads_are_left_out():
    def way(tags, n=2):
        return {"type": "way", "tags": {"highway": "primary_link", **tags}, "nodes": list(range(n)),
                "geometry": [{"lon": 105 + i / 100, "lat": 21} for i in range(n)]}

    ways = route.clean_roads([way({"bridge": "yes", "name": "Cầu"}), way({"access": "private"}), way({"bridge": "no"})],
                             ground().grid)
    assert [(w["kind"], w["bridge"]) for w in ways] == [("primary", True), ("primary", False)] and len(ways[0]["xy"]) == 2


def test_the_data_are_downloaded_once(tmp_path, monkeypatch):
    calls = []

    def heights(bbox, grid):
        calls.append("dem")
        return np.full((grid.height, grid.width), 5, np.float32), None

    def cover(bbox, grid):
        calls.append("cover")
        return np.full((grid.height, grid.width), route.GRASS, np.uint8), np.zeros((grid.height, grid.width), np.float32)

    monkeypatch.setattr(route.terrain, "copernicus", heights)
    monkeypatch.setattr(route, "land_cover", cover)
    monkeypatch.setattr(route, "download_roads", lambda query: calls.append("roads"))  # no answer
    a, b = (105.50, 21.00), (105.55, 21.03)
    area = route.load_area(str(tmp_path), a, b)
    assert calls == ["dem", "cover", "roads"] and area.roads is None
    monkeypatch.setattr(route, "download_roads", lambda query: calls.append("roads") or [])
    assert route.load_area(str(tmp_path), a, b).roads == [] and calls[3:] == ["roads"]  # only what was missing
    again = route.load_area(str(tmp_path), a, b)
    assert len(calls) == 4 and again.dem.mean() == 5 and again.cover.shape == again.dem.shape
    route.load_area(str(tmp_path), a, (105.80, 21.03))  # elsewhere
    assert calls[4:] == ["dem", "cover", "roads"]


# -------------------------------------------------------------------- dialog
A, B = (105.8542, 21.0285), (105.8850, 21.0450)


def answer(**changes):
    return {"kind": "route", "mode": "wheeled", "max_slope": 15, "length": 4600, "seconds": 415, "road": 4000, "bridges": 1,
            "slope": 4.2, "roads_known": True, "scale": 30, "gaps": [0, 120], "sections": [
                {"kind": "ground", "name": "đồng cỏ", "slope": 4.2, "length": 600, "seconds": 180,
                 "xy": [[588761, 2325539], [589300, 2325900]], "points": [A, [105.8594, 21.0318]]},
                {"kind": "bridge", "name": "Cầu Chương Dương", "class": "primary", "length": 4000, "seconds": 235,
                 "xy": [[589300, 2325900], [591950, 2327380]], "points": [[105.8594, 21.0318], B]}], **changes}


class FakeRunner:
    """Keeps the arguments; the tests end the run themselves."""

    made = []

    def __init__(self, parent=None, env=None):
        signal = SimpleNamespace
        self.handlers = {}
        for name in ("output_line", "event_received", "finished"):
            setattr(self, name, signal(connect=lambda f, n=name: self.handlers.__setitem__(n, f)))
        self.running = False
        FakeRunner.made.append(self)

    def start_script(self, script, args):
        self.args, self.running = args, True

    def is_running(self):
        return self.running

    def kill(self):
        self.running = False
        self.handlers["finished"](1, True)

    def deleteLater(self):
        pass

    def end(self, folder, found=None, error=""):
        self.running = False
        if found is None:
            self.handlers["output_line"](f"[10:00:00] [ERROR] {error}")
            self.handlers["finished"](1, False)
            return
        (folder / "route.json").write_text(json.dumps(found), encoding="utf-8")
        self.handlers["event_received"]({"type": "progress", "value": 65, "message": "đường: tìm lối đi"})
        self.handlers["event_received"]({"type": "result", "route": str(folder / "route.json")})
        self.handlers["finished"](0, False)


@pytest.fixture
def dialog(window, monkeypatch):
    from vgeoint.app.dialogs import _map_run
    from vgeoint.app.dialogs import route as module
    from vgeoint.common.utils import settings

    settings().remove("Route")
    FakeRunner.made = []
    monkeypatch.setattr(_map_run, "ScriptRunner", FakeRunner)
    before = window.map_canvas.mapSettings().destinationCrs()
    window.map_canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
    d = module.RouteDialog(window, window.map_canvas, window.layer_tree_view)
    d.show()
    yield d
    d.close()
    QgsProject.instance().clear()
    window.map_canvas.setDestinationCrs(before)
    settings().remove("Route")


def _click(d, *points):
    from qgis.PyQt.QtCore import Qt

    from vgeoint.app import coordinates as cd

    for p in points:
        x, y = cd.convert(*p, cd.geographic(), QgsCoordinateReferenceSystem("EPSG:3857"))
        d.clicks.tool.canvasClicked.emit(QgsPointXY(x, y), Qt.MouseButton.LeftButton)


def _layers():
    return {lyr.customProperty("vgeoint/route"): lyr for lyr in QgsProject.instance().mapLayers().values()}


def test_two_clicks_give_the_way(dialog, window, tmp_path):
    before = dialog.clicks.previous
    assert dialog.clicks.active() and "điểm xuất phát" in dialog.pick_btn.text()
    dialog.pick_btn.click()  # it is on already: people press it to begin
    assert dialog.clicks.active()
    _click(dialog, A)
    assert "điểm đến" in dialog.pick_btn.text() and _layers()["diem"].featureCount() == 1 and FakeRunner.made == []
    _click(dialog, B)
    assert window.map_canvas.mapTool() is before and dialog.progress_bar.isVisible()
    run = FakeRunner.made[-1]
    assert run.args[0].startswith("--start=105.85420") and run.args[1].startswith("--end=105.88500") and "wheeled" in run.args
    run.end(tmp_path, answer())
    text = dialog.message.text()
    assert "4,6 km, khoảng 7 phút" in text and "ngoài đường 600 m" in text and "1 cầu" in text and "điểm đến còn cách 120 m" in text
    layer = _layers()["duong"]
    assert [f["loai"] for f in layer.getFeatures()] == ["Ngoài đường", "Cầu"] and layer.renderer().categoryIndexForValue("Cầu") == 1
    assert dialog.table.rowCount() == 2 and dialog.table.item(1, 1).text() == "Cầu Chương Dương"
    dialog.details_btn.click()
    assert dialog.details.isVisible()
    dialog._section_clicked(dialog.table.item(1, 0))
    dialog.pick_btn.click()  # two other points
    assert dialog.points == [] and _layers() == {} and dialog.clicks.active() and not dialog.save_btn.isEnabled()


def test_change_of_vehicle_computes_again(dialog, tmp_path, qtbot):
    dialog.mode_combo.setCurrentIndex(1)
    assert dialog.slope_spin.value() == 25 and FakeRunner.made == []  # nothing to compute yet
    _click(dialog, A, B)
    first = FakeRunner.made[-1]
    dialog.mode_combo.setCurrentIndex(2)
    dialog.slope_spin.setValue(30)
    qtbot.waitUntil(lambda: len(FakeRunner.made) == 2, timeout=3000)
    assert not first.running and FakeRunner.made[1].running and "Đang" in dialog.message.text()  # its end is not a failure
    assert FakeRunner.made[1].args[3] == "foot" and FakeRunner.made[1].args[5] == "30"
    assert FakeRunner.made[1].args[-1] == first.args[-1]  # the data are there already
    FakeRunner.made[1].end(tmp_path, answer(roads_known=False, road=0, bridges=0))
    assert "Chưa tải được đường sá" in dialog.message.text()


def test_says_what_is_wrong(dialog, tmp_path):
    _click(dialog, A, (107.5, 21.0))
    assert "tối đa 60 km" in dialog.message.text() and len(dialog.points) == 1 and dialog.clicks.active()
    _click(dialog, B)
    FakeRunner.made[-1].end(tmp_path, error="Không có lối đi giữa hai điểm")
    assert "Không có lối đi" in dialog.message.text() and "duong" not in _layers() and "hai điểm khác" in dialog.pick_btn.text()


def test_saving(dialog, tmp_path):
    _click(dialog, A, B)
    FakeRunner.made[-1].end(tmp_path, answer())
    for name in ("duong.kml", "duong.gpkg"):
        assert dialog.save(str(tmp_path / name))
        saved = QgsVectorLayer(str(tmp_path / name), "x", "ogr")
        assert saved.isValid() and saved.featureCount() == 2
    dialog.close()
    assert set(_layers()) == {"duong", "diem"}  # the way stays on the map


def test_real_script_name_exists():
    from vgeoint.app.dialogs.route import SCRIPT, duration

    assert (terrain.__file__.replace("terrain.py", SCRIPT)) == route.__file__
    assert duration(59) == "1 phút" and duration(3660) == "1 giờ 01 phút"


def test_goes_into_the_report(dialog, tmp_path):
    from vgeoint.app import report_sections

    assert not dialog.report_btn.isEnabled()
    _click(dialog, A, B)
    FakeRunner.made[-1].end(tmp_path, answer())
    dialog.close()  # the report is made from the map, not from the dialog
    [section] = report_sections.on_map()
    assert section.name == "Đường cơ động: 4,6 km, 7 phút" and "<" not in "".join(section.paragraphs)
    assert section.tables[0]["rows"][1][1:3] == ["Cầu", "Cầu Chương Dương"]
    assert set(section.figures[0]["layers"]) == {lyr.id() for lyr in _layers().values()}


def test_long_ways_are_shortened_in_the_report(dialog, tmp_path):
    def piece(kind, name, length):
        return {"kind": kind, "name": name, "length": length, "seconds": 70, "slope": 0, "xy": [], "points": [A, B]}

    _click(dialog, A, B)
    FakeRunner.made[-1].end(tmp_path, answer())
    dialog.route["sections"] = [piece("road", "Đường 1", 500), piece("road", "Đường 1", 500)]
    assert dialog.report_rows() == ([["1", "Đường có sẵn", "Đường 1", "1,0 km", "2 phút"]], False)
    dialog.route["sections"] = [p for i in range(20) for p in (piece("road", f"Phố {i}", 50), piece("road", f"Đường {i}", 900))]
    dialog.route["sections"].append(piece("bridge", "", 30))
    rows, shorter = dialog.report_rows()
    assert shorter and len(rows) == 21 and rows[-1][1:3] == ["Cầu", "(chưa có tên)"]
