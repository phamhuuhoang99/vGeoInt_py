"""Giám sát ngập lụt: detection on synthetic images, whole run without the network, dialog, Lập báo cáo tin."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pytest

# The 5 x 5 mean takes about 2 pixels off the edge of a zone: the areas found are a little under the true ones
SHAPE = (300, 400)
ZONE = (slice(100, 160), slice(200, 300))  # 60 ha of crops, flooded


@pytest.fixture
def boxes(monkeypatch):
    from qgis.PyQt.QtWidgets import QMessageBox

    calls = []
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda parent, title, text, *a, _k=kind: calls.append((_k, text)))
    return calls


def _cover():
    cover = np.full(SHAPE, 40, np.uint8)
    cover[:, :100] = 80  # lagoon
    cover[:50, 300:] = 50
    return cover


def _bands(rng, wet=(), scale=1.0):
    """VV and VH as the RTC images hold them (linear), water dark."""
    water = _cover() == 80
    for part in wet:
        water[part] = True
    vv = np.where(water, 0.02, 0.15) * rng.gamma(4, 1 / 4, SHAPE) * scale
    vh = np.where(water, 0.004, 0.04) * rng.gamma(4, 1 / 4, SHAPE) * scale
    return vv.astype(np.float32), vh.astype(np.float32)


@pytest.fixture
def offline(monkeypatch):
    """The script on made-up passes: [(date, orbit, wet parts or None = unreadable, hidden columns)]."""
    from vgeoint.ai.scripts import flood_monitor as fm

    def use(passes, height=None):
        rng = np.random.default_rng(3)
        dated = [(datetime(*day, 11, tzinfo=timezone.utc), [{"properties": {
            "sat:relative_orbit": orbit, "sat:orbit_state": "ascending"}, "wet": wet, "hidden": hidden}])
            for day, orbit, wet, hidden in passes]

        def find(sensor, bbox, start, end, max_cloud=80):
            assert sensor == "s1"
            return [d for d in dated if start <= f"{d[0]:%Y-%m-%d}" < end]

        def read_many(items, requests, grid, offsets=None):
            assert (grid.height, grid.width) == SHAPE
            if items[0]["wet"] is None:
                raise RuntimeError("connection lost")
            bands = _bands(rng, items[0]["wet"])
            for band in bands:
                band[:, items[0]["hidden"]] = 0
            return bands

        grid = fm.sea.make_grid((107.5, 16.5, 107.51, 16.51))
        x0, _, _, y1 = grid.bounds
        grid = SimpleNamespace(srs=grid.srs, wkt=grid.wkt, bounds=(x0, y1 - 3000, x0 + 4000, y1), width=SHAPE[1],
                               height=SHAPE[0], transform=grid.transform)
        monkeypatch.setattr(fm.sea, "make_grid", lambda bbox: grid)
        monkeypatch.setattr(fm.sea, "find_passes", find)
        monkeypatch.setattr(fm.sea, "read_many", read_many)
        monkeypatch.setattr(fm.sea, "land_cover", lambda bbox, grid: _cover())
        monkeypatch.setattr(fm, "heights", lambda bbox, grid: np.zeros(SHAPE, np.float32) if height is None else height)
        return fm
    return use


NOTHING = slice(0, 0)
DRY = [((2020, 8, day), 55, (), NOTHING) for day in (1, 13, 25)]


def _run(fm, tmp_path, **changes):
    args = SimpleNamespace(**{"region": "107.5,16.5,107.51,16.51", "start": "2020-10-01", "end": "2020-10-31",
                              "dry_start": "2020-07-25", "dry_end": "2020-08-31", "max_passes": 8, "min_area": 1.0,
                              "output": str(tmp_path / "out"), **changes})
    fm.run(args)
    return json.loads((tmp_path / "out" / "summary.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------- detection
def test_flood_is_found_and_followed(offline, tmp_path):
    from osgeo import ogr

    small = (slice(200, 240), slice(200, 240))
    fm = offline(DRY + [((2020, 10, 1), 55, (), NOTHING), ((2020, 10, 13), 55, (ZONE, small), NOTHING),
                        ((2020, 10, 31), 55, (small,), NOTHING)])
    summary = _run(fm, tmp_path)
    dry, peak, after = summary["passes"]
    assert dry["flood_ha"] == 0 and dry["zones"] == 0 and dry["change_ha"] is None
    assert peak["flood_ha"] == pytest.approx(76, rel=0.15) and peak["zones"] == 2 and peak["change_ha"] == peak["flood_ha"]
    assert after["flood_ha"] == pytest.approx(16, rel=0.25) and after["change_ha"] < -45
    assert peak["crop_ha"] == peak["flood_ha"] and peak["built_ha"] == 0 and peak["references"] == 3
    layer = ogr.Open(summary["zones"])
    zones = [(f["luot"], f["hang"], f["loai"], f["dien_tich_ha"], f.GetGeometryRef().GetArea() / 1e4)
             for f in layer.GetLayer(0)]
    assert [z[:2] for z in zones] == [(2, 1), (2, 2), (3, 1)]
    assert [z[:3] for z in zones if z[1] == 1] == [(2, 1, "Đất canh tác ngập nước"), (3, 1, "Đất canh tác ngập nước")]
    assert all(area == pytest.approx(drawn, abs=0.06) for *_, area, drawn in zones)
    assert (tmp_path / "out" / "passes.csv").read_text(encoding="utf-8-sig").count("\n") == 4


def test_small_holes_belong_to_the_flood():
    from vgeoint.ai.scripts import flood_monitor as fm

    vv, vh = np.full(SHAPE, -8, np.float32), np.full(SHAPE, -14, np.float32)
    reference = SimpleNamespace(vv=vv.copy(), vh=vh.copy(), water=np.zeros(SHAPE, bool))
    vv[ZONE], vh[ZONE] = -18, -24
    for hole in ((slice(110, 115), slice(210, 215)), (slice(130, 150), slice(230, 250))):
        vv[hole], vh[hole] = -8, -14
    _, sizes = fm.flooded(vv, vh, reference, np.ones(SHAPE, bool), np.zeros(SHAPE, bool), 100)
    assert list(sizes) == [6000 - 400]  # the large one is an island


def test_water_of_the_dry_period_is_not_flood(offline, tmp_path):
    fm = offline([(day, orbit, (ZONE,), hidden) for day, orbit, _, hidden in DRY]
                 + [((2020, 10, 13), 55, (ZONE,), NOTHING)])
    p, = _run(fm, tmp_path)["passes"]
    assert p["flood_ha"] == 0 and p["wet_before_ha"] == pytest.approx(60, rel=0.12)


def test_steep_ground_and_small_zones_are_left_out(offline, tmp_path):
    height = np.zeros(SHAPE, np.float32)
    height[:, 180:] = np.arange(220) * 3  # 17 degrees
    pond = (slice(200, 206), slice(120, 126))
    passes = DRY + [((2020, 10, 13), 55, (ZONE, pond), NOTHING)]
    p, = _run(offline(passes, height), tmp_path)["passes"]
    assert p["flood_ha"] == 0


def test_orbits_are_compared_with_themselves(offline, tmp_path):
    fm = offline(DRY + [((2020, 10, 13), 55, (ZONE,), NOTHING), ((2020, 10, 14), 18, (ZONE,), NOTHING),
                        ((2020, 10, 25), 55, None, NOTHING), ((2020, 10, 26), 55, (ZONE,), slice(60, 400))])
    good, other, lost, partial = _run(fm, tmp_path)["passes"]
    assert not good["reason"] and "cùng quỹ đạo" in other["reason"]
    assert lost["reason"] == "không đọc được ảnh" and "một phần nhỏ" in partial["reason"]


def test_change_is_measured_on_common_ground(offline, tmp_path):
    fm = offline(DRY + [((2020, 10, 13), 55, (ZONE,), NOTHING), ((2020, 10, 25), 55, (ZONE,), slice(250, 400))])
    first, second = _run(fm, tmp_path)["passes"]
    assert second["flood_ha"] < 0.6 * first["flood_ha"] and abs(second["change_ha"]) <= 2


@pytest.mark.parametrize("passes, message", [
    (DRY, "Không có ảnh Sentinel-1"), ([((2020, 10, 13), 55, (), NOTHING)], "thời gian khô"),
    (DRY + [((2020, 10, 13), 55, None, NOTHING)], "kiểm tra kết nối")])
def test_run_errors(offline, tmp_path, passes, message):
    with pytest.raises(RuntimeError, match=message):
        _run(offline(passes), tmp_path)


def test_passes_beside_the_region_are_left_out():
    from vgeoint.ai.scripts import flood_monitor as fm

    def scene(x0, x1):
        return {"geometry": {"type": "Polygon", "coordinates": [[[x0, 0], [x1, 0], [x1, 9], [x0, 9], [x0, 0]]]}}

    box = (1, 1, 2, 2)
    assert fm.footprint([scene(0, 1.1)], box) == pytest.approx(0.1)
    assert fm.footprint([scene(0, 1.5), scene(1.4, 3)], box) == pytest.approx(1)  # two scenes of one pass
    assert fm.footprint([{}], box) == 1


def test_thresholds_without_permanent_water():
    from vgeoint.ai.scripts import flood_monitor as fm

    values = np.zeros(SHAPE, np.float32)
    assert fm.thresholds(values, values, np.zeros(SHAPE, bool)) == fm.DEFAULT_THRESHOLDS


# ---------------------------------------------------------------------- dialog
@pytest.fixture
def dlg(window, tmp_path):
    from vgeoint.app.dialogs.flood_monitor import FloodMonitorDialog
    from vgeoint.common.utils import settings

    settings().remove("FloodMonitor")
    d = FloodMonitorDialog(window, window.map_canvas, window.layer_tree_view)
    d.folder_edit.setText(str(tmp_path / "result"))
    return d


def test_dialog_inputs(dlg, boxes, monkeypatch):
    from qgis.PyQt.QtCore import QDate

    from vgeoint.ai.runner import ScriptRunner
    from vgeoint.app.dialogs.sea_monitor import SeaMonitorDialog
    from vgeoint.common.utils import settings

    started = []
    monkeypatch.setattr(ScriptRunner, "start_script", lambda self, name, args: started.append((name, args)))
    dlg.start_date.setDate(QDate(2020, 10, 1))
    dlg.end_date.setDate(QDate(2020, 10, 31))
    assert dlg.dry_end_date.date() == QDate(2020, 9, 11)  # follows the period
    dlg.dry_end_date.setDate(QDate(2020, 10, 5))
    dlg.run_btn.click()
    assert started == [] and "trùng" in boxes[-1][1]
    dlg.dry_end_date.setDate(QDate(2020, 9, 15))
    dlg.start_date.setDate(QDate(2020, 10, 2))
    assert dlg.dry_end_date.date() == QDate(2020, 9, 15)  # the user's own date is kept
    dlg.run_btn.click()
    (name, args), = started
    assert name == "flood_monitor.py" and args[args.index("--dry_end") + 1] == "2020-09-15"
    assert args[args.index("--min_area") + 1] == "1.0" and "--sensors" not in args
    assert settings().value("FloodMonitor/MinArea") is not None
    assert SeaMonitorDialog.settings_group == "SeaMonitor"


def test_dialog_result_map_and_report(dlg, window, boxes, offline, tmp_path):
    from qgis.core import QgsProject

    from vgeoint.app import intel_report as rep

    many = [(slice(y, y + 18), slice(x, x + 18)) for y in range(60, 280, 40) for x in range(120, 380, 50)]  # 36 zones
    fm = offline(DRY + [((2020, 10, 13), 55, many, NOTHING), ((2020, 10, 14), 18, (), NOTHING)])
    _run(fm, tmp_path)
    assert dlg.load_summary(str(tmp_path / "out" / "summary.json")) and boxes == []
    cells = [[dlg.table.item(r, c).text() for c in range(7)] for r in range(2)]
    assert cells[0][0] == "13/10/2020 18:00" and cells[0][6].startswith("36 vùng") and cells[0][3] == cells[0][5] != "0"
    assert cells[1][3] == "–" and "Không dùng được" in cells[1][6]
    dlg.show_btn.click()
    layers = {lyr.name(): lyr for lyr in QgsProject.instance().mapLayers().values()}
    assert layers["Vùng ngập Sentinel-1 13/10/2020 18:00"].featureCount() == 36
    assert "ngập" in dlg.panel.label.text() and dlg.panel.windowTitle() == "Giám sát ngập lụt"
    dlg.expand()

    dlg.report_btn.click()
    report, _ = dlg.report_dialog.make_report()
    assert len(report.targets) == 20 and report.targets[0].note.startswith("Rộng khoảng")
    blocks = rep.build_blocks(report)
    text = "\n".join(b.text for b in blocks if isinstance(b, rep.Paragraph))
    assert "tình hình ngập lụt" in text and "20 vùng lớn nhất trong tổng số 36" in text and "tàu" not in text
    assert [b for b in blocks if isinstance(b, rep.Table)][-1].headers == rep.FLOOD_HEADERS
    dlg.report_dialog.close()


def test_dialog_refuses_a_result_of_the_sea(dlg, boxes, tmp_path):
    path = tmp_path / "summary.json"
    path.write_text(json.dumps({"ships": "ships.gpkg", "passes": []}), encoding="utf-8")
    assert not dlg.load_summary(str(path)) and boxes


def test_menu_action(window):
    from vgeoint.app.dialogs.flood_monitor import FloodMonitorDialog

    window.menu_bar_.flood_monitor_act.trigger()
    dialog = window.findChildren(FloodMonitorDialog)[-1]
    assert dialog.isVisible()
    dialog.close()


def test_no_trench_between_height_tiles():
    from vgeoint.ai.scripts import flood_monitor as fm

    dem = np.full((100, 100), 50, np.float32)
    dem[:, 40:43], dem[:, 80:] = 0, 0  # edge of two tiles; the sea
    joined = fm.join_tiles(dem)
    assert (joined[:, :80] == 50).all() and (joined[:, 80:] == 0).all()
