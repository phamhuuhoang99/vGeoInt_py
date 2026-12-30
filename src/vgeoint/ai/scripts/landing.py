#!/usr/bin/env python3
"""Bãi đáp trực thăng: open, nearly level places around a point where a helicopter may land.

Free data, no account: heights (Copernicus DEM 30 m, of the surface: tree tops, roofs), land cover (ESA WorldCover 10 m, of
2021), roads and power lines (OpenStreetMap). A place is a circle of the wanted size without trees, houses, water, roads or
power lines, nowhere steeper than the limit; around it, the sides from which it can be flown in are looked for.
The land cover is years old: the newest clear Sentinel-2 image tells what has been built, paved or flooded since.
Runs with the GUI environment, on the CPU.

--output keeps the data of the area: another run around the same point does not download them again.
Writes landing.json there.
"""

import argparse
import json
import math
import os
import sys
from datetime import date, timedelta
from types import SimpleNamespace

import cv2
import numpy as np
from osgeo import osr

try:
    from vgeoint.ai.scripts import fire_monitor as fire
    from vgeoint.ai.scripts import flood_monitor as flood
    from vgeoint.ai.scripts import free_imagery_download as pc
    from vgeoint.ai.scripts import route, terrain
    from vgeoint.ai.scripts import sea_monitor as sea
    from vgeoint.ai.scripts import yearly_images as yearly
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import fire_monitor as fire
    import flood_monitor as flood
    import free_imagery_download as pc
    import route
    import sea_monitor as sea
    import terrain
    import yearly_images as yearly

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

log = pc.log
MAX_KM = 15  # radius
CELL = terrain.SCALE // route.FINE  # metres: 10
OPEN = {route.GRASS: "đồng cỏ", route.BARE: "đất trống"}
FIELDS = {route.CROPS: "ruộng, đất trồng"}
MOSS = 100  # low plants: as grass
TALL = {route.TREES: 10, route.MANGROVE: 10, route.BUILT: 8, route.SHRUB: 2}  # metres added to the surface heights, which
# show the tree tops and the roofs in part only
POWER_HEIGHT, POWER_SIDE = 30, 60  # metres: assumed height of a power line, ground left free on each side of it
ROAD_SIDE = 15  # metres: poles, trees, traffic
APPROACH, RATIO, TOLERANCE = 1000, 10, 2  # metres looked at outwards; 1 m up for 10 m; error of the heights
SIDES = ("Bắc", "Đông Bắc", "Đông", "Đông Nam", "Nam", "Tây Nam", "Tây", "Tây Bắc")
TRIED, WANTED = 60, 12  # places looked at more closely; places given
WEIGHTS = {"size": 0.25, "slope": 0.25, "sides": 0.25, "ground": 0.15, "road": 0.10}
# -- the newest image
RECENT, LOOKED_AT = 240, 4  # days; images whose clouds are looked at
ENOUGH, LEAST = 0.95, 0.2  # share of the area seen: no need of another image; not worth using
HARD, CLEAN_AIR = 900, 250  # blue reflectance x 10000 of concrete, roofs, roads, gravel; of dark ground without haze
WATER_SWIR, WET_SWIR = 450, 900
FAR_ROAD = 1500  # metres: no points for the road any more


def region_of(centre, radius_km):
    room = radius_km + APPROACH / 1000 + 0.2
    kx, ky = 111.32 * math.cos(math.radians(centre[1])), 110.574
    return centre[0] - room / kx, centre[1] - room / ky, centre[0] + room / kx, centre[1] + room / ky


def ways_query(bbox, radius_km):
    kinds = [*route.MAIN, "secondary", "tertiary", "unclassified", "residential", "living_street", "road", "track"]
    if radius_km <= 8:
        kinds.append("service")
    west, south, east, north = bbox
    box = f"({south:.5f},{west:.5f},{north:.5f},{east:.5f})"
    return (f'[out:json][timeout:60];(way["highway"~"^({"|".join(kinds)})(_link)?$"]{box};'
            f'way["power"~"^(line|minor_line)$"]{box};);out body geom qt;')


def split_ways(elements, grid):
    """(roads, power lines) with the coordinates of the grid."""
    power = [{**e, "tags": {"highway": "power"}} for e in elements if "power" in e.get("tags", {})]
    return (route.clean_roads([e for e in elements if "highway" in e.get("tags", {})], grid),
            route.clean_roads(power, grid))


