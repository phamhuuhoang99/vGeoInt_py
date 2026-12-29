"""Vùng cảnh báo: in, entering, leaving, crossing; reading the results of the other tools; dialog and report."""

import json
from datetime import datetime

import pytest
from qgis.core import QgsCoordinateReferenceSystem, QgsGeometry, QgsPointXY, QgsProject, QgsRectangle

from vgeoint.app import alert_zones as az

WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
ZONE = QgsRectangle(107.0, 10.0, 107.1, 10.1)
IN, OUT, FAR = (107.05, 10.05), (107.15, 10.05), (106.95, 10.05)
M = 1 / 111320  # about one metre in degrees


def zone(name="Vùng 1", box=ZONE):
    return az.Zone(name, QgsGeometry.fromRect(box))


def source(tracked, sightings, count=3, **changes):
    """`sightings`: (pass, (lon, lat), track)."""
    passes = [az.Pass(datetime(2026, 12, 1 + i), f"0{1 + i}/12/2026 05:36", "Sentinel-1") for i in range(count)]
    for index, values in changes.pop("passes", {}).items():
        for key, value in values.items():
            setattr(passes[index], key, value)
    return az.Source("thử", tracked, passes, [az.Sighting(i, *p, "Tàu thuyền", t) for i, p, t in sightings], **changes)


def kinds(result):
    return [(e.index, e.kind) for e in result.events]


# ------------------------------------------------------------------- analysis
def test_followed_object_enters_and_leaves():
    result = az.evaluate(source(True, [(0, OUT, "7"), (1, IN, "7"), (2, OUT, "7")]), [zone()])
    assert kinds(result) == [(1, az.ENTER), (2, az.LEAVE)]
    left = result.events[1]
    assert (left.lon, left.lat) == IN  # where it was seen in the zone
    assert [cells[3:6] for _, cells in result.rows] == [["0", "–", "–"], ["1", "1", "0"], ["0", "0", "1"]]


def test_followed_object_crosses_between_two_images():
    result = az.evaluate(source(True, [(0, FAR, "1"), (1, OUT, "1")]), [zone()])
    assert kinds(result) == [(1, az.CROSS)]
    assert result.events[0].lon == pytest.approx(107.05) and "1 đi ngang qua" in result.rows[1][1][6]


def test_passing_beside_the_zone_is_not_crossing():
    result = az.evaluate(source(True, [(0, (106.95, 10.2), "1"), (1, (107.15, 10.2), "1")]), [zone()])
    assert result.events == []


def test_track_missing_in_one_image():
    result = az.evaluate(source(True, [(0, IN, "1"), (2, IN, "1")]), [zone()])
    assert kinds(result) == [(0, az.PRESENT), (1, az.MISSED), (2, az.STAY)]
    assert "không thấy ở lượt này" in result.rows[1][1][6]
    assert [e.kind for e in result.notable()] == [az.PRESENT]


def test_track_that_ends_in_the_zone_and_objects_without_a_track():
    result = az.evaluate(source(True, [(0, IN, "1"), (0, IN, None), (1, OUT, "2")]), [zone()])
    assert kinds(result) == [(0, az.PRESENT), (0, az.PRESENT), (1, az.LOST)]  # nothing is said of the one not followed


def test_ships_are_compared_by_position():
    """300 m further is the same ship, 2 km further is another one."""
    near = (IN[0] + 300 * M, IN[1])
    result = az.evaluate(source(False, [(0, IN, None), (1, near, None), (2, (IN[0] + 2000 * M, IN[1]), None)]), [zone()])
    assert kinds(result) == [(0, az.PRESENT), (1, az.STAY), (2, az.APPEAR), (2, az.LOST)]


def test_ship_moves_over_the_edge():
    edge = 107.1
    inside, outside = (edge - 150 * M, 10.05), (edge + 150 * M, 10.05)
    result = az.evaluate(source(False, [(0, outside, None), (1, inside, None), (2, outside, None)]), [zone()])
    assert kinds(result) == [(1, az.ENTER), (2, az.LEAVE)]


