"""Giám sát công trình mới: detection on synthetic images, whole run without the network, dialog, Lập báo cáo tin."""

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pytest

SHAPE = (300, 400)  # 3 x 4 km
SITE = (slice(100, 160), slice(200, 300))  # 60 ha
ROAD = (slice(230, 233), slice(60, 390))  # 3.3 km, 30 m wide
LAKE = (slice(0, 80), slice(0, 100))
LOOKS = {"green": (400, 3500, 1800), "bare": (1800, 2400, 2800), "water": (300, 200, 100), "ash": (500, 900, 1900)}
NONE = slice(0, 0)


@pytest.fixture
def boxes(monkeypatch):
    from qgis.PyQt.QtWidgets import QMessageBox

    calls = []
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda parent, title, text, *a, _k=kind: calls.append((_k, text)))
    return calls


@pytest.fixture
def offline(monkeypatch):
    """The script on made-up images [(date, {part: look} or None = unreadable, cloudy columns)]."""
    from vgeoint.ai.scripts import construction_monitor as cm

    def use(images, cover=None):
        cover = np.full(SHAPE, 10, np.uint8) if cover is None else cover
        dated = [(datetime(*day, 3, tzinfo=timezone.utc), [{"properties": {"eo:cloud_cover": 5}, "parts": parts,
                                                            "cloud": cloud}]) for day, parts, cloud in images]

        def read_many(items, requests, grid, offsets=None):
            if items[0]["parts"] is None:
                raise RuntimeError("connection lost")
            out = []
            for name, *_ in requests:
                at = {"B04": 0, "B08": 1, "B11": 2}.get(name, 0)
                a = np.full(SHAPE, 4 if name == "SCL" else LOOKS["green"][at], np.float32)
                for part, look in ([(LAKE, "water")] + [(p, v) for v, p in items[0]["parts"]]):
                    if name != "SCL":
                        a[part] = LOOKS[look][at]
                a[:, items[0]["cloud"]] = 9 if name == "SCL" else 8000
                out.append(a)
            return out

        grid = cm.sea.make_grid((107.0, 10.74, 107.04, 10.77))
        x0, _, _, y1 = grid.bounds
        grid = SimpleNamespace(srs=grid.srs, wkt=grid.wkt, bounds=(x0, y1 - 3000, x0 + 4000, y1), width=SHAPE[1],
                               height=SHAPE[0], transform=grid.transform)
        monkeypatch.setattr(cm.sea, "make_grid", lambda bbox: grid)
        monkeypatch.setattr(cm.sea, "find_passes", lambda sensor, bbox, start, end, max_cloud=80: [
            d for d in dated if start <= f"{d[0]:%Y-%m-%d}" < end])
        monkeypatch.setattr(cm.sea, "read_many", read_many)
        monkeypatch.setattr(cm.sea, "land_cover", lambda bbox, grid: cover)
        return cm
    return use


def _year(parts=()):
    """Images of the year before the period."""
    return [((2023, m, 10), list(parts), NONE) for m in (2, 5, 8, 11)]


def _run(cm, tmp_path, **changes):
    args = SimpleNamespace(**{"region": "107.0,10.74,107.04,10.77", "start": "2024-01-01", "end": "2024-12-31",
                              "max_passes": 12, "min_area": 0.5, "crops": True, "output": str(tmp_path / "out"), **changes})
    cm.run(args)
    return json.loads((tmp_path / "out" / "summary.json").read_text(encoding="utf-8"))


def _areas(summary):
    return [p["new_ha"] for p in summary["passes"] if not p["before"]]


