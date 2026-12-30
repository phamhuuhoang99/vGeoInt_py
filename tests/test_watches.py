"""Giám sát định kỳ: verdict of a check without the network, scheduler with a false runner, dialogs, message bar."""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from qgis.PyQt.QtCore import QDate, QDateTime, Qt


# ---------------------------------------------------------------- one check
@pytest.fixture
def sm(qgis_app):
    from vgeoint.ai.scripts import scheduled_monitor

    return scheduled_monitor


def _ship_pass(index, day, ships, new, gone, reason="", hour="17:45"):
    return {"index": index, "time": f"{day:02}/12/2026 {hour}", "sensor": "Sentinel-1", "ships": ships, "new": new,
            "gone": gone, "reason": reason, "visible": 100, "picture": ""}


def _s1(*days):
    return [f"s1 2026-12-{d:02}T10:45" for d in days]


def _compare(sm, kind, passes, found, state, threshold=1, folder="", **summary):
    return sm.compare(kind, {"passes": passes, **summary}, folder, found, state, threshold, "2026-12-30")


def test_sea_first_check_is_the_reference_then_changes(sm):
    passes = [_ship_pass(1, 5, 8, None, None), _ship_pass(2, 17, 9, 3, 2)]
    first = _compare(sm, "sea", passes, _s1(5, 17), {"previous": []})
    assert first["first"] and not first["alert"] and first["text"] == "17/12/2026 17:45: 9 tàu, 3 xuất hiện, 2 rời đi"
    # the same day published again with its hour moved: known; the 29th: new
    passes += [_ship_pass(3, 29, 9, 0, 0)]
    found = [*_s1(5), "s1 2026-12-17T10:41", *_s1(29)]
    quiet = _compare(sm, "sea", passes, found, {**first["state"], "previous": []})
    assert not quiet["first"] and not quiet["alert"] and quiet["index"] == 3
    passes[-1] = _ship_pass(3, 29, 14, 5, 0)
    told = _compare(sm, "sea", passes, found, {**first["state"], "previous": []}, threshold=5)
    assert told["alert"] and "5 xuất hiện" in told["text"]
    assert not _compare(sm, "sea", passes, found, {**first["state"], "previous": []}, threshold=6)["alert"]


def test_unreadable_image_is_looked_at_again(sm):
    state = {"images": _s1(5), "previous": []}
    answer = _compare(sm, "sea", [_ship_pass(1, 5, 8, None, None), _ship_pass(2, 17, None, None, None, sm.UNREADABLE)],
                      _s1(5, 17), state)
    assert not answer["alert"] and "không dùng được" in answer["text"] and answer["state"]["images"] == _s1(5)
    cloudy = _compare(sm, "sea", [_ship_pass(2, 17, None, None, None, "nhiều mây")], _s1(5, 17), state)
    assert cloudy["state"]["images"] == _s1(5, 17)


def _flood_pass(index, day, flood, change):
    return {"index": index, "time": f"{day:02}/12/2026 17:45", "sensor": "Sentinel-1", "flood_ha": flood,
            "change_ha": change, "reason": ""}


def test_slow_flood_adds_up_over_the_checks(sm):
    state = {"images": _s1(5), "previous": []}
    a = _compare(sm, "flood", [_flood_pass(1, 5, 100, None), _flood_pass(2, 11, 106, 6)], _s1(5, 11), state, 10)
    assert not a["alert"] and a["state"]["pending"] == 6
    b = _compare(sm, "flood", [_flood_pass(1, 11, 106, None), _flood_pass(2, 17, 113, 7)], _s1(11, 17),
                 {**a["state"], "previous": []}, 10)
    assert b["alert"] and b["state"]["pending"] == 0 and "tăng 13 ha" in b["text"]
    c = _compare(sm, "flood", [_flood_pass(1, 17, 113, None), _flood_pass(2, 23, 40, -73)], _s1(17, 23),
                 {**b["state"], "previous": []}, 10)
    assert not c["alert"] and c["state"]["pending"] == 0


def _fires(index, day, count):
    return {"index": index, "time": f"{day:02}/12/2026", "sensor": "VIIRS", "fires": count, "reason": "", "new_ha": None,
            "burnt_ha": None}


