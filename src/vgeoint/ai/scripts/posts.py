#!/usr/bin/env python3
"""Nhiều điểm đứng chân: the ground seen from several posts together, and the places that none of them sees.

The heights are the free Copernicus DEM (30 m, no account); --output keeps them, so that a post added in the same area
downloads nothing. Runs with the GUI environment, on the CPU. Writes there:
  <name>.tif    0 = out of range, 1 = in range but hidden, 1 + n = seen by n posts
  posts.json    what each post sees, and the largest hidden places
"""

import argparse
import json
import math
import os
import sys

import cv2
import numpy as np
from osgeo import gdal, osr

try:
    from vgeoint.ai.scripts import free_imagery_download as pc
    from vgeoint.ai.scripts import sea_monitor as sea
    from vgeoint.ai.scripts import terrain
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import free_imagery_download as pc
    import sea_monitor as sea
    import terrain

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

log = pc.log
MAX_POSTS = 20
MAX_RADIUS_KM = 30
HIDDEN = 1  # in the raster; more = seen
PLACES = 10  # hidden places listed
SMALLEST_HA = 1.0  # of those
BACKGROUND = "background.tif"  # for the figure of a report


def region_of(points, radius, room=0.0):
    """(west, south, east, north) of the circles around the posts; `radius` and `room` in metres."""
    ky = 110574
    south, north = min(p[1] for p in points), max(p[1] for p in points)
    kx = 111320 * math.cos(math.radians((south + north) / 2))
    reach = radius + room
    return (min(p[0] for p in points) - reach / kx, south - reach / ky, max(p[0] for p in points) + reach / kx, north + reach / ky)


def side_km(bbox):
    return max((bbox[2] - bbox[0]) * 111.32 * math.cos(math.radians((bbox[1] + bbox[3]) / 2)), (bbox[3] - bbox[1]) * 110.574)


def check(points, radius):
    """Raises with the reason why these posts cannot be looked at together."""
    if len(points) > MAX_POSTS:
        raise RuntimeError(f"Tối đa {MAX_POSTS} điểm đứng chân")
    if side_km(region_of(points, radius)) > terrain.MAX_SIDE_KM:
        raise RuntimeError(f"Các điểm cách nhau quá xa: cả khu vực tối đa {terrain.MAX_SIDE_KM} km mỗi chiều")


def load_heights(folder, points, radius):
    """Path of the heights around the posts: those of `folder` when they reach far enough, else downloaded into it."""
    check(points, radius)
    wanted = region_of(points, radius)
    path, meta = os.path.join(folder, "dem.tif"), os.path.join(folder, "area.json")
    try:
        with open(meta, encoding="utf-8") as f:
            have = json.load(f)["bbox"]
        if have[0] <= wanted[0] and have[1] <= wanted[1] and have[2] >= wanted[2] and have[3] >= wanted[3]:
            return path
        os.remove(meta)
    except (OSError, ValueError, KeyError):
        pass
    bbox = region_of(points, radius, max(10000, radius))  # room for the next posts
    if side_km(bbox) > terrain.MAX_SIDE_KM:
        bbox = wanted
    log("INFO", "Tải độ cao Copernicus DEM 30 m...")
    progress(5, "điểm: tải độ cao")
    grid = terrain.make_grid(bbox, terrain.SCALE)
    dem, _ = terrain.copernicus(bbox, grid)
    terrain.write_raster(path, dem, grid, terrain.NODATA)
    terrain.write_background(os.path.join(folder, BACKGROUND), dem, grid)
    with open(meta, "w", encoding="utf-8") as f:
        json.dump({"bbox": bbox}, f)
    return path


def look(band, transform, x, y, observer, target, radius):
    """(first row, first column, what is seen, what is in range) from a post, in pixels of the heights."""
    ds = gdal.ViewshedGenerate(band, "MEM", "", [], x, y, observer, target, terrain.VISIBLE, terrain.HIDDEN, 0, 0,
                               terrain.CURVATURE, gdal.GVM_Edge, radius)
    a, t = ds.GetRasterBand(1).ReadAsArray(), ds.GetGeoTransform()
    column, row = round((t[0] - transform[0]) / transform[1]), round((t[3] - transform[3]) / transform[5])
    return row, column, a == terrain.VISIBLE, a != 0


def hidden_places(hidden, scale):
    """[(row, column, hectares)] of the largest places that are hidden; the pixel is the one deepest inside."""
    # A closed border: the depth is counted from the edge of the picture too
    mask = np.pad(hidden.astype(np.uint8), 1)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=4)
    depth = cv2.distanceTransform(mask, cv2.DIST_L2, 5)
    areas = stats[1:, cv2.CC_STAT_AREA] * scale ** 2 / 1e4
    places = []
    for i in np.argsort(-areas)[:PLACES]:
        if areas[i] < SMALLEST_HA:
            break
        left, top, width, height = stats[i + 1, :4]
        window = np.s_[top:top + height, left:left + width]
        inside = np.where(labels[window] == i + 1, depth[window], 0)
        row, column = np.unravel_index(int(inside.argmax()), inside.shape)
        places.append((int(row + top) - 1, int(column + left) - 1, round(float(areas[i]), 1)))
    return places


