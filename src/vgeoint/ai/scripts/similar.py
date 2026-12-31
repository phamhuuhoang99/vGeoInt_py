#!/usr/bin/env python3
"""Tìm nơi tương tự: the places of an area whose ground is like that of the examples clicked on the map.

Free data, no account: the yearly AlphaEarth Foundations satellite embeddings of Google and Google DeepMind (CC BY 4.0), as
kept by Source Cooperative. An AI model has put every 10 m of the ground, as satellites saw it over a year, into 64 numbers;
like grounds have like numbers. They are only compared here, on the CPU, with the GUI environment. Writes similar.json, and a
pale picture of the ground for a report, into --output; the numbers of the area stay there for the next example.
"""

import argparse
import json
import math
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
from osgeo import gdal, ogr, osr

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

gdal.UseExceptions()
ogr.UseExceptions()
log = bases.log
STORE = "/vsicurl/https://s3.us-west-2.amazonaws.com/us-west-2.opendata.source.coop/tge-labs/aef/v1/annual/"
BANDS, NONE = 64, -128
MAX_KM = 25
CELLS = ((5, 10), (12, 20), (MAX_KM, 40))  # up to this radius in km: metres of a cell; about 1000 cells across
READERS = 16  # at once
EXAMPLE = 30  # metres around a click that make the example
VERY, LIKE, SOMEWHAT = "rat_giong", "giong", "hoi_giong"
GROUPS = (VERY, LIKE, SOMEWHAT)
# Least likeness, from -1 to 1. Chosen on solar farms and quarries that the open map knows: one click finds most of the
# others at 0.4 to 0.5, with few wrong ones from 0.6 on
LEVELS = {VERY: 0.6, LIKE: 0.5, SOMEWHAT: 0.4}
LEAST_HA = 0.5
MOST = 150  # places
SAMPLE = 40_000  # cells that tell what the area is like
ROWS = 100  # at once
NUMBERS = "numbers.npy"
NOT_THERE = "Kho dữ liệu AlphaEarth không có khu vực này (chỉ có đất liền và ven bờ)"
LOST = "Không kết nối được Internet, hoặc kho dữ liệu AlphaEarth không trả lời. Hãy thử lại."


def cell_of(radius_km):
    return next(cell for most, cell in CELLS if radius_km <= most)


