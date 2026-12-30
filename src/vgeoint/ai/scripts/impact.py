#!/usr/bin/env python3
"""Đánh giá ảnh hưởng: which roads, bridges, settlements, hospitals... of OpenStreetMap lie in the zones that Giám sát ngập lụt
or Giám sát cháy has found, and which settlements have no road left to the outside.

Free data, no account; nothing new is recognized on images. The zones have pixels of 10 or 20 m (hot spots: 375 m), so a road
on a dyke through flooded fields counts as flooded: the results are suspicions. The water that radar does not see (between
houses, under trees) is missing here too.
Runs with the GUI environment, on the CPU. Writes impact.json, and a pale picture of the ground for a report, into --output.
"""

import argparse
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
from osgeo import gdal, ogr, osr

try:
    from vgeoint.ai.scripts import bases, terrain
    from vgeoint.ai.scripts import infrastructure as infra
    from vgeoint.ai.scripts import sea_monitor as sea
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import bases
    import infrastructure as infra
    import sea_monitor as sea
    import terrain

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

log = bases.log
FLOOD, BURNT, SPOTS = "flood", "burnt", "spots"
NEAR = {FLOOD: 200, BURNT: 500, SPOTS: 1000}  # metres from a zone at which a place is still told
CELL = 10  # metres, of the zones as a grid
STEP = 10  # metres between the points at which a road is looked at
GAP = 5  # cells: pieces of one road less than twice this apart are one stretch
SHORTEST = 30  # metres of road: less is the edge of a pixel
AROUND = 500  # metres around the middle of a settlement
SHARE = 0.1  # of that ground, or of the grounds of a hospital: from here on it is hit
REACH = 1500  # metres from a settlement to its road, where it has none within AROUND
BESIDE = (6, 40)  # metres between the two carriageways of a road, which is measured once
SMALL_ROADS_KM2 = 1500  # in larger regions the residential roads are too many to load

ROAD, SMALL, BRIDGE, CUT, DWELLING, HEALTH, SCHOOL, SUPPLY, OTHER = (
    "duong", "duong_nho", "cau", "chia_cat", "dan_cu", "y_te", "truong", "dien_xang", "khac")
GROUPS = (CUT, ROAD, BRIDGE, DWELLING, HEALTH, SCHOOL, SUPPLY, OTHER, SMALL)
GROUP_OF = {infra.HOSPITAL: HEALTH, infra.POWER: SUPPLY, infra.FUEL: SUPPLY, infra.PUMP: SUPPLY, infra.PORT: OTHER,
            infra.STATION: OTHER, infra.WATER: OTHER}
LARGE_KINDS = {"motorway": "Cao tốc", "trunk": "Quốc lộ, đường trục", "primary": "Đường chính", "secondary": "Đường khu vực",
               "tertiary": "Đường liên xã"}
SMALL_KINDS = {"unclassified": "Đường nhỏ ngoài khu dân cư", "residential": "Đường trong khu dân cư",
               "living_street": "Đường trong khu dân cư", "road": "Đường nhỏ ngoài khu dân cư", "link": "Đường nhánh, đường nối"}
SETTLEMENTS = {"town": "Thị trấn", "village": "Xã, làng", "hamlet": "Thôn, xóm", "suburb": "Phường, xã", "quarter": "Khu phố, thôn",
               "neighbourhood": "Khu dân cư", "isolated_dwelling": "Nhà ở lẻ"}
SERVICES = {"clinic": (HEALTH, "Phòng khám, trạm y tế"), "doctors": (HEALTH, "Phòng khám, trạm y tế"), "school": (SCHOOL, "Trường học"),
            "townhall": (OTHER, "Trụ sở chính quyền")}


def query(bbox, small_roads):
    west, south, east, north = bbox
    box = f"({south:.5f},{west:.5f},{north:.5f},{east:.5f})"
    kinds = [*LARGE_KINDS, "unclassified", *(("residential", "living_street", "road") if small_roads else ())]
    return ("[out:json][timeout:55];("
            f'way["highway"~"^({"|".join(kinds)})(_link)?$"]{box};way["railway"="rail"]{box};'
            f'node["place"~"^({"|".join(SETTLEMENTS)})$"]{box};nwr["amenity"~"^({"|".join(SERVICES)})$"]{box};'
            f"{infra.wanted(box)});out body geom qt;")


