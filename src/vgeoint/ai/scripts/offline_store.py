"""Bản đồ ngoại tuyến, the reading side: heights, land cover and the open map of areas that were downloaded before, for the
scripts that would ask the Internet for them. Downloading is in offline.py.

One folder for each area in the folder of VGEOINT_OFFLINE_DIR (without it, nothing is stored):
  pack.json   {name, region: chosen by the user, bbox: with the margin around it, made, content}; written last
  dem.tif     Copernicus DEM, as it comes (WGS 84, 1")
  cover.tif   ESA WorldCover classes, as they come; 0 = open sea
  osm.sqlite  elements of OpenStreetMap as the Overpass server gives them, with their boxes
  map.gpkg, map.tif   the same to look at on the map

The scripts go on asking in the language of the Overpass server: answer() understands what they use of it, and what it does
not understand is left to the server.
"""

import json
import math
import os
import re
import zlib
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import connect

import numpy as np
from osgeo import gdal, ogr, osr

try:
    from vgeoint.ai.scripts import free_imagery_download as pc
except ImportError:  # stand-alone run outside the app
    import free_imagery_download as pc

VARIABLE = "VGEOINT_OFFLINE_DIR"
META, DEM, COVER, OSM, MAP, PICTURE = "pack.json", "dem.tif", "cover.tif", "osm.sqlite", "map.gpkg", "map.tif"
FILES = (META, DEM, COVER, OSM, MAP, PICTURE)
CONTENT = 1  # what is asked for when an area is downloaded: raise it when a tool wants more, older areas are not used then
NODATA = -9999.0
_told = set()


@dataclass
class Pack:
    folder: Path
    name: str
    region: tuple
    bbox: tuple
    made: str  # YYYY-MM-DD, of the open map; "" while the download is not finished
    content: int

    @property
    def done(self) -> bool:
        return bool(self.made)

    @property
    def usable(self) -> bool:
        return self.done and self.content >= CONTENT and all((self.folder / n).exists() for n in (DEM, COVER, OSM))


def read_pack(folder) -> Pack | None:
    try:
        d = json.loads((Path(folder) / META).read_text(encoding="utf-8"))
        region, bbox = (tuple(float(v) for v in d[k]) for k in ("region", "bbox"))
        if len(region) != 4 or len(bbox) != 4:
            return None
        return Pack(Path(folder), str(d["name"]), region, bbox, str(d.get("made", "")), int(d.get("content", 0)))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def packs(root=None) -> list[Pack]:
    """The newest first."""
    root = root or os.environ.get(VARIABLE)
    if not root or not os.path.isdir(root):
        return []
    found = [p for p in (read_pack(f) for f in Path(root).iterdir() if f.is_dir()) if p is not None]
    return sorted(found, key=lambda p: (p.made, p.folder.name), reverse=True)


def _rectangle(box):
    x0, y0, x1, y1 = box
    return ogr.CreateGeometryFromWkt(f"POLYGON (({x0} {y0},{x1} {y0},{x1} {y1},{x0} {y1},{x0} {y0}))")


def covering(box) -> list[Pack]:
    """The areas that hold all of `box` (west, south, east, north): one, or several side by side; [] when a part is missing."""
    usable = [p for p in packs() if p.usable]
    for p in usable:
        if p.bbox[0] <= box[0] and p.bbox[1] <= box[1] and p.bbox[2] >= box[2] and p.bbox[3] >= box[3]:
            return _tell([p])
    wanted, missing, used = _rectangle(box), _rectangle(box), []
    for p in usable:
        area = _rectangle(p.bbox)
        if area.Intersects(wanted) and area.Intersection(wanted).GetArea() > 0:
            missing = missing.Difference(area)
            used.append(p)
    return _tell(used) if used and missing.GetArea() < 1e-12 else []


def _tell(used):
    for p in used:
        if p.folder not in _told:
            _told.add(p.folder)
            pc.log("OFFLINE", f"{p.name}|{p.made}")  # read by MapRunDialog
    return used


# ------------------------------------------------------------------- rasters
def _box_of(grid):
    wgs84 = osr.SpatialReference()
    wgs84.ImportFromEPSG(4326)
    wgs84.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return osr.CoordinateTransformation(grid.srs, wgs84).TransformBounds(*grid.bounds, 21)


def _read(name, grid, resample):
    if not os.environ.get(VARIABLE):
        return None
    out = None
    for p in covering(_box_of(grid)):
        ds = gdal.Warp("", str(p.folder / name), format="MEM", dstSRS=grid.wkt, outputBounds=grid.bounds, width=grid.width,
                       height=grid.height, resampleAlg=resample, outputType=gdal.GDT_Float32, dstNodata=NODATA)
        a = ds.GetRasterBand(1).ReadAsArray()
        out = a if out is None else np.where(out == NODATA, a, out)
    return None if out is None else np.where((out == NODATA) | ~np.isfinite(out), 0, out)


def heights(grid):
    """Heights on `grid`, 0 at sea; None when the area is not stored."""
    a = _read(DEM, grid, "bilinear")
    return None if a is None else a.astype(np.float32)


def cover(grid):
    """Land cover classes on `grid`, 0 = open sea; None when the area is not stored."""
    a = _read(COVER, grid, "near")
    return None if a is None else a.astype(np.uint8)