def test_ship_at_anchor_on_the_edge_gives_no_alert():
    edge = 107.1
    result = az.evaluate(source(False, [(0, (edge + 10 * M, 10.05), None), (1, (edge - 10 * M, 10.05), None)]), [zone()])
    assert result.events == []


def test_passes_are_compared_within_the_same_sensor():
    result = az.evaluate(source(False, [(0, IN, None), (2, IN, None)], passes={1: {"sensor": "Sentinel-2"}}), [zone()])
    assert kinds(result) == [(0, az.PRESENT), (2, az.STAY)]
    assert result.rows[1][1][3:6] == ["0", "–", "–"]  # the first Sentinel-2 image: nothing to compare with


def test_what_was_not_seen_is_not_empty():
    """A cloudy pass, a zone outside the region and one partly outside are told apart from "no ship"."""
    region = QgsGeometry.fromRect(QgsRectangle(107.0, 10.0, 107.05, 10.1))
    zones = [zone(), zone("Xa", QgsRectangle(108, 11, 108.1, 11.1))]
    result = az.evaluate(source(False, [(0, IN, None)], passes={1: {"reason": "nhiều mây"}, 2: {"visible": 60}},
                                region=region), zones)
    rows = [cells for _, cells in result.rows]
    assert rows[2][3:] == ["–", "–", "–", "Không dùng được: nhiều mây"]
    assert all(r[3:] == ["–", "–", "–", "Vùng nằm ngoài khu vực giám sát"] for r in rows if r[2] == "Xa")
    assert rows[4][6] == "Chỉ 50% vùng nằm trong khu vực giám sát; Chỉ quan sát được 60% khu vực"
    assert (2, az.LOST) in kinds(result)


def test_long_series_are_shortened_for_the_report():
    result = az.evaluate(source(True, [(i, IN if 10 <= i < 20 else OUT, "1") for i in range(25)], count=25),
                         [zone(), zone("Vùng 2", QgsRectangle(100, 1, 101, 2))])
    rows, remark = az.report_timeline(result)
    assert [r[4:6] for r in rows] == [["–", "–"], ["1", "0"], ["0", "1"]] and "có thay đổi" in remark


# -------------------------------------------------------------------- reading
def points_file(path, epsg, fields, rows):
    from osgeo import ogr, osr

    srs = osr.SpatialReference()
    srs.ImportFromEPSG(epsg)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    ds = ogr.GetDriverByName({".gpkg": "GPKG", ".geojson": "GeoJSON"}[path.suffix]).CreateDataSource(str(path))
    layer = ds.CreateLayer(path.stem, srs, ogr.wkbPoint)
    for name, value in fields.items():
        layer.CreateField(ogr.FieldDefn(name, {int: ogr.OFTInteger, float: ogr.OFTReal, str: ogr.OFTString}[value]))
    for (x, y), values in rows:
        f = ogr.Feature(layer.GetLayerDefn())
        for name, value in zip(fields, values):
            f.SetField(name, value)
        g = ogr.Geometry(ogr.wkbPoint)
        g.AddPoint_2D(x, y)
        f.SetGeometry(g)
        layer.CreateFeature(f)
    ds = None
    return path


@pytest.fixture
def uav(tmp_path):
    folder = tmp_path / "bay1"
    folder.mkdir()
    times = [f"16:33:2{i}.500 28/03/2026" for i in (1, 3, 5)]
    return points_file(folder / "points.geojson", 4326, {"track_id": int, "time": str, "class": str, "score": float}, [
        (OUT, (1, times[0], "car", 0.9)), (IN, (1, times[1], "car", 0.9)), (IN, (1, times[2], "car", 0.8)),
        (IN, (2, times[0], "truck", 0.7)), (OUT, (2, times[1], "truck", 0.7)), (FAR, (0, times[2], "car", 0.5))])


