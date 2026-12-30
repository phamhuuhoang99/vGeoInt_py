"""Báo cáo tổng hợp nhiều khu vực: results of the checks put together, dialog, Báo cáo tin."""

import json
from datetime import date, datetime

import numpy as np
import pytest
from osgeo import gdal, ogr, osr
from qgis.PyQt.QtCore import QDate, Qt

START, END = date(2026, 12, 1), date(2026, 12, 30)
KEYS = {"sea": ("ships", "ships"), "flood": ("zones", "flood"), "fire": ("fires", "fire"),
        "construction": ("constructions", "construction")}


def _sea(index, when, ships, new=None, gone=None, **more):
    return {"index": index, "time": when, "sensor": "Sentinel-1", "visible": 100, "ships": ships, "fixed": 0, "rafts": 0,
            "doubts": 0, "beside_quay": 0, "quays": 0, "short": 0, "ai": False, "only_ai": 0, "only_cfar": 0, "new": new,
            "gone": gone, "stayed": 0, "reason": "", "picture": "", **more}


def _flood(index, when, area, change=None, **more):
    return {"index": index, "time": when, "sensor": "Sentinel-1", "visible": 100, "flood_ha": area, "zones": 1, "crop_ha": 0,
            "built_ha": 0, "wet_before_ha": 0, "change_ha": change, "references": 3, "reason": "", "picture": "", **more}


def _fire(index, when, fires=None, burnt=None, new=None, **more):
    return {"index": index, "time": when, "sensor": "VIIRS" if fires is not None else "Sentinel-2", "visible": 100,
            "fires": fires, "burnt_ha": burnt, "new_ha": new, "zones": 1, "groups": 1, "forest_fires": 0, "forest_ha": 0,
            "factories": 0, "power_mw": 3.5, "reason": "", "picture": "", **more}


def _built(index, when, area, added, before=False, **more):
    return {"index": index, "time": when, "sensor": "Sentinel-2", "visible": 100, "reason": "", "before": before,
            "new_ha": area, "added_ha": added, "zones": 2 if area else 0, "roads": 0, "filled": 0, "picture": "", **more}


@pytest.fixture
def result(tmp_path, qgis_app):
    """A result of a check on the disk, as [summary.json, change]; every image has the same picture and zone."""
    def make(kind, name, passes, start="2026-12-01", **more):
        folder = tmp_path / kind / name
        folder.mkdir(parents=True)
        key, layer_name = KEYS[kind]
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(32648)
        srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        ds = gdal.GetDriverByName("GTiff").Create(str(folder / "anh.tif"), 100, 100, 1, gdal.GDT_Byte)
        ds.SetGeoTransform((500000, 100, 0, 2300000, 0, -100))
        ds.SetProjection(srs.ExportToWkt())
        ds.GetRasterBand(1).WriteArray(np.full((100, 100), 128, np.uint8))
        ds = None
        file = ogr.GetDriverByName("GPKG").CreateDataSource(str(folder / f"{layer_name}.gpkg"))
        layer = file.CreateLayer(layer_name, srs, ogr.wkbPolygon)
        for field in ("luot", "co_dinh"):
            layer.CreateField(ogr.FieldDefn(field, ogr.OFTInteger))
        for p in passes:
            f = ogr.Feature(layer.GetLayerDefn())
            f["luot"], f["co_dinh"] = p["index"], 0
            f.SetGeometry(ogr.CreateGeometryFromWkt("POLYGON((504000 2294000,506000 2294000,506000 2296000,504000 2296000,"
                                                    "504000 2294000))"))
            layer.CreateFeature(f)
        layer = file = None
        summary = {"region": "105,20.71,105.09,20.8", "start": start, "end": "2026-12-30", key: f"X:/cu/{layer_name}.gpkg",
                   "passes": passes, **more}
        path = folder / "summary.json"
        path.write_text(json.dumps(summary), encoding="utf-8")
        return [str(path), False]
    return make


def _watch(kind, history, threshold=1, **more):
    from vgeoint.app.watches import Watch

    return Watch(**{"id": kind, "kind": kind, "name": f"Khu {kind}", "region": "105,20.71,105.09,20.8", "days": 30,
                    "max_passes": 8, "options": [], "folder": ".", "every": 2, "threshold": threshold, "history": history,
                    "summary": history[-1][0] if history else "", "checked": "2026-12-30T08:00:00", **more})


def _entry(*args, start=START, end=END, **kwargs):
    from vgeoint.app.region_report import summarize

    return summarize(_watch(*args, **kwargs), start, end)


