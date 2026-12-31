"""Tìm nơi tương tự: made-up numbers of the ground (no network), and the dialog with a stand-in for the script."""

import json
import sys

import numpy as np
import pytest
from osgeo import gdal, osr
from qgis.core import QgsProject

from vgeoint.ai.scripts import bases, similar

CENTRE = (105.8, 21.0)
FIELD, TOWN, MINE = range(3)


@pytest.fixture(scope="module")
def tile(tmp_path_factory):
    """Fields with towns and four mines, 8 x 8 km at 10 m; the first row is the southern one, as in the store."""
    dice = np.random.default_rng(1)
    kinds = dice.normal(size=(3, 64))
    kinds[MINE] = kinds[TOWN] * 0.5 + kinds[MINE]  # not quite unlike a town
    ground = np.zeros((800, 800), int)
    ground[100:300, 100:260] = TOWN
    ground[600:700, 500:640] = TOWN
    for r, c in ((400, 400), (200, 600), (650, 200), (420, 150)):
        ground[r:r + 20, c:c + 30] = MINE
    values = kinds[ground] + dice.normal(scale=0.35, size=(800, 800, 64))
    values /= np.linalg.norm(values, axis=2, keepdims=True)
    stored = np.clip(np.round(np.sqrt(np.abs(values)) * 127.5) * np.sign(values), -127, 127).astype(np.int8)
    stored[:, 780:] = similar.NONE
    grid = similar.Grid(CENTRE, 4, 10)
    west, south, _, _ = grid.bounds()
    path = str(tmp_path_factory.mktemp("aef") / "tile.tif")
    ds = gdal.GetDriverByName("GTiff").Create(path, 800, 800, 64, gdal.GDT_Int8, ["COMPRESS=DEFLATE", "INTERLEAVE=BAND"])
    ds.SetGeoTransform((west, 10, 0, south, 0, 10))
    s = osr.SpatialReference()
    s.ImportFromEPSG(grid.epsg)
    ds.SetProjection(s.ExportToWkt())
    for b in range(64):
        ds.GetRasterBand(b + 1).WriteArray(stored[:, :, b])
        ds.GetRasterBand(b + 1).SetNoDataValue(similar.NONE)
    ds = None
    return path


def at(row, column):
    """Longitude and latitude of a cell of the tile."""
    return similar.Grid(CENTRE, 4, 10).lonlat(column + 0.5, 800 - row - 0.5)


