#!/usr/bin/env python3
"""Giám sát ngập lụt: flooded land in a region over a period, on the free Sentinel-1 radar images.

Every radar pass of the period is compared with passes of the same orbit (same view) taken in a dry period: flooded is
the land that has turned into smooth water, dark in VV and VH, since then. Water that was already there (rivers, lakes,
ponds, paddies under water in the dry period) is left out. Runs with the GUI environment (GDAL, numpy, OpenCV), on the
CPU, without an account. Radar does not see the water between houses and under trees: there the flood is missed.

Output folder: <date>_Sentinel-1.tif (8-bit picture of each pass), flood.gpkg (flooded zones of all the passes, field
`luot` = pass, `hang` = rank by area), passes.csv, summary.json.
"""

import argparse
import csv
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import cv2
import numpy as np
from osgeo import gdal, ogr

try:
    from vgeoint.ai.scripts import free_imagery_download as pc
    from vgeoint.ai.scripts import sea_monitor as sea
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import free_imagery_download as pc
    import sea_monitor as sea

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

log = pc.log
SCALE = sea.SCALE
HECTARE = SCALE * SCALE / 1e4  # of a pixel
MAX_SIDE = 5000  # pixels (50 km): several images are in memory at once
MAX_REFERENCES = 3  # dry passes per orbit
MIN_COVER = 0.2  # share of the region inside the image
MAX_SLOPE = 5  # degrees: steeper ground is dark from the radar's shadow, and holds no flood
MIN_DROP = 3  # dB, mean of VV and VH, against the dry passes
# Water is told by a threshold taken from the permanent water of the same image (wind makes it brighter), within limits
VH_LIMITS, VV_LIMITS = (-21.0, -18.0), (-15.0, -10.5)
DEFAULT_THRESHOLDS = (-20.0, -13.0)  # VH, VV: when the region has hardly any permanent water
MIN_WATER = 5000  # pixels
SMALL_HOLE = 50  # pixels (0.5 ha): speckle, a dyke or a few trees inside a flooded zone are counted with it
WATER, BUILT, CROP = 80, 50, 40  # classes of WorldCover
CLASSES = {10: "Đất có cây ngập nước", 20: "Đất cây bụi ngập nước", 30: "Đồng cỏ ngập nước",
           CROP: "Đất canh tác ngập nước", BUILT: "Đất xây dựng ngập nước", 60: "Đất trống ngập nước",
           90: "Vùng trũng ngập nước", 95: "Rừng ngập mặn"}
OTHER = "Vùng ngập nước"
UNREADABLE = "không đọc được ảnh"


# ------------------------------------------------------------------- analysis
def to_db(band):
    """Mean of 5 x 5 pixels (speckle) in dB, without the pixels that have no data."""
    valid = (band > 0).astype(np.float32)
    mean = cv2.blur(np.where(valid > 0, band, 0).astype(np.float32), (5, 5)) / np.maximum(cv2.blur(valid, (5, 5)), 1e-6)
    return 10 * np.log10(np.maximum(mean, 1e-5))


def slope_of(dem):
    """Degrees, from heights in metres on the grid."""
    smooth = cv2.GaussianBlur(dem.astype(np.float32), (0, 0), 3)
    dx, dy = (cv2.Sobel(smooth, cv2.CV_32F, *axes, scale=1 / (8 * SCALE)) for axes in ((1, 0), (0, 1)))
    return np.degrees(np.arctan(np.hypot(dx, dy)))


def thresholds(vv, vh, water):
    """(VH, VV) in dB under which a pixel is water. `water`: permanent water seen by the image, away from the banks."""
    if np.count_nonzero(water) < MIN_WATER:
        return DEFAULT_THRESHOLDS
    return (float(np.clip(np.percentile(vh[water], 90), *VH_LIMITS)),
            float(np.clip(np.percentile(vv[water], 95) + 0.5, *VV_LIMITS)))


def water_of(vv, vh, water):
    limit_vh, limit_vv = thresholds(vv, vh, water)
    return (vh < limit_vh) & (vv < limit_vv)


