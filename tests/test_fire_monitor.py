"""Giám sát cháy: hot spots and burnt land on synthetic data, whole run without the network, dialog, Lập báo cáo tin."""

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pytest

SHAPE = (300, 400)  # 3 x 4 km
BURN = (slice(100, 160), slice(200, 300))  # 60 ha of forest
FIELD = (slice(200, 240), slice(120, 180))  # 24 ha of crops, burnt too
HEADER = ("latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,confidence,version,bright_ti5,frp,"
          "daynight\n")


@pytest.fixture
def boxes(monkeypatch):
    from qgis.PyQt.QtWidgets import QMessageBox

    calls = []
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda parent, title, text, *a, _k=kind: calls.append((_k, text)))
    return calls


def _cover():
    cover = np.full(SHAPE, 10, np.uint8)
    cover[:, :60] = 80
    cover[190:260, 100:200] = 40
    cover[:60, 300:] = 50
    return cover


@pytest.fixture
def offline(monkeypatch):
    """The script on made-up data: images [(date, burnt parts or None = unreadable, cloudy columns)], VIIRS rows,
    MODIS answer (spots, shares)."""
    from vgeoint.ai.scripts import fire_monitor as fm

    def use(images=(), viirs=(), modis=((), {})):
        dated = [(datetime(*day, 3, tzinfo=timezone.utc), [{"properties": {"eo:cloud_cover": 5}, "burnt": parts,
                                                            "cloud": cloud}]) for day, parts, cloud in images]

        def read_many(items, requests, grid, offsets=None):
            if items[0]["burnt"] is None:
                raise RuntimeError("connection lost")
            water = _cover() == 80
            out = []
            for name, *_ in requests:
                live, ash, wet = {"SCL": (4, 4, 6), "B8A": (3000, 1200, 100), "B12": (1000, 2200, 50),
                                  "B04": (400, 700, 100)}[name]
                a = np.full(SHAPE, live, np.float32)
                for part in items[0]["burnt"]:
                    a[part] = ash
                a[water] = wet
                a[:, items[0]["cloud"]] = 9 if name == "SCL" else 8000
                out.append(a)
            return out

        grid = fm.sea.make_grid((105.7, 18.55, 105.74, 18.58))
        x0, _, _, y1 = grid.bounds
        grid = SimpleNamespace(srs=grid.srs, wkt=grid.wkt, bounds=(x0, y1 - 3000, x0 + 4000, y1), width=SHAPE[1],
                               height=SHAPE[0], transform=grid.transform)
        monkeypatch.setattr(fm.sea, "make_grid", lambda bbox: grid)
        monkeypatch.setattr(fm.sea, "find_passes", lambda sensor, bbox, start, end, max_cloud=80: [
            d for d in dated if start <= f"{d[0]:%Y-%m-%d}" < end])
        monkeypatch.setattr(fm.sea, "read_many", read_many)
        monkeypatch.setattr(fm.sea, "land_cover", lambda bbox, grid: _cover())
        monkeypatch.setattr(fm.flood, "heights", lambda bbox, grid: np.zeros(SHAPE, np.float32))
        monkeypatch.setattr(fm, "download", lambda url: HEADER + ("".join(viirs) if "J1_" in url else ""))
        monkeypatch.setattr(fm, "read_modis", lambda bbox, first, last: (list(modis[0]), dict(modis[1])))
        return fm
    return use


NONE = slice(0, 0)
BEFORE = ((2024, 2, 20), (), NONE)


def _run(fm, tmp_path, **changes):
    args = SimpleNamespace(**{"region": "105.7,18.55,105.74,18.58", "start": "2024-03-01", "end": "2024-04-30",
                              "sources": "spots,burnt", "max_passes": 6, "min_area": 2.0, "crops": False,
                              "output": str(tmp_path / "out"), **changes})
    fm.run(args)
    return json.loads((tmp_path / "out" / "summary.json").read_text(encoding="utf-8"))


def _viirs(day, lon=105.725, lat=18.572, time="0630", frp=12.5, confidence="nominal"):
    return f"{lat},{lon},340,0.4,0.4,{day},{time},N20,{confidence},2.0NRT,300,{frp},D\n"


def _modis_spot(day, lon=105.725, lat=18.572, power=20.0):
    d = 0.004
    return {"day": day, "time": "", "lon": lon, "lat": lat, "power": power, "sensor": "MODIS", "sure": "cao",
            "outline": [(lon - d, lat + d), (lon + d, lat + d), (lon + d, lat - d), (lon - d, lat - d)]}


