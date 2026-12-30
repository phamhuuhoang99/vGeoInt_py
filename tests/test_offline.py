"""Bản đồ ngoại tuyến: what is stored answers like the servers, the download goes on where it was, and the dialog."""

import json
import zipfile
from types import SimpleNamespace

import numpy as np
import pytest
from osgeo import gdal
from qgis.core import QgsProject, QgsRectangle, QgsVectorLayer
from qgis.PyQt.QtWidgets import QFileDialog, QMessageBox

from vgeoint.ai.scripts import bases, impact, landing, offline, route, terrain
from vgeoint.ai.scripts import infrastructure as infra
from vgeoint.ai.scripts import offline_store as store

REGION = (105.5, 21.0, 105.6, 21.1)
STEP = 1 / 1200


def way(number, points, **tags):
    xs, ys = zip(*points)
    return {"type": "way", "id": number, "tags": {k.replace("__", ":"): v for k, v in tags.items()}, "nodes": list(range(number * 100, number * 100 + len(points))),
            "bounds": {"minlon": min(xs), "maxlon": max(xs), "minlat": min(ys), "maxlat": max(ys)},
            "geometry": [{"lon": x, "lat": y} for x, y in points]}


def node(number, lon, lat, **tags):
    return {"type": "node", "id": number, "lon": lon, "lat": lat, "tags": tags}


THINGS = [
    way(1, [(105.50, 21.05), (105.55, 21.05), (105.60, 21.05)], highway="primary", ref="QL.1"),
    way(2, [(105.55, 21.00), (105.55, 21.10)], highway="residential"),
    way(3, [(105.40, 20.95), (105.70, 21.15)], waterway="river", name="Sông A"),  # across, with no point inside
    node(4, 105.55, 21.05, place="town", name="Thị trấn B"),
    node(5, 105.52, 21.02, amenity="hospital", name="Bệnh viện C"),
    node(6, 105.52, 21.02, amenity="cafe"),
    {"type": "relation", "id": 7, "tags": {"military": "base", "type": "multipolygon"},
     "bounds": {"minlon": 105.51, "maxlon": 105.52, "minlat": 21.01, "maxlat": 21.02},
     "members": [{"type": "way", "ref": 8, "role": "outer", "geometry": [
         {"lon": x, "lat": y} for x, y in ((105.51, 21.01), (105.52, 21.01), (105.52, 21.02), (105.51, 21.01))]}]},
]


def raster(path, bbox, value, kind):
    w, h = round((bbox[2] - bbox[0]) / STEP), round((bbox[3] - bbox[1]) / STEP)
    ds = gdal.GetDriverByName("GTiff").Create(str(path), w, h, 1, kind)
    ds.SetGeoTransform((bbox[0], STEP, 0, bbox[3], 0, -STEP))
    ds.SetProjection(terrain.wgs84().ExportToWkt())
    ds.GetRasterBand(1).WriteArray(np.full((h, w), value))
    ds = None


def make_pack(root, name="vung", region=REGION, things=THINGS, made="2026-12-01", height=50.0):
    folder = root / name
    folder.mkdir(parents=True)
    bbox = offline.with_margin(region)
    raster(folder / store.DEM, bbox, height, gdal.GDT_Float32)
    raster(folder / store.COVER, bbox, route.GRASS, gdal.GDT_Byte)
    db = offline.open_new(folder / store.OSM)
    with db:
        offline.keep(db, things)
    db.close()
    offline.draw(str(folder), bbox)
    offline.write_meta(str(folder), name, region, bbox, made)
    return folder


@pytest.fixture
def root(qgis_app, tmp_path, monkeypatch):
    path = tmp_path / "kho"
    path.mkdir()
    monkeypatch.setenv(store.VARIABLE, str(path))
    store._told.clear()
    return path


def no_network(monkeypatch):
    def fail(*a, **k):
        raise AssertionError("the Internet was asked")

    monkeypatch.setattr("urllib.request.urlopen", fail)
    monkeypatch.setattr("vgeoint.ai.scripts.free_imagery_download.search", fail)