def flooded(vv, vh, reference, land, core, min_pixels):
    """(labels of the flooded zones, their sizes in pixels): label 0 = not flooded."""
    drop = (reference.vv - vv) + (reference.vh - vh)
    mask = land & water_of(vv, vh, core) & ~reference.water & (drop > 2 * MIN_DROP)
    mask = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    _, holes, stats, _ = cv2.connectedComponentsWithStats(1 - mask, connectivity=8)
    mask |= (stats[:, cv2.CC_STAT_AREA] < SMALL_HOLE)[holes].astype(np.uint8)
    mask &= (land & ~reference.water).astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=4)
    sizes = stats[:, cv2.CC_STAT_AREA].copy()
    sizes[0] = 0
    order = np.argsort(-sizes, kind="stable")
    order = order[sizes[order] >= max(1, min_pixels)]
    rank = np.zeros(len(sizes), np.int32)  # 1 = the largest zone
    rank[order] = np.arange(1, len(order) + 1)
    return rank[labels], sizes[order]


def make_reference(images, core):
    """What the dry passes [(vv, vh, seen)] show: median, water, and the part seen by all of them."""
    best = max(np.count_nonzero(seen) for _, _, seen in images)
    images = [i for i in images if np.count_nonzero(i[2]) >= 0.9 * best]  # a truncated pass would hide the rest
    seen = np.logical_and.reduce([i[2] for i in images])
    votes = np.zeros(seen.shape, np.uint8)
    for vv, vh, _ in images:
        votes += water_of(vv, vh, core & seen)
    vv, vh = (np.median([i[k] for i in images], axis=0).astype(np.float32) if len(images) > 1 else images[0][k]
              for k in (0, 1))
    return SimpleNamespace(vv=vv, vh=vh, water=votes * 2 >= len(images), seen=seen, count=len(images))


def orbit_of(items):
    return tuple(items[0]["properties"].get(k) for k in ("sat:relative_orbit", "sat:orbit_state"))


def footprint(items, bbox):
    """Share of the region inside the scenes, from their outlines (before anything is downloaded)."""
    x0, y0, x1, y1 = bbox
    region = ogr.CreateGeometryFromWkt(f"POLYGON(({x0} {y0},{x1} {y0},{x1} {y1},{x0} {y1},{x0} {y0}))")
    covered = ogr.Geometry(ogr.wkbPolygon)
    for item in items:
        outline = ogr.CreateGeometryFromJson(json.dumps(item["geometry"])) if item.get("geometry") else None
        if outline is None:
            return 1.0
        covered = covered.Union(outline.Buffer(0))
    return covered.Intersection(region).GetArea() / region.GetArea()


def read_pass(items, grid):
    """(vv, vh, seen, picture): dB, and the 8-bit picture of VV."""
    vv, vh = sea.read_many(items, [("vv", SCALE, "bilinear"), ("vh", SCALE, "bilinear")], grid)
    seen = (vv > 0) & (vh > 0)
    vv, vh = to_db(vv), to_db(vh)
    return vv, vh, seen, np.where(seen, np.clip((vv + 22) / 20 * 254, 0, 254) + 1, 0).astype(np.uint8)


def heights(bbox, grid):
    items, _ = pc.search(SimpleNamespace(collection="cop-dem-glo-30", start=None, end=None, platform=None,
                                         max_cloud=None), bbox, 50)
    return join_tiles(sea.read_many(items, [("data", 30, "bilinear")], grid)[0])


def join_tiles(dem):
    """Fills the line without data between two tiles, which would look like a trench; the sea (wide) stays 0."""
    return np.where(dem == 0, cv2.morphologyEx(dem, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8)), dem)


# ---------------------------------------------------------------------- output
def write_zones(path, passes, grid):
    if os.path.exists(path):
        os.remove(path)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(path)
    layer = ds.CreateLayer("flood", grid.srs, ogr.wkbPolygon)
    for name, kind in (("luot", ogr.OFTInteger), ("ngay", ogr.OFTString), ("hang", ogr.OFTInteger),
                       ("loai", ogr.OFTString), ("dien_tich_ha", ogr.OFTReal)):
        layer.CreateField(ogr.FieldDefn(name, kind))
    memory = gdal.GetDriverByName("MEM")
    for p in passes:
        if not len(p["sizes"]):
            continue
        raster = memory.Create("", grid.width, grid.height, 1, gdal.GDT_Int32)
        raster.SetGeoTransform(grid.transform)
        raster.SetProjection(grid.wkt)
        band = raster.GetRasterBand(1)
        band.WriteArray(p["labels"])
        shapes = ogr.GetDriverByName("MEM").CreateDataSource("")
        outlines = shapes.CreateLayer("zones", grid.srs, ogr.wkbPolygon)
        outlines.CreateField(ogr.FieldDefn("hang", ogr.OFTInteger))
        gdal.Polygonize(band, band, outlines, 0)  # the band is its own mask: 0 is left out
        layer.StartTransaction()
        for outline in sorted(outlines, key=lambda o: o.GetField(0)):  # the largest first, as in the report
            rank = outline.GetField(0)
            f = ogr.Feature(layer.GetLayerDefn())
            f.SetGeometry(outline.GetGeometryRef())
            for key, value in (("luot", p["index"]), ("ngay", p["time"]), ("hang", rank),
                               ("loai", CLASSES.get(p["classes"][rank - 1], OTHER)),
                               ("dien_tich_ha", round(float(p["sizes"][rank - 1]) * HECTARE, 1))):
                f.SetField(key, value)
            layer.CreateFeature(f)
        layer.CommitTransaction()
    ds = None