def newest_image(bbox, grid, folder):
    """The newest image with few clouds: ({path, date}, blue, short-wave infrared, clear), or None."""
    today = date.today()
    passes = [p for p in sea.find_passes("s2", bbox, str(today - timedelta(days=RECENT)), str(today + timedelta(days=1)), 60)
              if flood.footprint(p[1], bbox) >= 0.5]
    # A clear one of last month rather than a cloudy one of last week
    passes.sort(key=lambda p: fire.cloudiness(p[1]) + 100 * (1 - flood.footprint(p[1], bbox)) + (today - p[0].date()).days / 6)
    best = None
    for when, items in passes[:LOOKED_AT]:
        items = yearly.needed(items, bbox)
        clear = yearly.read_clear(items, grid)
        if best is None or clear.mean() > best[0]:
            best = float(clear.mean()), when, items, clear
        if best[0] >= ENOUGH:
            break
    if best is None or best[0] < LEAST:
        return None
    share, when, items, clear = best
    offsets = [pc.s2_offset(i, "sentinel-2-l2a") for i in items]
    red, green, blue, swir = sea.read_many(items, [("B04", 10, "near"), ("B03", 10, "near"), ("B02", 10, "near"),
                                                   ("B11", 20, "bilinear")], grid, offsets)
    local = when.astimezone(fire.VN)
    path = os.path.join(folder, f"anh_{local:%Y%m%d}_{abs(hash(tuple(bbox))) % 10 ** 8}.tif")  # its own for each area
    sea.write_picture(path, [np.where(b > 0, np.clip(b / 2600, 0, 1) ** 0.8 * 254 + 1, 0).astype(np.uint8)
                             for b in (red, green, blue)], grid)
    log("OK", f"Ảnh Sentinel-2 {local:%d/%m/%Y}, quan sát được {100 * share:.0f} %")
    return {"path": os.path.abspath(path), "date": f"{local:%d/%m/%Y}"}, blue, swir, clear & (blue > 0) & (swir > 0)


def load_area(folder, centre, radius_km):
    """The data around the point, from `folder` when it has them, else downloaded into it."""
    bbox = region_of(centre, radius_km)
    key = {"centre": [round(c, 6) for c in centre], "radius": radius_km}
    meta, data, ways = (os.path.join(folder, n) for n in ("landing_area.json", "landing_data.npz", "landing_ways.json"))
    background = os.path.join(folder, route.BACKGROUND)
    grid = terrain.make_grid(bbox, terrain.SCALE)
    try:
        with open(meta, encoding="utf-8") as f:
            usable = json.load(f) == key
        with np.load(data) as f:
            dem, cover = f["dem"], f["cover"]
    except (OSError, ValueError, KeyError):
        usable = False
    if not usable:
        for path in (meta, ways):
            if os.path.exists(path):
                os.remove(path)
        progress(5, "bãi đáp: tải độ cao")
        dem, _ = terrain.copernicus(bbox, grid)
        progress(30, "bãi đáp: tải lớp phủ mặt đất")
        cover = route.fine_cover(bbox, grid)
        np.savez_compressed(data, dem=dem, cover=cover)
    _, water = route.summarize_cover(cover)
    if os.path.exists(ways):
        with open(ways, encoding="utf-8") as f:
            roads, power = json.load(f)
    else:
        progress(40, "bãi đáp: tải đường sá, đường dây điện")
        found = route.download_roads(ways_query(bbox, radius_km))
        roads, power = (None, None) if found is None else split_ways(found, grid)
        if roads is not None:
            with open(ways, "w", encoding="utf-8") as f:
                json.dump([roads, power], f, ensure_ascii=False)
            log("OK", f"{len(roads)} đoạn đường, {len(power)} đường dây điện")
        terrain.write_background(background, dem, grid, water, [
            (r["xy"], 0 if r["kind"] in route.MAIN else 1 if r["kind"] in ("secondary", "tertiary") else 2)
            for r in roads or ()])
    image = blue = swir = clear = None
    seen = os.path.join(folder, "landing_image.npz")
    if usable and os.path.exists(seen):
        with np.load(seen) as f:
            image, blue, swir, clear = json.loads(str(f["image"])), f["blue"], f["swir"], f["clear"]
    else:
        if os.path.exists(seen):
            os.remove(seen)
        progress(55, "bãi đáp: tải ảnh vệ tinh mới nhất")
        try:
            got = newest_image(bbox, route._finer(grid), folder)
        except Exception as e:  # the places can be found without it
            log("WARN", f"Không tải được ảnh Sentinel-2: {e}")
            got = None
        if got is not None:
            image, blue, swir, clear = got
            np.savez_compressed(seen, image=json.dumps(image), blue=blue.astype(np.uint16), swir=swir.astype(np.uint16),
                                clear=clear)
    with open(meta, "w", encoding="utf-8") as f:
        json.dump(key, f)
    return SimpleNamespace(grid=grid, dem=dem, cover=cover, roads=roads, power=power, image=image, blue=blue, swir=swir,
                           clear=clear)