# ------------------------------------------------------------------- burnt land
def test_burnt_land_is_found_and_followed(offline, tmp_path):
    from osgeo import ogr

    fm = offline([BEFORE, ((2024, 3, 10), (), NONE), ((2024, 3, 20), (BURN, FIELD), NONE)])
    summary = _run(fm, tmp_path, sources="burnt")
    clean, burnt = summary["passes"]
    assert clean["burnt_ha"] == 0 and clean["new_ha"] is None and clean["fires"] is None
    assert burnt["burnt_ha"] == pytest.approx(60, rel=0.05) == burnt["forest_ha"] and burnt["zones"] == 1
    assert burnt["new_ha"] == burnt["burnt_ha"] and burnt["visible"] == 100
    source = ogr.Open(summary["fires"])
    zone, = [(f["luot"], f["loai"], f["dien_tich_ha"], f.GetGeometryRef().GetArea() / 1e4) for f in source.GetLayer(0)]
    assert zone[:2] == (2, "Vùng đã cháy (rừng)") and zone[2] == pytest.approx(zone[3], abs=0.06)


def test_crops_only_when_asked(offline, tmp_path):
    fm = offline([BEFORE, ((2024, 3, 20), (BURN, FIELD), NONE)])
    p, = _run(fm, tmp_path, sources="burnt", crops=True)["passes"]
    assert p["zones"] == 2 and p["burnt_ha"] == pytest.approx(84, rel=0.05) and p["forest_ha"] < 62


def test_what_burnt_before_the_period_is_not_counted(offline, tmp_path):
    fm = offline([((2024, 2, 20), (BURN,), NONE), ((2024, 3, 20), (BURN,), NONE)])
    p, = _run(fm, tmp_path, sources="burnt")["passes"]
    assert p["burnt_ha"] == 0


def test_clouds_unreadable_image_and_common_ground(offline, tmp_path):
    fm = offline([BEFORE, ((2024, 3, 5), (BURN,), slice(240, 400)), ((2024, 3, 10), None, NONE),
                  ((2024, 3, 15), (BURN,), slice(0, 390)), ((2024, 3, 20), (BURN,), NONE)])
    partial, lost, cloudy, full = _run(fm, tmp_path, sources="burnt")["passes"]
    assert 0 < partial["burnt_ha"] < 30 and partial["visible"] < 60
    assert lost["reason"] == "không đọc được ảnh" and cloudy["reason"] == "nhiều mây"
    assert full["burnt_ha"] == pytest.approx(60, rel=0.05) and full["new_ha"] <= 2


def test_no_image_before_the_period(offline, tmp_path):
    p, = _run(offline([((2024, 3, 20), (BURN,), NONE)]), tmp_path, sources="burnt")["passes"]
    assert "không có ảnh quang mây trước" in p["reason"]


def test_shadow_counts_near_clouds_only():
    from vgeoint.ai.scripts import fire_monitor as fm

    scl = np.full((600, 600), 4, np.float32)
    scl[400:500, 400:500] = 3  # a burn classed as a shadow, far from any cloud
    scl[:60, :60], scl[70:110, 70:110] = 9, 3
    clear = fm.clear_ground(scl, [np.ones_like(scl)])
    assert clear[450, 450] and not clear[30, 30] and not clear[90, 90]


# -------------------------------------------------------------------- hot spots
def test_recent_hot_spots(offline, tmp_path):
    today = date.today()
    d1, d2 = today - timedelta(days=1), today - timedelta(days=2)
    rows = [_viirs(today - timedelta(days=7), lon=100), _viirs(d1), _viirs(d1, lon=105.7255, frp=30), _viirs(d1, lon=120),
            _viirs(d1, confidence="low", lat=18.56), _viirs(d2, time="1830")]  # 18:30 UTC = the next day in Viet Nam
    summary = _run(offline(viirs=rows), tmp_path, sources="spots", start=str(today - timedelta(days=4)), end=str(today))
    p, = summary["passes"]
    assert p["time"] == f"{d1:%d/%m/%Y}" and p["sensor"] == "VIIRS" and p["visible"] is None
    assert p["fires"] == 1 and p["power_mw"] == 30 and p["groups"] == 1 and p["forest_fires"] == 1  # the same fire
    assert p["picture"].endswith("nen.tif") and summary["days_checked"] == 5 and summary["days_missing"] == 0