# ------------------------------------------------------------------- reading
def test_every_query_of_the_tools_is_understood_and_downloaded():
    here = (105.5, 21.0, 105.6, 21.1)
    stored = [store.Selector(s) for s in offline.selectors()]
    assert store.parse(offline.pack_query(here)) is not None
    kinds = [*route.MAIN, "secondary", "tertiary", *route.SMALL, "track", *route.PATHS]
    for query in (*(route.road_query(here, a) for a in (100, 1000, 5000)), *(landing.ways_query(here, r) for r in (5, 20)),
                  bases.query((105.5, 21), 20), infra.query((105.5, 21), 10), impact.query(here, True), impact.query(here, False)):
        statements = store.parse(query)
        assert statements
        for text, _ in statements:
            if text.startswith('way["highway"~'):  # the kinds of roads differ, all of them are stored
                taken = [k for k in kinds if store.Selector(text).takes("way", {"highway": k})]
                assert taken and all(any(s.takes("way", {"highway": k}) for s in stored) for k in taken)
            else:
                assert text in offline.selectors()
    assert store.parse('[out:json][timeout:25];(way["a"="b"](1,2,3,4);>;);out body geom;') is None  # not ours: for the server


def test_filters_and_places():
    s = store.Selector('nwr["bridge"]["bridge"!="no"]["name"~"^cầu",i]')
    assert s.takes("way", {"bridge": "yes", "name": "Cầu A"}) and s.takes("node", {"bridge": "x", "name": "cầu"})
    assert not s.takes("way", {"bridge": "no", "name": "Cầu A"}) and not s.takes("way", {"name": "Cầu A"})
    assert not store.Selector('way["a"="1"]').takes("node", {"a": "1"})
    box = store.Place("21.0,105.5,21.1,105.6")
    assert box.touches(THINGS[2]) and box.touches(THINGS[6])
    assert not box.touches(way(9, [(105.4, 21.05), (105.45, 21.2)], a="b"))
    assert not box.touches(way(9, [(105.45, 21.09), (105.52, 21.16)], a="b"))  # its box does, the line passes the corner
    circle = store.Place("around:1000,21.05,105.55")
    assert circle.touches(way(9, [(105.50, 21.055), (105.60, 21.055)], a="b"))
    assert not circle.touches(way(9, [(105.50, 21.062), (105.60, 21.062)], a="b"))


def test_answers(root, monkeypatch):
    ask = route.road_query(REGION, 100)
    assert store.answer(ask) is None
    make_pack(root)
    no_network(monkeypatch)
    assert [e["id"] for e in route.download_roads(ask)] == [1, 2]
    assert [e["id"] for e in route.download_roads(route.road_query(REGION, 5000))] == [1]
    assert [(e["type"], e["id"]) for e in bases.download(infra.query((105.55, 21.05), 5))] == [("node", 5), ("way", 3)]
    assert [e["id"] for e in bases.download(bases.query((105.55, 21.05), 8))] == [7]
    assert store.answer(infra.query((105.9, 21.05), 5)) is None  # beyond what is stored
    monkeypatch.delenv(store.VARIABLE)
    assert store.answer(ask) is None


def test_ground(root, monkeypatch):
    make_pack(root)
    no_network(monkeypatch)
    grid = terrain.make_grid(REGION, 30)
    dem, sea = terrain.copernicus(REGION, grid)
    assert dem.shape == (grid.height, grid.width) and np.allclose(dem, 50) and not sea.any()
    cover = route.fine_cover(REGION, grid)
    assert cover.shape == (3 * grid.height, 3 * grid.width) and (cover == route.GRASS).all() and cover.dtype == np.uint8
    assert store.heights(terrain.make_grid((105.5, 21, 105.9, 21.1), 30)) is None


def test_areas_side_by_side_and_unfinished_ones(root, monkeypatch, capsys):
    make_pack(root, "tay", made="2026-11-01")
    make_pack(root, "dong", (105.7, 21.0, 105.8, 21.1), [way(1, [(105.50, 21.05), (105.60, 21.05)], highway="primary", ref="mới"),
                                                         way(12, [(105.75, 21.05), (105.76, 21.05)], highway="primary")], height=70.0)
    found = store.answer(route.road_query((105.5, 21.0, 105.8, 21.1), 1000))
    assert [e["id"] for e in found] == [1, 2, 12] and found[0]["tags"]["ref"] == "mới"  # the newer one counts
    dem = store.heights(terrain.make_grid((105.45, 21.0, 105.85, 21.05), 100))
    assert dem.min() == 50 and dem.max() == 70
    assert "[OFFLINE] tay|2026-11-01" in capsys.readouterr().out
    folder = root / "dong"
    pack = store.read_pack(folder)
    offline.write_meta(str(folder), "dong", pack.region, pack.bbox)  # not finished
    assert store.answer(route.road_query((105.7, 21.0, 105.8, 21.1), 100)) is None
    (root / "rac").mkdir()
    (root / "rac" / store.META).write_text("{", encoding="utf-8")
    assert len(store.packs()) == 2


