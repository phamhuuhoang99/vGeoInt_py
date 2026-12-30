#!/usr/bin/env python3
"""Hạ tầng quanh khu vực: bridges, ports, fuel, power, hospitals, stations, dams around a point, as OpenStreetMap has them.

Free data, no account. Reading the open map and putting the pieces of one thing together is shared with bases.py; nothing is
recognized on images here: what nobody has drawn is not found.
Runs with the GUI environment, on the CPU. Writes infrastructure.json, and a pale picture of the ground for a report, into
--output.
"""

import argparse
import json
import math
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np

try:
    from vgeoint.ai.scripts import bases
    from vgeoint.ai.scripts import sea_monitor as sea
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import bases
    import sea_monitor as sea

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

log = bases.log
MAX_KM = 50
BRIDGE, FLYOVER, PORT, FUEL, POWER, HOSPITAL, STATION, WATER, PUMP = (
    "cau", "cau_vuot", "cang", "xang_dau", "dien", "benh_vien", "ga", "nuoc", "cay_xang")
GROUPS = (BRIDGE, PORT, FUEL, POWER, HOSPITAL, STATION, WATER, FLYOVER, PUMP)
ROADS = "motorway|trunk|primary|secondary|tertiary|unclassified|residential"
OIL = "fuel|oil|gas|gasoline|diesel|petrol|petroleum|crude_oil|lpg|lng"
SHORTEST = 20  # metres: a shorter bridge is a culvert, unless it has a name
LONG = 50  # metres: shorter ones, over ditches and canals, are too many to be told first
BESIDE = 40  # metres between the lanes, or the pieces, of one bridge
TANKS, SAME_THING, SAME_NAME = 200, 50, 500  # metres between what is put together
SOURCES = {"coal": "Nhiệt điện than", "gas": "Nhiệt điện khí", "oil": "Nhiệt điện dầu", "hydro": "Thủy điện", "solar": "Điện mặt trời",
           "wind": "Điện gió", "waste": "Điện rác", "biomass": "Điện sinh khối"}


def query(centre, radius_km):
    near = f"(around:{radius_km * 1000:.0f},{centre[1]:.6f},{centre[0]:.6f})"
    return f"[out:json][timeout:55];({wanted(near)});out body geom;"


def wanted(near):
    """`near`: around a point, or in a box."""
    return (f'way["bridge"]["bridge"!="no"]["highway"~"^({ROADS})(_link)?$"]{near};'
            f'way["bridge"]["bridge"!="no"]["railway"~"^(rail|narrow_gauge)$"]{near};'
            f'nwr["man_made"="bridge"]["name"]{near};'
            f'way["waterway"~"^(river|canal)$"]{near};'
            f'nwr["amenity"~"^(ferry_terminal|hospital|fuel)$"]{near};'
            f'nwr["harbour"="yes"]{near};nwr["landuse"="port"]{near};nwr["industrial"~"^(port|oil|oil_storage|fuel_depot)$"]{near};'
            f'nwr["seamark:type"="harbour"]{near};'
            f'nwr["man_made"="storage_tank"]["content"~"^({OIL})$"]{near};'
            f'nwr["landuse"="industrial"]["name"~"xăng dầu|kho xăng|petrolimex|petro",i]{near};'
            f'nwr["power"~"^(plant|substation)$"]{near};'
            f'nwr["railway"~"^(station|halt|yard)$"]{near};'
            f'nwr["waterway"="dam"]{near};nwr["man_made"="water_works"]{near};')


def number_of(text):
    """The first number of a tag, or None."""
    found = re.search(r"\d+(?:[.,]\d+)?", text or "")
    return float(found[0].replace(",", ".")) if found else None


def kilovolts(tags):
    values = [int(v) / 1000 for v in re.findall(r"\d+", tags.get("voltage", "")) if int(v) >= 1000]
    return max(values, default=None)


def said(value):
    """12.5 as 12,5 and 220.0 as 220."""
    return f"{value:g}".replace(".", ",")


