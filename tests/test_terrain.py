"""Phân tích địa hình: heights, slope, contours, ground seen, profile, without the network; dialog and map."""

import json
import math
from types import SimpleNamespace

import numpy as np
import pytest

REGION = (108.0, 16.0, 108.06, 16.05)


@pytest.fixture
def boxes(monkeypatch):
    from qgis.PyQt.QtWidgets import QMessageBox

    calls = []
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda parent, title, text, *a, _k=kind: calls.append((_k, text)))
    return calls


@pytest.fixture
def gdal_errors():
    """As in the script's own process; put back for the other tests."""
    from osgeo import gdal

    before = gdal.GetUseExceptions()
    gdal.UseExceptions()
    yield
    if not before:
        gdal.DontUseExceptions()


def ridge(grid):
    """A plain at 10 m, a north-south wall of 100 m in the middle, the sea on the western tenth."""
    dem = np.full((grid.height, grid.width), 10, np.float32)
    dem[:, grid.width // 2 - 1:grid.width // 2 + 2] = 100
    dem[:, :grid.width // 10] = 0
    return dem


def _args(tmp_path, **changes):
    return SimpleNamespace(**{"region": ",".join(map(str, REGION)), "dem": None, "interval": 0, "output": str(tmp_path / "out"),
                              "view": None, "observer": 2.0, "target": 2.0, "radius": 1500.0, "name": None, **changes})


@pytest.fixture
def analysed(monkeypatch, tmp_path, gdal_errors):
    from vgeoint.ai.scripts import terrain

    monkeypatch.setattr(terrain, "copernicus", lambda bbox, grid: (ridge(grid), ridge(grid) == 0))
    terrain.run(_args(tmp_path))
    return tmp_path / "out"


def _read(folder):
    return json.loads((folder / "summary.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------- script
def test_region(analysed):
    from osgeo import gdal, ogr

    summary = _read(analysed)
    assert (summary["lowest"], summary["highest"], summary["interval"]) == (10, 100, 5)
    assert sum(s["percent"] for s in summary["slopes"]) == pytest.approx(100, abs=0.5)
    assert sum(s["ha"] for s in summary["slopes"]) == pytest.approx(summary["land_ha"], abs=0.5)
    assert summary["slopes"][0]["percent"] > 90  # the plain
    slope = gdal.Open(str(analysed / "slope.tif")).ReadAsArray()
    assert (slope[:, 0] == -9999).all()  # the sea is not flat land
    contours = ogr.Open(str(analysed / "contours.gpkg"))
    levels = {f["do_cao"]: f["chinh"] for f in contours.GetLayer(0)}
    assert levels[50] == 1 and levels[55] == 0 and levels[25] == 1


def test_slope_of_a_plane(monkeypatch, tmp_path, gdal_errors):
    """20 % everywhere: 11.3 degrees, one class."""
    from vgeoint.ai.scripts import terrain

    def plane(bbox, grid):
        return (np.tile(np.arange(grid.width) * 6.0 + 1, (grid.height, 1)).astype(np.float32),
                np.zeros((grid.height, grid.width), bool))

    monkeypatch.setattr(terrain, "copernicus", plane)
    terrain.run(_args(tmp_path))
    summary = _read(tmp_path / "out")
    assert summary["mean_slope"] == pytest.approx(math.degrees(math.atan(0.2)), abs=0.1)
    assert [s["percent"] for s in summary["slopes"]] == [0, 0, 100, 0, 0, 0]


def _west_of_wall(folder):
    from osgeo import gdal

    ds = gdal.Open(str(folder / "dem.tif"))
    t = ds.GetGeoTransform()
    return ds, t[0] + t[1] * (ds.RasterXSize // 2 - 20.5), t[3] + t[5] * (ds.RasterYSize // 2 + 0.5)


def test_wall_hides_the_ground_behind(analysed):
    from osgeo import gdal, ogr
    from vgeoint.ai.scripts import terrain

    ds, x, y = _west_of_wall(analysed)
    terrain.view(_args(analysed.parent, view=f"{x},{y}"))
    terrain.view(_args(analysed.parent, view=f"{x},{y}", observer=400.0, name="Tháp"))
    low, high = _read(analysed)["views"]
    assert low["name"] == "Điểm 1" and high["name"] == "Tháp" and low["ground"] == 10
    assert 50 < low["percent"] < 90 and high["percent"] > low["percent"] + 10
    seen = gdal.Open(str(analysed / low["raster"]))
    a, t = seen.ReadAsArray(), seen.GetGeoTransform()
    row = int((y - t[3]) / t[5])
    column = int((x - t[0]) / t[1])
    assert (a[row, column - 10:column + 19] == terrain.VISIBLE).all()
    assert (a[row, column + 24:column + 40] == terrain.HIDDEN).all()
    assert a[0, 0] == 0  # outside the circle
    assert not low["cut"]
    point = ogr.Open(str(analysed / low["point"]))
    assert point.GetLayer(0).GetNextFeature()["ten"] == "Điểm 1"


def test_view_cut_by_the_region_and_outside(analysed):
    from vgeoint.ai.scripts import terrain

    _, x, y = _west_of_wall(analysed)
    terrain.view(_args(analysed.parent, view=f"{x},{y}", radius=20000.0))
    assert _read(analysed)["views"][0]["cut"]
    with pytest.raises(RuntimeError, match="nằm ngoài"):
        terrain.view(_args(analysed.parent, view=f"{x + 1e6},{y}"))


def test_profile_and_sight(analysed):
    from vgeoint.ai.scripts import terrain

    ds, x, y = _west_of_wall(analysed)
    distances, heights = terrain.profile(ds, [(x, y), (x + 1200, y)])
    assert distances[-1] == 1200 and heights[0] == 10 and np.nanmax(heights) == 100
    assert terrain.climb(heights) == (90, 90)
    line, obstacle = terrain.sight(distances, heights, 2, 2)
    assert 500 < distances[obstacle] < 630
    assert terrain.sight(distances, heights, 200, 200)[1] is None
    _, outside = terrain.profile(ds, [(x, y), (x + 1e5, y)])
    assert np.isnan(outside[-1]) and not np.isnan(outside[0])


def test_earth_curvature_hides_a_distant_boat():
    """Over a flat sea, eyes at 2 m and target at 2 m: the horizon is met near 11 km with this refraction."""
    from vgeoint.ai.scripts import terrain

    for km, seen in ((10, True), (12, False)):
        distances = np.linspace(0, km * 1000, 400)
        assert (terrain.sight(distances, np.zeros(400), 2, 2)[1] is None) == seen


def test_own_raster(tmp_path, gdal_errors):
    """In degrees, with a hole: the hole stays without height; a region elsewhere is refused."""
    from osgeo import gdal, osr
    from vgeoint.ai.scripts import terrain

    path = str(tmp_path / "dem.tif")
    ds = gdal.GetDriverByName("GTiff").Create(path, 120, 100, 1, gdal.GDT_Int16)
    ds.SetGeoTransform((108.0, 0.0005, 0, 16.05, 0, -0.0005))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    ds.SetProjection(srs.ExportToWkt())
    a = np.full((100, 120), 50, np.int16)
    a[40:60, 40:60] = -32768
    ds.GetRasterBand(1).SetNoDataValue(-32768)
    ds.GetRasterBand(1).WriteArray(a)
    ds = None
    terrain.run(_args(tmp_path, dem=path))
    summary = _read(tmp_path / "out")
    assert 50 < summary["scale"] < 60 and summary["highest"] == summary["lowest"] == 50
    out = gdal.Open(str(tmp_path / "out" / "dem.tif")).ReadAsArray()
    assert out[out.shape[0] // 2, int(out.shape[1] * 0.42)] == -9999
    with pytest.raises(RuntimeError, match="không phủ"):
        terrain.run(_args(tmp_path, dem=path, region="107.0,16.0,107.05,16.05"))


def test_too_large_a_region(tmp_path):
    from vgeoint.ai.scripts import terrain

    with pytest.raises(RuntimeError, match="quá lớn"):
        terrain.run(_args(tmp_path, region="107,15,109,16"))


# --------------------------------------------------------------------- dialog
@pytest.fixture
def dlg(window, tmp_path):
    from vgeoint.app.dialogs.terrain import TerrainDialog
    from vgeoint.common.minimize import add_minimize_button

    d = add_minimize_button(TerrainDialog(window, window.map_canvas, window.layer_tree_view))
    d.folder_edit.setText(str(tmp_path / "results"))
    d.show()
    return d


def _names():
    from qgis.core import QgsProject

    root = QgsProject.instance().layerTreeRoot()
    return {n.name(): n.itemVisibilityChecked() for n in root.findLayers()}


def _map_points(dlg, spots):
    from qgis.core import QgsCoordinateTransform, QgsPointXY, QgsProject

    t = QgsCoordinateTransform(dlg._heights_crs(), dlg.map_canvas.mapSettings().destinationCrs(), QgsProject.instance())
    return [t.transform(QgsPointXY(*s)) for s in spots]


def test_dialog_run_and_problems(dlg, boxes, monkeypatch):
    from qgis.core import QgsRectangle
    from vgeoint.app.dialogs import terrain as module

    started = []
    monkeypatch.setattr(module.ScriptRunner, "start_script", lambda self, script, args: started.append((script, args)))
    assert not dlg.pick_btn.isEnabled() and not dlg.line_btn.isEnabled() and not dlg.save_profile_btn.isEnabled()
    dlg.source_combo.setCurrentIndex(1)
    dlg._run_clicked()
    assert "file độ cao" in boxes.pop()[1]
    dlg.source_combo.setCurrentIndex(0)
    dlg.extent_widget.setOutputExtentFromUser(QgsRectangle(107, 15, 109, 16), module.WGS84)
    dlg._run_clicked()
    assert "quá lớn" in boxes.pop()[1] and not started
    dlg.extent_widget.setOutputExtentFromUser(QgsRectangle(*REGION), module.WGS84)
    dlg._run_clicked()
    script, args = started[0]
    assert script == "terrain.py" and args[0] == "--region=108.000000,16.000000,108.060000,16.050000"
    dlg._errors = ["Khu vực không có đất liền"]
    dlg._on_finished(1, False)
    assert "không có đất liền" in boxes.pop()[1]


def test_dialog_results_on_the_map(dlg, boxes, analysed):
    from vgeoint.ai.scripts import terrain

    assert dlg.load_summary(str(analysed / "summary.json"))
    assert dlg.slope_table.rowCount() == 6 and dlg.slope_table.item(5, 1).text() == "trên 35°"
    dlg._show_clicked()
    assert _names() == {"Bóng địa hình": True, "Độ cao (m)": True, "Độ dốc (độ)": False, "Đường đồng mức 5 m": True}
    dlg._show_clicked()
    assert len(_names()) == 4  # not twice

    _, x, y = _west_of_wall(analysed)
    for observer in (2.0, 400.0):
        terrain.view(_args(analysed.parent, view=f"{x},{y}", observer=observer))
    dlg._viewing, dlg._result = True, {"summary": str(analysed / "summary.json"), "view": 1}
    dlg._on_finished(0, False)
    assert dlg.view_table.rowCount() == 2 and dlg.selected_view()["name"] == "Điểm 2"
    dlg.view_table.selectRow(0)
    dlg._show_view_clicked()
    names = _names()
    assert names["Nhìn thấy từ Điểm 1"] and names["Điểm 1"] and not names["Nhìn thấy từ Điểm 2"] and not names["Điểm 2"]
    assert names["Độ cao (m)"] and not boxes


def test_goes_into_the_report(dlg, boxes, analysed):
    from vgeoint.ai.scripts import terrain
    from vgeoint.app import report_sections

    _, x, y = _west_of_wall(analysed)
    terrain.view(_args(analysed.parent, view=f"{x},{y}", observer=2.0))
    assert dlg.load_summary(str(analysed / "summary.json"))
    dlg._show_clicked()
    [section] = report_sections.on_map()
    assert len(section.figures) == 1 and len(section.tables) == 2 and len(section.tables[0]["rows"]) == 6
    dlg.view_table.selectRow(0)
    dlg._show_view_clicked()
    [section] = report_sections.on_map()  # one result, with the view that is on the map now
    assert [f["title"] for f in section.figures] == ["Bản đồ địa hình", "Vùng nhìn thấy từ Điểm 1"]
    dlg.report_btn.click()
    assert dlg.report_dialog.section_list.count() == 1 and dlg.report_dialog.checked_layers() == []
    assert dlg.report_dialog.image_layer() is None  # the heights are not a satellite image
    report, sheet = dlg.report_dialog.make_report()
    assert sheet is None and not report.detection and len(report.sections[0].images) == 2
    dlg.report_dialog.close()


def test_dialog_picks_on_the_map(dlg, boxes, analysed, monkeypatch):
    from vgeoint.app.dialogs import terrain as module
    from vgeoint.app.maptools.pick import PickTool

    started = []
    monkeypatch.setattr(module.ScriptRunner, "start_script", lambda self, script, args: started.append(args))
    dlg.load_summary(str(analysed / "summary.json"))
    before = dlg.map_canvas.mapTool()
    _, x, y = _west_of_wall(analysed)

    dlg._pick_view()
    tool = dlg.map_canvas.mapTool()
    assert isinstance(tool, PickTool)
    tool.cancel()  # Escape
    assert dlg.map_canvas.mapTool() is before and dlg.isVisible() and not started

    dlg._pick_view()
    tool = dlg.map_canvas.mapTool()
    tool.points = _map_points(dlg, [(x, y)])
    tool._finish()
    assert dlg.map_canvas.mapTool() is before
    px, py = map(float, started[0][0].removeprefix("--view=").split(","))
    assert (px, py) == pytest.approx((x, y), abs=0.5) and started[0][-1] == str(analysed)

    dlg._pick_view()
    tool = dlg.map_canvas.mapTool()
    tool.points = _map_points(dlg, [(x + 5e4, y)])
    tool._finish()
    assert "nằm ngoài" in boxes.pop()[1] and len(started) == 1


def test_dialog_profile(dlg, boxes, analysed, tmp_path):
    dlg.load_summary(str(analysed / "summary.json"))
    _, x, y = _west_of_wall(analysed)
    dlg._pick_line()
    tool = dlg.map_canvas.mapTool()
    tool.points = _map_points(dlg, [(x, y), (x + 1200, y)])
    tool._finish()
    assert dlg.tabs.currentIndex() == 2 and "không nhìn thấy" in dlg.profile_label.text()
    dlg.observer_spin.setValue(300)
    dlg.target_spin.setValue(300)
    assert "<b>nhìn thấy</b>" in dlg.profile_label.text()
    dlg.set_line([(x, y), (x + 600, y), (x + 600, y + 600)])
    assert dlg.chart.line is None and "nhìn thấy" not in dlg.profile_label.text()
    assert dlg.save_profile(str(tmp_path / "p.csv")) and dlg.save_profile(str(tmp_path / "p.png"))
    rows = (tmp_path / "p.csv").read_text(encoding="utf-8-sig").splitlines()
    assert rows[0] == "khoang_cach_m,do_cao_m" and rows[1] == "0.0,10.0" and len(rows) > 30
    assert not dlg.chart.image().isNull() and not dlg.chart.grab().isNull() and not boxes
    dlg.load_summary(str(analysed / "summary.json"))
    assert dlg.chart.distances is None and not dlg.save_profile_btn.isEnabled()


def test_dialog_refuses_another_result(dlg, boxes, tmp_path):
    path = tmp_path / "summary.json"
    path.write_text('{"passes": []}', encoding="utf-8")
    assert not dlg.load_summary(str(path)) and dlg.summary is None
    assert "Không đọc được" in boxes[0][1]


def test_menu_action(window):
    from vgeoint.app.dialogs.terrain import TerrainDialog

    act = window.menu_bar_.terrain_act
    assert act in window.menu_bar_.tool_menu.actions() and not act.icon().isNull()
    act.trigger()
    window.findChildren(TerrainDialog)[-1].close()
