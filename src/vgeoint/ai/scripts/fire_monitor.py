#!/usr/bin/env python3
"""Giám sát cháy: active fires and burnt land in a region over a period, from free satellite data, without an account.

Active fires: heat seen by VIIRS (375 m; files of NASA FIRMS, the last 7 days only) and, before that, by MODIS (1 km;
MOD14A1 / MYD14A1, which come out one or two weeks late). Burnt land: a Sentinel-2 image is compared with the last clear
view of the ground before the period; fire lowers the near infrared and raises the short-wave infrared (index NBR).
Runs with the GUI environment (GDAL, numpy, OpenCV), on the CPU.

Output folder: fire.gpkg (layer `fire`: pixels of the hot spots and burnt zones, field `luot` = row of the table),
<date>_Sentinel-2.tif (picture B12, B8A, B04: burnt land is dark red), nen.tif (picture of the ground, for the hot spots),
rows.csv, summary.json.
"""

import argparse
import csv
import functools
import io
import json
import math
import os
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import cv2
import numpy as np
from osgeo import gdal, ogr, osr

try:
    from vgeoint.ai.scripts import flood_monitor as flood
    from vgeoint.ai.scripts import free_imagery_download as pc
    from vgeoint.ai.scripts import sea_monitor as sea
    from vgeoint.ai.scripts import terrain
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import flood_monitor as flood
    import free_imagery_download as pc
    import sea_monitor as sea
    import terrain

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

log = pc.log
SCALE, HECTARE = sea.SCALE, flood.HECTARE
MAX_SIDE = 5000  # pixels (50 km)
MAX_DAYS = 366
VN = timezone(timedelta(hours=7))
UNREADABLE = "không đọc được ảnh"
WATER, BUILT, CROP, TREES = 80, 50, 40, (10, 95)  # classes of WorldCover
PLACES = {10: "rừng", 95: "rừng ngập mặn", 20: "cây bụi", 30: "đồng cỏ", CROP: "đất canh tác", BUILT: "khu xây dựng",
          60: "đất trống", 90: "vùng trũng", WATER: "mặt nước"}
# -- hot spots
FIRMS = "https://firms.modaps.eosdis.nasa.gov/data/active_fire"
VIIRS = (("suomi-npp-viirs-c2", "SUOMI_VIIRS_C2"), ("noaa-20-viirs-c2", "J1_VIIRS_C2"), ("noaa-21-viirs-c2", "J2_VIIRS_C2"))
SOUTH_EAST_ASIA = (92.0, -10.0, 150.0, 23.5)  # well inside the regional files; elsewhere the files of the whole world
SAME_FIRE = 300  # metres: the same fire seen by several satellites in a day is counted once
CLUSTER = 1200  # metres between the fires of a group
FACTORY_DAYS, FACTORY_PLACE, FACTORY_BUILT = 3, 700, 0.2  # hot on 3 days in one place, with buildings: not a wildfire
MODIS_WATER, MODIS_CLOUD, MODIS_LAND, MODIS_FIRE = 3, 4, 5, 8  # FireMask; 7 = fire of low confidence, left out
# -- burnt land
REFERENCE_DAYS, MAX_REFERENCES, ENOUGH = 90, 5, 0.97  # the images before the period; share of the land seen
MIN_COVER, MIN_CLEAR = 0.2, 0.15  # shares of the region
DROP, SURE_DROP = 0.27, 0.44  # of NBR: usual limits of burnt land, and of clearly burnt land
MAX_NBR = 0.05  # of what has burnt
SCL_CLOUD, SCL_SHADOW = (8, 9, 10), 3
SMALL_HOLE = 50  # pixels (0.5 ha)


# ------------------------------------------------------------------ hot spots
def download(url):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=60) as r:
                return r.read().decode("utf-8")
        except OSError:
            if attempt == 2:
                raise


def inside(box, other):
    return box[0] >= other[0] and box[1] >= other[1] and box[2] <= other[2] and box[3] <= other[3]


