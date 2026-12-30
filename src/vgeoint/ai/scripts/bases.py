#!/usr/bin/env python3
"""Sân bay, doanh trại: airfields and military areas around a point, as OpenStreetMap has them.

Free data, no account. What volunteers have drawn on the open map is read, put together (an airfield, its runways and its
grounds are one entry; so are the pieces of one military area) and sorted by what the tags and the names say. Nothing is
recognized on images here: what nobody has drawn is not found.
Runs with the GUI environment, on the CPU. Writes bases.json, and a pale picture of the ground for a report, into --output.
"""

import argparse
import json
import math
import os
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from osgeo import ogr

try:
    from vgeoint.ai.scripts import free_imagery_download as pc
    from vgeoint.ai.scripts import offline_store, route, terrain
    from vgeoint.ai.scripts import sea_monitor as sea
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import free_imagery_download as pc
    import offline_store
    import route
    import sea_monitor as sea
    import terrain

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

ogr.UseExceptions()
log = pc.log
MAX_KM = 200
BACKGROUND_KM = 100  # the ground of a larger area takes too long to load
AIR, BARRACKS, OFFICE, UNKNOWN, HELI = "san_bay", "doanh_trai", "co_quan", "chua_ro", "truc_thang"
GROUPS = (AIR, BARRACKS, OFFICE, UNKNOWN, HELI)
IGNORED = {"trench", "bunker", "checkpoint", "obstacle", "launchpad", "nuclear_explosion_site", "danger_area"}  # small or old things
# The first words found in the name decide; units before the staffs that they belong to
NAMES = [
    (OFFICE, "Nhà ở, nhà khách", ("chung cư", "nhà khách", "khu tập thể", "nhà công vụ")),
    (OFFICE, "Trường bắn, thao trường", ("trường bắn", "thao trường", "bãi tập")),
    (OFFICE, "Trường, học viện quân sự", ("học viện", "trường ", "academy", "school")),
    (OFFICE, "Bệnh viện quân y", ("bệnh viện", "bệnh viên ", "bệnh xá", "viện quân y", "hospital")),
    (OFFICE, "Bảo tàng, di tích", ("bảo tàng", "thành cổ", "di tích", "museum")),
    (BARRACKS, "Doanh trại, đơn vị", ("doanh trại", "sư đoàn", "trung đoàn", "lữ đoàn", "tiểu đoàn", "đại đội", "trung đội", "tiểu đội",
                                      "quân đoàn", "hải đoàn", "trận địa", "barracks", "regiment", "brigade", "battalion", "division")),
    (BARRACKS, "Đồn, trạm biên phòng", ("đồn biên phòng", "biên phòng cửa khẩu")),
    (OFFICE, "Cơ quan chỉ huy", ("bộ quốc phòng", "bộ tư lệnh", "chỉ huy", "chi huy", "bch ", "quân khu", "bộ tham mưu", "headquarters", "command")),
    (OFFICE, "Kho", ("kho ", "depot")),
    (OFFICE, "Trường bắn, thao trường", ("huấn luyện",)),
    (BARRACKS, "Căn cứ hải quân", ("cảng vùng", "quân cảng", "naval base")),
    (OFFICE, "Doanh nghiệp, nhà máy", ("công ty", "nhà máy", "xí nghiệp", "xưởng")),
    (OFFICE, "Cơ quan quân sự", ("cục ", "viện ", "trung tâm", "ủy ban", "cơ quan", "ban cơ yếu", "trụ sở")),
]
TAGS = {
    "barracks": (BARRACKS, "Doanh trại, đơn vị"), "base": (BARRACKS, "Căn cứ quân sự"), "naval_base": (BARRACKS, "Căn cứ hải quân"),
    "academy": (OFFICE, "Trường, học viện quân sự"), "school": (OFFICE, "Trường, học viện quân sự"),
    "office": (OFFICE, "Cơ quan quân sự"), "training_area": (OFFICE, "Trường bắn, thao trường"),
    "range": (OFFICE, "Trường bắn, thao trường"), "ammunition": (OFFICE, "Kho"), "depot": (OFFICE, "Kho"),
}
NOT_CLEAR = "Khu quân sự chưa rõ loại"
SURFACES = {"asphalt": "nhựa", "concrete": "bê tông", "paved": "nhựa hoặc bê tông", "grass": "cỏ", "dirt": "đất", "unpaved": "đất",
            "ground": "đất", "gravel": "sỏi", "earth": "đất"}
