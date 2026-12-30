#!/usr/bin/env python3
"""Bản đồ ngoại tuyến: downloads the heights, the land cover and the open map of an area, for work without the Internet.

Free data, no account: Copernicus DEM, ESA WorldCover, OpenStreetMap. What is asked of the open map is what the tools ask
(their own queries put together), so that offline_store.answer() can answer them. A download that was stopped goes on where
it was. Runs with the GUI environment, on the CPU. Uses:
  --region W,S,E,N --name ... --output <folder of the area>    download, or go on
  --refresh --output <folder of the area>                      the open map once more; the ground does not change
  --export <file> --output <folder of the area>                all of it as one file, for another computer
  --import <file> --output <new folder>                        and back
"""

import argparse
import functools
import gzip
import json
import math
import os
import shutil
import sys
import threading
import time
import urllib.parse
import urllib.request
import zipfile
import zlib
from datetime import date
from sqlite3 import connect
from types import SimpleNamespace

import numpy as np
from osgeo import gdal, ogr

try:
    from vgeoint.ai.scripts import bases, impact, landing, route, terrain
    from vgeoint.ai.scripts import free_imagery_download as pc
    from vgeoint.ai.scripts import infrastructure as infra
    from vgeoint.ai.scripts import offline_store as store
    from vgeoint.ai.scripts import sea_monitor as sea
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import bases
    import free_imagery_download as pc
    import impact
    import infrastructure as infra
    import landing
    import offline_store as store
    import route
    import sea_monitor as sea
    import terrain

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

log = pc.log
MARGIN_KM = 10  # around the chosen area: the tools look around the points that are clicked near its edge
MAX_KM2 = 30_000  # the largest provinces
WINDOW = 2048  # pixels read at once
TILE = 0.25  # degrees, of the open map asked at once
SMALLEST = 0.03  # a box that fails is asked in four parts, down to this
PLACES = {"city": 0, "town": 1, "suburb": 2, "village": 2, "quarter": 3, "hamlet": 3, "neighbourhood": 3, "isolated_dwelling": 4}
VERSION = "vgeomap"


def size_km(box):
    return (box[2] - box[0]) * 111.32 * math.cos(math.radians((box[1] + box[3]) / 2)), (box[3] - box[1]) * 110.574


def with_margin(box):
    lat = (box[1] + box[3]) / 2
    dx, dy = MARGIN_KM / (111.32 * math.cos(math.radians(lat))), MARGIN_KM / 110.574
    return tuple(round(v, 5) for v in (box[0] - dx, box[1] - dy, box[2] + dx, box[3] + dy))


# ------------------------------------------------------------------- rasters
def retry(what):
    for attempt in range(6):
        try:
            return what()
        except RuntimeError:  # a dropped connection, or the token has run out
            if attempt == 5:
                raise
            pc._tokens.clear()
            time.sleep(1 + 2 * attempt)


