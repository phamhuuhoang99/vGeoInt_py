"""Giám sát biển: detectors on synthetic images, comparison of the passes, dialog, link with Lập báo cáo tin."""

import json
import sys
import textwrap

import cv2
import numpy as np
import pytest


def _ship(shape, x, y, length, width, angle):
    """Mask of a ship: centre and size in pixels."""
    mask = np.zeros(shape, np.uint8)
    cv2.fillPoly(mask, [cv2.boxPoints(((x, y), (length, width), angle)).round().astype(np.int32)], 1)
    return mask > 0


@pytest.fixture
def rng():
    return np.random.default_rng(5)


# ------------------------------------------------------------------- detectors
def test_radar_detector(rng):
    from vgeoint.ai.scripts import sea_detect as sd

    shape = (400, 400)
    vv = (0.02 * rng.gamma(4, 1 / 4, shape)).astype(np.float32)  # speckle
    vh = (0.004 * rng.gamma(4, 1 / 4, shape)).astype(np.float32)
    vv[:, 200:] *= 4  # rougher water on one side: the threshold is local
    vh[:, 200:] *= 4
    for x, y, angle in ((80, 100, 20), (300, 250, 100)):
        hull = _ship(shape, x, y, 20, 3, angle)
        vv[hull] = 8
        vh[hull] = 1
    sea = np.ones(shape, bool)
    sea[350:] = False
    vv[370:380, 100:110] = 50  # on land
    ships = [s for s in sd.detect_sar(vv, vh, sea) if sd.is_ship_sar(s)]
    assert len(ships) == 2
    ships.sort(key=lambda s: s["x"])
    assert ships[0]["x"] == pytest.approx(80, abs=2) and ships[0]["y"] == pytest.approx(100, abs=2)
    assert ships[1]["x"] == pytest.approx(300, abs=2) and ships[1]["y"] == pytest.approx(250, abs=2)
    assert all(150 < s["length_m"] < 260 for s in ships)


def test_strong_echo_with_a_cross_is_still_a_ship():
    """The sidelobes of a large ship seen broadside reach over 500 m: the ship was dropped as too large."""
    from vgeoint.ai.scripts import sea_detect as sd

    vv = np.full((300, 300), 0.02, np.float32)
    vv[149:152, 60:240] = 3  # cross, 1.8 km and 1.2 km
    vv[90:210, 149:152] = 3
    vv[_ship(vv.shape, 150, 150, 24, 4, 60)] = 60
    vv[_ship(vv.shape, 150, 200, 16, 3, 0)] = 30  # a second ship on an arm of the cross
    ships = [s for s in sd.detect_sar(vv, vv, np.ones(vv.shape, bool)) if sd.is_ship_sar(s)]
    assert sorted((round(s["x"] / 5), round(s["y"] / 5)) for s in ships) == [(30, 30), (30, 40)]
    assert 180 < max(s["length_m"] for s in ships) < 280


def test_rafts_are_told_from_ships_at_anchor(rng):
    from vgeoint.ai.scripts import sea_detect as sd

    shape = (500, 1000)
    vv, vh = (0.02 * rng.gamma(4, 1 / 4, shape).astype(np.float32) for _ in range(2))
    for y in range(100, 400, 14):  # rafts: 50 per km2
        for x in range(100, 400, 14):
            vv[y:y + 2, x:x + 2] = vh[y:y + 2, x:x + 2] = 0.3
    for x in range(650, 851, 40):  # 24 ships of 100 m at anchor on 1 km2
        for y in range(180, 301, 40):
            hull = _ship(shape, x, y, 12, 3, 30)
            vv[hull] = vh[hull] = 3
    hull = _ship(shape, 250, 250, 20, 3, 0)  # an object between the rafts
    vv[hull] = vh[hull] = 3
    sea = np.ones(shape, bool)
    found = sd.detect_sar(vv, vh, sea)
    rafts = sd.raft_area(vv, vh, sea, found)
    long = [d for d in found if sd.is_ship_sar(d) and d["length_m"] >= 60]
    assert sum(not rafts[int(d["y"]), int(d["x"])] for d in long) == 24
    assert rafts[250, 250] and rafts[120:380, 120:380].mean() > 0.95 and not rafts[:, 550:].any()


def test_optical_detector_ignores_round_clouds(rng):
    from vgeoint.ai.scripts import sea_detect as sd

    shape = (300, 300)
    b04, b08 = (rng.normal(m, 12, shape).astype(np.float32) for m in (400, 200))
    ship = _ship(shape, 80, 90, 22, 3, 30)
    b04[ship], b08[ship] = 3000, 2800
    yy, xx = np.mgrid[:300, :300]
    cloud = 2500 * np.exp(-((xx - 200) ** 2 + (yy - 200) ** 2) / 60)
    b04, b08 = b04 + cloud, b08 + cloud
    found = sd.optical_candidates(b04.astype(np.float32), b08.astype(np.float32), np.ones(shape, bool))
    assert len(found) == 2  # both are bright objects
    ships = [s for s in found if sd.is_ship_optical(s)]
    assert len(ships) == 1 and ships[0]["x"] == pytest.approx(80, abs=2)


