"""Nhiều điểm đứng chân: the common view on made-up ground (no network), and the dialog with a stand-in for the script."""

import json
import math
from types import SimpleNamespace

import numpy as np
import pytest
from osgeo import gdal, osr
from qgis.core import QgsCoordinateReferenceSystem, QgsPointXY, QgsProject, QgsRasterLayer, QgsVectorLayer

from vgeoint.ai.scripts import posts, terrain

SCALE, SIZE = 30, 101
X0, Y1 = 600000, 2320000


def heights(tmp_path, a):
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32648)
    grid = SimpleNamespace(srs=srs, wkt=srs.ExportToWkt(), scale=SCALE, width=a.shape[1], height=a.shape[0],
                           transform=(X0, SCALE, 0, Y1, 0, -SCALE))
    path = str(tmp_path / "dem.tif")
    terrain.write_raster(path, a.astype(np.float32), grid, terrain.NODATA)
    return path


def degrees(column, row):
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32648)
    lon, lat, _ = osr.CoordinateTransformation(terrain._plain(srs), terrain.wgs84()).TransformPoint(
        X0 + (column + 0.5) * SCALE, Y1 - (row + 0.5) * SCALE)
    return lon, lat


def wall():
    a = np.full((SIZE, SIZE), 10.0)
    a[:, 50] = 200  # from north to south: nobody sees through it
    return a


def combine(tmp_path, a, spots, radius=1200):
    path = str(tmp_path / "seen.tif")
    found = posts.combine(heights(tmp_path, a), [degrees(*s) for s in spots], 2, 2, radius, path)
    return found, gdal.Open(path).ReadAsArray()


def test_flat_ground_is_seen_whole(window, tmp_path):
    found, a = combine(tmp_path, np.full((SIZE, SIZE), 10.0), [(50, 50)])
    assert found["percent"] == 100 and found["hidden"] == [] and found["hidden_ha"] == 0 and found["most"] == 1
    assert found["whole_ha"] == pytest.approx(math.pi * 1200 ** 2 / 1e4, rel=0.03)
    assert a[0, 0] == 0 and a[50, 50] == posts.HIDDEN + 1 and found["posts"][0]["ground"] == pytest.approx(10, abs=0.1)


def test_two_posts_cover_what_one_does_not(window, tmp_path):
    one, a = combine(tmp_path, wall(), [(40, 50)])
    assert a[50, 30] == 2 and a[50, 60] == posts.HIDDEN and one["percent"] < 90
    both, a = combine(tmp_path, wall(), [(40, 50), (60, 50)])
    assert a[50, 30] == 2 and a[50, 65] == 2 and both["percent"] > one["percent"] + 5
    assert a[50, 50] == posts.HIDDEN + 2  # the top of the wall is seen from both sides
    # What each alone sees, and twice the same post is worth nothing more
    twice, _ = combine(tmp_path, wall(), [(40, 50), (40, 50)])
    assert twice["percent"] == one["percent"] and [p["alone_ha"] for p in twice["posts"]] == [0, 0]
    assert all(p["alone_ha"] > 0.5 * p["seen_ha"] for p in both["posts"])


def test_counts_agree_with_each_post(window, tmp_path):
    rng = np.random.default_rng(1)
    a = 60 * np.sin(np.arange(SIZE) / 9)[:, None] * np.cos(np.arange(SIZE) / 7)[None] + rng.normal(0, 1, (SIZE, SIZE)) + 100
    spots = [(30, 30), (60, 45), (70, 75)]
    _, together = combine(tmp_path, a, spots)
    seen, near = np.zeros((SIZE, SIZE), int), np.zeros((SIZE, SIZE), bool)
    for spot in spots:
        _, one = combine(tmp_path, a, [spot])
        seen += one == 2
        near |= one > 0
    assert np.array_equal(together, np.where(near, seen + 1, 0)) and together.max() > 2


def test_hidden_places_from_large_to_small():
    a = np.zeros((60, 60), bool)
    a[5:25, 5:25] = True
    a[40:50, 40:50] = True
    a[0, 59] = True  # too small
    places = posts.hidden_places(a, 30)
    assert [p[2] for p in places] == [36.0, 9.0]
    assert 12 <= places[0][0] <= 17 and 12 <= places[0][1] <= 17 and a[places[1][0], places[1][1]]


