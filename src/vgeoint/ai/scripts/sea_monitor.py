#!/usr/bin/env python3
"""Giám sát biển: large ships in a region over a period, on the free Sentinel-1 and Sentinel-2 images.

Every pass over the region is read from Microsoft Planetary Computer (no account), the ships are detected
(sea_detect), and the passes are compared. Days with too many clouds or with sun glint are not analysed: they are
listed as such. Runs with the GUI environment (GDAL, numpy, OpenCV), on the CPU.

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
import sys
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
MAX_DENSITY = 1.0  # bright objects per km2 of sea: 0.1 - 0.2 on a clear day, 3 in sun glint
SCL_CLOUD = (8, 9)  # not thin cirrus (10) nor shadow (3): the ships are seen through them
SAME_PLACE = 500  # metres: a ship at anchor turns around its anchor between two passes
FIXED = 40  # metres: structures do not move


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
        a = cv2.resize(a, (grid.width, r1 - r0), interpolation=way)
        if offsets and offsets[scene]:
            a = np.where(a > 0, np.maximum(a - offsets[scene], 1), 0)
        target = out[band][r0:r1]
        target[target == 0] = a[target == 0]  # the first scene is on top
    return out


# ------------------------------------------------------------------- sea mask
def sea_mask(bbox, grid, coast_m):
    """Water of ESA WorldCover 2021 (10 m), without a strip along the coast; no tile = open sea."""
    items, _ = pc.search(SimpleNamespace(collection="esa-worldcover", start=None, end=None, platform=None,
                                         max_cloud=None), bbox, 50)
    recent = [i for i in items if "_2021_" in i["id"]] or items
    cover = read_many(recent, [("map", SCALE, "near")], grid)[0]
    land = ((cover != 80) & (cover != 0)).astype(np.uint8)
    size = 2 * round(coast_m / SCALE) + 1
    near = cv2.dilate(land, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))) if coast_m else land
    return near == 0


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


def analyse(sensor, items, grid, sea):
    """(ships, 8-bit picture, share of the sea covered, share of it visible, reason not usable). A ship with `raft` = 1
    is in an area of fish rafts (Sentinel-1 only; with many rafts a Sentinel-2 image is over MAX_DENSITY)."""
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
        ships = [d for d in found if sea_detect.is_ship_sar(d)]
        for d in ships:
            d["raft"] = int(rafts[min(int(d["y"]), rafts.shape[0] - 1), min(int(d["x"]), rafts.shape[1] - 1)])
        return ships, [gray], cover, cover, ""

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
    if len(found) > MAX_DENSITY * clear.sum() * (SCALE / 1000) ** 2:
        # Glitter or broken clouds everywhere: what looks like a ship there is not reliable. The picture is kept
        return [], picture, cover, visible, "quá nhiều đốm sáng nhỏ: lóa nắng, mây vụn hoặc lồng bè"
    ships = [d for d in found if sea_detect.is_ship_optical(d)]
    return ships, picture, cover, visible, ""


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


RAFT = 2  # value of `co_dinh`


def mark_fixed(passes):
    """`co_dinh` = 1 for what stays within 40 m in at least 3 usable passes and most of them: rather a platform,
    a buoy or a jetty than a ship. 2 = in an area of fish rafts."""
    usable = [p for p in passes if not p["reason"]]
    for p in usable:
        for ship in p["ships"]:
            if ship.get("raft"):
                ship["fixed"] = RAFT
                continue
            same = sum(any(math.hypot(ship["easting"] - o["easting"], ship["northing"] - o["northing"]) <= FIXED
                           for o in q["ships"]) for q in usable)
            ship["fixed"] = int(len(usable) >= 3 and same >= max(3, 0.7 * len(usable)))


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
KINDS = {0: "Tàu thuyền", 1: "Công trình cố định (nghi vấn)", RAFT: "Lồng bè (nghi vấn)"}


def write_ships(path, passes, grid):
    if os.path.exists(path):
        os.remove(path)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(path)
    layer = ds.CreateLayer("ships", grid.srs, ogr.wkbPolygon)
    for name, kind in (("luot", ogr.OFTInteger), ("ngay", ogr.OFTString), ("cam_bien", ogr.OFTString),
                       ("ship_id", ogr.OFTInteger), ("loai", ogr.OFTString), ("length_m", ogr.OFTReal),
                       ("tuong_phan", ogr.OFTReal), ("co_dinh", ogr.OFTInteger)):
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
            layer.CreateFeature(f)
    layer.CommitTransaction()
    ds = None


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
    sea = sea_mask(bbox, grid, args.coast)
    share = float(sea.mean())
    if share < 0.01:
        raise RuntimeError("Khu vực hầu như không có mặt biển (sau khi trừ dải ven bờ)")
    log("OK", f"Mặt biển được giám sát: {share * 100:.0f} % khu vực, bỏ dải ven bờ {args.coast} m")

    passes = []
    for index, (when, sensor, items) in enumerate(found, 1):
        name, local = SENSORS[sensor][1], when.astimezone(timezone(timedelta(hours=7)))
        progress(100 * (index - 1) / len(found), f"{name} {local:%d/%m/%Y}")
        p = {"index": index, "sensor": sensor, "name": name, "time": f"{local:%d/%m/%Y %H:%M}", "picture": ""}
        try:
            ships, picture, cover, visible, reason = analyse(sensor, items, grid, sea)
        except Exception as e:  # one unreadable image must not lose the others
            log("ERROR", f"{name} {p['time']}: {e}")
            passes.append({**p, "ships": [], "short": 0, "cover": 0.0, "visible": 0.0, "reason": "không đọc được ảnh"})
            continue
        path = os.path.join(args.output, f"{local:%Y%m%d_%H%M}_{name}.tif")
        if picture:
            write_picture(path, picture, grid)
        for s in ships:
            s["easting"] = grid.transform[0] + s["x"] * SCALE
            s["northing"] = grid.transform[3] - s["y"] * SCALE
        ships.sort(key=lambda s: -s["length_m"])
        kept = [s for s in ships if s["length_m"] >= args.min_length]
        p.update(ships=kept, short=len(ships) - len(kept), cover=float(cover), visible=float(visible), reason=reason, picture=os.path.abspath(path) if picture else "")
        passes.append(p)
        log("OK", f"{name} {p['time']}: " + (f"không dùng được ({reason})" if reason else
                                             f"{sum(not s.get('raft') for s in kept)} tàu, quan sát được {visible * 100:.0f} % mặt biển"))
    mark_fixed(passes)
    compare(passes)

    ships_path = os.path.join(args.output, "ships.gpkg")
    write_ships(ships_path, passes, grid)
    rows = [{"index": p["index"], "time": p["time"], "sensor": p["name"], "visible": round(p["visible"] * 100),
             "ships": sum(not s["fixed"] for s in p["ships"]), "fixed": sum(s["fixed"] == 1 for s in p["ships"]),
             "rafts": sum(s["fixed"] == RAFT for s in p["ships"]), "short": p["short"],
             "new": p["new"], "gone": p["gone"], "stayed": p["stayed"], "reason": p["reason"],
             "picture": p["picture"]} for p in passes]
    with open(os.path.join(args.output, "passes.csv"), "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    summary = {"region": args.region, "start": args.start, "end": args.end, "coast_m": args.coast,
               "min_length_m": args.min_length,
               "ships": os.path.abspath(ships_path), "passes": rows}
    with open(os.path.join(args.output, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    progress(100, "Xong")
    if all(p["reason"] == "không đọc được ảnh" for p in passes):
        raise RuntimeError("Không đọc được ảnh nào, kiểm tra kết nối mạng")
    result(output=os.path.abspath(args.output), summary=os.path.abspath(os.path.join(args.output, "summary.json")))


def main():
    parser = argparse.ArgumentParser(description="Sea monitoring on free Sentinel images")
    parser.add_argument("--region", required=True, help="minLon,minLat,maxLon,maxLat (WGS 84)")
    parser.add_argument("--start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD (included)")
    parser.add_argument("--sensors", default="s1,s2")
    parser.add_argument("--max_passes", type=int, default=8, help="Images analysed per sensor")
    parser.add_argument("--coast", type=int, default=200, help="Strip along the coast left out (m)")
    parser.add_argument("--min_length", type=int, default=60, help="Shorter objects are not counted (m)")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    pc.configure_gdal()
    # The route to the image servers can go dead for some seconds: drop a silent connection early and open a new one
    # (by default GDAL waits for it for minutes)
    for key, value in {"GDAL_HTTP_CONNECTTIMEOUT": "6", "GDAL_HTTP_LOW_SPEED_TIME": "6",
                       "GDAL_HTTP_LOW_SPEED_LIMIT": "500", "GDAL_HTTP_MAX_RETRY": "8", "GDAL_HTTP_RETRY_DELAY": "1",
                       "GDAL_HTTP_RETRY_CODES": "ALL"}.items():
        gdal.SetConfigOption(key, value)
    try:
        run(args)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
