#!/usr/bin/env python3
"""Giám sát biển: large ships in a region over a period, on the free Sentinel-1 and Sentinel-2 images.

Every pass over the region is read from Microsoft Planetary Computer (no account), the ships are detected
(sea_detect), and the passes are compared. Days with too many clouds or with sun glint are not analysed: they are
listed as such. Runs with the GUI environment (GDAL, numpy, OpenCV), on the CPU. With --ai_model the ships of
Sentinel-1 are also searched by a trained model (sea_ai.py, in the ai environment) and the two results are joined.

Output folder: <date>_<sensor>.tif (8-bit picture of each pass), ships.gpkg (all the ships, field `luot` = pass),
passes.csv, summary.json.
"""

import argparse
import csv
import functools
import json
import math
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import cv2
import numpy as np
from osgeo import gdal, ogr, osr

try:
    from vgeoint.ai.scripts import free_imagery_download as pc
    from vgeoint.ai.scripts import sea_detect
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import free_imagery_download as pc
    import sea_detect

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

log = pc.log
SENSORS = {"s1": ("sentinel-1-rtc", "Sentinel-1"), "s2": ("sentinel-2-l2a", "Sentinel-2")}
SCALE = 10
MAX_SIDE = 8000  # pixels (80 km): memory and download time
MIN_CLEAR = 0.4  # share of the sea that must be visible for a pass to be analysed
MIN_COVER = 0.2  # share of the sea inside the image
GLINT = 500  # near infrared reflectance x 10000 of the water: clean water is under 300
SMALL_CLOUD = 2000  # pixels (0.2 km2)
STRIPS, CONNECTIONS = 6, 8
# Bright objects per km2 of water: 0.1 - 0.4 on a clear day at sea, 1.6 - 3.3 in sun glint, but also 2 - 8 in a port or
# on a river full of boats. There the water is smooth (noise 7 - 11; 16 - 38 in glint) and the objects are small
# (median of 12 - 16 pixels; 33 - 98 for glitter and broken clouds)
MAX_DENSITY, MAX_NOISE, MAX_MEDIAN_SIZE = 1.0, 13.5, 25
SCL_CLOUD = (8, 9)  # not thin cirrus (10) nor shadow (3): the ships are seen through them
SAME_PLACE = 500  # metres: a ship at anchor turns around its anchor between two passes
FIXED = 40  # metres: structures do not move
# Metres from built-up land (WorldCover) where cranes, jetties and stacks of containers look like ships: seen by CFAR
# alone there, an object is not counted. The banks without buildings are not concerned: on the river of Thi Vai large
# ships at anchor beside the mangrove are seen by CFAR alone. Nothing changes with a coast strip of 200 m
QUAY_ZONE = 60


# --------------------------------------------------------------------- passes
def find_passes(sensor, bbox, start, end, max_cloud=80):
    """[(datetime, items)] oldest first: the scenes taken within 10 minutes of each other are one pass."""
    collection = SENSORS[sensor][0]
    args = SimpleNamespace(collection=collection, start=start, end=end, platform=None,
                           max_cloud=max_cloud if sensor == "s2" else None)
    items, _ = pc.search(args, bbox, 250)
    dated = sorted(((datetime.fromisoformat(i["properties"]["datetime"].replace("Z", "+00:00")), i) for i in items),
                   key=lambda pair: pair[0])
    passes = []
    for when, item in dated:
        if passes and when - passes[-1][0] < timedelta(minutes=10):
            passes[-1][1].append(item)
        else:
            passes.append((when, [item]))
    return passes


def thin(passes, limit):
    """At most `limit` passes spread over the period, the last one included."""
    if len(passes) <= limit:
        return passes
    keep = np.unique(np.linspace(0, len(passes) - 1, limit).round().astype(int))
    return [passes[i] for i in keep]