def test_fires_of_the_same_day_are_told_once(sm):
    extra = {"sources": ["spots", "burnt"], "days_checked": 30, "problems": []}
    first = _compare(sm, "fire", [_fires(1, 20, 4), _fires(2, 29, 2)], [], {"previous": []}, **extra)
    assert first["first"] and not first["alert"] and "mới" not in first["text"]
    state = {**first["state"], "previous": [], "checked": "2026-12-29"}
    assert state["images"] == []
    same = _compare(sm, "fire", [_fires(1, 20, 4), _fires(2, 29, 2)], [], state, **extra)
    assert not same["first"] and not same["alert"] and same["text"] == "không có điểm cháy mới"
    more = _compare(sm, "fire", [_fires(1, 20, 9), _fires(2, 29, 5), _fires(3, 30, 1)], [], state, **extra)
    assert more["alert"] and more["text"].startswith("4 điểm cháy mới, nhiều nhất ngày 29/12/2026")  # the 20th: too old
    assert more["index"] == 2


def test_burnt_zone_is_told_whatever_the_threshold(sm):
    image = {"index": 1, "time": "28/12/2026 10:15", "sensor": "Sentinel-2", "fires": None, "burnt_ha": 12, "new_ha": 7,
             "reason": ""}
    extra = {"sources": ["burnt"], "days_checked": 0, "problems": []}
    answer = _compare(sm, "fire", [image], ["s2 2026-12-28T03:15"], {"images": [], "previous": []}, 50, **extra)
    assert answer["alert"] and "cháy thêm 7 ha (28/12/2026 10:15)" in answer["text"]
    failed = _compare(sm, "fire", [image], ["s2 2026-12-28T03:15"], {"images": [], "previous": []}, 50,
                      **{**extra, "problems": ["NASA"]})
    assert failed["state"]["images"] == []


def _construction(folder: Path, boxes):
    """Result with these squares (x, side in metres) in its last row."""
    from osgeo import ogr, osr

    folder.mkdir()
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32648)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(folder / "construction.gpkg"))
    layer = ds.CreateLayer("construction", srs, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("luot", ogr.OFTInteger))
    for x, side in boxes:
        f = ogr.Feature(layer.GetLayerDefn())
        f.SetField("luot", 2)
        f.SetGeometry(ogr.CreateGeometryFromWkt(f"POLYGON(({x} 0,{x + side} 0,{x + side} {side},{x} {side},{x} 0))"))
        layer.CreateFeature(f)
    f = layer = ds = None  # the feature lets go of the file too
    row = {"sensor": "Sentinel-2", "reason": "", "new_ha": 1.0, "zones": len(boxes)}
    passes = [{**row, "index": 1, "time": "01/12/2026 10:15", "before": True},
              {**row, "index": 2, "time": "28/12/2026 10:15", "before": False}]
    (folder / "summary.json").write_text(json.dumps({"passes": passes}), encoding="utf-8")
    return passes, str(folder / "summary.json")


def test_construction_only_zones_not_seen_before(sm, tmp_path):
    _, old = _construction(tmp_path / "old", [(0, 100)])
    passes, _ = _construction(tmp_path / "same", [(10, 100)])
    state = {"images": [], "previous": [old, str(tmp_path / "gone" / "summary.json")]}
    found = ["s2 2026-12-28T03:15"]
    assert not _compare(sm, "construction", passes, found, state, folder=str(tmp_path / "same"))["alert"]
    passes, _ = _construction(tmp_path / "more", [(10, 100), (500, 120)])
    answer = _compare(sm, "construction", passes, found, state, folder=str(tmp_path / "more"))
    assert answer["alert"] and "1 vùng chưa thấy ở lần trước, 1,4 ha" in answer["text"] and answer["index"] == 2


