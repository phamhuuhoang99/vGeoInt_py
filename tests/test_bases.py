"""Sân bay, doanh trại: sorting out made-up pieces of the open map (no network), and the dialog with a stand-in for the script."""

import json

import pytest
from qgis.core import QgsPointXY, QgsProject

from vgeoint.ai.scripts import bases

CENTRE = (106.0, 16.0)
PLANE = bases.Plane(CENTRE)
_ids = iter(range(1, 10**6))


def at(x, y):
    lon, lat = PLANE.lonlat(x, y)
    return {"lon": lon, "lat": lat}


def box(x, y, size, **tags):
    corners = [(x, y), (x + size, y), (x + size, y + size), (x, y + size), (x, y)]
    return {"type": "way", "id": next(_ids), "tags": tags, "geometry": [at(*c) for c in corners]}


def line(*points, **tags):
    return {"type": "way", "id": next(_ids), "tags": tags, "geometry": [at(*p) for p in points]}


def node(x, y, **tags):
    return {"type": "node", "id": next(_ids), "tags": tags, **at(x, y)}


def look(*elements):
    return [bases.to_place(e, PLANE) for e in bases.arrange(list(elements), PLANE)]


def test_kinds_by_name_and_tag():
    def of(name="", **tags):
        return bases.sort_out({"name": name, **tags})

    assert of("Trung đoàn 375 - Bộ Tư lệnh Cảnh vệ")[0] == bases.BARRACKS
    assert of("Bộ Tư lệnh Quân khu 7") == (bases.OFFICE, "Cơ quan chỉ huy")
    assert of("Trường bắn Dốc 47")[1] == "Trường bắn, thao trường" and of("Trường Sĩ quan Lục quân 2")[1].startswith("Trường, học")
    assert of("Đồn Biên Phòng 645", military="barracks")[1] == "Đồn, trạm biên phòng"
    assert of(military="barracks") == of(building="barracks") == (bases.BARRACKS, "Doanh trại, đơn vị")
    assert of(landuse="military") == of("K690", military="yes") == (bases.UNKNOWN, bases.NOT_CLEAR)


def test_names_in_a_script_that_is_not_read_here():
    assert bases.name_of({"name": "ท่าอากาศยานนครพนม", "name:en": "Nakhon Phanom Airport"}) == "Nakhon Phanom Airport"
    assert bases.name_of({"name": "Sân bay Đồng Hới", "name:en": "Dong Hoi Airport"}) == "Sân bay Đồng Hới"
    assert bases.name_of({"name": "ท่าอากาศยาน"}) == "ท่าอากาศยาน"


def test_an_airfield_is_one_entry():
    [p] = look(box(0, 0, 3000, aeroway="aerodrome", name="Sân bay A", icao="VVAA", landuse="military"),
               line((200, 500), (2700, 500), aeroway="runway", ref="09/27", surface="concrete"),
               line((200, 900), (1700, 900), aeroway="runway"),
               node(1000, 1500, aeroway="helipad"), box(100, 2000, 300, landuse="military"),
               box(-100, -100, 3300, landuse="military"))
    assert (p["group"], p["kind"], p["name"], p["code"]) == (bases.AIR, "Sân bay quân sự", "Sân bay A", "VVAA")
    assert [(r["ref"], r["length"], r["surface"]) for r in p["runways"]] == [("09/27", 2500, "bê tông"), ("", 1500, "")]
    assert p["hectares"] == pytest.approx(900, abs=1)


def test_kinds_of_airfields():
    def kind(**tags):
        return look(node(0, 0, aeroway="aerodrome", name="X", **tags))[0]["kind"]

    assert kind() == "Sân bay" and kind(iata="HAN") == kind(aerodrome="international") == "Sân bay dân dụng"
    assert kind(**{"aerodrome:type": "public", "landuse": "military"}) == "Sân bay dân dụng, có khu quân sự"
    assert kind(military="airfield", disused="yes") == "Sân bay quân sự (không còn dùng)"
    [p] = look(line((0, 0), (1000, 0), aeroway="runway"), line((0, 200), (900, 200), aeroway="runway"))
    assert p["kind"] == "Đường băng, chưa rõ sân bay" and [r["length"] for r in p["runways"]] == [1000, 900]
    assert look(box(0, 0, 900, landuse="military", name="Sân bay B"))[0]["group"] == bases.AIR


def test_runway_drawn_as_an_area():
    [p] = look({"type": "way", "id": 1, "tags": {"aeroway": "runway"},
                "geometry": [at(*c) for c in ((0, 0), (2000, 0), (2000, 50), (0, 50), (0, 0))]})
    assert p["runways"][0]["length"] == pytest.approx(2000, abs=2)