# ------------------------------------------------------------- the open map
_FILTER = r'\["([^"\]]+)"(?:(=|!=|~)"([^"]*)"(,i)?)?\]'
_PLAIN = r'\["[^"\]]+"(?:(?:=|!=|~)"[^"]*"(?:,i)?)?\]'  # without groups
_NUMBER = r"-?\d+(?:\.\d+)?"
_STATEMENT = re.compile(rf"((?:node|way|nwr)(?:{_PLAIN})+)\((around:{_NUMBER},{_NUMBER},{_NUMBER}|{_NUMBER}(?:,{_NUMBER}){{3}})\);")


def parse(query):
    """[(statement without its place, place)] of a query of the scripts; None when there is something else in it."""
    body = re.fullmatch(r"\[out:json\]\[timeout:\d+\];(.*?)out body geom(?: qt)?;", query, re.DOTALL)
    if not body:
        return None
    text = body[1]
    if text.startswith("(") and text.endswith(");"):
        text = text[1:-2]
    found, at = [], 0
    while at < len(text):
        m = _STATEMENT.match(text, at)
        if not m:
            return None
        found.append((m[1], m[2]))
        at = m.end()
    return found or None


class Selector:
    """A statement such as way["highway"~"^(primary|secondary)$"]."""

    def __init__(self, text):
        self.kind = re.match(r"\w+", text)[0]
        self.filters = [(k, op, re.compile(v, re.IGNORECASE if i else 0) if op == "~" else v)
                        for k, op, v, i in re.findall(_FILTER, text)]

    def takes(self, kind, tags):
        if self.kind not in ("nwr", kind):
            return False
        for key, op, value in self.filters:
            has = tags.get(key)
            if op == "!=":
                if has == value:
                    return False
            elif has is None or op == "=" and has != value or op == "~" and not value.search(has):
                return False
        return True


class Place:
    """Where a statement looks: a box or a circle."""

    def __init__(self, text):
        self.circle = None
        if text.startswith("around:"):
            radius, lat, lon = (float(v) for v in text[7:].split(","))
            self.kx, self.ky = 111320 * math.cos(math.radians(lat)), 110574.0
            self.circle = radius, lon, lat
            dx, dy = radius / self.kx, radius / self.ky
            self.box = lon - dx, lat - dy, lon + dx, lat + dy
        else:
            south, west, north, east = (float(v) for v in text.split(","))
            self.box = west, south, east, north

    @staticmethod
    def _lines(element):
        if element["type"] == "node":
            yield [(element["lon"], element["lat"])]
        elif element["type"] == "way":
            yield [(p["lon"], p["lat"]) for p in element.get("geometry", ()) if p]
        else:
            for m in element.get("members", ()):
                if m.get("type") == "node" and "lon" in m:
                    yield [(m["lon"], m["lat"])]
                elif m.get("geometry"):
                    yield [(p["lon"], p["lat"]) for p in m["geometry"] if p]

    def touches(self, element):
        return any(self._line_touches(np.array(line, float)) for line in self._lines(element) if line)

    def _line_touches(self, xy):
        if self.circle:
            radius, lon, lat = self.circle
            xy = (xy - (lon, lat)) * (self.kx, self.ky)
            if (np.hypot(xy[:, 0], xy[:, 1]) <= radius).any():
                return True
            a, d = xy[:-1], np.diff(xy, axis=0)
            if not len(d):
                return False
            t = np.clip(-(a * d).sum(1) / np.maximum((d * d).sum(1), 1e-12), 0, 1)
            nearest = a + t[:, None] * d
            return bool((np.hypot(nearest[:, 0], nearest[:, 1]) <= radius).any())
        low, high = np.array(self.box[:2]), np.array(self.box[2:])
        if ((xy >= low) & (xy <= high)).all(1).any():
            return True
        a, d = xy[:-1], np.diff(xy, axis=0)
        if not len(d):
            return False
        with np.errstate(divide="ignore", invalid="ignore"):
            t0, t1 = (low - a) / d, (high - a) / d
        inside = (a >= low) & (a <= high)
        enter = np.where(d == 0, np.where(inside, -np.inf, np.inf), np.minimum(t0, t1)).max(1)
        leave = np.where(d == 0, np.where(inside, np.inf, -np.inf), np.maximum(t0, t1)).min(1)
        return bool(((enter <= leave) & (leave >= 0) & (enter <= 1)).any())


def open_osm(path):
    return connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)


def answer(query):
    """What the Overpass server would answer (its elements), from the stored areas; None when they do not hold it."""
    if not os.environ.get(VARIABLE):
        return None
    statements = parse(query)
    if statements is None:
        return None
    by_place = {}
    for selector, place in statements:
        by_place.setdefault(place, []).append(Selector(selector))
    found = {}
    for text, selectors in by_place.items():
        place = Place(text)
        used = covering(place.box)
        if not used:
            return None
        west, south, east, north = place.box
        for p in used:
            db = open_osm(p.folder / OSM)
            try:
                # The boxes are kept as 32 bit numbers, rounded outwards
                rows = db.execute("select kind, osm, tags, body from box join element using (id) "
                                  "where x1 >= ? and x0 <= ? and y1 >= ? and y0 <= ?", (west, east, south, north))
                for kind, number, tags, body in rows:
                    if (kind, number) in found:
                        continue
                    tags = json.loads(tags)
                    if any(s.takes(kind, tags) for s in selectors):
                        element = json.loads(zlib.decompress(body))
                        if place.touches(element):
                            found[kind, number] = element
            finally:
                db.close()
    order = ("node", "way", "relation")
    return [found[k] for k in sorted(found, key=lambda k: (order.index(k[0]), k[1]))]
