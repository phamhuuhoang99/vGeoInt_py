"""Đánh giá ảnh hưởng của ngập, cháy: made-up zones and pieces of the open map (no network), and the dialog with a stand-in
for the script."""

import json
from types import SimpleNamespace

import numpy as np
import pytest
from osgeo import ogr, osr
from qgis.core import QgsProject, QgsVectorLayer

from vgeoint.ai.scripts import impact, terrain

REGION = (107.40, 16.40, 107.50, 16.50)
_ids = iter(range(1, 10**6))


def utm():
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32648)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


PLANE = impact.Metres(utm(), (107.45, 16.45))
X0, Y0 = (round(v, -1) for v in PLANE.xy(*PLANE.centre))  # the made-up things are told in metres from here


def at(x, y):
    lon, lat = PLANE.lonlat(X0 + x, Y0 + y)
    return {"lon": lon, "lat": lat}


_nodes = {}


def line(*points, **tags):
    return {"type": "way", "id": next(_ids), "tags": tags, "geometry": [at(*p) for p in points],
            "nodes": [_nodes.setdefault(p, len(_nodes) + 1) for p in points]}


def road(*points, **tags):
    return line(*points, **{"highway": "primary", **tags})


def node(x, y, **tags):
    return {"type": "node", "id": next(_ids), "tags": tags, **at(x, y)}


def box(x, y, size, **tags):
    return line((x, y), (x + size, y), (x + size, y + size), (x, y + size), (x, y), **tags)


@pytest.fixture
def zones(tmp_path):
    """gpkg as Giám sát ngập lụt writes it: rectangles (x0, y0, x1, y1) in pass 2, another place in pass 1."""
    def make(*rectangles):
        path = tmp_path / "flood.gpkg"
        path.unlink(missing_ok=True)
        ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(path))
        layer = ds.CreateLayer("flood", utm(), ogr.wkbPolygon)
        layer.CreateField(ogr.FieldDefn("luot", ogr.OFTInteger))
        for number, (x0, y0, x1, y1) in [(1, (-4000, -4000, 4000, 4000)), *((2, r) for r in rectangles)]:
            f = ogr.Feature(layer.GetLayerDefn())
            f["luot"] = number
            ring = ", ".join(f"{X0 + x} {Y0 + y}" for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)))
            f.SetGeometry(ogr.CreateGeometryFromWkt(f"POLYGON (({ring}))"))
            layer.CreateFeature(f)
        f = layer = ds = None
        return str(path)
    return make


def told(path, *elements, hazard=impact.FLOOD):
    read, srs = impact.read_zones(path, "flood", '"luot" = 2', REGION)
    assert srs.IsSame(utm())
    return impact.assess(list(elements), read, PLANE, hazard)


# ---------------------------------------------------------------------- roads
def test_length_of_a_flooded_road(zones):
    [r] = told(zones((0, -200, 1000, 200)), road((-3000, 0), (400, 0), ref="QL.1", name="Quốc lộ 1"), road((400, 0), (3000, 0), ref="QL.1"))
    assert (r["group"], r["name"], r["kind"], r["stretches"]) == (impact.ROAD, "QL.1", "Đường chính", 1)
    assert r["metres"] == pytest.approx(1000, abs=20) and r["shape"].Length() == pytest.approx(1000, abs=40)
    assert r["state"].endswith("km bị ngập") and r["info"] == "1 đoạn"


def test_both_carriageways_are_measured_once(zones):
    path = zones((0, -200, 1000, 200))
    [r] = told(path, road((-3000, 0), (3000, 0), ref="QL.1", oneway="yes"), road((3000, 20), (-3000, 20), ref="QL.1", oneway="yes"))
    assert r["metres"] == pytest.approx(1000, abs=20)
    [r] = told(path, road((-3000, 0), (3000, 0), ref="QL.1"), road((500, -1000), (500, 1000), ref="QL.1"))  # crossing, not beside
    assert r["metres"] == pytest.approx(1400, abs=40)


def test_stretches_bridges_and_stray_pixels(zones):
    path = zones((0, -200, 300, 200), (380, -200, 700, 200), (2000, -200, 2500, 200), (3000, -200, 3010, 200))
    [r] = told(path, road((-3000, 0), (3500, 0), ref="QL.1"))
    assert r["stretches"] == 2 and r["metres"] == pytest.approx(1120, abs=30)
    assert told(path, road((-100, 0), (800, 0), ref="QL.1", bridge="yes", layer="1")) == []  # over the water
    assert told(path, road((2990, 0), (3500, 0), ref="QL.1")) == []


