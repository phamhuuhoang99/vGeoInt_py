#!/usr/bin/env python3
"""Đường cơ động: the quickest way between two points, on foot or for a vehicle, on roads and across country.

Free data, no account: heights (Copernicus DEM 30 m), land cover (ESA WorldCover 10 m: water, forest, swamp...) and the
roads and bridges of OpenStreetMap. The ground is a grid whose cells have a speed (0 = closed); the roads are a network
of their own, laid over it, so that water is crossed on a bridge only. Runs with the GUI environment, on the CPU.

--avoid: zones (flood, fire, any polygons) and broken or forbidden places that the way must not use. Then the usual way is
found as well, to tell how much longer the detour is.

--output keeps the data of the area: another run between points of the same area does not download them again.
Writes route.json there.
"""

import argparse
import functools
import heapq
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from types import SimpleNamespace

import numpy as np
from osgeo import gdal, osr

try:
    from vgeoint.ai.scripts import free_imagery_download as pc
    from vgeoint.ai.scripts import offline_store, terrain
    from vgeoint.ai.scripts import sea_monitor as sea
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import free_imagery_download as pc
    import offline_store
    import sea_monitor as sea
    import terrain

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

log = pc.log
MAX_KM = 60  # between the two points, as the crow flies
MAX_CELLS = 600_000
FINE = 3  # cells of the land cover in one cell of the grid, each way
WATER_SHARE = 0.25  # of a cell; above, it is closed
BACKGROUND = "background.tif"  # for the figure of a report
AVOID_CELL = 10  # metres, of the zones to avoid as a grid
SHORTEST_CLOSED = 30  # metres of road in a zone: less is the edge of a pixel
BROKEN = 50  # metres of road, or of ground, around a broken place that is no bridge
ONE_BRIDGE = 40  # metres between the carriageways or the pieces of one bridge
REACH = 500  # metres from a point to the ground or the road where the way may begin
OVERPASS = ("https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter",
            "https://overpass-api.de/api/interpreter")

TREES, SHRUB, GRASS, CROPS, BUILT, BARE, WATER, WETLAND, MANGROVE = 10, 20, 30, 40, 50, 60, 80, 90, 95
COVER_NAMES = {TREES: "rừng, cây cối", SHRUB: "cây bụi", GRASS: "đồng cỏ", CROPS: "ruộng, đất trồng", BUILT: "khu dân cư",
               BARE: "đất trống", WETLAND: "đầm lầy", MANGROVE: "rừng ngập mặn"}
MAIN = ("motorway", "trunk", "primary")
SMALL = ("unclassified", "residential", "living_street", "service", "road")
PATHS = ("path", "footway", "steps", "cycleway", "pedestrian")


def _roads(main, secondary, tertiary, small, track, path):
    return {**dict.fromkeys(MAIN, main), "secondary": secondary, "tertiary": tertiary, **dict.fromkeys(SMALL, small),
            "track": track, **dict.fromkeys(PATHS, path)}


# km/h on flat ground: assumptions, for want of measurements. Absent or 0: closed
MODES = {
    "foot": {"slope": 35, "roads": _roads(5, 5, 5, 5, 4.5, 4),
             "cover": {TREES: 2.5, SHRUB: 3, GRASS: 4, CROPS: 3, BUILT: 4, BARE: 4, WETLAND: 1}},
    "wheeled": {"slope": 15, "roads": _roads(50, 40, 35, 20, 12, 0),
                "cover": {SHRUB: 6, GRASS: 12, CROPS: 6, BUILT: 5, BARE: 12}},
    "tracked": {"slope": 25, "roads": _roads(40, 35, 30, 20, 15, 0),
                "cover": {TREES: 4, SHRUB: 12, GRASS: 20, CROPS: 12, BUILT: 5, BARE: 20}},
}


# ---------------------------------------------------------------------- data
def region_of(start, end, wide=False):
    """(west, south, east, north) around the two points, with room for detours; `wide`: for long ones."""
    lat = (start[1] + end[1]) / 2
    kx, ky = 111.32 * math.cos(math.radians(lat)), 110.574
    distance = math.hypot((end[0] - start[0]) * kx, (end[1] - start[1]) * ky)
    if distance > MAX_KM:
        raise RuntimeError(f"Hai điểm cách nhau {distance:.0f} km, tối đa {MAX_KM} km")
    if distance < 0.03:
        raise RuntimeError("Hai điểm trùng nhau")
    room = min(max(8.0, 0.8 * distance), 20) if wide else min(max(2.0, 0.3 * distance), 10)
    return (min(start[0], end[0]) - room / kx, min(start[1], end[1]) - room / ky,
            max(start[0], end[0]) + room / kx, max(start[1], end[1]) + room / ky)


def grid_of(bbox):
    grid = terrain.make_grid(bbox, terrain.SCALE)
    cells = grid.width * grid.height
    if cells > MAX_CELLS:
        grid = terrain.make_grid(bbox, math.ceil(terrain.SCALE * math.sqrt(cells / MAX_CELLS)))
    return grid