def fetch_raster(collection, asset, bbox, path, share, accept=lambda item: True):
    """The part of the free tiles in `bbox`, pixel for pixel. Where there is no tile, the sea: 0."""
    items, _ = pc.search(SimpleNamespace(collection=collection, start=None, end=None, platform=None, max_cloud=None), bbox, 100)
    items = [i for i in items if accept(i)]
    if not items:
        raise RuntimeError("Vùng này không có dữ liệu mặt đất (ngoài biển?)")

    def source(item):
        return pc.signed(item["assets"][asset]["href"])

    def header(item):
        def read():
            ds = gdal.Open(source(item))
            return ds.GetGeoTransform(), ds.RasterXSize, ds.RasterYSize, ds.GetProjection(), ds.GetRasterBand(1).DataType
        return retry(read)

    headers = sea.run_parallel([functools.partial(header, i) for i in items])
    (left, step, _, top, _, down), _, _, wkt, kind = headers[0]
    c0, r0 = math.floor((bbox[0] - left) / step), math.floor((bbox[3] - top) / down)
    width, height = math.ceil((bbox[2] - left) / step) - c0, math.ceil((bbox[1] - top) / down) - r0
    jobs, finished, lock = [], [], threading.Lock()

    def copy(item, window, target):
        def read():
            ds = gdal.Open(source(item))  # kept while its band is read
            return ds.GetRasterBand(1).ReadAsArray(*window)

        a = retry(read)
        with lock:
            out.GetRasterBand(1).WriteArray(a, *target)
            finished.append(1)
            progress(share[0] + (share[1] - share[0]) * len(finished) / len(jobs), share[2])

    for item, (t, w, h, _, _) in zip(items, headers):
        if abs(t[1] - step) > 1e-9:
            raise RuntimeError("Vùng này nằm giữa hai loại lưới độ cao, chưa tải được")
        x, y = round((t[0] - left) / step) - c0, round((t[3] - top) / down) - r0  # of the tile, in pixels of the output
        for row in range(max(0, y), min(height, y + h), WINDOW):
            for column in range(max(0, x), min(width, x + w), WINDOW):
                size = min(WINDOW, min(width, x + w) - column), min(WINDOW, min(height, y + h) - row)
                jobs.append(functools.partial(copy, item, (column - x, row - y, *size), (column, row)))
    if not jobs:
        raise RuntimeError("Vùng này không có dữ liệu mặt đất (ngoài biển?)")
    part = f"{path}.part"
    out = gdal.GetDriverByName("GTiff").Create(part, width, height, 1, kind, options=[
        "COMPRESS=DEFLATE", "TILED=YES", "SPARSE_OK=TRUE", "BIGTIFF=IF_SAFER",
        f"PREDICTOR={3 if kind == gdal.GDT_Float32 else 1}"])
    out.SetGeoTransform((left + c0 * step, step, 0, top + r0 * down, 0, down))
    out.SetProjection(wkt)
    sea.run_parallel(jobs)
    out = None
    os.replace(part, path)


# ------------------------------------------------------------- the open map
def selectors():
    """What the tools ask, each thing once."""
    here = (0, 0, 0.01, 0.01)
    queries = [route.road_query(here, 1), landing.ways_query(here, 1), bases.query((0, 0), 1), infra.query((0, 0), 1),
               impact.query(here, True)]
    found = dict.fromkeys(s for q in queries for s, _ in store.parse(q))
    for s in [s for s in found if s.startswith('way["highway"~')][1:]:  # the first has all kinds of roads
        del found[s]
    return [*found, 'node["place"="city"]']


def pack_query(box):
    west, south, east, north = box
    place = f"({south:.5f},{west:.5f},{north:.5f},{east:.5f})"
    return f"[out:json][timeout:170];({''.join(f'{s}{place};' for s in selectors())});out body geom;"