def test_small_roads_are_one_row_each_kind(zones):
    rows = told(zones((0, -500, 1000, 500)), *(road((-100, y), (1100, y), highway="residential", name=f"Kiệt {y}") for y in (0, 100, 200)),
                line((-100, 300), (1100, 300), railway="rail", name="Đường sắt Bắc Nam"))
    assert [(r["group"], r["kind"], r["name"]) for r in rows] == [(impact.ROAD, "Đường sắt", "Đường sắt Bắc Nam"),
                                                                  (impact.SMALL, "Đường trong khu dân cư", "")]
    assert rows[1]["metres"] == pytest.approx(3000, abs=60) and rows[1]["info"] == "1 đoạn" or rows[1]["stretches"] == 3


# ----------------------------------------------------------------- settlements
def test_who_is_cut_off(zones):
    path = zones((1000, -3000, 1200, 3000), (3500, 3500, 3600, 3600))
    west, village = road((-9000, 0), (0, 0)), node(2000, 100, place="village", name="Làng A")
    dead_end = road((0, 0), (2000, 0), (2500, 0), highway="tertiary")
    names = lambda *e: [(p["group"], p["name"]) for p in told(path, *e) if p["group"] in (impact.CUT, impact.DWELLING)]  # noqa: E731
    assert names(west, dead_end, village) == [(impact.CUT, "Làng A")]
    assert names(west, dead_end, village, road((2500, 0), (9000, 0))) == []  # another way out
    assert names(west, road((0, 0), (2000, 0), (2500, 0), bridge="yes"), village) == []  # over the water
    assert names(road((1500, 0), (2500, 0)), village) == []  # no road led out before the flood, either
    assert names(west, dead_end, line((2500, 0), (9000, 0), railway="rail"), village) == [(impact.CUT, "Làng A")]
    assert names(village) == []


def test_settlements_with_flooded_ground(zones):
    path = zones((0, 0, 1000, 1000))
    [p] = told(path, node(500, 500, place="hamlet", name="Thôn B"), node(-2000, 0, place="hamlet", name="Xa"), node(500, 400, place="city", name="Huế"))
    assert p["name"] == "Thôn B" and p["kind"] == "Thôn, xóm" and p["share"] == pytest.approx(1, abs=0.02) and "quanh 500 m" in p["state"]
    [p] = told(path, node(-600, 500, place="hamlet", name="Gần"), hazard=impact.SPOTS)
    assert p["state"] == "Cách ô có điểm cháy 600 m"


def test_components():
    edges = np.array([(0, 1), (2, 3), (3, 1), (5, 6)])
    label = impact.components(8, edges)
    assert label[0] == label[1] == label[2] == label[3] and label[5] == label[6] and len(set(label)) == 4
    chain = np.stack([np.arange(5000), np.arange(1, 5001)], 1)[np.random.default_rng(1).permutation(5000)]
    assert set(impact.components(5001, chain)) == {0} and list(impact.components(3, edges[:0])) == [0, 1, 2]


# ----------------------------------------------------------------- facilities
def test_hospitals_schools_and_power(zones):
    rows = told(zones((0, 0, 1000, 1000)), box(900, 400, 200, amenity="hospital", name="Bệnh viện A"),
                node(500, 500, amenity="school", name="Trường B"), node(1100, 500, power="substation", voltage="110000", name="Trạm C"),
                node(1500, 500, amenity="fuel"), box(1040, 0, 100, amenity="clinic", name="Trạm y tế D"))
    assert [(r["group"], r["name"]) for r in rows] == [(impact.HEALTH, "Bệnh viện A"), (impact.HEALTH, "Trạm y tế D"),
                                                       (impact.SCHOOL, "Trường B"), (impact.SUPPLY, "Trạm C")]
    assert "% diện tích trong vùng ngập" in rows[0]["state"] and 35 <= int(rows[0]["state"].split("%")[0]) <= 65
    assert rows[2]["state"] == "Trong vùng ngập" and rows[3]["state"] == "Cách vùng ngập 100 m" and rows[1]["state"].startswith("Cách")


def test_bridges(zones):
    path = zones((0, -200, 1000, 200))
    river = line((1100, -3000), (1100, 3000), waterway="river")
    both = told(zones((0, -200, 1000, 200), (1200, -200, 1500, 200)), river, road((1000, 0), (1200, 0), bridge="yes", name="Cầu X"))
    assert [(r["name"], r["state"]) for r in both] == [("Cầu X", "Vùng ngập tới sát hai đầu cầu")]
    [one] = told(zones((0, -200, 1000, 200)), river, road((1000, 0), (1200, 0), bridge="yes", name="Cầu X"))
    assert one["state"] == "Vùng ngập tới sát một đầu cầu" and one["group"] == impact.BRIDGE
    assert told(path, line((500, -3000), (500, 3000), waterway="river"), road((-300, 0), (1300, 0), bridge="yes", name="Cầu Y")) == []


