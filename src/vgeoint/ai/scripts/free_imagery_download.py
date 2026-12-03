#!/usr/bin/env python3
"""Download Sentinel-2 / Landsat / Sentinel-1 / Copernicus DEM for free from Microsoft Planetary Computer.

No account: the STAC API is public and the read tokens for the cloud-optimized GeoTIFFs are anonymous.
Only the region is read (HTTP range requests through GDAL /vsicurl/), reprojected to the UTM zone of the
region at --scale metres and written as one GeoTIFF. Runs with the GUI environment (GDAL + stdlib only),
so it works without the AI add-on.

    --list                          list matching items (least cloudy first)
    --data_id ITEM                  one STAC item (from --list)
    --method least_cloudy|mosaic    best item (+ the other tiles of the same day to cover the region),
                                    or all items newest on top
"""

import argparse
import json
import math
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime

import numpy as np
from osgeo import gdal, osr

try:
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

STAC = "https://planetarycomputer.microsoft.com/api/stac/v1"
TOKEN = "https://planetarycomputer.microsoft.com/api/sas/v1/token/{account}/{container}"
LIST_LIMIT = 50
MAX_ITEMS = 12  # items merged by a mosaic
# Quick-look of a whole scene (public PNG, no token). Items without a "rendered_preview" asset get one
# from the data API with the colours of Planetary Computer Explorer.
PREVIEW = "https://planetarycomputer.microsoft.com/api/data/v1/item/preview.png"
PREVIEW_PARAMS = {
    "landsat-c2-l2": [("assets", "red"), ("assets", "green"), ("assets", "blue"), ("nodata", "0"),
                      ("color_formula", "gamma RGB 2.7, saturation 1.5, sigmoidal RGB 15 0.55")],
    "sentinel-1-rtc": [("assets", "vv"), ("rescale", "0,0.5")],
}


S2_BOA_OFFSET = 1000  # Sentinel-2 L2A reflectance x 10000 + 1000 since processing baseline 04.00 (Jan 2022)
# SCL classes not usable for land cover: 0 no data, 1 saturated/defective, 3 cloud shadow, 8 cloud (medium),
# 9 cloud (high), 10 thin cirrus
SCL_INVALID = (0, 1, 3, 8, 9, 10)


def s2_offset(item, collection) -> int:
    """The BOA_ADD_OFFSET to remove from a Sentinel-2 L2A scene (0 for older baselines / other data)."""
    if collection != "sentinel-2-l2a":
        return 0
    baseline = str(item.get("properties", {}).get("s2:processing_baseline", "0"))
    try:
        return S2_BOA_OFFSET if float(baseline) >= 4.0 else 0
    except ValueError:
        return 0


def preview_url(item, collection):
    asset = item.get("assets", {}).get("rendered_preview")
    if asset and asset.get("href"):
        return asset["href"]
    params = PREVIEW_PARAMS.get(collection)
    if not params:
        return ""
    query = [("collection", collection), ("item", item["id"]), *params, ("format", "png"), ("max_size", "1024")]
    return f"{PREVIEW}?{urllib.parse.urlencode(query)}"

def configure_gdal():
    """Process-wide GDAL settings for reading cloud-optimized GeoTIFFs over HTTP. Called from main() only:
    done at import time they also changed GDAL for whoever imported this module (sidecar files ignored)."""
    gdal.UseExceptions()
    for key, value in {
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
        "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.TIF,.tiff",
        "GDAL_HTTP_MAX_RETRY": "4",
        "GDAL_HTTP_RETRY_DELAY": "2",
        "VSI_CACHE": "TRUE",
    }.items():
        gdal.SetConfigOption(key, value)


def log(level, message):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] [{level}] {message}", flush=True)