def test_heights_are_downloaded_once(window, tmp_path, monkeypatch):
    calls = []

    def fake(bbox, grid):
        calls.append(bbox)
        return np.full((grid.height, grid.width), 5, np.float32), None

    monkeypatch.setattr(terrain, "copernicus", fake)
    near = [(105.33, 20.82)]
    path = posts.load_heights(str(tmp_path), near, 3000)
    assert posts.load_heights(str(tmp_path), [*near, (105.35, 20.83)], 3000) == path and len(calls) == 1
    posts.load_heights(str(tmp_path), [*near, (105.45, 20.83)], 3000)
    assert len(calls) == 2
    with pytest.raises(RuntimeError, match="quá xa"):
        posts.load_heights(str(tmp_path), [*near, (107.0, 20.83)], 3000)
    with pytest.raises(RuntimeError, match="Tối đa 20"):
        posts.check(near * 21, 3000)


# -------------------------------------------------------------------- dialog
A, B, C = (105.33, 20.82), (105.36, 20.85), (105.30, 20.80)


class FakeRunner:
    made = []

    def __init__(self, parent=None, env=None):
        self.handlers = {}
        for name in ("output_line", "event_received", "finished"):
            setattr(self, name, SimpleNamespace(connect=lambda f, n=name: self.handlers.__setitem__(n, f)))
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

    def points(self):
        return self.args[0].removeprefix("--points=").split(";")

    def fail(self, text):
        self.running = False
        self.handlers["output_line"](f"[10:00:00] [ERROR] {text}")
        self.handlers["finished"](1, False)

    def end(self, folder, hidden=((105.34, 20.81, 640.0), (105.31, 20.82, 5.5))):
        self.running = False
        n = len(self.points())
        raster = str(folder / (self.args[self.args.index("--name") + 1] + ".tif"))
        heights_like = gdal.GetDriverByName("GTiff").Create(raster, 20, 20, 1, gdal.GDT_Byte)
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(32648)
        heights_like.SetProjection(srs.ExportToWkt())
        heights_like.SetGeoTransform((534000, 300, 0, 2305000, 0, -300))
        heights_like.GetRasterBand(1).WriteArray(np.arange(400).reshape(20, 20).astype(np.uint8) % (n + 2))
        heights_like = None
        found = {"kind": "posts", "raster": raster, "most": n, "whole_ha": 7850.0, "percent": 45.2, "twice_percent": 12.0,
                 "hidden_ha": 4300.0, "hidden": [{"lon": x, "lat": y, "ha": ha} for x, y, ha in hidden],
                 "posts": [{"ground": 45.0, "seen_ha": 1000.0, "percent": 12.0, "alone_ha": 900.0 if i != 1 else 10.0}
                           for i in range(n)]}
        (folder / "posts.json").write_text(json.dumps(found), encoding="utf-8")
        self.handlers["event_received"]({"type": "result", "posts": str(folder / "posts.json")})
        self.handlers["finished"](0, False)


@pytest.fixture
def dialog(window, monkeypatch):
    from vgeoint.app.dialogs import _map_run
    from vgeoint.app.dialogs import posts as module
    from vgeoint.common.utils import settings

    settings().remove("Posts")
    FakeRunner.made = []
    monkeypatch.setattr(_map_run, "ScriptRunner", FakeRunner)
    before = window.map_canvas.mapSettings().destinationCrs()
    window.map_canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
    d = module.PostsDialog(window, window.map_canvas, window.layer_tree_view)
    d.show()
    yield d
    d.close()
    QgsProject.instance().clear()
    window.map_canvas.setDestinationCrs(before)
    settings().remove("Posts")


def _click(d, *points):
    from qgis.PyQt.QtCore import Qt

    from vgeoint.app import coordinates as cd

    for p in points:
        x, y = cd.convert(*p, cd.geographic(), QgsCoordinateReferenceSystem("EPSG:3857"))
        d.clicks.tool.canvasClicked.emit(QgsPointXY(x, y), Qt.MouseButton.LeftButton)


def _layers():
    return {lyr.customProperty("vgeoint/posts"): lyr for lyr in QgsProject.instance().mapLayers().values()}


def test_every_click_is_one_more_post(dialog, tmp_path):
    assert dialog.clicks.active()
    dialog.pick_btn.click()  # it is on already: people press it to begin
    assert dialog.clicks.active()
    _click(dialog, A)
    assert len(FakeRunner.made) == 1 and _layers()["diem"].featureCount() == 1 and dialog.progress_bar.isVisible()
    FakeRunner.made[0].end(tmp_path)
    assert "Nhìn thấy 45 %" in dialog.message.text() and "43,0 km²" in dialog.message.text() and "vung" in _layers()
    assert dialog.clicks.active() and "điểm 2" in dialog.pick_btn.text()  # goes on without another button
    _click(dialog, B)
    FakeRunner.made[1].end(tmp_path)
    assert "2 điểm nhìn thấy 45 %" in dialog.message.text() and "Điểm 2 gần như không thấy thêm" in dialog.message.text()
    assert dialog.post_table.rowCount() == 2 and dialog.hidden_table.item(0, 0).text() == "6,4 km²"
    order = [n.layer().customProperty("vgeoint/posts") for n in QgsProject.instance().layerTreeRoot().findLayers()]
    assert order == ["diem", "vung"]  # the posts above the raster
    assert len(_layers()["vung"].renderer().classes()) == 3


