#!/usr/bin/env python3
"""Cầu, nút giao trọng yếu: the bridges and junctions around a point whose loss lengthens the ways of the area the most, or
cuts a part of it off.

Free data, no account: the roads, bridges and settlements of OpenStreetMap (or of a stored area, see offline_store). Points
spread over the area stand for where people go from and to; the quickest way between each two of them is found on the roads,
and once more without each bridge and each large junction that it uses. Traffic itself is not known: every way counts the
same. Runs with the GUI environment, on the CPU. Writes critical.json, and a pale picture of the ground for a report, into
--output.
"""

import argparse
import heapq
import json
import math
import os
import sys
from array import array
from concurrent.futures import ThreadPoolExecutor

import numpy as np

try:
    from vgeoint.ai.scripts import bases, route
    from vgeoint.ai.scripts import infrastructure as infra
    from vgeoint.ai.scripts import sea_monitor as sea
    from vgeoint.ai.scripts._events import progress, result
except ImportError:  # stand-alone run outside the app
    import bases
    import infrastructure as infra
    import route
    import sea_monitor as sea

    def progress(*a, **k):
        pass

    def result(*a, **k):
        pass

log = bases.log
MAX_KM = 40
CUT, FAR, NEAR, JUNCTION = "cat_roi", "vong_xa", "vong_gan", "nut_giao"
GROUPS = (CUT, FAR, NEAR, JUNCTION)
FAR_KM, LEAST_KM = 5, 1  # of a detour between the two ends of a bridge; a shorter one is not told
SMALL_ROADS_KM2 = 2100  # in a larger area the streets are left out
CELLS = 8  # each way: one point where people go from and to in each cell
MOST_BRIDGES, MOST_JUNCTIONS = 40, 15
LEAST_SHARE = 0.03  # of the ways: a junction that fewer use is not told
ONE_JUNCTION = 60  # metres: the crossings of two dual carriageways, a roundabout
LOST, OUTSIDE = 120, 30  # minutes, that a way which is no longer there counts for in the order; when one may lead around outside
TRIED = 60  # junctions, those on the most ways
SAME_WAYS = 0.6  # two junctions, or a bridge and one, on this share of the same ways: only the worse one is told
WORK = 800_000  # nodes of the network times points to start from
OWN_WAY = 1000  # metres: a settlement at the end of a road longer than this is told apart from where the road joins
PLACES = "town|village|hamlet|suburb|quarter|neighbourhood"
SPEEDS = route.MODES["wheeled"]["roads"]


def region_of(centre, radius_km):
    """With room for detours."""
    room = 1.3 * radius_km + 3
    kx, ky = 111.32 * math.cos(math.radians(centre[1])), 110.574
    return centre[0] - room / kx, centre[1] - room / ky, centre[0] + room / kx, centre[1] + room / ky


def small_roads(radius_km):
    return (2 * (1.3 * radius_km + 3)) ** 2 <= SMALL_ROADS_KM2


def query(bbox, streets):
    west, south, east, north = bbox
    box = f"({south:.5f},{west:.5f},{north:.5f},{east:.5f})"
    kinds = [*route.MAIN, "secondary", "tertiary", "unclassified", *(("residential", "living_street", "road") if streets else ())]
    return (f'[out:json][timeout:55];(way["highway"~"^({"|".join(kinds)})(_link)?$"]{box};'
            f'node["place"~"^({PLACES})$"]{box};node["place"="city"]{box};nwr["man_made"="bridge"]["name"]{box};);out body geom;')


# ------------------------------------------------------------------- bridges
class Span(infra.Bridge):
    """A bridge that knows its ways."""

    def __init__(self, name, shape, tags, ways, line=None):
        super().__init__(name, shape, tags)
        self.ways, self.line = set(ways), line

    def take(self, other):
        super().take(other)
        self.ways |= other.ways


def same_span(a, b):
    """Bridges side by side or one after the other; not one that crosses the other."""
    if a.name and b.name:
        return infra.SAME_NAME if a.name.lower() == b.name.lower() else None
    if a.line and b.line and abs(route.cosine(a.line, b.line)) < 0.8:
        return None
    return infra.BESIDE