def test_older_hot_spots_and_missing_days(offline, tmp_path):
    days = [date(2024, 3, 1) + timedelta(days=i) for i in range(5)]
    spots = [_modis_spot(days[1]), _modis_spot(days[3]), _modis_spot(days[3], lon=105.705, power=5)]
    summary = _run(offline(modis=(spots, dict.fromkeys(days, 0.8))), tmp_path, sources="spots", end="2024-03-08")
    first, second = summary["passes"]
    assert (first["fires"], second["fires"], second["groups"]) == (1, 2, 2) and first["visible"] == 80
    assert (summary["days_checked"], summary["days_missing"]) == (5, 3)


def test_a_factory_is_not_a_wildfire(offline, tmp_path):
    days = [date(2024, 3, 1) + timedelta(days=i) for i in range(4)]
    spots = [_modis_spot(d, lon=105.7345, lat=18.5785) for d in days] + [_modis_spot(days[0], lon=105.715, lat=18.56)]
    passes = _run(offline(modis=(spots, dict.fromkeys(days, 1))), tmp_path, sources="spots")["passes"]
    assert [(p["fires"], p["factories"]) for p in passes] == [(1, 1), (0, 1), (0, 1), (0, 1)]


def test_no_fire_gives_an_empty_table(offline, tmp_path):
    summary = _run(offline(modis=((), {date(2024, 3, 1): 1})), tmp_path)
    assert summary["passes"] == [] and summary["days_checked"] == 1


def test_a_lost_source_does_not_lose_the_other(offline, tmp_path, monkeypatch):
    fm = offline([BEFORE, ((2024, 3, 20), (BURN,), NONE)])

    def lost(*_):
        raise RuntimeError("NASA không trả lời")

    monkeypatch.setattr(fm, "read_modis", lost)
    summary = _run(fm, tmp_path)
    assert summary["problems"] == ["NASA không trả lời"] and summary["passes"][0]["burnt_ha"]
    with pytest.raises(RuntimeError, match="NASA"):
        _run(fm, tmp_path, sources="spots", output=str(tmp_path / "other"))


def test_modis_tile(monkeypatch, tmp_path):
    """Position, day and power of a fire read from a tile of 8 days."""
    from osgeo import gdal, osr

    from vgeoint.ai.scripts import fire_monitor as fm

    srs = osr.SpatialReference()
    srs.ImportFromProj4("+proj=sinu +lon_0=0 +R=6371007.181 +units=m +no_defs")
    x0, y1, size = 11119505.197, 2223901.039, 926.625433
    mask = np.full((8, 200, 200), 5, np.uint8)
    mask[2, 160, 30], mask[2, 161, 30], mask[3] = 9, 7, 4
    for name, data, kind in (("FireMask", mask, gdal.GDT_Byte), ("MaxFRP", np.where(mask == 9, 456, 0), gdal.GDT_Int32)):
        ds = gdal.GetDriverByName("GTiff").Create(str(tmp_path / f"{name}.tif"), 200, 200, 8, kind)
        ds.SetGeoTransform((x0, size, 0, y1, 0, -size))
        ds.SetProjection(srs.ExportToWkt())
        ds.WriteArray(data)
        ds = None
    monkeypatch.setattr(fm.pc, "signed", lambda href: href)
    item = {"id": "MOD14A1.x", "properties": {"start_datetime": "2024-04-06T00:00:00Z"},
            "assets": {n: {"href": str(tmp_path / f"{n}.tif")} for n in ("FireMask", "MaxFRP")}}
    lat = 20 - 160.5 * size / 111194.93
    lon = (x0 + 30.5 * size) / 111194.93 / np.cos(np.radians(lat))
    days = fm._modis_item(item, (lon - 0.1, lat - 0.1, lon + 0.1, lat + 0.1), date(2024, 4, 7), date(2024, 4, 9))
    assert [d[0].day for d in days] == [7, 8, 9]
    spot, = days[1][1]
    assert (spot["lon"], spot["lat"]) == pytest.approx((lon, lat), abs=1e-3) and spot["power"] == pytest.approx(45.6)
    assert days[0][2] == days[0][3] > 100 and days[2][2] == 0  # all seen; all clouds