@pytest.fixture
def run(tile, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(similar, "configure", lambda: None)
    monkeypatch.setattr(similar, "files_of", lambda box: (asked.append(box), (2025, [tile]))[1])
    monkeypatch.setattr(bases, "draw_ground", lambda *a: "")

    def go(good, bad=(), centre=CENTRE, radius=4):
        examples = tmp_path / "examples.json"
        examples.write_text(json.dumps({k: [p if isinstance(p, dict) else {"lon": p[0], "lat": p[1]} for p in v]
                                        for k, v in (("good", good), ("bad", bad))}))
        monkeypatch.setattr(sys, "argv", ["similar", f"--centre={centre[0]},{centre[1]}", "--radius", str(radius), "--examples",
                                          str(examples), "--output", str(tmp_path / "out")])
        similar.main()
        return json.loads((tmp_path / "out" / "similar.json").read_text(encoding="utf-8"))

    go.asked = asked
    return go


def test_finds_the_other_mines(run):
    found = run([at(410, 415)])
    sure = [p for p in found["places"] if p["group"] == similar.VERY]
    assert [p["example"] for p in sure] == [True, False, False, False] and [p["name"] for p in sure] == ["Nơi mẫu", "Nơi 1", "Nơi 2", "Nơi 3"]
    expected = [at(210, 615), at(660, 215), at(430, 165)]
    for p in sure[1:]:
        assert min(bases.distance_km((p["lon"], p["lat"]), e) for e in expected) < 0.1 and 4 < p["hectares"] < 8
        assert "POLYGON" in p["outline"]
    assert found["year"] == 2025 and found["more"] == 0 and len(found["good"][0]["numbers"]) == 64


def test_the_numbers_are_read_once_and_bad_ones_go(run):
    town = at(200, 180)
    first = run([town])
    assert sum(p["group"] != similar.SOMEWHAT for p in first["places"]) >= 2 and len(run.asked) == 1
    second = run([town], [at(650, 560)])  # the other town is like the first: no way to tell them apart, so it stays out or in as a whole
    assert len(run.asked) == 1 and len(second["bad"]) == 1
    mine = run([at(410, 415)], [town])
    assert len(run.asked) == 1 and sum(p["group"] == similar.VERY for p in mine["places"]) == 4
    assert not [p for p in mine["places"] if bases.distance_km((p["lon"], p["lat"]), town) < 0.5]


def test_an_example_of_another_area(run):
    first = run([at(410, 415)])
    there = at(210, 615)
    found = run(first["good"], centre=there, radius=1)
    assert len(run.asked) == 2  # only the new area: the example has its numbers
    assert [p["example"] for p in found["places"] if p["group"] == similar.VERY] == [False]
    run([at(410, 415)], centre=there, radius=1)
    assert len(run.asked) == 3  # the click itself lies outside


def test_nothing_there(run, capsys):
    with pytest.raises(SystemExit):
        run([at(400, 790)])
    assert "không có nơi vừa bấm" in capsys.readouterr().out


def test_grid_and_circle():
    grid = similar.Grid(CENTRE, 10, similar.cell_of(10))
    assert (grid.cell, grid.size, grid.epsg) == (20, 1000, 32648) and [similar.cell_of(r) for r in (5, 6, 12, 13, 25)] == [10, 20, 20, 40, 40]
    assert max(abs(v - 500) for v in grid.cell_at(*CENTRE)) <= 1
    assert similar.inside(grid, 10).mean() == pytest.approx(np.pi / 4, abs=0.01)


# --------------------------------------------------------------------- dialog
def place(number, group, example=False):
    lon, lat = CENTRE[0] + 0.01 * number, CENTRE[1]
    d = 0.004
    ring = f"{lon - d} {lat - d},{lon + d} {lat - d},{lon + d} {lat + d},{lon - d} {lat + d},{lon - d} {lat - d}"
    return {"group": group, "kind": "", "example": example, "score": 0.9 - 0.1 * number, "lon": lon, "lat": lat, "distance": number * 1.04,
            "hectares": 13.2, "osm": "", "outline": f"MULTIPOLYGON((({ring})))", "name": "Nơi mẫu" if example else f"Nơi {number}"}


PLACES = [place(0, similar.VERY, True), place(1, similar.VERY), place(2, similar.LIKE), place(3, similar.SOMEWHAT)]


@pytest.fixture
def dialog(window, monkeypatch):
    from vgeoint.app.dialogs.similar import SimilarDialog
    from vgeoint.common.utils import settings

    settings().remove("Similar")
    runs = []
    monkeypatch.setattr(SimilarDialog, "_start", lambda self, args, text: runs.append(args))
    d = SimilarDialog(window, window.map_canvas, window.layer_tree_view)
    d.runs = runs
    d.show()
    yield d
    d.close()
    QgsProject.instance().clear()
    settings().remove("Similar")


def answer(d, places=PLACES, **more):
    path = d._data.name + "/similar.json"
    examples = {k: [{**p, "numbers": [0.1] * 64} for p in v] for k, v in d.examples.items()}
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"centre": d.points[0], "radius": d.radius_spin.value(), "background": "", "places": places, "more": 0, "year": 2025,
                   "cell": 20, **examples, **more}, f)
    d.load(path)


def layers():
    return {lyr.customProperty("vgeoint/similar"): lyr for lyr in QgsProject.instance().mapLayers().values()}


def sent(d):
    args = d.runs[-1]
    with open(args[args.index("--examples") + 1], encoding="utf-8") as f:
        return json.load(f)


