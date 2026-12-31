"""Dò thay đổi giữa hai năm: made-up numbers of the ground (no network), and the dialog with a stand-in for the script."""

import json
import sys

import numpy as np
import pytest
from qgis.core import QgsProject

from vgeoint.ai.scripts import bases, similar
from vgeoint.ai.scripts import ground_change as change

CENTRE = (105.8, 21.0)


def test_kinds():
    assert change.group_of(change.CROPS, change.BUILT) == change.group_of(change.TREES, change.BARE) == change.BUILDING
    assert change.group_of(change.TREES, change.CROPS) == change.CLEARED and change.group_of(change.CROPS, change.TREES) == change.OTHER
    assert change.group_of(change.WATER, change.BARE) == change.group_of(change.CROPS, change.WATER) == change.WATERS
    assert change.group_of(change.BUILT, change.BUILT) == change.BUILDING and change.group_of(change.BARE, change.BARE) == change.OTHER


def test_the_reader_that_is_shipped():
    weights = change.reader()
    assert weights.shape == (similar.BANDS + 1, len(change.NAMES)) and np.isfinite(weights).all() and weights.std() > 0.1


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Fields with a wood and a lake; in 2025 a site on the fields, part of the wood gone, part of the lake filled."""
    dice = np.random.default_rng(2)
    kinds = dice.normal(size=(6, 64))
    kinds /= np.linalg.norm(kinds, axis=1, keepdims=True)
    monkeypatch.setattr(change, "reader", lambda: np.r_[20 * kinds.T, np.zeros((1, 6))].astype(np.float32))
    before = np.full((600, 600), change.CROPS)
    before[100:300, 100:300] = change.TREES
    before[350:450, 350:500] = change.WATER
    after = before.copy()
    after[200:240, 400:430] = change.BUILT  # 12 ha
    after[100:130, 100:200] = change.CROPS  # 30 ha
    after[350:370, 350:400] = change.BARE  # 10 ha
    after[500:504, 200:204] = change.BUILT  # 0.16 ha: too small
    after[290:310, 590:600] = change.BUILT  # hardly in the circle
    read = []

    def numbers(paths, grid, done=None):
        read.append(paths[0])
        values = kinds[after if paths[0] == "2025" else before] + dice.normal(scale=0.02, size=(600, 600, 64))
        values /= np.linalg.norm(values, axis=2, keepdims=True)
        stored = np.clip(np.round(np.sqrt(np.abs(values)) * 127.5) * np.sign(values), -127, 127).astype(np.int8).transpose(2, 0, 1)
        stored[:, :, :30] = similar.NONE
        return stored

    monkeypatch.setattr(similar, "configure", lambda: None)
    monkeypatch.setattr(similar, "files_by_year", lambda box: {y: ([str(y)], 1.0) for y in range(2017, 2026)})
    monkeypatch.setattr(similar, "read_numbers", numbers)
    monkeypatch.setattr(bases, "draw_ground", lambda *a: "")

    def go(years, centre=CENTRE):
        monkeypatch.setattr(sys, "argv", ["change", f"--centre={centre[0]},{centre[1]}", "--radius", "3", "--years", years, "--output",
                                          str(tmp_path / "out")])
        change.main()
        return json.loads((tmp_path / "out" / "changes.json").read_text(encoding="utf-8"))

    go.read = read
    return go


def test_finds_what_changed(run):
    found = run("2025,2022")  # in any order
    assert found["years"] == [2022, 2025] and found["cell"] == 10 and found["threshold"] == change.LIMITS[0]
    seen = [(p["group"], p["before"], p["after"]) for p in found["places"]]
    assert seen[:3] == [(change.CLEARED, change.TREES, change.CROPS), (change.BUILDING, change.CROPS, change.BUILT),
                        (change.WATERS, change.WATER, change.BARE)] and len(seen) <= 4
    assert [p["hectares"] for p in found["places"][:3]] == pytest.approx([30, 12, 10], rel=0.15)
    site = similar.Grid(CENTRE, 3, 10).lonlat(415, 220)
    assert bases.distance_km((found["places"][1]["lon"], found["places"][1]["lat"]), site) < 0.15
    assert all("POLYGON" in p["outline"] for p in found["places"])


def test_only_the_year_that_is_new_is_read(run):
    assert run("2020,2022")["places"] == [] and run.read == ["2020", "2022"]
    assert run("2022,2025")["places"] and run.read == ["2020", "2022", "2025"]
    run("2022,2025", (105.81, 21.0))
    assert run.read[3:] == ["2022", "2025"]


@pytest.mark.parametrize("years, words", [("2022,2022", "hai năm khác nhau"), ("2015,2022", "từ 2017"), ("2022,2026", "chưa có năm 2026")])
def test_years_that_cannot_be(run, capsys, years, words):
    with pytest.raises(SystemExit):
        run(years)
    assert words in capsys.readouterr().out


def test_pictures(run, tmp_path, monkeypatch):
    import cv2

    run("2022,2025")
    asked = []

    def image(year, bbox, grid, months, most, step, metres):
        asked.append((year, grid.width, metres))
        return {"time": f"01/02/{year} 10:00", "reason": ""}, [np.full((grid.height, grid.width), 900.0)] * 3

    monkeypatch.setattr(change.yearly, "image_of", image)

    def pictures(years):
        monkeypatch.setattr(sys, "argv", ["change", "--centre=105.8,21", "--radius", "3", "--years", years, "--pictures", "--output",
                                          str(tmp_path / "out")])
        change.main()
        return json.loads((tmp_path / "out" / "pictures.json").read_text(encoding="utf-8"))

    got = pictures("2022,2025")
    places = json.loads((tmp_path / "out" / "changes.json").read_text(encoding="utf-8"))["places"]
    assert [p["year"] for p in got["pictures"]] == [2022, 2025] and asked[0][1] == pytest.approx(600, abs=20) and asked[0][2] == 10
    assert list(got["previews"]) == [p["name"] for p in places]
    seen = cv2.imdecode(np.fromfile(got["previews"]["Nơi 2"], np.uint8), cv2.IMREAD_COLOR).astype(int)
    assert seen.shape == (change.PREVIEW, 2 * change.PREVIEW + 8, 3)
    yellow = (seen[..., 2] > 200) & (seen[..., 1] > 180) & (seen[..., 0] < 90)
    for side in (yellow[:, :change.PREVIEW], yellow[:, -change.PREVIEW:]):  # the outline, on both, in the middle
        rows, columns = np.nonzero(side)
        assert len(rows) > 300 and abs(rows.mean() - 180) < 15 and abs(columns.mean() - 180) < 15 and rows.min() > 30
    pictures("2020,2022")
    assert [a[0] for a in asked] == [2022, 2025, 2020]  # 2022 was there


def test_the_window_follows_the_ground():
    """Of an image whose left half is white: the place at the border shows the border in its middle, near and far."""
    from osgeo import ogr

    image = np.zeros((400, 400, 3), np.uint8)
    image[:, :200] = 255
    for half in (100, 900):
        w, e, s, n = 2000 - half, 2000 + half, 2000 - half, 2000 + half
        ring = ogr.CreateGeometryFromWkt(f"POLYGON(({w} {s},{e} {s},{e} {n},{w} {n},{w} {s}))")
        shown = change.preview([(image, (0, 10, 0, 4000, 0, -10))] * 2, ["", ""], ring)[:, :change.PREVIEW]
        assert shown[330, 20].min() > 240 and shown[330, 170].min() > 240 and shown[330, 190].max() < 15 and shown[330, 340].max() < 15


# --------------------------------------------------------------------- dialog
def place(number, group, before, after, hectares):
    lon, lat, d = CENTRE[0] + 0.01 * number, CENTRE[1], 0.002
    ring = ",".join(f"{lon + x} {lat + y}" for x, y in ((-d, -d), (d, -d), (d, d), (-d, d), (-d, -d)))
    return {"name": f"Nơi {number}", "group": group, "before": before, "after": after, "score": 0.4, "lon": lon, "lat": lat,
            "distance": number * 1.04, "hectares": hectares, "outline": f"POLYGON(({ring}))"}


PLACES = [place(1, change.BUILDING, change.CROPS, change.BUILT, 40.2), place(2, change.OTHER, change.CROPS, change.CROPS, 20.0),
          place(3, change.CLEARED, change.TREES, change.CROPS, 12.0), place(4, change.WATERS, change.WATER, change.BARE, 3.4)]


@pytest.fixture
def dialog(window, monkeypatch):
    from vgeoint.app.dialogs.ground_change import GroundChangeDialog
    from vgeoint.common.utils import settings

    settings().remove("GroundChange")
    runs = []
    monkeypatch.setattr(GroundChangeDialog, "_start", lambda self, args, text: runs.append(args))
    d = GroundChangeDialog(window, window.map_canvas, window.layer_tree_view)
    d.runs = runs
    d.show()
    yield d
    window.compare_view.stop()
    d.close()
    QgsProject.instance().clear()
    settings().remove("GroundChange")


def answer(d, places=PLACES, **more):
    path = d._data.name + "/changes.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"centre": d.points[0], "radius": d.radius_spin.value(), "years": d.years(), "background": "", "places": places, "more": 0,
                   "cell": 20, "threshold": 0.12, **more}, f)
    d.RESULT = "changes"
    d.load(path)


def layers(kind):
    return [lyr for lyr in QgsProject.instance().mapLayers().values() if lyr.customProperty("vgeoint/ground_change") == kind]


def test_a_click_then_another_year(dialog):
    first, last = dialog.years()
    assert last - first == 2 and dialog.first_combo.itemData(0) == 2017
    dialog._map_clicked(*CENTRE)
    assert dialog.runs[0][:5] == ["--centre=105.8000000,21.0000000", "--radius", "10", "--years", f"{first},{last}"]
    answer(dialog)
    assert f"Từ năm {first} đến {last}: 1 nơi xây dựng, san nền (40 ha)</b>, 1 nơi mất cây (12 ha), 1 nơi đổi mặt nước (3 ha)" in dialog.message.text()
    rows = [[dialog.table.item(r, c).text() for c in range(6) if c != 1] for r in range(dialog.table.rowCount())]
    assert rows[0] == ["Nơi 1", "Xây dựng, san nền", "ruộng, đất trồng → nhà cửa, công trình", "40 ha", "1,0 km"] and len(rows) == 3
    assert len(layers("noi")) == len(layers("khu")) == len(layers("vung")) == 1 and layers("noi")[0].featureCount() == 3
    folder = dialog._data.name
    dialog.first_combo.setCurrentIndex(0)
    assert dialog._again.isActive()
    dialog.compute()
    assert dialog._data.name == folder and dialog.runs[-1][4] == f"2017,{last}" and not layers("noi")
    dialog.radius_spin.setValue(5)
    dialog.compute()
    assert dialog._data.name != folder and dialog.runs[-1][2] == "5"
    many = len(dialog.runs)
    dialog.first_combo.setCurrentIndex(dialog.last_combo.currentIndex())
    dialog.compute()
    assert len(dialog.runs) == many and "hai năm khác nhau" in dialog.message.text()


def test_pictures_in_the_table_and_on_the_map(dialog, window, tmp_path):
    from osgeo import gdal, osr
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtGui import QImage

    dialog._map_clicked(*CENTRE)
    answer(dialog)
    assert dialog.runs[-1][-1] == "--pictures" and len(dialog.runs) == 2 and dialog.RESULT == "pictures"  # by itself, after the table
    dialog.table.selectRow(0)
    assert not dialog.pictures_btn.isEnabled() and "xây dựng" in dialog._step("tải ảnh năm 2023")
    crs = osr.SpatialReference()
    crs.ImportFromEPSG(4326)
    found, previews = [], {}
    for year in dialog.years():
        path = str(tmp_path / f"{year}.tif")
        ds = gdal.GetDriverByName("GTiff").Create(path, 40, 40, 3)
        ds.SetGeoTransform((105.8, 0.0005, 0, 21.01, 0, -0.0005))
        ds.SetProjection(crs.ExportToWkt())
        ds = None
        found.append({"year": year, "time": f"03/02/{year} 10:20", "picture": path})
    for p in PLACES:
        previews[p["name"]] = str(tmp_path / f"{p['name']}.jpg")
        image = QImage(728, 360, QImage.Format.Format_RGB32)
        image.fill(0x336699)
        image.save(previews[p["name"]])
    (tmp_path / "pictures.json").write_text(json.dumps({"pictures": found, "previews": previews}), encoding="utf-8")
    dialog.load(str(tmp_path / "pictures.json"))
    item = dialog.table.item(0, 1)
    assert item.data(Qt.ItemDataRole.DecorationRole).height() == dialog.THUMB and "<img src" in item.toolTip() and not item.text()
    assert "1 nơi xây dựng" in dialog.message.text()
    dialog.checks[change.OTHER].setChecked(True)
    assert all(dialog.table.item(r, 1).data(Qt.ItemDataRole.DecorationRole) is not None for r in range(4))
    dialog.table.selectRow(0)
    dialog.pictures_btn.click()
    view = window.compare_view
    assert view.active and [lyr.name() for lyr in view.pair()] == [f"Ảnh {p['time']}" for p in found]
    view.stop()
    dialog.compute()
    assert not dialog.previews and dialog.RESULT == "changes"
    assert not [lyr for lyr in QgsProject.instance().mapLayers().values() if lyr.customProperty("vgeoint/change_picture")]


def test_images_that_cannot_be_had(dialog):
    dialog._map_clicked(*CENTRE)
    answer(dialog)
    dialog._runner, dialog._errors = None, ["Không có ảnh năm 2023 dùng được ở đây (nhiều mây)"]
    dialog._on_finished(None, 1, False)
    assert "1 nơi xây dựng" in dialog.message.text() and "nhiều mây" in dialog.message.text()
    assert dialog.table.item(0, 1).text() == "chưa có ảnh" and dialog.report_btn.isEnabled()


def test_nothing_and_report(dialog, tmp_path):
    from qgis.core import QgsVectorLayer

    from vgeoint.app import report_sections

    dialog._map_clicked(*CENTRE)
    answer(dialog, [])
    assert "Không thấy nơi nào" in dialog.message.text() and not dialog.report_btn.isEnabled()
    dialog.compute()
    answer(dialog)
    dialog.checks[change.OTHER].setChecked(True)
    [part] = report_sections.on_map()
    [t] = part.tables
    assert sum(t["widths"]) == 100 and all(len(t["headers"]) == len(t["widths"]) == len(t["aligns"]) == len(r) for r in t["rows"])
    assert "AlphaEarth" in part.source and not report_sections.draw(part, []).images[0][1].isNull()
    dialog.report_btn.click()
    assert dialog.report_dialog.template_combo.currentData() == "ground_change"
    dialog.report_dialog.close()
    assert dialog.became({"before": change.BUILT, "after": change.BUILT}) == "công trình, đã xây lại hoặc sửa"
    assert dialog.save(str(tmp_path / "a.kml")) and QgsVectorLayer(str(tmp_path / "a.kml"), "x", "ogr").featureCount() == 4