# ------------------------------------------------------------------- the zones
class Metres(bases.Plane):
    """The metres of the UTM zone, in which the zones are drawn."""

    def __init__(self, srs, centre):
        self.centre = centre
        self.there = osr.CoordinateTransformation(terrain.wgs84(), srs)
        self.back = osr.CoordinateTransformation(srs, terrain.wgs84())

    def xy(self, lon, lat):
        return self.there.TransformPoint(lon, lat)[:2]

    def lonlat(self, x, y):
        return self.back.TransformPoint(x, y)[:2]

    def all_xy(self, points):
        return np.array(self.there.TransformPoints(points), float).reshape(-1, 3)[:, :2]


class Zones:
    """The zones on a grid of CELL metres: is a point inside, how far is it from them, how much of the ground around it."""

    def __init__(self, inside, x0, y1):
        self.inside, self.x0, self.y1 = inside, x0, y1
        self.height, self.width = inside.shape
        self.away = cv2.distanceTransform((~inside).astype(np.uint8), cv2.DIST_L2, 5) * CELL if inside.any() else \
            np.full(inside.shape, 1e9, np.float32)
        size = 2 * AROUND // CELL + 1
        self.around = cv2.blur(inside.astype(np.float32), (size, size), borderType=cv2.BORDER_REPLICATE)

    def at(self, values, x, y, beyond):
        """`values` at points; `beyond` outside the grid."""
        c, r = np.floor((np.asarray(x) - self.x0) / CELL).astype(int), np.floor((self.y1 - np.asarray(y)) / CELL).astype(int)
        known = (c >= 0) & (r >= 0) & (c < self.width) & (r < self.height)
        return np.where(known, values[np.clip(r, 0, self.height - 1), np.clip(c, 0, self.width - 1)], beyond)

    def has(self, x, y):
        return self.at(self.inside, x, y, False)

    def distance(self, x, y):
        return self.at(self.away, x, y, 1e9)

    def of_shape(self, shape):
        """(metres to the nearest zone, share of the grounds inside) of a point, line or area."""
        points = np.array(vertices(shape))
        away = float(self.distance(points[:, 0], points[:, 1]).min())
        if shape.GetDimension() < 2:
            return away, 0.0
        w, e, s, n = shape.GetEnvelope()
        x, y = np.meshgrid(np.arange(w, e + CELL, CELL), np.arange(s, n + CELL, CELL))
        rings = [np.array([(part.GetX(i), part.GetY(i)) for i in range(part.GetPointCount())]) for part in outer_rings(shape)]
        mask = np.zeros(x.shape, np.uint8)
        cv2.fillPoly(mask, [np.round((ring - (w, s)) / CELL).astype(np.int32) for ring in rings if len(ring)], 1)
        wet = self.has(x, y)[mask > 0]
        share = float(wet.mean()) if wet.size else 0.0
        return 0.0 if share else away, share


def outer_rings(shape):
    if shape.GetGeometryName() == "POLYGON":
        return [shape.GetGeometryRef(0)]
    return [ring for i in range(shape.GetGeometryCount()) for ring in outer_rings(shape.GetGeometryRef(i))]


def vertices(shape):
    if shape.GetGeometryCount():
        return [p for i in range(shape.GetGeometryCount()) for p in vertices(shape.GetGeometryRef(i))]
    return [(shape.GetX(i), shape.GetY(i)) for i in range(shape.GetPointCount())]


def read_zones(path, layer_name, where, bbox):
    """(Zones, coordinate system) from the result of a monitoring, in its own UTM zone."""
    ds = gdal.OpenEx(path, gdal.OF_VECTOR)
    layer = ds.GetLayerByName(layer_name) if ds else None
    if layer is None:
        raise RuntimeError("Không mở được kết quả giám sát (file đã bị xóa hoặc di chuyển?)")
    srs = layer.GetSpatialRef().Clone()
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    if not srs.IsProjected():
        raise RuntimeError("Kết quả giám sát không ở hệ tọa độ mét")
    layer.SetAttributeFilter(where)
    x0, y0, x1, y1 = osr.CoordinateTransformation(terrain.wgs84(), srs).TransformBounds(*bbox, 21)
    x0, y1 = math.floor(x0 / CELL) * CELL, math.ceil(y1 / CELL) * CELL
    grid = gdal.GetDriverByName("MEM").Create("", math.ceil((x1 - x0) / CELL), math.ceil((y1 - y0) / CELL), 1)
    grid.SetGeoTransform((x0, CELL, 0, y1, 0, -CELL))
    grid.SetProjection(srs.ExportToWkt())
    gdal.RasterizeLayer(grid, [1], layer, burn_values=[1])
    return Zones(grid.ReadAsArray() > 0, x0, y1), srs