def ask(query):
    """The elements; ValueError when it is too much for one answer, OSError when the servers do not answer."""
    body = urllib.parse.urlencode({"data": query}).encode()
    servers = list(dict.fromkeys(route.OVERPASS))
    failure = None
    for attempt in range(6):
        try:
            request = urllib.request.Request(servers[attempt % len(servers)], data=body, headers={
                "User-Agent": "GIS desktop client", "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(request, timeout=200) as response:
                raw = response.read()
                if response.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
            data = json.loads(raw)
        except (OSError, ValueError, EOFError) as e:
            failure = e
            log("INFO", f"Máy chủ bản đồ mở không trả lời ({e}), thử lại...")
            time.sleep(min(30, 3 * 2 ** attempt))
            continue
        if data.get("remark"):  # it gave up half way: a part would look like all there is
            raise ValueError(data["remark"])
        return data["elements"]
    raise OSError(f"Máy chủ OpenStreetMap không trả lời ({failure}). Hãy bấm Tải tiếp sau ít phút.")


def box_of(e):
    if e["type"] == "node":
        return e["lon"], e["lat"], e["lon"], e["lat"]
    b = e.get("bounds")
    return (b["minlon"], b["minlat"], b["maxlon"], b["maxlat"]) if b else None


def open_new(path):
    db = connect(path)
    db.executescript("create table if not exists element(id integer primary key, kind text, osm integer, tags text, body blob, "
                     "unique(kind, osm)); create virtual table if not exists box using rtree(id, x0, x1, y0, y1);"
                     "create table if not exists finished(tile text primary key);")
    return db


def keep(db, elements):
    for e in elements:
        box = box_of(e)
        if box is None:
            continue
        row = db.execute("insert or ignore into element(kind, osm, tags, body) values (?, ?, ?, ?)", (
            e["type"], e["id"], json.dumps(e.get("tags", {}), ensure_ascii=False),
            zlib.compress(json.dumps(e, ensure_ascii=False, separators=(",", ":")).encode())))
        if row.rowcount > 0:
            db.execute("insert into box values (?, ?, ?, ?, ?)", (row.lastrowid, box[0], box[2], box[1], box[3]))


def split(box, columns, rows):
    x, y = (np.linspace(box[i], box[i + 2], n + 1).round(5).tolist() for i, n in ((0, columns), (1, rows)))
    return [(x[c], y[r], x[c + 1], y[r + 1]) for r in range(rows) for c in range(columns)]


def fetch_osm(path, bbox, share):
    part = f"{path}.part"
    db = open_new(part)
    try:
        todo = split(bbox, *(math.ceil((bbox[i + 2] - bbox[i]) / TILE) for i in (0, 1)))[::-1]
        whole, seen = sum((t[2] - t[0]) * (t[3] - t[1]) for t in todo), 0.0
        had = {t for (t,) in db.execute("select tile from finished")}
        while todo:
            box = todo.pop()
            key = ",".join(map(str, box))
            if key not in had:
                try:
                    elements = ask(pack_query(box))
                except ValueError as e:
                    if min(box[2] - box[0], box[3] - box[1]) / 2 < SMALLEST:
                        raise RuntimeError(f"Máy chủ OpenStreetMap không trả hết dữ liệu ({e}). Hãy bấm Tải tiếp sau ít phút.") from e
                    todo += split(box, 2, 2)[::-1]
                    continue
                with db:
                    keep(db, elements)
                    db.execute("insert into finished values (?)", (key,))
            seen += (box[2] - box[0]) * (box[3] - box[1])
            progress(share[0] + (share[1] - share[0]) * seen / whole, share[2])
        count = db.execute("select count(*) from element").fetchone()[0]
    finally:
        db.close()
    os.replace(part, path)
    log("OK", f"{count} đối tượng của bản đồ mở")


# ------------------------------------------------------------ to look at
def rank_of(kind):
    kind = kind.removesuffix("_link")
    if kind in route.PATHS or kind == "service":
        return None
    return 0 if kind in route.MAIN else 1 if kind in ("secondary", "tertiary") else 2


def draw(folder, bbox):
    """The vectors and the pale ground of the area, as layers; returns the places, for a name."""
    path = os.path.join(folder, store.MAP)
    part = os.path.join(folder, "new_map.gpkg")
    if os.path.exists(part):
        os.remove(part)
    out = ogr.GetDriverByName("GPKG").CreateDataSource(part)
    layers = {}
    for name, kind, ranked in (("song", ogr.wkbLineString, False), ("duong", ogr.wkbLineString, True), ("dia_danh", ogr.wkbPoint, True)):
        layer = layers[name] = out.CreateLayer(name, terrain.wgs84(), kind)
        layer.CreateField(ogr.FieldDefn("ten", ogr.OFTString))
        if ranked:
            layer.CreateField(ogr.FieldDefn("hang", ogr.OFTInteger))
    places = []
    out.StartTransaction()

    def add(name, geometry, title, rank=None):
        f = ogr.Feature(layers[name].GetLayerDefn())
        f.SetField("ten", title)
        if rank is not None:
            f.SetField("hang", rank)
        f.SetGeometry(geometry)
        layers[name].CreateFeature(f)

    db = store.open_osm(os.path.join(folder, store.OSM))
    try:
        for kind, tags, body in db.execute("select kind, tags, body from element where kind != 'relation'"):
            tags = json.loads(tags)
            if kind == "node":
                if tags.get("place") in PLACES and bases.name_of(tags):
                    e = json.loads(zlib.decompress(body))
                    point = ogr.Geometry(ogr.wkbPoint)
                    point.AddPoint_2D(e["lon"], e["lat"])
                    places.append((PLACES[tags["place"]], bases.name_of(tags), (e["lon"], e["lat"])))
                    add("dia_danh", point, places[-1][1], places[-1][0])
                continue
            river = tags.get("waterway") in ("river", "canal")
            rank = rank_of(tags["highway"]) if "highway" in tags else None
            if not river and rank is None:
                continue
            line = ogr.Geometry(ogr.wkbLineString)
            for p in json.loads(zlib.decompress(body)).get("geometry", ()):
                if p:
                    line.AddPoint_2D(p["lon"], p["lat"])
            if line.GetPointCount() > 1:
                add("song" if river else "duong", line, tags.get("ref") or bases.name_of(tags), None if river else rank)
    finally:
        db.close()
    out.CommitTransaction()
    layer = None
    layers.clear()
    out = None
    os.replace(part, path)
    picture = os.path.join(folder, store.PICTURE)
    if not os.path.exists(picture):
        cells = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) * 3600 ** 2
        grid = terrain.make_grid(bbox, terrain.SCALE * max(1, math.ceil(math.sqrt(cells / 12e6))))
        dem = terrain._warp(os.path.join(folder, store.DEM), grid, "bilinear")
        classes = terrain._warp(os.path.join(folder, store.COVER), grid, "near")
        new = os.path.join(folder, "new_map.tif")
        terrain.write_background(new, dem, grid, (classes == route.WATER) | (classes == 0))
        ds = gdal.Open(new, gdal.GA_Update)
        ds.BuildOverviews("AVERAGE", [2, 4, 8, 16])
        ds = None
        os.replace(new, picture)
    return places


def name_for(places, region):
    """The largest place inside, the nearest one to the middle."""
    middle = (region[0] + region[2]) / 2, (region[1] + region[3]) / 2
    inside = [p for p in places if region[0] <= p[2][0] <= region[2] and region[1] <= p[2][1] <= region[3]]
    return min(inside, key=lambda p: (p[0], math.dist(p[2], middle)))[1] if inside else ""


# ---------------------------------------------------------------------- uses
def write_meta(folder, name, region, bbox, made=""):
    path = os.path.join(folder, store.META)
    with open(f"{path}.part", "w", encoding="utf-8") as f:
        json.dump({"name": name, "region": region, "bbox": bbox, "made": made, "content": store.CONTENT}, f, ensure_ascii=False)
    os.replace(f"{path}.part", path)


def make(folder, region, name):
    width, height = size_km(region)
    if not (-180 <= region[0] < region[2] <= 180 and -85 <= region[1] < region[3] <= 85):
        raise RuntimeError("Vùng không hợp lệ")
    if width * height > MAX_KM2:
        raise RuntimeError(f"Vùng quá rộng ({width:.0f} × {height:.0f} km), tối đa {MAX_KM2} km²")
    bbox = with_margin(region)
    os.makedirs(folder, exist_ok=True)
    write_meta(folder, name, region, bbox)
    dem, cover, osm = (os.path.join(folder, n) for n in (store.DEM, store.COVER, store.OSM))
    if not os.path.exists(dem):
        progress(1, "tải độ cao")
        fetch_raster("cop-dem-glo-30", "data", bbox, dem, (1, 12, "tải độ cao"))
        log("OK", "Xong độ cao")
    if not os.path.exists(cover):
        fetch_raster("esa-worldcover", "map", bbox, cover, (12, 30, "tải sông nước, lớp phủ"),
                     lambda i: i["properties"].get("esa_worldcover:product_version") == "2.0.0")
        log("OK", "Xong lớp phủ mặt đất")
    if not os.path.exists(osm):
        progress(30, "tải đường sá, công trình")
        fetch_osm(osm, bbox, (30, 90, "tải đường sá, công trình"))
    finish(folder, name, region, bbox)


def refresh(folder):
    p = store.read_pack(folder)
    if p is None:
        raise RuntimeError("Không đọc được vùng đã tải")
    new = os.path.join(folder, "new_osm.sqlite")
    progress(1, "tải đường sá, công trình")
    fetch_osm(new, p.bbox, (1, 90, "tải đường sá, công trình"))
    os.replace(new, os.path.join(folder, store.OSM))
    finish(folder, p.name, p.region, p.bbox)


def finish(folder, name, region, bbox):
    progress(92, "vẽ bản đồ nền")
    places = draw(folder, bbox)
    write_meta(folder, name or name_for(places, region) or f"Vùng tải ngày {date.today():%d/%m/%Y}", region, bbox, str(date.today()))


def copy_stream(source, target, done, whole, text):
    while block := source.read(1 << 22):
        target.write(block)
        done += len(block)
        progress(100 * done / max(1, whole), text)
    return done


def export(folder, file):
    pack = store.read_pack(folder)
    if pack is None or not pack.usable:
        raise RuntimeError("Vùng này chưa tải xong")
    names = [n for n in store.FILES if os.path.exists(os.path.join(folder, n))]
    whole, done = sum(os.path.getsize(os.path.join(folder, n)) for n in names), 0
    part = f"{file}.part"
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED) as z:
            z.comment = VERSION.encode()
            for n in names:
                with open(os.path.join(folder, n), "rb") as f, z.open(n, "w", force_zip64=True) as t:
                    done = copy_stream(f, t, done, whole, "ghi ra tệp")
        os.replace(part, file)
    finally:
        if os.path.exists(part):
            os.remove(part)


