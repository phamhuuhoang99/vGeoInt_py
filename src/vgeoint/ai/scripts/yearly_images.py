#!/usr/bin/env python3
"""Diễn biến khu vực qua nhiều năm: one natural-colour Sentinel-2 image a year, with as few clouds as possible.

The clearest pass of the year is the image; what clouds hide in it is taken from the next clearest passes of the same
year, brought to its brightness. All the years have the same colour scale, so that they can be compared.
Runs with the GUI environment (GDAL, numpy, OpenCV), on the CPU.

Output folder: <year>_Sentinel-2.tif, summary.json (one row a year).
"""

import argparse
import json
import os
import sys
from datetime import date

import numpy as np

try:
    from vgeoint.ai.scripts import fire_monitor as fire
    from vgeoint.ai.scripts import flood_monitor as flood
    from vgeoint.ai.scripts import free_imagery_download as pc
    from vgeoint.ai.scripts import sea_monitor as sea
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import fire_monitor as fire
    import flood_monitor as flood
    import free_imagery_download as pc
    import sea_monitor as sea

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

log = pc.log
FIRST_YEAR = 2016  # of the free images, 10 m
MAX_SIDE = 3000  # pixels (30 km)
MAX_CLOUD, MIN_COVER = 70, 0.2
LOOKED_AT = 6  # passes of a year whose cloud mask is read, the least cloudy first
CLEAR = 0.98  # nothing to fill, no other pass to look for
MIN_CLEAR = 0.3  # of the region: less is not an image of the year
MIN_FILL = 0.002  # a pass that adds less is not used
UNREADABLE = "không đọc được ảnh"


def needed(items, bbox):
    """Without the scenes that show nothing more of the region: neighbours overlap, and a scene can be there twice."""
    kept, share = [], 0.0
    for item in sorted(items, key=lambda i: -flood.footprint([i], bbox)):
        more = flood.footprint([*kept, item], bbox)
        if not kept or more > share + 0.001:
            kept, share = [*kept, item], more
    return kept


def candidates(bbox, year, months):
    """The passes of the year, the most promising first."""
    passes = [p for p in sea.find_passes("s2", bbox, f"{year}-01-01", f"{year + 1}-01-01", MAX_CLOUD) if p[0].month in months]
    rated = [(fire.cloudiness(items) + 100 * (1 - flood.footprint(items, bbox)), when, items) for when, items in passes
             if flood.footprint(items, bbox) >= MIN_COVER]
    return [(when, needed(items, bbox)) for _, when, items in sorted(rated, key=lambda r: r[:2])[:LOOKED_AT]]


def read_clear(items, grid):
    """Where the ground is seen."""
    scl, = sea.read_many(items, [("SCL", 20, "near")], grid)
    return fire.clear_ground(scl, [scl])


def read_colours(items, grid, metres=10):
    offsets = [pc.s2_offset(i, "sentinel-2-l2a") for i in items]
    return sea.read_many(items, [(b, metres, "near") for b in ("B04", "B03", "B02")], grid, offsets)


def fill(bands, clear, other, other_clear):
    """Hidden pixels from another pass, at the brightness of the first one. Returns the pixels taken."""
    taken = ~clear & other_clear & np.logical_and.reduce([b > 0 for b in other])
    both = clear & other_clear
    for band, more in zip(bands, other):
        ratio = float(np.median(band[both]) / max(1.0, np.median(more[both]))) if both.sum() > 1000 else 1.0
        band[taken] = more[taken] * min(max(ratio, 0.6), 1.6)
    return taken


