"""Giám sát biển: detectors on synthetic images, comparison of the passes, dialog, link with Lập báo cáo tin."""

import json
import sys
import textwrap

import cv2
import numpy as np
import pytest


def _ship(shape, x, y, length, width, angle):
    """Mask of a ship: centre and size in pixels."""
    mask = np.zeros(shape, np.uint8)
    cv2.fillPoly(mask, [cv2.boxPoints(((x, y), (length, width), angle)).round().astype(np.int32)], 1)
    return mask > 0


@pytest.fixture
def rng():
    return np.random.default_rng(5)


# ------------------------------------------------------------------- detectors
def test_radar_detector(rng):
    from vgeoint.ai.scripts import sea_detect as sd

    shape = (400, 400)
    vv = (0.02 * rng.gamma(4, 1 / 4, shape)).astype(np.float32)  # speckle
    vh = (0.004 * rng.gamma(4, 1 / 4, shape)).astype(np.float32)
    vv[:, 200:] *= 4  # rougher water on one side: the threshold is local
    vh[:, 200:] *= 4
    for x, y, angle in ((80, 100, 20), (300, 250, 100)):
        hull = _ship(shape, x, y, 20, 3, angle)
        vv[hull] = 8
        vh[hull] = 1
    sea = np.ones(shape, bool)
    sea[350:] = False
    vv[370:380, 100:110] = 50  # on land
    ships = [s for s in sd.detect_sar(vv, vh, sea) if sd.is_ship_sar(s)]
    assert len(ships) == 2
    ships.sort(key=lambda s: s["x"])
    assert ships[0]["x"] == pytest.approx(80, abs=2) and ships[0]["y"] == pytest.approx(100, abs=2)
    assert ships[1]["x"] == pytest.approx(300, abs=2) and ships[1]["y"] == pytest.approx(250, abs=2)
    assert all(150 < s["length_m"] < 260 for s in ships)


def test_rafts_are_told_from_ships_at_anchor(rng):
    from vgeoint.ai.scripts import sea_detect as sd

    shape = (500, 1000)
    vv, vh = (0.02 * rng.gamma(4, 1 / 4, shape).astype(np.float32) for _ in range(2))
    for y in range(100, 400, 14):  # rafts: 50 per km2
        for x in range(100, 400, 14):
            vv[y:y + 2, x:x + 2] = vh[y:y + 2, x:x + 2] = 0.3
    for x in range(650, 851, 40):  # 24 ships of 100 m at anchor on 1 km2
        for y in range(180, 301, 40):
            hull = _ship(shape, x, y, 12, 3, 30)
            vv[hull] = vh[hull] = 3
    hull = _ship(shape, 250, 250, 20, 3, 0)  # an object between the rafts
    vv[hull] = vh[hull] = 3
    sea = np.ones(shape, bool)
    found = sd.detect_sar(vv, vh, sea)
    rafts = sd.raft_area(vv, vh, sea, found)
    long = [d for d in found if sd.is_ship_sar(d) and d["length_m"] >= 60]
    assert sum(not rafts[int(d["y"]), int(d["x"])] for d in long) == 24
    assert rafts[250, 250] and rafts[120:380, 120:380].mean() > 0.95 and not rafts[:, 550:].any()


def test_optical_detector_ignores_round_clouds(rng):
    from vgeoint.ai.scripts import sea_detect as sd

    shape = (300, 300)
    b04, b08 = (rng.normal(m, 12, shape).astype(np.float32) for m in (400, 200))
    ship = _ship(shape, 80, 90, 22, 3, 30)
    b04[ship], b08[ship] = 3000, 2800
    yy, xx = np.mgrid[:300, :300]
    cloud = 2500 * np.exp(-((xx - 200) ** 2 + (yy - 200) ** 2) / 60)
    b04, b08 = b04 + cloud, b08 + cloud
    found = sd.optical_candidates(b04.astype(np.float32), b08.astype(np.float32), np.ones(shape, bool))
    assert len(found) == 2  # both are bright objects
    ships = [s for s in found if sd.is_ship_optical(s)]
    assert len(ships) == 1 and ships[0]["x"] == pytest.approx(80, abs=2)