@pytest.fixture
def sea(tmp_path):
    folder = tmp_path / "bien"
    folder.mkdir()
    times = ["05/12/2026 05:36", "11/12/2026 05:36", "17/12/2026 05:36"]
    points_file(folder / "ships.gpkg", 4326, {"luot": int, "ngay": str, "cam_bien": str, "length_m": float,
                                              "co_dinh": int}, [
        (IN, (1, times[0], "Sentinel-1", 150.0, 0)), (IN, (3, times[2], "Sentinel-1", 150.0, 0)),
        ((107.02, 10.02), (3, times[2], "Sentinel-1", 90.0, 0)), ((107.08, 10.08), (3, times[2], "Sentinel-1", 60.0, 1))])
    passes = [{"index": i + 1, "time": t, "sensor": "Sentinel-1", "visible": 100, "reason": "", "picture": ""}
              for i, t in enumerate(times)]
    passes[1]["reason"] = "nhiều mây"
    (folder / "summary.json").write_text(json.dumps({"region": "106.9,9.9,107.2,10.2", "ships": "ships.gpkg", "passes": passes}), encoding="utf-8")
    return folder / "summary.json"


def test_reads_the_trajectories(uav):
    read = az.open_source(str(uav))
    assert read.tracked and read.name == "Quỹ đạo bay1"
    assert [p.text for p in read.passes] == ["28/03/2026 16:33:21", "28/03/2026 16:33:23", "28/03/2026 16:33:25"]
    assert [s.track for s in read.sightings] == ["1", "1", "1", "2", "2", None]
    result = az.evaluate(read, [zone()])
    assert [(az.object_name(e.sighting), e.kind) for e in result.notable()] == [
        ("Ô tô tải số 2", az.PRESENT), ("Ô tô con số 1", az.ENTER), ("Ô tô tải số 2", az.LEAVE)]


def test_reads_the_sea_monitoring(sea):
    read = az.open_source(str(sea))
    assert not read.tracked and len(read.passes) == 3 and read.passes[1].reason == "nhiều mây"
    result = az.evaluate(read, [zone()])
    assert kinds(result) == [(0, az.PRESENT), (2, az.STAY), (2, az.APPEAR)]  # not the fixed structure
    assert az.open_source(f"{sea.parent / 'ships.gpkg'}|layername=ships|subset=\"luot\" = 1").sightings == read.sightings
    sea.unlink()
    alone = az.open_source(str(sea.parent / "ships.gpkg"))
    assert "summary.json" in alone.warning and [p.text[:2] for p in alone.passes] == ["05", "17"]


def test_reads_the_satellite_trajectories(tmp_path):
    """Two scenes of one day are one pass, in Vietnamese time."""
    path = points_file(tmp_path / "ships_points.geojson", 4326, {"track": int, "date": str, "time_utc": str}, [
        (IN, (0, "2026-04-04", "03:17:49")), (OUT, (1, "2026-04-04", "03:17:52")), (OUT, (0, "2026-04-07", "20:00:00"))])
    read = az.open_source(str(path))
    assert [p.text for p in read.passes] == ["04/04/2026 10:17", "08/04/2026 03:00"]
    assert [s.track for s in read.sightings] == ["0", "1", "0"] and read.sightings[0].type == "Tàu thuyền"


@pytest.mark.parametrize("fields, rows, message", [
    ({"name": str}, [(IN, ("a",))], "không phải kết quả"),
    ({"track_id": int, "time": str}, [((1500, -900), (1, "16:33:21.500 28/03/2026"))], "pixel"),
    ({"track_id": int, "time": str}, [(IN, (1, "?"))], "thời gian"),
])
def test_files_that_cannot_be_used(tmp_path, fields, rows, message):
    path = points_file(tmp_path / "a.gpkg", 4326, fields, rows)
    with pytest.raises(az.SourceError, match=message):
        az.open_source(str(path))
    with pytest.raises(az.SourceError, match="Không thấy"):
        az.open_source(str(tmp_path / "none.shp"))


def test_object_in_two_zones_is_written_once(uav, tmp_path):
    from osgeo import ogr

    zones = [zone(), zone("Vùng 2", QgsRectangle(107.04, 10.0, 107.2, 10.1))]
    result = az.evaluate(az.open_source(str(uav)), zones)
    out = tmp_path / "out"
    az.write_result(result, out)
    ds = ogr.Open(str(out / "doi_tuong.gpkg"))
    rows = [dict(f.items()) for f in ds.GetLayer(0)]
    assert len(rows) == 5
    entered = next(r for r in rows if r["track_id"] and r["luot"] == 1 and r["loai"] == "Ô tô con")
    assert entered["vung"] == "Vùng 1, Vùng 2" and entered["su_kien"] == az.ENTER
    assert entered["canh_bao"].startswith("Ô tô con số 1: đi vào Vùng 1, vẫn ở trong Vùng 2 lúc 28/03/2026")
    assert ogr.Open(str(out / "vung.gpkg")).GetLayer(0).GetFeatureCount() == 2
    assert "đi vào vùng".capitalize() in (out / "su_kien.csv").read_text(encoding="utf-8-sig")