def _finer(grid):
    x0, _, _, y1, _, _ = grid.transform
    scale = grid.scale / FINE
    return SimpleNamespace(**{**vars(grid), "scale": scale, "width": grid.width * FINE, "height": grid.height * FINE,
                              "transform": (x0, scale, 0, y1, 0, -scale)})


def land_cover(bbox, grid):
    """(class of each cell, share of water)."""
    return summarize_cover(fine_cover(bbox, grid))


def fine_cover(bbox, grid):
    """The classes on a grid FINE times finer; 0 = open sea."""
    fine = _finer(grid)
    stored = offline_store.cover(fine)
    if stored is not None:
        return stored
    items, _ = pc.search(SimpleNamespace(collection="esa-worldcover", start=None, end=None, platform=None,
                                         max_cloud=None), bbox, 50)
    items = [i for i in items if i["properties"].get("esa_worldcover:product_version") == "2.0.0"]
    if not items:
        raise RuntimeError("Khu vực không có dữ liệu lớp phủ (ngoài biển?)")
    jobs = [functools.partial(terrain._warp, pc.signed(i["assets"]["map"]["href"]), fine, "near", 4) for i in items]
    cover = np.zeros((fine.height, fine.width), np.uint8)
    for tile in sea.run_parallel(jobs):
        cover = np.where(cover == 0, np.where(tile > 0, tile, 0).astype(np.uint8), cover)
    return cover


def summarize_cover(cover):
    """From the fine cells to those of the grid. No class at all is open sea."""
    height, width = cover.shape[0] // FINE, cover.shape[1] // FINE
    blocks = cover.reshape(height, FINE, width, FINE).transpose(0, 2, 1, 3).reshape(height, width, FINE * FINE)
    classes = np.array(sorted(COVER_NAMES), np.uint8)
    merged = np.where(np.isin(blocks, (70, 100)), GRASS, blocks)
    counts = np.stack([(merged == c).sum(axis=2) for c in classes])
    water = np.isin(blocks, (0, WATER)).mean(axis=2).astype(np.float32)
    return np.where(counts.max(axis=0) > 0, classes[counts.argmax(axis=0)], WATER).astype(np.uint8), water


def road_query(bbox, area_km2):
    """The small roads and the paths are left out of large areas: too many of them, for little."""
    kinds = [*MAIN, "secondary", "tertiary", "unclassified"]
    if area_km2 <= 1500:
        kinds += ["residential", "living_street", "road", "track"]
    if area_km2 <= 400:
        kinds += ["service", *PATHS]
    west, south, east, north = bbox
    return (f'[out:json][timeout:60];way["highway"~"^({"|".join(kinds)})(_link)?$"]'
            f"({south:.5f},{west:.5f},{north:.5f},{east:.5f});out body geom qt;")


def download_roads(query):
    stored = offline_store.answer(query)
    if stored is not None:
        return stored
    body = urllib.parse.urlencode({"data": query}).encode()
    for attempt, url in enumerate(OVERPASS):
        try:
            request = urllib.request.Request(url, data=body, headers={"User-Agent": "GIS desktop client"})
            with urllib.request.urlopen(request, timeout=60) as response:
                data = json.loads(response.read())
            if data.get("remark") and not data["elements"]:  # the server gave up half way
                raise OSError(data["remark"])
            return data["elements"]
        except (OSError, ValueError) as e:
            log("INFO", f"Máy chủ đường sá không trả lời ({e}), thử lại...")
            time.sleep(attempt)
    return None


def clean_roads(elements, grid):
    """[{kind, name, bridge, nodes, xy}] with the coordinates of the grid."""
    ways, points = [], []
    for e in elements:
        tags = e.get("tags", {})
        if e.get("type") != "way" or tags.get("area") == "yes" or tags.get("access") in ("no", "private") or \
                None in e["geometry"] or len(e["nodes"]) != len(e["geometry"]):
            continue
        ways.append({"kind": tags["highway"].removesuffix("_link"), "name": tags.get("name") or tags.get("ref") or "",
                     "bridge": tags.get("bridge", "no") != "no", "nodes": e["nodes"]})
        points += [(p["lon"], p["lat"]) for p in e["geometry"]]
    if points:
        moved = osr.CoordinateTransformation(terrain.wgs84(), grid.srs).TransformPoints(points)
        at = 0
        for way in ways:
            n = len(way["nodes"])
            way["xy"] = [(round(x, 1), round(y, 1)) for x, y, _ in moved[at:at + n]]
            at += n
    return ways