# --------------------------------------------------------------- downloading
def test_open_map_goes_on_and_splits(tmp_path, monkeypatch):
    asked = []

    def ask(query):
        place = store.Place(store.parse(query)[0][1])
        asked.append(place.box)
        if len(asked) == 1:
            raise ValueError("runtime error: too much")
        if len(asked) == 4:
            raise OSError("no answer")
        return [e for e in THINGS if place.touches(e)]

    monkeypatch.setattr(offline, "ask", ask)
    path = str(tmp_path / "osm.sqlite")
    with pytest.raises(OSError):
        offline.fetch_osm(path, REGION, (0, 100, ""))
    assert not (tmp_path / "osm.sqlite").exists()
    offline.fetch_osm(path, REGION, (0, 100, ""))
    assert len(asked) == 5  # whole: too much, two of its parts, no answer; the whole again, which is answered now
    db = store.open_osm(path)
    assert db.execute("select count(*) from element").fetchone()[0] == len(THINGS)
    db.close()


def test_raster_pixel_for_pixel(tmp_path, monkeypatch):
    """Two tiles side by side and none in the south: the sea."""
    tiles = []
    for i, west in enumerate((105.0, 105.5)):
        path = tmp_path / f"{i}.tif"
        raster(path, (west, 21.0, west + 0.5, 21.5), 10 + i, gdal.GDT_Float32)
        tiles.append({"assets": {"data": {"href": str(path)}}, "properties": {}})
    monkeypatch.setattr(offline.pc, "search", lambda *a: (tiles, 2))
    monkeypatch.setattr(offline.pc, "signed", lambda href: href)
    monkeypatch.setattr(offline, "WINDOW", 100)
    out = str(tmp_path / "dem.tif")
    offline.fetch_raster("dem", "data", (105.4, 20.9, 105.6, 21.1), out, (0, 10, ""))
    ds = gdal.Open(out)
    a, t = ds.GetRasterBand(1).ReadAsArray(), ds.GetGeoTransform()
    ds = None
    # From the edge of a pixel to that of another: one more at each side, by rounding
    assert 240 <= min(a.shape) and max(a.shape) <= 242 and t[0] == pytest.approx(105.4, abs=1.01 * STEP)
    column, row = round((105.5 - t[0]) / STEP), round((t[3] - 21.0) / STEP)
    assert (a[:row, :column] == 10).all() and (a[:row, column:] == 11).all() and (a[row:] == 0).all()
    monkeypatch.setattr(offline.pc, "search", lambda *a: ([], 0))
    with pytest.raises(RuntimeError, match="ngoài biển"):
        offline.fetch_raster("dem", "data", REGION, out, (0, 10, ""))


def test_make_names_the_area_and_goes_on(root, tmp_path, monkeypatch):
    calls = []

    def fetch(collection, asset, bbox, path, share, accept=None):
        calls.append(collection)
        raster(path, bbox, 20 if "dem" in collection else route.GRASS, gdal.GDT_Float32 if "dem" in collection else gdal.GDT_Byte)

    def ask(query):
        if len(calls) < 3:
            calls.append("fail")
            raise OSError("no answer")
        return THINGS

    monkeypatch.setattr(offline, "fetch_raster", fetch)
    monkeypatch.setattr(offline, "ask", ask)
    folder = root / "moi"
    with pytest.raises(OSError):
        offline.make(str(folder), REGION, "")
    assert not store.packs()[0].done
    offline.make(str(folder), REGION, "")
    assert calls == ["cop-dem-glo-30", "esa-worldcover", "fail"]  # the ground is not downloaded twice
    pack = store.read_pack(folder)
    assert pack.usable and pack.name == "Thị trấn B" and pack.bbox[0] < REGION[0] - 0.09
    offline.refresh(str(folder))
    assert store.read_pack(folder).usable
    with pytest.raises(RuntimeError, match="quá rộng"):
        offline.make(str(root / "to"), (100, 10, 105, 15), "")


