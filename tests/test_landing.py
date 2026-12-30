"""Bãi đáp trực thăng: the search on made-up ground (no network), and the dialog with a stand-in for the script."""

import json
import math
from types import SimpleNamespace

import numpy as np
import pytest
from osgeo import osr
from qgis.core import QgsCoordinateReferenceSystem, QgsPointXY, QgsProject

from vgeoint.ai.scripts import landing, route, sea_monitor, terrain

SIZE = 100  # cells of 30 m; 300 of 10 m
X0, Y1 = 600000, 2320000
CENTRE = (X0 + 1500, Y1 - 1500)


def ground(cover=route.TREES, roads=(), power=(), image=False):
    """3 x 3 km of forest, in which the tests make clearings."""
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32648)
    grid = SimpleNamespace(srs=srs, wkt=srs.ExportToWkt(), scale=30, width=SIZE, height=SIZE, transform=(X0, 30, 0, Y1, 0, -30))
    fine = (3 * SIZE, 3 * SIZE)
    return SimpleNamespace(grid=grid, dem=np.full((SIZE, SIZE), 10.0, np.float32), cover=np.full(fine, cover, np.uint8),
                           roads=list(roads), power=list(power), image={"path": "", "date": "01/12/2026"} if image else None,
                           blue=np.full(fine, 500, np.uint16), swir=np.full(fine, 2000, np.uint16), clear=np.ones(fine, bool))


def clearing(area, row, column, size, kind=route.GRASS):
    area.cover[row:row + size, column:column + size] = kind
    return area


def line(cells):
    return {"kind": "x", "name": "", "bridge": False, "nodes": list(range(len(cells))),
            "xy": [(X0 + 10 * c + 5, Y1 - 10 * r - 5) for r, c in cells]}


def find(area, diameter=50, slope=7, fields=True, radius=1.4):
    return landing.search(area, CENTRE, radius, diameter, slope, fields)


def test_a_clearing_must_be_wide_enough(window):
    area = clearing(clearing(ground(), 50, 100, 4), 100, 150, 16)
    [place], hectares, closed = find(area)
    x, y, _ = osr.CoordinateTransformation(terrain.wgs84(), area.grid.srs).TransformPoint(place["lon"], place["lat"])
    assert 150 <= (x - X0) / 10 < 166 and 100 <= (Y1 - y) / 10 < 116
    assert place["wide"] >= 100 and place["ground"] == "đồng cỏ" and place["slope"] == 0 and not place["checked"]
    assert closed == 0 and 0 < hectares < 2.6
    assert find(area, diameter=200)[0] == []
    assert find(area, radius=0.2)[0] == []


def test_steep_ground_fields_roads_and_power_lines(window):
    area = clearing(ground(), 100, 100, 60, route.CROPS)
    assert find(area)[0] and find(area, fields=False)[0] == []
    steep = clearing(ground(), 100, 100, 60)
    steep.dem += np.arange(SIZE)[None, :] * 30 * math.tan(math.radians(10))
    assert find(steep)[0] == [] and find(steep, slope=12)[0]
    crossed = clearing(ground(power=[line([(130, 0), (130, 299)])], roads=[line([(0, 130), (299, 130)])]), 100, 100, 60)
    for p in find(crossed)[0]:
        assert p["power"] >= landing.POWER_SIDE + 20 and p["road"] >= landing.ROAD_SIDE + 20


def test_open_sides(window):
    area = ground(route.GRASS)
    area.dem[:45] = 200  # a mountain in the north
    g = landing.Ground(area, 90, True)
    sides = dict(zip(landing.SIDES, landing.open_sides(g, 160, 150, 25)))
    assert not sides["Bắc"] and not sides["Đông Bắc"] and not sides["Tây Bắc"]
    assert sides["Nam"] and sides["Đông"] and sides["Tây"]
    # Trees need ten times their height
    area = clearing(ground(), 100, 100, 100)
    area.cover[100:200, :] = route.GRASS
    sides = dict(zip(landing.SIDES, landing.open_sides(landing.Ground(area, 90, True), 106, 150, 25)))
    assert sides["Đông"] and sides["Tây"] and not sides["Bắc"] and sides["Nam"]


