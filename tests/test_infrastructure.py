"""Tra cứu hạ tầng quanh khu vực: sorting out made-up pieces of the open map (no network), and the dialog with a stand-in for
the script."""

import json

import pytest
from qgis.core import QgsProject

from vgeoint.ai.scripts import bases
from vgeoint.ai.scripts import infrastructure as infra

CENTRE = (106.0, 16.0)
PLANE = bases.Plane(CENTRE)
_ids = iter(range(1, 10**6))


def at(x, y):
    lon, lat = PLANE.lonlat(x, y)
    return {"lon": lon, "lat": lat}


def line(*points, **tags):
    return {"type": "way", "id": next(_ids), "tags": tags, "geometry": [at(*p) for p in points]}


def box(x, y, size, **tags):
    return line((x, y), (x + size, y), (x + size, y + size), (x, y + size), (x, y), **tags)


def node(x, y, **tags):
    return {"type": "node", "id": next(_ids), "tags": tags, **at(x, y)}


def look(*elements):
    return [infra.to_place(e, PLANE) for e in infra.arrange(list(elements), PLANE)]


RIVER = line((500, -5000), (500, 5000), waterway="river", name="Sông Hồng")


def road(x0, x1, y=0, **tags):
    return line((x0, y), (x1, y), **{"bridge": "yes", "highway": "primary", **tags})


# -------------------------------------------------------------------- bridges
def test_lanes_and_pieces_are_one_bridge():
    [p] = look(RIVER, road(0, 600, name="Cầu Đông Trù", lanes="4", oneway="yes", ref="QL.5"), road(600, 1000, lanes="3"),
               road(0, 1000, 25, name="Cầu Đông Trù", oneway="yes", maxweight="18"), road(0, 1000, 50, highway="secondary", maxweight="1"))
    assert (p["group"], p["name"], p["kind"], p["outline"]) == (infra.BRIDGE, "Cầu Đông Trù", "Cầu đường bộ", "")
    assert p["info"] == "dài khoảng 1001 m, qua sông, kênh, 4 làn cho một chiều, biển tải trọng 1 đến 18 tấn tùy làn, trên QL.5"


def test_bridges_side_by_side_with_names_stay_apart():
    found = look(RIVER, road(0, 1000, name="Cầu A"), road(0, 1000, 30, name="Cầu B"),
                 line((0, 5), (1000, 5), bridge="yes", railway="rail"))
    assert sorted(p["name"] for p in found) == ["Cầu A", "Cầu B"]
    assert "Cầu đường bộ, đường sắt" in {p["kind"] for p in found}


def test_which_bridges_are_told_first():
    def group(*elements):
        return [(p["group"], p["kind"]) for p in look(RIVER, *elements)]

    assert group(road(2000, 2300)) == [(infra.FLYOVER, "Cầu đường bộ")]  # over nothing that is known
    assert group(road(400, 600)) == [(infra.BRIDGE, "Cầu đường bộ")]
    assert group(road(480, 520, name="Cầu Kênh")) == [(infra.FLYOVER, "Cầu đường bộ")]  # short
    assert group(road(400, 600, name="Cầu vượt X")) == [(infra.FLYOVER, "Cầu vượt")]
    [p] = look(road(2000, 2100, **{"bridge:name": "Cầu Đò Xu", "name": "Hướng đi Hội An"}))  # the river is not drawn
    assert (p["group"], p["info"]) == (infra.BRIDGE, "dài khoảng 100 m")
    assert group(road(495, 505)) == [] and group(line((400, 0), (600, 0), man_made="bridge", name="Cầu đi bộ")) == []
    assert len(group(line((400, 0), (600, 0), bridge="yes", railway="rail"))) == 1


def test_the_name_of_the_road_is_not_that_of_the_bridge():
    [p] = look(RIVER, road(400, 600, name="Đường Thanh Tịnh"))
    assert p["name"] == "" and p["info"].endswith("trên Đường Thanh Tịnh")
    [p] = look(RIVER, road(400, 600, name="Đường X"), box(390, -20, 220, man_made="bridge", name="Cầu Y"))
    assert p["name"] == "Cầu Y" and p["kind"] == "Cầu đường bộ"