def test_export_and_import(root, tmp_path):
    folder, file = make_pack(root), str(tmp_path / "a.vgeomap")
    offline.export(str(folder), file)
    offline.bring_in(file, str(root / "khac"))
    assert store.read_pack(root / "khac").usable and (root / "khac" / store.OSM).read_bytes() == (folder / store.OSM).read_bytes()
    other = tmp_path / "b.zip"
    with zipfile.ZipFile(other, "w") as z:
        z.writestr("../../evil.txt", "x")
    with pytest.raises(RuntimeError, match="không phải bản đồ"):
        offline.bring_in(str(other), str(root / "la"))
    other.write_bytes(open(file, "rb").read()[:3000])
    with pytest.raises(RuntimeError, match="hỏng"):
        offline.bring_in(str(other), str(root / "la"))
    assert not (root / "la").exists()


def test_clear_leaves_what_is_not_its_own(root):
    folder = make_pack(root)
    (folder / "ghi_chu.txt").write_text("x")
    offline.clear(str(folder))
    assert [f.name for f in folder.iterdir()] == ["ghi_chu.txt"] and store.packs() == []


# -------------------------------------------------------------------- dialog
class FakeRunner:
    made = []

    def __init__(self, parent=None, env=""):
        self.running, self.args = False, []
        for name in ("output_line", "event_received", "finished"):
            setattr(self, name, SimpleNamespace(connect=lambda slot, n=name: setattr(self, f"on_{n}", slot)))
        FakeRunner.made.append(self)

    def start_script(self, script, args):
        self.running, self.args, self.script = True, args, script

    def is_running(self):
        return self.running

    def kill(self, tree=False):
        self.running = False

    def deleteLater(self):
        pass

    def end(self, code=0, path=""):
        self.running = False
        if code == 0:
            self.on_event_received({"type": "result", "offline": path or self.args[-1]})
        self.on_finished(code, False)


@pytest.fixture
def dialog(window, root, monkeypatch):
    from vgeoint.app.dialogs import _map_run
    from vgeoint.app.dialogs.offline import OfflineDialog

    monkeypatch.setattr(_map_run, "ScriptRunner", FakeRunner)
    FakeRunner.made = []
    made = []

    def make():
        made.append(OfflineDialog(window, window.map_canvas, window.layer_tree_view))
        made[-1].show()
        return made[-1]

    yield make
    for d in made:
        if d._runner is not None:
            d._runner.running = False
        d.close()


def look_at(window, box):
    layer = QgsVectorLayer("Point?crs=EPSG:4326", "x", "memory")
    QgsProject.instance().addMapLayer(layer)
    window.map_canvas.setLayers([layer])
    window.map_canvas.setDestinationCrs(layer.crs())
    window.map_canvas.setExtent(QgsRectangle(*box))


def test_empty_map_then_download(dialog, window, root):
    d = dialog()
    assert "Bản đồ đang trống" in d.message.text() and not d.pick_btn.isEnabled() and d.basemap_btn.isVisible()
    look_at(window, (100, 10, 110, 20))
    d._map_moved()
    assert "quá rộng" in d.message.text() and not d.pick_btn.isEnabled() and not d.basemap_btn.isVisible()
    look_at(window, REGION)
    d._map_moved()
    assert "tải khoảng" in d.message.text() and d.pick_btn.isEnabled()
    d.name_edit.setText("Khu A")
    d.pick_btn.click()
    [run] = FakeRunner.made
    west, south, east, north = (float(v) for v in run.args[0].split("=")[1].split(","))
    assert west <= 105.51 and east >= 105.59 and run.args[1:3] == ["--name", "Khu A"]
    assert d.pick_btn.text() == "Dừng" and not d.import_btn.isEnabled()
    look_at(window, (100, 10, 110, 20))
    d._map_moved()
    assert d.pick_btn.isEnabled()  # to stop it
    folder = make_pack(root, run.args[-1].replace("\\", "/").split("/")[-1])
    run.end()
    assert "Đã tải xong" in d.message.text() and d.table.rowCount() == 1 and d.chosen().folder == folder
    assert d.table.item(0, 3).text() == "01/12/2026"