def test_a_hole_in_the_forest_is_of_no_use(window):
    area = clearing(ground(), 140, 140, 10)
    places, hectares, closed = find(area)
    assert places == [] and closed == 1 and hectares > 0


def test_the_newest_image_corrects_the_old_land_cover(window):
    area = clearing(clearing(ground(image=True), 60, 60, 16, route.CROPS), 60, 200, 16, route.CROPS)
    assert len(find(area)[0]) == 2 and find(area)[0][0]["checked"]
    area.blue[60:76, 60:76] = 2500  # a factory by now
    [left], _, _ = find(area)
    assert left["lon"] > landing_lon(area, 180)
    area.swir[60:76, 200:216] = 700
    assert find(area)[0][0]["wet"] and find(area)[0][0]["score"] < left["score"]
    area.swir[60:76, 200:216] = 200  # flooded
    assert find(area)[0] == []
    area.clear[:] = False  # only clouds there: nothing is known
    assert len(find(area)[0]) == 2 and not find(area)[0][0]["checked"]


def landing_lon(area, column):
    return osr.CoordinateTransformation(area.grid.srs, terrain.wgs84()).TransformPoint(X0 + 10 * column, Y1 - 800)[0]


def test_the_newest_clear_image_is_taken(window, monkeypatch, tmp_path):
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    square = {"type": "Polygon", "coordinates": [[[100, 10], [110, 10], [110, 30], [100, 30], [100, 10]]]}

    def one(days, cloud):
        return now - timedelta(days=days), [{"id": str(days), "geometry": square, "properties": {"eo:cloud_cover": cloud}}]

    grid = route._finer(ground().grid)
    clear = {"5": 0.1, "30": 1.0, "200": 1.0}
    monkeypatch.setattr(sea_monitor, "find_passes", lambda *a: [one(200, 0), one(30, 2), one(5, 10)])
    monkeypatch.setattr(landing.yearly, "read_clear", lambda items, g: np.random.default_rng(1).random(
        (g.height, g.width)) < clear[items[0]["id"]])
    monkeypatch.setattr(sea_monitor, "read_many", lambda items, bands, g, offsets: [
        np.full((g.height, g.width), 700, np.float32) for _ in bands])
    image, _, _, seen = landing.newest_image((105, 20, 105.1, 20.1), grid, str(tmp_path))
    assert (now - timedelta(days=30)).astimezone(landing.fire.VN).strftime("%d/%m/%Y") == image["date"] and seen.all()
    monkeypatch.setattr(sea_monitor, "find_passes", lambda *a: [one(5, 50)])
    assert landing.newest_image((105, 20, 105.1, 20.1), grid, str(tmp_path)) is None


def test_ways_are_split():
    e = [{"type": "way", "nodes": [1, 2], "geometry": [{"lon": 105, "lat": 20}, {"lon": 105.01, "lat": 20}], "tags": t}
         for t in ({"highway": "primary", "name": "QL6"}, {"power": "line", "voltage": "220000"})]
    roads, power = landing.split_ways(e, ground().grid)
    assert [r["name"] for r in roads] == ["QL6"] and len(power) == 1 and len(power[0]["xy"]) == 2


# ----------------------------------------------------------------------- dialog
HERE = (105.34, 20.82)


def answer(count=2, image=None, ways=True):
    place = {"lat": 20.83, "wide": 107, "slope": 0.7, "ground": "đồng cỏ", "wet": False, "checked": True, "height": 25,
             "road": 106, "power": None, "distance": 1707, "score": 88}
    return {"centre": HERE, "radius": 5, "diameter": 50, "max_slope": 7, "fields": True, "ways_known": ways, "image": image,
            "hectares": 10, "closed": 3, "places": [{**place, "lon": 105.33 + 0.01 * i, "sides": [True] * 7 + [i == 0],
                                                     "wet": i == 1} for i in range(count)]}


@pytest.fixture
def dialog(window, monkeypatch, tmp_path):
    from vgeoint.app.dialogs import landing as module
    from vgeoint.common.utils import settings

    settings().remove("Landing")
    before = window.map_canvas.mapSettings().destinationCrs()
    window.map_canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
    d = module.LandingDialog(window, window.map_canvas, window.layer_tree_view)
    d.runs = []
    monkeypatch.setattr(d, "_start", lambda args, text: d.runs.append(args))

    def end(found):
        path = tmp_path / "landing.json"
        path.write_text(json.dumps(found), encoding="utf-8")
        d.load(str(path))

    d.end = end
    d.show()
    yield d
    d.close()
    QgsProject.instance().clear()
    window.map_canvas.setDestinationCrs(before)
    settings().remove("Landing")