def configure():
    sea.configure_network()
    gdal.SetConfigOption("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", None)  # the index is no image
    gdal.SetConfigOption("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
    gdal.SetConfigOption("GDAL_HTTP_RETRY_CODES", "429,500,502,503,504")  # not the files beside the index, which are missing


def retry(work):
    for attempt in range(3):
        try:
            return work()
        except RuntimeError as e:
            failure = e
            time.sleep(2 * (attempt + 1))
    raise OSError(LOST) from failure


def reach():
    """OSError soon when the store cannot be reached: GDAL would try for minutes."""
    request = urllib.request.Request(STORE.removeprefix("/vsicurl/") + "aef_index.gpkg", method="HEAD",
                                     headers={"User-Agent": "GIS desktop client"})
    for wait in (2, 4, None):
        try:
            urllib.request.urlopen(request, timeout=10).close()
            return
        except OSError as e:
            if wait is None:
                raise OSError(LOST) from e
            time.sleep(wait)


# -------------------------------------------------------------------- numbers
def files_by_year(box):
    """{year: ([path], share of the box that they cover)}; the box is (west, south, east, north)."""
    def read():
        ds = gdal.OpenEx(STORE + "aef_index.gpkg", gdal.OF_VECTOR, open_options=["IMMUTABLE=YES"])
        layer = ds.GetLayer(0)
        layer.SetSpatialFilterRect(*box)
        return [(int(f["year"]), f["path"].split("/annual/", 1)[-1], f.GetGeometryRef().Clone()) for f in layer]

    reach()
    found, area = retry(read), ogr.CreateGeometryFromWkt("POLYGON(({0} {1},{2} {1},{2} {3},{0} {3},{0} {1}))".format(*box))
    files = {}
    for year, path, shape in found:
        shape = area.Intersection(shape)
        if shape is not None and shape.GetArea() > 0:
            files.setdefault(year, []).append((path, shape))
    if not files:
        raise RuntimeError(NOT_THERE)
    return {y: ([p for p, _ in found], min(1.0, sum(s.GetArea() for _, s in found) / area.GetArea())) for y, found in files.items()}


def files_of(box):
    """(year, [path]) of the latest year that covers the box."""
    files = files_by_year(box)
    best = max(files, key=lambda y: (round(files[y][1], 1), y))
    return best, files[best][0]


class Grid:
    """Square cells in the UTM zone of the centre; the first row is the northern one."""

    def __init__(self, centre, radius_km, cell):
        self.cell, self.size = cell, 2 * math.ceil(radius_km * 1000 / cell)
        self.epsg = (32600 if centre[1] >= 0 else 32700) + int((centre[0] + 180) // 6) % 60 + 1
        x, y = self._change(4326, self.epsg).TransformPoint(*centre)[:2]
        self.x0, self.y1 = (round(x / cell) - self.size // 2) * cell, (round(y / cell) + self.size // 2) * cell
        self.back = self._change(self.epsg, 4326)

    @staticmethod
    def _change(one, other):
        a, b = osr.SpatialReference(), osr.SpatialReference()
        a.ImportFromEPSG(one)
        b.ImportFromEPSG(other)
        for s in (a, b):
            s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        return osr.CoordinateTransformation(a, b)

    def bounds(self):
        side = self.size * self.cell
        return self.x0, self.y1 - side, self.x0 + side, self.y1

    def lonlat(self, column, row):
        return self.back.TransformPoint(self.x0 + column * self.cell, self.y1 - row * self.cell)[:2]

    def cell_at(self, lon, lat):
        x, y = self._change(4326, self.epsg).TransformPoint(lon, lat)[:2]
        return int((x - self.x0) // self.cell), int((self.y1 - y) // self.cell)

    def box(self):
        corners = [self.lonlat(c, r) for c in (0, self.size) for r in (0, self.size)]
        return min(c[0] for c in corners), min(c[1] for c in corners), max(c[0] for c in corners), max(c[1] for c in corners)


def read_numbers(paths, grid, done=lambda share: None):
    """int8 (BANDS, size, size); NONE where there is nothing."""
    out = np.full((BANDS, grid.size, grid.size), NONE, np.int8)
    jobs = [(p, range(b, b + 2)) for p in paths for b in range(0, BANDS, 2)]
    finished = []

    def read(job):
        path, bands = job

        def once():
            ds = gdal.Open(path if path.startswith("/") or os.path.exists(path) else STORE + path)
            got = gdal.Warp("", ds, format="MEM", dstSRS=f"EPSG:{grid.epsg}", outputBounds=grid.bounds(), width=grid.size,
                            height=grid.size, srcBands=[b + 1 for b in bands], dstBands=[i + 1 for i in range(len(bands))],
                            srcNodata=NONE, dstNodata=NONE, resampleAlg="near", overviewLevel="AUTO", warpMemoryLimit=128)
            return got.ReadAsArray()

        part = retry(once).reshape(len(bands), grid.size, grid.size)
        for i, b in enumerate(bands):
            np.copyto(out[b], part[i], where=out[b] == NONE)
        finished.append(job)
        done(len(finished) / len(jobs))

    with ThreadPoolExecutor(READERS) as pool:
        list(pool.map(read, jobs))
    return out


def unit(stored):
    """The numbers themselves, of length 1; float32, zeros where there is nothing."""
    values = stored.astype(np.float32)
    values[:, stored[0] == NONE] = 0
    values = np.square(values / 127.5) * np.sign(values)
    return values / np.maximum(1e-6, np.sqrt(np.square(values).sum(0)))


def example_at(stored, grid, lon, lat):
    """The mean of what is around the click and like it, as a list; None outside or where there is nothing."""
    c, r = grid.cell_at(lon, lat)
    if not (0 <= c < grid.size and 0 <= r < grid.size) or stored[0, r, c] == NONE:
        return None
    n = max(1, round(EXAMPLE / grid.cell))
    around = unit(stored[:, max(0, r - n):r + n + 1, max(0, c - n):c + n + 1]).reshape(BANDS, -1)
    [centre] = unit(stored[:, r:r + 1, c:c + 1]).reshape(BANDS, -1).T
    mean = around[:, centre @ around > 0.85].mean(1)
    return [round(float(v), 5) for v in mean / np.linalg.norm(mean)]


def inside(grid, radius_km):
    """The cells of the circle."""
    at = (np.arange(grid.size) + 0.5 - grid.size / 2) * grid.cell
    return np.hypot(at[:, None], at[None]) <= radius_km * 1000


def likeness(stored, area, good, bad):
    """How like the good examples each cell is, set against what the area is like everywhere (the adaptive cosine estimator):
    what all of the area has in common does not count. -1 outside, and where a bad example is nearer."""
    known = area & (stored[0] != NONE)
    if not known.any():
        raise RuntimeError(NOT_THERE)
    rows, columns = np.nonzero(known)
    some = slice(None, None, max(1, len(rows) // SAMPLE))
    sample = unit(stored[:, rows[some], columns[some]])
    mean = sample.mean(1, keepdims=True)
    spread = np.cov(sample - mean, bias=True).reshape(BANDS, BANDS)
    values, vectors = np.linalg.eigh(spread + (np.trace(spread) / BANDS + 1e-6) * np.eye(BANDS))
    white = ((vectors / np.sqrt(values)) @ vectors.T).astype(np.float32)

    def direction(examples):
        found = white @ (np.array(examples, np.float32).reshape(-1, BANDS).T - mean)
        return found / np.maximum(1e-6, np.linalg.norm(found, axis=0))

    wanted = direction(good).mean(1)
    wanted /= max(1e-6, np.linalg.norm(wanted))
    unwanted = direction(bad) if bad else None
    best = np.full(known.shape, -1, np.float32)
    for r in range(0, len(best), ROWS):
        part = direction(unit(stored[:, r:r + ROWS].reshape(BANDS, -1)).T)
        like = wanted @ part
        if unwanted is not None:
            like[(unwanted.T @ part).max(0) >= like] = -1
        best[r:r + ROWS] = like.reshape(-1, known.shape[1])
    best = cv2.GaussianBlur(np.where(known, best, 0), (0, 0), 1.0)
    best[~known] = -1
    return best


# -------------------------------------------------------------------- places
def outline_of(mask, column, row, grid):
    """(polygon in longitude and latitude) of a small mask whose first cell is (column, row)."""
    height, width = mask.shape
    ds = gdal.GetDriverByName("MEM").Create("", width, height, 1)
    ds.SetGeoTransform((grid.x0 + column * grid.cell, grid.cell, 0, grid.y1 - row * grid.cell, 0, -grid.cell))
    band = ds.GetRasterBand(1)
    band.WriteArray(mask.astype(np.uint8))
    shapes = ogr.GetDriverByName("MEM").CreateDataSource("")
    layer = shapes.CreateLayer("a", None, ogr.wkbPolygon)
    gdal.Polygonize(band, band, layer, -1, ["8CONNECTED=8"])
    whole = ogr.Geometry(ogr.wkbMultiPolygon)
    for f in layer:
        whole.AddGeometry(f.GetGeometryRef())
    whole = whole.UnionCascaded().SimplifyPreserveTopology(grid.cell * 0.6)
    whole.Transform(grid.back)
    return whole


def find(best, grid, centre, examples):
    """The places, the most like first. `examples`: [(lon, lat)] of the good ones."""
    least = max(2, math.ceil(LEAST_HA * 1e4 / grid.cell ** 2))
    kernel = np.ones((2, 2), np.uint8)
    at, near = [grid.cell_at(*p) for p in examples], math.ceil(2 * EXAMPLE / grid.cell)
    found, taken = [], np.zeros(best.shape, bool)
    for level in (LIKE, SOMEWHAT):
        mask = cv2.morphologyEx((best >= LEVELS[level]).astype(np.uint8), cv2.MORPH_OPEN, kernel)
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        old = set(np.unique(labels[taken])) if level == SOMEWHAT else set()
        for k in range(1, count):
            x, y, w, h, cells = (int(v) for v in stats[k])
            if cells < least or k in old:
                continue
            part = labels[y:y + h, x:x + w] == k
            values = best[y:y + h, x:x + w][part]
            score = float(np.sort(values)[-max(1, min(len(values), least)):].mean())  # of its best part
            group = VERY if score >= LEVELS[VERY] else level
            found.append((score, group, x, y, part, cells))
            taken[y:y + h, x:x + w] |= part
    found.sort(key=lambda f: -f[0])
    places = []
    for score, group, x, y, part, cells in found:
        example = any(c + near >= x and r + near >= y and
                      part[max(0, r - y - near):r - y + near + 1, max(0, c - x - near):c - x + near + 1].any() for c, r in at)
        if len(places) >= MOST and not example:
            continue
        deep = cv2.distanceTransform(np.pad(part, 1).astype(np.uint8), cv2.DIST_L2, 3)[1:-1, 1:-1]
        r, c = np.unravel_index(int(deep.argmax()), deep.shape)
        lon, lat = grid.lonlat(x + c + 0.5, y + r + 0.5)
        places.append({"group": group, "kind": "Nơi mẫu" if example else "Nơi tương tự", "example": example, "score": round(score, 3),
                       "lon": round(lon, 6), "lat": round(lat, 6), "distance": round(bases.distance_km(centre, (lon, lat)), 2),
                       "hectares": round(cells * grid.cell ** 2 / 1e4, 1), "osm": "",
                       "outline": outline_of(part, x, y, grid).ExportToWkt()})
    places.sort(key=lambda p: (not p["example"], -p["score"]))
    number = 0
    for p in places:
        number += not p["example"]
        p["name"] = "Nơi mẫu" if p["example"] else f"Nơi {number}"
    return places, max(0, len(found) - len(places))


def stored_numbers(centre, radius_km, grid, folder):
    """(year, numbers) of the area: those of the last run when it is the same area."""
    kept, file = os.path.join(folder, "area.json"), os.path.join(folder, NUMBERS)
    key = [*(round(v, 6) for v in centre), radius_km]
    if os.path.exists(kept) and os.path.exists(file):
        with open(kept, encoding="utf-8") as f:
            old = json.load(f)
        if old["key"] == key:
            return old["year"], np.load(file)
    progress(4, "tương tự: tra kho dữ liệu")
    year, paths = files_of(grid.box())
    log("OK", f"Dữ liệu năm {year}, {len(paths)} tệp")
    numbers = read_numbers(paths, grid, lambda share: progress(10 + 75 * share, "tương tự: tải đặc trưng mặt đất"))
    np.save(file, numbers)
    with open(kept, "w", encoding="utf-8") as f:
        json.dump({"key": key, "year": year}, f)
    return year, numbers


def vectors_of(points, numbers, grid):
    """Each example with its 64 numbers: those it brought, else from the area, else from the store."""
    for p in points:
        if p.get("numbers"):
            continue
        p["numbers"] = example_at(numbers, grid, p["lon"], p["lat"])
        if p["numbers"] is None:  # not in the area that is searched
            small = Grid((p["lon"], p["lat"]), 0.1, 10)
            p["numbers"] = example_at(read_numbers(files_of(small.box())[1], small), small, p["lon"], p["lat"])
        if p["numbers"] is None:
            raise RuntimeError("Kho dữ liệu AlphaEarth không có nơi vừa bấm. Hãy bấm vào chỗ khác")
    return points


def main():
    parser = argparse.ArgumentParser(description="Places like the examples")
    parser.add_argument("--centre", required=True, help="lon,lat (WGS 84) of the area")
    parser.add_argument("--radius", type=float, default=10, help="km")
    parser.add_argument("--examples", required=True, help='JSON file: {"good": [{"lon", "lat"[, "numbers"]}], "bad": [the same]}')
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    configure()
    try:
        centre = tuple(float(v) for v in args.centre.split(","))
        if not (0 < args.radius <= MAX_KM and all(map(math.isfinite, centre))):
            raise RuntimeError(f"Bán kính tìm tối đa {MAX_KM} km")
        with open(args.examples, encoding="utf-8") as f:
            examples = json.load(f)
        os.makedirs(args.output, exist_ok=True)
        grid = Grid(centre, args.radius, cell_of(args.radius))
        year, numbers = stored_numbers(centre, args.radius, grid, args.output)
        good, bad = (vectors_of(examples.get(k, []), numbers, grid) for k in ("good", "bad"))
        progress(88, "tương tự: so sánh")
        best = likeness(numbers, inside(grid, args.radius), [p["numbers"] for p in good], [p["numbers"] for p in bad])
        places, more = find(best, grid, centre, [(p["lon"], p["lat"]) for p in good])
        ground = os.path.join(args.output, "ground.json")
        if os.path.exists(ground) and json.load(open(ground, encoding="utf-8"))["key"] == [*centre, args.radius]:
            background = json.load(open(ground, encoding="utf-8"))["file"]
        else:
            progress(94, "tương tự: vẽ nền địa hình")
            background = bases.draw_ground(centre, args.radius, args.output)
            with open(ground, "w", encoding="utf-8") as f:
                json.dump({"key": [*centre, args.radius], "file": background}, f)
        path = os.path.abspath(os.path.join(args.output, "similar.json"))
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"centre": centre, "radius": args.radius, "background": background, "places": places, "more": more, "year": year,
                       "cell": grid.cell, "good": good, "bad": bad}, f, ensure_ascii=False)
        log("OK", f"{len(places)} nơi")
        progress(100, "xong")
        result(output=os.path.abspath(args.output), similar=path)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
