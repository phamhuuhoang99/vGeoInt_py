"""Cầu, nút giao trọng yếu: made-up roads whose answer is known (no network), and the dialog with a stand-in for the script."""

import json
import math
import random

import pytest
from qgis.core import QgsProject

from vgeoint.ai.scripts import bases, critical

CENTRE = (106.0, 16.0)
PLANE = bases.Plane(CENTRE)
BBOX = critical.region_of(CENTRE, 10)
_ids = iter(range(1, 10**6))


def road(*points, **tags):
    """Along points in metres; the same point is the same node."""
    places = [PLANE.lonlat(*p) for p in points]
    return {"type": "way", "id": next(_ids), "tags": {"highway": "primary", **tags}, "nodes": [hash(p) for p in points],
            "geometry": [{"lon": lon, "lat": lat} for lon, lat in places]}


def town(name, x, y, place="town"):
    lon, lat = PLANE.lonlat(x, y)
    return {"type": "node", "id": next(_ids), "lon": lon, "lat": lat, "tags": {"place": place, "name": name}}


def look(*elements):
    return critical.look(list(elements), CENTRE, 10, BBOX)[0]


def bridge(x0, x1, y, name, **tags):
    return road((x0, y), (x1, y), bridge="yes", name=name, **tags)


def test_the_only_bridge_cuts_off():
    places = look(road((-8000, 0), (-100, 0)), bridge(-100, 100, 0, "Cầu Một"), road((100, 0), (3000, 0)), town("Tây", -8000, 0),
                  town("Tây Hai", -4000, 0), town("Đông", 3000, 0))
    [p] = places
    assert (p["group"], p["name"], p["cut"], p["outside"], p["detour"]) == (critical.CUT, "Cầu Một", ["Đông"], False, None)
    assert p["lost"] > 0 and p["rank"] == 1 and p["info"].startswith("dài khoảng 200 m")


def test_a_second_bridge_is_the_detour():
    places = look(road((-3000, 0), (-100, 0)), bridge(-100, 100, 0, "Cầu Nam"), road((100, 0), (3000, 0)),
                  road((-100, 0), (-100, 4000)), bridge(-100, 100, 4000, "Cầu Bắc"), road((100, 4000), (100, 0)),
                  town("Tây", -3000, 0), town("Đông", 3000, 0))
    south = next(p for p in places if p["name"] == "Cầu Nam")
    assert south["group"] == critical.FAR and south["detour"] == pytest.approx(8000, rel=0.01) and not south["cut"] and south["lost"] == 0
    assert 0 < south["minutes"] <= 8000 / critical.SPEEDS["primary"] * 0.06 + 0.1  # the mean, also of the ways that go north


def test_lanes_are_one_bridge_and_a_close_one_is_not_told():
    lanes = [road((-3000, 0), (-100, 0)), road((-100, 0), (-100, 25)), bridge(-100, 100, 0, "Cầu Đôi"), bridge(-100, 100, 25, "Cầu Đôi"),
             road((100, 0), (100, 25)), road((100, 0), (3000, 0)), town("Tây", -3000, 0), town("Đông", 3000, 0)]
    [p] = look(*lanes)
    assert p["group"] == critical.CUT and p["cut"] in (["Tây"], ["Đông"])  # both lanes go together
    near = [road((-3000, 0), (-100, 0)), bridge(-100, 100, 0, "Cầu A"), road((100, 0), (3000, 0)), road((-100, 0), (-100, 300)),
            bridge(-100, 100, 300, "Cầu B"), road((100, 300), (100, 0)), town("Tây", -3000, 0), town("Đông", 3000, 0)]
    assert not [p for p in look(*near) if p["kind"] == "Cầu"]


def test_beyond_the_edge_there_may_be_a_way_around():
    places = look(road((-3000, 0), (-100, 0)), bridge(-100, 100, 0, "Cầu Một"), road((100, 0), (3000, 0)), road((-3000, 0), (-40000, 0)),
                  road((3000, 0), (40000, 0)), town("Tây", -3000, 0), town("Đông", 3000, 0))
    p = next(p for p in places if p["kind"] == "Cầu")
    assert p["outside"] and p["group"] == critical.FAR


def test_junction_of_the_towns():
    ends = [(5000, 0), (-5000, 0), (0, 5000), (0, -5000)]
    places = look(*(road(end, (0, 0), ref=f"QL.{i}") for i, end in enumerate(ends, 1)), *(town(f"T{i}", *end) for i, end in enumerate(ends)))
    p = places[0]
    assert p["group"] == critical.JUNCTION and p["name"] == "Nút QL.1 – QL.2" and p["share"] == 0.6 and p["distance"] == 0  # 12 of 20
    assert len(places) == 1


def test_a_bridge_without_a_name():
    places = look(road((-3000, 0), (-100, 0)), road((-100, 0), (100, 0), bridge="yes"), road((100, 0), (3000, 0)),
                  town("Tây", -2000, 0), town("Đông", 3000, 0))
    assert "Cầu gần Tây" in [p["name"] for p in places]


def test_no_roads():
    assert look() == [] and look(road((0, 0), (100, 0))) == []


def plain_way(net, start, number=-1, closed=()):
    """Seconds to every node, the simple way."""
    seconds = [math.inf] * len(net.xy)
    seconds[start] = 0
    changed = True
    while changed:
        changed = False
        for n, around in enumerate(net.next):
            if n in closed:
                continue
            for j, ds, _, b in around:
                if j not in closed and (b != number or b < 0) and seconds[n] + ds < seconds[j] - 1e-9:
                    seconds[j], changed = seconds[n] + ds, True
    return seconds


