"""Giám sát định kỳ: one check of a region that is watched, run by vgeoint.app.watches.

1. Lists the images of the region (a search, nothing is downloaded). Without a new one since the last check: stops there.
2. Otherwise runs the tool (sea, flood, fire, construction) as its dialog does.
3. Compares with what was known at the last check: `alert` when the change reaches the threshold of the user.

    python scheduled_monitor.py --kind sea --state state.json -- <arguments of sea_monitor.py>

state.json: {"threshold": number, "images": [...] or null at the first check, "days": {day: fires}, "pending": hectares,
"previous": [summary.json of the earlier checks]}. The last event gives the new `state`.
"""

import argparse
import importlib
import json
import os
import sys
from datetime import datetime, timedelta

from osgeo import ogr

from vgeoint.ai.scripts import flood_monitor as flood
from vgeoint.ai.scripts import free_imagery_download as pc
from vgeoint.ai.scripts import sea_monitor as sea
from vgeoint.ai.scripts._events import progress, result

log = pc.log
KINDS = ("sea", "flood", "fire", "construction")
SENSORS = {"Sentinel-1": "s1", "Sentinel-2": "s2"}
MAX_CLOUD = {"sea": 80, "fire": 85, "construction": 60}  # of the images each tool looks at
UNREADABLE = "không đọc được ảnh"  # tried again at the next check
LATE_DAYS = 2  # the fires of a day may still be completed two days later
KNOWN_SHARE = 0.5  # of a construction zone inside the earlier ones: not a new zone


def inputs(argv):
    parser = argparse.ArgumentParser()
    for name in ("--region", "--start", "--end"):
        parser.add_argument(name)
    parser.add_argument("--sensors", default="s1,s2")
    parser.add_argument("--sources", default="spots,burnt")
    return parser.parse_known_args(argv)[0]