def test_a_click_then_better_examples(dialog):
    assert not dialog.good_btn.isEnabled() and not dialog.view_btn.isEnabled()
    dialog._map_clicked(*CENTRE)
    assert dialog.runs[0][:3] == ["--centre=105.8000000,21.0000000", "--radius", "10"] and len(sent(dialog)["good"]) == 1
    answer(dialog)
    assert "1 nơi rất giống, 1 nơi giống</b> trong bán kính 10 km, tổng 26 ha (ảnh vệ tinh năm 2025)" in dialog.message.text()
    rows = [[dialog.table.item(r, c).text() for c in range(5)] for r in range(dialog.table.rowCount())]
    assert rows[:2] == [["Nơi mẫu", "Nơi mẫu", "90/100", "13 ha", "0 m"], ["Nơi 1", "Rất giống", "80/100", "13 ha", "1,0 km"]] and len(rows) == 3
    assert set(layers()) == {"vung", "khu", "noi", "mau"}
    folder = dialog._data.name
    dialog.bad_btn.click()
    assert "tìm nhầm" in dialog.pick_btn.text() and dialog.clicks.active()
    dialog._map_clicked(CENTRE[0] + 0.02, CENTRE[1])
    told = sent(dialog)
    assert len(dialog.runs) == 2 and dialog._data.name == folder and [len(told[k]) for k in ("good", "bad")] == [1, 1]
    assert len(told["good"][0]["numbers"]) == 64 and "numbers" not in told["bad"][0] and layers()["mau"].featureCount() == 2
    answer(dialog)
    dialog._map_clicked(CENTRE[0] + 0.05, CENTRE[1])  # without a button: another example, from the beginning
    told = sent(dialog)
    assert len(told["good"]) == 1 and not told["bad"] and dialog._data.name != folder


def test_the_same_examples_elsewhere(dialog, window):
    from qgis.core import QgsCoordinateReferenceSystem, QgsRectangle

    dialog._map_clicked(*CENTRE)
    answer(dialog)
    window.map_canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
    window.map_canvas.setExtent(QgsRectangle(107.0, 20.9, 107.2, 21.0))
    dialog.view_btn.click()
    assert len(dialog.runs) == 2 and dialog.runs[1][0].startswith("--centre=107.1") and sent(dialog)["good"][0]["numbers"]
    assert 3 <= int(dialog.runs[1][2]) <= 25 and not dialog._again.isActive()
    answer(dialog, [])
    assert "Không có nơi nào giống" in dialog.message.text() and not dialog.report_btn.isEnabled()


def test_report_and_files(dialog, tmp_path):
    from qgis.core import QgsVectorLayer

    from vgeoint.app import report_sections

    dialog._map_clicked(*CENTRE)
    answer(dialog)
    dialog.checks[similar.SOMEWHAT].setChecked(True)
    [part] = report_sections.on_map()
    [t] = part.tables
    assert part.figures[0]["layers"][0] == layers()["mau"].id() and dialog.checks[similar.VERY].text() == "Rất giống (1)"
    assert sum(t["widths"]) == 100 and all(len(t["headers"]) == len(t["widths"]) == len(t["aligns"]) == len(r) for r in t["rows"])
    assert "AlphaEarth" in part.source and not report_sections.draw(part, []).images[0][1].isNull()
    dialog.report_btn.click()
    assert dialog.report_dialog.template_combo.currentData() == "similar"
    dialog.report_dialog.close()
    assert dialog.save(str(tmp_path / "a.kml")) and QgsVectorLayer(str(tmp_path / "a.kml"), "x", "ogr").featureCount() == 4


def test_no_network_is_told_soon(monkeypatch):
    def refused(*a, **k):
        raise OSError("refused")

    monkeypatch.setattr(similar.urllib.request, "urlopen", refused)
    monkeypatch.setattr(similar.time, "sleep", lambda s: None)
    with pytest.raises(OSError, match="Không kết nối được Internet"):
        similar.files_of((105, 20, 105.1, 20.1))