def read(elements, plane, bbox):
    """(roads [{nodes, xy, metres, rank, speed, name}], bridges, places [(name, x, y, rank)])."""
    roads, spans, places = [], [], []
    order = {"city": 0, "town": 1, "suburb": 2, "village": 2}
    for e in elements:
        tags = e.get("tags", {})
        if e["type"] == "node" and "place" in tags:
            if bases.name_of(tags):
                places.append((bases.name_of(tags), *plane.xy(e["lon"], e["lat"]), order.get(tags["place"], 3)))
            continue
        kind = tags.get("highway", "").removesuffix("_link")
        if e["type"] != "way" or not kind:
            if tags.get("man_made") == "bridge":
                shape = bases.shape_of(e, plane)
                if shape is not None and not shape.IsEmpty():
                    spans.append(Span(bases.name_of(tags), shape, {"osm": f"{e['type']}/{e['id']}"}, ()))
            continue
        if tags.get("area") == "yes" or tags.get("access") in ("no", "private") or None in e["geometry"] or \
                len(e["nodes"]) != len(e["geometry"]) or len(e["nodes"]) < 2 or not SPEEDS.get(kind):
            continue
        xy = [plane.xy(p["lon"], p["lat"]) for p in e["geometry"]]
        if tags.get("bridge", "no") != "no":
            name = tags.get("bridge:name") or bases.name_of(tags)
            own = "bridge:name" in tags or infra.is_bridge_name(name)
            shape = bases.shape_of(e, plane)
            if shape is not None:
                spans.append(Span(name if own else "", shape, {**tags, "osm": f"way/{e['id']}"}, [len(roads)], xy))
        roads.append({"nodes": e["nodes"], "xy": xy, "speed": SPEEDS[kind],
                      "rank": 0 if kind in route.MAIN else 1 if kind in ("secondary", "tertiary") else 2,
                      "link": tags["highway"].endswith("_link"),
                      "name": (tags.get("ref") or "").split(";")[0].strip()
                      or ("" if infra.is_bridge_name(bases.name_of(tags)) else bases.name_of(tags)),
                      "out": [not (bbox[0] <= p["lon"] <= bbox[2] and bbox[1] <= p["lat"] <= bbox[3]) for p in e["geometry"]]})
    bridges = [s for s in (bases.put_together(spans, same_span) if spans else []) if s.ways]
    return roads, bridges, places