def http_json(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.load(response)


def parse_region(text):
    x0, y0, x1, y1 = (float(v) for v in text.split(","))
    if x0 >= x1 or y0 >= y1:
        raise ValueError("min must be smaller than max")
    return x0, y0, x1, y1


def search(args, bbox, limit):
    body = {"collections": [args.collection], "bbox": list(bbox), "limit": limit}
    if args.start and args.end:
        body["datetime"] = f"{args.start}T00:00:00Z/{args.end}T00:00:00Z"
    query = {}
    if args.max_cloud is not None:
        query["eo:cloud_cover"] = {"lte": args.max_cloud}
    if args.platform:
        query["platform"] = {"in": args.platform.split(",")}
    if query:
        body["query"] = query
    if args.max_cloud is not None:
        body["sortby"] = [{"field": "eo:cloud_cover", "direction": "asc"}]
    else:
        body["sortby"] = [{"field": "datetime", "direction": "desc"}]
    answer = http_json(f"{STAC}/search", body)
    total = answer.get("numberMatched") or answer.get("context", {}).get("matched")
    return answer.get("features", []), total


def item_date(item):
    return (item["properties"].get("datetime") or item["properties"].get("start_datetime") or "")[:16].replace("T", " ")


def utm_epsg(lon, lat):
    zone = int((lon + 180) // 6) + 1
    return (32600 if lat >= 0 else 32700) + zone


_tokens = {}


def signed(href):
    """/vsicurl/ path with the anonymous read token of the blob container holding the file."""
    parsed = urllib.parse.urlparse(href)
    account = parsed.netloc.split(".")[0]
    container = parsed.path.lstrip("/").split("/")[0]
    key = (account, container)
    if key not in _tokens:
        _tokens[key] = http_json(TOKEN.format(account=account, container=container))["token"]
    return "/vsicurl/" + href + ("&" if "?" in href else "?") + _tokens[key]


def pick_items(args, bbox):
    if args.data_id:
        item = http_json(f"{STAC}/collections/{args.collection}/items/{args.data_id}")
        return [item], item["id"]
    items, _ = search(args, bbox, 100)
    if not items:
        raise RuntimeError("No image matches the dates / cloud cover / region")
    log("OK", f"{len(items)} image(s) match")
    if args.method == "mosaic":
        chosen = sorted(items, key=lambda i: item_date(i), reverse=True)[:MAX_ITEMS]
        return chosen, f"mosaic of {len(chosen)} images"
    best = items[0]
    day = item_date(best)[:10]
    # The other tiles taken the same day (same orbit) complete the region; best one on top.
    same_day = [i for i in items[1:] if item_date(i)[:10] == day][: MAX_ITEMS - 1]
    return [best, *same_day], best["id"]


def download(args, bbox, items, label):
    bands = [b.strip() for b in args.bands.split(",") if b.strip()]
    lon, lat = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(utm_epsg(lon, lat))
    wgs84 = osr.SpatialReference()
    wgs84.ImportFromEPSG(4326)
    wgs84.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    x0, y0, x1, y1 = osr.CoordinateTransformation(wgs84, srs).TransformBounds(*bbox, 21)
    scale = args.scale
    x0, y0 = math.floor(x0 / scale) * scale, math.floor(y0 / scale) * scale
    x1, y1 = math.ceil(x1 / scale) * scale, math.ceil(y1 / scale) * scale

    os.makedirs(args.output, exist_ok=True)
    name = "".join(c if c.isalnum() or c in "-_" else "_" for c in (args.name or label))[:80]
    path = os.path.join(args.output, f"{name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.tif")
    offsets = [s2_offset(item, args.collection) for item in items]
    if any(offsets):
        log("INFO", f"Sentinel-2 processing baseline >= 04.00: removing the +{S2_BOA_OFFSET} offset "
                    f"({sum(1 for o in offsets if o)}/{len(items)} scene(s)), comparable with older scenes")
    out = None
    for b, band in enumerate(bands, 1):
        log("INFO", f"Reading band {band} from {len(items)} file(s)...")
        progress(100 * (b - 1) / len(bands), f"Kênh {band}")
        data, nodata, first = None, None, None
        for item, offset in zip(reversed(items), reversed(offsets)):  # best item last: painted on top
            asset = item["assets"].get(band)
            if asset is None:
                raise RuntimeError(f"Band {band} not in {item['id']} (bands: {', '.join(sorted(item['assets']))})")
            mem = gdal.Warp(
                "", [signed(asset["href"])], format="MEM", dstSRS=srs.ExportToWkt(), outputBounds=(x0, y0, x1, y1),
                xRes=scale, yRes=scale, resampleAlg="bilinear" if args.collection != "cop-dem-glo-30" else "cubic",
                multithread=True,
            )
            band_in = mem.GetRasterBand(1)
            a = band_in.ReadAsArray()
            nodata = band_in.GetNoDataValue()
            valid = np.ones(a.shape, bool) if nodata is None else a != nodata
            if offset:  # values <= offset are dark pixels, kept just above the no-data value
                a = np.where(valid, np.maximum(a.astype(np.int32) - offset, 1), a).astype(a.dtype)
            data = a if data is None else np.where(valid, a, data)
            if first is None:
                first = (mem.RasterXSize, mem.RasterYSize, band_in.DataType, mem.GetGeoTransform(), mem.GetProjection())
            mem = None
        if out is None:
            w, h, dtype, transform, projection = first
            out = gdal.GetDriverByName("GTiff").Create(
                path, w, h, len(bands), dtype, options=["COMPRESS=DEFLATE", "TILED=YES", "BIGTIFF=IF_SAFER"],
            )
            out.SetGeoTransform(transform)
            out.SetProjection(projection)
        band_out = out.GetRasterBand(b)
        band_out.WriteArray(data)
        band_out.SetDescription(band)
        if nodata is not None:
            band_out.SetNoDataValue(nodata)
    if any(offsets):
        out.SetMetadataItem("VGEOINT_S2_OFFSET_REMOVED", str(S2_BOA_OFFSET))
    scl_path = write_scl(args, items, srs, (x0, y0, x1, y1), scale, path)
    if scl_path:
        out.SetMetadataItem("VGEOINT_SCL", os.path.basename(scl_path))
    out.FlushCache()
    out = None
    progress(100, "Xong")
    return path


def write_scl(args, items, srs, bounds, scale, image_path):
    """Sentinel-2 L2A scene classification (SCL: clouds, cloud shadows, water...) on the image's grid, as
    <image>_SCL.tif next to the image: Phát hiện biến động leaves the cloudy pixels out. The image itself
    keeps its bands (other tools read them unchanged)."""
    if args.collection != "sentinel-2-l2a" or not all("SCL" in item["assets"] for item in items):
        return ""
    log("INFO", "Reading the scene classification (SCL: clouds, shadows) ...")
    data = None
    for item in reversed(items):  # best item last, as for the bands
        mem = gdal.Warp(
            "", [signed(item["assets"]["SCL"]["href"])], format="MEM", dstSRS=srs.ExportToWkt(),
            outputBounds=bounds, xRes=scale, yRes=scale, resampleAlg="near", multithread=True,
        )
        a = mem.GetRasterBand(1).ReadAsArray()
        data = a if data is None else np.where(a != 0, a, data)  # 0 = no data
        first = (mem.RasterXSize, mem.RasterYSize, mem.GetGeoTransform(), mem.GetProjection())
        mem = None
    scl_path = os.path.splitext(image_path)[0] + "_SCL.tif"
    w, h, transform, projection = first
    ds = gdal.GetDriverByName("GTiff").Create(scl_path, w, h, 1, gdal.GDT_Byte, options=["COMPRESS=DEFLATE"])
    ds.SetGeoTransform(transform)
    ds.SetProjection(projection)
    band = ds.GetRasterBand(1)
    band.WriteArray(data)
    band.SetNoDataValue(0)
    band.SetDescription("SCL")
    ds = None
    cloudy = np.isin(data, list(SCL_INVALID)).mean() * 100
    log("OK", f"Scene classification saved: {os.path.basename(scl_path)} (clouds/shadows/no data: {cloudy:.1f} %)")
    return scl_path


def main():
    parser = argparse.ArgumentParser(description="Free imagery download from Microsoft Planetary Computer")
    parser.add_argument("--region", required=True, help="minLon,minLat,maxLon,maxLat (WGS 84)")
    parser.add_argument("--collection", required=True, help="STAC collection, e.g. sentinel-2-l2a")
    parser.add_argument("--output", default="downloads")
    parser.add_argument("--data_id", help="One STAC item ID")
    parser.add_argument("--start", help="Start date YYYY-MM-DD")
    parser.add_argument("--end", help="End date YYYY-MM-DD (exclusive)")
    parser.add_argument("--max_cloud", type=float, help="Maximum cloud cover (%%)")
    parser.add_argument("--platform", help="Comma-separated platforms, e.g. landsat-9")
    parser.add_argument("--method", choices=["least_cloudy", "mosaic"], default="least_cloudy")
    parser.add_argument("--bands", default="", help="Comma-separated asset names")
    parser.add_argument("--scale", type=float, default=10, help="Pixel size in metres")
    parser.add_argument("--name", help="Output file name prefix")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    configure_gdal()

    log("INFO", f"Planetary Computer: {args.collection}, region {args.region}")
    try:
        bbox = parse_region(args.region)
    except Exception as e:
        log("ERROR", f"Invalid region: {e}")
        sys.exit(1)
    try:
        if args.list:
            items, total = search(args, bbox, LIST_LIMIT)
            images = [{"id": i["id"], "date": item_date(i), "cloud": i["properties"].get("eo:cloud_cover"),
                       "preview": preview_url(i, args.collection)} for i in items]
            for image in images:
                if image["cloud"] is not None:
                    image["cloud"] = round(image["cloud"], 1)
            log("OK", f"Found {total or len(images)} image(s)")
            result(images=images, total=total or len(images))
            return
        if not args.bands:
            raise RuntimeError("--bands is required")
        items, label = pick_items(args, bbox)
        log("OK", f"Image: {label}")
        path = download(args, bbox, items, label)
        log("OK", f"Completed! File downloaded successfully to: {path}")
        result(output=os.path.abspath(path), image=label)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