def test_site_road_and_when_they_appeared(offline, tmp_path):
    from osgeo import ogr

    site, both = [("bare", SITE)], [("bare", SITE), ("bare", ROAD)]
    summary = _run(offline(_year() + [((2024, 1, 15), [], NONE), ((2024, 3, 15), site, NONE), ((2024, 6, 15), both, NONE),
                                      ((2024, 9, 15), both, NONE)]), tmp_path)
    before, none, first, second, last = summary["passes"]
    assert before["before"] and before["picture"] and before["time"].startswith("10/11/2023") and before["added_ha"] is None
    assert none["new_ha"] == 0 and first["new_ha"] == pytest.approx(60, rel=0.03) and first["zones"] == 1
    assert last["new_ha"] == pytest.approx(60 + 9.9, rel=0.05) and second["added_ha"] == pytest.approx(9.9, rel=0.2)
    assert last["roads"] == 1 and last["added_ha"] == 0
    source = ogr.Open(summary["constructions"])
    zones = [(f["hang"], f["loai"], f["xuat_hien"], f["truoc_day"], f["dien_tich_ha"], f.GetGeometryRef().GetArea() / 1e4)
             for f in source.GetLayer(0) if f["luot"] == last["index"]]
    assert [z[:4] for z in zones] == [(1, "Nghi công trình mới, san ủi đất", "15/03/2024", "rừng"),
                                      (2, "Nghi đường mới", "15/06/2024", "rừng")]
    assert all(z[4] == pytest.approx(z[5], abs=0.06) for z in zones)


def test_ground_must_stay_bare(offline, tmp_path):
    seen_once = [((2024, 3, 15), [], NONE), ((2024, 9, 15), [("bare", SITE)], NONE)]
    assert _areas(_run(offline(_year() + seen_once), tmp_path)) == [0, 0]
    green_again = [((2024, m, 15), [("bare", SITE)] if m < 9 else [], NONE) for m in (3, 6, 9)]
    assert _areas(_run(offline(_year() + green_again), tmp_path, output=str(tmp_path / "out"))) == [0, 0, 0]


def test_what_was_bare_or_burnt_before_is_not_new(offline, tmp_path):
    bare = [("bare", SITE)]
    assert _areas(_run(offline(_year(bare) + [((2024, m, 15), bare, NONE) for m in (3, 9)]), tmp_path)) == [0, 0]
    begun = _year()[:-1] + [((2023, 11, 10), bare, NONE)]
    assert _areas(_run(offline(begun + [((2024, m, 15), bare, NONE) for m in (3, 9)]), tmp_path)) == [0, 0]
    assert _areas(_run(offline(_year() + [((2024, m, 15), [("ash", SITE)], NONE) for m in (3, 9)]), tmp_path)) == [0, 0]


def test_a_field_between_two_crops_is_not_new(offline, tmp_path):
    bare, year = [("bare", SITE)], _year()
    year[1] = ((2023, 5, 10), [("bare", SITE)], NONE)  # bare between two crops, the year before too
    short = [((2024, 6, 1), [], NONE), ((2024, 10, 20), bare, NONE), ((2024, 11, 10), bare, NONE), ((2024, 12, 20), bare, NONE)]
    assert _areas(_run(offline(year + short), tmp_path)) == [0, 0, 0, 0]
    lasting = [((2024, m, 15), bare, NONE) for m in (3, 6, 9)]
    assert _areas(_run(offline(year + lasting), tmp_path))[-1] == pytest.approx(60, rel=0.03)


def test_filled_water(offline, tmp_path):
    part = (slice(10, 60), slice(10, 80))
    summary = _run(offline(_year() + [((2024, m, 15), [("bare", part)], NONE) for m in (3, 6, 9)]), tmp_path)
    last = summary["passes"][-1]
    assert last["filled"] == 1 and last["new_ha"] == pytest.approx(35, rel=0.05)