def test_clear_water():
    """A ship classed as cloud stays visible; a large cloud and sun glint are hidden."""
    from vgeoint.ai.scripts import sea_monitor as sm

    scl, b08 = np.full((600, 600), 6, np.uint8), np.full((600, 600), 150, np.float32)
    inside = np.ones((600, 600), bool)
    scl[100:110, 100:130] = 9  # ship with its halo
    b08[103:107, 103:127] = 5000
    scl[300:400, 50:150] = 9
    b08[:, 450:] = 900
    clear, bright = sm.clear_water(scl, b08, inside)
    assert clear[105, 115] and not clear[350, 100] and not clear[300, 550] and clear[250, 250]
    assert bright


def test_optical_day_with_glitter_is_not_used(monkeypatch):
    from types import SimpleNamespace

    from vgeoint.ai.scripts import sea_monitor as sm

    grid = SimpleNamespace(height=500, width=500)
    sea = np.ones((500, 500), bool)

    def read_many(items, requests, grid, offsets=None):
        return [np.full((500, 500), 6 if name == "SCL" else 200, np.float32) for name, *_ in requests]

    monkeypatch.setattr(sm, "read_many", read_many)
    ship = {"box_m": 250, "length_m": 222, "width_m": 50, "contrast": 60, "fill": 0.75, "sharp": 0.4,
            "pixels": 60}
    monkeypatch.setattr(sm.sea_detect, "optical_candidates", lambda *a: [ship] * 3)
    ships, picture, cover, visible, reason = sm.analyse("s2", [{"properties": {}}], grid, sea)
    assert (len(ships), len(picture), cover, visible, reason) == (3, 3, 1, 1, "")
    monkeypatch.setattr(sm.sea_detect, "optical_candidates", lambda *a: [ship] * 60)  # on 25 km2
    ships, picture, *_, reason = sm.analyse("s2", [{"properties": {}}], grid, sea)
    assert ships == [] and len(picture) == 3 and "lóa nắng" in reason
    # As many objects, but small and on smooth water: the boats of a port
    monkeypatch.setattr(sm.sea_detect, "optical_candidates", lambda *a: [ship] * 20 + [{**ship, "pixels": 10}] * 40)
    ships, *_, reason = sm.analyse("s2", [{"properties": {}}], grid, sea)
    assert len(ships) == 60 and reason == ""
    monkeypatch.setattr(sm.sea_detect, "water_noise", lambda *a: 20)  # small glitter
    assert "lóa nắng" in sm.analyse("s2", [{"properties": {}}], grid, sea)[-1]


def test_jetty_bridge_and_ship_alongside():
    from vgeoint.ai.scripts import sea_detect as sd

    land = np.zeros((200, 200), bool)
    land[:, :50] = True
    jetty, ship = _object(62, 100), _object(100, 100)  # 150 m, pointing to the bank / far from it
    alongside = {"corners": np.float32([(54, 90), (58, 90), (58, 115), (54, 115)])}
    assert sd.is_jetty(jetty, land) and not sd.is_jetty(ship, land) and not sd.is_jetty(alongside, land)
    land[:, 74:] = True  # a piece of bridge between two banks
    assert sd.is_jetty(jetty, land)


def test_strip_of_green_bank_is_not_a_ship():
    from vgeoint.ai.scripts import sea_detect as sd

    b04 = np.random.default_rng(2).normal(300, 10, (200, 200)).astype(np.float32)
    b08 = b04.copy()
    hull = _ship(b04.shape, 60, 100, 20, 3, 30)
    plants = _ship(b04.shape, 140, 100, 20, 3, 30)
    b04[hull], b08[hull] = 2500, 2300
    b04[plants], b08[plants] = 500, 3000
    ships = [s for s in sd.optical_candidates(b04, b08, np.ones(b04.shape, bool)) if sd.is_ship_optical(s)]
    assert [round(s["x"] / 10) for s in ships] == [6]


def _object(x, y, length_m=150, contrast=100, **more):
    half = length_m / 20
    return {"x": x, "y": y, "length_m": length_m, "box_m": length_m, "width_m": 40, "contrast": contrast, "raft": 0,
            "corners": np.float32([(x - half, y - 2), (x + half, y - 2), (x + half, y + 2), (x - half, y + 2)]), **more}