def test_stop_then_go_on(dialog, window, root):
    d = dialog()
    look_at(window, REGION)
    d._map_moved()
    d.pick_btn.click()
    folder = root / FakeRunner.made[0].args[-1].replace("\\", "/").split("/")[-1]
    folder.mkdir()
    offline.write_meta(str(folder), "", REGION, offline.with_margin(REGION))
    d.pick_btn.click()
    assert "Đã dừng" in d.message.text() and d.table.item(0, 3).text() == "chưa tải xong"
    assert d.refresh_btn.text() == "Tải tiếp" and not d.export_btn.isEnabled() and not d.show_btn.isEnabled()
    d.refresh_btn.click()
    assert FakeRunner.made[1].args[-1] == str(folder) and FakeRunner.made[1].args[0] == "--region=105.5,21.0,105.6,21.1"
    FakeRunner.made[1].on_output_line("[1] [ERROR] <urlopen error x>")
    FakeRunner.made[1].end(1)
    assert "Không kết nối được Internet" in d.message.text() and "hãy tải trước" not in d.message.text()


def test_show_and_remove(dialog, window, root, monkeypatch):
    folder = make_pack(root)
    d = dialog()
    d.show_btn.click()
    d.show_btn.click()  # not twice
    tree = QgsProject.instance().layerTreeRoot()
    [group] = [g for g in tree.findGroups() if g.name() == "Bản đồ ngoại tuyến: vung"]
    assert [n.name() for n in group.children()] == ["Địa danh", "Đường sá", "Sông, kênh", "Nền địa hình"]
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    d.remove_btn.click()
    assert folder.exists()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    d.remove_btn.click()
    assert not folder.exists() and d.table.rowCount() == 0 and not tree.findGroups() and QgsProject.instance().mapLayers() == {}


def test_copy_to_another_computer(dialog, root, tmp_path, monkeypatch):
    folder = make_pack(root)
    d = dialog()
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(tmp_path / "x"), ""))
    d.export_btn.click()
    run = FakeRunner.made[-1]
    assert run.args == ["--export", str(tmp_path / "x.vgeomap"), "--output", str(folder)]
    (tmp_path / "x.vgeomap.part").write_text("x")
    d.pick_btn.click()  # stopped: no half file is left
    assert not (tmp_path / "x.vgeomap.part").exists() and folder.exists()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(tmp_path / "x.vgeomap"), ""))
    d.import_btn.click()
    run = FakeRunner.made[-1]
    assert run.args[0] == "--import" and run.args[-1] != str(folder)


def test_tools_look_there_and_say_so(root, monkeypatch, window, qtbot, tmp_path):
    from vgeoint.ai import runner
    from vgeoint.app.dialogs import _map_run
    from vgeoint.app.dialogs.infrastructure import InfrastructureDialog

    r = runner.ScriptRunner(env=runner.GUI_ENV)
    monkeypatch.setattr(r.process, "start", lambda *a: None)
    r.start_script("route.py", [])
    assert r.process.processEnvironment().value(store.VARIABLE) == str(root)
    monkeypatch.setattr(_map_run, "ScriptRunner", FakeRunner)
    FakeRunner.made = []
    d = InfrastructureDialog(window, window.map_canvas, window.layer_tree_view)
    d._map_clicked(105.55, 21.05)
    run = FakeRunner.made[-1]
    run.on_output_line("[1] [OFFLINE] Vùng | A|2026-12-01")
    path = tmp_path / "infrastructure.json"
    path.write_text(json.dumps({"centre": [105.55, 21.05], "radius": 10, "background": "", "places": []}), encoding="utf-8")
    run.running = False
    run.on_event_received({"type": "result", "infrastructure": str(path)})
    run.on_finished(0, False)
    assert "Dùng bản đồ ngoại tuyến, dữ liệu ngày 01/12/2026" in d.message.text()
    d.compute()
    run = FakeRunner.made[-1]
    run.on_output_line("[1] [ERROR] <urlopen error x>")
    run.running = False
    run.on_finished(1, False)
    assert "hãy tải trước khu vực này" in d.message.text()
    d.close()