def click(d, lon, lat):
    from qgis.PyQt.QtCore import Qt

    from vgeoint.app import coordinates as cd

    x, y = cd.convert(lon, lat, cd.geographic(), QgsCoordinateReferenceSystem("EPSG:3857"))
    d.clicks.tool.canvasClicked.emit(QgsPointXY(x, y), Qt.MouseButton.LeftButton)


def layers():
    return {lyr.customProperty("vgeoint/landing"): lyr for lyr in QgsProject.instance().mapLayers().values()}


def test_one_click_gives_the_places(dialog):
    assert dialog.clicks.active() and not dialog.report_btn.isEnabled() and not dialog.save_btn.isEnabled()
    click(dialog, *HERE)
    assert dialog.runs[0][0] == "--centre=105.3400000,20.8200000" and "--fields" in dialog.runs[0]
    assert not dialog.clicks.active() and set(layers()) == {"vung"} and not dialog.report_btn.isEnabled()
    dialog.end(answer())
    assert set(layers()) == {"vung", "vong", "huong", "bai"} and dialog.report_btn.isEnabled()
    root = QgsProject.instance().layerTreeRoot()
    assert [g.name() for g in root.findGroups()] == ["Bãi đáp trực thăng"] and len(root.findGroups()[0].findLayers()) == 4
    assert [dialog.table.item(r, 5).text() for r in (0, 1)] == ["mọi phía", "B, ĐB, Đ, ĐN, N, TN, T"]
    assert dialog.table.item(1, 4).text() == "đồng cỏ, ướt"
    assert "Không có ảnh mới" in dialog.message.text()
    dialog._place_clicked(dialog.table.item(1, 0))

    # Another place, or other limits: what was there goes away
    dialog.size_spin.setValue(80)
    dialog.compute()
    assert "80" in dialog.runs[-1] and not dialog.report_btn.isEnabled() and dialog.table.rowCount() == 0
    dialog.end(answer(0))
    assert "Không có bãi nào" in dialog.message.text() and "3 chỗ" in dialog.message.text() and not dialog.save_btn.isEnabled()
    dialog.close()
    assert not layers() and not root.findGroups()


def test_the_image_is_under_the_places(dialog, tmp_path):
    grid = route._finer(ground().grid)
    path = str(tmp_path / "anh.tif")
    sea_monitor.write_picture(path, [np.full((grid.height, grid.width), 90, np.uint8)] * 3, grid)
    click(dialog, *HERE)
    dialog.end(answer(image={"path": path, "date": "28/12/2026"}, ways=False))
    [group] = QgsProject.instance().layerTreeRoot().findGroups()
    assert group.children()[-1].name() == "Ảnh Sentinel-2 28/12/2026" and "28/12/2026" in dialog.message.text()
    assert "đường dây điện" in dialog.message.text()


def test_saves_and_reports(dialog, tmp_path):
    from qgis.core import QgsVectorLayer

    from vgeoint.app import report_sections

    click(dialog, *HERE)
    dialog.end(answer())
    for name in ("bai.kml", "bai.gpkg"):
        assert dialog.save(str(tmp_path / name))
        assert QgsVectorLayer(str(tmp_path / name), "x", "ogr").featureCount() == 2
    dialog.close()  # the report is made from the map, not from the dialog
    [section] = report_sections.on_map()
    assert section.name == "Bãi đáp trực thăng: 2 bãi" and "<" not in "".join(section.paragraphs)
    assert len(section.tables[0]["rows"]) == 2 and len(section.tables[0]["headers"]) == len(section.tables[0]["widths"])
    assert report_sections.of_a_tool(layers()["bai"])


def test_settings_are_kept(dialog, window):
    from vgeoint.app.dialogs.landing import LandingDialog

    dialog.slope_spin.setValue(9)
    dialog.fields_check.setChecked(False)
    dialog.close()
    again = LandingDialog(window, window.map_canvas, window.layer_tree_view)
    assert again.slope_spin.value() == 9 and not again.fields_check.isChecked()
    again.close()