def test_joining_the_model_and_cfar():
    from vgeoint.ai.scripts import sea_detect as sd

    ratio = np.ones((300, 600), np.float16)
    ratio[198:202, 392:408] = 9  # a ship under the contrast of CFAR
    ratio[98:102, 92:108] = 100
    found = [_object(100, 100), _object(200, 100, contrast=12), _object(300, 100, raft=1), _object(400, 100, raft=1),
             _object(500, 100, contrast=25), _object(500, 200, contrast=60), _object(100, 200, length_m=600)]
    detections = [[101, 101, 0.9], [200, 103, 0.8], [300, 100, 0.7], [401, 201, 0.6], [500, 250, 0.9], [100, 102, 0.55],
                  [95, 108, 0.6]]
    ships = {(round(s["x"]), round(s["y"])): s for s in sd.fuse_sar(found, detections, ratio)}
    assert sorted(ships) == [(100, 100), (200, 100), (300, 100), (400, 100), (400, 200), (500, 100), (500, 200)]
    assert [ships[k]["method"] for k in ((100, 100), (200, 100), (400, 200), (500, 200))] == ["both", "both", "ai", "cfar"]
    assert ships[300, 100]["raft"] == 0 and ships[400, 100]["raft"] == 1  # the model saw a ship at the first
    assert ships[500, 100]["doubt"] == 1 and ships[500, 200]["doubt"] == 0  # faint / clear, not seen by the model
    assert ships[400, 200]["length_m"] == pytest.approx(160 - sd.LENGTH_BIAS, abs=15)  # measured on the image


def test_model_input_scale():
    from vgeoint.ai.scripts import sea_detect as sd

    vv, vh = np.float32([[0, 0.04, 9]]), np.float32([[0, 0.0004, 9]])
    image = sd.model_input(vv, vh)
    assert image.dtype == np.uint8 and image.tolist() == [[[0, 14, 255]], [[0, 107, 255]]]  # VH first


def test_tiles_give_each_ship_once():
    from vgeoint.ai.scripts import sea_ai

    ships = [(30, 20), (1520, 700), (1590, 1590), (2900, 1650), (2000, 100)]
    image = np.zeros((2, 1700, 3000), np.uint8)
    for x, y in ships:
        image[:, y, x] = 200
    image[:, 900:, :1000] = 1

    def detect(tile):
        assert tile.shape[1] % 32 == tile.shape[2] % 32 == 0 and max(tile.shape[1:]) <= sea_ai.TILE
        rows, columns = np.nonzero(tile[0] == 200)
        return np.column_stack([columns - 5, rows - 5, columns + 5, rows + 5]), np.full(len(rows), 0.9)

    sea = np.ones((1700, 3000), bool)
    sea[:150, 1900:2100] = False  # the last one is on land
    found = sea_ai.search(detect, [image], sea)
    assert sorted((round(x), round(y)) for x, y, _ in found) == sorted(ships[:4])


FAKE_MODEL = """
import json, sys
print("a message of a library")
print(json.dumps({"ready": True}), flush=True)
for n, line in enumerate(sys.stdin):
    r = json.loads(line)
    if n == 0:
        print(json.dumps({"ships": [[100, 150, 0.9]], "seen": len(r["images"])}), flush=True)
    elif sys.argv[2] == "stops":
        sys.exit(1)
    else:
        print(json.dumps({"error": "no memory"}), flush=True)
"""


@pytest.mark.parametrize("model", ["answers", "stops", "cannot start"])
def test_model_failure_keeps_the_other_results(tmp_path, monkeypatch, capsys, model):
    import subprocess

    from vgeoint.ai.scripts import sea_monitor as sm

    fake = tmp_path / "fake.py"
    fake.write_text(FAKE_MODEL)

    def start(self):
        if model == "cannot start":
            raise OSError("no such file")
        return subprocess.Popen([sys.executable, str(fake), "--model", model], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, encoding="utf-8")

    monkeypatch.setattr(sm.ModelSearch, "start", start)
    search = sm.ModelSearch(str(tmp_path), "", model, None)
    vv = np.full((300, 300), 0.02, np.float32)
    for index, orbit in ((1, 18), (2, 91), (3, 18)):
        item = {"properties": {"sat:relative_orbit": orbit, "sat:orbit_state": "ascending"}}
        search.keeper(index, [item])(vv, vv, np.ones(vv.shape, bool), [_object(100, 150)])
    assert [q.index for q in search.others(search.passes[0])] == [3]  # same orbit only
    out = search.run(lambda n, index: None)
    assert list(out) == ([] if model == "cannot start" else [1])
    if out:
        assert out[1][0]["method"] == "both"
    assert "[WARN]" in capsys.readouterr().out


def test_detectors_on_empty_input():
    from vgeoint.ai.scripts import sea_detect as sd

    zero, none = np.zeros((50, 50), np.float32), np.zeros((50, 50), bool)
    assert sd.detect_sar(zero, zero, none) == [] and sd.optical_candidates(zero, zero, none) == []


# ------------------------------------------------------------------ comparison
def _pass(sensor, positions, reason=""):
    return {"sensor": sensor, "reason": reason, "ships": [{"easting": float(x), "northing": float(y)} for x, y in positions]}