def load_area(folder, start, end, wide=False):
    """The data of the area of the two points, from `folder` when it has them, else downloaded into it."""
    meta_path = os.path.join(folder, "area.json")
    try:
        with open(meta_path, encoding="utf-8") as f:
            bbox = json.load(f)["bbox"]
        usable = all(bbox[0] <= p[0] <= bbox[2] and bbox[1] <= p[1] <= bbox[3] for p in (start, end))
        # The way may need the ground around the points
        wanted = region_of(start, end, wide)
        shared = max(0, min(bbox[2], wanted[2]) - max(bbox[0], wanted[0])) * max(0, min(bbox[3], wanted[3]) - max(bbox[1], wanted[1]))
        usable &= shared >= 0.98 * (wanted[2] - wanted[0]) * (wanted[3] - wanted[1])
        # and not a much larger area, whose grid is coarser and has fewer roads
        usable &= (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) < 4 * (wanted[2] - wanted[0]) * (wanted[3] - wanted[1])
    except (OSError, ValueError, KeyError):
        usable = False
    if not usable:
        bbox = region_of(start, end, wide)
        if os.path.exists(meta_path):
            os.remove(meta_path)
    grid = grid_of(bbox)
    dem_path, cover_path, roads_path = (os.path.join(folder, n) for n in ("dem.tif", "cover.npz", "roads.json"))
    background = os.path.join(folder, BACKGROUND)
    if usable:
        ds = gdal.Open(dem_path)
        dem = ds.GetRasterBand(1).ReadAsArray()
        ds = None
        with np.load(cover_path) as f:
            cover, water = f["cover"], f["water"]
    else:
        progress(5, "đường: tải độ cao")
        log("INFO", "Tải độ cao Copernicus DEM 30 m...")
        dem, _ = terrain.copernicus(bbox, grid)
        terrain.write_raster(dem_path, dem, grid, terrain.NODATA)
        progress(30, "đường: tải sông nước, lớp phủ")
        log("INFO", "Tải lớp phủ mặt đất ESA WorldCover 10 m...")
        cover, water = land_cover(bbox, grid)
        terrain.write_background(background, dem, grid, water)
        np.savez_compressed(cover_path, cover=cover, water=water)
        if os.path.exists(roads_path):
            os.remove(roads_path)
    if os.path.exists(roads_path):
        with open(roads_path, encoding="utf-8") as f:
            roads = json.load(f)
    else:
        progress(50, "đường: tải đường sá, cầu")
        log("INFO", "Tải đường sá và cầu của OpenStreetMap...")
        found = download_roads(road_query(bbox, grid.width * grid.height * grid.scale ** 2 / 1e6))
        roads = None if found is None else clean_roads(found, grid)
        if roads is not None:
            with open(roads_path, "w", encoding="utf-8") as f:
                json.dump(roads, f, ensure_ascii=False)
            terrain.write_background(background, dem, grid, water, [
                (r["xy"], 0 if r["kind"] in MAIN else 1 if r["kind"] in ("secondary", "tertiary") else 2)
                for r in roads if r["kind"] not in PATHS])
            log("OK", f"{len(roads)} đoạn đường, {sum(r['bridge'] for r in roads)} cầu")
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump({"bbox": bbox}, f)
    return SimpleNamespace(grid=grid, dem=dem, cover=cover, water=water, roads=roads, dem_path=dem_path)