TOUCHING, SAME_AIRFIELD, OWN_RUNWAY, PADS, SAME_NAME = 30, 300, 1500, 150, 500  # metres between what is put together


def query(centre, radius_km):
    near = f"(around:{radius_km * 1000:.0f},{centre[1]:.6f},{centre[0]:.6f})"
    return ('[out:json][timeout:55];('
            f'nwr["aeroway"~"^(aerodrome|runway|heliport|helipad|airstrip)$"]{near};'
            f'nwr["military"]{near};nwr["landuse"="military"]{near};nwr["building"="barracks"]{near};);out body geom;')


def download(text):
    stored = offline_store.answer(text)
    if stored is not None:
        return stored
    body = urllib.parse.urlencode({"data": text}).encode()
    for attempt, url in enumerate(route.OVERPASS):
        try:
            request = urllib.request.Request(url, data=body, headers={"User-Agent": "GIS desktop client"})
            with urllib.request.urlopen(request, timeout=60) as response:
                data = json.loads(response.read())
            if data.get("remark"):  # the server gave up half way: a part would look like all there is
                raise OSError(data["remark"])
            return data["elements"]
        except (OSError, ValueError, KeyError) as e:
            log("INFO", f"Máy chủ bản đồ mở không trả lời ({e}), thử lại...")
            time.sleep(1 + 2 * attempt)
    raise RuntimeError("Máy chủ OpenStreetMap không trả lời. Hãy thử lại sau ít phút hoặc giảm bán kính.")


class Plane:
    """Metres east and north of the centre; near enough for sizes and for what lies beside what."""

    def __init__(self, centre):
        self.centre = centre
        self.kx, self.ky = 111320 * math.cos(math.radians(centre[1])), 110574

    def xy(self, lon, lat):
        return (lon - self.centre[0]) * self.kx, (lat - self.centre[1]) * self.ky

    def lonlat(self, x, y):
        return self.centre[0] + x / self.kx, self.centre[1] + y / self.ky

    def outline(self, geometry):
        """WKT in degrees."""
        g = geometry.Clone()

        def move(part):
            for i in range(part.GetGeometryCount()):
                move(part.GetGeometryRef(i))
            if part.GetGeometryCount() == 0:
                for i in range(part.GetPointCount()):
                    part.SetPoint_2D(i, *self.lonlat(part.GetX(i), part.GetY(i)))

        move(g)
        return g.ExportToWkt()


def distance_km(a, b):
    p, q = math.radians(a[1]), math.radians(b[1])
    h = math.sin((q - p) / 2) ** 2 + math.cos(p) * math.cos(q) * math.sin(math.radians(b[0] - a[0]) / 2) ** 2
    return 2 * terrain.EARTH_RADIUS / 1000 * math.asin(math.sqrt(h))