def test_compare_passes_of_the_same_sensor():
    from vgeoint.ai.scripts import sea_monitor as sm

    passes = [_pass("s1", [(0, 0), (5000, 0)]), _pass("s2", [(0, 0)]), _pass("s1", [], "nhiều mây"),
              _pass("s1", [(200, 100), (9000, 0), (12000, 0)])]
    sm.mark_fixed(passes)
    sm.compare(passes)
    assert [p["new"] for p in passes] == [None, None, None, 2]  # not compared with s2 nor with the unusable pass
    assert (passes[3]["stayed"], passes[3]["gone"]) == (1, 1)


def test_match_uses_each_ship_once():
    from vgeoint.ai.scripts import sea_monitor as sm

    before = _pass("s1", [(0, 0)])["ships"]
    after = _pass("s1", [(300, 0), (100, 0)])["ships"]
    assert sm.match(before, after) == [(0, 1)]
    assert sm.match([], after) == []


def test_fixed_structures():
    """Same place to 40 m in every pass: a platform; a ship at anchor swings around."""
    from vgeoint.ai.scripts import sea_monitor as sm

    passes = [_pass("s1", [(0, 0), (5000 + 150 * i, 0)]) for i in range(4)]
    sm.mark_fixed(passes)
    assert [[s["fixed"] for s in p["ships"]] for p in passes] == [[1, 0]] * 4
    passes[1]["ships"][1]["raft"] = 1
    sm.mark_fixed(passes)
    sm.compare(passes)
    assert passes[1]["ships"][1]["fixed"] == sm.RAFT and passes[1]["gone"] == 1  # not counted as a ship
    two = [_pass("s1", [(0, 0)]) for _ in range(2)]  # too few passes to tell
    sm.mark_fixed(two)
    assert [p["ships"][0]["fixed"] for p in two] == [0, 0]


def test_moored_ships_are_counted():
    """In one place in every pass: a ship when the model or an optical image says so."""
    from vgeoint.ai.scripts import sea_monitor as sm

    def run(methods, optical=None):
        passes = [_pass("s1", [(0, 0)]) for _ in methods]
        for p, method in zip(passes, methods):
            p["ships"][0]["method"] = method
        if optical is not None:
            passes.append(_pass("s2", [(20, 0)]))
            passes[-1]["ships"][0]["beside_quay"] = optical
        sm.mark_fixed(passes)
        return {s["fixed"] for p in passes for s in p["ships"]}

    assert run(["both", "both", "cfar", "ai"]) == {0}
    assert run(["cfar", "cfar", "both", "cfar"]) == {1} and run([None] * 4) == {1}
    assert run(["cfar"] * 3, optical=False) == {0} and run(["cfar"] * 3, optical=True) == {1}

    # A bridge taken for a raft in some passes is still in one place
    passes = [_pass("s1", [(0, 0)]) for _ in range(4)]
    for p, raft in zip(passes, (False, False, True, True)):
        p["ships"][0].update(method="cfar", raft=raft)
    sm.mark_fixed(passes)
    assert passes[0]["ships"][0]["fixed"] == 1


def test_objects_against_a_quay():
    """Only what CFAR alone sees beside built-up land is left out; not beside a bank without buildings."""
    from vgeoint.ai.scripts import sea_monitor as sm

    cover = np.full((200, 400), 80, np.float32)
    cover[100:, :200] = 50  # port
    cover[100:, 200:] = 95  # mangrove
    assert sm.sea_mask(cover, 30)[96, 100] and not sm.sea_mask(cover, 30)[97, 100]
    assert sm.sea_mask(cover, 0)[99, 100]
    quays = sm._within(cover == 50, sm.QUAY_ZONE)
    assert [sm.on_quay(_object(x, y), quays) for x, y in ((100, 96), (100, 85), (300, 96), (-50, 5))] == [True, False, False, False]
    ships = [{**s, "quay": quay} for s, quay in zip(_pass("s1", [(0, 0), (900, 0)])["ships"], (True, False))]
    passes = [{"sensor": "s1", "reason": "", "ships": ships}]
    sm.mark_fixed(passes)
    assert [s["fixed"] for s in ships] == [sm.QUAY, 0]


def test_thin_keeps_first_and_last():
    from vgeoint.ai.scripts import sea_monitor as sm

    assert sm.thin(list(range(20)), 5)[0] == 0 and sm.thin(list(range(20)), 5)[-1] == 19
    assert len(sm.thin(list(range(20)), 5)) == 5 and sm.thin([1, 2], 5) == [1, 2]


def test_run_parallel_order_and_error():
    from vgeoint.ai.scripts import sea_monitor as sm

    assert sm.run_parallel([lambda i=i: i * i for i in range(30)]) == [i * i for i in range(30)]

    def bad():
        raise RuntimeError("mất kết nối")

    with pytest.raises(RuntimeError, match="mất kết nối"):
        sm.run_parallel([bad, *[lambda: 1] * 20])


