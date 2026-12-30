"""Đánh giá độ chính xác: detected objects against what is really there. Not in the C++ app.

What is really there comes from a person: marks on every detected object and points where one was missed, or a layer of
labels that is matched with the detected objects here.
"""

import math
from dataclasses import dataclass

from qgis.core import (
    QgsCoordinateTransform,
    QgsCsException,
    QgsDistanceArea,
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsSpatialIndex,
    QgsUnitTypes,
)

from vgeoint.app import intel_report as rep

RESULT_FIELD = "ket_qua"  # of a saved result, which can be the labels for another run
RIGHT, WRONG, MISSED, OPEN = "đúng", "báo nhầm", "bỏ sót", "chưa soát"
Z95 = 1.959964


@dataclass
class Item:
    """A detected object, or one that is really there and was missed."""
    state: str
    type: str
    geometry: QgsGeometry  # in the CRS of the detected objects
    confidence: float | None = None
    position: str = ""
    fid: int | None = None  # None: missed
    note: str = ""


@dataclass
class Score:
    right: int = 0
    wrong: int = 0
    missed: int = 0

    @property
    def found(self) -> int:
        return self.right + self.wrong

    @property
    def real(self) -> int:
        return self.right + self.missed

    @property
    def precision(self) -> float | None:
        return self.right / self.found if self.found else None

    @property
    def recall(self) -> float | None:
        return self.right / self.real if self.real else None

    @property
    def f1(self) -> float | None:
        whole = 2 * self.right + self.wrong + self.missed
        return 2 * self.right / whole if whole else None


def interval(part: int, whole: int) -> tuple[float, float] | None:
    """Wilson's 95 % interval of a share: how far a few objects can be from the truth."""
    if not whole:
        return None
    share, z2 = part / whole, Z95 * Z95
    middle = (share + z2 / (2 * whole)) / (1 + z2 / whole)
    half = Z95 * math.sqrt(share * (1 - share) / whole + z2 / (4 * whole * whole)) / (1 + z2 / whole)
    return max(0.0, middle - half), min(1.0, middle + half)


def score(items: list[Item], threshold: float | None = None) -> Score:
    """With a threshold: as if only the objects of at least this confidence had been detected."""
    s = Score()
    for item in items:
        kept = threshold is None or item.fid is None or (item.confidence is not None and item.confidence >= threshold)
        if item.state == MISSED or (item.state == RIGHT and not kept):
            s.missed += 1
        elif item.state == RIGHT:
            s.right += 1
        elif item.state == WRONG and kept:
            s.wrong += 1
    return s


def by_type(items: list[Item]) -> list[tuple[str, Score]]:
    names = sorted({i.type for i in items if i.state != OPEN})
    return [(name, score([i for i in items if i.type == name])) for name in names]


def by_threshold(items: list[Item]) -> list[tuple[float, Score]]:
    """In steps of 0.05, from the lowest confidence that was kept by the detection."""
    values = [i.confidence for i in items if i.fid is not None and i.confidence is not None]
    if len(values) < 2 or len(values) < sum(i.fid is not None for i in items) or not 0 <= min(values) <= max(values) <= 1:
        return []
    first, last = math.floor(min(values) * 20 + 1e-9), math.floor(max(values) * 20 + 1e-9)
    return [(k / 20, score(items, k / 20)) for k in range(first, last + 1)]


# ------------------------------------------------------------------- matching
class Measure:
    """Distances in metres; in units of the layer (pixels) where it has no real position."""

    def __init__(self, layer):
        self.metres = layer.crs().isValid() and not layer.customProperty(rep.PIXEL_PROPERTY)
        self.unit = "m" if self.metres else "điểm ảnh"
        self._area = QgsDistanceArea()
        if self.metres:
            self._area.setSourceCrs(layer.crs(), QgsProject.instance().transformContext())
            self._area.setEllipsoid("EPSG:7030")  # WGS 84

    def between(self, a: QgsPointXY, b: QgsPointXY) -> float:
        if not self.metres:
            return a.distance(b)
        return self._area.convertLengthMeasurement(self._area.measureLine(a, b), QgsUnitTypes.DistanceUnit.DistanceMeters)

    def units(self, point: QgsPointXY, length: float) -> float:
        """`length` in units of the layer near the point, rather too long than too short."""
        if not self.metres:
            return length
        step = 1e-3
        sizes = [self.between(point, QgsPointXY(point.x() + dx, point.y() + dy)) / step for dx, dy in ((step, 0), (0, step))]
        return length / max(1e-9, min(sizes)) * 1.05