def zone_classes(labels, cover, count):
    """Most frequent class of WorldCover in each zone."""
    codes = np.array(sorted(CLASSES))
    votes = np.array([np.bincount(labels[cover == c], minlength=count + 1)[1:] for c in codes]).reshape(len(codes), count)
    return [int(codes[i]) for i in votes.argmax(axis=0)] if count else []


def compare(passes):
    """`change` in hectares against the previous usable pass, on the ground seen by both."""
    last = None
    for p in passes:
        p["change"] = None
        if p["reason"]:
            continue
        if last is not None:
            both = p["seen"] & last["seen"]
            if np.count_nonzero(both) >= 0.5 * min(np.count_nonzero(p["seen"]), np.count_nonzero(last["seen"])):
                p["change"] = (np.count_nonzero(p["labels"][both]) - np.count_nonzero(last["labels"][both])) * HECTARE
        last = p


# ------------------------------------------------------------------------ run
def analyse_orbit(args, chosen, references, grid, scene, step):
    """The passes of one orbit [(index, when, items)], with its dry passes [(when, items)]."""
    passes, reference = [], None
    problem = "" if references else "không có ảnh cùng quỹ đạo trong thời gian khô để so sánh"
    images = []
    for when, items in references:
        step(f"ảnh lúc khô {when.astimezone(timezone(timedelta(hours=7))):%d/%m/%Y}")
        try:
            images.append(read_pass(items, grid)[:3])
        except Exception as e:
            log("WARN", f"Không đọc được ảnh lúc khô {when:%d/%m/%Y}: {e}")
    if images:
        reference = make_reference(images, scene.core)
    elif references:
        problem = "không đọc được ảnh lúc khô"
    del images
    for index, when, items in chosen:
        local = when.astimezone(timezone(timedelta(hours=7)))
        step(f"ảnh {local:%d/%m/%Y}")
        p = {"index": index, "name": "Sentinel-1", "time": f"{local:%d/%m/%Y %H:%M}", "picture": "", "visible": 0.0,
             "reason": problem, "labels": None, "sizes": [], "classes": [], "seen": None, "crop": 0.0, "built": 0.0,
             "wet_before": 0.0, "references": reference.count if reference else 0}
        passes.append(p)
        if problem:
            continue
        try:
            vv, vh, seen, picture = read_pass(items, grid)
        except Exception as e:  # one unreadable image must not lose the others
            log("ERROR", f"Sentinel-1 {p['time']}: {e}")
            p["reason"] = UNREADABLE
            continue
        seen &= reference.seen
        p["visible"] = np.count_nonzero(seen & scene.dry_land) / max(1, np.count_nonzero(scene.dry_land))
        if p["visible"] < MIN_COVER:
            p["reason"] = "ảnh chỉ phủ một phần nhỏ khu vực"
            continue
        path = os.path.join(args.output, f"{local:%Y%m%d_%H%M}_Sentinel-1.tif")
        sea.write_picture(path, [picture], grid)
        land = scene.land & seen
        labels, sizes = flooded(vv, vh, reference, land, scene.core & seen, math.ceil(args.min_area / HECTARE))
        wet = labels > 0
        p.update(picture=os.path.abspath(path), labels=labels, sizes=sizes, seen=seen,
                 classes=zone_classes(labels, scene.cover, len(sizes)),
                 crop=np.count_nonzero(wet & (scene.cover == CROP)) * HECTARE,
                 built=np.count_nonzero(wet & (scene.cover == BUILT)) * HECTARE,
                 wet_before=np.count_nonzero(reference.water & land) * HECTARE)
        log("OK", f"Sentinel-1 {p['time']}: ngập {sum(sizes) * HECTARE:.0f} ha, {len(sizes)} vùng, "
                  f"quan sát được {p['visible'] * 100:.0f} %")
    return passes