# --------------------------------------------------------------------- dialog
@pytest.fixture
def boxes(monkeypatch):
    from qgis.PyQt.QtWidgets import QMessageBox

    calls = []
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda parent, title, text, *a, _k=kind: calls.append((_k, text)))
    return calls


@pytest.fixture
def dialog(window, boxes, tmp_path):
    from vgeoint.app.dialogs.alert_zones import AlertZonesDialog
    from vgeoint.common.minimize import add_minimize_button
    from vgeoint.common.utils import settings

    settings().remove("AlertZones")
    settings().setValue("SeaMonitor/Folder", str(tmp_path))  # not the results of the user
    window.map_canvas.setDestinationCrs(WGS84)
    d = add_minimize_button(AlertZonesDialog(window, window.map_canvas, window.layer_tree_view))
    d.folder_edit.setText(str(tmp_path / "kq"))
    d.show()
    yield d
    settings().remove("AlertZones")
    settings().remove("SeaMonitor")


def _add(d, box=ZONE, name=""):
    assert d.add_zone(QgsGeometry.fromRect(box), WGS84, name)
    d._zones_changed()


def _layers(d):
    return d._own_layers()


def test_two_steps(sea, dialog, boxes, qtbot):
    """The saved run is there with its ships; the answer comes with the zone."""
    qtbot.waitUntil(lambda: dialog.source is not None)
    assert dialog.source_combo.currentText() == "bien: 05/12 – 17/12/2026"
    assert _layers(dialog)["xem_truoc"].featureCount() == 2 and dialog.shown == 2  # the last pass
    assert "2 tàu" in dialog.summary_label.text() and dialog.result is None and not dialog.report_btn.isEnabled()
    assert dialog.map_canvas.extent().contains(QgsRectangle(106.9, 9.9, 107.2, 10.2))
    dialog._zone_drawn([QgsPointXY(107, 10), QgsPointXY(107.1, 10), QgsPointXY(107.1, 10.1), QgsPointXY(107, 10.1)])
    assert dialog.summary_label.text() == "Vùng 1: 2 tàu trong vùng, 1 mới vào, 0 đã rời."
    layers = _layers(dialog)
    assert set(layers) == {"xem_truoc", "vung", "doi_tuong"} and layers["doi_tuong"].featureCount() == 2
    dialog.before_btn.click()  # not the cloudy pass
    assert dialog.shown == 0 and layers["doi_tuong"].featureCount() == 1 and "05/12" in dialog.pass_label.text()
    assert "1 tàu trong vùng (lượt đầu" in dialog.summary_label.text()
    dialog.remove_zone_btn.click()
    assert dialog.result is None and set(_layers(dialog)) == {"xem_truoc"} and boxes == []


def test_zone_elsewhere(sea, dialog, boxes):
    dialog.set_source(str(sea))
    dialog._zone_drawn([QgsPointXY(110, 15), QgsPointXY(110.1, 15), QgsPointXY(110.1, 15.1)])
    assert dialog.zones == [] and "nằm ngoài khu vực" in boxes[0][1]
    # The zone of another area waits for its result, and does not count here
    _add(dialog, QgsRectangle(110, 15, 110.1, 15.1), "Xa")
    _add(dialog)
    assert [z.name for z in dialog.active] == ["Vùng 1"] and len(dialog.zones) == 2