def image_of(year, bbox, grid, months, most, step=lambda share: None, metres=10):
    """`step` hears the share of the year that is done: a year takes long enough to look stuck."""
    row = {"year": year, "time": str(year), "sensor": "Sentinel-2", "visible": 0, "filled": [], "reason": "", "picture": ""}
    found = candidates(bbox, year, months)
    if not found:
        return {**row, "reason": "không có ảnh ít mây"}, None
    looked, failed = [], 0
    for n, (when, items) in enumerate(found):
        step(0.1 + 0.5 * n / len(found))
        try:
            clear = read_clear(items, grid)
        except Exception as e:  # one unreadable image must not lose the year
            log("WARN", f"Sentinel-2 {when:%d/%m/%Y}: {e}")
            failed += 1
            continue
        looked.append((float(clear.mean()), when, items, clear))
        if looked[-1][0] >= CLEAR:
            break
    looked.sort(key=lambda r: -r[0])
    bands = None
    step(0.6)
    while looked and bands is None:
        share, when, items, clear = looked.pop(0)
        if share < MIN_CLEAR:
            return {**row, "reason": "nhiều mây"}, None
        try:
            bands = read_colours(items, grid, metres)
        except Exception as e:
            log("WARN", f"Sentinel-2 {when:%d/%m/%Y}: {e}")
            failed += 1
    if bands is None:
        return {**row, "reason": UNREADABLE if failed else "nhiều mây"}, None
    row["time"] = f"{when.astimezone(fire.VN):%d/%m/%Y %H:%M}"
    clear &= np.logical_and.reduce([b > 0 for b in bands])
    for n, (_, other, items, other_clear) in enumerate(looked[:most - 1]):
        step(0.75 + 0.25 * n / most)
        if clear.mean() >= CLEAR:
            break
        if (~clear & other_clear).mean() < MIN_FILL:
            continue
        try:
            more = read_colours(items, grid, metres)
        except Exception as e:  # the holes stay
            log("WARN", f"Sentinel-2 {other:%d/%m/%Y}: {e}")
            continue
        taken = fill(bands, clear, more, other_clear)
        for band, b in zip(bands, more):  # outside the scenes of the first pass a cloud is better than nothing
            band[band == 0] = b[band == 0]
        clear |= taken
        row["filled"].append({"date": f"{other.astimezone(fire.VN):%d/%m/%Y}", "percent": round(100 * float(taken.mean()), 1)})
    row["visible"] = min(100, round(100 * float(clear.mean())))
    return row, bands


def write_image(path, bands, grid):
    """With the colour scale of Giám sát công trình mới, the same for every year."""
    sea.write_picture(path, [np.where(b > 0, np.clip(b / 2600, 0, 1) ** 0.8 * 254 + 1, 0).astype(np.uint8) for b in bands], grid)


def run(args):
    bbox = pc.parse_region(args.region)
    grid = sea.make_grid(bbox)
    if max(grid.width, grid.height) > MAX_SIDE:
        raise RuntimeError(f"Khu vực quá lớn: tối đa {MAX_SIDE * sea.SCALE // 1000} km mỗi chiều")
    first, last = (date.fromisoformat(d).year for d in (args.start, args.end))
    first = max(first, FIRST_YEAR)
    if last <= first:
        raise RuntimeError(f"Cần ít nhất 2 năm, từ {FIRST_YEAR} trở đi")
    a, b = (int(m) for m in args.months.split("-"))
    os.makedirs(args.output, exist_ok=True)
    rows = []
    for n, year in enumerate(range(first, last + 1)):
        def step(share, n=n, year=year):
            progress(1 + 98 * (n + share) / (last - first + 1), f"năm {year}")

        step(0)
        try:
            row, bands = image_of(year, bbox, grid, range(a, b + 1), args.max_passes, step)
        except Exception as e:  # the search failed: the other years may work
            log("ERROR", f"Năm {year}: {e}")
            row, bands = {"year": year, "time": str(year), "sensor": "Sentinel-2", "visible": 0, "filled": [],
                          "reason": UNREADABLE, "picture": ""}, None
        row["index"] = len(rows) + 1
        rows.append(row)
        if bands is None:
            log("WARN", f"Năm {year}: {row['reason']}")
            continue
        path = os.path.join(args.output, f"{year}_Sentinel-2.tif")
        write_image(path, bands, grid)
        row["picture"] = os.path.abspath(path)
        log("OK", f"Năm {year}: ảnh {row['time']}, quan sát được {row['visible']} %"
                  + "".join(f", lấp mây {f['percent']:g} % bằng ảnh {f['date']}" for f in row["filled"]))
    if sum(bool(r["picture"]) for r in rows) < 2:
        raise RuntimeError("Không đủ ảnh: cần ảnh ít mây của ít nhất 2 năm")
    summary = {"region": args.region, "start": args.start, "end": args.end, "months": args.months, "area": args.area,
               "folder": os.path.abspath(args.output), "passes": rows}
    summary_path = os.path.abspath(os.path.join(args.output, "summary.json"))
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    progress(100, "Xong")
    result(output=os.path.abspath(args.output), summary=summary_path)


def main():
    parser = argparse.ArgumentParser(description="One Sentinel-2 image a year")
    parser.add_argument("--region", required=True, help="minLon,minLat,maxLon,maxLat (WGS 84)")
    parser.add_argument("--start", required=True, help="YYYY-MM-DD: its year is the first")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD: its year is the last")
    parser.add_argument("--months", default="1-12", help="Images of these months only, e.g. 1-3")
    parser.add_argument("--max_passes", type=int, default=4, help="Passes put together in one image, to fill the clouds")
    parser.add_argument("--area", default="", help="Name of the region")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    sea.configure_network()
    try:
        run(args)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