def test_pieces_of_a_ground_are_joined_and_units_kept_apart():
    [p] = look(box(0, 0, 200, landuse="military"), box(210, 0, 200, landuse="military"), box(20, 20, 30, building="barracks"))
    assert p["group"] == bases.BARRACKS and p["hectares"] == pytest.approx(8, abs=0.1)
    # Two units side by side, with a nameless piece that touches both
    found = look(box(0, 0, 200, landuse="military", name="Trung đoàn 1"), box(200, 0, 200, landuse="military"),
                 box(400, 0, 200, landuse="military", name="Trung đoàn 2"))
    assert sorted(p["name"] for p in found if p["name"]) == ["Trung đoàn 1", "Trung đoàn 2"]
    assert len(look(box(0, 0, 200, landuse="military", name="Sư đoàn 9"), box(600, 0, 200, military="base", name="Sư đoàn 9"))) == 1
    assert len(look(box(0, 0, 200, landuse="military"), box(300, 0, 200, landuse="military"))) == 2


def test_small_and_old_things_are_left_out():
    assert look(node(0, 0, military="trench"), node(9, 0, military="bunker", name="Kitchen"), node(0, 0, military="yes"),
                box(0, 0, 500, landuse="military", historic="yes"), box(5000, 0, 10, landuse="military")) == []


def test_relation_with_its_outline_in_parts():
    ring = [(0, 0), (1000, 0), (1000, 1000), (0, 1000), (0, 0)]
    members = [{"type": "way", "role": "outer", "geometry": [at(*p) for p in part]} for part in (ring[:3], ring[2:])]
    [p] = look({"type": "relation", "id": 5, "tags": {"aeroway": "aerodrome", "name": "C"}, "members": members})
    assert p["hectares"] == pytest.approx(100, abs=0.5) and p["outline"].startswith("POLYGON") and p["osm"] == "relation/5"
    lon, lat = PLANE.lonlat(500, 500)
    assert abs(p["lon"] - lon) < 1e-5 and abs(p["lat"] - lat) < 1e-5


def test_a_part_of_the_answer_is_not_taken_for_all(monkeypatch):
    class Answer:
        def __init__(self, data):
            self.data = json.dumps(data).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def read(self):
            return self.data

    answers = [Answer({"elements": [1], "remark": "runtime error: Query timed out"}), Answer({"elements": [1, 2]})]
    monkeypatch.setattr(bases.urllib.request, "urlopen", lambda *a, **k: answers.pop(0))
    monkeypatch.setattr(bases.time, "sleep", lambda s: None)
    assert bases.download("x") == [1, 2]
    with pytest.raises((RuntimeError, IndexError)):
        bases.download("x")


# --------------------------------------------------------------------- dialog
def place(group, name, x, y=0, **more):
    p = {"group": group, "kind": "Loại", "name": name, "hectares": None, "distance": x / 1000, "runways": [], "code": "",
         "osm": "way/1", "outline": "", **at(x, y)}
    return {**p, **more}


PLACES = [
    place(bases.AIR, "Sân bay A", 3000, kind="Sân bay quân sự", code="VVAA", hectares=900.0,
          runways=[{"ref": "09/27", "length": 2500, "surface": "bê tông"}, {"ref": "", "length": 1500, "surface": ""}],
          outline=PLANE.outline(bases.shape_of(box(2000, 0, 3000), PLANE))),
    place(bases.BARRACKS, "Sư đoàn 9", 4000, hectares=0.04), place(bases.BARRACKS, "", 6000),
    place(bases.UNKNOWN, "K690", 7000), place(bases.OFFICE, "Kho 205", 8000),
]


@pytest.fixture
def dialog(window, monkeypatch):
    from vgeoint.app.dialogs.bases import BasesDialog
    from vgeoint.common.utils import settings

    settings().remove("Bases")
    runs = []
    monkeypatch.setattr(BasesDialog, "_start", lambda self, args, text: runs.append(args))
    d = BasesDialog(window, window.map_canvas, window.layer_tree_view)
    d.runs, d.asked = runs, []
    monkeypatch.setattr(d.pictures, "want", d.asked.append)  # no network
    d.show()
    yield d
    d.close()
    QgsProject.instance().clear()
    settings().remove("Bases")


def answer(d, tmp_path, places=PLACES):
    path = tmp_path / "bases.json"
    path.write_text(json.dumps({"centre": CENTRE, "radius": d.radius_spin.value(), "background": "", "places": places}),
                    encoding="utf-8")
    d.load(str(path))


def layers():
    return {lyr.customProperty("vgeoint/bases"): lyr for lyr in QgsProject.instance().mapLayers().values()}