def available(kind, args):
    """["s1 2026-12-30T05:45", ...] (UTC): the images that the tool could use in the period."""
    bbox = pc.parse_region(args.region)
    end = (datetime.strptime(args.end, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    sensors = {"sea": args.sensors.split(","), "flood": ["s1"], "construction": ["s2"],
               "fire": ["s2"] if "burnt" in args.sources.split(",") else []}[kind]
    found = []
    for sensor in sensors:
        for when, items in sea.find_passes(sensor, bbox, args.start, end, MAX_CLOUD.get(kind, 80)):
            if kind == "sea" or flood.footprint(items, bbox) >= flood.MIN_COVER:
                found.append(f"{sensor} {when:%Y-%m-%dT%H:%M}")
    return found


def _same(a, b):
    """The hour of a pass moves by some minutes when a scene of it is published late."""
    (sensor, when), (other, then) = a.split(), b.split()
    return sensor == other and abs(datetime.fromisoformat(when) - datetime.fromisoformat(then)) < timedelta(minutes=15)


def fresh(found, known):
    return [f for f in found if not any(_same(f, k) for k in known)]


def key_of(p):
    """Key of a row of the summary (Vietnamese hour), None for a day of fires."""
    if p["sensor"] not in SENSORS:
        return None
    return f"{SENSORS[p['sensor']]} {datetime.strptime(p['time'], '%d/%m/%Y %H:%M') - timedelta(hours=7):%Y-%m-%dT%H:%M}"


def number(value):
    text = f"{value:,.1f}" if value % 1 and value < 10 else f"{value:,.0f}"
    return text.replace(",", " ").replace(".", ",").replace(" ", ".")


# ------------------------------------------------- comparison: (change, words, row to look at), change None = no image
def _sea(rows, state):
    rows = [p for p in rows if p["ships"] is not None]
    if not rows:
        return None, "", None
    best = max(rows, key=lambda p: ((p["new"] or 0) + (p["gone"] or 0), p["index"]))
    words = f"{best['time']}: {best['ships']} tàu"
    if best["new"] is not None:
        words += f", {best['new']} xuất hiện, {best['gone'] or 0} rời đi"
    return (best["new"] or 0) + (best["gone"] or 0), words, best


def _flood(rows, state):
    if not rows:
        return None, "", None
    level = peak = state["pending"]
    best = rows[-1]
    for p in rows:
        level = max(0, level + (p["change_ha"] or 0))
        if level > peak:
            peak, best = level, p
    state["pending"] = level
    words = f"{best['time']}: ngập {number(best['flood_ha'])} ha"
    if peak:
        words += f", tăng {number(peak)} ha"
    return peak, words, best


def _zones(path, index):
    ds = ogr.Open(path)
    layer = ds.GetLayer(0)
    layer.SetAttributeFilter(f"luot = {int(index)}")
    return [f.GetGeometryRef().Clone().Buffer(0) for f in layer]


def _construction(summary, rows, state, folder):
    usable = [p for p in summary["passes"] if not p["reason"] and not p["before"]]
    if not usable:
        return None, "", None
    last = usable[-1]
    known = ogr.Geometry(ogr.wkbMultiPolygon)
    for path in state["previous"]:
        try:
            with open(path, encoding="utf-8") as f:
                old = [p for p in json.load(f)["passes"] if not p["reason"] and not p["before"]]
            for zone in _zones(os.path.join(os.path.dirname(path), "construction.gpkg"), old[-1]["index"]) if old else ():
                known = known.Union(zone)
        except (OSError, ValueError, KeyError, AttributeError, RuntimeError) as e:
            log("WARN", f"Không đọc được kết quả cũ {path}: {e}")
    new = [z for z in _zones(os.path.join(folder, "construction.gpkg"), last["index"])
           if z.Intersection(known).GetArea() < KNOWN_SHARE * z.GetArea()]
    area = sum(z.GetArea() for z in new) / 10_000
    state["pending"] += area
    words = f"{last['time']}: {last['zones']} vùng, {number(last['new_ha'])} ha"
    if new:
        words += f"; {len(new)} vùng chưa thấy ở lần trước, {number(area)} ha"
    return state["pending"], words, last


def _fire(summary, rows, state, threshold, first):
    """Fires of the days not known yet; a new burnt zone counts whatever the threshold (it has a smallest area)."""
    parts, best, change = [], None, None
    days = {p["time"]: p for p in summary["passes"] if p["fires"] is not None}
    known = state["days"]
    if "spots" in summary["sources"] and (days or summary["days_checked"]):
        def day(text):
            return datetime.strptime(text, "%d/%m/%Y")

        since = datetime.strptime(state["checked"], "%Y-%m-%d") - timedelta(days=LATE_DAYS) if state["checked"] else datetime.min
        more = {t: p["fires"] - known.get(t, 0) for t, p in days.items() if day(t) >= since and p["fires"] > known.get(t, 0)}
        change = sum(more.values())
        if more:
            best = days[max(more, key=more.get)]
            parts.append(f"{number(change)} điểm cháy{'' if first else ' mới'}" + (f", nhiều nhất ngày {best['time']}" if len(more) > 1 else
                                                              f" ngày {best['time']}"))
        else:
            parts.append("không có điểm cháy" + ("" if first else " mới"))
        state["days"] = {t: max(p["fires"], known.get(t, 0)) for t, p in days.items()}
    images = [p for p in rows if p["fires"] is None]
    if images:
        burnt = max(images, key=lambda p: (p["new_ha"] or 0, p["index"]))
        change = change or 0
        if burnt["new_ha"] and burnt["new_ha"] > 0:
            parts.append(f"cháy thêm {number(burnt['new_ha'])} ha ({burnt['time']})")
            change = max(change, threshold)
            best = best or burnt
        elif not parts:
            parts.append(f"{burnt['time']}: đã cháy {number(burnt['burnt_ha'])} ha, không tăng")
        best = best or burnt
    if best is None and days:
        best = list(days.values())[-1]
    return change, "; ".join(parts), best


def compare(kind, summary, folder, found, state, threshold, today):
    """What to tell of this check, with the state for the next one (`state` is not modified)."""
    first = state.get("images") is None
    before = state.get("images") or []
    state = {"images": found, "days": state.get("days") or {}, "pending": state.get("pending") or 0,
             "previous": state.get("previous") or [], "checked": state.get("checked") or ""}
    new = fresh(found, before)
    rows, unreadable = [], []
    for p in summary["passes"]:
        key = key_of(p)
        if key is None or p.get("before"):
            continue
        if p["reason"] == UNREADABLE:
            unreadable.append(key)
        elif not p["reason"] and any(_same(key, n) for n in new):
            rows.append(p)
    if summary.get("problems"):  # one source failed: its images are looked at again
        state["images"] = before
    elif unreadable:
        state["images"] = [f for f in found if not any(_same(f, k) for k in unreadable)]
    if kind == "sea":
        change, words, best = _sea(rows, state)
    elif kind == "flood":
        change, words, best = _flood(rows, state)
    elif kind == "fire":
        change, words, best = _fire(summary, rows, state, threshold, first)
    else:
        change, words, best = _construction(summary, rows, state, folder)
    alert = not first and change is not None and change > 0 and change >= threshold
    if first or alert:
        state["pending"] = 0
    state["checked"] = today
    del state["previous"]
    return {"new": True, "first": first, "alert": alert, "text": words or "Có ảnh mới nhưng không dùng được (mây che hoặc lỗi)",
            "index": best["index"] if best else None, "state": state}


def main():
    split = sys.argv.index("--") if "--" in sys.argv else len(sys.argv)
    parser = argparse.ArgumentParser(description="One check of a watched region")
    parser.add_argument("--kind", required=True, choices=KINDS)
    parser.add_argument("--state", required=True)
    own = parser.parse_args(sys.argv[1:split])
    argv = sys.argv[split + 1:]
    args = inputs(argv)
    with open(own.state, encoding="utf-8") as f:
        state = json.load(f)
    sea.configure_network()
    progress(0, "ảnh mới")
    try:
        found = available(own.kind, args)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)
    daily = own.kind == "fire" and "spots" in args.sources.split(",")  # the fires are not in the list of images
    if not daily and not fresh(found, state.get("images") or []):
        log("OK", "Chưa có ảnh mới")
        result(new=False, first=False, alert=False, text="", index=None, summary="", state=None)
        return
    log("OK", f"{len(fresh(found, state.get('images') or []))} ảnh mới")

    summaries = []
    module = importlib.import_module(f"vgeoint.ai.scripts.{own.kind}_monitor")
    module.result = lambda **data: summaries.append(data["summary"])  # one result event only: the one below
    sys.argv = [module.__file__, *argv]
    module.main()  # ends the script with the reason when it fails
    with open(summaries[-1], encoding="utf-8") as f:
        summary = json.load(f)
    verdict = compare(own.kind, summary, os.path.dirname(summaries[-1]), found, state, state["threshold"], args.end)
    result(summary=summaries[-1], **verdict)


if __name__ == "__main__":
    main()