def bring_in(file, folder):
    """Only the files known here are taken out, under their own names. pack.json comes last: without it, nothing is there."""
    if os.path.exists(folder):
        raise RuntimeError("Thư mục đã có")
    try:
        with zipfile.ZipFile(file) as z:
            names = set(z.namelist())
            if z.comment != VERSION.encode() or not {store.META, store.DEM, store.COVER, store.OSM} <= names:
                raise RuntimeError("Tệp này không phải bản đồ ngoại tuyến của vGeoInt")
            infos = [z.getinfo(n) for n in reversed(store.FILES) if n in names]
            whole, done = sum(i.file_size for i in infos), 0
            os.makedirs(folder)
            if whole > shutil.disk_usage(folder).free:
                raise RuntimeError("Ổ đĩa không đủ chỗ trống")
            for i in infos:
                with z.open(i) as f, open(os.path.join(folder, i.filename), "wb") as t:
                    done = copy_stream(f, t, done, whole, "chép vào máy")
        pack = store.read_pack(folder)
        if pack is None or not pack.usable:
            raise RuntimeError("Tệp thiếu dữ liệu hoặc của phiên bản cũ")
    except Exception as e:
        clear(folder)
        if isinstance(e, (zipfile.BadZipFile, zlib.error, EOFError)):
            raise RuntimeError("Tệp bị hỏng hoặc không phải bản đồ ngoại tuyến của vGeoInt") from e
        raise