def test_whole_run_offline(tmp_path, monkeypatch, rng):
    """run() with the network replaced by local images: files, fields and counts."""
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from osgeo import gdal, ogr

    from vgeoint.ai.scripts import sea_monitor as sm

    days = [datetime(2026, 4, d, 22, 5, tzinfo=timezone.utc) for d in (5, 17)]
    monkeypatch.setattr(sm, "find_passes", lambda sensor, *a, **k: [(d, [i]) for i, d in enumerate(days)])
    monkeypatch.setattr(sm, "land_cover", lambda bbox, grid: np.full((grid.height, grid.width), 80, np.float32))

    def read_many(items, requests, grid, offsets=None):
        shape = (grid.height, grid.width)
        vv, vh = (0.02 * rng.gamma(4, 1 / 4, shape).astype(np.float32) for _ in range(2))
        for x in [100] if items[0] == 0 else [110, 300]:
            hull = _ship(shape, x, 150, 22, 3, 0)
            vv[hull] = vh[hull] = 5
        return [vv, vh]

    monkeypatch.setattr(sm, "read_many", read_many)
    gdal.UseExceptions()
    sm.run(SimpleNamespace(region="107.02,10.23,107.06,10.26", start="2026-04-01", end="2026-04-20", sensors="s1",
                           max_passes=8, coast=200, min_length=60, output=str(tmp_path / "out")))
    summary = json.loads((tmp_path / "out" / "summary.json").read_text(encoding="utf-8"))
    first, second = summary["passes"]
    assert first["time"] == "06/04/2026 05:05"  # 22:05 UTC is the next morning in Viet Nam
    assert (first["ships"], second["ships"]) == (1, 2)
    assert (second["new"], second["gone"], second["stayed"]) == (1, 0, 1)
    layer = ogr.Open(summary["ships"])
    assert layer.GetLayer().GetFeatureCount() == 3
    assert gdal.Open(second["picture"]).RasterCount == 1


# ---------------------------------------------------------------------- dialog
FAKE = """
import argparse, json, os, sys, time
from osgeo import gdal, ogr, osr
import numpy as np
from vgeoint.ai.scripts._events import progress, result
gdal.UseExceptions()
p = argparse.ArgumentParser()
for k in ("--region", "--start", "--end", "--sensors", "--max_passes", "--coast", "--min_length", "--output",
          "--ai_model", "--ai_python", "--area"):
    p.add_argument(k)
a = p.parse_args()
json.dump(sys.argv[1:], open(os.environ["SEA_ARGS"], "w"))
mode = os.environ.get("SEA_MODE")
if mode == "error":
    print("[10:00:00] [ERROR] Không có ảnh nào trong khu vực và thời gian đã chọn"); sys.exit(1)
if mode == "slow":
    progress(10, "Sentinel-1"); time.sleep(60)
srs = osr.SpatialReference(); srs.ImportFromEPSG(32648)
tif = os.path.join(a.output, "20260406_0505_Sentinel-1.tif")
d = gdal.GetDriverByName("GTiff").Create(tif, 300, 200, 1)
d.SetGeoTransform((720000, 10, 0, 1132000, 0, -10)); d.SetProjection(srs.ExportToWkt())
d.GetRasterBand(1).WriteArray(np.full((200, 300), 60, np.uint8)); d = None
gpkg = os.path.join(a.output, "ships.gpkg")
ds = ogr.GetDriverByName("GPKG").CreateDataSource(gpkg)
l = ds.CreateLayer("ships", srs, ogr.wkbPolygon)
for n, t in (("luot", ogr.OFTInteger), ("ship_id", ogr.OFTInteger), ("loai", ogr.OFTString), ("length_m", ogr.OFTReal),
             ("co_dinh", ogr.OFTInteger)):
    l.CreateField(ogr.FieldDefn(n, t))
for luot, i, x, fixed in ((1, 1, 720500, 0), (1, 2, 721500, 0), (1, 3, 722000, 1), (2, 1, 720500, 0)):
    f = ogr.Feature(l.GetLayerDefn())
    f.SetGeometry(ogr.CreateGeometryFromWkt(f"POLYGON(({x} 1131000,{x+200} 1131000,{x+200} 1131030,{x} 1131030,{x} 1131000))"))
    for k, v in (("luot", luot), ("ship_id", i), ("loai", "Tàu thuyền"), ("length_m", 200.0), ("co_dinh", fixed)):
        f.SetField(k, v)
    l.CreateFeature(f)
ds = None
base = {"visible": 100, "fixed": 0, "new": None, "gone": None, "stayed": None, "reason": "", "picture": tif}
rows = [{**base, "index": 1, "time": "06/04/2026 05:05", "sensor": "Sentinel-1", "ships": 2, "fixed": 1, "rafts": 4},
        {**base, "index": 2, "time": "07/04/2026 09:35", "sensor": "Sentinel-2", "ships": 0, "visible": 20,
         "reason": "nhiều mây", "picture": ""}]
path = os.path.join(a.output, "summary.json")
json.dump({"min_length_m": 60, "ships": gpkg, "passes": rows}, open(path, "w", encoding="utf-8"), ensure_ascii=False)
result(output=a.output, summary=path)
"""