def sort_out(tags):
    """(group, kind, more to say) of one thing that is no bridge; None for what is not wanted."""
    name = bases.name_of(tags).lower()
    if any(k.split(":")[0] in ("disused", "abandoned", "demolished", "proposed") and v != "no" for k, v in tags.items()):
        return None
    amenity, power, railway, industrial = (tags.get(k, "") for k in ("amenity", "power", "railway", "industrial"))
    if amenity == "ferry_terminal":
        return PORT, "Bến phà, bến tàu khách", ""
    if amenity == "hospital":
        if any(w in name for w in ("nha khoa", "phòng khám", "phòng mạch", "bác sĩ", "bác sỹ", "dental", "clinic")):
            return None
        beds = number_of(tags.get("beds"))
        return HOSPITAL, "Bệnh viện", f"{beds:.0f} giường" if beds else ""
    if amenity == "fuel":
        return PUMP, "Cây xăng", ""
    if tags.get("man_made") == "storage_tank" or industrial in ("oil", "oil_storage", "fuel_depot"):
        return FUEL, "Kho, bồn xăng dầu, khí", ""
    if industrial == "port" or tags.get("landuse") == "port" or tags.get("harbour") == "yes" or tags.get("seamark:type") == "harbour":
        return PORT, "Cảng", ""
    if power == "plant":
        source = (tags.get("plant:source") or "").split(";")[0]
        output = tags.get("plant:output:electricity", "")
        watts = number_of(output)
        return POWER, SOURCES.get(source, "Nhà máy điện"), f"{said(watts)} MW" if watts and "MW" in output else ""
    if power == "substation":
        written = re.search(r"(\d{2,3})\s*kv\b", name)
        kv = kilovolts(tags) or (float(written[1]) if written else None)
        if kv is None and (tags.get("substation") in ("minor_distribution", "distribution") or
                           not re.search(r"\btrạm|\btba|substation", name)) or kv is not None and kv < 110:
            return None  # one stands at every street
        return POWER, "Trạm biến áp", f"{said(kv)} kV" if kv else ""
    if railway:
        kind = "Bãi tàu" if railway == "yard" else "Ga tàu điện" if tags.get("station") in ("subway", "light_rail", "monorail") \
            or tags.get("subway") == "yes" else "Điểm dừng tàu" if railway == "halt" else "Ga đường sắt"
        return STATION, kind, ""
    if tags.get("waterway") == "dam":
        height = number_of(tags.get("height"))
        return WATER, "Đập", f"cao {said(height)} m" if height else ""
    if tags.get("man_made") == "water_works":
        return WATER, "Nhà máy nước", ""
    if tags.get("landuse") == "industrial":
        return FUEL, "Kho, bồn xăng dầu, khí", ""
    return None


class Thing(bases.Entry):
    def __init__(self, group, kind, name, shape, tags, info=""):
        super().__init__(group, kind, name, shape, tags)
        self.info = info

    def take(self, other):
        super().take(other)
        self.info = self.info or other.info


class Bridge(Thing):
    """All lanes and pieces of one bridge. The road over it, whose name is not that of the bridge, is told apart."""

    def __init__(self, name, shape, tags):
        super().__init__(BRIDGE, "", name, shape, tags)
        road = tags.get("highway")
        self.rail, self.road = "railway" in tags, bool(road)
        # What the road is called; "Cầu ..." is the bridge itself, "Hướng đi ..." a sign
        called = tags.get("ref") or bases.name_of(tags)
        self.roads = {called} if road and (tags.get("ref") or re.match(r"(đường|phố|quốc lộ|tỉnh lộ|cao tốc|đại lộ)\b", called.lower())) else set()
        self.lanes = int(number_of(tags.get("lanes")) or 0)
        self.loads = {v for v in (number_of(tags.get("maxweight")),) if v}

    def take(self, other):
        self.pieces += other.pieces
        self.name = self.name or other.name
        self.tags = {**other.tags, **self.tags}
        self.shape = self.shape.Union(other.shape)
        self.rail, self.road, self.roads = self.rail or other.rail, self.road or other.road, self.roads | other.roads
        self.lanes = max(self.lanes, other.lanes)
        self.loads = self.loads | other.loads

    def length(self):
        """Between the two ends that are farthest apart: the lanes side by side are not added up."""
        hull = self.shape.ConvexHull()
        ring = hull.GetGeometryRef(0) if hull.GetGeometryCount() else hull
        points = np.array([ring.GetPoint_2D(i) for i in range(ring.GetPointCount())])
        return float(np.sqrt(((points[:, None] - points[None]) ** 2).sum(-1)).max()) if len(points) else 0.0

    def finish(self, over_water):
        over_road = "vượt" in self.name.lower()
        # Not every water is drawn: a bridge with a name of its own is told as well
        self.group = BRIDGE if not over_road and (over_water or self.name) and self.length() >= LONG else FLYOVER
        self.kind = "Cầu vượt" if over_road else "Cầu đường bộ, đường sắt" if self.rail and self.road else "Cầu đường sắt" if self.rail else "Cầu đường bộ"
        parts = [f"dài khoảng {self.length():.0f} m"]
        if over_water and not over_road:
            parts.append("qua sông, kênh")
        if self.lanes > 1:
            parts.append(f"{self.lanes} làn cho một chiều" if self.tags.get("oneway") == "yes" else f"{self.lanes} làn")
        if self.loads:  # often another one for each lane
            low, high = min(self.loads), max(self.loads)
            parts.append(f"biển tải trọng {said(low)} tấn" if low == high else f"biển tải trọng {said(low)} đến {said(high)} tấn tùy làn")
        if self.roads:
            parts.append("trên " + ", ".join(sorted(self.roads)[:2]))
        self.info = ", ".join(parts)