# --------------------------------------------------------------- what to avoid
class Closures:
    """Where the way must not go. `spec`: {"zones": a file of polygons or "", "marks": [[lon, lat, metres within which the road
    meant by the click lies]]}. A bridge stands over the flood: only a mark closes it."""

    def __init__(self, area, mode, spec):
        grid = area.grid
        x0, _, _, y1, _, _ = grid.transform
        self.x0, self.y1, self.roads, self.scale = x0, y1, area.roads or [], grid.scale
        self.width, self.height = (math.ceil(n * grid.scale / AVOID_CELL) for n in (grid.width, grid.height))
        self.zones = self._draw(spec["zones"], grid) if spec.get("zones") else np.zeros((self.height, self.width), bool)
        c, r = ((np.arange(n * FINE) + 0.5) / FINE * grid.scale / AVOID_CELL for n in (grid.width, grid.height))
        fine = self.zones[np.minimum(r.astype(int), self.height - 1)][:, np.minimum(c.astype(int), self.width - 1)]
        self.ground = fine.reshape(grid.height, FINE, grid.width, FINE).mean(axis=(1, 3)) >= WATER_SHARE
        self.bridges, self.circles, self.marks = set(), [], []
        speeds = MODES[mode]["roads"]
        to_grid = osr.CoordinateTransformation(terrain.wgs84(), grid.srs)
        for lon, lat, within in spec.get("marks", ()):
            self._mark(to_grid.TransformPoint(lon, lat)[:2], within, speeds)

    def _draw(self, path, grid):
        there = gdal.VectorTranslate("", path, format="MEM", dstSRS=grid.wkt)
        if there is None:
            raise RuntimeError("Không đọc được vùng phải tránh")
        picture = gdal.GetDriverByName("MEM").Create("", self.width, self.height, 1)
        picture.SetGeoTransform((self.x0, AVOID_CELL, 0, self.y1, 0, -AVOID_CELL))
        picture.SetProjection(grid.wkt)
        gdal.RasterizeLayer(picture, [1], there.GetLayer(0), burn_values=[1])
        return picture.ReadAsArray() > 0

    def _mark(self, point, within, speeds):
        """What a click on the map means: the bridge or the road beside it."""
        away = [(distance_to(way["xy"], point) - (20 if way["bridge"] else 0), i) for i, way in enumerate(self.roads)
                if speeds.get(way["kind"], 0) > 0]
        best, number = min(away, default=(math.inf, -1))
        if best > within:
            self.marks.append({"kind": "", "name": ""})
            self._close_circle(point)
            return
        way = self.roads[number]
        self.marks.append({"kind": "bridge" if way["bridge"] else "road", "name": way["name"]})
        if not way["bridge"]:
            self._close_circle(nearest_on(way["xy"], point))
            return
        # The other carriageway and the pieces before and after belong to it, a bridge that crosses it does not
        todo = [number]
        while todo:
            i = todo.pop()
            if i in self.bridges:
                continue
            self.bridges.add(i)
            one = self.roads[i]
            for j, other in enumerate(self.roads):
                if other["bridge"] and j not in self.bridges and abs(cosine(one["xy"], other["xy"])) > 0.8 and \
                        min(min(distance_to(one["xy"], p) for p in other["xy"]),
                            min(distance_to(other["xy"], p) for p in one["xy"])) <= ONE_BRIDGE:
                    todo.append(j)

    def _close_circle(self, point):
        self.circles.append(point)
        rows, columns = np.mgrid[0:self.ground.shape[0], 0:self.ground.shape[1]]
        x, y = self.x0 + (columns + 0.5) * self.scale, self.y1 - (rows + 0.5) * self.scale
        self.ground |= np.hypot(x - point[0], y - point[1]) <= BROKEN

    def of_way(self, number):
        """[(from, to)] in metres along a road: where it is closed."""
        way = self.roads[number]
        if number in self.bridges:
            return [(0.0, math.inf)]
        xy = np.array(way["xy"], float)
        lengths = np.hypot(*np.diff(xy, axis=0).T)
        whole = float(lengths.sum())
        if whole <= 0:
            return []
        along = np.concatenate([[0.0], np.cumsum(lengths)])
        count = max(1, math.ceil(whole / AVOID_CELL))
        step = whole / count
        at = (np.arange(count) + 0.5) * step
        x, y = np.interp(at, along, xy[:, 0]), np.interp(at, along, xy[:, 1])
        out = []
        if not way["bridge"]:
            c, r = ((v / AVOID_CELL).astype(int) for v in (x - self.x0, self.y1 - y))
            known = (c >= 0) & (r >= 0) & (c < self.width) & (r < self.height) & (x >= self.x0) & (y <= self.y1)
            hit = np.zeros(count, bool)
            hit[known] = self.zones[r[known], c[known]]
            out += [(a * step, b * step) for a, b in runs_of(hit) if (b - a) * step >= min(SHORTEST_CLOSED, whole) - 0.01]
        for px, py in self.circles:
            out += [(a * step, b * step) for a, b in runs_of(np.hypot(x - px, y - py) <= BROKEN)]
        return out


def runs_of(hit):
    """[(first, after the last)] of the stretches of True."""
    edges = np.flatnonzero(np.diff(np.concatenate([[0], hit.astype(np.int8), [0]])))
    return list(zip(edges[::2].tolist(), edges[1::2].tolist()))