def test_scenes_join_without_a_dark_line(monkeypatch):
    """20 m bands of two neighbouring scenes: no pixel mixed with "no data" at the edge."""
    from vgeoint.ai.scripts import sea_monitor as sea

    grid = SimpleNamespace(height=64, width=64)

    def warp(href, grid, scale, resample, rows):
        a = np.zeros(((rows[1] - rows[0]) // 2, 32), np.float32)
        a[:, slice(0, 17) if href == "left" else slice(15, 32)] = 2000
        return a

    monkeypatch.setattr(sea, "_warp", warp)
    monkeypatch.setattr(sea.pc, "signed", lambda href: href)
    band, = sea.read_many([{"assets": {"B12": {"href": h}}} for h in ("left", "right")], [("B12", 20, "bilinear")], grid)
    assert (band == 2000).all()


# ---------------------------------------------------------------------- dialog
@pytest.fixture
def dlg(window, tmp_path):
    from vgeoint.app.dialogs.fire_monitor import FireMonitorDialog
    from vgeoint.common.utils import settings

    settings().remove("FireMonitor")
    d = FireMonitorDialog(window, window.map_canvas, window.layer_tree_view)
    d.folder_edit.setText(str(tmp_path / "result"))
    return d


def test_dialog_inputs(dlg, boxes, monkeypatch):
    from vgeoint.ai.runner import ScriptRunner

    started = []
    monkeypatch.setattr(ScriptRunner, "start_script", lambda self, name, args: started.append((name, args)))
    dlg.spots_check.setChecked(False)
    dlg.burnt_check.setChecked(False)
    assert not dlg.area_spin.isEnabled()
    dlg.run_btn.click()
    assert started == [] and "Hãy chọn tìm" in boxes[-1][1]
    dlg.burnt_check.setChecked(True)
    dlg.start_date.setDate(dlg.end_date.date().addDays(-400))
    dlg.run_btn.click()
    assert started == [] and "một năm" in boxes[-1][1]
    dlg.start_date.setDate(dlg.end_date.date().addDays(-20))
    dlg.crops_check.setChecked(True)
    dlg.run_btn.click()
    (name, args), = started
    assert name == "fire_monitor.py" and args[args.index("--sources") + 1] == "burnt" and "--crops" in args


def test_dialog_result_map_and_report(dlg, boxes, offline, tmp_path):
    from qgis.core import QgsProject

    from vgeoint.app import intel_report as rep

    day = date(2024, 3, 12)
    fm = offline([BEFORE, ((2024, 3, 20), (BURN,), NONE)], modis=([_modis_spot(day)], {day: 0.9}))
    _run(fm, tmp_path)
    assert dlg.load_summary(str(tmp_path / "out" / "summary.json")) and boxes == []
    cells = [[dlg.table.item(r, c).text() for c in range(7)] for r in range(2)]
    assert cells[0][:6] == ["12/03/2024", "MODIS", "90%", "1", "–", "–"] and "đất rừng" in cells[0][6]
    assert cells[1][0] == "20/03/2024 10:00" and cells[1][3] == "–" and cells[1][4] in ("59", "60")
    assert "1 ngày có điểm cháy" in dlg.status_label.text() and "60 ngày chưa có số liệu" in dlg.status_label.text()

    dlg.table.selectRow(0)
    dlg.show_btn.click()
    names = {lyr.name(): lyr for lyr in QgsProject.instance().mapLayers().values()}
    assert names["Cháy MODIS 12/03/2024"].featureCount() == 1 and "1 điểm cháy" in dlg.panel.label.text()
    dlg.panel.next_btn.click()
    assert "đã cháy" in dlg.panel.label.text()
    dlg.expand()

    for row, words in ((0, "Ngày 12/03/2024 phát hiện 1 điểm cháy, nằm trong một cụm, trong đó 1 điểm trên đất rừng."),
                       (1, "Tổng diện tích đã cháy phát hiện được khoảng")):
        dlg.table.selectRow(row)
        dlg.report_btn.click()
        report, _ = dlg.report_dialog.make_report()
        assert len(report.targets) == 1
        blocks = rep.build_blocks(report)
        text = "\n".join(b.text for b in blocks if isinstance(b, rep.Paragraph))
        assert words in text and "tình hình cháy" in text and "tàu" not in text and "lượt chụp" not in text
        assert "trừ 60 ngày chưa có số liệu" in text
        assert [b for b in blocks if isinstance(b, rep.Table)][-1].headers == rep.FIRE_HEADERS
        dlg.report_dialog.close()


def test_dialog_without_any_fire(dlg, boxes, offline, tmp_path):
    _run(offline(modis=((), {date(2024, 3, 1): 1})), tmp_path)
    assert dlg.load_summary(str(tmp_path / "out" / "summary.json")) and boxes == []
    assert "Không có điểm cháy" in dlg.status_label.text() and not dlg.report_btn.isEnabled()


def test_menu_action(window):
    from vgeoint.app.dialogs.fire_monitor import FireMonitorDialog

    window.menu_bar_.fire_monitor_act.trigger()
    dialog = window.findChildren(FireMonitorDialog)[-1]
    assert dialog.isVisible()
    dialog.close()