def test_an_image_of_several_checks_counts_once(result):
    old = result("sea", "20261210_080000", [_sea(1, "03/12/2026 05:36", 6), _sea(2, "09/12/2026 05:36", 8, 4, 2)])
    # The first image of the newer result has nothing to be compared with: the older result knows
    new = result("sea", "20261222_080000", [_sea(1, "09/12/2026 05:38", 8), _sea(2, "21/12/2026 05:36", 9, 2, 1)])
    e = _entry("sea", [old, new])
    assert [r.p["ships"] for r in e.rows] == [6, 8, 9] and e.result == "9 tàu"
    assert e.change == "6 lượt tàu xuất hiện, 3 lượt rời đi" and e.best.p["ships"] == 8
    # The threshold is for the change between two images, as in the checks
    assert e.changed and not _entry("sea", [old, new], threshold=7).changed
    # Only the period
    assert [r.p["ships"] for r in _entry("sea", [old, new], start=date(2026, 12, 10)).rows] == [9]


def test_a_reading_error_does_not_replace_a_good_result(result):
    good = result("sea", "20261210_080000", [_sea(1, "09/12/2026 05:36", 8, 1, 0)])
    bad = result("sea", "20261211_080000", [_sea(1, "09/12/2026 05:36", None, reason="không đọc được ảnh")])
    assert _entry("sea", [good, bad]).result == "8 tàu"
    assert _entry("sea", [bad]).result == "Không có ảnh dùng được"


def test_flood_fire_and_construction(result):
    flood = result("flood", "1", [_flood(1, "05/12/2026 17:45", 100), _flood(2, "11/12/2026 17:45", 106, 6),
                                  _flood(3, "17/12/2026 17:45", 113, 7), _flood(4, "23/12/2026 17:45", 40, -73, visible=60)])
    e = _entry("flood", [flood], threshold=10)  # slowly, over two images
    assert e.changed and e.change == "Có lúc tăng 13 ha" and e.best.p["flood_ha"] == 113
    assert e.result == "Ngập 40 ha (chỉ quan sát được 60% khu vực)"
    assert _entry("flood", [flood], threshold=10, end=date(2026, 12, 17)).change == "Tăng 13 ha"
    late = _entry("flood", [flood], start=date(2026, 12, 20))
    assert not late.changed and late.change == "Giảm 73 ha"

    fire = result("fire", "1", [_fire(1, "05/12/2026", 2), _fire(2, "07/12/2026", 5), _fire(3, "08/12/2026 10:30", None, 20, 7)],
                  sources=["spots", "burnt"], days_missing=0)
    e = _entry("fire", [fire], threshold=100)
    assert e.changed and e.change == "7 điểm cháy, cháy thêm 7 ha" and e.best.p["fires"] == 5
    none = _entry("fire", [result("fire", "2", [], sources=["spots"], days_missing=3)])
    assert none.change == "Không phát hiện điểm cháy" and "3 ngày chưa có số liệu" in none.notes[0]

    built = result("construction", "1", [_built(1, "28/11/2026 10:30", 0, None, True), _built(2, "08/12/2026 10:30", 2, 2),
                                         _built(3, "28/12/2026 10:30", 5.5, 3.5)])
    e = _entry("construction", [built], start=date(2026, 11, 1))
    assert e.changed and e.change == "Thêm 5,5 ha" and e.result == "2 vùng, 5,5 ha" and len(e.rows) == 2


def test_what_is_missing_is_told(result, tmp_path):
    history = [result("sea", "1", [_sea(1, "20/12/2026 05:36", 6)], start="2026-12-16")]
    e = _entry("sea", history, checked="2026-12-22T08:00:00")
    assert e.notes == ["chỉ có số liệu từ ngày 16/12/2026", "kiểm tra gần nhất ngày 22/12/2026"]
    assert e.change == "Chưa có lượt trước để so sánh" and not e.changed
    assert _entry("sea", []).result == "Chưa có kết quả kiểm tra"
    assert _entry("sea", [[str(tmp_path / "da_xoa" / "summary.json"), True]]).result == "Chưa có kết quả kiểm tra"
    assert _entry("sea", history, start=END).result == "Không có ảnh trong kỳ"


