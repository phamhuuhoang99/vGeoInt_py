#!/usr/bin/env python3
"""Dò thay đổi giữa hai năm: where the ground of an area is no longer what it was, from the yearly AlphaEarth embeddings.

The same data as Tìm nơi tương tự (similar.py): an AI model has put every 10 m of the ground, as satellites saw it over a whole
year, into 64 numbers. Ground that stays the same keeps nearly the same numbers, whatever the clouds and the seasons; where
they differ much more than is usual in the area, it has changed. A small reader (ground_reader.json), trained on the ESA
WorldCover map of 2021 at places all over Vietnam, tells what the ground was and what it has become.
Runs with the GUI environment, on the CPU. Writes changes.json, and a pale picture of the ground for a report, into --output;
the numbers of the years stay there. Then, with --pictures: the Sentinel-2 images of both years, and a small one of each place
with its outline, pictures.json.
"""

import argparse
import json
import math
import os
import sys

import cv2
import numpy as np
from osgeo import gdal, ogr, osr

try:
    from vgeoint.ai.scripts import bases, similar
    from vgeoint.ai.scripts import sea_monitor as sea
    from vgeoint.ai.scripts import yearly_images as yearly
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import bases
    import sea_monitor as sea
    import similar
    import yearly_images as yearly

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

log = bases.log
FIRST_YEAR = 2017
MAX_KM = similar.MAX_KM
READER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ground_reader.json")
TREES, GRASS, CROPS, BUILT, BARE, WATER = range(6)
NAMES = ("cây cối", "cỏ, cây bụi", "ruộng, đất trồng", "nhà cửa, công trình", "đất trống", "mặt nước")
BUILDING, CLEARED, WATERS, OTHER = "xay_dung", "mat_cay", "mat_nuoc", "khac"
GROUPS = (BUILDING, CLEARED, WATERS, OTHER)
# How far the numbers of a cell have moved, 1 - cosine: changed from USUAL times the middle of the area on, within LIMITS (a
# quiet plain moves by 0.03, uplands with changing crops by 0.1)
USUAL, LIMITS = 3.5, (0.12, 0.35)
RISE = 0.2  # of the chance of built or bare ground: a site in the middle of its year is still half a field
ONE_HA = 20  # a changed patch up to this size is of one kind
LEAST_HA = 0.5
MOST = 200  # places
ROWS = 100  # at once
FINE_KM = 10  # up to this radius the images are read at 10 m
LEAST_SIDE = 400  # metres, of the ground on a small image
PREVIEW = 360  # pixels, its side


def group_of(before, after):
    """What kind of change it is, from two classes."""
    if (before == WATER) != (after == WATER):
        return WATERS
    if after == BUILT or (after == BARE and before != BARE):  # BUILT to BUILT: pulled down and built anew
        return BUILDING
    if before == TREES and after != TREES:
        return CLEARED
    return OTHER


def reader():
    with open(READER, encoding="utf-8") as f:
        return np.array(json.load(f)["weights"], np.float32)  # (65, classes): 64 numbers and a constant


def compare(first, last, weights):
    """(distance, chance of each class before, and after) of the cells; the distance is -1 where a year has nothing."""
    known = (first[0] != similar.NONE) & (last[0] != similar.NONE)
    if not known.any():
        raise RuntimeError(similar.NOT_THERE)
    height, width = known.shape
    moved = np.zeros((height, width), np.float32)
    chances = [np.zeros((weights.shape[1], height, width), np.float32) for _ in range(2)]
    for r in range(0, height, ROWS):
        both = [similar.unit(n[:, r:r + ROWS]) for n in (first, last)]
        moved[r:r + ROWS] = 1 - (both[0] * both[1]).sum(0)
        for out, part in zip(chances, both):
            z = np.tensordot(weights[:-1].T, part, 1) + weights[-1][:, None, None]
            z = np.exp(z - z.max(0))
            out[:, r:r + ROWS] = z / z.sum(0)
    moved[~known] = float(np.median(moved[known]))
    moved = cv2.GaussianBlur(moved, (0, 0), 1.0)
    moved[~known] = -1
    return moved, *([cv2.GaussianBlur(c, (0, 0), 1.0) for c in chance] for chance in chances)