@pytest.mark.parametrize("seed", range(4))
def test_against_the_simple_way(seed):
    """On a random grid of roads: each loss as when every way is looked for again."""
    dice, size, step = random.Random(seed), 6, 2500
    at = lambda c, r: ((c - 2.5) * step + 40 * dice_of[c, r], (r - 2.5) * step)  # noqa: E731
    dice_of = {(c, r): dice.random() for c in range(size) for r in range(size)}
    elements, k = [], 0
    for c in range(size):
        for r in range(size):
            for c2, r2 in ((c + 1, r), (c, r + 1)):
                if c2 < size and r2 < size and dice.random() < 0.75:
                    k += 1
                    tags = {"bridge": "yes", "name": f"Cầu {k}"} if dice.random() < 0.4 else {}
                    elements.append(road(at(c, r), at(c2, r2), highway=dice.choice(["primary", "tertiary", "residential"]), **tags))
    roads, spans, places = critical.read(elements, PLANE, BBOX)
    net = critical.Network(roads, spans, places)
    points = net.points(10000)
    bridges, junctions, whole = critical.lose(net, points, points)
    assert bridges and junctions and whole == len(points) * (len(points) - 1)
    usual = {s: plain_way(net, s) for s in points}
    for found, is_bridge in ((bridges, True), (junctions, False)):
        for key, loss in found.items():
            closed = () if is_bridge else set(net.junctions[key])
            more, lost = 0.0, 0
            for s in points:
                if s in closed:
                    continue
                now = plain_way(net, s, key if is_bridge else -1, closed)
                for g in points:
                    if g in closed:
                        continue
                    if now[g] == math.inf:
                        lost += 1
                    else:
                        more += now[g] - usual[s][g]
            assert (loss.lost, loss.seconds) == (lost, pytest.approx(more, abs=1e-3))


# --------------------------------------------------------------------- dialog
def place(rank, group, name, **more):
    lon, lat = PLANE.lonlat(400 * rank, 0)
    return {"group": group, "kind": "Nút giao" if group == critical.JUNCTION else "Cầu", "name": name, "lon": lon, "lat": lat,
            "distance": 0.4 * rank, "osm": "way/1", "outline": "", "detour": None, "outside": False, "cut": [], "share": 0.1, "lost": 0,
            "minutes": 3.2, "longer": 900, "info": "dài khoảng 300 m, trên QL.1", "score": 1, "rank": rank, **more}


PLACES = [place(1, critical.CUT, "Cầu Một", cut=["A", "B", "C", "D"], lost=0.1), place(2, critical.FAR, "Cầu Hai", detour=12000),
          place(3, critical.JUNCTION, "Nút QL.1 – QL.9", info=""), place(4, critical.NEAR, "", detour=1500),
          place(5, critical.FAR, "Cầu Năm", outside=True)]


@pytest.fixture
def dialog(window, monkeypatch):
    from vgeoint.app.dialogs.critical import CriticalDialog
    from vgeoint.common.utils import settings

    settings().remove("Critical")
    runs = []
    monkeypatch.setattr(CriticalDialog, "_start", lambda self, args, text: runs.append((self.SCRIPT, *args)))
    d = CriticalDialog(window, window.map_canvas, window.layer_tree_view)
    d.runs = runs
    d.show()
    yield d
    d.close()
    QgsProject.instance().clear()
    settings().remove("Critical")


def answer(d, tmp_path, places=PLACES, streets=True):
    path = tmp_path / "critical.json"
    path.write_text(json.dumps({"centre": CENTRE, "radius": 10, "background": "", "places": places, "points": 40, "streets": streets}),
                    encoding="utf-8")
    d.load(str(path))


def test_a_click_ranks(dialog, tmp_path):
    dialog._map_clicked(*CENTRE)
    assert dialog.runs[0][:4] == ("critical.py", "--centre=106.0000000,16.0000000", "--radius", "10")
    answer(dialog, tmp_path)
    text = dialog.message.text()
    assert "<b>Cầu Một</b> (cắt rời A, B, C và 1 nơi khác); <b>Cầu Hai</b> (đi vòng thêm 12,0 km)" in text and "1 cầu nếu mất" in text
    rows = [[dialog.table.item(r, c).text() for c in range(6)] for r in range(dialog.table.rowCount())]
    assert rows[0][3:] == ["10% đường đi", "", "400 m"] and rows[1][4] == "3,2 phút"
    assert rows[2][2] == "đi thêm trung bình 900 m" and rows[3][1] == "Cầu (chưa có tên)" and "vòng ra ngoài" in rows[4][2]
    assert "Bị cắt rời: A, B, C, D" in dialog.table.item(0, 0).toolTip()
    dialog.checks[critical.JUNCTION].setChecked(False)
    assert [p["rank"] for p in dialog.shown()] == [1, 2, 4, 5]
    dialog.table.itemClicked.emit(dialog.table.item(2, 1))
    answer(dialog, tmp_path, [], False)
    assert "Không có cầu hay nút giao" in dialog.message.text() and not dialog.report_btn.isEnabled()


def test_report_and_files(dialog, tmp_path):
    from qgis.core import QgsVectorLayer

    from vgeoint.app import report_sections

    dialog._map_clicked(*CENTRE)
    answer(dialog, tmp_path)
    [part] = report_sections.on_map()
    [t] = part.tables
    assert sum(t["widths"]) == 100 and all(len(t["headers"]) == len(t["widths"]) == len(t["aligns"]) == len(r) for r in t["rows"])
    assert not report_sections.draw(part, []).images[0][1].isNull()
    dialog.report_btn.click()
    assert dialog.report_dialog.template_combo.currentData() == "critical"
    dialog.report_dialog.close()
    assert dialog.save(str(tmp_path / "a.gpkg")) and QgsVectorLayer(str(tmp_path / "a.gpkg"), "x", "ogr").featureCount() == 5