@pytest.mark.parametrize("known, runs", [(["s1 2026-12-17T10:45"], False), ([], True)])
def test_script_stops_without_a_new_image(sm, tmp_path, monkeypatch, known, runs):
    from vgeoint.ai.scripts import sea_monitor

    when = datetime(2026, 12, 17, 10, 45, tzinfo=timezone.utc)
    monkeypatch.setattr(sm.sea, "find_passes", lambda sensor, *a: [(when, [])] if sensor == "s1" else [])
    ran, answers = [], []

    def main():
        ran.append(sys.argv[1:])
        path = tmp_path / "summary.json"
        path.write_text(json.dumps({"passes": [_ship_pass(1, 17, 8, 2, 0)]}), encoding="utf-8")
        sea_monitor.result(output="", summary=str(path))

    monkeypatch.setattr(sea_monitor, "main", main)
    monkeypatch.setattr(sea_monitor, "result", sea_monitor.result)  # put back afterwards
    monkeypatch.setattr(sm, "result", lambda **data: answers.append(data))
    (tmp_path / "state.json").write_text(json.dumps({"images": known, "threshold": 2, "previous": []}), encoding="utf-8")
    argv = ["--region=107,10,107.1,10.1", "--start", "2026-12-01", "--end", "2026-12-30", "--sensors", "s1"]
    monkeypatch.setattr(sys, "argv", ["x", "--kind", "sea", "--state", str(tmp_path / "state.json"), "--", *argv])
    sm.main()
    (answer,) = answers
    assert answer["new"] is runs and answer["alert"] is runs and ran == ([argv] if runs else [])


# ---------------------------------------------------------------- scheduler
@pytest.fixture
def runs(monkeypatch):
    """The scripts that would be started: [(runner, arguments)]."""
    from vgeoint.ai.runner import ScriptRunner

    started = []
    monkeypatch.setattr(ScriptRunner, "start_script", lambda self, name, args: started.append((self, args)))
    return started


@pytest.fixture
def scheduler(window, tmp_path):
    from vgeoint.app.watches import SETTINGS_KEY
    from vgeoint.common.utils import settings

    settings().remove(SETTINGS_KEY)
    window.watch_scheduler.watches = []
    yield window.watch_scheduler
    settings().remove(SETTINGS_KEY)


def _watch(tmp_path, key="a", kind="sea", **changes):
    from vgeoint.app.watches import Watch

    return Watch(**{"id": key, "kind": kind, "name": f"Khu {key}", "region": "107,10,107.1,10.1", "days": 30, "max_passes": 8,
                    "options": ["--coast", "200"], "folder": str(tmp_path / f"dinhky_{key}"), "every": 2, "threshold": 1,
                    **changes})


def _answer(runner, args, **changes):
    """Ends the check as the script does."""
    folder = Path(args[args.index("--output") + 1])
    answer = {"type": "result", "new": True, "first": False, "alert": False, "text": "9 tàu", "index": 1,
              "summary": str(folder / "summary.json"), "state": {"images": ["s1 2026-12-17T10:45"]}, **changes}
    if answer["new"]:
        (folder / "summary.json").write_text("{}", encoding="utf-8")
    runner.event_received.emit(answer)
    runner.finished.emit(0, False)
    return folder


def test_checks_one_after_the_other(scheduler, runs, tmp_path, qtbot):
    a, b = _watch(tmp_path), _watch(tmp_path, "b")
    scheduler.add(a)
    scheduler.add(b)
    (runner, args), = runs
    assert scheduler.current is a and scheduler.waiting(b)
    assert args[args.index("--end") + 1] == QDate.currentDate().toString("yyyy-MM-dd") and "--coast" in args
    with qtbot.waitSignal(scheduler.first_result):
        _answer(runner, args, first=True)
    assert a.text == "9 tàu" and not a.alert and not a.due(QDateTime.currentDateTime())
    qtbot.waitUntil(lambda: len(runs) == 2)
    assert scheduler.current is b
    _answer(*runs[1], first=True)
    qtbot.wait(20)
    assert len(runs) == 2 and scheduler.current is None
    assert a.due(QDateTime.currentDateTime().addDays(2)) and not a.due(QDateTime.currentDateTime().addDays(1))
    a.active = False
    assert not a.due(QDateTime.currentDateTime().addDays(2))


def test_list_is_kept_for_the_next_start(scheduler, runs, tmp_path):
    from vgeoint.app.watches import WatchScheduler

    scheduler.add(_watch(tmp_path))
    _answer(*runs[0], first=True)
    again = WatchScheduler()
    assert [w.name for w in again.watches] == ["Khu a"] and again.watches[0].state == {"images": ["s1 2026-12-17T10:45"]}
    again.shutdown()


def test_waits_while_another_script_runs(scheduler, runs, tmp_path):
    from vgeoint.ai.runner import task_monitor

    task_monitor().add(1, "Huấn luyện")
    try:
        scheduler.add(_watch(tmp_path))
        assert runs == [] and scheduler.waiting(scheduler.watches[0])
    finally:
        task_monitor().remove(1)
    scheduler.tick()
    assert len(runs) == 1