def shape_of(e, plane):
    """Point, line or area of an element; None for what has no usable shape."""
    def line(points):
        g = ogr.Geometry(ogr.wkbLineString)
        for p in points:
            if p is not None:
                g.AddPoint_2D(*plane.xy(p["lon"], p["lat"]))
        return g

    if e["type"] == "node":
        g = ogr.Geometry(ogr.wkbPoint)
        g.AddPoint_2D(*plane.xy(e["lon"], e["lat"]))
        return g
    if e["type"] == "way":
        g = line(e.get("geometry", []))
        if g.GetPointCount() < 2:
            return None
        if g.GetPointCount() < 4 or g.GetPoint_2D(0) != g.GetPoint_2D(g.GetPointCount() - 1):
            return g
        edges = [g]
    else:
        edges = [line(m["geometry"]) for m in e.get("members", []) if m.get("type") == "way" and m.get("geometry")
                 and m.get("role") != "inner"]
        edges = [g for g in edges if g.GetPointCount() > 1]
    lines = ogr.Geometry(ogr.wkbMultiLineString)
    for g in edges:
        lines.AddGeometry(g)
    try:
        area = lines.Polygonize()
        area = area.UnionCascaded() if area and area.GetGeometryType() == ogr.wkbMultiPolygon else area
        area = area.Buffer(0) if area and area.GetGeometryCount() else None
    except RuntimeError:
        area = None
    if area is None or area.IsEmpty():  # an outline that is not closed or crosses itself
        area = lines.ConvexHull() if not lines.IsEmpty() else None
    return area


def name_of(tags):
    name = tags.get("name:vi") or tags.get("name") or tags.get("official_name") or ""
    if not name or any(ord(c) > 0x2FF and not 0x1E00 <= ord(c) <= 0x20FF for c in unicodedata.normalize("NFC", name)):  # Lao, Thai, Khmer...
        name = tags.get("name:en") or tags.get("int_name") or name
    return name.strip()


def sort_out(tags):
    """(group, kind) of a military thing."""
    name, tag = f"{name_of(tags).lower()} ", tags.get("military", "")
    for group, kind, words in NAMES:
        if any(w in name for w in words):
            return group, kind
    return TAGS.get("barracks" if tags.get("building") == "barracks" else tag, (UNKNOWN, NOT_CLEAR))


class Entry:
    def __init__(self, group, kind, name, shape, tags):
        self.group, self.kind, self.name, self.shape, self.tags = group, kind, name, shape, dict(tags)
        self.pieces, self.runways = 1, []

    @property
    def area(self):
        return self.shape.GetArea()

    def middle(self):
        c = self.shape.Centroid()
        return c.GetX(), c.GetY()

    def take(self, other):
        """`other` is a piece of this one: its name and kind count where this one has none."""
        self.pieces += other.pieces
        if not self.name and other.name:
            self.name = other.name
        if self.group == UNKNOWN and other.group != UNKNOWN:
            self.group, self.kind = other.group, other.kind
        self.tags = {**other.tags, **self.tags}
        if other.area and self.area:
            self.shape = self.shape.Union(other.shape)
        elif other.area:
            self.shape = other.shape


class Boxes:
    """Which entries can be near one: by their bounds, all at once."""

    def __init__(self, entries):
        self.bounds = np.array([e.shape.GetEnvelope() for e in entries], float).reshape(-1, 4)  # west, east, south, north

    def near(self, shape, metres):
        w, e, s, n = shape.GetEnvelope()
        b = self.bounds
        return np.flatnonzero((b[:, 0] <= e + metres) & (b[:, 1] >= w - metres) & (b[:, 2] <= n + metres) & (b[:, 3] >= s - metres))


def put_together(entries, same):
    """One entry for each set of entries of which `same(a, b)` tells the distance at which they are one (None: never). The
    largest one of a set, or the one with a name, takes the others."""
    order = sorted(range(len(entries)), key=lambda i: (-entries[i].area, not entries[i].name))
    boxes, owner = Boxes(entries), list(range(len(entries)))

    def root(i):
        while owner[i] != i:
            i = owner[i]
        return i

    rank = {i: k for k, i in enumerate(order)}
    originals = [e.shape.Clone() for e in entries]
    for i in order:
        for j in boxes.near(originals[i], SAME_NAME):
            a, b = root(i), root(int(j))
            if a == b:
                continue
            if entries[a].name and entries[b].name and same(entries[a], entries[b]) is None:
                continue  # each has got its own name since
            limit = same(entries[i], entries[j])
            if limit is not None and originals[i].Distance(originals[j]) <= limit:
                a, b = sorted((a, b), key=rank.get)
                owner[b] = a
                entries[a].take(entries[b])
    return [entries[i] for i in order if owner[i] == i]