def read_viirs(bbox, first, last):
    """([spots], first day of the files or None): the days of Viet Nam from `first` to `last`."""
    area = "SouthEast_Asia" if inside(bbox, SOUTH_EAST_ASIA) else "Global"
    spots, days, failed = [], [], []
    for folder, name in VIIRS:
        try:
            text = download(f"{FIRMS}/{folder}/csv/{name}_{area}_7d.csv")
        except OSError as e:
            failed.append(str(e))
            continue
        for row in csv.DictReader(io.StringIO(text)):
            when = datetime.strptime(f"{row['acq_date']} {row['acq_time'].zfill(4)}", "%Y-%m-%d %H%M").replace(
                tzinfo=timezone.utc).astimezone(VN)
            days.append(when.date())
            lon, lat = float(row["longitude"]), float(row["latitude"])
            # Low confidence: mostly sun glint
            if (not (first <= when.date() <= last) or not (bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3])
                    or row["confidence"].lower() in ("low", "l")):
                continue
            spots.append({"day": when.date(), "time": f"{when:%H:%M}", "lon": lon, "lat": lat, "power": float(row["frp"]),
                          "size": (float(row["scan"]) * 1000, float(row["track"]) * 1000), "sensor": "VIIRS",
                          "sure": "cao" if row["confidence"].lower() in ("high", "h") else "trung bình"})
    if failed and len(failed) == len(VIIRS):
        raise RuntimeError(f"Không tải được điểm cháy từ NASA FIRMS: {failed[-1]}")
    # The first day of the files is cut by the hour at which they were made
    return spots, (min(days) + timedelta(days=1) if days else None)