def nearest_on(line, point):
    best = (math.inf, line[0])
    for a, b in zip(line, line[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = dx * dx + dy * dy
        t = min(1, max(0, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / length)) if length else 0
        p = (a[0] + t * dx, a[1] + t * dy)
        best = min(best, (math.dist(p, point), p))
    return best[1]


def distance_to(line, point):
    return math.dist(nearest_on(line, point), point)


def cosine(one, other):
    """Of the angle between two lines, end to end."""
    a, b = ((line[-1][0] - line[0][0], line[-1][1] - line[0][1]) for line in (one, other))
    return (a[0] * b[0] + a[1] * b[1]) / max(math.hypot(*a) * math.hypot(*b), 1e-9)


# -------------------------------------------------------------------- ground
def slope_of(dem, scale):
    """Degrees."""
    dy, dx = np.gradient(np.where(dem == terrain.NODATA, 0, dem).astype(float), scale)
    return np.degrees(np.arctan(np.hypot(dx, dy)))


def pace_of(area, mode, max_slope):
    """Seconds for a metre in each cell; inf = closed."""
    speeds = np.zeros(256)
    for kind, speed in MODES[mode]["cover"].items():
        speeds[kind] = speed
    speed = speeds[area.cover]
    slope = slope_of(area.dem, area.grid.scale)
    if mode == "foot":
        speed = speed * np.exp(-3.5 * np.tan(np.radians(slope)))  # Tobler
    else:
        speed = speed * np.maximum(0.2, 1 - slope / max(max_slope * 1.2, 1))
    closed = (speed <= 0) | (slope > max_slope) | (area.water >= WATER_SHARE) | (area.dem == terrain.NODATA)
    with np.errstate(divide="ignore"):
        return np.where(closed, np.inf, 3.6 / speed), slope


def network(roads, mode, dem, grid, closures=None):
    """(positions, neighbours, {(i, j): metres} that are closed) of the roads that `mode` can use; neighbours[i] =
    [(j, seconds, number of the way)]. The positions are the same with and without closures. Long straight stretches get points in between, where they can be left."""
    speeds = MODES[mode]["roads"]
    index, xy, neighbours, closed = {}, [], [], {}

    def node(key, position):
        i = index.get(key)
        if i is None:
            i = index[key] = len(xy)
            xy.append(position)
            neighbours.append([])
        return i

    x0, _, _, y1, _, _ = grid.transform
    step = 2 * grid.scale

    def height(x, y):
        c, r = int((x - x0) / grid.scale), int((y1 - y) / grid.scale)
        return float(dem[r, c]) if 0 <= r < grid.height and 0 <= c < grid.width else 0.0

    for number, way in enumerate(roads or ()):
        speed = speeds.get(way["kind"], 0)
        if speed <= 0:
            continue
        pace = 3.6 / speed
        shut, walked = closures.of_way(number) if closures else [], 0.0
        for (ka, a), (kb, b) in zip(zip(way["nodes"], way["xy"]), zip(way["nodes"][1:], way["xy"][1:])):
            length = math.dist(a, b)
            # The heights include trees and roofs, so a grade counts over a longer stretch only
            grade = min(abs(height(*a) - height(*b)) / max(length, 90), 0.3) if not way["bridge"] else 0
            slower = math.exp(3.5 * grade) if mode == "foot" else 1 + 3 * grade
            parts = 1 if way["bridge"] else max(1, math.ceil(length / step))  # a bridge is left at its ends only
            before = node(ka, tuple(a))
            for i in range(1, parts + 1):
                here = node(kb, tuple(b)) if i == parts else node((number, ka, kb, i), (
                    a[0] + (b[0] - a[0]) * i / parts, a[1] + (b[1] - a[1]) * i / parts))
                seconds = length / parts * pace * slower
                begin, stop = walked + length * (i - 1) / parts, walked + length * i / parts
                if any(a < stop - 0.01 and b > begin + 0.01 for a, b in shut):
                    closed[before, here] = closed[here, before] = sum(max(0.0, min(b, stop) - max(a, begin)) for a, b in shut)
                else:
                    neighbours[before].append((here, seconds, number))
                    neighbours[here].append((before, seconds, number))
                before = here
            walked += length
    return xy, neighbours, closed


# --------------------------------------------------------------------- search
class Search:
    """Nodes: the cells (row * width + column, with a closed border around the grid), then the roads."""

    def __init__(self, area, mode, max_slope, closures=None):
        self.area, self.grid = area, area.grid
        pace, self.slope = pace_of(area, mode, max_slope)
        if closures is not None:
            pace = np.where(closures.ground, np.inf, pace)
        shut = closures.ground if closures is not None else np.zeros(pace.shape, bool)
        self.width, self.height = self.grid.width + 2, self.grid.height + 2
        self.pace = np.pad(pace, 1, constant_values=np.inf)
        self.water = np.pad(area.water >= WATER_SHARE, 1, constant_values=True)
        self.shut = np.pad(shut, 1, constant_values=False)
        self.xy, self.neighbours, self.closed = network(area.roads, mode, area.dem, self.grid, closures)
        self.cells = self.width * self.height
        self.fastest = max([*MODES[mode]["cover"].values(), *(MODES[mode]["roads"].values() if self.xy else ())]) / 3.6
        # Where the roads are joined to the ground: not on a bridge, whose cells are water
        self.links = {}
        for i, (x, y) in enumerate(self.xy):
            cell = self.cell(x, y)
            if cell is not None and math.isfinite(self.pace.flat[cell]):
                self.links.setdefault(cell, []).append(i)

    def cell(self, x, y):
        x0, scale, _, y1, _, _ = self.grid.transform
        c, r = math.floor((x - x0) / scale), math.floor((y1 - y) / scale)
        return (r + 1) * self.width + c + 1 if 0 <= c < self.grid.width and 0 <= r < self.grid.height else None

    def position(self, node):
        if node >= self.cells:
            return self.xy[node - self.cells]
        x0, scale, _, y1, _, _ = self.grid.transform
        r, c = divmod(node, self.width)
        return x0 + (c - 0.5) * scale, y1 - (r - 0.5) * scale

    def dry(self, a, b, leaving):
        """No water on the straight line between two positions, nor anything to avoid unless one is `leaving` it."""
        count = max(2, math.ceil(math.dist(a, b) / self.grid.scale * 2) + 1)
        cells = [self.cell(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t) for t in np.linspace(0, 1, count)]
        return not any(c is None or self.water.flat[c] or self.shut.flat[c] and not leaving for c in cells)

    def ends(self, point, name):
        """[(node, seconds)] by which the way may begin at a point: its own cell, or what is near when that is closed
        (a house, a wood beside a road). Never on the other side of water."""
        own = self.cell(*point)
        if own is None:
            raise RuntimeError(f"{name} nằm ngoài khu vực")
        near = int(REACH / self.grid.scale) + 1
        r, c = divmod(own, self.width)
        rows, columns = np.mgrid[max(0, r - near):min(self.height, r + near + 1), max(0, c - near):min(self.width, c + near + 1)]
        around = (rows * self.width + columns).ravel()
        far = np.hypot(rows.ravel() - r, columns.ravel() - c) * self.grid.scale
        if self.water.flat[own]:  # clicked on water: from the nearest bank, or from the bridge under the point
            land = np.where(self.water.flat[around], np.inf, far)
            bridge = min(((math.dist(p, point), i) for i, p in enumerate(self.xy)), default=(math.inf, 0))
            if bridge[0] <= 2 * self.grid.scale:
                return [(self.cells + bridge[1], 0.0)]
            if not land.min() <= REACH:
                raise RuntimeError(f"{name} nằm trên mặt nước")
            point = self.position(int(around[land.argmin()]))
            own = self.cell(*point)
        if math.isfinite(self.pace.flat[own]):
            found = [(own, 0.0)]
        else:
            found = [(int(n), 0.0) for n in around[np.isfinite(self.pace.flat[around]) & (far <= REACH)]]
        found += [(self.cells + i, 0.0) for i, p in enumerate(self.xy)
                  if abs(p[0] - point[0]) <= REACH and math.dist(p, point) <= REACH]
        slow = 3.6 / 0.3  # so slow that the way comes as near as it can, over any ground that is open
        found = [(n, math.dist(self.position(n), point) * slow) for n, _ in found
                 if n == own or self.dry(self.position(n), point, bool(self.shut.flat[own]))]
        if not found:
            raise RuntimeError(f"{name}: xung quanh không có chỗ nào đi được với loại phương tiện và độ dốc này")
        return found

    def run(self, start, end):
        """[(node, way that led there or None for the ground)], None when there is no way."""
        goals = dict(self.ends(end, "Điểm đến"))
        sources = self.ends(start, "Điểm xuất phát")
        cells, width = self.cells, self.width
        pace = self.pace.ravel().tolist()
        side = self.grid.scale / 2
        slant = side * math.sqrt(2)
        moves = ((1, side, 0, 0), (-1, side, 0, 0), (width, side, 0, 0), (-width, side, 0, 0),
                 (width + 1, slant, width, 1), (width - 1, slant, width, -1), (-width + 1, slant, -width, 1),
                 (-width - 1, slant, -width, -1))
        ex, ey = end
        fastest, reach = self.fastest, REACH * 2
        inf = math.inf
        positions = self.position

        def left(node):
            x, y = positions(node)
            return max(0.0, math.hypot(x - ex, y - ey) - reach) / fastest

        best, came, queue = {}, {}, []
        for node, seconds in sources:
            if seconds < best.get(node, inf):
                best[node] = seconds
                came[node] = (None, None)
                heapq.heappush(queue, (seconds + left(node), seconds, node))
        finish, arrived, done, count = inf, None, set(), 0
        whole = max(math.dist(start, end), 1)
        while queue:
            estimate, seconds, node = heapq.heappop(queue)
            if estimate >= finish:
                break
            if node in done:
                continue
            done.add(node)
            count += 1
            if count % 50000 == 0:
                progress(65 + 25 * max(0, 1 - left(node) * fastest / whole), "đường: tìm lối đi")
            if node in goals and seconds + goals[node] < finish:
                finish, arrived = seconds + goals[node], node
            onward = []
            if node >= cells:
                x, y = self.xy[node - cells]
                onward = [(cells + n, s, way) for n, s, way in self.neighbours[node - cells]]
                cell = self.cell(x, y)
                if cell is not None and pace[cell] < inf:
                    onward.append((cell, math.dist((x, y), positions(cell)) * pace[cell], None))
            else:
                here = pace[node]
                for move, length, one, other in moves:
                    p = pace[node + move]
                    # Not between two closed cells that touch by a corner
                    if p < inf and (not one or (pace[node + one] < inf and pace[node + other] < inf)):
                        onward.append((node + move, length * (here + p), None))
                for n in self.links.get(node, ()):
                    onward.append((cells + n, math.dist(self.xy[n], positions(node)) * here, None))
            for n, s, way in onward:
                total = seconds + s
                if total < best.get(n, inf):
                    best[n] = total
                    came[n] = (node, way)
                    heapq.heappush(queue, (total + left(n), total, n))
        if arrived is None:
            return None
        path, node = [], arrived
        while node is not None:
            before, way = came[node]
            path.append((node, way))
            node = before
        return path[::-1]

    def closed_on(self, path):
        """Metres of a way, found without the closures of this search, that are closed here."""
        total = 0.0
        for (a, _), (b, way) in zip(path, path[1:]):
            if way is not None:
                total += self.closed.get((a - self.cells, b - self.cells), 0.0)
            elif not all(math.isfinite(self.pace.flat[self.cell(*self.position(n))]) for n in (a, b)):
                total += math.dist(self.position(a), self.position(b))
        return total

    # ------------------------------------------------------------ the result
    def ground_seconds(self, a, b):
        """Time on the straight line between two positions; inf when it meets something closed."""
        length = math.dist(a, b)
        count = max(2, math.ceil(length / self.grid.scale * 3) + 1)
        paces = [self.pace.flat[self.cell(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)]
                 for t in np.linspace(0, 1, count)]
        return length * float(np.mean(paces))

    def straighten(self, points):
        """The steps from cell to cell become straight lines where these are no slower."""
        kept, at = [points[0]], 0
        while at < len(points) - 1:
            ahead, taken = min(len(points) - 1, at + 40), at + 1
            walked = [0.0]
            for a, b in zip(points[at:ahead], points[at + 1:ahead + 1]):
                walked.append(walked[-1] + self.ground_seconds(a, b))
            for to in range(ahead, at + 1, -1):
                if self.ground_seconds(points[at], points[to]) <= walked[to - at] * 1.02:
                    taken = to
                    break
            kept.append(points[taken])
            at = taken
        return kept

    def sections(self, path, start, end):
        """The way cut where it changes: [{kind: road / bridge / ground, name, xy, length, seconds, slope}]."""
        runs = []
        for (a, _), (b, way) in zip(path, path[1:]):
            if not runs or runs[-1][0] != way:
                runs.append((way, [self.position(a)]))
            runs[-1][1].append(self.position(b))
        out = []
        for way, points in runs:
            if way is None:
                points = self.straighten(points)
                seconds = sum(self.ground_seconds(a, b) for a, b in zip(points, points[1:]))
                cells = [self.cell(*p) for a, b in zip(points, points[1:])
                         for p in zip(np.linspace(a[0], b[0], 20), np.linspace(a[1], b[1], 20))]
                rows, columns = np.divmod(np.array(cells), self.width)
                cover = self.area.cover[rows - 1, columns - 1]
                kinds, counts = np.unique(cover, return_counts=True)
                entry = {"kind": "ground", "name": COVER_NAMES.get(int(kinds[counts.argmax()]), ""),
                         "slope": round(float(self.slope[rows - 1, columns - 1].max()), 1)}
            else:
                road = self.area.roads[way]
                seconds = None
                entry = {"kind": "bridge" if road["bridge"] else "road", "name": road["name"], "class": road["kind"]}
            entry.update(xy=points, length=sum(math.dist(a, b) for a, b in zip(points, points[1:])), seconds=seconds)
            out.append(entry)
        # The time on the roads is that of the search
        times = {}
        for (a, _), (b, way) in zip(path, path[1:]):
            if way is not None:
                times[(a, b)] = min(s for n, s, w in self.neighbours[a - self.cells] if n == b - self.cells and w == way)
        i = 0
        steps = [(way, times.get((a, b))) for (a, _), (b, way) in zip(path, path[1:])]
        for entry, (way, _) in zip(out, runs):
            total = 0.0
            while i < len(steps) and steps[i][0] == way:
                total += steps[i][1] or 0
                i += 1
            if way is not None:
                entry["seconds"] = total
        merged = []
        for entry in out:
            if entry["length"] < 0.5:
                continue
            last = merged[-1] if merged else None
            if last and (last["kind"], last["name"]) == (entry["kind"], entry["name"]):
                last["xy"] += entry["xy"][1:]
                last["length"] += entry["length"]
                last["seconds"] += entry["seconds"]
                if "slope" in entry:
                    last["slope"] = max(last["slope"], entry["slope"])
            else:
                merged.append(entry)
        return merged


class NoWay(RuntimeError):
    pass


def find(area, mode, max_slope, start, end):
    """The result for the dialog; `start`, `end` in the coordinates of the grid."""
    search = Search(area, mode, max_slope)
    return tell(search, search.run(start, end), mode, max_slope, start, end)


def find_detour(area, mode, max_slope, start, end, spec):
    """The way that uses nothing of `spec` (see Closures), with the usual one in "avoid" to compare. NoWay: there is none
    here; its `usual` is what to show instead."""
    closures = Closures(area, mode, spec)
    search = Search(area, mode, max_slope)
    path = search.run(start, end)
    usual = tell(search, path, mode, max_slope, start, end)
    around = Search(area, mode, max_slope, closures)
    metres = round(around.closed_on(path))
    usual["avoid"] = {"state": "same", "marks": closures.marks, "metres": metres}
    if not metres:
        return usual
    log("INFO", f"Đường bình thường qua {metres} m phải tránh, tìm đường tránh...")
    progress(80, "đường: tìm đường tránh")
    try:
        other = around.run(start, end)
        reason = "" if other is not None else "Mọi lối đi trong khu vực đã xét đều qua chỗ phải tránh"
    except RuntimeError as e:  # an end lies deep in a zone
        other, reason = None, str(e)
    if other is None:
        usual["avoid"].update(state="none", reason=reason)
        failure = NoWay(reason)
        failure.usual = usual
        raise failure
    found = tell(around, other, mode, max_slope, start, end)
    found["avoid"] = {"state": "detour", "marks": closures.marks, "metres": metres, "usual": {
        "length": usual["length"], "seconds": usual["seconds"], "lines": [s["points"] for s in usual["sections"]]}}
    return found


def tell(search, path, mode, max_slope, start, end):
    area = search.area
    if path is None:
        raise RuntimeError("Không có lối đi giữa hai điểm với loại phương tiện và độ dốc này trong khu vực đã xét"
                           + ("" if area.roads is not None else " (chưa tải được đường sá và cầu)"))
    sections = search.sections(path, start, end)
    if not sections:
        raise RuntimeError("Hai điểm quá gần nhau")
    gaps = [math.dist(start, sections[0]["xy"][0]), math.dist(end, sections[-1]["xy"][-1])]
    back = osr.CoordinateTransformation(area.grid.srs, terrain.wgs84())
    for s in sections:
        s["points"] = [(round(x, 7), round(y, 7)) for x, y, _ in back.TransformPoints([tuple(map(float, p)) for p in s["xy"]])]
        s["length"], s["seconds"] = round(s["length"], 1), round(s["seconds"])
    return {"kind": "route", "mode": mode, "max_slope": max_slope, "sections": sections,
            "length": round(sum(s["length"] for s in sections)), "seconds": sum(s["seconds"] for s in sections),
            "road": round(sum(s["length"] for s in sections if s["kind"] != "ground")),
            "bridges": sum(s["kind"] == "bridge" for s in sections),
            "slope": max((s.get("slope", 0) for s in sections), default=0), "roads_known": area.roads is not None,
            "scale": area.grid.scale, "gaps": [round(g) if g > 1.5 * area.grid.scale else 0 for g in gaps]}


def main():
    parser = argparse.ArgumentParser(description="Quickest way between two points")
    parser.add_argument("--start", required=True, help="lon,lat (WGS 84)")
    parser.add_argument("--end", required=True, help="lon,lat (WGS 84)")
    parser.add_argument("--mode", choices=list(MODES), default="wheeled")
    parser.add_argument("--max_slope", type=float, help="Degrees, off the roads")
    parser.add_argument("--avoid", help="JSON file, see Closures")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    sea.configure_network()
    try:
        start, end = (tuple(float(v) for v in p.split(",")) for p in (args.start, args.end))
        region_of(start, end)
        os.makedirs(args.output, exist_ok=True)
        spec = None
        if args.avoid:
            with open(args.avoid, encoding="utf-8") as f:
                spec = json.load(f)
        slope = args.max_slope or MODES[args.mode]["slope"]

        def look(folder, wide=False):
            os.makedirs(folder, exist_ok=True)
            area = load_area(folder, start, end, wide)
            if wide and area.roads is None:
                raise RuntimeError("chưa tải được đường sá")
            progress(65, "đường: tìm lối đi")
            to_grid = osr.CoordinateTransformation(terrain.wgs84(), area.grid.srs)
            a, b = (tuple(to_grid.TransformPoint(*p)[:2]) for p in (start, end))
            found = find(area, args.mode, slope, a, b) if spec is None else find_detour(area, args.mode, slope, a, b, spec)
            return {**found, "data": os.path.abspath(folder)}

        try:
            found = look(args.output)
        except NoWay as e:
            log("INFO", f"{e}. Xét khu vực rộng hơn...")
            found = {**e.usual, "data": os.path.abspath(args.output)}
            try:
                found = look(os.path.join(args.output, "rong"), wide=True)
            except NoWay as again:
                found = {**again.usual, "data": os.path.abspath(os.path.join(args.output, "rong"))}
            except (RuntimeError, OSError) as failure:  # no answer to the larger download: the usual way is still told
                log("WARN", f"Khu vực rộng hơn: {failure}")
                found["avoid"]["narrow"] = True  # there may be a way that was not looked for
        path = os.path.abspath(os.path.join(args.output, "route.json"))
        with open(path, "w", encoding="utf-8") as f:
            json.dump(found, f, ensure_ascii=False)
        log("OK", f"{found['length'] / 1000:.1f} km, {found['bridges']} cầu")
        progress(100, "xong")
        result(output=os.path.abspath(args.output), route=path)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