def test_details_and_saving(sea, dialog, boxes, tmp_path):
    dialog.set_source(str(sea))
    _add(dialog)
    width = dialog.width()
    dialog.details_btn.click()
    assert dialog.details.isVisible() and dialog.width() > width
    assert dialog.pass_table.rowCount() == 3 and dialog.event_table.rowCount() == 2
    dialog._row_clicked(dialog.pass_table.item(0, 0))
    assert dialog.shown == 0
    dialog._row_clicked(dialog.event_table.item(1, 0))
    assert dialog.shown == 2 and dialog.map_canvas.extent().contains(ZONE)
    assert not (tmp_path / "kq").exists()  # only on request
    dialog.save_btn.click()
    saved = next((tmp_path / "kq").iterdir())
    assert {f.name for f in saved.iterdir()} == {"vung.gpkg", "doi_tuong.gpkg", "su_kien.csv"} and boxes == []


def test_names_of_the_saved_runs(sea, tmp_path):
    summary = json.loads(sea.read_text(encoding="utf-8"))
    for folder, changes in (("20261229_114446", {}), ("20261229_120000", {"area": "Cửa Cấm"}), ("ngap", {"ships": None})):
        (tmp_path / folder).mkdir()
        data = {k: v for k, v in {**summary, **changes}.items() if v is not None}
        (tmp_path / folder / "summary.json").write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "hong").mkdir()
    (tmp_path / "hong" / "summary.json").write_text("{", encoding="utf-8")
    names = [name.split(":")[0] for name, _ in az.saved_results(str(tmp_path))]
    assert sorted(names) == ["Cửa Cấm", "Khu vực 10,05°B 107,05°Đ", "bien"]


def test_opened_from_the_sea_monitoring(window, sea, tmp_path):
    from vgeoint.app.dialogs.alert_zones import AlertZonesDialog
    from vgeoint.app.dialogs.sea_monitor import SeaMonitorDialog
    from vgeoint.common.utils import settings

    settings().remove("AlertZones")
    summary = json.loads(sea.read_text(encoding="utf-8"))
    for p in summary["passes"]:
        p.update(ships=1, fixed=0, new=None, gone=None, stayed=None)
    sea.write_text(json.dumps(summary), encoding="utf-8")
    monitor = SeaMonitorDialog(window, window.map_canvas, window.layer_tree_view)
    monitor.show()
    assert not monitor.alert_btn.isEnabled()
    monitor.load_summary(str(sea))
    monitor.alert_btn.click()
    d = window.findChildren(AlertZonesDialog)[-1]
    assert d.isVisible() and d.source is not None and "Giám sát biển (bien)" in d.source_combo.currentText()
    d.close()
    monitor.close()


def test_report_of_ships(dialog, sea):
    dialog.set_source(str(sea))
    _add(dialog, name="Cửa sông")
    dialog.report_btn.click()
    report = dialog.report_dialog
    targets = report.report_targets()
    assert [t.type for t in targets] == ["Tàu thuyền"] * 2
    assert targets[1].note == "Mới xuất hiện trong Cửa sông lúc 17/12/2026 05:36. Dài khoảng 90 m"
    assert report.template_combo.currentData() == "alert" and report.image_layer() is None
    assert report.source_edit.text().startswith("Ảnh radar") and report.area_edit.text() == "Cửa sông"
    assert len(report.timeline) == 3


def test_report_of_vehicles_lists_each_once(dialog, uav):
    from vgeoint.app import intel_report as rep

    dialog.set_source(str(uav))
    _add(dialog)
    assert dialog.summary_label.text() == "Vùng 1: 2 đối tượng: 1 lượt có trong vùng, 1 lượt đi vào vùng."
    dialog.report_btn.click()
    report = dialog.report_dialog
    targets = report.report_targets()
    assert sorted(t.note for t in targets) == ["Ô tô con số 1: đi vào Vùng 1 lúc 28/03/2026 16:33:23",
                                               "Ô tô tải số 2: có trong Vùng 1 lúc 28/03/2026 16:33:21"]
    blocks = rep.build_blocks(rep.Report(template="alert", targets=targets, timeline=report.timeline))
    assert "có 3 lượt chụp" in str(blocks) and "Vào vùng" in str(blocks)