# ------------------------------------------------------------------- the roads
class Roads:
    """All roads and railways as points every STEP metres, at once."""

    def __init__(self, ways, plane):
        self.ways = ways
        counts = np.array([len(w["geometry"]) for w in ways])
        points = plane.all_xy([(p["lon"], p["lat"]) for w in ways for p in w["geometry"]])
        way = np.repeat(np.arange(len(ways)), counts)
        starts = np.flatnonzero(way[:-1] == way[1:])  # the pieces between two points of one road
        a, b = points[starts], points[starts + 1]
        length = np.hypot(*(b - a).T)
        n = np.maximum(1, np.ceil(length / STEP)).astype(int)
        self.piece = np.repeat(np.arange(len(starts)), n)
        first = np.repeat(np.cumsum(n) - n, n)
        t = (np.arange(len(self.piece)) - first + 0.5) / n[self.piece]
        self.xy = a[self.piece] + t[:, None] * (b - a)[self.piece]
        self.step = (length / n)[self.piece]
        self.direction = ((b - a) / np.maximum(length, 1e-6)[:, None])[self.piece]
        self.way = way[starts][self.piece]
        nodes = np.array([node for w in ways for node in w["nodes"]])
        self.nodes, index = np.unique(nodes, return_inverse=True)
        self.ends = np.stack([index[starts], index[starts + 1]], 1)
        self.node_xy = np.zeros((len(self.nodes), 2))
        self.node_xy[index] = points
        self.on_bridge = np.array([w["tags"].get("bridge", "no") != "no" for w in ways])
        self.rail = np.array(["highway" not in w["tags"] for w in ways])


def group_of(tags):
    """(group, kind, what the road is called) of a road."""
    if "highway" not in tags:
        return ROAD, "Đường sắt", bases.name_of(tags) or "Đường sắt"
    kind = tags["highway"]
    if kind.endswith("_link"):
        return SMALL, SMALL_KINDS["link"], ""
    if kind in SMALL_KINDS:
        return SMALL, SMALL_KINDS[kind], ""
    return ROAD, LARGE_KINDS[kind], (tags.get("ref") or "").split(";")[0].strip() or bases.name_of(tags)


def second_carriageway(xy, direction, way):
    """Which points lie beside an earlier road of the same name that runs the same way: they are measured only once."""
    beside = np.zeros(len(xy), bool)
    for i in range(0, len(xy), 500):
        part = slice(i, i + 500)
        d = xy[None] - xy[part, None]
        along = np.abs((d * direction[part, None]).sum(-1))
        across = np.abs(d[..., 0] * -direction[part, None, 1] + d[..., 1] * direction[part, None, 0])
        same_way = np.abs((direction[None] * direction[part, None]).sum(-1)) > 0.9
        beside[part] = ((along <= STEP) & (across > BESIDE[0]) & (across < BESIDE[1]) & same_way
                        & (way[None] < way[part, None])).any(1)
    return beside


def stretches_of(xy):
    """Number of the stretch of each point: pieces with short gaps between them, as over a small bridge, are one."""
    c = np.floor((xy - xy.min(0)) / CELL).astype(int) + GAP
    picture = np.zeros((c[:, 1].max() + GAP + 1, c[:, 0].max() + GAP + 1), np.uint8)
    picture[c[:, 1], c[:, 0]] = 1
    picture = cv2.dilate(picture, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * GAP + 1, 2 * GAP + 1)))
    _, labels = cv2.connectedComponents(picture)
    return labels[c[:, 1], c[:, 0]]