# ------------------------------------------------------------------- network
class Network:
    """The largest connected part of the roads. Nodes: crossings, ends, and what must be told apart; `next`[i] =
    [(other node, seconds, metres, number of the bridge or -1)]."""

    def __init__(self, roads, bridges, places):
        self.bridge_of = {w: b for b, s in enumerate(bridges) for w in s.ways}
        used = {}
        for r in roads:
            ends = {r["nodes"][0], r["nodes"][-1]}
            for n in r["nodes"]:
                used[n] = used.get(n, 0) + (2 if n in ends else 1)
        index, self.xy, self.next, self.gate, self.arms = {}, [], [], [], []

        def node(n, xy):
            if n not in index:
                index[n] = len(self.xy)
                self.xy.append(xy)
                self.next.append([])
                self.gate.append(False)
                self.arms.append([])
            return index[n]

        for w, r in enumerate(roads):
            before, metres, number = node(r["nodes"][0], r["xy"][0]), 0.0, self.bridge_of.get(w, -1)
            for k in range(1, len(r["nodes"])):
                metres += math.dist(r["xy"][k - 1], r["xy"][k])
                last = k == len(r["nodes"]) - 1
                if used[r["nodes"][k]] < 2 and not last:
                    continue
                here = node(r["nodes"][k], r["xy"][k])
                if here != before:
                    seconds = metres / r["speed"] * 3.6
                    self.next[before].append((here, seconds, metres, number))
                    self.next[here].append((before, seconds, metres, number))
                    for a in (before, here):
                        self.arms[a].append((r["rank"], r["link"], r["name"]))
                before, metres = here, 0.0
            for i in (0, -1):
                self.gate[index[r["nodes"][i]]] |= r["out"][i]
        self._largest()
        self.junctions = self._junctions()
        self.junction_of = {n: j for j, nodes in enumerate(self.junctions) for n in nodes}
        self.names = [[] for _ in self.xy]
        if self.xy:
            at = np.array(self.xy)
            for name, x, y, rank in places:
                away = np.hypot(at[:, 0] - x, at[:, 1] - y)
                n = int(away.argmin())
                if away[n] <= 1500:
                    self.names[n].append((rank, name))
        self._shorten()

    def _keep(self, keep):
        """Only these nodes, in this order."""
        new = {n: i for i, n in enumerate(keep)}
        self.next = [[(new[j], *rest) for j, *rest in self.next[n] if j in new] for n in keep]
        for name in ("xy", "gate", "arms", "names"):
            if hasattr(self, name):
                setattr(self, name, [getattr(self, name)[n] for n in keep])
        if hasattr(self, "junctions"):
            self.junctions = [[new[n] for n in nodes if n in new] for nodes in self.junctions]
            self.junction_of = {n: j for j, nodes in enumerate(self.junctions) for n in nodes}

    def _largest(self):
        seen, best = [False] * len(self.xy), []
        for start in range(len(self.xy)):
            if seen[start]:
                continue
            seen[start], part = True, [start]
            for n in part:
                for j, *_ in self.next[n]:
                    if not seen[j]:
                        seen[j] = True
                        part.append(j)
            if len(part) > len(best):
                best = part
        self._keep(sorted(best))

    def _junctions(self):
        """[nodes] of each crossing of at least three arms of larger roads."""
        large = [n for n, arms in enumerate(self.arms) if sum(rank <= 1 for rank, *_ in arms) >= 3]
        owner = {n: n for n in large}

        def root(n):
            while owner[n] != n:
                n = owner[n]
            return n

        cells = {}
        for n in large:
            x, y = self.xy[n]
            c, r = int(x // ONE_JUNCTION), int(y // ONE_JUNCTION)
            for dc in (-1, 0, 1):
                for dr in (-1, 0, 1):
                    for m in cells.get((c + dc, r + dr), ()):
                        if math.dist(self.xy[n], self.xy[m]) <= ONE_JUNCTION:
                            owner[root(n)] = root(m)
            cells.setdefault((c, r), []).append(n)
        found = {}
        for n in large:
            found.setdefault(root(n), []).append(n)
        return list(found.values())

    def _shorten(self):
        """Dead ends are taken off, their settlements put where they join; nodes between two pieces of road are left out.
        No quickest way changes."""
        gone, carried = [False] * len(self.xy), [0.0] * len(self.xy)
        fixed = [g or n in self.junction_of for n, g in enumerate(self.gate)]
        todo = list(range(len(self.xy)))
        while todo:
            n = todo.pop()
            around = {j for j, *_ in self.next[n]}
            if gone[n] or fixed[n] or len(around) != 1:
                continue
            [j] = around
            metres = carried[n] + min(e[2] for e in self.next[n])
            if self.names[n] and (metres > OWN_WAY or any(number >= 0 for *_, number in self.next[n])):
                continue  # beyond a bridge, or far: that is what a loss cuts off
            if self.names[n]:
                self.names[j] += self.names[n]
                carried[j] = max(carried[j], metres)
            gone[n], self.next[n] = True, []
            self.next[j] = [e for e in self.next[j] if e[0] != n]
            todo.append(j)
        for n in range(len(self.xy)):
            if gone[n] or fixed[n] or self.names[n] or len(self.next[n]) != 2:
                continue
            (a, s1, m1, b1), (b, s2, m2, b2) = self.next[n]
            if a == b or b1 != b2:
                continue
            gone[n], self.next[n] = True, []
            self.next[a] = [e for e in self.next[a] if e[0] != n] + [(b, s1 + s2, m1 + m2, b1)]
            self.next[b] = [e for e in self.next[b] if e[0] != n] + [(a, s1 + s2, m1 + m2, b1)]
        self._keep([n for n in range(len(self.xy)) if not gone[n]])
        self.on_bridge = {}
        for n, around in enumerate(self.next):
            for *_, number in around:
                if number >= 0:
                    self.on_bridge.setdefault(number, set()).add(n)

    def points(self, radius):
        """Where people go from and to: the largest settlement of each cell of the area (radius in metres), else its largest
        crossing."""
        best = {}
        for n, (x, y) in enumerate(self.xy):
            if math.hypot(x, y) > radius:
                continue
            cell = int((x + radius) / (2 * radius + 1) * CELLS), int((y + radius) / (2 * radius + 1) * CELLS)
            rank = min((r for r, _ in self.names[n]), default=9)
            key = rank, -sum(3 - r for r, *_ in self.arms[n]), n
            best[cell] = min(best.get(cell, key), key)
        return [best[c][2] for c in sorted(best)]

    # ------------------------------------------------------------- quickest ways
    def tree(self, start):
        """(seconds, metres, bridge to the node before, nodes in the order of the ways: each before what lies behind it,
        with the end of what lies behind each)."""
        count = len(self.xy)
        seconds, metres = [math.inf] * count, [0.0] * count
        before, bridge = [-1] * count, [-1] * count
        seconds[start] = 0.0
        heap, done, behind = [(0.0, start)], [False] * count, [[] for _ in range(count)]
        while heap:
            s, n = heapq.heappop(heap)
            if done[n]:
                continue
            done[n] = True
            if before[n] >= 0:
                behind[before[n]].append(n)
            for j, ds, dm, number in self.next[n]:
                if s + ds < seconds[j]:
                    seconds[j], metres[j], before[j], bridge[j] = s + ds, metres[n] + dm, n, number
                    heapq.heappush(heap, (s + ds, j))
        order, first, last, todo = array("i"), array("i", [0]) * count, array("i", [0]) * count, [start]
        while todo:
            n = todo.pop()
            if n < 0:
                last[~n] = len(order)
                continue
            first[n] = len(order)
            order.append(n)
            todo.append(~n)
            todo += behind[n]
        return array("d", seconds), array("d", metres), array("i", bridge), order, first, last

    def without(self, seconds, metres, cut, number=-1, closed=(), only=None):
        """{node: (seconds, metres)} for the nodes of `cut` (those whose way is lost) without the bridge or the closed nodes;
        those that are missing are not reached. It ends as soon as all of `only` are found."""
        found, heap, wanted = {}, [], set(only or ())
        for n in cut:
            for j, ds, dm, b in self.next[n]:
                if j not in cut and j not in closed and (b != number or b < 0) and seconds[j] < math.inf:
                    heap.append((seconds[j] + ds, metres[j] + dm, n))
        heapq.heapify(heap)
        while heap:
            s, m, n = heapq.heappop(heap)
            if n in found:
                continue
            found[n] = s, m
            if wanted:
                wanted.discard(n)
                if not wanted:
                    break
            for j, ds, dm, b in self.next[n]:
                if j in cut and j not in found and (b != number or b < 0):
                    heapq.heappush(heap, (s + ds, m + dm, j))
        return found

    def between_ends(self, number):
        """(metres of the detour more than over the bridge, None when there is no other way) between its two ends."""
        own = self.on_bridge.get(number, set())
        ends = {n for n in own if any(b != number for *_, b in self.next[n])}
        if len(ends) < 2:
            return None
        at = {n: self.xy[n] for n in own}
        a, b = max(((p, q) for p in own for q in own), key=lambda pq: math.dist(at[pq[0]], at[pq[1]]))
        one = {n for n in ends if math.dist(at[n], at[a]) <= math.dist(at[n], at[b])}
        other = ends - one
        if not one or not other:
            return None
        best = {}
        for only in (False, True):  # around, then over the bridge
            seconds, metres, heap = dict.fromkeys(one, 0.0), dict.fromkeys(one, 0.0), [(0.0, n) for n in one]
            done = set()
            while heap:
                s, n = heapq.heappop(heap)
                if n in done:
                    continue
                done.add(n)
                if n in other:
                    best[only] = metres[n]
                    break
                for j, ds, dm, b in self.next[n]:
                    if (b == number) == only and s + ds < seconds.get(j, math.inf):
                        seconds[j], metres[j] = s + ds, metres[n] + dm
                        heapq.heappush(heap, (s + ds, j))
        return None if False not in best else max(0.0, best[False] - best.get(True, 0.0))


class Loss:
    """What the loss of one bridge or junction does."""

    def __init__(self):
        self.lost, self.seconds, self.metres = 0, 0.0, 0.0
        self.ways = set()  # (start, goal) that lead over it
        self.names, self.outside = [], False

    def score(self):
        """Minutes, of all the ways."""
        return self.seconds / 60 + (OUTSIDE if self.outside else LOST) * self.lost


def lose(net, points, starts):
    """({number of the bridge: Loss}, {number of the junction: Loss}, ways looked at)."""
    goals = set(points)
    gates = {n for n, g in enumerate(net.gate) if g}
    trees, used = [], {}  # used: (is a bridge, number) -> [(start, what lies behind it, as pieces of the order, goals in it)]
    for k, start in enumerate(starts):
        tree = net.tree(start)
        _, _, bridge, order, first, last = tree
        trees.append(tree)
        before = np.concatenate(([0], np.cumsum([n in goals for n in order])))
        tops = {}
        for n in order:  # what lies behind comes later
            if bridge[n] >= 0:
                tops.setdefault((True, bridge[n]), []).append(n)
            if n in net.junction_of:
                tops.setdefault((False, net.junction_of[n]), []).append(n)
        for key, nodes in tops.items():
            if not key[0] and start in net.junctions[key[1]]:
                continue
            pieces, end = [], 0
            for n in nodes:
                if first[n] >= end:
                    end = last[n]
                    pieces.append((first[n], end))
            hit = [order[i] for p, q in pieces if before[q] > before[p] for i in range(p, q) if order[i] in goals]
            if not key[0]:
                hit = [n for n in hit if n not in net.junctions[key[1]]]
            if hit or not k and key[0]:
                used.setdefault(key, []).append((k, pieces, hit))
        progress(35 + 20 * (k + 1) / len(starts), "trọng yếu: tìm đường đi trong khu vực")
    whole = max(1, len(starts) * (len(goals) - 1))
    count = {key: sum(len(hit) for *_, hit in jobs) for key, jobs in used.items()}
    junctions = sorted((key for key in used if not key[0] and count[key] / whole >= LEAST_SHARE), key=lambda key: -count[key])[:TRIED]
    keys, found = [key for key in used if key[0]] + junctions, ({}, {})
    for i, key in enumerate(keys):
        loss = found[0 if key[0] else 1][key[1]] = Loss()
        closed = set() if key[0] else set(net.junctions[key[1]])
        cut_off = False
        for k, pieces, hit in used[key]:
            seconds, metres, _, order, *_ = trees[k]
            cut = {n for p, q in pieces for n in order[p:q]} - closed
            now = net.without(seconds, metres, cut, key[1] if key[0] else -1, closed, hit if cut_off or k else None)
            loss.ways.update((k, n) for n in hit)
            for n in hit:
                if n in now:
                    loss.seconds += now[n][0] - seconds[n]
                    loss.metres += now[n][1] - metres[n]
                else:
                    loss.lost += 1
            if not cut_off and (not k and len(now) < len(cut) or any(n not in now for n in hit)):
                cut_off = True  # it is the same from everywhere
                off = cut - now.keys()
                rest = [n for n in range(len(net.xy)) if n not in off and n not in closed]
                loss.outside = bool(gates & off) and any(n in gates for n in rest)
                sides = [sorted({name for n in side for name in net.names[n]}) for side in (off, rest)]
                loss.names = [name for _, name in min(sides, key=len)]
        if i % 20 == 0:
            progress(55 + 25 * i / len(keys), "trọng yếu: thử bỏ từng cầu, nút giao")
    return *found, whole


# -------------------------------------------------------------------- result
def bridge_name(span, near=""):
    return span.name or (f"Cầu trên {sorted(span.roads)[0].split(';')[0]}" if span.roads else f"Cầu gần {near}" if near else "")


def junction_name(arms, near=""):
    names = {}
    for rank, _, name in arms:
        if name:
            names[name] = min(rank, names.get(name, 9))
    best = sorted(names, key=lambda n: (names[n], n))[:2]
    text = f"Nút {' – '.join(best)}" if best else "Nút giao" if near else ""
    return f"{text}, {near}" if near and len(best) < 2 else text


def apart(found):
    """The same ways are not told twice: a junction gives way to a worse place, a bridge never does."""
    kept = []
    for p, loss in sorted(found, key=lambda f: (-f[1].score(), f[0]["group"] == JUNCTION)):
        if p["group"] != JUNCTION or not any(
                len(loss.ways & other.ways) >= SAME_WAYS * min(len(loss.ways), len(other.ways) or 1e9) for _, other in kept):
            kept.append((p, loss))
    return [p for p, _ in kept]


def look(elements, centre, radius_km, bbox):
    """The places for the dialog, the worst first."""
    plane = bases.Plane(centre)
    roads, spans, places = read(elements, plane, bbox)
    if not roads:
        return [], 0
    net = Network(roads, spans, places)
    points = net.points(radius_km * 1000)
    if len(points) < 2:
        return [], len(points)
    log("OK", f"{len(roads)} đoạn đường, {len(spans)} cầu, mạng {len(net.xy)} nút, {len(points)} điểm đi đến")
    count = int(np.clip(WORK // max(1, len(net.xy)), 16, len(points))) if len(points) > 16 else len(points)
    starts = [points[i] for i in np.unique(np.linspace(0, len(points) - 1, count).round().astype(int))]
    bridges, junctions, whole = lose(net, points, starts)
    found = []

    def tell(group, kind, name, xy, loss, more, detour, osm):
        lon, lat = plane.lonlat(*xy)
        away = bases.distance_km(centre, (lon, lat))
        if away > radius_km:
            return
        ways = len(loss.ways)
        reached = max(1, ways - loss.lost)
        found.append(({
            "group": group, "kind": kind, "name": name, "lon": round(lon, 6), "lat": round(lat, 6), "distance": round(away, 2),
            "osm": osm, "outline": "", "detour": detour, "outside": loss.outside, "cut": loss.names[:200], "share": round(ways / whole, 4),
            "lost": round(loss.lost / whole, 4), "minutes": round(loss.seconds / 60 / reached, 1), "longer": round(loss.metres / reached),
            "info": more, "score": round(loss.score() / whole + 1e-3 * len(loss.names) * (not loss.outside), 5)}, loss))

    def nearest(xy):
        away, name = min(((math.dist(xy, (x, y)), name) for name, x, y, _ in places), default=(1e9, ""))
        return name if away <= 3000 else ""

    for number, loss in bridges.items():
        detour = net.between_ends(number)
        if detour is not None and detour < 1000 * LEAST_KM or detour is None and not (loss.names or loss.lost):
            continue
        span = spans[number]
        road = ", ".join(sorted({r.strip() for name in span.roads for r in name.split(";")})[:3])
        info = f"dài khoảng {span.length():.0f} m" + (f", trên {road}" if road and span.name else "")
        group = CUT if detour is None and not loss.outside else FAR if detour is None or detour >= 1000 * FAR_KM else NEAR
        tell(group, "Cầu", bridge_name(span, nearest(span.middle())), span.middle(), loss, info, None if detour is None else round(detour), span.tags["osm"])
    for number, loss in junctions.items():
        nodes = net.junctions[number]
        arms = [a for n in nodes for a in net.arms[n]]
        middle = np.mean([net.xy[n] for n in nodes], axis=0)
        near = nearest(middle)
        tell(JUNCTION, "Nút giao", junction_name(arms, near), middle, loss, "", None, "")
    found = apart(found)
    kept = [p for p in found if p["group"] != JUNCTION][:MOST_BRIDGES] + [p for p in found if p["group"] == JUNCTION][:MOST_JUNCTIONS]
    kept.sort(key=lambda p: -p["score"])
    for i, p in enumerate(kept, 1):
        p["rank"] = i
    return kept, len(points)


def main():
    parser = argparse.ArgumentParser(description="Critical bridges and junctions")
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
        progress(5, "trọng yếu: tải đường sá, cầu")
        bbox, streets = region_of(centre, args.radius), small_roads(args.radius)
        with ThreadPoolExecutor(1) as pool:
            ground = pool.submit(bases.draw_ground, centre, args.radius, args.output)
            elements = bases.download(query(bbox, streets))
            progress(30, "trọng yếu: dựng mạng đường")
            places, points = look(elements, centre, args.radius, bbox)
            progress(85, "trọng yếu: vẽ nền địa hình")
            background = ground.result()
        path = os.path.abspath(os.path.join(args.output, "critical.json"))
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"centre": centre, "radius": args.radius, "background": background, "places": places, "points": points,
                       "streets": streets}, f, ensure_ascii=False)
        log("OK", f"{len(places)} nơi")
        progress(100, "xong")
        result(output=os.path.abspath(args.output), critical=path)
    except Exception as e:
        log("ERROR", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