# --------------------------------------------------------------------- places
def drawn(ways, shape, grid):
    """Cells under the lines."""
    out = np.zeros(shape, np.uint8)
    x0, _, _, y1, _, _ = grid.transform
    for w in ways or ():
        at = (np.asarray(w["xy"], float) - (x0, y1)) / (CELL, -CELL)
        cv2.polylines(out, [np.floor(at).astype(np.int32)], False, 1)
    return out > 0


def distance_to(mask):
    """Metres from each cell to the nearest one of `mask`."""
    if not mask.any():
        return np.full(mask.shape, 1e6, np.float32)
    return cv2.distanceTransform((~mask).astype(np.uint8), cv2.DIST_L2, cv2.DIST_MASK_PRECISE) * CELL


class Ground:
    """What is known of the ground, in cells of 10 m."""

    def __init__(self, area, max_slope, fields):
        self.cover = np.where(area.cover == MOSS, route.GRASS, area.cover)
        size = self.cover.shape[::-1]
        self.shape = self.cover.shape
        self.height = cv2.resize(area.dem.astype(np.float32), size, interpolation=cv2.INTER_LINEAR)
        self.slope = cv2.resize(route.slope_of(area.dem, area.grid.scale).astype(np.float32), size, interpolation=cv2.INTER_LINEAR)
        self.road = distance_to(drawn(area.roads, self.shape, area.grid))
        power = drawn(area.power, self.shape, area.grid)
        self.power = distance_to(power)
        open_ground = np.isin(self.cover, [*OPEN, *(FIELDS if fields else ())])
        self.free = open_ground & (self.slope <= max_slope) & (self.road >= ROAD_SIDE) & (self.power >= POWER_SIDE)
        self.seen, self.wet = np.zeros(self.shape, bool), np.zeros(self.shape, bool)
        if area.image is not None:
            self.seen = area.clear
            haze = np.clip(np.percentile(area.blue[area.clear], 2) - CLEAN_AIR, 0, 400) if area.clear.any() else 0
            self.free &= ~(self.seen & ((area.blue > HARD + haze) | (area.swir < WATER_SWIR)))
            self.wet = self.seen & (area.swir < WET_SWIR)
        # From the middle of a cell to the edge of the nearest one that is not free; the outside is not
        self.room = cv2.distanceTransform(np.pad(self.free, 1).astype(np.uint8), cv2.DIST_L2,
                                          cv2.DIST_MASK_PRECISE)[1:-1, 1:-1] * CELL - CELL / 2
        self.top = self.height.copy()  # of what stands there
        for kind, metres in TALL.items():
            self.top[self.cover == kind] += metres
        self.top[power] += POWER_HEIGHT


def open_sides(ground, row, column, radius):
    """For each of the SIDES: nothing stands above a line that rises 1:RATIO from the edge of the place outwards."""
    out = np.arange(CELL, APPROACH + 1, CELL)
    across = np.arange(-radius, radius + 1, CELL)
    angles = np.radians(np.arange(len(SIDES)) * 45)[:, None, None]
    along, side = (radius + out)[None, :, None], across[None, None, :]
    r = np.rint(row - (along * np.cos(angles) - side * np.sin(angles)) / CELL).astype(int)
    c = np.rint(column + (along * np.sin(angles) + side * np.cos(angles)) / CELL).astype(int)
    rows, columns = ground.shape
    inside = (r >= 0) & (r < rows) & (c >= 0) & (c < columns)
    top = ground.top[np.clip(r, 0, rows - 1), np.clip(c, 0, columns - 1)] - ground.height[row, column]
    blocked = inside & (top > TOLERANCE + out[None, :, None] / RATIO)
    return ~blocked.any(axis=(1, 2))


def ground_points(kind):
    return 1.0 if kind in OPEN else 0.5  # fields: wet, soft, sown


def look_at(ground, row, column, diameter, max_slope):
    radius = diameter / 2
    reach = math.ceil(radius / CELL)
    window = (slice(max(0, row - reach), row + reach + 1), slice(max(0, column - reach), column + reach + 1))
    rows, columns = np.ogrid[window]
    disc = np.hypot(rows - row, columns - column) * CELL <= max(radius, CELL)
    kinds, votes = np.unique(ground.cover[window][disc], return_counts=True)
    kind = int(kinds[votes.argmax()])
    slope = float(ground.slope[window][disc].max())
    wet = bool(ground.wet[window][disc].mean() > 0.3)
    sides = open_sides(ground, row, column, radius)
    wide = 2 * float(ground.room[row, column])
    road = float(ground.road[row, column])
    parts = {"size": min(1.0, wide / diameter - 1), "slope": max(0.0, 1 - slope / max_slope), "sides": float(sides.mean()),
             "ground": ground_points(kind) * (0.3 if wet else 1), "road": max(0.0, 1 - road / FAR_ROAD)}
    return {"row": row, "column": column, "wide": wide, "slope": slope, "kind": kind, "wet": wet, "checked": bool(ground.seen[window][disc].all()), "sides": sides, "road": road,
            "height": float(ground.height[row, column]), "power": float(ground.power[row, column]),
            "score": sum(WEIGHTS[k] * v for k, v in parts.items())}