# --------------------------------------------------------------- other things
@pytest.mark.parametrize("tags,expected", [
    ({"amenity": "hospital", "name": "Bệnh viện 108", "beds": "1200"}, (infra.HOSPITAL, "Bệnh viện", "1200 giường")),
    ({"amenity": "hospital", "name": "Nha khoa Sài Gòn"}, None),
    ({"amenity": "ferry_terminal"}, (infra.PORT, "Bến phà, bến tàu khách", "")),
    ({"industrial": "port", "landuse": "industrial"}, (infra.PORT, "Cảng", "")),
    ({"power": "substation", "voltage": "220000;110000"}, (infra.POWER, "Trạm biến áp", "220 kV")),
    ({"power": "substation", "name": "Trạm biến áp 110kV Hòa Xuân"}, (infra.POWER, "Trạm biến áp", "110 kV")),
    ({"power": "substation", "voltage": "22000", "name": "Trạm X"}, None), ({"power": "substation"}, None),
    ({"power": "substation", "name": "I"}, None),
    ({"power": "plant", "plant:source": "hydro", "plant:output:electricity": "1920 MW"}, (infra.POWER, "Thủy điện", "1920 MW")),
    ({"power": "plant", "plant:output:electricity": "yes"}, (infra.POWER, "Nhà máy điện", "")),
    ({"man_made": "storage_tank", "content": "fuel"}, (infra.FUEL, "Kho, bồn xăng dầu, khí", "")),
    ({"amenity": "fuel"}, (infra.PUMP, "Cây xăng", "")), ({"railway": "station"}, (infra.STATION, "Ga đường sắt", "")),
    ({"railway": "station", "station": "subway"}, (infra.STATION, "Ga tàu điện", "")),
    ({"waterway": "dam", "height": "12.5 m"}, (infra.WATER, "Đập", "cao 12,5 m")),
    ({"railway": "station", "disused": "yes"}, None), ({"disused:amenity": "fuel", "amenity": "fuel"}, None)])
def test_kinds(tags, expected):
    assert infra.sort_out(tags) == expected


def test_pieces_of_one_place():
    [p] = look(*(node(60 * i, 0, man_made="storage_tank", content="fuel") for i in range(5)))
    assert p["group"] == infra.FUEL
    [p] = look(box(0, 0, 300, amenity="hospital", name="Bệnh viện A"), node(100, 100, amenity="hospital"))
    assert p["name"] == "Bệnh viện A" and p["outline"].startswith("POLYGON")
    assert len(look(node(0, 0, amenity="hospital", name="A"), node(10, 0, amenity="hospital", name="B"))) == 2
    assert len(look(node(0, 0, amenity="fuel"), node(10, 0, amenity="hospital"))) == 2


# --------------------------------------------------------------------- dialog
def place(group, name, x, info="", outline=""):
    return {"group": group, "kind": "Loại", "name": name, "info": info, "distance": x / 1000, "osm": "way/1", "outline": outline, **at(x, 0)}


PLACES = [place(infra.BRIDGE, "Cầu Long Biên", 400, "dài khoảng 1731 m"), place(infra.BRIDGE, "", 900),
          place(infra.POWER, "Trạm A", 1500, "220 kV", PLANE.outline(bases.shape_of(box(1400, 0, 200), PLANE))),
          place(infra.HOSPITAL, "Bệnh viện B", 2000), place(infra.FLYOVER, "", 2500), place(infra.PUMP, "", 2600)]