def test_a_click_runs_and_shows(dialog, tmp_path):
    from vgeoint.app import report_sections

    assert dialog.clicks.active() and not dialog.report_btn.isEnabled() and not dialog.save_btn.isEnabled()
    dialog._map_clicked(*CENTRE)
    assert dialog.runs[0][0] == "--centre=106.0000000,16.0000000" and dialog.runs[0][2] == "50" and set(layers()) == {"vung"}
    answer(dialog, tmp_path)
    assert "1 sân bay, 2 doanh trại" in dialog.message.text() and "Sân bay A (3,0 km)" in dialog.message.text()
    assert dialog.details_btn.isChecked() and dialog.report_btn.isEnabled()
    rows = [[dialog.table.item(r, c).text() for c in range(5)] for r in range(dialog.table.rowCount())]
    assert rows[0] == ["Sân bay A", "Sân bay quân sự", "3,0 km", "900 ha", "2 đường, dài nhất 2.500 m, bê tông"]
    assert [r[0] for r in rows] == ["Sân bay A", "Sư đoàn 9", "(chưa có tên)", "K690"] and rows[1][3] == "dưới 0,1 ha"
    assert dialog.checks[bases.OFFICE].text().endswith("(1)")
    found = layers()
    assert set(found) == {"vung", "khu", "noi"} and found["noi"].featureCount() == 4 and found["khu"].featureCount() == 1
    assert report_sections.of_a_tool(found["noi"])
    assert len(QgsProject.instance().layerTreeRoot().findGroups()) == 1
    box_ = found["khu"].extent()
    assert box_.contains(QgsPointXY(*PLANE.lonlat(3500, 1500)))


def test_filters(dialog, tmp_path):
    dialog._map_clicked(*CENTRE)
    answer(dialog, tmp_path)
    dialog.checks[bases.OFFICE].setChecked(True)
    assert dialog.table.rowCount() == 5
    for text, names in (("su doan", ["Sư đoàn 9"]), ("SÂN vvaa", ["Sân bay A"]), ("không có", [])):
        dialog.name_edit.setText(text)
        assert [p["name"] for p in dialog.shown()] == names
    assert set(layers()) == {"vung"} and not dialog.report_btn.isEnabled()
    dialog.name_edit.clear()
    assert layers()["noi"].featureCount() == 5 and dialog.report_btn.isEnabled()


def test_nothing_found_and_another_radius(dialog, tmp_path):
    dialog._map_clicked(*CENTRE)
    answer(dialog, tmp_path, [])
    assert "Chưa chắc là không có" in dialog.message.text() and not dialog.report_btn.isEnabled()
    dialog.radius_spin.setValue(100)
    assert dialog._again.isActive()
    dialog.compute()
    assert dialog.runs[-1][2] == "100" and dialog.found is None


def test_report_and_files(dialog, tmp_path):
    from qgis.core import QgsVectorLayer

    from vgeoint.app import report_sections

    dialog._map_clicked(*CENTRE)
    answer(dialog, tmp_path)
    [part] = report_sections.on_map()
    assert [t["caption"] for t in part.tables] == ["Các sân bay", "Các khu quân sự"] and "OpenStreetMap" in part.source
    for t in part.tables:
        assert all(len(t["headers"]) == len(t["widths"]) == len(t["aligns"]) == len(row) for row in t["rows"])
        assert sum(t["widths"]) == 100
    dialog.report_btn.click()
    assert dialog.report_dialog.template_combo.currentData() == "bases"
    dialog.report_dialog.close()
    for name in ("a.kml", "a.gpkg"):
        assert dialog.save(str(tmp_path / name)) and QgsVectorLayer(str(tmp_path / name), "x", "ogr").featureCount() == 4
    dialog._place_clicked(dialog.table.item(0, 0))
    dialog._place_clicked(dialog.table.item(1, 0))
    dialog.close()
    assert set(layers()) == {"vung", "khu", "noi"}  # they stay on the map