def overlap(a: QgsGeometry, b: QgsGeometry) -> float:
    """The part that two areas share, of the area that they cover together (IoU)."""
    common = a.intersection(b).area()
    whole = a.area() + b.area() - common
    return common / whole if common > 0 and whole > 0 else 0.0


def is_area(geometry: QgsGeometry) -> bool:
    return geometry.type() == rep.Qgis.GeometryType.Polygon


def match(found: list[Item], labels: list[Item], measure: Measure, least: float, distance: float) -> dict[int, int]:
    """{index of a detected object: index of its label}. The surest object chooses first, and a label is used once, so a
    second detection of the same object is a wrong one. Two areas: an overlap of at least `least` (0 to 1). When one of them
    is a point: it is in the area, or the centres are not farther apart than `distance`."""
    index = QgsSpatialIndex()
    for j, label in enumerate(labels):
        f = QgsFeature(j)
        f.setGeometry(label.geometry)
        index.addFeature(f)
    pairs, used = {}, set()
    for i in sorted(range(len(found)), key=lambda k: -(found[k].confidence or 0)):
        shape = found[i].geometry
        middle = shape.centroid().asPoint()
        box = shape.boundingBox()
        box.grow(measure.units(middle, distance))
        best, best_value = None, None
        for j in index.intersects(box):
            other = labels[j].geometry
            if j in used:
                continue
            if is_area(shape) and is_area(other):
                value = overlap(shape, other)
                near = value >= least and value > 0
            else:
                away = measure.between(middle, other.centroid().asPoint())
                near = away <= distance or (is_area(shape) or is_area(other)) and shape.intersects(other)
                value = -away
            same = same_type(found[i], labels[j])
            if near and (best is None or (same, value) > best_value):
                best, best_value = j, (same, value)
        if best is not None:
            pairs[i] = best
            used.add(best)
    return pairs


def same_type(found: Item, label: Item) -> bool:
    return rep.DEFAULT_TYPE in (found.type, label.type) or found.type == label.type


def compare(found: list[Item], labels: list[Item], pairs: dict[int, int]) -> list[Item]:
    """The detected objects marked right or wrong, and after them the missed ones."""
    result = []
    for i, item in enumerate(found):
        j = pairs.get(i)
        if j is None:
            state, note, kind = WRONG, "", item.type
        else:
            right = same_type(item, labels[j])
            state, note = (RIGHT, "") if right else (WRONG, f"nhầm loại, thật ra là {labels[j].type}")
            kind = labels[j].type if right and item.type == rep.DEFAULT_TYPE else item.type
        result.append(Item(state, kind, item.geometry, item.confidence, item.position, item.fid, note))
    met = {j: i for i, j in pairs.items()}
    only = {i.type for i in found}
    for j, label in enumerate(labels):
        i = met.get(j)
        if i is not None and same_type(found[i], label):
            continue
        kind = only.copy().pop() if label.type == rep.DEFAULT_TYPE and len(only) == 1 else label.type
        note = "" if i is None else f"máy nhận là {found[i].type}"
        result.append(Item(MISSED, kind, label.geometry, None, label.position, None, note))
    return result


# --------------------------------------------------------------------- layers
def read_found(layer) -> list[Item]:
    return [Item(OPEN, t.type, t.geometry, t.confidence, ", ".join(t.position), t.key[1]) for t in rep.read_targets(layer)]


def read_labels(layer, to) -> list[Item]:
    """In the CRS of `to`, the layer of the detected objects. Of a saved result of this tool: the right and missed ones."""
    states = {}
    if RESULT_FIELD in layer.fields().names():
        states = {f.id(): f[RESULT_FIELD] for f in layer.getFeatures()}
    move = None
    if layer.crs().isValid() and to.crs().isValid() and layer.crs() != to.crs():
        move = QgsCoordinateTransform(layer.crs(), to.crs(), QgsProject.instance())
    labels = []
    for t in rep.read_targets(layer):
        if states and states[t.key[1]] not in (RIGHT, MISSED):
            continue
        geometry = QgsGeometry(t.geometry)
        if move is not None:
            try:
                geometry.transform(move)
            except QgsCsException:
                continue
        labels.append(Item(MISSED, t.type, geometry, None, ", ".join(t.position)))
    return labels