def test_clear_water():
    """A ship classed as cloud stays visible; a large cloud and sun glint are hidden."""
    from vgeoint.ai.scripts import sea_monitor as sm

    scl, b08 = np.full((600, 600), 6, np.uint8), np.full((600, 600), 150, np.float32)
    inside = np.ones((600, 600), bool)
    scl[100:110, 100:130] = 9  # ship with its halo
    b08[103:107, 103:127] = 5000
    scl[300:400, 50:150] = 9
    b08[:, 450:] = 900
    clear, bright = sm.clear_water(scl, b08, inside)
    assert clear[105, 115] and not clear[350, 100] and not clear[300, 550] and clear[250, 250]
    assert bright


def test_optical_day_with_glitter_is_not_used(monkeypatch):
    from types import SimpleNamespace

    from vgeoint.ai.scripts import sea_monitor as sm

    grid = SimpleNamespace(height=500, width=500)
    sea = np.ones((500, 500), bool)

    def read_many(items, requests, grid, offsets=None):
        return [np.full((500, 500), 6 if name == "SCL" else 200, np.float32) for name, *_ in requests]

    monkeypatch.setattr(sm, "read_many", read_many)
    ship = {"box_m": 250, "length_m": 222, "width_m": 50, "contrast": 60, "fill": 0.75, "sharp": 0.4}
    monkeypatch.setattr(sm.sea_detect, "optical_candidates", lambda *a: [ship] * 3)
    ships, picture, cover, visible, reason = sm.analyse("s2", [{"properties": {}}], grid, sea)
    assert (len(ships), len(picture), cover, visible, reason) == (3, 3, 1, 1, "")
    monkeypatch.setattr(sm.sea_detect, "optical_candidates", lambda *a: [ship] * 60)  # on 25 km2
    ships, picture, *_, reason = sm.analyse("s2", [{"properties": {}}], grid, sea)
    assert ships == [] and len(picture) == 3 and "lóa nắng" in reason


def test_detectors_on_empty_input():
    from vgeoint.ai.scripts import sea_detect as sd

    zero, none = np.zeros((50, 50), np.float32), np.zeros((50, 50), bool)
    assert sd.detect_sar(zero, zero, none) == [] and sd.optical_candidates(zero, zero, none) == []


# ------------------------------------------------------------------ comparison
def _pass(sensor, positions, reason=""):
    return {"sensor": sensor, "reason": reason, "ships": [{"easting": float(x), "northing": float(y)} for x, y in positions]}


def test_compare_passes_of_the_same_sensor():
    from vgeoint.ai.scripts import sea_monitor as sm

    passes = [_pass("s1", [(0, 0), (5000, 0)]), _pass("s2", [(0, 0)]), _pass("s1", [], "nhiều mây"),
              _pass("s1", [(200, 100), (9000, 0), (12000, 0)])]
    sm.mark_fixed(passes)
    sm.compare(passes)
    assert [p["new"] for p in passes] == [None, None, None, 2]  # not compared with s2 nor with the unusable pass
    assert (passes[3]["stayed"], passes[3]["gone"]) == (1, 1)


def test_match_uses_each_ship_once():
    from vgeoint.ai.scripts import sea_monitor as sm

    before = _pass("s1", [(0, 0)])["ships"]
    after = _pass("s1", [(300, 0), (100, 0)])["ships"]
    assert sm.match(before, after) == [(0, 1)]
    assert sm.match([], after) == []


def test_fixed_structures():
    """Same place to 40 m in every pass: a platform; a ship at anchor swings around."""
    from vgeoint.ai.scripts import sea_monitor as sm

    passes = [_pass("s1", [(0, 0), (5000 + 150 * i, 0)]) for i in range(4)]
    sm.mark_fixed(passes)
    assert [[s["fixed"] for s in p["ships"]] for p in passes] == [[1, 0]] * 4
    passes[1]["ships"][1]["raft"] = 1
    sm.mark_fixed(passes)
    sm.compare(passes)
    assert passes[1]["ships"][1]["fixed"] == sm.RAFT and passes[1]["gone"] == 1  # not counted as a ship
    two = [_pass("s1", [(0, 0)]) for _ in range(2)]  # too few passes to tell
    sm.mark_fixed(two)
    assert [p["ships"][0]["fixed"] for p in two] == [0, 0]