def test_fast_clicks_wait_for_the_heights(dialog, tmp_path):
    _click(dialog, A, B, C)
    assert len(FakeRunner.made) == 1 and FakeRunner.made[0].running  # not stopped while it loads the heights
    FakeRunner.made[0].end(tmp_path)
    assert len(FakeRunner.made) == 2 and len(FakeRunner.made[1].points()) == 3 and dialog.found is None
    assert FakeRunner.made[0].args[-1] == FakeRunner.made[1].args[-1]
    FakeRunner.made[1].end(tmp_path)
    assert dialog.post_table.rowCount() == 3


def test_removing_posts(dialog, tmp_path):
    _click(dialog, A, B)
    FakeRunner.made[-1].end(tmp_path)
    FakeRunner.made[-1].end(tmp_path)
    dialog.post_table.cellWidget(0, 3).click()
    assert len(dialog.points) == 1 and FakeRunner.made[-1].points()[0].startswith("105.36")
    FakeRunner.made[-1].end(tmp_path)
    dialog.undo_btn.click()
    assert dialog.points == [] and _layers() == {} and dialog.clicks.active() and not dialog.save_btn.isEnabled()
    _click(dialog, A)
    dialog.clear_btn.click()  # during a run
    assert _layers() == {} and not dialog.progress_bar.isVisible() and "điểm" in dialog.message.text()


def test_changes_and_failures(dialog, tmp_path, qtbot):
    _click(dialog, A)
    FakeRunner.made[-1].end(tmp_path)
    dialog.radius_spin.setValue(8)
    qtbot.waitUntil(lambda: len(FakeRunner.made) == 2, timeout=3000)
    assert "8000.0" in FakeRunner.made[1].args and dialog.found is not None  # the last result stays meanwhile
    FakeRunner.made[1].fail("Điểm 1 không có dữ liệu độ cao")
    assert "không có dữ liệu độ cao" in dialog.message.text() and dialog.found is None and "vung" not in _layers()
    _click(dialog, (107.5, 21.0))
    assert "quá xa" in dialog.message.text() and len(dialog.points) == 1


def test_saving(dialog, tmp_path):
    _click(dialog, A)
    FakeRunner.made[-1].end(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    for name in ("diem.kml", "diem.gpkg"):
        assert dialog.save(str(out / name))
        assert QgsVectorLayer(str(out / name), "x", "ogr").featureCount() == 3
    assert QgsRasterLayer(str(out / "diem_vung_thay.tif"), "x").isValid()
    assert _layers()["vung"].source().replace("\\", "/").endswith("out/diem_vung_thay.tif")
    dialog.close()
    assert set(_layers()) == {"vung", "diem"}  # they stay on the map


def test_real_script_name_exists():
    from vgeoint.app.dialogs.posts import SCRIPT, area

    assert terrain.__file__.replace("terrain.py", SCRIPT) == posts.__file__
    assert area(99.5) == "99,5 ha" and area(1550) == "15,5 km²"


def test_goes_into_the_report(dialog, tmp_path):
    from vgeoint.app import report_sections

    assert not dialog.report_btn.isEnabled()
    _click(dialog, A, B)
    FakeRunner.made[0].end(tmp_path)
    assert report_sections.on_map() == []  # of one post only
    FakeRunner.made[1].end(tmp_path)
    [section] = report_sections.on_map()
    posts_table, hidden = section.tables
    assert section.name == "Nhiều điểm đứng chân: 2 điểm" and "5,0 km" in section.paragraphs[0] and "<" not in section.paragraphs[0]
    assert posts_table["rows"][0][1] == "20°49'12.00\" B" and len(hidden["rows"]) == 2
    assert set(section.figures[0]["layers"]) == {lyr.id() for lyr in _layers().values()}
    dialog.report_btn.click()
    report = dialog.report_dialog
    assert [s.key for s in report.checked_sections()] == ["posts.py"] and report.checked_layers() == []
    report.close()