def same_airfield(a, b):
    return SAME_AIRFIELD


def same_ground(a, b):
    """Of two military areas."""
    if a.name and b.name and a.name.lower() == b.name.lower():
        return SAME_NAME
    small, large = sorted((a, b), key=lambda e: e.area)
    if small.name and large.name:
        return None  # two units side by side, or one in the grounds of the other: both are told
    if large.area and large.shape.Contains(small.shape.Centroid()):
        return 0
    if small.group != UNKNOWN and large.group != UNKNOWN and small.kind != large.kind:
        return None
    return TOUCHING if not (a.name or b.name) or a.group == UNKNOWN or b.group == UNKNOWN else None


def runway_of(shape, tags):
    if shape.GetArea():  # drawn as an area: about its longer side
        half, area = shape.Boundary().Length() / 2, shape.GetArea()
        length = (half + math.sqrt(max(0, half * half - 4 * area))) / 2
    else:
        length = shape.Length()
    return {"ref": tags.get("ref", ""), "length": round(length), "surface": SURFACES.get(tags.get("surface", ""), "")}


def is_military(tags):
    text = f"{tags.get('operator', '')} {tags.get('aerodrome:type', '')} {tags.get('aerodrome', '')}".lower()
    return tags.get("landuse") == "military" or "military" in tags or any(w in text for w in ("military", "không quân", "air force"))


def airfields(fields, runways):
    """The airfields with their runways; a runway far from every known one is an airfield of its own."""
    fields = put_together(fields, same_airfield) if fields else []
    alone = []
    for shape, tags in runways:
        away = [(e.shape.Distance(shape), k) for k, e in enumerate(fields)]
        best = min(away, default=(math.inf, None))
        reach = OWN_RUNWAY if best[1] is None or fields[best[1]].area else 2 * OWN_RUNWAY  # only a point on the map
        if best[0] <= reach:
            fields[best[1]].runways.append(runway_of(shape, tags))
        else:
            e = Entry(AIR, "", name_of(tags), shape, tags)
            e.runways = [runway_of(shape, tags)]
            alone.append(e)
    for e in alone:
        best = next((f for f in fields if not f.name and f.runways and f.shape.Distance(e.shape) <= OWN_RUNWAY), None)
        if best is None:
            fields.append(e)
        else:
            best.runways += e.runways
    for e in fields:
        civil = "international" in f"{e.tags.get('aerodrome:type', '')} {e.tags.get('aerodrome', '')}" or \
            e.tags.get("aerodrome:type") == "public" or any(w in e.name.lower() for w in ("quốc tế", "international"))
        if not e.name and "aerodrome" != e.tags.get("aeroway") and e.tags.get("military") != "airfield":
            e.kind = "Đường băng, chưa rõ sân bay"
        elif is_military(e.tags):
            e.kind = "Sân bay dân dụng, có khu quân sự" if civil else "Sân bay quân sự"
        else:
            e.kind = "Sân bay dân dụng" if civil or "iata" in e.tags else "Sân bay"
        if e.tags.get("disused") == "yes" or e.tags.get("abandoned") == "yes":
            e.kind += " (không còn dùng)"
    return fields