def test_thin_keeps_first_and_last():
    from vgeoint.ai.scripts import sea_monitor as sm

    assert sm.thin(list(range(20)), 5)[0] == 0 and sm.thin(list(range(20)), 5)[-1] == 19
    assert len(sm.thin(list(range(20)), 5)) == 5 and sm.thin([1, 2], 5) == [1, 2]


def test_run_parallel_order_and_error():
    from vgeoint.ai.scripts import sea_monitor as sm

    assert sm.run_parallel([lambda i=i: i * i for i in range(30)]) == [i * i for i in range(30)]

    def bad():
        raise RuntimeError("mất kết nối")

    with pytest.raises(RuntimeError, match="mất kết nối"):
        sm.run_parallel([bad, *[lambda: 1] * 20])


def test_whole_run_offline(tmp_path, monkeypatch, rng):
    """run() with the network replaced by local images: files, fields and counts."""
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from osgeo import gdal, ogr

    from vgeoint.ai.scripts import sea_monitor as sm

    days = [datetime(2026, 4, d, 22, 5, tzinfo=timezone.utc) for d in (5, 17)]
    monkeypatch.setattr(sm, "find_passes", lambda sensor, *a, **k: [(d, [i]) for i, d in enumerate(days)])
    monkeypatch.setattr(sm, "sea_mask", lambda bbox, grid, coast: np.ones((grid.height, grid.width), bool))

    def read_many(items, requests, grid, offsets=None):
        shape = (grid.height, grid.width)
        vv, vh = (0.02 * rng.gamma(4, 1 / 4, shape).astype(np.float32) for _ in range(2))
        for x in [100] if items[0] == 0 else [110, 300]:
            hull = _ship(shape, x, 150, 22, 3, 0)
            vv[hull] = vh[hull] = 5
        return [vv, vh]

    monkeypatch.setattr(sm, "read_many", read_many)
    gdal.UseExceptions()
    sm.run(SimpleNamespace(region="107.02,10.23,107.06,10.26", start="2026-04-01", end="2026-04-20", sensors="s1",
                           max_passes=8, coast=200, min_length=60, output=str(tmp_path / "out")))
    summary = json.loads((tmp_path / "out" / "summary.json").read_text(encoding="utf-8"))
    first, second = summary["passes"]
    assert first["time"] == "06/04/2026 05:05"  # 22:05 UTC is the next morning in Viet Nam
    assert (first["ships"], second["ships"]) == (1, 2)
    assert (second["new"], second["gone"], second["stayed"]) == (1, 0, 1)
    layer = ogr.Open(summary["ships"])
    assert layer.GetLayer().GetFeatureCount() == 3
    assert gdal.Open(second["picture"]).RasterCount == 1


