#!/usr/bin/env python3
"""Phân tích địa hình: heights, slope, contours and the ground seen from a point.

The heights are the free Copernicus DEM (30 m, Microsoft Planetary Computer, no account) or a raster of the user.
Runs with the GUI environment (GDAL, numpy), on the CPU. Two uses:
  --region ... --output ...            heights of a region: dem.tif, hillshade.tif, slope.tif, contours.gpkg, summary.json
  --view X,Y --output <that folder>    ground seen from a point (coordinates of dem.tif): view_NN.tif, view_NN.gpkg,
                                       added to summary.json
The Copernicus DEM is a surface model: trees and roofs count as ground.
"""

import argparse
import functools
import json
import math
import os
import re
import sys
import time
from types import SimpleNamespace

import cv2
import numpy as np
from osgeo import gdal, ogr, osr

try:
    from vgeoint.ai.scripts import free_imagery_download as pc
    from vgeoint.ai.scripts import offline_store
    from vgeoint.ai.scripts import sea_monitor as sea
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import free_imagery_download as pc
    import offline_store
    import sea_monitor as sea

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

log = pc.log
COPERNICUS = "Copernicus DEM, độ phân giải 30 m"
SCALE = 30  # metres, of the Copernicus DEM
MAX_SIDE_KM = 100
MAX_PIXELS = 5000  # per side: a finer raster of the user is reduced to it
NODATA = -9999.0
SLOPE_LIMITS = (3, 8, 15, 25, 35)  # degrees
INTERVALS = (1, 2, 5, 10, 20, 25, 50, 100, 200)
CONTOURS_WANTED = 40  # at most, between the lowest and the highest ground, for the automatic interval
INDEX_EVERY = 5  # thicker, labelled contours
EARTH_RADIUS = 6371008.8
CURVATURE = 6 / 7  # share of the Earth's curvature left by refraction of the light (GDAL's value for visible light)
VISIBLE, HIDDEN = 1, 2  # in view_NN.tif; 0 = beyond the radius or no height