def clear(folder):
    """Takes away an area: its own files only, and the folder when nothing else is in it. pack.json first: what is left
    after a failure is no longer an area."""
    for n in (*store.FILES, "new_map.gpkg", "new_map.tif", "new_osm.sqlite"):
        for name in (n, f"{n}.part", f"{n}.aux.xml", f"{n}-wal", f"{n}-shm", f"{n}-journal", f"{n}.part-journal"):
            path = os.path.join(folder, name)
            if os.path.exists(path):
                os.remove(path)
    if os.path.isdir(folder) and not os.listdir(folder):
        os.rmdir(folder)


def main():
    parser = argparse.ArgumentParser(description="Areas for work without the Internet")
    parser.add_argument("--region", help="minLon,minLat,maxLon,maxLat (WGS 84)")
    parser.add_argument("--name", default="")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--export")
    parser.add_argument("--import", dest="bring")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    os.environ.pop(store.VARIABLE, None)  # the download must not be answered from what is stored
    sea.configure_network()
    ogr.UseExceptions()
    try:
        if args.export:
            export(args.output, args.export)
        elif args.bring:
            bring_in(args.bring, args.output)
        elif args.refresh:
            refresh(args.output)
        else:
            make(args.output, pc.parse_region(args.region), args.name.strip())
        progress(100, "xong")
        result(output=os.path.abspath(args.output), offline=os.path.abspath(args.export or args.output))
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