def test_failure_is_tried_again_later(scheduler, runs, tmp_path, qtbot):
    w = _watch(tmp_path)
    scheduler.add(w)
    runner, args = runs[0]
    runner.output_line.emit("[10:00:00] [ERROR] Không kết nối được")
    runner.finished.emit(1, False)
    qtbot.wait(20)
    now = QDateTime.currentDateTime()
    assert w.error == "Không kết nối được" and len(runs) == 1 and not w.due(now) and w.due(now.addSecs(2 * 3600))
    assert not Path(args[args.index("--output") + 1]).exists()


def test_old_results_without_change_are_deleted(scheduler, runs, tmp_path):
    w = _watch(tmp_path)
    scheduler.watches = [w]
    folders = []
    for i in range(7):
        w.checked = ""
        folder = tmp_path / "dinhky_a" / f"run{i}"  # a second between two checks, in the app
        folder.mkdir(parents=True)
        (folder / "summary.json").write_text("{}", encoding="utf-8")
        scheduler._output = folder
        scheduler._succeed(w, {"new": True, "first": i == 0, "alert": i == 1, "text": str(i), "index": 1,
                               "summary": str(folder / "summary.json"), "state": {}})
        scheduler.seen(w)
        folders.append(folder)
    assert [f.exists() for f in folders] == [False, True, False, True, True, True, True]
    assert len(w.history) == 5
    scheduler._remove_folder(tmp_path)  # not a folder of a check
    assert tmp_path.exists()


def test_stop_and_close(scheduler, runs, tmp_path):
    w = _watch(tmp_path)
    scheduler.add(w)
    scheduler.stop()
    assert scheduler.current is None and w.error == "Đã dừng"
    scheduler.check_now(w)
    scheduler.shutdown()
    assert scheduler.current is None and not scheduler._timer.isActive()


# ------------------------------------------------------------------ dialogs
def _monitor(window, kind, tmp_path):
    d = window.main_controller.open_monitor(kind)
    d.folder_edit.setText(str(tmp_path / "result"))
    return d


@pytest.mark.parametrize("kind", ["sea", "flood", "fire", "construction"])
def test_watch_made_from_each_dialog(window, scheduler, runs, tmp_path, kind):
    from vgeoint.app.watches import KINDS, watch_of

    d = _monitor(window, kind, tmp_path)
    if kind == "sea":
        d.ai_check.setEnabled(True)
        d.ai_check.setChecked(True)
    w = watch_of(d, "Thử", 3, 2)
    assert w.kind == kind and w.region == d.region_text() and KINDS[kind].module + ".py" == d.script
    assert w.days == d.start_date.date().daysTo(d.end_date.date())
    assert "--ai_model" not in w.options and w.ai is (kind == "sea")
    today = QDate(2027, 3, 1)
    args = w.arguments(today, tmp_path)
    assert args[args.index("--start") + 1] == today.addDays(-w.days).toString("yyyy-MM-dd")
    if kind == "flood":
        assert w.dry == [80, 20] and args.count("--dry_start") == 1
        assert args[args.index("--dry_end") + 1] == today.addDays(-w.days - 20).toString("yyyy-MM-dd")
        d.dry_start_date.setDate(d.dry_start_date.date().addDays(-5))
        fixed = watch_of(d, "Thử", 3, 2)
        assert fixed.dry is None and fixed.options[fixed.options.index("--dry_start") + 1] == d.dry_start_date.date().toString("yyyy-MM-dd")
    d.close()


def test_add_from_the_monitoring_dialog(window, scheduler, runs, tmp_path, monkeypatch):
    from vgeoint.app.dialogs import watches as dialogs

    d = _monitor(window, "sea", tmp_path)
    d.area_edit.setText("")

    def fill(ask):
        assert not ask.ok_btn.isEnabled()
        ask.name_edit.setText("Cam Ranh")
        ask.every_spin.setValue(5)
        return ask.DialogCode.Accepted

    monkeypatch.setattr(dialogs.WatchEditDialog, "exec", fill)
    d.watch_btn.click()
    assert not d.isVisible() and [(w.name, w.every) for w in scheduler.watches] == [("Cam Ranh", 5)] and len(runs) == 1
    listing = window.findChildren(dialogs.WatchesDialog)[-1]
    assert listing.isVisible() and listing.table.item(0, 0).text() == "Cam Ranh"
    assert listing.table.item(0, 4).text().startswith("Đang kiểm tra") and listing.check_btn.text() == "Dừng kiểm tra"
    runs[0][0].event_received.emit({"type": "progress", "value": 40})
    assert "40%" in listing.table.item(0, 4).text()
    _answer(*runs[0], first=True)
    assert listing.table.item(0, 5).text() == "9 tàu" and listing.view_btn.isEnabled()
    listing.table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
    assert not scheduler.watches[0].active and listing.table.item(0, 4).text() == "Tạm dừng"
    listing.remove_btn.click()
    assert scheduler.watches == [] and not listing.empty_label.isHidden() and listing.table.isHidden()
    listing.close()