@pytest.fixture
def dialog(window, monkeypatch):
    from vgeoint.app.dialogs.infrastructure import InfrastructureDialog
    from vgeoint.common.utils import settings

    settings().remove("Infrastructure")
    runs = []
    monkeypatch.setattr(InfrastructureDialog, "_start", lambda self, args, text: runs.append((self.SCRIPT, *args)))
    d = InfrastructureDialog(window, window.map_canvas, window.layer_tree_view)
    d.runs = runs
    d.show()
    yield d
    d.close()
    QgsProject.instance().clear()
    settings().remove("Infrastructure")


def answer(d, tmp_path, places=PLACES):
    path = tmp_path / "infrastructure.json"
    path.write_text(json.dumps({"centre": CENTRE, "radius": 10, "background": "", "places": places}), encoding="utf-8")
    d.load(str(path))


def layers():
    return {lyr.customProperty("vgeoint/infrastructure"): lyr for lyr in QgsProject.instance().mapLayers().values()}


def test_a_click_runs_and_shows(dialog, tmp_path):
    dialog._map_clicked(*CENTRE)
    assert dialog.runs[0][:4] == ("infrastructure.py", "--centre=106.0000000,16.0000000", "--radius", "10")
    answer(dialog, tmp_path)
    text = dialog.message.text()
    assert "2 cầu, 1 nhà máy, trạm điện, 1 bệnh viện" in text and "Cầu Long Biên (400 m), Bệnh viện B (2,0 km)" in text
    rows = [[dialog.table.item(r, c).text() for c in range(4)] for r in range(dialog.table.rowCount())]
    assert rows[0] == ["Cầu Long Biên", "Loại", "400 m", "dài khoảng 1731 m"] and len(rows) == 4  # the small things wait for their box
    assert "dài khoảng" in dialog.table.item(0, 0).toolTip() and layers()["noi"].featureCount() == 4 and layers()["khu"].featureCount() == 1
    dialog.checks[infra.PUMP].setChecked(True)
    assert dialog.table.rowCount() == 5
    dialog.name_edit.setText("220 kv")
    assert [p["name"] for p in dialog.shown()] == ["Trạm A"]


def test_both_tools_stay_beside_each_other(dialog, window, tmp_path):
    from vgeoint.app.dialogs.bases import BasesDialog

    dialog._map_clicked(*CENTRE)
    answer(dialog, tmp_path)
    other = BasesDialog(window, window.map_canvas, window.layer_tree_view)
    other._remove_layers()
    assert set(layers()) == {"vung", "khu", "noi"} and other.windowTitle() != dialog.windowTitle()
    other.close()


def test_nothing_found(dialog, tmp_path):
    dialog._map_clicked(*CENTRE)
    answer(dialog, tmp_path, [])
    assert "Chưa chắc là không có" in dialog.message.text() and not dialog.report_btn.isEnabled()
    answer(dialog, tmp_path, PLACES[-1:])
    assert "Chỉ có cầu vượt, cầu nhỏ, cây xăng" in dialog.message.text()


def test_report_and_files(dialog, tmp_path):
    from qgis.core import QgsVectorLayer

    from vgeoint.app import report_sections

    for box_ in dialog.checks.values():
        box_.setChecked(True)
    dialog._map_clicked(*CENTRE)
    every = [place(g, f"Nơi {i}", 300 * i) for i, g in enumerate(infra.GROUPS, 1)]
    answer(dialog, tmp_path, every)
    [part] = report_sections.on_map()
    assert len(part.tables) == len(infra.GROUPS) and len(part.figures[0]["legend"]) == len(infra.GROUPS) + 1
    for t in part.tables:
        assert sum(t["widths"]) == 100 and all(len(t["headers"]) == len(t["widths"]) == len(t["aligns"]) == len(r) for r in t["rows"])
    assert not report_sections.draw(part, []).images[0][1].isNull()  # every sign has its legend
    dialog.report_btn.click()
    assert dialog.report_dialog.template_combo.currentData() == "infrastructure"
    dialog.report_dialog.close()
    assert dialog.save(str(tmp_path / "a.kml")) and QgsVectorLayer(str(tmp_path / "a.kml"), "x", "ogr").featureCount() == 9