@pytest.fixture
def dialog(window, result, qtbot):
    from vgeoint.common.utils import settings

    settings().remove("RegionReport")
    today = datetime.now()
    day, day_before = f"{today:%d/%m/%Y} 00:10", f"{datetime.fromordinal(today.toordinal() - 3):%d/%m/%Y} 00:10"
    scheduler = window.watch_scheduler
    scheduler._timer.stop()
    now = today.isoformat(timespec="seconds")
    scheduler.watches = [
        _watch("sea", [result("sea", "1", [_sea(1, day_before, 6, picture="D:/cu/anh.tif"),
                                           _sea(2, day, 9, 4, 1, picture="D:/cu/anh.tif")], start="2020-01-01")], checked=now),
        _watch("flood", [result("flood", "1", [_flood(1, day, 5, 1)], start="2020-01-01")], threshold=10, checked=now),
        _watch("construction", [], checked="")]
    window.main_controller.watches()
    from vgeoint.app.dialogs.region_report import RegionReportDialog
    from vgeoint.app.dialogs.watches import WatchesDialog

    window.findChildren(WatchesDialog)[-1].regions_btn.click()
    d = window.findChildren(RegionReportDialog)[-1]
    return d


def test_dialog_and_report(window, dialog, tmp_path):
    from vgeoint.app import intel_report as rep

    d = dialog
    cells = [[d.table.item(r, c).text() for c in range(6)] for r in range(3)]
    assert cells[0][2] == "2" and cells[0][4:] == ["9 tàu", "4 lượt tàu xuất hiện, 1 lượt rời đi"]
    assert cells[2][4] == "Chưa có kết quả kiểm tra"
    assert d.table.item(0, 0).font().bold() and not d.table.item(1, 0).font().bold()
    assert d.status_label.text().startswith("1/3 khu vực")
    d.table.item(2, 0).setCheckState(Qt.CheckState.Unchecked)
    assert d.status_label.text().startswith("1/2 khu vực")
    d.report_btn.click()
    assert not d.isVisible()
    dialog = window.region_report_dialog
    report, sheet = dialog.make_report()
    assert sheet is None and report.template == "regions"
    assert [s.heading for s in report.sections] == ["Tổng hợp các khu vực", "Khu sea (biển)"]
    assert [row[1] for row in report.sections[0].tables[0]["rows"]] == ["Khu sea", "Khu flood"]
    assert "Có 1 khu vực biến động" in report.sections[0].paragraphs[0]
    # The figure: the picture with the ships of the image, in red
    (caption, image), = report.sections[1].images
    assert "9 tàu" in caption and image.width() == 2000
    reds = sum(image.pixelColor(x, y).red() > 200 and image.pixelColor(x, y).green() < 60
               for x in range(0, 2000, 4) for y in range(300, image.height() - 200, 4))
    assert reds > 50
    path = str(tmp_path / "tong_hop.docx")
    rep.write_docx(path, report, sheet)
    assert (tmp_path / "tong_hop.docx").stat().st_size > 10_000
    # A part can be left out
    dialog.section_list.item(1).setCheckState(Qt.CheckState.Unchecked)
    assert [s.key for s in dialog.checked_sections()] == ["region|all"]
    dialog.close()


def test_period_and_details(window, dialog):
    d = dialog
    assert d.period_combo.currentText() == "7 ngày qua"
    d.start_date.setDate(QDate.currentDate().addDays(-1))
    assert d.period_combo.currentText() == "Tự chọn" and d.table.item(0, 2).text() == "1"
    d.period_combo.setCurrentIndex(2)
    assert d.start_date.date() == QDate.currentDate().addDays(-30) and d.table.item(0, 2).text() == "2"
    d.start_date.setDate(d.end_date.date())
    d.end_date.setDate(d.end_date.date().addDays(-5))
    assert not d.report_btn.isEnabled() and "trước ngày kết thúc" in d.status_label.text()
    d.period_combo.setCurrentIndex(0)
    # The progress of a check does not read everything again; another name does
    entries = d.entries
    window.watch_scheduler.changed.emit()
    assert d.entries is entries
    window.watch_scheduler.watches[0].name = "Cảng"
    window.watch_scheduler.changed.emit()
    assert d.table.item(0, 0).text() == "Cảng"
    d.details_check.setChecked(True)
    d.report_btn.click()
    names = [s.name for s in window.region_report_dialog.checked_sections()]
    assert names == ["Bảng tổng hợp các khu vực", "Cảng (biển)", "Khu flood (ngập lụt)"]
    window.region_report_dialog.close()


def test_nothing_changed_and_nothing_watched(window, result, qtbot):
    from vgeoint.app.region_report import sections

    quiet = _entry("flood", [result("flood", "1", [_flood(1, "05/12/2026 17:45", 5, 1)])], threshold=10)
    (only,) = sections([quiet], START, END)
    assert "Không khu vực nào" in only.paragraphs[0] and "Sentinel-1" in only.source
    window.watch_scheduler.watches = []
    d = window.main_controller.region_report()
    assert not d.report_btn.isEnabled() and "Giám sát định kỳ" in d.status_label.text()
    d.close()