def test_clouds_and_an_unreadable_image(offline, tmp_path):
    site = [("bare", SITE)]
    images = [((2024, 2, 15), site, slice(180, 400)), ((2024, 4, 15), None, NONE), ((2024, 6, 15), site, slice(0, 390)),
              ((2024, 8, 15), site, NONE), ((2024, 10, 15), site, NONE)]
    _, hidden, lost, cloudy, seen, last = _run(offline(_year() + images), tmp_path)["passes"]
    assert hidden["new_ha"] == 0 and seen["new_ha"] == last["new_ha"] == pytest.approx(60, rel=0.03)
    assert lost["reason"] == "không đọc được ảnh" and cloudy["reason"] == "nhiều mây"


def test_a_field_waits_longer_than_forest(offline, tmp_path):
    cover = np.full(SHAPE, 10, np.uint8)
    cover[100:160, 250:300] = 40
    images = _year() + [((2024, m, 15), [("bare", SITE)] if m > 2 else [], NONE) for m in (2, 9, 10, 11)]
    assert _areas(_run(offline(images, cover), tmp_path))[-1] == pytest.approx(30, rel=0.03)
    ragged = [("bare", (slice(200 + 10 * (i % 2), 206 + 10 * (i % 2)), slice(100 + 6 * i, 108 + 6 * i))) for i in range(3)]
    images = _year() + [((2024, m, 15), ragged, NONE) for m in (3, 6)]
    assert _run(offline(images), tmp_path, min_area=0.2)["passes"][-1]["roads"] == 0


def test_cropland_can_be_left_out(offline, tmp_path):
    cover = np.full(SHAPE, 10, np.uint8)
    cover[100:160, 250:300] = 40
    images = _year() + [((2024, m, 15), [("bare", SITE)], NONE) for m in (3, 6, 9)]
    assert _areas(_run(offline(images, cover), tmp_path, crops=False))[-1] == pytest.approx(30, rel=0.03)


@pytest.mark.parametrize("images, changes, message", [
    ([((2024, 3, 15), [], NONE), ((2024, 9, 15), [], NONE)], {}, "một năm trước"),
    (_year() + [((2024, 3, 15), [], NONE)], {}, "ít nhất 2 ảnh"),
    (_year() + [((2024, 3, 15), None, NONE), ((2024, 9, 15), [], NONE)], {}, "ít nhất 2"),
    (_year(), {"end": "2024-02-01"}, "2 tháng")])
def test_run_errors(offline, tmp_path, images, changes, message):
    with pytest.raises(RuntimeError, match=message):
        _run(offline(images), tmp_path, **changes)