def run(args):
    bbox = pc.parse_region(args.region)
    grid = sea.make_grid(bbox)
    if max(grid.width, grid.height) > MAX_SIDE:
        raise RuntimeError(f"Khu vực quá lớn: tối đa {MAX_SIDE * SCALE // 1000} km mỗi chiều")
    os.makedirs(args.output, exist_ok=True)

    def passes_between(start, end):  # `end` is included
        after = (datetime.strptime(end, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
        every = sea.find_passes("s1", bbox, start, after)
        return [d for d in every if footprint(d[1], bbox) >= MIN_COVER], len(every)

    found, every = passes_between(args.start, args.end)
    if every > len(found):
        log("INFO", f"Bỏ {every - len(found)} lượt chụp chỉ phủ một phần nhỏ khu vực")
    if not found:
        raise RuntimeError("Không có ảnh Sentinel-1 nào trong khu vực và thời gian giám sát")
    kept = sea.thin(found, args.max_passes)
    log("OK", f"Sentinel-1: {len(found)} lượt chụp trong thời gian giám sát" + (
        f", phân tích {len(kept)} lượt chọn trải đều" if len(kept) < len(found) else ""))
    dry, _ = passes_between(args.dry_start, args.dry_end)
    orbits = {}
    for index, (when, items) in enumerate(kept, 1):
        orbits.setdefault(orbit_of(items), []).append((index, when, items))
    references = {orbit: sea.thin([d for d in dry if orbit_of(d[1]) == orbit], MAX_REFERENCES) for orbit in orbits}
    if not any(references.values()):
        raise RuntimeError("Không có ảnh cùng quỹ đạo trong thời gian khô. Hãy chọn thời gian khô dài hơn")

    log("INFO", "Đọc lớp phủ mặt đất (ESA WorldCover) và độ cao (Copernicus DEM)...")
    progress(0, "lớp phủ mặt đất và độ cao")
    cover = sea.land_cover(bbox, grid)
    dry_land = (cover != WATER) & (cover != 0)
    if dry_land.mean() < 0.01:
        raise RuntimeError("Khu vực hầu như không có đất liền")
    core = cv2.erode((cover == WATER).astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    scene = SimpleNamespace(cover=cover, dry_land=dry_land, core=core,
                            land=dry_land & (slope_of(heights(bbox, grid)) < MAX_SLOPE))

    total, done = len(kept) + sum(map(len, references.values())), 0

    def step(message):
        nonlocal done
        progress(5 + 95 * done / total, message)
        done += 1

    passes = []
    for orbit, chosen in orbits.items():
        passes += analyse_orbit(args, chosen, references[orbit], grid, scene, step)
    passes.sort(key=lambda p: p["index"])
    if all(p["reason"] in (UNREADABLE, "không đọc được ảnh lúc khô") for p in passes):
        raise RuntimeError("Không đọc được ảnh nào, kiểm tra kết nối mạng")
    compare(passes)

    zones_path = os.path.join(args.output, "flood.gpkg")
    write_zones(zones_path, passes, grid)
    rows = [{"index": p["index"], "time": p["time"], "sensor": p["name"], "visible": round(p["visible"] * 100),
             "flood_ha": round(float(sum(p["sizes"])) * HECTARE), "zones": len(p["sizes"]),
             "crop_ha": round(p["crop"]), "built_ha": round(p["built"]), "wet_before_ha": round(p["wet_before"]),
             "change_ha": None if p["change"] is None else round(p["change"]), "references": p["references"],
             "reason": p["reason"], "picture": p["picture"]} for p in passes]
    with open(os.path.join(args.output, "passes.csv"), "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    summary = {"region": args.region, "start": args.start, "end": args.end, "dry_start": args.dry_start,
               "dry_end": args.dry_end, "min_area_ha": args.min_area, "zones": os.path.abspath(zones_path),
               "passes": rows}
    summary_path = os.path.abspath(os.path.join(args.output, "summary.json"))
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    progress(100, "Xong")
    result(output=os.path.abspath(args.output), summary=summary_path)


def main():
    parser = argparse.ArgumentParser(description="Flood monitoring on free Sentinel-1 images")
    parser.add_argument("--region", required=True, help="minLon,minLat,maxLon,maxLat (WGS 84)")
    parser.add_argument("--start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD (included)")
    parser.add_argument("--dry_start", required=True, help="Period without flood, compared with: YYYY-MM-DD")
    parser.add_argument("--dry_end", required=True, help="YYYY-MM-DD (included)")
    parser.add_argument("--max_passes", type=int, default=8, help="Images analysed in the period")
    parser.add_argument("--min_area", type=float, default=1, help="Smaller zones are left out (hectares)")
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