# -------------------------------------------------------------------- pictures
def test_pictures_of_the_rows_that_are_seen(dialog, tmp_path):
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtGui import QColor, QImage

    dialog._map_clicked(*CENTRE)
    answer(dialog, tmp_path)
    column = len(dialog.HEADERS)
    assert dialog.table.horizontalHeaderItem(column).text() == "Ảnh vệ tinh"
    assert dialog.table.horizontalHeader().visualIndex(column) == 1
    assert dialog.table.item(0, column).text() == "đang tải ảnh..."
    dialog._want_pictures()
    first = dialog.shown()[0]
    assert dialog.asked[-1][0] == (dialog._picture_key(first), first["outline"], first["lon"], first["lat"])

    image = QImage(48, 32, QImage.Format.Format_RGB32)
    image.fill(QColor("green"))
    keys = [dialog._picture_key(p) for p in dialog.shown()]
    dialog.pictures.images = {keys[0]: image, keys[1]: None}
    for key in keys[:2]:
        dialog.pictures.ready.emit(key)
    there, missing = dialog.table.item(0, column), dialog.table.item(1, column)
    assert not there.data(Qt.ItemDataRole.DecorationRole).isNull() and "data:image/jpeg" in there.toolTip() and not there.text()
    assert missing.text() == "không có ảnh"
    dialog._show_places()  # kept when the filter changes
    assert not dialog.table.item(0, column).data(Qt.ItemDataRole.DecorationRole).isNull()


def test_picture_window_and_outline():
    from qgis.PyQt.QtGui import QColor, QImage

    from vgeoint.app.dialogs import _ground_pictures as gp

    point = gp.outline_of("", 105.0, 21.0)
    window = gp.window_of(point, 21.0)
    assert window.width() * 0.9336 == pytest.approx(gp.LEAST, rel=.01)
    shape = gp.outline_of("POLYGON((105 21, 105.02 21, 105.02 21.01, 105 21.01, 105 21))", 105.01, 21.005)
    window = gp.window_of(shape, 21.0)
    assert window.contains(shape.boundingBox()) and window.width() / window.height() == pytest.approx(1.5)
    image = QImage(gp.SIZE, QImage.Format.Format_RGB32)
    image.fill(QColor("black"))
    gp.draw_outline(image, shape, window)
    left = round((shape.boundingBox().xMinimum() - window.xMinimum()) / window.width() * image.width())
    assert image.pixelColor(left, 160).red() > 200 and image.pixelColor(240, 160).red() == 0


def test_picture_is_drawn_or_told_missing(window, monkeypatch, tmp_path):
    import numpy as np
    from osgeo import gdal, osr
    from qgis.core import QgsRasterLayer
    from qgis.PyQt.QtTest import QTest

    from vgeoint.app.dialogs import _ground_pictures as gp

    path, wgs = str(tmp_path / "ground.tif"), osr.SpatialReference()
    wgs.ImportFromEPSG(4326)
    ds = gdal.GetDriverByName("GTiff").Create(path, 20, 20, 3, gdal.GDT_Byte)
    ds.SetGeoTransform((104.9, .01, 0, 21.1, 0, -.01))
    ds.SetProjection(wgs.ExportToWkt())
    for b in (1, 2, 3):
        ds.GetRasterBand(b).WriteArray(np.full((20, 20), 90, np.uint8))
    ds = None
    monkeypatch.setattr(gp, "basemap_layer", lambda key: QgsRasterLayer(path, "ground"))
    pictures, came = gp.GroundPictures(), []
    pictures.ready.connect(lambda key: came.append(key))
    pictures.want([(n, "", 105.0 + n * 5, 21.0) for n in range(5)])  # all but the first lie outside
    for _ in range(100):
        if len(came) == 5:
            break
        QTest.qWait(50)
    assert sorted(came) == [0, 1, 2, 3, 4]
    assert pictures.images[0] is not None and pictures.images[3] is None
    pictures.forget()
    assert not pictures.images


def test_every_kind_has_its_own_sign(dialog, tmp_path):
    from qgis.PyQt.QtCore import QSize
    from vgeoint.app.dialogs import _signs

    dialog._map_clicked(*CENTRE)
    answer(dialog, tmp_path)
    marks = {c.value(): c.symbol().clone() for c in layers()["noi"].renderer().categories()}
    paths = {g: m.symbolLayer(0).path() for g, m in marks.items()}
    assert set(marks) == {bases.AIR, bases.BARRACKS, bases.UNKNOWN} and len(set(paths.values())) == 3
    assert all(p.startswith("base64:") for p in paths.values())  # no file that another computer lacks
    assert all(not b.icon().isNull() for b in dialog.checks.values())
    seen = set()
    for sign in _signs.SIGNS:
        image = _signs.symbol_of(sign, "#d03b3b", 7).asImage(QSize(64, 64))
        colours = [image.pixelColor(x, y) for x in range(8, 56, 2) for y in range(8, 56, 2)]
        white = sum(c.alpha() > 200 and min(c.red(), c.green(), c.blue()) > 200 for c in colours)
        red = sum(c.alpha() > 200 and c.red() > 180 and c.green() < 90 for c in colours)
        assert white > 20 and red > 60, sign
        seen.add(bytes(image.constBits().asarray(image.sizeInBytes())))
    assert len(seen) == len(_signs.SIGNS)