@pytest.fixture
def boxes(monkeypatch):
    from qgis.PyQt.QtWidgets import QMessageBox

    calls = []
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda parent, title, text, *a, _k=kind: calls.append((_k, text)))
    return calls


@pytest.fixture
def dlg(window, tmp_path, monkeypatch):
    from vgeoint.ai import runner
    from vgeoint.app.dialogs.sea_monitor import SeaMonitorDialog
    from vgeoint.common.utils import settings

    settings().remove("SeaMonitor")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "sea_monitor.py").write_text(textwrap.dedent(FAKE), encoding="utf-8")
    monkeypatch.setattr(runner, "SCRIPTS_DIR", scripts)
    monkeypatch.setenv("VGEOINT_GUI_PYTHON", sys.executable)
    monkeypatch.setenv("SEA_ARGS", str(tmp_path / "args.json"))
    d = SeaMonitorDialog(window, window.map_canvas, window.layer_tree_view)
    d.folder_edit.setText(str(tmp_path / "out"))
    d.args = lambda: json.loads((tmp_path / "args.json").read_text())
    return d


def _run(dlg, qtbot):
    dlg.run_btn.click()
    qtbot.waitUntil(lambda: not dlg._running(), timeout=30000)
    qtbot.wait(20)


def test_dialog_checks_the_form(dlg, boxes):
    from qgis.core import QgsRectangle
    from qgis.PyQt.QtCore import QDate

    from vgeoint.app.dialogs.sea_monitor import WGS84

    dlg.extent_widget.setOutputExtentFromUser(QgsRectangle(105, 9, 107, 10), WGS84)
    assert "quá lớn" in dlg.estimate_label.text()
    dlg.run_btn.click()
    assert "quá lớn" in boxes[-1][1]
    dlg.extent_widget.setOutputExtentFromUser(QgsRectangle(107, 10, 107.2, 10.2), WGS84)
    dlg.s1_check.setChecked(False)
    dlg.s2_check.setChecked(False)
    dlg.run_btn.click()
    assert "loại ảnh" in boxes[-1][1]
    dlg.s1_check.setChecked(True)
    dlg.start_date.setDate(QDate(2026, 5, 1))
    dlg.end_date.setDate(QDate(2026, 4, 1))
    dlg.run_btn.click()
    assert "Ngày bắt đầu" in boxes[-1][1]
    assert dlg._runner is None


def test_dialog_model_choice(dlg, boxes, qtbot, tmp_path, monkeypatch):
    from vgeoint.ai import runner
    from vgeoint.app.dialogs import sea_monitor as module

    model = tmp_path / "models" / "ship_sentinel1_ai2.pth"
    monkeypatch.setattr(runner, "MODELS_DIR", model.parent)
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setenv("VGEOINT_AI_PYTHON", sys.executable)
    dlg._update_ai_check()
    assert not dlg.ai_check.isEnabled() and not dlg.ai_check.isChecked() and "mô hình" in dlg.ai_check.toolTip()
    _run(dlg, qtbot)
    assert "--ai_model" not in dlg.args()
    model.parent.mkdir()
    model.write_bytes(b"x")
    dlg._update_ai_check()
    assert dlg.ai_check.isEnabled() and dlg.ai_check.isChecked()  # used by default
    dlg.s1_check.setChecked(False)
    assert not dlg.ai_check.isEnabled() and not dlg.ai_check.isChecked()
    dlg.s1_check.setChecked(True)
    assert dlg.ai_check.isChecked()
    _run(dlg, qtbot)
    args = dlg.args()
    assert args[args.index("--ai_model") + 1] == str(model) and args[args.index("--ai_python") + 1] == sys.executable
    dlg.ai_check.click()
    dlg._save_settings()
    assert not module.SeaMonitorDialog(dlg.parentWidget()).ai_check.isChecked()  # remembered
    note = module.pass_note({"reason": "", "fixed": 0, "rafts": 1, "doubts": 2, "only_ai": 1, "only_cfar": 0})
    assert note == "Đã loại 1 vật trong vùng nghi lồng bè, 2 vật mờ AI không cho là tàu. Nên xem lại: 1 chỉ AI thấy"