def arrange(elements, plane):
    fields, runways, pads, grounds = [], [], [], []
    for e in elements:
        tags = e.get("tags", {})
        if tags.get("historic") or tags.get("military") in IGNORED:
            continue
        shape = shape_of(e, plane)
        if shape is None or shape.IsEmpty():
            continue
        tags["osm"] = f"{e['type']}/{e['id']}"
        kind = tags.get("aeroway")
        if kind in ("runway", "airstrip"):
            runways.append((shape, tags))
        elif kind == "aerodrome" or kind not in ("heliport", "helipad") and (
                tags.get("military") == "airfield" or name_of(tags).lower().startswith("sân bay")):
            fields.append(Entry(AIR, "", name_of(tags), shape, tags))
        elif kind in ("heliport", "helipad"):
            pads.append(Entry(HELI, "Bãi trực thăng", name_of(tags), shape, tags))
        elif kind is None:
            grounds.append(Entry(*sort_out(tags), name_of(tags), shape, tags))
    fields = airfields(fields, runways)
    grounds = put_together(grounds, same_ground) if grounds else []
    pads = put_together(pads, lambda a, b: PADS) if pads else []

    def on_airfield(e):
        """A nameless piece of an airfield, or the grounds that it lies in."""
        for f in fields:
            if f.area and f.shape.Contains(e.shape.Centroid()) or e.area and e.shape.Contains(f.shape.Centroid()):
                return True
        return False

    grounds = [e for e in grounds if not ((e.group == UNKNOWN and not e.name or e.group == HELI) and on_airfield(e))]
    # A nameless dot or hut says nothing
    grounds = [e for e in grounds if e.name or e.group != UNKNOWN or e.area >= 500]
    pads = [e for e in pads if not on_airfield(e)]
    return fields + grounds + pads


def to_place(e, plane):
    lon, lat = plane.lonlat(*e.middle())
    runways = sorted(e.runways, key=lambda r: -r["length"])
    return {"group": e.group, "kind": e.kind, "name": e.name, "lon": round(lon, 6), "lat": round(lat, 6),
            "hectares": round(e.area / 10000, 1) if e.area else None, "distance": round(distance_km(plane.centre, (lon, lat)), 2),
            "runways": runways, "code": e.tags.get("icao", ""), "osm": e.tags["osm"],
            "outline": plane.outline(e.shape.SimplifyPreserveTopology(3)) if e.area else ""}


def draw_ground(centre, radius, folder):
    """For the figure of a report. It is not worth a failure."""
    path = os.path.join(folder, route.BACKGROUND)
    try:
        room = radius * 1.12
        kx, ky = 111.32 * math.cos(math.radians(centre[1])), 110.574
        bbox = centre[0] - room / kx, centre[1] - room / ky, centre[0] + room / kx, centre[1] + room / ky
        grid = terrain.make_grid(bbox, max(terrain.SCALE, 2 * room * 1000 / 1000))
        dem, water = terrain.copernicus(bbox, grid)
        terrain.write_background(path, dem, grid, water)
        return path
    except Exception as e:  # noqa: BLE001 - whatever the network or the data did
        log("WARN", f"Không vẽ được nền địa hình: {e}")
        return ""


def main():
    parser = argparse.ArgumentParser(description="Airfields and military areas on the open map")
    parser.add_argument("--centre", required=True, help="lon,lat (WGS 84)")
    parser.add_argument("--radius", type=float, default=50, help="km")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    sea.configure_network()
    try:
        centre = tuple(float(v) for v in args.centre.split(","))
        if not 0 < args.radius <= MAX_KM:
            raise RuntimeError(f"Bán kính tìm tối đa {MAX_KM} km")
        os.makedirs(args.output, exist_ok=True)
        progress(10, "bases: tải dữ liệu bản đồ mở")
        with ThreadPoolExecutor(1) as pool:
            ground = pool.submit(draw_ground, centre, args.radius, args.output) if args.radius <= BACKGROUND_KM else None
            elements = download(query(centre, args.radius))
            log("OK", f"{len(elements)} phần tử")
            progress(60, "bases: gộp, phân loại")
            plane = Plane(centre)
            places = [to_place(e, plane) for e in arrange(elements, plane)]
            places = [p for p in places if p["distance"] <= args.radius * 1.02]
            places.sort(key=lambda p: (GROUPS.index(p["group"]), p["distance"]))
            progress(80, "bases: vẽ nền địa hình")
            background = ground.result() if ground else ""
        path = os.path.abspath(os.path.join(args.output, "bases.json"))
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"centre": centre, "radius": args.radius, "background": background, "places": places}, f, ensure_ascii=False)
        log("OK", f"{len(places)} nơi")
        progress(100, "xong")
        result(output=os.path.abspath(args.output), bases=path)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