def combine(dem_path, points, observer, target, radius, path):
    """The result for the dialog; `points` in degrees."""
    ds = gdal.Open(dem_path)
    band, transform = ds.GetRasterBand(1), ds.GetGeoTransform()
    srs = terrain._plain(ds.GetSpatialRef())
    there, back = osr.CoordinateTransformation(terrain.wgs84(), srs), osr.CoordinateTransformation(srs, terrain.wgs84())
    count = np.zeros((ds.RasterYSize, ds.RasterXSize), np.uint8)
    covered = np.zeros(count.shape, bool)
    hectares = transform[1] ** 2 / 1e4
    views, posts = [], []
    for i, point in enumerate(points):
        progress(50 + 40 * i / len(points), "điểm: tính vùng nhìn thấy")
        x, y, _ = there.TransformPoint(*point)
        ground = terrain.height_at(ds, x, y)
        if ground is None:
            raise RuntimeError(f"Điểm {i + 1} không có dữ liệu độ cao")
        row, column, seen, near = look(band, transform, x, y, observer, target, radius)
        window = np.s_[row:row + seen.shape[0], column:column + seen.shape[1]]
        count[window] += seen
        covered[window] |= near
        views.append((window, seen))
        posts.append({"ground": round(ground, 1), "seen_ha": round(np.count_nonzero(seen) * hectares, 1),
                      "percent": round(100 * np.count_nonzero(seen) / max(1, np.count_nonzero(near)), 1)})
    for post, (window, seen) in zip(posts, views):
        post["alone_ha"] = round(np.count_nonzero(seen & (count[window] == 1)) * hectares, 1)
    hidden = covered & (count == 0)
    a = np.where(covered, count + HIDDEN, 0).astype(np.uint8)
    out = gdal.GetDriverByName("GTiff").Create(path, ds.RasterXSize, ds.RasterYSize, 1, gdal.GDT_Byte,
                                               options=["COMPRESS=DEFLATE", "TILED=YES"])
    out.SetGeoTransform(transform)
    out.SetProjection(ds.GetProjection())
    out.GetRasterBand(1).SetNoDataValue(0)
    out.GetRasterBand(1).WriteArray(a)
    out = None
    progress(92, "điểm: tìm chỗ khuất")
    places = []
    for row, column, area in hidden_places(hidden, transform[1]):
        lon, lat, _ = back.TransformPoint(transform[0] + (column + 0.5) * transform[1], transform[3] + (row + 0.5) * transform[5])
        places.append({"lon": round(lon, 6), "lat": round(lat, 6), "ha": area})
    whole = max(1, np.count_nonzero(covered))
    return {"kind": "posts", "posts": posts, "hidden": places, "most": int(count.max()),
            "whole_ha": round(whole * hectares, 1), "hidden_ha": round(np.count_nonzero(hidden) * hectares, 1),
            "percent": round(100 * (1 - np.count_nonzero(hidden) / whole), 1),
            "twice_percent": round(100 * np.count_nonzero(count >= 2) / whole, 1)}


def main():
    parser = argparse.ArgumentParser(description="Ground seen from several posts")
    parser.add_argument("--points", required=True, help="lon,lat;lon,lat;... (WGS 84)")
    parser.add_argument("--observer", type=float, default=2, help="Eyes above the ground (m)")
    parser.add_argument("--target", type=float, default=2, help="Target above the ground (m)")
    parser.add_argument("--radius", type=float, default=5000, help="Metres")
    parser.add_argument("--output", required=True)
    parser.add_argument("--name", default="seen", help="Of the raster: the map may still hold the last one open")
    args = parser.parse_args()
    sea.configure_network()
    try:
        points = [tuple(float(v) for v in p.split(",")) for p in args.points.split(";")]
        os.makedirs(args.output, exist_ok=True)
        dem = load_heights(args.output, points, args.radius)
        found = combine(dem, points, args.observer, args.target, args.radius,
                        os.path.join(args.output, args.name + ".tif"))
        found["raster"] = os.path.abspath(os.path.join(args.output, args.name + ".tif"))
        path = os.path.abspath(os.path.join(args.output, "posts.json"))
        with open(path, "w", encoding="utf-8") as f:
            json.dump(found, f, ensure_ascii=False)
        log("OK", f"{len(points)} điểm nhìn thấy {found['percent']:.0f} %")
        progress(100, "xong")
        result(output=os.path.abspath(args.output), posts=path)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