def lines_through(roads, points):
    """The hit points, in the order of the roads, as lines."""
    lines = ogr.Geometry(ogr.wkbMultiLineString)
    cuts = np.flatnonzero((np.diff(points) != 1) | (np.diff(roads.way[points]) != 0)) + 1
    for run in np.split(points, cuts):
        half = roads.direction[run] * roads.step[run, None] / 2
        path = np.vstack([roads.xy[run[0]] - half[0], roads.xy[run], roads.xy[run[-1]] + half[-1]])
        line = ogr.Geometry(ogr.wkbLineString)
        for x, y in path:
            line.AddPoint_2D(float(x), float(y))
        lines.AddGeometry(line.Simplify(2))
    return lines


def hit_roads(roads, zones):
    """(what to tell about the roads, which points of them are hit)."""
    hit = zones.has(roads.xy[:, 0], roads.xy[:, 1]) & ~roads.on_bridge[roads.way]  # a bridge stands over the water
    members = defaultdict(list)
    for w in np.unique(roads.way[hit]):
        group, kind, called = group_of(roads.ways[w]["tags"])
        # A road with a name is one row, whatever its class changes to on the way
        members[(group, called, "" if called else kind)].append(w)
    found, kept = [], np.zeros(len(hit), bool)
    for (group, called, _), ways in members.items():
        points = np.flatnonzero(hit & np.isin(roads.way, ways))
        stretch = stretches_of(roads.xy[points])
        length = roads.step[points].copy()
        if group == ROAD:
            length[second_carriageway(roads.xy[points], roads.direction[points], roads.way[points])] = 0
        sums = np.bincount(stretch, length)
        long_enough = sums >= SHORTEST
        if not long_enough.any():
            continue
        points, stretch = points[long_enough[stretch]], stretch[long_enough[stretch]]
        kept[points] = True
        kinds = Counter(group_of(roads.ways[w]["tags"])[1] for w in roads.way[points])
        names = Counter(bases.name_of(roads.ways[w]["tags"]) for w in roads.way[points])
        longest = points[stretch == sums.argmax()]
        found.append({"group": group, "kind": kinds.most_common(1)[0][0], "name": called, "point": roads.xy[longest[len(longest) // 2]],
                      "metres": float(sums[long_enough].sum()), "stretches": int(long_enough.sum()), "longest": float(sums.max()),
                      "streets": [n for n, _ in names.most_common(3) if n and n != called and called and not re.match(r"(quốc lộ|đường tỉnh|tỉnh lộ)\b", n.lower())][:2], "shape": lines_through(roads, points)})
    return found, kept


# -------------------------------------------------------------- who is cut off
def components(count, edges):
    """Number of the connected part of each node."""
    label = np.arange(count)
    while len(edges):
        low = np.minimum(label[edges[:, 0]], label[edges[:, 1]])
        new = label.copy()
        np.minimum.at(new, label[edges[:, 0]], low)
        np.minimum.at(new, label[edges[:, 1]], low)
        new = new[new]
        while (new != new[new]).any():
            new = new[new]
        if (new == label).all():
            break
        label = new
    return label


def cut_off(roads, kept, zones, places):
    """Which places (x, y) had a road to the edge of the region, and have none that is not hit."""
    cars = ~roads.rail[roads.way]
    edge_cars = np.zeros(len(roads.ends), bool)
    edge_cars[roads.piece[cars]] = True
    # `kept` has no stretch under SHORTEST: one stray pixel closes no road
    closed = np.bincount(roads.piece[kept], roads.step[kept], len(roads.ends)) > 0
    x, y = roads.node_xy.T
    outside = (x < zones.x0) | (x > zones.x0 + zones.width * CELL) | (y > zones.y1) | (y < zones.y1 - zones.height * CELL)
    on_road = np.zeros(len(x), bool)
    on_road[roads.ends[edge_cars]] = True

    def reaches(edges):
        label = components(len(x), edges)
        return np.isin(label, np.unique(label[outside & on_road]))

    before, after = reaches(roads.ends[edge_cars]), reaches(roads.ends[edge_cars & ~closed])
    answer = []
    for px, py in places:
        away = np.where(on_road, np.hypot(x - px, y - py), np.inf)
        near = away <= AROUND
        if not near.any():
            near = away == away.min() if away.size and away.min() <= REACH else near
        answer.append(bool(before[near].any() and not after[near].any()))
    return answer


# ------------------------------------------------------------------ everything
def length_text(metres):
    return f"{infra.said(round(metres / 1000, 1))} km" if metres >= 995 else f"{max(10, round(metres, -1)):.0f} m"


def ends_of(shape):
    """The two points of a bridge that are farthest apart."""
    points = np.array(vertices(shape.ConvexHull()))
    d = ((points[:, None] - points[None]) ** 2).sum(-1)
    return points[list(np.unravel_index(d.argmax(), d.shape))]


def tell_place(group, kind, name, state, share, away, info, point, osm, shape=None):
    return {"group": group, "kind": kind, "name": name, "state": state, "share": share, "away": away, "info": info, "point": point,
            "osm": osm, "shape": shape, "metres": 0}


def assess(elements, zones, plane, hazard):
    """Everything that is hit, each thing once, the worst first in its group."""
    zone = {FLOOD: "vùng ngập", BURNT: "vùng cháy", SPOTS: "ô có điểm cháy"}[hazard]
    near, found = NEAR[hazard], []

    def state_of(away, share):
        return (f"{100 * share:.0f}% diện tích trong {zone}" if share >= SHARE else f"Trong {zone}" if away <= 0 and not share else
                f"Sát {zone}" if away < 30 else f"Cách {zone} {length_text(away)}")

    ways, settlements, others = [], [], []
    for e in elements:
        tags = e.get("tags", {})
        if e["type"] == "way" and (tags.get("highway") or tags.get("railway") == "rail"):
            if None not in e.get("geometry", [None]) and len(e["geometry"]) == len(e["nodes"]) > 1 and tags.get("area") != "yes":
                ways.append(e)
            if "bridge" in tags and not tags.get("highway", "").startswith(("residential", "living", "road")):
                others.append(e)
        elif tags.get("place") in SETTLEMENTS and e["type"] == "node":
            settlements.append(e)
        else:
            others.append(e)

    kept, roads = None, Roads(ways, plane) if ways else None
    if roads is not None:
        rows, kept = hit_roads(roads, zones)
        verb = {FLOOD: "bị ngập", BURNT: "qua vùng cháy", SPOTS: "qua ô có điểm cháy"}[hazard]
        for r in rows:
            count = r["stretches"]
            info = f"{count} đoạn, dài nhất {length_text(r['longest'])}" if count > 1 else "1 đoạn"
            if r["streets"]:
                info += f"; {', '.join(r['streets'])}"
            found.append({**tell_place(r["group"], r["kind"], r["name"], f"{length_text(r['metres'])} {verb}", 0, 0, info,
                                       r["point"], "", r["shape"]), "metres": round(r["metres"]), "stretches": count})

    points = [plane.xy(e["lon"], e["lat"]) for e in settlements]
    cut = cut_off(roads, kept, zones, points) if hazard == FLOOD and roads is not None else [False] * len(points)
    for e, (x, y), alone in zip(settlements, points, cut):
        share, away = float(zones.at(zones.around, x, y, 0)), float(zones.distance(x, y))
        ground = f"{100 * share:.0f}% đất quanh {AROUND} m {'bị ngập' if hazard == FLOOD else 'đã cháy'}" if share >= 0.01 else ""
        if alone:
            state, group = "Mọi đường ô tô ra ngoài đều qua vùng ngập", CUT
        elif hazard != SPOTS and share >= SHARE or hazard == SPOTS and away <= near:
            state, group = ground if hazard != SPOTS else state_of(away, 0), DWELLING
        else:
            continue
        found.append(tell_place(group, SETTLEMENTS[e["tags"]["place"]], bases.name_of(e["tags"]), state, share, away,
                                ground if state != ground else "", (x, y), f"node/{e['id']}"))

    services = defaultdict(list)
    for e in others:
        tags = e.get("tags", {})
        if tags.get("amenity") in SERVICES:
            shape = bases.shape_of(e, plane)
            if shape is not None and not shape.IsEmpty():
                group, kind = SERVICES[tags["amenity"]]
                services[group].append(infra.Thing(group, kind, bases.name_of(tags), shape, {**tags, "osm": f"{e['type']}/{e['id']}"}))
    things = [t for found_ in services.values() for t in bases.put_together(found_, infra.same_thing)]
    for t in infra.arrange([e for e in others if e.get("tags", {}).get("amenity") not in SERVICES], plane) + things:
        x, y = t.middle()
        if isinstance(t, infra.Bridge):
            if t.group != infra.BRIDGE:
                continue
            away, _ = zones.of_shape(t.shape.Segmentize(STEP) or t.shape)
            at_ends = [float(zones.distance(*p)) <= 3 * CELL for p in ends_of(t.shape)]
            if not any(at_ends):
                continue  # water under it is what it is for
            state = f"{zone[0].upper()}{zone[1:]} tới sát {'hai đầu' if all(at_ends) else 'một đầu'} cầu"
            found.append(tell_place(BRIDGE, t.kind, t.name, state, 0.5 * sum(at_ends), away, t.info, (x, y), t.tags["osm"]))
            continue
        away, share = zones.of_shape(t.shape)
        if away > near:
            continue
        group = GROUP_OF.get(t.group, t.group)
        found.append(tell_place(group, t.kind, t.name, state_of(away, share), share or float(away <= 0), away, t.info, (x, y),
                                t.tags["osm"], t.shape if t.shape.GetDimension() == 2 else None))
    found.sort(key=lambda p: (GROUPS.index(p["group"]), -p["metres"], -p["share"], p["away"], not p["name"]))
    return found


def to_place(p, plane):
    lon, lat = plane.lonlat(*map(float, p["point"]))
    shape = p["shape"]
    return {"group": p["group"], "kind": p["kind"], "name": p["name"], "state": p["state"], "info": p["info"], "metres": p["metres"],
            "stretches": p.get("stretches", 0), "distance": round(max(0.0, p["away"]) / 1000, 2), "lon": round(lon, 6), "lat": round(lat, 6),
            "osm": p["osm"], "outline": plane.outline(shape if p["metres"] else shape.SimplifyPreserveTopology(3)) if shape is not None else ""}


def run(args):
    bbox = tuple(float(v) for v in args.region.split(","))
    if len(bbox) != 4 or not (bbox[0] < bbox[2] and bbox[1] < bbox[3]):
        raise RuntimeError("Khu vực không hợp lệ")
    os.makedirs(args.output, exist_ok=True)
    progress(5, "ảnh hưởng: đọc vùng đã phát hiện")
    zones, srs = read_zones(args.zones, args.layer, args.where, bbox)
    if not zones.inside.any():
        raise RuntimeError("Lượt này không có vùng ngập hoặc vùng cháy nào để đối chiếu")
    plane = Metres(srs, ((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2))
    small = zones.inside.size * CELL * CELL / 1e6 <= SMALL_ROADS_KM2
    progress(10, "ảnh hưởng: tải đường sá, công trình của bản đồ mở")
    with ThreadPoolExecutor(1) as pool:
        half = max(zones.inside.shape) * CELL / 2000
        ground = pool.submit(bases.draw_ground, plane.centre, half, args.output)
        elements = bases.download(query(bbox, small))
        log("OK", f"{len(elements)} phần tử")
        progress(60, "ảnh hưởng: đối chiếu")
        places = [to_place(p, plane) for p in assess(elements, zones, plane, args.hazard)]
        progress(85, "ảnh hưởng: vẽ nền địa hình")
        background = ground.result()
    path = os.path.abspath(os.path.join(args.output, "impact.json"))
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"hazard": args.hazard, "region": bbox, "small_roads": small, "background": background, "places": places}, f,
                  ensure_ascii=False)
    log("OK", f"{len(places)} nơi bị ảnh hưởng")
    progress(100, "xong")
    result(output=os.path.abspath(args.output), impact=path)


def main():
    parser = argparse.ArgumentParser(description="What of the open map lies in flooded or burnt zones")
    parser.add_argument("--zones", required=True, help="flood.gpkg or fire.gpkg")
    parser.add_argument("--layer", required=True)
    parser.add_argument("--where", default="", help="the features of one pass")
    parser.add_argument("--hazard", choices=(FLOOD, BURNT, SPOTS), required=True)
    parser.add_argument("--region", required=True, help="west,south,east,north (WGS 84)")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    gdal.UseExceptions()
    sea.configure_network()
    try:
        run(args)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