def make_grid(bbox):
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(pc.utm_epsg((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2))
    wgs84 = osr.SpatialReference()
    wgs84.ImportFromEPSG(4326)
    wgs84.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    x0, y0, x1, y1 = osr.CoordinateTransformation(wgs84, srs).TransformBounds(*bbox, 21)
    x0, y0 = math.floor(x0 / SCALE) * SCALE, math.floor(y0 / SCALE) * SCALE
    x1, y1 = math.ceil(x1 / SCALE) * SCALE, math.ceil(y1 / SCALE) * SCALE
    return SimpleNamespace(srs=srs, wkt=srs.ExportToWkt(), bounds=(x0, y0, x1, y1),
                           width=round((x1 - x0) / SCALE), height=round((y1 - y0) / SCALE),
                           transform=(x0, SCALE, 0, y1, 0, -SCALE))


def run_parallel(jobs, workers=CONNECTIONS):
    """Results of the calls in `jobs`, made in parallel. Not a ThreadPoolExecutor: GDAL keeps the connections of a
    thread open and closes them while the thread exits, which often deadlocks on Windows. Here each thread closes its
    own (VSICurlClearCache) before it ends."""
    results, errors, todo = [None] * len(jobs), [], queue.SimpleQueue()
    for pair in enumerate(jobs):
        todo.put(pair)
    count = min(workers, len(jobs))
    everyone_done = threading.Barrier(count)

    def work():
        gdal.PushErrorHandler("CPLQuietErrorHandler")  # no line in the log for each retry; failures still raise
        try:
            while not errors:
                try:
                    n, job = todo.get_nowait()
                except queue.Empty:
                    break
                results[n] = job()
        except Exception as e:
            errors.append(e)
        everyone_done.wait()  # the cache is shared: cleared once nobody reads any more
        gdal.VSICurlClearCache()
        gdal.PopErrorHandler()

    threads = [threading.Thread(target=work, daemon=True) for _ in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise errors[0]
    return results


def _warp(href, grid, scale, resample, rows):
    x0, _, x1, y1 = grid.bounds
    window = (x0, y1 - rows[1] * SCALE, x1, y1 - rows[0] * SCALE)
    for attempt in range(4):
        try:
            ds = gdal.Warp("", [href], format="MEM", dstSRS=grid.wkt, outputBounds=window, resampleAlg=resample,
                           width=max(1, round(grid.width * SCALE / scale)),
                           height=max(1, round((rows[1] - rows[0]) * SCALE / scale)))
            band = ds.GetRasterBand(1)
            a, nodata = band.ReadAsArray(), band.GetNoDataValue()
            break
        except RuntimeError:  # a dropped connection; half a tile may be in the cache
            if attempt == 3:
                raise
            gdal.VSICurlPartialClearCache(href)
            time.sleep(1 + attempt)
    valid = np.isfinite(a) & (a > 0)
    if nodata is not None:
        valid &= a != nodata
    return np.where(valid, a, 0).astype(np.float32)


def read_many(items, requests, grid, offsets=None):
    """Bands of the scenes of a pass on the grid (float32, 0 = no data). `requests`: [(asset, metres, resampling)].
    A band is read in strips over several connections: twice as fast as one connection, same values."""
    strip = 64 * max(1, math.ceil(grid.height / 64 / STRIPS))  # multiple of 64: whole pixels in the coarse reads too
    edges = [*range(0, grid.height, strip), grid.height]
    jobs, places = [], []
    for band, (asset, scale, resample) in enumerate(requests):
        for scene, item in enumerate(items):
            if asset in item["assets"]:
                href = pc.signed(item["assets"][asset]["href"])
                for rows in zip(edges, edges[1:]):
                    jobs.append(functools.partial(_warp, href, grid, scale, resample, rows))
                    places.append((band, scene, rows, resample))
    out = [np.zeros((grid.height, grid.width), np.float32) for _ in requests]
    for (band, scene, (r0, r1), resample), a in zip(places, run_parallel(jobs)):
        way = cv2.INTER_NEAREST if resample == "near" else cv2.INTER_LINEAR
        if a.shape != (r1 - r0, grid.width):
            seen = cv2.resize((a > 0).astype(np.float32), (grid.width, r1 - r0), interpolation=way)
            a = cv2.resize(a, (grid.width, r1 - r0), interpolation=way)
            a[seen < 0.999] = 0  # mixed with "no data" at the edge of a scene: the next scene fills it
        if offsets and offsets[scene]:
            a = np.where(a > 0, np.maximum(a - offsets[scene], 1), 0)
        target = out[band][r0:r1]
        target[target == 0] = a[target == 0]  # the first scene is on top
    return out


# ------------------------------------------------------------------- sea mask
def land_cover(bbox, grid):
    """Classes of ESA WorldCover 2021 (10 m); 0 (no tile) = open sea."""
    items, _ = pc.search(SimpleNamespace(collection="esa-worldcover", start=None, end=None, platform=None,
                                         max_cloud=None), bbox, 50)
    recent = [i for i in items if "_2021_" in i["id"]] or items
    return read_many(recent, [("map", SCALE, "near")], grid)[0]


def _within(mask, metres):
    size = 2 * round(metres / SCALE) + 1
    return cv2.dilate(mask.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))) > 0