def test_zone_is_drawn_with_the_tool(dialog, sea):
    dialog.set_source(str(sea))
    from vgeoint.app.maptools.pick import PickTool

    canvas = dialog.map_canvas
    before = canvas.mapTool()
    dialog.draw_btn.click()
    tool = canvas.mapTool()
    assert isinstance(tool, PickTool)
    tool.points = [QgsPointXY(107, 10), QgsPointXY(107.1, 10), QgsPointXY(107.1, 10.1)]
    tool._finish()
    assert canvas.mapTool() is before and [z.name for z in dialog.zones] == ["Vùng 1"]
    dialog.draw_btn.click()
    canvas.mapTool().cancel()  # Escape
    assert canvas.mapTool() is before and len(dialog.zones) == 1


def test_menu_action(window):
    from vgeoint.app.dialogs.alert_zones import AlertZonesDialog

    act = window.menu_bar_.alert_zones_act
    assert act in window.menu_bar_.satellite_menu.actions() and not act.icon().isNull()
    act.trigger()
    window.findChildren(AlertZonesDialog)[-1].close()


def test_draws_a_zone_and_keeps_it(dialog, sea):
    dialog.set_source(str(sea))
    dialog._zone_drawn([QgsPointXY(107, 10), QgsPointXY(107.1, 10.1), QgsPointXY(107.1, 10), QgsPointXY(107, 10.1)])
    assert dialog.zones[0].name == "Vùng 1" and dialog.zones[0].geometry.isGeosValid()  # a bow tie
    dialog.zone_list.item(0).setText("Cửa khẩu")
    dialog._save_settings()
    from vgeoint.app.dialogs.alert_zones import AlertZonesDialog

    again = AlertZonesDialog(None, dialog.map_canvas, None)
    assert [z.name for z in again.zones] == ["Cửa khẩu"]
    assert again.zones[0].geometry.area() == pytest.approx(dialog.zones[0].geometry.area())
    again.done(0)


def test_points_on_a_line_are_no_zone(dialog, boxes):
    dialog._zone_drawn([QgsPointXY(107, 10), QgsPointXY(107.1, 10), QgsPointXY(107.2, 10)])
    assert dialog.zones == [] and boxes[0][0] == "warning"


def test_zones_from_a_layer(dialog):
    from qgis.core import QgsFeature, QgsVectorLayer

    layer = QgsVectorLayer("Polygon?crs=EPSG:32648&field=ten:string", "ranh giới", "memory")
    for i, name in enumerate(("A", "A", None)):
        f = QgsFeature(layer.fields())
        f.setAttributes([name])
        f.setGeometry(QgsGeometry.fromRect(QgsRectangle(720000 + i * 5000, 1100000, 724000 + i * 5000, 1104000)))
        layer.dataProvider().addFeature(f)
    dialog.zones_from_layer(layer)
    assert [z.name for z in dialog.zones] == ["A", "A 2", "Vùng 1"]
    assert dialog.zones[0].geometry.boundingBox().xMinimum() == pytest.approx(107.0, abs=0.1)


def test_sources_come_from_the_project(dialog, uav, sea):
    from qgis.core import QgsVectorLayer

    project = QgsProject.instance()
    points = QgsVectorLayer(str(uav), "Điểm phương tiện", "ogr")
    project.addMapLayer(points)
    texts = [dialog.source_combo.itemText(i) for i in range(dialog.source_combo.count())]
    assert "Điểm phương tiện (bay1)" in texts
    ships = QgsVectorLayer(f"{sea.parent / 'ships.gpkg'}|layername=ships", "Tàu của lượt khác", "ogr")
    project.addMapLayer(ships)
    dialog.set_source(str(sea))
    _add(dialog)
    assert dialog.source_combo.count() == len(texts) + (dialog.source_combo.itemData(dialog.source_combo.count() - 1)[1])
    shown = {n.name(): n.itemVisibilityChecked() for n in project.layerTreeRoot().findLayers()}
    assert not shown["Tàu của lượt khác"] and shown["Điểm phương tiện"] and shown["Vùng cảnh báo"]


def test_unusable_file_is_said(dialog, tmp_path):
    path = points_file(tmp_path / "x.geojson", 4326, {"name": str}, [(IN, ("a",))])
    dialog.set_source(str(path))
    assert "không phải kết quả" in dialog.summary_label.text() and not dialog.draw_btn.isEnabled()