def test_dialog_run_map_and_report(dlg, window, boxes, qtbot):
    from qgis.core import QgsProject

    from vgeoint.app import intel_report as rep

    dlg.area_edit.setText("vùng biển Vũng Tàu")
    _run(dlg, qtbot)
    assert boxes == []
    args = dlg.args()
    assert args[args.index("--min_length") + 1] == "60"
    assert args[args.index("--sensors") + 1] == "s1,s2" and any(a.startswith("--region=106.95") for a in args)
    texts = [[dlg.table.item(r, c).text() for c in range(7)] for r in range(2)]
    assert texts[0] == ["06/04/2026 05:05", "Sentinel-1", "100%", "2", "–", "–", "Đã loại 1 vật thể cố định, 4 vật trong vùng nghi lồng bè"]
    assert texts[1][3] == "–" and "nhiều mây" in texts[1][6]  # not "0 ships" on a cloudy day
    dlg.table.selectRow(1)
    assert not dlg.show_btn.isEnabled() and not dlg.report_btn.isEnabled()
    dlg.table.selectRow(0)
    dlg.show_btn.click()
    dlg.show_btn.click()
    layers = [lyr for lyr in QgsProject.instance().mapLayers().values() if lyr.customProperty("vgeoint/sea_pass")]
    assert len(layers) == 2  # not added twice

    dlg.report_btn.click()
    report_dialog = dlg.report_dialog
    assert [t.note for t in report_dialog.report_targets()] == ["Dài khoảng 200 m"] * 2  # not the fixed object
    assert report_dialog.image_date_edit.text() == "06/04/2026 05:05"
    report, _ = report_dialog.make_report()
    blocks = rep.build_blocks(report)
    text = "\n".join(b.text for b in blocks if isinstance(b, rep.Paragraph))
    assert "ảnh radar Sentinel-1" in text and "vùng biển Vũng Tàu" in text
    assert "3. Diễn biến trong thời gian giám sát" in text and "từ khoảng 60 m" in text and "Bảng 3." in text
    assert [b for b in blocks if isinstance(b, rep.Table)][-1].rows == texts
    report_dialog.timeline_check.setChecked(False)
    assert report_dialog.make_report()[0].timeline == []
    report_dialog.close()


def test_layers_of_a_day_are_one_group(dlg, window, boxes, qtbot):
    from qgis.core import QgsProject

    _run(dlg, qtbot)
    first = dlg.summary["passes"][0]
    dlg.summary["passes"] = [first, {**first, "index": 3, "time": "06/04/2026 10:15", "sensor": "Sentinel-2"},
                             {**first, "index": 4, "time": "08/04/2026 05:05"}]
    dlg.table.setRowCount(3)
    root = QgsProject.instance().layerTreeRoot()

    def groups():
        return {g.name(): g for g in root.findGroups()}

    def visible():
        return sorted(n.name() for n in root.findLayers() if n.isVisible())

    for row in (0, 1):
        dlg.table.selectRow(row)
        dlg.show_btn.click()
    assert list(groups()) == ["06/04/2026 – Giám sát biển"] and len(root.findLayers()) == 4
    assert visible() == ["Sentinel-2 06/04/2026 10:15", "Tàu Sentinel-2 06/04/2026 10:15"]
    dlg.table.selectRow(2)
    dlg.show_btn.click()
    assert list(groups()) == ["08/04/2026 – Giám sát biển", "06/04/2026 – Giám sát biển"] and len(visible()) == 2
    old = groups()["06/04/2026 – Giám sát biển"]
    assert not old.itemVisibilityChecked() and not old.isExpanded()
    old.setItemVisibilityChecked(True)  # one tick gives the day back
    assert len(visible()) == 4
    root.removeChildNode(old)
    qtbot.wait(50)  # its layers leave the project a moment later
    dlg.table.selectRow(0)
    dlg.show_btn.click()
    assert "06/04/2026 – Giám sát biển" in groups() and len(visible()) == 2
    dlg.expand()


def test_dialog_gets_out_of_the_way_of_the_map(dlg, window, boxes, qtbot):
    from qgis.PyQt.QtCore import QPoint, Qt
    from qgis.PyQt.QtTest import QTest

    window.show()
    dlg.show()
    _run(dlg, qtbot)
    second = {**dlg.summary["passes"][0], "index": 3, "time": "08/04/2026 05:05", "ships": 1}
    dlg.summary["passes"].append(second)  # a cloudy day without image lies between the two
    dlg.table.setRowCount(3)

    def click(row, column):
        center = dlg.table.visualRect(dlg.table.model().index(row, column)).center()
        QTest.mouseClick(dlg.table.viewport(), Qt.MouseButton.LeftButton, pos=center)

    click(0, 3)
    click(1, 0)
    assert dlg.isVisible() and dlg.panel is None  # only selects; nothing to see on that day
    click(0, 0)
    panel = dlg.panel
    assert not dlg.isVisible() and panel.isVisible()
    assert "06/04/2026 05:05" in panel.label.text() and "2 tàu" in panel.label.text()
    corner = window.map_canvas.mapToGlobal(QPoint(window.map_canvas.width(), window.map_canvas.height()))
    gap = corner - panel.frameGeometry().bottomRight()
    assert 0 <= gap.x() <= 20 and 0 <= gap.y() <= 20
    # The button that gives the dialog back is on the line of the X, beside it
    assert panel.expand_btn.y() == panel.close_btn.y() and 0 <= panel.close_btn.x() - panel.expand_btn.geometry().right() < 12
    panel.close_btn.click()
    assert dlg.isVisible() and not panel.isVisible()
    dlg.collapse()
    assert not panel.previous_btn.isEnabled()
    panel.next_btn.click()
    assert "08/04/2026" in panel.label.text() and dlg.table.currentRow() == 2 and not panel.next_btn.isEnabled()
    panel.previous_btn.click()
    assert "06/04/2026" in panel.label.text()
    panel.expand_btn.click()
    assert dlg.isVisible() and not panel.isVisible()
    dlg.show_btn.click()
    assert not dlg.isVisible()
    panel.close()  # its X brings the dialog back too
    assert dlg.isVisible() and not panel.isVisible()
    dlg.close()
    assert dlg.panel is None