def is_bridge_name(name):
    return bool(re.match(r"cầu\b|(?:.*\b)?bridge\b", name.lower()))


def same_bridge(a, b):
    return SAME_NAME if a.name and a.name.lower() == b.name.lower() else None if a.name and b.name else BESIDE


def same_thing(a, b):
    """Of two things of one group."""
    if a.name and a.name.lower() == b.name.lower():
        return SAME_NAME
    if a.name and b.name or a.kind != b.kind and a.group != PORT:
        return None
    return TANKS if a.group == FUEL else SAME_THING


def arrange(elements, plane):
    bridges, rivers, things = [], [], {g: [] for g in GROUPS}
    for e in elements:
        tags = dict(e.get("tags", {}))
        if tags.get("historic") in ("ruins", "archaeological_site"):
            continue
        shape = bases.shape_of(e, plane)
        if shape is None or shape.IsEmpty():
            continue
        tags["osm"] = f"{e['type']}/{e['id']}"
        if tags.get("waterway") in ("river", "canal"):
            rivers.append(shape)
        elif tags.get("man_made") == "bridge" or "bridge" in tags and ("highway" in tags or tags.get("railway") in ("rail", "narrow_gauge")):
            name = tags.get("bridge:name") or bases.name_of(tags)
            own = tags.get("man_made") == "bridge" or "bridge:name" in tags or is_bridge_name(name)
            if tags.get("man_made") == "bridge" and "highway" not in tags:
                tags.pop("railway", None)
            bridges.append(Bridge(name if own else "", shape, tags))
        else:
            found = sort_out(tags)
            if found:
                group, kind, info = found
                things[group].append(Thing(group, kind, bases.name_of(tags), shape, tags, info))
    places = []
    if bridges:
        water = bases.Boxes([Thing("", "", "", r, {}) for r in rivers]) if rivers else None
        for b in bases.put_together(bridges, same_bridge):
            if not (b.road or b.rail) or b.length() < SHORTEST and not b.name:
                continue  # a name on a bridge for people on foot; a culvert
            b.finish(water is not None and any(rivers[i].Intersects(b.shape) for i in water.near(b.shape, 0)))
            places.append(b)
    for found in things.values():
        if found:
            places += bases.put_together(found, same_thing)
    return places


def to_place(e, plane):
    lon, lat = plane.lonlat(*e.middle())
    return {"group": e.group, "kind": e.kind, "name": e.name, "lon": round(lon, 6), "lat": round(lat, 6), "info": e.info,
            "distance": round(bases.distance_km(plane.centre, (lon, lat)), 2), "osm": e.tags["osm"],
            "outline": plane.outline(e.shape.SimplifyPreserveTopology(3)) if e.area and not isinstance(e, Bridge) else ""}


def main():
    parser = argparse.ArgumentParser(description="Infrastructure on the open map")
    parser.add_argument("--centre", required=True, help="lon,lat (WGS 84)")
    parser.add_argument("--radius", type=float, default=10, help="km")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    sea.configure_network()
    try:
        centre = tuple(float(v) for v in args.centre.split(","))
        if not (0 < args.radius <= MAX_KM and all(map(math.isfinite, centre))):
            raise RuntimeError(f"Bán kính tìm tối đa {MAX_KM} km")
        os.makedirs(args.output, exist_ok=True)
        progress(10, "hạ tầng: tải dữ liệu bản đồ mở")
        with ThreadPoolExecutor(1) as pool:
            ground = pool.submit(bases.draw_ground, centre, args.radius, args.output)
            elements = bases.download(query(centre, args.radius))
            log("OK", f"{len(elements)} phần tử")
            progress(60, "hạ tầng: gộp, phân loại")
            plane = bases.Plane(centre)
            places = [to_place(e, plane) for e in arrange(elements, plane)]
            places = [p for p in places if p["distance"] <= args.radius * 1.02]
            places.sort(key=lambda p: (GROUPS.index(p["group"]), p["distance"]))
            progress(80, "hạ tầng: vẽ nền địa hình")
            background = ground.result()
        path = os.path.abspath(os.path.join(args.output, "infrastructure.json"))
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"centre": centre, "radius": args.radius, "background": background, "places": places}, f, ensure_ascii=False)
        log("OK", f"{len(places)} nơi")
        progress(100, "xong")
        result(output=os.path.abspath(args.output), infrastructure=path)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
