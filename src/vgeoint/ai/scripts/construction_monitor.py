#!/usr/bin/env python3
"""Giám sát công trình mới: ground cleared for building, new roads, filled water, from free Sentinel-2 images.

The images of the year before the period tell what the ground was; those of the period are followed in time. A pixel is
new when it was green (or water) and has since stayed bare or built in every clear view up to the last one. A field, or
ground already bare at times in the year before, must stay so for longer than a season.
Runs with the GUI environment (GDAL, numpy, OpenCV), on the CPU.

Output folder: construction.gpkg (layer `construction`: zones, field `luot` = row of the table), <date>_Sentinel-2.tif
(natural colours), rows.csv, summary.json.
"""

import argparse
import csv
import json
import math
import os
import sys
from datetime import date, timedelta

import cv2
import numpy as np
from osgeo import ogr

try:
    from vgeoint.ai.scripts import fire_monitor as fire
    from vgeoint.ai.scripts import flood_monitor as flood
    from vgeoint.ai.scripts import free_imagery_download as pc
    from vgeoint.ai.scripts import sea_monitor as sea
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import fire_monitor as fire
    import flood_monitor as flood
    import free_imagery_download as pc
    import sea_monitor as sea

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

log = pc.log
SCALE, HECTARE = sea.SCALE, flood.HECTARE
MAX_SIDE = 3000  # pixels (30 km)
MIN_DAYS, MAX_DAYS = 60, 732
REFERENCE_DAYS, REFERENCES = 365, 7  # the year before the period, and the images taken from it
MAX_CLOUD, MIN_COVER, MIN_CLEAR = 60, 0.2, 0.15
UNREADABLE = "không đọc được ảnh"
# -- what a pixel is, from reflectances (x 10000)
GREEN, GREEN_AGAIN, BARE_NDVI = 0.5, 0.42, 0.3  # NDVI
BARE_RED, BARE_SWIR = 700, 1100  # burnt land and wet soil are darker
WATER_SWIR = 500
# -- how long it must have stayed bare
VIEWS = 2
SEASON_VIEWS, SEASON_DAYS = 3, 110  # of a field
FILL_VIEWS, FILL_DAYS = 2, 60  # of water: a pond can be emptied for some weeks
ROAD_LENGTH, ROAD_WIDTH = 400, 80  # metres


def choose(passes, count, start, end):
    """The least cloudy pass of each of `count` equal parts of the period."""
    length = max(1, (end - start).days) / count
    parts = {}
    for p in passes:
        part = min(count - 1, int((p[0].date() - start).days / length))
        if part not in parts or fire.cloudiness(p[1]) < fire.cloudiness(parts[part][1]):
            parts[part] = p
    return [parts[k] for k in sorted(parts)]


def read(items, grid, colours):
    """((red, near infrared, short-wave infrared, clear), [red, green, blue] or None), or None when nearly all is under
    clouds."""
    offsets = [pc.s2_offset(i, "sentinel-2-l2a") for i in items]
    scl, = sea.read_many(items, [("SCL", 20, "near")], grid)
    if (np.isin(scl, fire.SCL_CLOUD) | (scl == 0)).mean() > 1 - MIN_CLEAR:
        return None
    more = [("B03", 10, "near"), ("B02", 10, "near")] if colours else []
    red, nir, swir, *others = sea.read_many(
        items, [("B04", 10, "near"), ("B08", 10, "near"), ("B11", 20, "bilinear"), *more], grid, offsets)
    return (red, nir, swir, fire.clear_ground(scl, [red, nir, swir])), [red, *others] if colours else None