def test_images_are_spread_over_the_period():
    from vgeoint.ai.scripts import construction_monitor as cm

    start = date(2024, 1, 1)
    passes = [(datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=5 * i),
               [{"properties": {"eo:cloud_cover": (i * 7) % 60}}]) for i in range(20)]
    chosen = cm.choose(passes, 4, start, start + timedelta(days=100))
    assert [(p[0].date() - start).days // 25 for p in chosen] == [0, 1, 2, 3]
    assert chosen[0][1][0]["properties"]["eo:cloud_cover"] == 0


# ---------------------------------------------------------------------- dialog
@pytest.fixture
def dlg(window, tmp_path):
    from vgeoint.app.dialogs.construction_monitor import ConstructionMonitorDialog
    from vgeoint.common.utils import settings

    settings().remove("ConstructionMonitor")
    d = ConstructionMonitorDialog(window, window.map_canvas, window.layer_tree_view)
    d.folder_edit.setText(str(tmp_path / "result"))
    return d


def test_dialog_inputs(dlg, boxes, monkeypatch):
    from vgeoint.ai.runner import ScriptRunner

    started = []
    monkeypatch.setattr(ScriptRunner, "start_script", lambda self, name, args: started.append((name, args)))
    assert dlg.start_date.date().daysTo(dlg.end_date.date()) == 365
    dlg.start_date.setDate(dlg.end_date.date().addDays(-30))
    dlg.run_btn.click()
    assert started == [] and "2 tháng" in boxes[-1][1]
    dlg.start_date.setDate(dlg.end_date.date().addDays(-200))
    dlg.run_btn.click()
    (name, args), = started
    assert name == "construction_monitor.py" and "--crops" in args and args[args.index("--min_area") + 1] == "0.5"


def test_dialog_result_map_and_report(dlg, boxes, offline, tmp_path):
    from qgis.core import QgsProject

    from vgeoint.app import intel_report as rep

    many = [("bare", (slice(y, y + 15), slice(x, x + 15))) for y in range(90, 280, 40) for x in range(20, 380, 60)]  # 30
    _run(offline(_year() + [((2024, m, 15), many, NONE) for m in (3, 6)]), tmp_path)
    assert dlg.load_summary(str(tmp_path / "out" / "summary.json")) and boxes == []
    cells = [[dlg.table.item(r, c).text() for c in range(7)] for r in range(3)]
    assert cells[0][3:6] == ["–"] * 3 and "để so sánh" in cells[0][6]
    assert cells[1][4].startswith("+") and cells[2][4] == "0,0" and cells[2][5] == "30"
    dlg.table.selectRow(0)
    assert dlg.show_btn.isEnabled() and not dlg.report_btn.isEnabled()
    dlg.show_btn.click()
    assert "để so sánh" in dlg.panel.label.text()
    dlg.panel.next_btn.click()
    assert "30 vùng mới" in dlg.panel.label.text()
    names = {lyr.name(): lyr for lyr in QgsProject.instance().mapLayers().values()}
    assert names["Công trình mới Sentinel-2 15/03/2024 10:00"].featureCount() == 30
    dlg.expand()

    dlg.table.selectRow(2)
    dlg.report_btn.click()
    days = [g for g in QgsProject.instance().layerTreeRoot().findGroups() if g.name().endswith(" – Giám sát công trình mới")]
    assert [(g.name()[:10], len(g.findLayers()), g.itemVisibilityChecked(), g.isExpanded()) for g in days] == [
        ("15/06/2024", 3, True, True), ("15/03/2024", 2, False, False), (days[2].name()[:10], 2, False, False)]
    assert not any(node.isExpanded() for node in days[0].findLayers())
    report, _ = dlg.report_dialog.make_report()
    assert len(report.targets) == 20 and report.targets[0].note.startswith("Thấy từ ảnh 15/03/2024. Rộng khoảng")
    blocks = rep.build_blocks(report)
    text = "\n".join(b.text for b in blocks if isinstance(b, rep.Paragraph))
    assert "xây dựng công trình mới" in text and "20 vùng lớn nhất trong tổng số 30" in text and "tàu" not in text
    assert [b for b in blocks if isinstance(b, rep.Table)][-1].headers == rep.CONSTRUCTION_HEADERS
    dlg.report_dialog.close()


def test_menu_action(window):
    from vgeoint.app.dialogs.construction_monitor import ConstructionMonitorDialog

    window.menu_bar_.construction_monitor_act.trigger()
    dialog = window.findChildren(ConstructionMonitorDialog)[-1]
    assert dialog.isVisible()
    dialog.close()


def test_compare_from_the_small_panel(dlg, window, boxes, offline, tmp_path):
    site = [("bare", SITE)]
    _run(offline(_year() + [((2024, 3, 15), site, NONE), ((2024, 6, 15), None, NONE), ((2024, 9, 15), site, NONE)]), tmp_path)
    assert dlg.load_summary(str(tmp_path / "out" / "summary.json"))
    dlg.table.selectRow(1)
    dlg.show_btn.click()
    dlg.panel.compare_btn.click()
    view = window.compare_view
    assert view.active and [lyr.name()[-16:-6] for lyr in view.pair()] == ["10/11/2023", "15/03/2024"]
    dlg.panel.next_btn.click()  # the other days take the right side
    assert [lyr.name()[-16:-6] for lyr in view.pair()] == ["10/11/2023", "15/09/2024"]
    dlg.panel.compare_btn.click()
    assert not view.active