# ------------------------------------------------------------------ whole run
def arguments(path, out, **changes):
    return SimpleNamespace(**{"zones": path, "layer": "flood", "where": '"luot" = 2', "hazard": "flood", "output": str(out),
                              "region": ",".join(map(str, REGION)), **changes})


def test_run(zones, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(impact.bases, "download", lambda text: asked.append(text) or [
        road((-9000, 0), (3000, 0), ref="QL.1"), box(100, 100, 200, amenity="hospital", name="Bệnh viện A")])
    monkeypatch.setattr(impact.bases, "draw_ground", lambda *a: "nen.tif")
    impact.run(arguments(zones((0, -200, 1000, 200)), tmp_path / "out"))
    found = json.loads((tmp_path / "out" / "impact.json").read_text(encoding="utf-8"))
    assert "residential" in asked[0] and "(16.40000,107.40000,16.50000,107.50000)" in asked[0] and found["background"] == "nen.tif"
    assert [p["group"] for p in found["places"]] == [impact.ROAD, impact.HEALTH]
    assert found["places"][0]["outline"].startswith("MULTILINESTRING ((107.4") and found["places"][1]["outline"].startswith("POLYGON")
    assert "living_street" in asked[0] and "living_street" not in impact.query(REGION, False)
    with pytest.raises(RuntimeError, match="không có vùng"):
        impact.run(arguments(zones(), tmp_path / "out"))
    with pytest.raises(RuntimeError, match="Khu vực"):
        impact.run(arguments("x", tmp_path / "out", region="1,2,1,3"))


# --------------------------------------------------------------------- dialog
def place(group, name, x, state="Trong vùng ngập", metres=0, outline=""):
    return {"group": group, "kind": "Loại", "name": name, "state": state, "info": "", "metres": metres, "stretches": 1, "distance": 0,
            "osm": "", "outline": outline, **at(x, 0)}


LINE = "MULTILINESTRING ((107.44 16.45,107.46 16.45))"
PLACES = [place(impact.CUT, "Làng A", 0), place(impact.ROAD, "QL.1", 500, "2,1 km bị ngập", 2100, LINE),
          place(impact.HEALTH, "Bệnh viện B", 900, outline="POLYGON ((107.45 16.45,107.46 16.45,107.46 16.46,107.45 16.45))"),
          place(impact.SMALL, "", 1200, "5 km bị ngập", 5000, LINE)]


@pytest.fixture
def started(monkeypatch):
    from vgeoint.app.dialogs.impact import ImpactDialog
    from vgeoint.common.utils import settings

    settings().remove("Impact")
    runs = []
    monkeypatch.setattr(ImpactDialog, "_start", lambda self, args, text: runs.append((self.SCRIPT, *args)))
    yield runs
    QgsProject.instance().clear()
    settings().remove("Impact")


@pytest.fixture
def dialog(window, started, zones):
    from vgeoint.app.dialogs.impact import ImpactDialog, Source

    path = zones((0, -200, 1000, 200))
    flood = QgsVectorLayer(f"{path}|layername=flood", "Vùng ngập", "ogr")
    QgsProject.instance().addMapLayer(flood)
    d = ImpactDialog(window, window.map_canvas, None, Source(path, "flood", '"luot" = 2', "flood", ",".join(map(str, REGION)),
                                                             "13/10/2020 18:00", "Sentinel-1", flood.id()))
    d.show()
    yield d
    d.close()


def answer(d, tmp_path, places=PLACES, hazard="flood"):
    path = tmp_path / "impact.json"
    path.write_text(json.dumps({"hazard": hazard, "region": REGION, "small_roads": True, "background": "", "places": places}), encoding="utf-8")
    d.load(str(path))


def layers():
    return {lyr.customProperty("vgeoint/impact"): lyr for lyr in QgsProject.instance().mapLayers().values() if lyr.customProperty("vgeoint/impact")}


def test_runs_at_once_and_shows(dialog, started, tmp_path):
    assert len(started) == 1 and started[0][0] == "impact.py" and '"luot" = 2' in started[0] and "--region=107.4,16.4,107.5,16.5" in started[0]
    assert not dialog.pick_btn.isVisible() and not dialog.radius_spin.isVisible() and "13/10/2020" in dialog.windowTitle()
    answer(dialog, tmp_path)
    text = dialog.message.text()
    assert "1 khu dân cư có thể bị chia cắt; 2,1 km đường chính" in text and "1 cơ sở y tế" in text and "QL.1 (2,1 km)" in text
    assert dialog.table.rowCount() == 4 and dialog.table.item(1, 2).text() == "2,1 km bị ngập"
    assert {k: v.featureCount() for k, v in layers().items()} == {"vung": 1, "khu": 1, "noi": 4, "duong": 2}
    dialog.checks[impact.SMALL].setChecked(False)
    assert layers()["duong"].featureCount() == 1 and layers()["noi"].featureCount() == 3
    dialog.checks[impact.ROAD].setChecked(False)
    assert "duong" not in layers()
    dialog._place_clicked(dialog.table.item(0, 0))


def test_nothing_hit(dialog, tmp_path):
    answer(dialog, tmp_path, [])
    assert "Chưa chắc là không có" in dialog.message.text() and not dialog.report_btn.isEnabled() and set(layers()) == {"vung"}
    answer(dialog, tmp_path, PLACES[2:3])
    assert "Không có đường chính nào trong vùng ngập" in dialog.message.text()


def test_report_and_files(dialog, tmp_path):
    from vgeoint.app import report_sections

    answer(dialog, tmp_path)
    [part] = report_sections.on_map()
    assert "13/10/2020 18:00" in part.paragraphs[0] and len(part.tables) == 4 and len(part.figures[0]["layers"]) == 4
    for t in part.tables:
        assert sum(t["widths"]) == 100 and all(len(t["headers"]) == len(t["widths"]) == len(t["aligns"]) == len(r) for r in t["rows"])
    assert not report_sections.draw(part, []).images[0][1].isNull()
    dialog.report_btn.click()
    assert dialog.report_dialog.template_combo.currentData() == "impact"
    dialog.report_dialog.close()
    assert dialog.save(str(tmp_path / "a.gpkg")) and dialog.save(str(tmp_path / "b.kml"))
    for source, count in ((f"{tmp_path / 'a.gpkg'}|layername=anh_huong", 4), (f"{tmp_path / 'a.gpkg'}|layername=duong", 2),
                          (str(tmp_path / "b.kml"), 4), (str(tmp_path / "b_duong.kml"), 2)):
        assert QgsVectorLayer(source, "x", "ogr").featureCount() == count


def test_without_a_source(window, started):
    from vgeoint.app.dialogs.impact import ImpactDialog

    d = ImpactDialog(window, window.map_canvas, window.layer_tree_view)
    assert started == [] and "Giám sát ngập lụt" in d.message.text()
    d.close()


@pytest.mark.parametrize("name,p,expected", [
    ("flood", {"flood_ha": 12}, "flood"), ("flood", {"flood_ha": 0}, None), ("fire", {"fires": None, "burnt_ha": 5}, "burnt"),
    ("fire", {"fires": None, "burnt_ha": 0}, None), ("fire", {"fires": 3}, "spots"), ("fire", {"fires": 0}, None), ("sea", {}, None)])
def test_which_passes_can_be_assessed(window, name, p, expected):
    import importlib

    cls = getattr(importlib.import_module(f"vgeoint.app.dialogs.{name}_monitor"), f"{name.capitalize()}MonitorDialog")
    d = cls(window, window.map_canvas, window.layer_tree_view)
    found = d.impact_of({"index": 4, **p})
    assert (found and found[0]) == expected and (not found or found[1].startswith('"luot" = 4'))
    assert d.impact_btn.isHidden() == (name == "sea") and not d.impact_btn.isEnabled()
    d.close()


def test_from_the_flood_monitor(window, started, zones, tmp_path):
    from osgeo import gdal

    from vgeoint.app.dialogs.flood_monitor import FloodMonitorDialog

    zones((0, -200, 1000, 200))
    picture = str(tmp_path / "anh.tif")
    ds = gdal.GetDriverByName("GTiff").Create(picture, 10, 10, 1)
    ds.SetGeoTransform((X0, 100, 0, Y0, 0, -100))
    ds.SetProjection(utm().ExportToWkt())
    ds = None
    p = {"index": 2, "time": "13/10/2020 18:00", "sensor": "Sentinel-1", "visible": 100, "flood_ha": 40, "zones": 1, "crop_ha": 0,
         "built_ha": 0, "wet_before_ha": 0, "change_ha": None, "references": 3, "reason": "", "picture": picture}
    (tmp_path / "summary.json").write_text(json.dumps({"region": ",".join(map(str, REGION)), "min_area_ha": 1, "zones": str(tmp_path / "flood.gpkg"),
                                                       "passes": [p, {**p, "index": 3, "flood_ha": 0}]}), encoding="utf-8")
    d = FloodMonitorDialog(window, window.map_canvas, window.layer_tree_view)
    d.show()
    assert d.load_summary(str(tmp_path / "summary.json"))
    d.table.selectRow(1)
    assert not d.impact_btn.isEnabled()
    d.table.selectRow(0)
    d.impact_btn.click()
    assert d.isHidden() and not d.panel.isVisible() and d.impact_dialog.isVisible() and '"luot" = 2' in started[-1]
    assert d.impact_dialog.source.shown in QgsProject.instance().mapLayers()
    d.impact_dialog.close()
    assert d.panel.isVisible()
    d.close()