def search(area, centre, radius_km, diameter, max_slope, fields):
    """(places, the best first; hectares of the ground on which a place fits). `centre`: in the CRS of the grid."""
    ground = Ground(area, max_slope, fields)
    x0, _, _, y1, _, _ = area.grid.transform
    rows, columns = np.ogrid[:ground.shape[0], :ground.shape[1]]
    away = np.hypot(x0 + (columns + 0.5) * CELL - centre[0], y1 - (rows + 0.5) * CELL - centre[1])
    fits = (ground.room >= diameter / 2) & (away <= radius_km * 1000)
    # A first idea of what is good, without the sides
    promise = (WEIGHTS["size"] * np.clip(2 * ground.room / diameter - 1, 0, 1)
               + WEIGHTS["slope"] * np.clip(1 - ground.slope / max_slope, 0, 1)
               + WEIGHTS["ground"] * np.where(np.isin(ground.cover, list(OPEN)), 1, 0.5) * np.where(ground.wet, 0.3, 1)
               + WEIGHTS["road"] * np.clip(1 - ground.road / FAR_ROAD, 0, 1)).astype(np.float32)
    promise[~fits] = -1
    apart = max(3 * diameter, radius_km * 1000 / 8)  # one place each, not ten in the same field
    places = []
    for _ in range(TRIED):
        row, column = np.unravel_index(int(promise.argmax()), promise.shape)
        if promise[row, column] < 0:
            break
        places.append(look_at(ground, int(row), int(column), diameter, max_slope))
        cv2.circle(promise, (int(column), int(row)), math.ceil(apart / CELL), -1.0, -1)
    usable = [p for p in places if p["sides"].any()]
    usable.sort(key=lambda p: -p["score"])
    to_degrees = osr.CoordinateTransformation(area.grid.srs, terrain.wgs84())
    found = []
    for p in usable[:WANTED]:
        x, y = x0 + (p["column"] + 0.5) * CELL, y1 - (p["row"] + 0.5) * CELL
        lon, lat, _ = to_degrees.TransformPoint(x, y)
        found.append({"lon": lon, "lat": lat, "wide": round(p["wide"]), "slope": round(p["slope"], 1),
                      "ground": {**OPEN, **FIELDS}[p["kind"]], "wet": p["wet"], "checked": p["checked"],
                      "height": round(p["height"]), "sides": [bool(s) for s in p["sides"]],
                      "road": round(p["road"]) if p["road"] < 1e5 else None,
                      "power": round(p["power"]) if p["power"] < 1e5 else None,
                      "distance": round(math.dist((x, y), centre)), "score": round(100 * p["score"])})
    return found, round(float(np.count_nonzero(fits)) * CELL ** 2 / 1e4, 1), len(places) - len(usable)


def main():
    parser = argparse.ArgumentParser(description="Places where a helicopter may land")
    parser.add_argument("--centre", required=True, help="lon,lat (WGS 84)")
    parser.add_argument("--radius", type=float, default=5, help="km")
    parser.add_argument("--diameter", type=float, default=50, help="Metres free of obstacles")
    parser.add_argument("--max_slope", type=float, default=7, help="Degrees")
    parser.add_argument("--fields", action="store_true", help="Cropland too")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    sea.configure_network()
    try:
        centre = tuple(float(v) for v in args.centre.split(","))
        if not 0 < args.radius <= MAX_KM:
            raise RuntimeError(f"Bán kính tìm tối đa {MAX_KM} km")
        os.makedirs(args.output, exist_ok=True)
        area = load_area(args.output, centre, args.radius)
        progress(85, "bãi đáp: tìm bãi")
        x, y, _ = osr.CoordinateTransformation(terrain.wgs84(), area.grid.srs).TransformPoint(*centre)
        places, hectares, closed = search(area, (x, y), args.radius, args.diameter, args.max_slope, args.fields)
        found = {"centre": centre, "radius": args.radius, "diameter": args.diameter, "max_slope": args.max_slope,
                 "fields": args.fields, "ways_known": area.roads is not None, "image": area.image, "hectares": hectares, "closed": closed,
                 "places": places}
        path = os.path.abspath(os.path.join(args.output, "landing.json"))
        with open(path, "w", encoding="utf-8") as f:
            json.dump(found, f, ensure_ascii=False)
        log("OK", f"{len(places)} bãi")
        progress(100, "xong")
        result(output=os.path.abspath(args.output), landing=path)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