def threshold(moved, area):
    return min(LIMITS[1], max(LIMITS[0], USUAL * float(np.median(moved[area & (moved >= 0)]))))


def find(moved, before, after, area, least, grid, centre):
    """The places, the largest first, and how many were left out."""
    was, now = np.argmax(before, 0), np.argmax(after, 0)
    risen = (after[BUILT] + after[BARE] - before[BUILT] - before[BARE] > RISE) & ~np.isin(now, (BUILT, BARE, WATER)) & (was != WATER)
    now[risen] = np.where(after[BUILT] > after[BARE], BUILT, BARE)[risen]
    kinds = np.array([[GROUPS.index(group_of(a, b)) for b in range(len(NAMES))] for a in range(len(NAMES))])[was, now]
    changed = cv2.morphologyEx((area & (moved >= least)).astype(np.uint8), cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    # One kind for the cells around, so that a site does not fall into pieces
    share = np.stack([cv2.GaussianBlur(((kinds == k) & (changed > 0)).astype(np.float32), (0, 0), 2.0) for k in range(len(GROUPS))])
    share[GROUPS.index(OTHER)] *= 0.5  # the blurred rim of a site looks like nothing in particular
    kinds = share.argmax(0)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(changed, connectivity=8)
    many = np.zeros((count, len(GROUPS)))
    np.add.at(many, (labels.ravel(), kinds.ravel()), 1)
    many[:, GROUPS.index(OTHER)] *= 0.5
    whole = stats[:, 4] * grid.cell ** 2 <= ONE_HA * 1e4
    whole[0] = False
    kinds = np.where(whole[labels], many.argmax(1)[labels], kinds)
    smallest, found = max(2, math.ceil(LEAST_HA * 1e4 / grid.cell ** 2)), []
    for k, group in enumerate(GROUPS):
        count, labels, stats, _ = cv2.connectedComponentsWithStats(((changed > 0) & (kinds == k)).astype(np.uint8), connectivity=8)
        for i in range(1, count):
            x, y, w, h, cells = (int(v) for v in stats[i])
            if cells >= smallest:
                found.append((cells, group, x, y, labels[y:y + h, x:x + w] == i))
    found.sort(key=lambda f: -f[0])
    places = []
    for cells, group, x, y, part in found[:MOST]:
        height, width = part.shape
        window = np.s_[y:y + height, x:x + width]
        a, b = was[window][part], now[window][part]
        pairs = np.bincount(a * len(NAMES) + b, minlength=len(NAMES) ** 2)
        fits = [group_of(*divmod(i, len(NAMES))) == group for i in range(len(pairs))]
        one, other = divmod(int(np.where(fits, pairs, -1).argmax()), len(NAMES))
        deep = cv2.distanceTransform(np.pad(part, 1).astype(np.uint8), cv2.DIST_L2, 3)[1:-1, 1:-1]
        r, c = np.unravel_index(int(deep.argmax()), deep.shape)
        lon, lat = grid.lonlat(x + c + 0.5, y + r + 0.5)
        places.append({"name": f"Nơi {len(places) + 1}", "group": group, "before": one, "after": other,
                       "score": round(min(1.0, float(moved[window][part].mean())), 3), "lon": round(lon, 6), "lat": round(lat, 6),
                       "distance": round(bases.distance_km(centre, (lon, lat)), 2), "hectares": round(cells * grid.cell ** 2 / 1e4, 1),
                       "outline": similar.outline_of(part, x, y, grid).ExportToWkt()})
    return places, max(0, len(found) - len(places))


def numbers_of(years, centre, radius_km, grid, folder):
    """The numbers of each year; those that the folder already has are not read again."""
    kept = os.path.join(folder, "area.json")
    key = [*(round(v, 6) for v in centre), radius_km]
    same = os.path.exists(kept) and json.load(open(kept, encoding="utf-8")) == key
    files = {y: os.path.join(folder, f"{y}.npy") for y in years}
    missing = [y for y in years if not (same and os.path.exists(files[y]))]
    if missing:
        progress(3, "thay đổi: tra kho dữ liệu")
        there = similar.files_by_year(grid.box())
        if not same:
            for name in os.listdir(folder):
                if name.endswith((".npy", "ground.json", ".tif", ".tif.json")):  # of another area
                    os.remove(os.path.join(folder, name))
        for y in missing:
            if y not in there:
                raise RuntimeError(f"Kho dữ liệu AlphaEarth chưa có năm {y} ở đây. Các năm có: {min(there)} đến {max(there)}")
        with open(kept, "w", encoding="utf-8") as f:
            json.dump(key, f)
    for n, y in enumerate(missing):
        def step(share, n=n, y=y):
            progress(8 + 76 * (n + share) / len(missing), f"thay đổi: tải đặc trưng mặt đất năm {y}")

        np.save(files[y], similar.read_numbers(there[y][0], grid, step))
        log("OK", f"Dữ liệu năm {y}, {len(there[y][0])} tệp")
    return [np.load(files[y]) for y in years]


def changes(args, centre, years):
    grid = similar.Grid(centre, args.radius, similar.cell_of(args.radius))
    first, last = numbers_of(years, centre, args.radius, grid, args.output)
    progress(86, "thay đổi: so sánh hai năm")
    moved, before, after = compare(first, last, reader())
    area = similar.inside(grid, args.radius)
    least = threshold(moved, area)
    places, more = find(moved, before, after, area, least, grid, centre)
    ground = os.path.join(args.output, "ground.json")
    if os.path.exists(ground):  # another pair of years of the same area
        background = json.load(open(ground, encoding="utf-8"))
    else:
        progress(94, "thay đổi: vẽ nền địa hình")
        background = bases.draw_ground(centre, args.radius, args.output)
        with open(ground, "w", encoding="utf-8") as f:
            json.dump(background, f)
    log("OK", f"{len(places)} nơi thay đổi, ngưỡng {least:.2f}")
    return "changes", {"centre": centre, "radius": args.radius, "years": years, "background": background, "places": places,
                       "more": more, "cell": grid.cell, "threshold": round(least, 3)}


def window_of(outline):
    """(west, south, east, north) of a square with some room around the outline."""
    west, east, south, north = outline.GetEnvelope()
    side = max(LEAST_SIDE, 1.5 * max(east - west, north - south))
    x, y = (west + east) / 2, (south + north) / 2
    return x - side / 2, y - side / 2, x + side / 2, y + side / 2


def preview(images, days, outline):
    """The place in both years, side by side, with its outline; both BGR images are (array, transform)."""
    west, _, east, north = window = window_of(outline)
    zoom, sides = PREVIEW / (east - west), []
    rings = []
    for i in range(outline.GetGeometryCount()):
        part = outline.GetGeometryRef(i)
        for ring in ([part.GetGeometryRef(k) for k in range(part.GetGeometryCount())] if part.GetGeometryCount() else [part]):
            rings.append(np.array([((x - west) * zoom, (north - y) * zoom) for x, y, *_ in ring.GetPoints()]).round().astype(np.int32))
    for (image, (x0, step, _, y1, _, _)), day in zip(images, days):
        # A cell of the picture -> a pixel of the image; what lies outside is black
        size = 1 / (zoom * step)
        change = np.array([[size, 0, (west - x0) / step + size / 2 - 0.5], [0, size, (y1 - north) / step + size / 2 - 0.5]])
        if size > 2:  # a large place: no aliasing
            r0, r1 = (int(np.clip((y1 - v) / step, 0, image.shape[0])) for v in (north, window[1]))
            c0, c1 = (int(np.clip((v - x0) / step, 0, image.shape[1])) for v in (west, east))
            n = int(size)
            part = image[r0:r1, c0:c1]
            part = cv2.resize(part, (max(1, part.shape[1] // n), max(1, part.shape[0] // n)), interpolation=cv2.INTER_AREA)
            change = np.array([[size / n, 0, ((west - x0) / step - c0) / n], [0, size / n, ((y1 - north) / step - r0) / n]])
        else:
            part = image
        side = cv2.warpAffine(part, change, (PREVIEW, PREVIEW), flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP)
        for color, width in (((0, 0, 0), 6), ((0, 235, 255), 3)):
            cv2.polylines(side, rings, True, color, width, cv2.LINE_AA)
        side[:30, :130] //= 4  # a dark ground for the day
        cv2.putText(side, day, (6, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 1, cv2.LINE_AA)
        sides.append(side)
    return np.hstack([sides[0], np.full((PREVIEW, 8, 3), 255, np.uint8), sides[1]])


def pictures(args, centre, years):
    """The images of both years of the whole area, and a small one of each place of changes.json."""
    sea.configure_network()  # for many readings of the same files
    with open(os.path.join(args.output, "changes.json"), encoding="utf-8") as f:
        places = json.load(f)["places"]
    up, side = args.radius / 110.6, args.radius / (111.3 * math.cos(math.radians(centre[1])))
    bbox = (centre[0] - side, centre[1] - up, centre[0] + side, centre[1] + up)
    grid, found = sea.make_grid(bbox), []
    for n, year in enumerate(years):
        def step(share, n=n, year=year):
            progress(1 + 94 * (n + share) / len(years), f"ảnh: tải ảnh năm {year}")

        step(0)
        path = os.path.abspath(os.path.join(args.output, f"{year}_Sentinel-2.tif"))
        about = path + ".json"
        if not os.path.exists(about):  # else of the last pair of years
            row, bands = yearly.image_of(year, bbox, grid, range(1, 13), 3, step, 10 if args.radius <= FINE_KM else 20)
            if bands is None:
                raise RuntimeError(f"Không có ảnh năm {year} dùng được ở đây ({row['reason']})")
            yearly.write_image(path, bands, grid)
            with open(about, "w", encoding="utf-8") as f:
                json.dump({"year": year, "time": row["time"], "picture": path}, f)
        with open(about, encoding="utf-8") as f:
            found.append(json.load(f))
    progress(96, "ảnh: vẽ vùng thay đổi")
    images = []
    for p in found:
        ds = gdal.Open(p["picture"])
        images.append((np.ascontiguousarray(ds.ReadAsArray()[::-1].transpose(1, 2, 0)), ds.GetGeoTransform()))
    ds = None
    wgs84 = osr.SpatialReference()
    wgs84.ImportFromEPSG(4326)
    wgs84.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    to_grid, folder = osr.CoordinateTransformation(wgs84, grid.srs), "_".join(map(str, years))
    os.makedirs(os.path.join(args.output, folder), exist_ok=True)
    previews = {}
    for p in places:
        outline = ogr.CreateGeometryFromWkt(p["outline"])
        outline.Transform(to_grid)
        path = os.path.abspath(os.path.join(args.output, folder, p["name"].split()[-1] + ".jpg"))
        ok, data = cv2.imencode(".jpg", preview(images, [f["time"][:10] for f in found], outline), [cv2.IMWRITE_JPEG_QUALITY, 88])
        with open(path, "wb") as f:  # not imwrite: it cannot write to every folder name
            f.write(data)
        previews[p["name"]] = path
    log("OK", f"Ảnh {found[0]['time'][:10]} và {found[1]['time'][:10]}, {len(previews)} nơi")
    return "pictures", {"pictures": found, "previews": previews}


def main():
    parser = argparse.ArgumentParser(description="Changes of the ground between two years")
    parser.add_argument("--centre", required=True, help="lon,lat (WGS 84) of the area")
    parser.add_argument("--radius", type=float, default=10, help="km")
    parser.add_argument("--years", required=True, help="first,last")
    parser.add_argument("--pictures", action="store_true", help="Images of both years, for the changes.json that is in --output")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    similar.configure()
    try:
        centre = tuple(float(v) for v in args.centre.split(","))
        years = sorted(int(y) for y in args.years.split(","))
        if not (0 < args.radius <= MAX_KM and all(map(math.isfinite, centre))):
            raise RuntimeError(f"Bán kính tìm tối đa {MAX_KM} km")
        if len(years) != 2 or years[0] == years[1] or years[0] < FIRST_YEAR:
            raise RuntimeError(f"Cần hai năm khác nhau, từ {FIRST_YEAR} trở đi")
        os.makedirs(args.output, exist_ok=True)
        key, found = pictures(args, centre, years) if args.pictures else changes(args, centre, years)
        path = os.path.abspath(os.path.join(args.output, f"{key}.json"))
        with open(path, "w", encoding="utf-8") as f:
            json.dump(found, f, ensure_ascii=False)
        progress(100, "xong")
        result(output=os.path.abspath(args.output), **{key: path})
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