def sea_mask(cover, coast_m):
    """Water, without a strip along the coast."""
    return ~_within((cover != 80) & (cover != 0), coast_m)


def on_quay(ship, quays):
    """True when the outline of the ship touches `quays`."""
    corners = np.float32(ship["corners"])
    x0, y0 = np.maximum(np.floor(corners.min(0)).astype(int), 0)
    x1, y1 = np.ceil(corners.max(0)).astype(int) + 1
    part = quays[y0:y1, x0:x1]
    outline = np.zeros(part.shape, np.uint8)
    if part.size:
        cv2.fillPoly(outline, [np.round(corners - (x0, y0)).astype(np.int32)], 1)
    return bool((part & (outline > 0)).any())


# --------------------------------------------------------------------- one pass
def clear_water(scl, b08, inside):
    """(water where a ship can be seen on Sentinel-2, True when glint or haze hides more of it than clouds)."""
    # A ship is often classed as a cloud with a halo (up to about 1000 pixels): only larger groups are clouds, the
    # small ones are told from ships by their shape
    cloud = np.isin(scl, SCL_CLOUD).astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(cloud, connectivity=8)
    large = stats[:, cv2.CC_STAT_AREA] > SMALL_CLOUD
    large[0] = False
    cloud = cv2.dilate(large[labels].astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    # Sun glint and haze: the water itself is bright in the near infrared, over 1 km (a ship does not count there)
    size = (101, 101)
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = cv2.blur(np.where(inside, b08, 0).astype(np.float32), size) / cv2.blur(inside.astype(np.float32), size)
    glint = inside & (mean > GLINT)
    return inside & ~cloud & ~glint, bool((glint & ~cloud).sum() > (cloud & inside).sum())


def too_many_spots(found, b04, b08, clear):
    """True when the bright objects are rather glitter or broken clouds than boats."""
    if len(found) <= MAX_DENSITY * clear.sum() * (SCALE / 1000) ** 2:
        return False
    return (float(np.median([d["pixels"] for d in found])) > MAX_MEDIAN_SIZE
            or sea_detect.water_noise(b04, b08, clear) > MAX_NOISE)


def analyse(sensor, items, grid, sea, keep=None, land=None):
    """(ships, 8-bit picture, share of the sea covered, share of it visible, reason not usable). A ship with `raft` = 1
    is in an area of fish rafts (Sentinel-1 only). `land`: to leave jetties out of a Sentinel-2 image.
    `keep(vv, vh, inside, found)`: called for a usable Sentinel-1 image, for the search with the model."""
    total = max(int(sea.sum()), 1)
    if sensor == "s1":
        vv, vh = read_many(items, [("vv", SCALE, "bilinear"), ("vh", SCALE, "bilinear")], grid)
        inside = sea & (vv > 0)
        cover = inside.sum() / total
        db = 10 * np.log10(np.maximum(vv, 1e-4))
        gray = np.where(vv > 0, np.clip((db + 25) / 30 * 254, 0, 254) + 1, 0).astype(np.uint8)
        if cover < MIN_COVER:
            return [], [gray], cover, cover, "ảnh chỉ phủ một phần nhỏ khu vực"
        found = sea_detect.detect_sar(vv, vh, inside)
        rafts = sea_detect.raft_area(vv, vh, inside, found)
        for d in found:
            d["raft"] = int(rafts[min(int(d["y"]), rafts.shape[0] - 1), min(int(d["x"]), rafts.shape[1] - 1)])
        if keep is not None:
            keep(vv, vh, inside, found)
        return [d for d in found if sea_detect.is_ship_sar(d)], [gray], cover, cover, ""

    offsets = [pc.s2_offset(i, SENSORS["s2"][0]) for i in items]
    # Clouds and sun glint are judged on a coarse image first: an unusable day costs a few seconds
    scl, = read_many(items, [("SCL", 20, "near")], grid)
    coarse, = read_many(items, [("B08", 80, "bilinear")], grid, offsets)
    inside = sea & (coarse > 0)
    cover = inside.sum() / total
    if cover < MIN_COVER:
        return [], [], cover, 0.0, "ảnh chỉ phủ một phần nhỏ khu vực"
    clear, bright = clear_water(scl, coarse, inside)
    visible = clear.sum() / total
    if visible < MIN_CLEAR * cover:
        return [], [], cover, visible, "nước lóa nắng hoặc mây mù" if bright else "nhiều mây"
    # The ships are searched in B04 and B08; green and blue are only for the picture
    b04, b08, b03, b02 = read_many(items, [("B04", SCALE, "bilinear"), ("B08", SCALE, "bilinear"),
                                           ("B03", 20, "bilinear"), ("B02", 20, "bilinear")], grid, offsets)
    picture = [np.where(b > 0, np.clip(b / 2500 * 254, 0, 254) + 1, 0).astype(np.uint8) for b in (b04, b03, b02)]
    found = sea_detect.optical_candidates(b04, b08, clear)
    if too_many_spots(found, b04, b08, clear):
        # Glitter or broken clouds everywhere: what looks like a ship there is not reliable. The picture is kept
        return [], picture, cover, visible, "quá nhiều đốm sáng: lóa nắng hoặc mây vụn"
    ships = [d for d in found if sea_detect.is_ship_optical(d) and not (
        land is not None and sea_detect.is_jetty(d, land))]
    return ships, picture, cover, visible, ""


# ------------------------------------------------------------- trained model
HISTORY = 2  # other days given to the model with an image


class ModelSearch:
    """The usable Sentinel-1 passes, kept on disk until all are read: the model compares a pass with those of the same
    orbit (same view), before or after it."""

    def __init__(self, folder, python, model, grid):
        self.folder, self.python, self.model, self.grid, self.passes = folder, python, model, grid, []

    def keeper(self, index, items):
        def keep(vv, vh, inside, found):
            base = os.path.join(self.folder, str(index))
            np.save(base + "_image.npy", sea_detect.model_input(vv, vh))
            np.save(base + "_ratio.npy", np.minimum(sea_detect.sar_ratio(vv, vh, inside)[0], 6e4).astype(np.float16))
            np.save(base + "_sea.npy", inside)
            orbit = tuple(items[0]["properties"].get(k) for k in ("sat:relative_orbit", "sat:orbit_state"))
            self.passes.append(SimpleNamespace(index=index, base=base, orbit=orbit, found=found))
        return keep

    def others(self, p):
        same = [q for q in self.passes if q.orbit == p.orbit and q is not p]
        return sorted(same, key=lambda q: abs(q.index - p.index))[:HISTORY]

    def start(self):
        from vgeoint.ai.environment import activated_environment

        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sea_ai.py")
        env = {**activated_environment(self.python), "PYTHONIOENCODING": "utf-8", "CUDA_VISIBLE_DEVICES": ""}
        return subprocess.Popen(
            [self.python, script, "--model", self.model, "--threads", str(max(1, min(4, (os.cpu_count() or 2) // 2)))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    @staticmethod
    def answer(process):
        for line in process.stdout:
            try:
                values = json.loads(line)
            except ValueError:  # a message of a library
                continue
            return values
        raise RuntimeError("chương trình chạy mô hình đã dừng")

    def run(self, on_pass):
        """{index: ships of both methods}; a pass that fails is left out (it keeps the ships found without the model)."""
        out = {}
        try:
            process = self.start()
        except (OSError, ImportError) as e:
            log("WARN", f"Không chạy được mô hình AI ({e}): dùng kết quả không có AI")
            return out
        try:
            self.answer(process)  # ready
            for n, p in enumerate(self.passes):
                on_pass(n, p.index)
                images = [q.base + "_image.npy" for q in (p, *self.others(p))]
                process.stdin.write(json.dumps({"images": images, "sea": p.base + "_sea.npy"}) + "\n")
                process.stdin.flush()
                values = self.answer(process)
                if "error" in values:
                    log("WARN", f"Mô hình AI không phân tích được một lượt chụp ({values['error']})")
                    continue
                out[p.index] = sea_detect.fuse_sar(p.found, values["ships"], np.load(p.base + "_ratio.npy"))
        except (OSError, RuntimeError) as e:
            log("WARN", f"Mô hình AI dừng giữa chừng ({e}): các lượt còn lại dùng kết quả không có AI")
        finally:
            process.kill()
            process.wait()
            process.stdout.close()
            try:
                process.stdin.close()
            except OSError:  # a request it had not read
                pass
        return out


def write_picture(path, bands, grid):
    out = gdal.GetDriverByName("GTiff").Create(path, grid.width, grid.height, len(bands), gdal.GDT_Byte,
                                               options=["COMPRESS=DEFLATE", "TILED=YES"])
    out.SetGeoTransform(grid.transform)
    out.SetProjection(grid.wkt)
    for i, band in enumerate(bands, 1):
        out.GetRasterBand(i).WriteArray(band)
        out.GetRasterBand(i).SetNoDataValue(0)
    out.BuildOverviews("AVERAGE", [2, 4, 8])
    out = None


# ------------------------------------------------------------------ comparison
def match(before, after, limit=SAME_PLACE):
    """Pairs (i, j) of the closest positions, each used once."""
    if not before or not after:
        return []
    a, b = (np.array([(s["easting"], s["northing"]) for s in ships]) for ships in (before, after))
    distance = np.hypot(a[:, None, 0] - b[None, :, 0], a[:, None, 1] - b[None, :, 1])
    pairs, used_a, used_b = [], set(), set()
    for flat in np.argsort(distance, axis=None):
        i, j = divmod(int(flat), len(b))
        if distance[i, j] > limit:
            break
        if i not in used_a and j not in used_b:
            pairs.append((i, j))
            used_a.add(i)
            used_b.add(j)
    return pairs


RAFT, DOUBT, QUAY = 2, 3, 4  # values of `co_dinh`


def _recognised(ship, same):
    """True when what stays in one place is a ship all the same (moored to a buoy on a river, it does not swing): seen
    as one by the model in half of the radar images at least, or on an optical image away from the quays."""
    seen = [ship, *same]
    if any(s.get("sensor") == "s2" and not s.get("beside_quay") for s in seen):
        return True
    radar = [s.get("method") in ("both", "ai") for s in seen if s.get("sensor") == "s1"]
    return bool(radar) and sum(radar) >= len(radar) / 2


def mark_fixed(passes):
    """`co_dinh` = 1 for what stays within 40 m in at least 3 usable passes and most of them: rather a platform,
    a buoy or a jetty than a ship, unless _recognised. 2 = in an area of fish rafts. 3 = faint, and not a ship for the model.
    4 = against a quay and seen by CFAR alone."""
    usable = [p for p in passes if not p["reason"]]
    for p in usable:
        for ship in p["ships"]:
            ship["sensor"] = p["sensor"]
    for p in usable:
        for ship in p["ships"]:
            if ship.get("raft"):
                ship["fixed"] = RAFT
                continue
            near = [[o for o in q["ships"] if o is not ship and math.hypot(
                ship["easting"] - o["easting"], ship["northing"] - o["northing"]) <= FIXED] for q in usable]
            same = sum(bool(found) or q is p for found, q in zip(near, usable))
            ship["fixed"] = int(len(usable) >= 3 and same >= max(3, 0.7 * len(usable))
                                and not _recognised(ship, [o for found in near for o in found]))
            if ship.get("doubt") and not ship["fixed"]:
                ship["fixed"] = DOUBT
            elif ship.get("quay") and not ship["fixed"]:
                ship["fixed"] = QUAY


def compare(passes):
    """new / gone / stayed of each usable pass against the previous usable one of the same sensor (Sentinel-1 and
    Sentinel-2 do not see the same small ships)."""
    last = {}
    for p in passes:
        p.update(new=None, gone=None, stayed=None)
        if p["reason"]:
            continue
        ships = [s for s in p["ships"] if not s["fixed"]]
        if p["sensor"] in last:
            before = last[p["sensor"]]
            stayed = len(match(before, ships))
            p.update(stayed=stayed, new=len(ships) - stayed, gone=len(before) - stayed)
        last[p["sensor"]] = ships


# ---------------------------------------------------------------------- output
METHODS = {"both": "AI và CFAR", "ai": "Chỉ AI", "cfar": "Chỉ CFAR", None: "CFAR"}  # None: the model was not used
KINDS = {0: "Tàu thuyền", 1: "Công trình cố định (nghi vấn)", RAFT: "Lồng bè (nghi vấn)",
         DOUBT: "Vật mờ, AI không cho là tàu", QUAY: "Vật sát cầu cảng, chỉ CFAR thấy"}


def write_ships(path, passes, grid):
    if os.path.exists(path):
        os.remove(path)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(path)
    layer = ds.CreateLayer("ships", grid.srs, ogr.wkbPolygon)
    for name, kind in (("luot", ogr.OFTInteger), ("ngay", ogr.OFTString), ("cam_bien", ogr.OFTString),
                       ("ship_id", ogr.OFTInteger), ("loai", ogr.OFTString), ("length_m", ogr.OFTReal),
                       ("tuong_phan", ogr.OFTReal), ("co_dinh", ogr.OFTInteger), ("cach_tim", ogr.OFTString),
                       ("diem_ai", ogr.OFTReal)):
        layer.CreateField(ogr.FieldDefn(name, kind))
    layer.StartTransaction()
    x0, y1 = grid.transform[0], grid.transform[3]
    for p in passes:
        for number, s in enumerate(p["ships"], 1):
            ring = ogr.Geometry(ogr.wkbLinearRing)
            for x, y in [*s["corners"], s["corners"][0]]:
                ring.AddPoint_2D(x0 + float(x) * SCALE, y1 - float(y) * SCALE)
            polygon = ogr.Geometry(ogr.wkbPolygon)
            polygon.AddGeometry(ring)
            f = ogr.Feature(layer.GetLayerDefn())
            f.SetGeometry(polygon)
            for key, value in (("luot", p["index"]), ("ngay", p["time"]), ("cam_bien", p["name"]), ("ship_id", number),
                               ("loai", KINDS[s["fixed"]]),
                               ("length_m", round(s["length_m"], 0)), ("tuong_phan", round(s["contrast"], 1)),
                               ("co_dinh", s["fixed"])):
                f.SetField(key, value)
            if p["sensor"] == "s1":
                f.SetField("cach_tim", METHODS[s.get("method")])
                if s.get("score"):
                    f.SetField("diem_ai", round(s["score"], 2))
            layer.CreateFeature(f)
    layer.CommitTransaction()
    ds = None


def set_ships(p, ships, grid, min_length):
    for s in ships:
        s["easting"] = grid.transform[0] + s["x"] * SCALE
        s["northing"] = grid.transform[3] - s["y"] * SCALE
    ships.sort(key=lambda s: -s["length_m"])
    p["ships"] = [s for s in ships if s["length_m"] >= min_length]
    p["short"] = len(ships) - len(p["ships"])


def read_passes(args, found, grid, sea, search, land, quays):
    passes, whole = [], 100 if search is None else 70  # % of the progress bar
    for index, (when, sensor, items) in enumerate(found, 1):
        name, local = SENSORS[sensor][1], when.astimezone(timezone(timedelta(hours=7)))
        progress(whole * (index - 1) / len(found), f"{name} {local:%d/%m/%Y}")
        p = {"index": index, "sensor": sensor, "name": name, "time": f"{local:%d/%m/%Y %H:%M}", "picture": "",
             "ai": False}
        passes.append(p)
        try:
            ships, picture, cover, visible, reason = analyse(
                sensor, items, grid, sea, search.keeper(index, items) if search is not None else None, land)
        except Exception as e:  # one unreadable image must not lose the others
            log("ERROR", f"{name} {p['time']}: {e}")
            p.update(ships=[], short=0, cover=0.0, visible=0.0, reason="không đọc được ảnh")
            continue
        path = os.path.join(args.output, f"{local:%Y%m%d_%H%M}_{name}.tif")
        if picture:
            write_picture(path, picture, grid)
        if sensor == "s2":  # counted: container ships at the quay are seen well, but the edge of a quay looks alike
            for s in ships:
                s["beside_quay"] = on_quay(s, quays)
        set_ships(p, ships, grid, args.min_length)
        p.update(cover=float(cover), visible=float(visible), reason=reason,
                 picture=os.path.abspath(path) if picture else "")
        log("OK", f"{name} {p['time']}: " + (f"không dùng được ({reason})" if reason else
                                             f"{sum(not s.get('raft') for s in p['ships'])} tàu, quan sát được {visible * 100:.0f} % mặt biển"))
    return passes


def search_with_model(args, passes, search, quays):
    log("INFO", f"Tìm tàu bằng mô hình AI trên {len(search.passes)} ảnh Sentinel-1 (bằng CPU)...")
    by_index = {p["index"]: p for p in passes}

    def on_pass(n, index):
        progress(70 + 30 * n / len(search.passes), f"{by_index[index]['name']} {by_index[index]['time'][:10]} bằng mô hình AI")

    for index, ships in search.run(on_pass).items():
        p = by_index[index]
        for s in ships:
            s["quay"] = s["method"] == "cfar" and on_quay(s, quays)
        set_ships(p, ships, search.grid, args.min_length)
        p["ai"] = True
        counted = [s["method"] for s in p["ships"] if not (s.get("raft") or s.get("doubt") or s["quay"])]
        log("OK", f"{p['name']} {p['time']}: {len(counted)} tàu ({counted.count('both')} cả hai cách đều thấy, "
                  f"{counted.count('ai')} chỉ AI, {counted.count('cfar')} chỉ CFAR)")


def run(args):
    bbox = pc.parse_region(args.region)
    grid = make_grid(bbox)
    if max(grid.width, grid.height) > MAX_SIDE:
        raise RuntimeError(f"Khu vực quá lớn: tối đa {MAX_SIDE * SCALE // 1000} km mỗi chiều")
    os.makedirs(args.output, exist_ok=True)
    end = (datetime.strptime(args.end, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")  # --end is included
    found = []
    for sensor in args.sensors.split(","):
        passes = find_passes(sensor, bbox, args.start, end)
        log("OK", f"{SENSORS[sensor][1]}: {len(passes)} lượt chụp trong thời gian giám sát")
        kept = thin(passes, args.max_passes)
        if len(kept) < len(passes):
            log("INFO", f"Chỉ phân tích {len(kept)} lượt, chọn trải đều")
        found += [(when, sensor, items) for when, items in kept]
    if not found:
        raise RuntimeError("Không có ảnh nào trong khu vực và thời gian đã chọn")
    found.sort(key=lambda f: f[0])

    log("INFO", "Đọc mặt nạ biển (ESA WorldCover)...")
    cover = land_cover(bbox, grid)
    sea = sea_mask(cover, args.coast)
    quays = _within(cover == 50, QUAY_ZONE)
    share = float(sea.mean())
    if share < 0.01:
        raise RuntimeError("Khu vực hầu như không có mặt biển (sau khi trừ dải ven bờ)")
    log("OK", f"Mặt biển được giám sát: {share * 100:.0f} % khu vực, bỏ dải ven bờ {args.coast} m")

    model = getattr(args, "ai_model", "")
    with tempfile.TemporaryDirectory(prefix="vgeoint_sea_", ignore_cleanup_errors=True) as folder:
        search = ModelSearch(folder, args.ai_python, model, grid) if model and any(sensor == "s1" for _, sensor, _ in found) else None
        passes = read_passes(args, found, grid, sea, search, (cover != 80) & (cover != 0), quays)
        if search is not None and search.passes:
            search_with_model(args, passes, search, quays)
    mark_fixed(passes)
    compare(passes)

    ships_path = os.path.join(args.output, "ships.gpkg")
    write_ships(ships_path, passes, grid)
    rows = [{"index": p["index"], "time": p["time"], "sensor": p["name"], "visible": round(p["visible"] * 100),
             "ships": sum(not s["fixed"] for s in p["ships"]), "fixed": sum(s["fixed"] == 1 for s in p["ships"]),
             "rafts": sum(s["fixed"] == RAFT for s in p["ships"]), "doubts": sum(s["fixed"] == DOUBT for s in p["ships"]),
             "beside_quay": sum(bool(s.get("beside_quay")) and not s["fixed"] for s in p["ships"]),
             "quays": sum(s["fixed"] == QUAY for s in p["ships"]), "short": p["short"],
             "ai": p["ai"], **{f"only_{m}": sum(s.get("method") == m and not s["fixed"] for s in p["ships"])
                               for m in ("ai", "cfar")},
             "new": p["new"], "gone": p["gone"], "stayed": p["stayed"], "reason": p["reason"],
             "picture": p["picture"]} for p in passes]
    with open(os.path.join(args.output, "passes.csv"), "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    summary = {"region": args.region, "area": getattr(args, "area", ""), "start": args.start, "end": args.end, "coast_m": args.coast,
               "min_length_m": args.min_length,
               "ships": os.path.abspath(ships_path), "passes": rows}
    with open(os.path.join(args.output, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    progress(100, "Xong")
    if all(p["reason"] == "không đọc được ảnh" for p in passes):
        raise RuntimeError("Không đọc được ảnh nào, kiểm tra kết nối mạng")
    result(output=os.path.abspath(args.output), summary=os.path.abspath(os.path.join(args.output, "summary.json")))


def configure_network():
    pc.configure_gdal()
    # The route to the image servers can go dead for some seconds: drop a silent connection early and open a new one
    # (by default GDAL waits for it for minutes)
    for key, value in {"GDAL_HTTP_CONNECTTIMEOUT": "6", "GDAL_HTTP_LOW_SPEED_TIME": "6",
                       "GDAL_HTTP_LOW_SPEED_LIMIT": "500", "GDAL_HTTP_MAX_RETRY": "8", "GDAL_HTTP_RETRY_DELAY": "1",
                       "GDAL_HTTP_RETRY_CODES": "ALL"}.items():
        gdal.SetConfigOption(key, value)


def main():
    parser = argparse.ArgumentParser(description="Sea monitoring on free Sentinel images")
    parser.add_argument("--region", required=True, help="minLon,minLat,maxLon,maxLat (WGS 84)")
    parser.add_argument("--start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD (included)")
    parser.add_argument("--sensors", default="s1,s2")
    parser.add_argument("--max_passes", type=int, default=8, help="Images analysed per sensor")
    parser.add_argument("--coast", type=int, default=200, help="Strip along the coast left out (m)")
    parser.add_argument("--area", default="", help="Name of the region, kept with the result")
    parser.add_argument("--min_length", type=int, default=60, help="Shorter objects are not counted (m)")
    parser.add_argument("--ai_model", default="", help="Weights of sea_ai.py: Sentinel-1 is also searched with it")
    parser.add_argument("--ai_python", default=sys.executable, help="Python with PyTorch, for the model")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    configure_network()
    try:
        run(args)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