def _modis_item(item, bbox, first, last):
    """[(day, spots, pixels seen, pixels)] of one tile of 8 days."""
    start = datetime.fromisoformat(item["properties"]["start_datetime"].replace("Z", "+00:00")).date()
    source = gdal.Open(pc.signed(item["assets"]["FireMask"]["href"]))
    srs = osr.SpatialReference(wkt=source.GetProjection())
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    to_tile, back = (osr.CoordinateTransformation(*pair) for pair in ((terrain.wgs84(), srs), (srs, terrain.wgs84())))
    x0, size, _, y1, _, _ = source.GetGeoTransform()
    west, south, east, north = to_tile.TransformBounds(*bbox, 21)
    c0, c1 = max(0, int((west - x0) // size)), min(source.RasterXSize, int((east - x0) // size) + 1)
    r0, r1 = max(0, int((y1 - north) // size)), min(source.RasterYSize, int((y1 - south) // size) + 1)
    if c0 >= c1 or r0 >= r1:
        return []
    window = (c0, r0, c1 - c0, r1 - r0)
    masks = source.ReadAsArray(*window).reshape(source.RasterCount, r1 - r0, c1 - c0)
    columns, rows = np.meshgrid(np.arange(c0, c1) + 0.5, np.arange(r0, r1) + 0.5)
    places = np.array(back.TransformPoints(np.column_stack([x0 + columns.ravel() * size, y1 - rows.ravel() * size])))[:, :2]
    lon, lat = places.T.reshape(2, r1 - r0, c1 - c0)
    within = (lon >= bbox[0]) & (lon <= bbox[2]) & (lat >= bbox[1]) & (lat <= bbox[3])
    power = None
    out = []
    for band, mask in enumerate(masks):
        day = start + timedelta(days=band)
        if not first <= day <= last:
            continue
        hot = within & (mask >= MODIS_FIRE)
        if hot.any() and power is None:
            power = gdal.Open(pc.signed(item["assets"]["MaxFRP"]["href"])).ReadAsArray(*window).reshape(masks.shape) * 0.1
        spots = []
        for r, c in zip(*np.nonzero(hot)):
            corners = [(x0 + (c0 + c + i) * size, y1 - (r0 + r + j) * size) for i, j in ((0, 0), (1, 0), (1, 1), (0, 1))]
            spots.append({"day": day, "time": "", "lon": float(lon[r, c]), "lat": float(lat[r, c]),
                          "power": float(power[band, r, c]), "sensor": "MODIS",
                          "outline": [p[:2] for p in back.TransformPoints(corners)],
                          "sure": "cao" if mask[r, c] == 9 else "trung bình"})
        seen = np.isin(mask, (MODIS_WATER, MODIS_LAND, 7, 8, 9))
        out.append((day, spots, int(np.count_nonzero(seen & within)), int(np.count_nonzero(within & (mask > 0)))))
    return out


def read_modis(bbox, first, last):
    """([spots], {day: share of the region seen by the better of the two satellites})."""
    items, _ = pc.search(SimpleNamespace(collection="modis-14A1-061", start=str(first), end=str(last + timedelta(days=1)),
                                         platform=None, max_cloud=None), bbox, 500)
    satellites = {}
    spots = []
    for item, days in zip(items, sea.run_parallel([functools.partial(_modis_item, i, bbox, first, last) for i in items])
                          if items else ()):
        for day, found, seen, whole in days:
            spots += found
            tally = satellites.setdefault((day, item["id"][:3]), [0, 0])
            tally[0] += seen
            tally[1] += whole
    shares = {}
    for (day, _), (seen, whole) in satellites.items():
        if whole:
            shares[day] = max(shares.get(day, 0), seen / whole)
    return spots, shares


def place_spots(spots, grid, cover):
    """Adds the position on the grid, the outline and the land cover of each spot."""
    to_grid = osr.CoordinateTransformation(terrain.wgs84(), terrain._plain(grid.srs))
    for s in spots:
        s["x"], s["y"], _ = to_grid.TransformPoint(s["lon"], s["lat"])
        if "outline" in s:
            s["corners"] = [to_grid.TransformPoint(*p)[:2] for p in s.pop("outline")]
        else:
            w, h = (v / 2 for v in s["size"])
            s["corners"] = [(s["x"] + i * w, s["y"] + j * h) for i, j in ((-1, 1), (1, 1), (1, -1), (-1, -1))]
        pixels = (np.array(s["corners"]) - (grid.transform[0], grid.transform[3])) / (SCALE, -SCALE)
        (c0, r0), (c1, r1) = (np.maximum(f(pixels, axis=0).astype(int), 0) for f in (np.min, np.max))
        part = cover[r0:r1 + 1, c0:c1 + 1]
        values, counts = np.unique(part[part > 0], return_counts=True)
        s["class"] = int(values[counts.argmax()]) if len(values) else 0
        s["built"] = float((part == BUILT).mean()) if part.size else 0.0
        s["trees"] = bool(np.isin(s["class"], TREES))


def merge_spots(spots):
    """One spot for each fire of a day: the strongest of those within SAME_FIRE (they come from several satellites)."""
    kept = []
    for s in sorted(spots, key=lambda s: -s["power"]):
        limit = SAME_FIRE if s["sensor"] == "VIIRS" else 100
        if not any(k["day"] == s["day"] and math.hypot(k["x"] - s["x"], k["y"] - s["y"]) < limit for k in kept):
            kept.append(s)
    return kept


def mark_factories(spots):
    for s in spots:
        near = {o["day"] for o in spots if math.hypot(o["x"] - s["x"], o["y"] - s["y"]) < FACTORY_PLACE}
        s["fixed"] = len(near) >= FACTORY_DAYS and s["built"] >= FACTORY_BUILT


def groups(spots):
    left, count = list(spots), 0
    while left:
        count, front = count + 1, [left.pop()]
        while front:
            s = front.pop()
            near = [o for o in left if math.hypot(o["x"] - s["x"], o["y"] - s["y"]) < CLUSTER]
            left = [o for o in left if o not in near]
            front += near
    return count


def hot_days(args, bbox, grid, cover):
    """Rows of the days with fires, {"checked": days with data, "missing": days without}."""
    first, last = (date.fromisoformat(d) for d in (args.start, args.end))
    spots, shares, since, checked = [], {}, None, set()
    if last >= date.today() - timedelta(days=9):
        progress(2, "điểm cháy của vệ tinh VIIRS")
        spots, since = read_viirs(bbox, first, last)
        if since is not None:
            spots = [s for s in spots if s["day"] >= since]
            checked |= {since + timedelta(days=i) for i in range((last - since).days + 1) if since + timedelta(days=i) >= first}
            log("OK", f"VIIRS (NASA FIRMS), từ {max(since, first):%d/%m/%Y}: {len(spots)} lần thấy lửa trong khu vực")
    until = min(last, since - timedelta(days=1)) if since else last
    if first <= until:
        progress(5, "điểm cháy của vệ tinh MODIS")
        older, shares = read_modis(bbox, first, until)
        checked |= set(shares)
        spots += older
        log("OK", f"MODIS, {len(shares)} ngày có số liệu: {len(older)} lần thấy lửa trong khu vực")
    missing = [first + timedelta(days=i) for i in range((last - first).days + 1) if first + timedelta(days=i) not in checked]
    if missing:
        log("WARN", f"{len(missing)} ngày chưa có số liệu điểm cháy ({missing[0]:%d/%m} đến {missing[-1]:%d/%m/%Y})")
    place_spots(spots, grid, cover)
    spots = merge_spots(spots)
    mark_factories(spots)
    rows = []
    for day in sorted({s["day"] for s in spots}):
        found = sorted((s for s in spots if s["day"] == day), key=lambda s: (s["fixed"], -s["power"]))
        fires = [s for s in found if not s["fixed"]]
        rows.append({"when": datetime(day.year, day.month, day.day, 23, 59, tzinfo=VN), "time": f"{day:%d/%m/%Y}",
                     "name": found[0]["sensor"], "visible": round(shares[day] * 100) if day in shares else None,
                     "spots": found, "fires": len(fires), "groups": groups(fires), "factories": len(found) - len(fires),
                     "forest_fires": sum(s["trees"] for s in fires), "power": max((s["power"] for s in fires), default=None),
                     "reason": "", "picture": ""})
    return rows, {"checked": len(checked), "missing": len(missing)}


# ----------------------------------------------------------------- burnt land
def clear_ground(scl, bands):
    """Pixels where the ground is seen. A burn is often classed as a cloud shadow: shadows count near clouds only."""
    small = (max(1, scl.shape[1] // 10), max(1, scl.shape[0] // 10))
    cloud = np.isin(scl, SCL_CLOUD).astype(np.uint8)
    near = cv2.dilate((cv2.resize(cloud.astype(np.float32), small, interpolation=cv2.INTER_AREA) > 0.3).astype(np.uint8),
                      cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (41, 41)))  # 2 km
    near = cv2.resize(near, scl.shape[::-1], interpolation=cv2.INTER_NEAREST)
    bad = cv2.dilate(cloud | ((scl == SCL_SHADOW) & (near > 0)).astype(np.uint8), np.ones((15, 15), np.uint8))
    return (bad == 0) & (scl > 1) & np.logical_and.reduce([b > 0 for b in bands])


def nbr(b8a, b12):
    return (b8a - b12) / np.maximum(b8a + b12, 1)


def burnt(b8a, b12, before, land, min_pixels):
    """(labels of the burnt zones, sizes in pixels), the largest first. `before`: b8a, nbr of the reference."""
    now = nbr(b8a, b12)
    drop = before.nbr - now
    # The near infrared falls too: a field that is only drier or has been harvested stays bright
    mask = land & (drop > DROP) & (now < MAX_NBR) & (b8a < 0.8 * before.b8a)
    mask = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    _, holes, stats, _ = cv2.connectedComponentsWithStats(1 - mask, connectivity=8)
    mask |= (stats[:, cv2.CC_STAT_AREA] < SMALL_HOLE)[holes].astype(np.uint8)
    mask &= land.astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=4)
    sizes = stats[:, cv2.CC_STAT_AREA].copy()
    sure = np.bincount(labels[drop > SURE_DROP], minlength=count)
    sizes[(sure < 0.2 * sizes) | (sizes < max(1, min_pixels))] = 0  # nowhere clearly burnt: a change of season
    sizes[0] = 0
    order = np.argsort(-sizes, kind="stable")
    order = order[sizes[order] > 0]
    rank = np.zeros(count, np.int32)
    rank[order] = np.arange(1, len(order) + 1)
    return rank[labels], sizes[order]


def cloudiness(items):
    return float(np.mean([i["properties"].get("eo:cloud_cover", 100) for i in items]))


def read_optical(items, grid, with_red=True):
    """(b8a, b12, b04 or None, clear), or None when most of the region is under clouds."""
    offsets = [pc.s2_offset(i, "sentinel-2-l2a") for i in items]
    scl, = sea.read_many(items, [("SCL", 20, "near")], grid)
    if (np.isin(scl, SCL_CLOUD) | (scl == 0)).mean() > 1 - MIN_CLEAR:
        return None
    names = ("B8A", "B12", "B04") if with_red else ("B8A", "B12")
    bands = sea.read_many(items, [(b, 20, "bilinear") for b in names], grid, offsets)
    return bands[0], bands[1], bands[2] if with_red else None, clear_ground(scl, bands[:2])


def reference_of(candidates, grid, land, step):
    """The last clear view of each pixel before the period, or None."""
    out, used = None, 0
    for when, items in candidates:
        step(f"ảnh trước khi cháy {when.astimezone(VN):%d/%m/%Y}")
        try:
            got = read_optical(items, grid, with_red=False)
        except Exception as e:
            log("WARN", f"Không đọc được ảnh {when:%d/%m/%Y}: {e}")
            continue
        if got is None:
            continue
        b8a, b12, _, clear = got
        if out is None:
            out = SimpleNamespace(b8a=np.zeros_like(b8a), nbr=np.zeros_like(b8a), seen=np.zeros(b8a.shape, bool))
        new = clear & ~out.seen
        out.b8a[new], out.nbr[new] = b8a[new], nbr(b8a, b12)[new]
        out.seen |= clear
        used += 1
        if np.count_nonzero(out.seen & land) > ENOUGH * np.count_nonzero(land):
            break
    if out is not None:
        out.count = used
    return out


def burnt_passes(args, bbox, grid, cover):
    start, end = (date.fromisoformat(d) for d in (args.start, args.end))

    def between(a, b):
        return [p for p in sea.find_passes("s2", bbox, str(a), str(b), 85) if flood.footprint(p[1], bbox) >= MIN_COVER]

    found = between(start, end + timedelta(days=1))
    if not found:
        log("WARN", "Không có ảnh Sentinel-2 đủ quang mây trong thời gian giám sát")
        return []
    kept = sorted(sorted(found, key=lambda p: cloudiness(p[1]))[:args.max_passes], key=lambda p: p[0])
    log("OK", f"Sentinel-2: {len(found)} lượt chụp ít mây" + (
        f", phân tích {len(kept)} lượt quang mây nhất" if len(kept) < len(found) else ""))
    before = between(start - timedelta(days=REFERENCE_DAYS), start)
    clearest = [p for p in before if cloudiness(p[1]) <= 40] or sorted(before, key=lambda p: cloudiness(p[1]))
    if clearest and cloudiness(clearest[0][1]) <= 40:
        clearest = clearest[::-1]  # the latest first
    clearest = clearest[:MAX_REFERENCES]
    land = (cover != WATER) & (cover != 0) & (cover != BUILT)
    if not args.crops:
        land &= cover != CROP
    whole = max(1, np.count_nonzero(land))
    total, done = len(clearest) + len(kept), 0

    def step(message):
        nonlocal done
        progress(15 + 83 * done / total, message)
        done += 1

    reference = reference_of(clearest, grid, land, step)
    problem = "" if reference is not None else "không có ảnh quang mây trước thời gian giám sát để so sánh"
    done = len(clearest)
    rows, earlier = [], None  # (pixels seen, pixels burnt) in the images so far
    for when, items in kept:
        local = when.astimezone(VN)
        step(f"ảnh {local:%d/%m/%Y}")
        row = {"when": local, "time": f"{local:%d/%m/%Y %H:%M}", "name": "Sentinel-2", "visible": 0, "reason": problem,
               "picture": "", "sizes": [], "labels": None, "classes": [], "forest": 0.0, "new": None}
        rows.append(row)
        if problem:
            continue
        try:
            got = read_optical(items, grid)
        except Exception as e:  # one unreadable image must not lose the others
            log("ERROR", f"Sentinel-2 {row['time']}: {e}")
            row["reason"] = UNREADABLE
            continue
        if got is None:
            row["reason"] = "nhiều mây"
            continue
        b8a, b12, b04, clear = got
        seen = clear & reference.seen & land
        row["visible"] = round(100 * np.count_nonzero(seen) / whole)
        if row["visible"] < 100 * MIN_CLEAR:
            row["reason"] = "nhiều mây"
            continue
        labels, sizes = burnt(b8a, b12, reference, seen, math.ceil(args.min_area / HECTARE))
        path = os.path.join(args.output, f"{local:%Y%m%d_%H%M}_Sentinel-2.tif")
        sea.write_picture(path, [np.where(b > 0, np.clip(b / top * 254, 0, 254) + 1, 0).astype(np.uint8)
                                 for b, top in ((b12, 4000), (b8a, 5000), (b04, 2500))], grid)
        mask = labels > 0
        row.update(picture=os.path.abspath(path), labels=labels, sizes=sizes,
                   classes=zone_classes(labels, cover, len(sizes)),
                   forest=np.count_nonzero(mask & np.isin(cover, TREES)) * HECTARE)
        if earlier is not None:
            row["new"] = np.count_nonzero(mask & earlier[0] & ~earlier[1]) * HECTARE
        earlier = (seen, mask) if earlier is None else (seen | earlier[0], mask | earlier[1])
        log("OK", f"Sentinel-2 {row['time']}: {sum(sizes) * HECTARE:.0f} ha đã cháy, {len(sizes)} vùng, "
                  f"quan sát được {row['visible']} %")
    return rows


def zone_classes(labels, cover, count):
    codes = np.array(sorted(PLACES))
    votes = np.array([np.bincount(labels[cover == c], minlength=count + 1)[1:] for c in codes]).reshape(len(codes), count)
    return [int(codes[i]) for i in votes.argmax(axis=0)] if count else []


# --------------------------------------------------------------------- output
def write_found(path, rows, grid):
    if os.path.exists(path):
        os.remove(path)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(path)
    layer = ds.CreateLayer("fire", grid.srs, ogr.wkbPolygon)
    for name, kind in (("luot", ogr.OFTInteger), ("ngay", ogr.OFTString), ("hang", ogr.OFTInteger), ("loai", ogr.OFTString),
                       ("dien_tich_ha", ogr.OFTReal), ("cong_suat_mw", ogr.OFTReal), ("tin_cay", ogr.OFTString),
                       ("co_dinh", ogr.OFTInteger)):
        layer.CreateField(ogr.FieldDefn(name, kind))

    def add(geometry, **values):
        f = ogr.Feature(layer.GetLayerDefn())
        f.SetGeometry(geometry)
        for key, value in values.items():
            f.SetField(key, value)
        layer.CreateFeature(f)

    layer.StartTransaction()
    for row in rows:
        for rank, s in enumerate(row.get("spots", ()), 1):
            ring = ogr.Geometry(ogr.wkbLinearRing)
            for p in (*s["corners"], s["corners"][0]):
                ring.AddPoint_2D(*p)
            square = ogr.Geometry(ogr.wkbPolygon)
            square.AddGeometry(ring)
            place = PLACES.get(s["class"])
            kind = "Nguồn nhiệt cố định (nghi nhà máy)" if s["fixed"] else "Điểm cháy" + (f" ({place})" if place else "")
            add(square, luot=row["index"], ngay=f"{row['time']} {s['time']}".strip(), hang=rank, loai=kind,
                cong_suat_mw=round(s["power"], 1), tin_cay=s["sure"], co_dinh=int(s["fixed"]))
        if len(row.get("sizes", ())):
            for rank, outline in outlines_of(row["labels"], grid):
                add(outline, luot=row["index"], ngay=row["time"], hang=rank, co_dinh=0,
                    loai=f"Vùng đã cháy ({PLACES[row['classes'][rank - 1]]})",
                    dien_tich_ha=round(float(row["sizes"][rank - 1]) * HECTARE, 1))
    layer.CommitTransaction()
    ds = None


def outlines_of(labels, grid):
    """[(label, polygon)], the largest zone first."""
    raster = gdal.GetDriverByName("MEM").Create("", grid.width, grid.height, 1, gdal.GDT_Int32)
    raster.SetGeoTransform(grid.transform)
    raster.SetProjection(grid.wkt)
    band = raster.GetRasterBand(1)
    band.WriteArray(labels)
    shapes = ogr.GetDriverByName("MEM").CreateDataSource("")
    layer = shapes.CreateLayer("zones", grid.srs, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("hang", ogr.OFTInteger))
    gdal.Polygonize(band, band, layer, 0)
    return sorted(((f.GetField(0), f.GetGeometryRef().Clone()) for f in layer), key=lambda pair: pair[0])


def run(args):
    bbox = pc.parse_region(args.region)
    grid = sea.make_grid(bbox)
    grid.scale = SCALE
    if max(grid.width, grid.height) > MAX_SIDE:
        raise RuntimeError(f"Khu vực quá lớn: tối đa {MAX_SIDE * SCALE // 1000} km mỗi chiều")
    if (date.fromisoformat(args.end) - date.fromisoformat(args.start)).days >= MAX_DAYS:
        raise RuntimeError("Thời gian giám sát quá dài: tối đa một năm")
    os.makedirs(args.output, exist_ok=True)
    progress(0, "lớp phủ mặt đất")
    cover = sea.land_cover(bbox, grid)
    if not ((cover != WATER) & (cover != 0)).any():
        raise RuntimeError("Khu vực không có đất liền")

    rows, days, problems = [], {"checked": 0, "missing": 0}, []
    sources = args.sources.split(",")
    if "spots" in sources:
        try:
            rows, days = hot_days(args, bbox, grid, cover)
        except Exception as e:  # the images may still answer
            problems.append(str(e))
            log("ERROR", f"Điểm cháy: {e}")
        if rows:
            progress(10, "nền địa hình")
            background = os.path.abspath(os.path.join(args.output, "nen.tif"))
            terrain.write_background(background, flood.heights(bbox, grid), grid, cover == WATER)
            for row in rows:
                row["picture"] = background
    if "burnt" in sources:
        try:
            rows += burnt_passes(args, bbox, grid, cover)
        except Exception as e:
            problems.append(str(e))
            log("ERROR", f"Ảnh Sentinel-2: {e}")
    if problems and (len(problems) == len(sources) or all(r["reason"] for r in rows)):
        raise RuntimeError(problems[-1])
    rows.sort(key=lambda r: r["when"])
    for index, row in enumerate(rows, 1):
        row["index"] = index

    found_path = os.path.join(args.output, "fire.gpkg")
    write_found(found_path, rows, grid)
    table = []
    for r in rows:
        spots = "spots" in r
        table.append({
            "index": r["index"], "time": r["time"], "sensor": r["name"], "visible": r["visible"], "reason": r["reason"],
            "fires": r["fires"] if spots else None, "groups": r["groups"] if spots else None,
            "forest_fires": r["forest_fires"] if spots else None, "factories": r["factories"] if spots else 0,
            "power_mw": round(r["power"], 1) if spots and r["power"] is not None else None,
            "burnt_ha": None if spots else round(float(sum(r["sizes"])) * HECTARE),
            "forest_ha": None if spots else round(r["forest"]), "zones": None if spots else len(r["sizes"]),
            "new_ha": None if spots or r["new"] is None else round(r["new"]), "picture": r["picture"]})
    if table:
        with open(os.path.join(args.output, "rows.csv"), "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, table[0].keys())
            writer.writeheader()
            writer.writerows(table)
    summary = {"region": args.region, "start": args.start, "end": args.end, "min_area_ha": args.min_area,
               "crops": bool(args.crops), "sources": sources, "days_checked": days["checked"],
               "days_missing": days["missing"], "problems": problems, "fires": os.path.abspath(found_path), "passes": table}
    summary_path = os.path.abspath(os.path.join(args.output, "summary.json"))
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    progress(100, "Xong")
    result(output=os.path.abspath(args.output), summary=summary_path)


def main():
    parser = argparse.ArgumentParser(description="Fire monitoring on free satellite data")
    parser.add_argument("--region", required=True, help="minLon,minLat,maxLon,maxLat (WGS 84)")
    parser.add_argument("--start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD (included)")
    parser.add_argument("--sources", default="spots,burnt", help="spots (VIIRS, MODIS), burnt (Sentinel-2)")
    parser.add_argument("--max_passes", type=int, default=6, help="Sentinel-2 images analysed in the period")
    parser.add_argument("--min_area", type=float, default=2, help="Smaller burnt zones are left out (hectares)")
    parser.add_argument("--crops", action="store_true", help="Burnt zones on cropland too")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    sea.configure_network()
    try:
        run(args)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