class History:
    """What each pixel has been, image after image."""

    def __init__(self, shape):
        self.days = []
        self.references = None  # number of images before the period
        self.first = np.full(shape, -1, np.int16)  # image at which it became bare, and has stayed so
        self.last = np.zeros(shape, np.int16)
        self.views = np.zeros(shape, np.uint8)  # clear views since then
        self.green = np.zeros(shape, bool)  # seen green before the period
        self.seasonal = np.zeros(shape, bool)  # bare, then green again, before the period
        self.wet, self.seen = np.ones(shape, bool), np.zeros(shape, bool)  # only water before the period

    def add(self, day, red, nir, swir, clear):
        index = len(self.days)
        self.days.append(day)
        ndvi = (nir - red) / np.maximum(nir + red, 1)
        water = clear & (swir < WATER_SWIR) & (ndvi < BARE_NDVI)
        bare = clear & (ndvi < BARE_NDVI) & (red > BARE_RED) & (swir > BARE_SWIR)
        over = (clear & (ndvi > GREEN_AGAIN)) | water
        if self.references is None:
            self.green |= clear & (ndvi > GREEN)
            self.seasonal |= over & (self.first >= 0)
            self.wet &= water | ~clear
            self.seen |= clear
        self.first[over] = -1
        self.views[over] = 0
        self.first[bare & (self.first < 0)] = index
        self.last[bare] = index
        self.views[bare] += 1

    def start_period(self):
        self.references = len(self.days)

    def new_ground(self, fields):
        """(mask, mask of what was water)."""
        days = np.array([d.toordinal() for d in self.days], np.int32)
        began = self.first >= self.references
        lasted = np.where(began, days[self.last] - days[np.maximum(self.first, 0)], 0)
        green = self.green & (self.views >= VIEWS) & (~(self.seasonal | fields) | (
            (self.views >= SEASON_VIEWS) & (lasted >= SEASON_DAYS)))
        filled = self.seen & self.wet & (self.views >= FILL_VIEWS) & (lasted >= FILL_DAYS)
        return began & (green | filled), began & filled