def test_minimize_button_while_running(dlg, window, boxes, qtbot, monkeypatch):
    from qgis.PyQt.QtCore import Qt

    window.show()
    dlg.show()
    flags = dlg.windowFlags()
    assert flags & Qt.WindowType.WindowMinimizeButtonHint and flags & Qt.WindowType.WindowCloseButtonHint

    def minimize():
        dlg.showMinimized()  # what the button of the title bar does
        qtbot.waitUntil(lambda: dlg.panel is not None and dlg.panel.isVisible())

    minimize()  # before any result
    panel = dlg.panel
    assert not dlg.isVisible() and panel.isVisible() and panel.label.text() == "Sẵn sàng"
    assert not panel.previous_btn.isEnabled() and not panel.next_btn.isEnabled()
    panel.expand_btn.click()
    assert dlg.isVisible() and not dlg.isMinimized()
    assert panel.progress_bar.isHidden()
    dlg.run_btn.click()
    minimize()
    assert panel.progress_bar.isVisible()
    qtbot.waitUntil(lambda: not dlg._running() and dlg.summary is not None, timeout=30000)
    assert panel.progress_bar.isHidden()
    assert "2 lượt chụp" in panel.label.text() and panel.next_btn.isEnabled()  # the results can be looked at from here
    panel.next_btn.click()
    assert "06/04/2026" in panel.label.text() and not dlg.isVisible()
    panel.expand_btn.click()
    monkeypatch.setenv("SEA_MODE", "error")
    dlg.run_btn.click()
    minimize()
    qtbot.waitUntil(lambda: bool(boxes), timeout=30000)
    assert dlg.isVisible() and not panel.isVisible()  # a failure is not left hidden
    dlg.close()


def test_dialog_reads_a_moved_result(dlg, boxes, qtbot, tmp_path):
    _run(dlg, qtbot)
    folder = next((tmp_path / "out").iterdir())
    moved = folder.rename(tmp_path / "moved")
    assert dlg.load_summary(str(moved / "summary.json"))
    assert dlg.add_pass(dlg.summary["passes"][0]) is not None
    (tmp_path / "bad.json").write_text("{}")
    assert not dlg.load_summary(str(tmp_path / "bad.json")) and boxes[-1][0] == "warning"


def test_dialog_failure_and_stop(dlg, boxes, qtbot, monkeypatch):
    monkeypatch.setenv("SEA_MODE", "error")
    _run(dlg, qtbot)
    assert boxes[-1][0] == "critical" and "Không có ảnh nào" in boxes[-1][1]
    count = len(boxes)
    monkeypatch.setenv("SEA_MODE", "slow")
    dlg.run_btn.click()
    qtbot.waitUntil(lambda: "Sentinel-1" in dlg.status_label.text(), timeout=20000)
    assert dlg.stop_btn.isEnabled()
    dlg.stop_btn.click()
    qtbot.waitUntil(lambda: not dlg._running(), timeout=5000)
    assert dlg.status_label.text() == "Đã dừng" and len(boxes) == count and dlg.run_btn.isEnabled()


def test_menu_action(window):
    texts = [a.text() for a in window.menu_bar_.satellite_menu.actions()]
    assert "Giám sát biển bằng ảnh miễn phí..." in texts


def test_moving_ship_is_measured_without_its_wake():
    """The wake is joined to the hull; the length must be the hull's, not hull plus wake."""
    from vgeoint.ai.scripts import sea_detect as sd

    image = np.random.default_rng(1).normal(300, 15, (300, 300)).astype(np.float32)
    image[148:153, 100:116] = 3000  # hull, 160 m
    for i in range(30):  # wake that opens behind it
        half = 1 + i // 4
        image[150 - half:151 + half, 116 + i] = 1100
    ships = [s for s in sd.optical_candidates(image, image, np.ones(image.shape, bool)) if sd.is_ship_optical(s)]
    assert len(ships) == 1
    assert abs(ships[0]["x"] - 108) < 3 and ships[0]["box_m"] < 220