# -------------------------------------------------------------------- heights
def wgs84():
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def make_grid(bbox, scale):
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(pc.utm_epsg((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2))
    x0, y0, x1, y1 = osr.CoordinateTransformation(wgs84(), srs).TransformBounds(*bbox, 21)
    x0, y0 = math.floor(x0 / scale) * scale, math.floor(y0 / scale) * scale
    width, height = math.ceil((x1 - x0) / scale), math.ceil((y1 - y0) / scale)
    y1 = y0 + height * scale
    return SimpleNamespace(srs=srs, wkt=srs.ExportToWkt(), bounds=(x0, y0, x0 + width * scale, y1), scale=scale,
                           width=width, height=height, transform=(x0, scale, 0, y1, 0, -scale))


def _warp(source, grid, resample, attempts=1):
    for attempt in range(attempts):
        try:
            ds = gdal.Warp("", [source], format="MEM", dstSRS=grid.wkt, outputBounds=grid.bounds, width=grid.width,
                           height=grid.height, resampleAlg=resample, outputType=gdal.GDT_Float32, dstNodata=NODATA)
            a = ds.GetRasterBand(1).ReadAsArray()
            return np.where(np.isfinite(a), a, NODATA)
        except RuntimeError:  # a dropped connection
            if attempt == attempts - 1:
                raise
            gdal.VSICurlPartialClearCache(source)
            time.sleep(1 + attempt)


def copernicus(bbox, grid):
    """(heights, sea). The tiles that do not exist are open sea, where the DEM is exactly 0."""
    stored = offline_store.heights(grid)
    if stored is not None:
        return stored, stored == 0
    items, _ = pc.search(SimpleNamespace(collection="cop-dem-glo-30", start=None, end=None, platform=None,
                                         max_cloud=None), bbox, 50)
    if not items:
        raise RuntimeError("Khu vực không có dữ liệu độ cao (ngoài biển?)")
    log("OK", f"{len(items)} mảnh độ cao")
    jobs = [functools.partial(_warp, pc.signed(i["assets"]["data"]["href"]), grid, "bilinear", 4) for i in items]
    dem = np.full((grid.height, grid.width), NODATA, np.float32)
    for tile in sea.run_parallel(jobs):
        dem = np.where(dem == NODATA, tile, dem)
    dem[dem == NODATA] = 0
    return dem, dem == 0


def raster_scale(path):
    """Pixel size in metres of a raster of the user, at its centre."""
    ds = gdal.Open(path)
    if not ds.GetProjection():
        raise RuntimeError("File độ cao không có hệ tọa độ")
    srs = ds.GetSpatialRef()
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    t = ds.GetGeoTransform()
    x, y = t[0] + t[1] * ds.RasterXSize / 2, t[3] + t[5] * ds.RasterYSize / 2
    lon, lat, _ = osr.CoordinateTransformation(srs, wgs84()).TransformPoint(x, y)
    utm = osr.SpatialReference()
    utm.ImportFromEPSG(pc.utm_epsg(lon, lat))
    to_utm = osr.CoordinateTransformation(srs, utm)
    (ax, ay, _), (bx, by, _) = to_utm.TransformPoint(x, y), to_utm.TransformPoint(x + t[1], y)
    return math.hypot(bx - ax, by - ay)


def own_heights(path, grid):
    dem = _warp(path, grid, "bilinear" if grid.scale < 1.5 * raster_scale(path) else "average")
    if not (dem != NODATA).any():
        raise RuntimeError("File độ cao không phủ khu vực đã chọn")
    return dem, np.zeros(dem.shape, bool)


# --------------------------------------------------------------------- output
def write_raster(path, a, grid, nodata, kind=gdal.GDT_Float32):
    ds = gdal.GetDriverByName("GTiff").Create(path, grid.width, grid.height, 1, kind,
                                              options=["COMPRESS=DEFLATE", "TILED=YES"])
    ds.SetGeoTransform(grid.transform)
    ds.SetProjection(grid.wkt)
    band = ds.GetRasterBand(1)
    band.SetNoDataValue(nodata)
    band.WriteArray(a)
    ds = None


def write_background(path, dem, grid, water=None, roads=()):
    """A pale picture of the ground to print a result on, since online maps may not be printed. `water`: share of each
    cell; `roads`: [(points in the CRS of the grid, 0 for a main road, 1 or 2 for smaller ones)]."""
    factor = int(np.clip(4000 // max(grid.width, grid.height), 1, 3))
    size = (grid.width * factor, grid.height * factor)
    ground = np.where(dem == NODATA, 0, dem).astype(np.float32)
    low, high = np.percentile(ground, (2, 98))
    ground = cv2.resize(ground, size, interpolation=cv2.INTER_CUBIC)
    down, right = np.gradient(ground, grid.scale / factor)
    down, right = 1.5 * down, 1.5 * right
    light = ((right + down) / 2 + 0.7071) / np.sqrt(1 + right ** 2 + down ** 2) / 0.7071  # from the north-west; flat = 1
    light = np.clip(0.5 + 0.5 * light, 0.45, 1.06)[..., None]
    share = np.clip((ground - low) / max(high - low, 50), 0, 1)[..., None]
    rgb = (np.array([228, 238, 220]) * (1 - share) + np.array([240, 224, 196]) * share) * light
    rgb = np.ascontiguousarray(np.clip(rgb, 0, 255).astype(np.uint8))
    if water is not None:
        rgb[cv2.resize(np.asarray(water, np.float32), size, interpolation=cv2.INTER_LINEAR) >= 0.5] = (165, 204, 232)
    looks = (((110, 110, 110), 3), ((140, 140, 140), 2), ((170, 170, 170), 1))
    for points, rank in sorted(roads, key=lambda r: -r[1]):
        at = (np.asarray(points, float) - (grid.transform[0], grid.transform[3])) / (grid.scale, -grid.scale) * factor
        color, width = looks[rank]
        cv2.polylines(rgb, [np.round(at).astype(np.int32)], False, color, width, cv2.LINE_AA)
    out = gdal.GetDriverByName("GTiff").Create(path, *size, 3, gdal.GDT_Byte, options=[
        "COMPRESS=JPEG", "PHOTOMETRIC=YCBCR", "JPEG_QUALITY=90", "INTERLEAVE=PIXEL", "TILED=YES"])
    x, step, _, y, _, _ = grid.transform
    out.SetGeoTransform((x, step / factor, 0, y, 0, -step / factor))
    out.SetProjection(grid.wkt)
    for i in range(3):
        out.GetRasterBand(i + 1).WriteArray(rgb[..., i])
    out = None


def choose_interval(lowest, highest):
    return next((i for i in INTERVALS if (highest - lowest) / i <= CONTOURS_WANTED), INTERVALS[-1])


def write_contours(path, dem_path, grid, interval, with_sea):
    source = gdal.Open(dem_path)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(path)
    layer = ds.CreateLayer("contours", grid.srs, ogr.wkbLineString)
    for name, kind in (("id", ogr.OFTInteger), ("do_cao", ogr.OFTReal), ("chinh", ogr.OFTInteger)):
        layer.CreateField(ogr.FieldDefn(name, kind))
    layer.StartTransaction()
    gdal.ContourGenerateEx(source.GetRasterBand(1), layer, options=[
        f"LEVEL_INTERVAL={interval}", "ID_FIELD=0", "ELEV_FIELD=1", f"NODATA={NODATA}"])
    layer.CommitTransaction()
    if with_sea:  # the shore, and every puddle of the plains
        ds.ExecuteSQL("DELETE FROM contours WHERE do_cao = 0")
    ds.ExecuteSQL(f"UPDATE contours SET chinh = (CAST(ROUND(do_cao / {interval}) AS INTEGER) % {INDEX_EVERY} = 0)")
    count = layer.GetFeatureCount()
    ds = None
    return count


def slope_shares(slope, valid, grid):
    """[(from, to or None, hectares, percent)] of the land."""
    inside = slope[valid]
    counts = np.histogram(inside, bins=[0, *SLOPE_LIMITS, 91])[0]
    limits = [0, *SLOPE_LIMITS, None]
    return [{"from": limits[i], "to": limits[i + 1], "ha": round(float(n) * grid.scale ** 2 / 1e4, 1),
             "percent": round(100 * float(n) / max(1, inside.size), 1)} for i, n in enumerate(counts)]


def write_summary(folder, summary):
    path = os.path.abspath(os.path.join(folder, "summary.json"))
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)
    return path


def run(args):
    bbox = pc.parse_region(args.region)
    side = max((bbox[2] - bbox[0]) * 111.32 * math.cos(math.radians((bbox[1] + bbox[3]) / 2)),
               (bbox[3] - bbox[1]) * 110.574)
    if side > MAX_SIDE_KM * 1.01:
        raise RuntimeError(f"Khu vực quá lớn: tối đa {MAX_SIDE_KM} km mỗi chiều")
    os.makedirs(args.output, exist_ok=True)

    def path(name):
        return os.path.join(args.output, name)

    if args.dem:
        log("INFO", f"Đọc độ cao từ {args.dem}")
        progress(5, "độ cao")
        scale = max(raster_scale(args.dem), side * 1000 / MAX_PIXELS)
        grid = make_grid(bbox, float(f"{scale:.3g}"))
        dem, water = own_heights(args.dem, grid)
        source = f"{os.path.basename(args.dem)}, độ phân giải {grid.scale:g} m"
    else:
        log("INFO", "Tải độ cao Copernicus DEM 30 m...")
        progress(5, "độ cao (đang tải)")
        grid = make_grid(bbox, SCALE)
        dem, water = copernicus(bbox, grid)
        source = COPERNICUS
    land = (dem != NODATA) & ~water
    if not land.any():
        raise RuntimeError("Khu vực không có đất liền")
    write_raster(path("dem.tif"), dem, grid, NODATA)

    progress(50, "bóng địa hình và độ dốc")
    gdal.DEMProcessing(path("hillshade.tif"), path("dem.tif"), "hillshade", computeEdges=True, zFactor=1.5,
                       creationOptions=["COMPRESS=DEFLATE", "TILED=YES"])
    ds = gdal.DEMProcessing("", path("dem.tif"), "slope", format="MEM", computeEdges=True)
    slope = ds.GetRasterBand(1).ReadAsArray()
    land &= slope >= 0
    slope[~land] = NODATA
    write_raster(path("slope.tif"), slope, grid, NODATA)

    progress(70, "đường đồng mức")
    lowest, highest = float(dem[land].min()), float(dem[land].max())
    interval = args.interval or choose_interval(lowest, highest)
    count = write_contours(path("contours.gpkg"), path("dem.tif"), grid, interval, bool(water.any()))
    log("OK", f"Độ cao {lowest:.0f} đến {highest:.0f} m, {count} đường đồng mức cách nhau {interval:g} m")
    summary = {"kind": "terrain", "region": args.region, "source": source, "scale": grid.scale,
               "lowest": round(lowest, 1), "highest": round(highest, 1), "mean": round(float(dem[land].mean()), 1),
               "mean_slope": round(float(slope[land].mean()), 1), "interval": interval, "sea": bool(water.any()),
               "land_ha": round(np.count_nonzero(land) * grid.scale ** 2 / 1e4, 1),
               "slopes": slope_shares(slope, land, grid), "views": []}
    summary_path = write_summary(args.output, summary)
    progress(100, "xong")
    result(output=os.path.abspath(args.output), summary=summary_path)


# -------------------------------------------------------------- seen from a point
def view(args):
    with open(os.path.join(args.output, "summary.json"), encoding="utf-8") as f:
        summary = json.load(f)
    dem_ds = gdal.Open(os.path.join(args.output, "dem.tif"))
    band, t = dem_ds.GetRasterBand(1), dem_ds.GetGeoTransform()
    x, y = (float(v) for v in args.view.split(","))
    ground = height_at(dem_ds, x, y)
    if ground is None:
        raise RuntimeError("Điểm quan sát nằm ngoài khu vực có độ cao")
    progress(10, "vùng nhìn thấy")
    # Numbered after the files, not the list: a result removed from the map may still be on the disk
    used = [int(m.group(1)) for m in (re.match(r"view_(\d+)\.", n) for n in os.listdir(args.output)) if m]
    number = max(used, default=0) + 1
    ds = gdal.ViewshedGenerate(band, "MEM", "", [], x, y, args.observer, args.target, VISIBLE, HIDDEN, 0, 0, CURVATURE,
                               gdal.GVM_Edge, args.radius)
    seen, st = ds.GetRasterBand(1).ReadAsArray(), ds.GetGeoTransform()
    column, row = round((st[0] - t[0]) / t[1]), round((st[3] - t[3]) / t[5])
    heights = band.ReadAsArray(column, row, seen.shape[1], seen.shape[0])
    seen[heights == NODATA] = 0
    progress(80, "vùng nhìn thấy")
    grid = SimpleNamespace(width=seen.shape[1], height=seen.shape[0], transform=st, wkt=dem_ds.GetProjection(),
                           srs=dem_ds.GetSpatialRef())
    name = f"view_{number:02d}"
    write_raster(os.path.join(args.output, name + ".tif"), seen, grid, 0, gdal.GDT_Byte)
    visible, hidden = np.count_nonzero(seen == VISIBLE), np.count_nonzero(seen == HIDDEN)
    pixel = t[1] ** 2 / 1e4
    whole = math.pi * args.radius ** 2 / 1e4
    lon, lat, _ = osr.CoordinateTransformation(_plain(grid.srs), wgs84()).TransformPoint(x, y)
    entry = {"name": args.name or f"Điểm {number}", "raster": name + ".tif", "point": name + ".gpkg", "x": x, "y": y,
             "lon": round(lon, 6), "lat": round(lat, 6), "ground": round(ground, 1), "observer": args.observer,
             "target": args.target, "radius": args.radius, "visible_ha": round(visible * pixel, 1),
             "percent": round(100 * visible / max(1, visible + hidden), 1),
             "cut": bool((visible + hidden) * pixel < 0.97 * whole)}  # the circle goes beyond the heights
    write_point(os.path.join(args.output, name + ".gpkg"), entry, grid.srs)
    summary["views"].append(entry)
    path = write_summary(args.output, summary)
    log("OK", f"{entry['name']}: nhìn thấy {entry['visible_ha']:.0f} ha ({entry['percent']:.0f} %)")
    progress(100, "xong")
    result(output=os.path.abspath(args.output), summary=path, view=len(summary["views"]) - 1)


def _plain(srs):
    srs = srs.Clone()
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def write_point(path, entry, srs):
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(path)
    layer = ds.CreateLayer("point", srs, ogr.wkbPoint)
    fields = (("ten", ogr.OFTString, "name"), ("cao_dat_m", ogr.OFTReal, "ground"),
              ("cao_mat_m", ogr.OFTReal, "observer"), ("cao_muc_tieu_m", ogr.OFTReal, "target"),
              ("ban_kinh_m", ogr.OFTReal, "radius"), ("nhin_thay_ha", ogr.OFTReal, "visible_ha"))
    for field, kind, _ in fields:
        layer.CreateField(ogr.FieldDefn(field, kind))
    f = ogr.Feature(layer.GetLayerDefn())
    for field, _, key in fields:
        f.SetField(field, entry[key])
    point = ogr.Geometry(ogr.wkbPoint)
    point.AddPoint_2D(entry["x"], entry["y"])
    f.SetGeometry(point)
    layer.CreateFeature(f)
    ds = None


# -------------------------------------------------------------------- profile
def sample(ds, xs, ys):
    """Heights at the points (coordinates of the raster), between the pixel centres; nan without height."""
    t, band = ds.GetGeoTransform(), ds.GetRasterBand(1)
    c = (np.asarray(xs, float) - t[0]) / t[1] - 0.5
    r = (np.asarray(ys, float) - t[3]) / t[5] - 0.5
    width, height = ds.RasterXSize, ds.RasterYSize
    out = np.full(c.shape, np.nan)
    inside = (c >= -0.5) & (r >= -0.5) & (c <= width - 0.5) & (r <= height - 0.5)
    if not inside.any():
        return out
    c, r = np.clip(c[inside], 0, width - 1), np.clip(r[inside], 0, height - 1)
    c0, r0 = np.minimum(c.astype(int), max(0, width - 2)), np.minimum(r.astype(int), max(0, height - 2))
    left, top = int(c0.min()), int(r0.min())
    a = band.ReadAsArray(left, top, min(width, int(c0.max()) + 2) - left, min(height, int(r0.max()) + 2) - top)
    a = np.where(a == NODATA, np.nan, a.astype(float))
    c1, r1 = np.minimum(c0 + 1, width - 1) - left, np.minimum(r0 + 1, height - 1) - top
    fc, fr = c - c0, r - r0
    c0, r0 = c0 - left, r0 - top
    out[inside] = ((a[r0, c0] * (1 - fc) + a[r0, c1] * fc) * (1 - fr) + (a[r1, c0] * (1 - fc) + a[r1, c1] * fc) * fr)
    return out


def height_at(ds, x, y):
    value = float(sample(ds, [x], [y])[0])
    return None if math.isnan(value) else value


def profile(ds, points):
    """(distances, heights) along a line [(x, y)] in the coordinates of the raster; one value per pixel or so."""
    points = np.asarray(points, float)
    legs = np.hypot(*np.diff(points, axis=0).T)
    along = np.concatenate([[0], np.cumsum(legs)])
    if along[-1] <= 0:
        raise ValueError("line of no length")
    count = int(np.clip(math.ceil(along[-1] / abs(ds.GetGeoTransform()[1])) + 1, 2, 10000))
    distances = np.linspace(0, along[-1], count)
    return distances, sample(ds, np.interp(distances, along, points[:, 0]), np.interp(distances, along, points[:, 1]))


def sight(distances, heights, observer, target):
    """Sight line from the first point to the last: (its height above each point's own datum, index of the first
    obstacle or None). The heights are those of the chart; the line is bent instead of the Earth."""
    d, whole = distances, distances[-1]
    start, end = heights[0] + observer, heights[-1] + target
    # The straight line against ground lowered by the curvature: put back on the ground's side
    line = start + (end - start) * d / whole - CURVATURE * d * (whole - d) / (2 * EARTH_RADIUS)
    blocked = np.flatnonzero(heights[1:-1] > line[1:-1])
    return line, (int(blocked[0]) + 1 if blocked.size else None)


def climb(heights):
    """(metres up, metres down) along the profile."""
    steps = np.diff(heights[~np.isnan(heights)])
    return float(steps[steps > 0].sum()), float(-steps[steps < 0].sum())


def main():
    parser = argparse.ArgumentParser(description="Terrain analysis")
    parser.add_argument("--region", help="minLon,minLat,maxLon,maxLat (WGS 84)")
    parser.add_argument("--dem", help="Raster of heights in metres, in place of the Copernicus DEM")
    parser.add_argument("--interval", type=float, default=0, help="Metres between the contours, 0 = automatic")
    parser.add_argument("--view", help="X,Y of an observer, in the coordinates of dem.tif")
    parser.add_argument("--observer", type=float, default=2, help="Eyes above the ground (m)")
    parser.add_argument("--target", type=float, default=2, help="Target above the ground (m)")
    parser.add_argument("--radius", type=float, default=10000, help="Metres")
    parser.add_argument("--name", help="Name of the observer's point")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    sea.configure_network()
    if args.dem or args.view:  # files of the user: with their .aux.xml, and any extension
        gdal.SetConfigOption("GDAL_DISABLE_READDIR_ON_OPEN", None)
    try:
        view(args) if args.view else run(args)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