def clean(mask, min_pixels):
    """(labels, sizes), the largest first. Lines two pixels wide are kept: roads."""
    kept = mask & (cv2.boxFilter(mask.astype(np.float32), -1, (5, 5)) >= 0.32)
    kept = cv2.morphologyEx(kept.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(kept, connectivity=8)
    sizes = stats[:, cv2.CC_STAT_AREA].copy()
    sizes[0] = 0
    sizes[sizes < max(1, min_pixels)] = 0
    order = np.argsort(-sizes, kind="stable")
    order = order[sizes[order] > 0]
    rank = np.zeros(count, np.int32)
    rank[order] = np.arange(1, len(order) + 1)
    return rank[labels], sizes[order]


def describe(labels, count, history, filled, cover):
    """[(kind, former cover, image at which it appeared)] of each zone."""
    out = []
    padded = np.pad(labels > 0, 1).astype(np.uint8)
    width = 2 * cv2.distanceTransform(padded, cv2.DIST_L2, 5)[1:-1, 1:-1]
    flat = labels.ravel()
    where = np.flatnonzero(flat)
    where = where[np.argsort(flat[where], kind="stable")]
    parts = np.split(where, np.flatnonzero(np.diff(flat[where])) + 1) if count else []
    first, fill, classes, widths = history.first.ravel(), filled.ravel(), cover.ravel(), width.ravel()
    for pixels in parts:
        known = first[pixels]
        known = known[known >= history.references]
        appeared = int(np.percentile(known, 20, method="lower"))
        across = max(1.0, float(np.percentile(widths[pixels], 95)))
        values, votes = np.unique(classes[pixels], return_counts=True)
        former = int(values[votes.argmax()])
        length = len(pixels) / across
        rows, columns = np.divmod(pixels, labels.shape[1])
        reach = float(np.hypot(np.ptp(rows), np.ptp(columns)))  # a ragged field is narrow too, but does not reach far
        if fill[pixels].mean() > 0.5:
            kind = "San lấp mặt nước"
        elif reach * SCALE >= ROAD_LENGTH and across * SCALE <= ROAD_WIDTH and reach > max(5 * across, 0.6 * length):
            kind = "Nghi đường mới"
        else:
            kind = "Nghi công trình mới, san ủi đất"
        out.append((kind, former, appeared))
    return out


def write_colours(row, bands, grid, folder):
    path = os.path.join(folder, f"{row['when']:%Y%m%d_%H%M}_Sentinel-2.tif")
    sea.write_picture(path, [np.where(b > 0, np.clip(b / 2600, 0, 1) ** 0.8 * 254 + 1, 0).astype(np.uint8) for b in bands],
                      grid)
    row["picture"] = os.path.abspath(path)


def row_of(when, reason=""):
    local = when.astimezone(fire.VN)
    return {"when": local, "time": f"{local:%d/%m/%Y %H:%M}", "visible": 0, "reason": reason, "picture": "", "before": False,
            "image": None, "labels": None, "sizes": [], "zones": []}


def follow(args, bbox, grid, cover):
    start, end = (date.fromisoformat(d) for d in (args.start, args.end))

    def between(a, b):
        return [p for p in sea.find_passes("s2", bbox, str(a), str(b), MAX_CLOUD) if flood.footprint(p[1], bbox) >= MIN_COVER]

    before_start = start - timedelta(days=REFERENCE_DAYS)
    references = choose(between(before_start, start), REFERENCES, before_start, start)
    found = between(start, end + timedelta(days=1))
    chosen = choose(found, args.max_passes, start, end + timedelta(days=1))
    if not references:
        raise RuntimeError("Không có ảnh Sentinel-2 ít mây trong một năm trước thời gian giám sát để so sánh")
    if len(chosen) < VIEWS:
        raise RuntimeError("Cần ít nhất 2 ảnh Sentinel-2 ít mây trong thời gian giám sát. Hãy chọn khoảng thời gian dài hơn")
    log("OK", f"Sentinel-2: {len(references)} ảnh của năm trước để so sánh, {len(chosen)} ảnh trong thời gian giám sát "
              f"(trên {len(found)} lượt chụp ít mây)")
    land = np.count_nonzero(cover != 0) or 1
    history = History((grid.height, grid.width))
    rows, last_reference = [], None
    total = len(references) + len(chosen)
    for n, (when, items) in enumerate([*references, *chosen]):
        if n == len(references):
            if not history.days:
                raise RuntimeError("Không đọc được ảnh nào của năm trước để so sánh. Hãy kiểm tra kết nối Internet")
            history.start_period()
        row = row_of(when)
        progress(3 + 92 * n / total, f"ảnh {row['time'][:10]}")
        try:
            got = read(items, grid, colours=n >= len(references))
        except Exception as e:  # one unreadable image must not lose the others
            log("ERROR" if n >= len(references) else "WARN", f"Sentinel-2 {row['time']}: {e}")
            got, row["reason"] = None, UNREADABLE
        if got is None:
            row["reason"] = row["reason"] or "nhiều mây"
        else:
            values, bands = got
            clear = values[3]
            row["visible"] = round(100 * np.count_nonzero(clear & (cover != 0)) / land)
            if row["visible"] < 100 * MIN_CLEAR:
                row["reason"] = "nhiều mây"
            else:
                row["image"] = len(history.days)
                history.add(row["when"].date(), *values)
        if n < len(references):
            if not row["reason"] and (last_reference is None or row["visible"] >= last_reference[0]["visible"] - 15):
                last_reference = row, items  # the latest of the clear ones, to look at
            continue
        rows.append(row)
        if not row["reason"]:
            write_colours(row, bands, grid, args.output)
    if sum(not r["reason"] for r in rows) < VIEWS:
        raise RuntimeError("Không đủ ảnh đọc được và ít mây trong thời gian giám sát (cần ít nhất 2)")
    if last_reference is not None:
        row, items = last_reference
        try:
            offsets = [pc.s2_offset(i, "sentinel-2-l2a") for i in items]
            write_colours(row, sea.read_many(items, [(b, 10, "near") for b in ("B04", "B03", "B02")], grid, offsets), grid,
                          args.output)
        except Exception as e:  # only the picture is lost
            log("WARN", f"Không tải được ảnh màu {row['time']}: {e}")
        row["before"] = True
        rows.insert(0, row)
    measure(rows, history, cover, args)
    return rows


def measure(rows, history, cover, args):
    """The zones as they stood at each image: a pixel counts from the image where it became bare for good."""
    mask, filled = history.new_ground(cover == fire.CROP)
    if not args.crops:
        mask &= cover != fire.CROP
    smallest = math.ceil(args.min_area / HECTARE)
    final, _ = clean(mask, smallest)
    earlier = 0.0
    for row in rows:
        if row["image"] is None or row["before"]:
            continue
        # Pixels added by the cleaning have no date of their own: they come with their neighbours
        part = (final > 0) & (history.first <= row["image"]) & (history.first >= history.references)
        row["labels"], row["sizes"] = clean(part, smallest)
        row["zones"] = describe(row["labels"], len(row["sizes"]), history, filled, cover)
        area = float(sum(row["sizes"])) * HECTARE
        row["new"], earlier = area - earlier, area
        log("OK", f"Sentinel-2 {row['time']}: {area:.1f} ha công trình mới, {len(row['sizes'])} vùng, "
                  f"quan sát được {row['visible']} %")
    days = {r["image"]: r["time"][:10] for r in rows}
    for row in rows:
        row["zones"] = [(kind, former, days.get(at, f"{history.days[at]:%d/%m/%Y}")) for kind, former, at in row["zones"]]


def write_zones(path, rows, grid):
    if os.path.exists(path):
        os.remove(path)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(path)
    layer = ds.CreateLayer("construction", grid.srs, ogr.wkbPolygon)
    for name, kind in (("luot", ogr.OFTInteger), ("ngay", ogr.OFTString), ("hang", ogr.OFTInteger), ("loai", ogr.OFTString),
                       ("dien_tich_ha", ogr.OFTReal), ("xuat_hien", ogr.OFTString), ("truoc_day", ogr.OFTString)):
        layer.CreateField(ogr.FieldDefn(name, kind))
    layer.StartTransaction()
    for row in rows:
        if not len(row["sizes"]):
            continue
        shapes = {}
        for rank, outline in fire.outlines_of(row["labels"], grid):  # parts touching at a corner are one zone
            shapes.setdefault(rank, ogr.Geometry(ogr.wkbMultiPolygon)).AddGeometry(outline)
        for rank, shape in shapes.items():
            kind, former, appeared = row["zones"][rank - 1]
            f = ogr.Feature(layer.GetLayerDefn())
            f.SetGeometry(shape if shape.GetGeometryCount() > 1 else shape.GetGeometryRef(0))
            for key, value in (("luot", row["index"]), ("ngay", row["time"]), ("hang", rank), ("loai", kind),
                               ("dien_tich_ha", round(float(row["sizes"][rank - 1]) * HECTARE, 1)),
                               ("xuat_hien", appeared), ("truoc_day", fire.PLACES.get(former, ""))):
                f.SetField(key, value)
            layer.CreateFeature(f)
    layer.CommitTransaction()
    ds = None


def run(args):
    bbox = pc.parse_region(args.region)
    grid = sea.make_grid(bbox)
    if max(grid.width, grid.height) > MAX_SIDE:
        raise RuntimeError(f"Khu vực quá lớn: tối đa {MAX_SIDE * SCALE // 1000} km mỗi chiều")
    days = (date.fromisoformat(args.end) - date.fromisoformat(args.start)).days
    if not MIN_DAYS <= days <= MAX_DAYS:
        raise RuntimeError("Thời gian giám sát phải từ 2 tháng đến 2 năm")
    os.makedirs(args.output, exist_ok=True)
    progress(0, "lớp phủ mặt đất")
    cover = sea.land_cover(bbox, grid)
    rows = follow(args, bbox, grid, cover)
    for index, row in enumerate(rows, 1):
        row["index"] = index
    path = os.path.join(args.output, "construction.gpkg")
    write_zones(path, rows, grid)
    table = []
    for r in rows:
        kinds = [z[0] for z in r["zones"]]
        table.append({
            "index": r["index"], "time": r["time"], "sensor": "Sentinel-2", "visible": r["visible"], "reason": r["reason"],
            "before": r["before"], "new_ha": round(float(sum(r["sizes"])) * HECTARE, 1),
            "added_ha": None if r["before"] or r["reason"] else round(r["new"], 1), "zones": len(kinds),
            "roads": kinds.count("Nghi đường mới"), "filled": kinds.count("San lấp mặt nước"), "picture": r["picture"]})
    with open(os.path.join(args.output, "rows.csv"), "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, table[0].keys())
        writer.writeheader()
        writer.writerows(table)
    summary = {"region": args.region, "start": args.start, "end": args.end, "min_area_ha": args.min_area,
               "crops": bool(args.crops), "constructions": os.path.abspath(path), "passes": table}
    summary_path = os.path.abspath(os.path.join(args.output, "summary.json"))
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    progress(100, "Xong")
    result(output=os.path.abspath(args.output), summary=summary_path)


def main():
    parser = argparse.ArgumentParser(description="New constructions on free Sentinel-2 images")
    parser.add_argument("--region", required=True, help="minLon,minLat,maxLon,maxLat (WGS 84)")
    parser.add_argument("--start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD (included)")
    parser.add_argument("--max_passes", type=int, default=12, help="Images analysed in the period")
    parser.add_argument("--min_area", type=float, default=0.5, help="Smaller zones are left out (hectares)")
    parser.add_argument("--crops", action="store_true", help="Zones on cropland too")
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