# ---------------------------------------------------------------------- dialog
FAKE = """
import argparse, json, os, sys, time
from osgeo import gdal, ogr, osr
import numpy as np
from vgeoint.ai.scripts._events import progress, result
gdal.UseExceptions()
p = argparse.ArgumentParser()
for k in ("--region", "--start", "--end", "--sensors", "--max_passes", "--coast", "--min_length", "--output"):
    p.add_argument(k)
a = p.parse_args()
json.dump(sys.argv[1:], open(os.environ["SEA_ARGS"], "w"))
mode = os.environ.get("SEA_MODE")
if mode == "error":
    print("[10:00:00] [ERROR] Không có ảnh nào trong khu vực và thời gian đã chọn"); sys.exit(1)
if mode == "slow":
    progress(10, "Sentinel-1"); time.sleep(60)
srs = osr.SpatialReference(); srs.ImportFromEPSG(32648)
tif = os.path.join(a.output, "20260406_0505_Sentinel-1.tif")
d = gdal.GetDriverByName("GTiff").Create(tif, 300, 200, 1)
d.SetGeoTransform((720000, 10, 0, 1132000, 0, -10)); d.SetProjection(srs.ExportToWkt())
d.GetRasterBand(1).WriteArray(np.full((200, 300), 60, np.uint8)); d = None
gpkg = os.path.join(a.output, "ships.gpkg")
ds = ogr.GetDriverByName("GPKG").CreateDataSource(gpkg)
l = ds.CreateLayer("ships", srs, ogr.wkbPolygon)
for n, t in (("luot", ogr.OFTInteger), ("ship_id", ogr.OFTInteger), ("loai", ogr.OFTString), ("length_m", ogr.OFTReal),
             ("co_dinh", ogr.OFTInteger)):
    l.CreateField(ogr.FieldDefn(n, t))
for luot, i, x, fixed in ((1, 1, 720500, 0), (1, 2, 721500, 0), (1, 3, 722000, 1), (2, 1, 720500, 0)):
    f = ogr.Feature(l.GetLayerDefn())
    f.SetGeometry(ogr.CreateGeometryFromWkt(f"POLYGON(({x} 1131000,{x+200} 1131000,{x+200} 1131030,{x} 1131030,{x} 1131000))"))
    for k, v in (("luot", luot), ("ship_id", i), ("loai", "Tàu thuyền"), ("length_m", 200.0), ("co_dinh", fixed)):
        f.SetField(k, v)
    l.CreateFeature(f)
ds = None
base = {"visible": 100, "fixed": 0, "new": None, "gone": None, "stayed": None, "reason": "", "picture": tif}
rows = [{**base, "index": 1, "time": "06/04/2026 05:05", "sensor": "Sentinel-1", "ships": 2, "fixed": 1, "rafts": 4},
        {**base, "index": 2, "time": "07/04/2026 09:35", "sensor": "Sentinel-2", "ships": 0, "visible": 20,
         "reason": "nhiều mây", "picture": ""}]
path = os.path.join(a.output, "summary.json")
json.dump({"min_length_m": 60, "ships": gpkg, "passes": rows}, open(path, "w", encoding="utf-8"), ensure_ascii=False)
result(output=a.output, summary=path)
"""


@pytest.fixture
def boxes(monkeypatch):
    from qgis.PyQt.QtWidgets import QMessageBox

    calls = []
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda parent, title, text, *a, _k=kind: calls.append((_k, text)))
    return calls


@pytest.fixture
def dlg(window, tmp_path, monkeypatch):
    from vgeoint.ai import runner
    from vgeoint.app.dialogs.sea_monitor import SeaMonitorDialog
    from vgeoint.common.utils import settings

    settings().remove("SeaMonitor")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "sea_monitor.py").write_text(textwrap.dedent(FAKE), encoding="utf-8")
    monkeypatch.setattr(runner, "SCRIPTS_DIR", scripts)
    monkeypatch.setenv("VGEOINT_GUI_PYTHON", sys.executable)
    monkeypatch.setenv("SEA_ARGS", str(tmp_path / "args.json"))
    d = SeaMonitorDialog(window, window.map_canvas, window.layer_tree_view)
    d.folder_edit.setText(str(tmp_path / "out"))
    d.args = lambda: json.loads((tmp_path / "args.json").read_text())
    return d


def _run(dlg, qtbot):
    dlg.run_btn.click()
    qtbot.waitUntil(lambda: not dlg._running(), timeout=30000)
    qtbot.wait(20)


def test_dialog_checks_the_form(dlg, boxes):
    from qgis.core import QgsRectangle
    from qgis.PyQt.QtCore import QDate

    from vgeoint.app.dialogs.sea_monitor import WGS84

    dlg.extent_widget.setOutputExtentFromUser(QgsRectangle(105, 9, 107, 10), WGS84)
    assert "quá lớn" in dlg.estimate_label.text()
    dlg.run_btn.click()
    assert "quá lớn" in boxes[-1][1]
    dlg.extent_widget.setOutputExtentFromUser(QgsRectangle(107, 10, 107.2, 10.2), WGS84)
    dlg.s1_check.setChecked(False)
    dlg.s2_check.setChecked(False)
    dlg.run_btn.click()
    assert "loại ảnh" in boxes[-1][1]
    dlg.s1_check.setChecked(True)
    dlg.start_date.setDate(QDate(2026, 5, 1))
    dlg.end_date.setDate(QDate(2026, 4, 1))
    dlg.run_btn.click()
    assert "Ngày bắt đầu" in boxes[-1][1]
    assert dlg._runner is None