@pytest.mark.parametrize("report", [False, True])
def test_change_is_told_and_opened(window, scheduler, runs, tmp_path, report):
    from osgeo import gdal, ogr, osr
    from qgis.PyQt.QtWidgets import QPushButton

    from vgeoint.app.dialogs.sea_monitor import SeaMonitorDialog

    w = _watch(tmp_path, region="107.0,10.0,107.02,10.02")
    scheduler.add(w)
    folder = Path(runs[0][1][runs[0][1].index("--output") + 1])
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32648)
    picture = gdal.GetDriverByName("GTiff").Create(str(folder / "p.tif"), 200, 200, 3)
    picture.SetGeoTransform((700000, 10, 0, 1106000, 0, -10))
    picture.SetProjection(srs.ExportToWkt())
    picture = None
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(folder / "ships.gpkg"))
    layer = ds.CreateLayer("ships", srs, ogr.wkbPolygon)
    for name in ("luot", "co_dinh"):
        layer.CreateField(ogr.FieldDefn(name, ogr.OFTInteger))
    layer = ds = None
    passes = [{**_ship_pass(i, 10 + i, 3, 1, 0), "picture": "p.tif"} for i in (1, 2, 3)]
    (folder / "summary.json").write_text(json.dumps({"ships": "ships.gpkg", "passes": passes}), encoding="utf-8")
    runner = runs[0][0]
    runner.event_received.emit({"type": "result", "new": True, "first": False, "alert": True, "text": "3 tàu, 1 xuất hiện",
                                "index": 2, "summary": str(folder / "summary.json"), "state": {}})
    runner.finished.emit(0, False)
    item = window.message_bar.currentItem()
    assert w.alert and item is not None and "Khu a" in item.title() and "1 xuất hiện" in item.text()
    buttons = {b.text(): b for b in item.findChildren(QPushButton)}
    buttons["Lập báo cáo tin" if report else "Xem trên bản đồ"].click()
    d = window.findChildren(SeaMonitorDialog)[-1]
    assert not w.alert and d.table.currentRow() == 1 and d.area_edit.text() == "Khu a"
    if report:
        assert d.report_dialog.isVisible() and d.report_dialog.area_edit.text() == "Khu a"
        d.report_dialog.close()
    else:
        assert d.panel.isVisible() and "12/12/2026" in d.panel.label.text()
        d.expand()
    d.close()


def test_edit_and_menu(window, scheduler, runs, tmp_path, monkeypatch):
    from vgeoint.app.dialogs import watches as dialogs

    w = _watch(tmp_path, checked=QDateTime.currentDateTime().toString(Qt.DateFormat.ISODate))
    scheduler.watches = [w]
    window.menu_bar_.watches_act.trigger()
    listing = window.findChildren(dialogs.WatchesDialog)[-1]
    assert listing.isVisible() and not listing.view_btn.isEnabled()

    def change(ask):
        assert ask.name_edit.text() == "Khu a" and ask.every_spin.value() == 2
        ask.threshold_spin.setValue(4)
        return ask.DialogCode.Accepted

    monkeypatch.setattr(dialogs.WatchEditDialog, "exec", change)
    listing.edit_btn.click()
    assert w.threshold == 4
    listing.check_btn.click()
    assert scheduler.current is w
    listing.add_btn.menu().actions()[2].trigger()
    assert not listing.isVisible()
    from vgeoint.app.dialogs.fire_monitor import FireMonitorDialog

    fire = window.findChildren(FireMonitorDialog)[-1]
    assert fire.isVisible() and fire.watch_btn.isVisible()
    fire.close()