def test_dialog_run_map_and_report(dlg, window, boxes, qtbot):
    from qgis.core import QgsProject

    from vgeoint.app import intel_report as rep

    dlg.area_edit.setText("vùng biển Vũng Tàu")
    _run(dlg, qtbot)
    assert boxes == []
    args = dlg.args()
    assert args[args.index("--min_length") + 1] == "60"
    assert args[args.index("--sensors") + 1] == "s1,s2" and any(a.startswith("--region=106.95") for a in args)
    texts = [[dlg.table.item(r, c).text() for c in range(7)] for r in range(2)]
    assert texts[0] == ["06/04/2026 05:05", "Sentinel-1", "100%", "2", "–", "–", "Đã loại 1 vật thể cố định, 4 vật trong vùng nghi lồng bè"]
    assert texts[1][3] == "–" and "nhiều mây" in texts[1][6]  # not "0 ships" on a cloudy day
    dlg.table.selectRow(1)
    assert not dlg.show_btn.isEnabled() and not dlg.report_btn.isEnabled()
    dlg.table.selectRow(0)
    dlg.show_btn.click()
    dlg.show_btn.click()
    layers = [lyr for lyr in QgsProject.instance().mapLayers().values() if lyr.customProperty("vgeoint/sea_pass")]
    assert len(layers) == 2  # not added twice

    dlg.report_btn.click()
    report_dialog = dlg.report_dialog
    assert [t.note for t in report_dialog.report_targets()] == ["Dài khoảng 200 m"] * 2  # not the fixed object
    assert report_dialog.image_date_edit.text() == "06/04/2026 05:05"
    report, _ = report_dialog.make_report()
    blocks = rep.build_blocks(report)
    text = "\n".join(b.text for b in blocks if isinstance(b, rep.Paragraph))
    assert "ảnh radar Sentinel-1" in text and "vùng biển Vũng Tàu" in text
    assert "3. Diễn biến trong thời gian giám sát" in text and "từ khoảng 60 m" in text and "Bảng 3." in text
    assert [b for b in blocks if isinstance(b, rep.Table)][-1].rows == texts
    report_dialog.timeline_check.setChecked(False)
    assert report_dialog.make_report()[0].timeline == []
    report_dialog.close()


def test_dialog_reads_a_moved_result(dlg, boxes, qtbot, tmp_path):
    _run(dlg, qtbot)
    folder = next((tmp_path / "out").iterdir())
    moved = folder.rename(tmp_path / "moved")
    assert dlg.load_summary(str(moved / "summary.json"))
    assert dlg.add_pass(dlg.summary["passes"][0]) is not None
    (tmp_path / "bad.json").write_text("{}")
    assert not dlg.load_summary(str(tmp_path / "bad.json")) and boxes[-1][0] == "warning"


def test_dialog_failure_and_stop(dlg, boxes, qtbot, monkeypatch):
    monkeypatch.setenv("SEA_MODE", "error")
    _run(dlg, qtbot)
    assert boxes[-1][0] == "critical" and "Không có ảnh nào" in boxes[-1][1]
    count = len(boxes)
    monkeypatch.setenv("SEA_MODE", "slow")
    dlg.run_btn.click()
    qtbot.waitUntil(lambda: "Sentinel-1" in dlg.status_label.text(), timeout=20000)
    assert dlg.stop_btn.isEnabled()
    dlg.stop_btn.click()
    qtbot.waitUntil(lambda: not dlg._running(), timeout=5000)
    assert dlg.status_label.text() == "Đã dừng" and len(boxes) == count and dlg.run_btn.isEnabled()


def test_menu_action(window):
    texts = [a.text() for a in window.menu_bar_.satellite_menu.actions()]
    assert "Giám sát biển bằng ảnh miễn phí..." in texts


def test_moving_ship_is_measured_without_its_wake():
    """The wake is joined to the hull; the length must be the hull's, not hull plus wake."""
    from vgeoint.ai.scripts import sea_detect as sd

    image = np.random.default_rng(1).normal(300, 15, (300, 300)).astype(np.float32)
    image[148:153, 100:116] = 3000  # hull, 160 m
    for i in range(30):  # wake that opens behind it
        half = 1 + i // 4
        image[150 - half:151 + half, 116 + i] = 1100
    ships = [s for s in sd.optical_candidates(image, image, np.ones(image.shape, bool)) if sd.is_ship_optical(s)]
    assert len(ships) == 1
    assert abs(ships[0]["x"] - 108) < 3 and ships[0]["box_m"] < 220
