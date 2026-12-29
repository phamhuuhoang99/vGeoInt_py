"""Vùng cảnh báo: which objects are in, enter or leave the zones drawn by the user. No widgets here (dialog:
vgeoint.app.dialogs.alert_zones). Not in the C++ app.

Two kinds of results are read:
- Giám sát biển (ships.gpkg): ships of each pass, not recognised from one pass to the next. A pass is compared with the
  previous one of the same sensor, by position.
- the trajectory tools (points with a number per object and a time): each object is followed.
An image that could not be used, or a zone outside the images, is said so: no object is not the same as not looked at.
"""

import csv
import json
import math
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from osgeo import ogr, osr
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QDate, QDateTime, Qt, QTime

from vgeoint.app.intel_report import DEFAULT_TYPE, PIXEL_PROPERTY, TYPE_FIELDS, TYPE_NAMES

SAME_PLACE = 500  # metres, as in Giám sát biển: the same ship in two passes
STILL = 40  # metres: a ship at anchor beside the edge of a zone does not enter and leave it
PRESENT, ENTER, APPEAR, CROSS, STAY, LEAVE, LOST = (
    "Có trong vùng", "Đi vào vùng", "Mới xuất hiện trong vùng", "Đi ngang qua vùng", "Vẫn ở trong vùng",
    "Rời khỏi vùng", "Không còn thấy trong vùng")
MISSED = "Không thấy ở lượt này"  # between two sightings in the zone
ALERTS = (PRESENT, ENTER, APPEAR, CROSS)
ARRIVALS, DEPARTURES = (ENTER, APPEAR), (LEAVE, LOST)
HEADERS = ["Thời gian", "Ảnh", "Vùng", "Trong vùng", "Vào vùng", "Rời vùng", "Ghi chú"]
TIME_FIELDS = ("time", "thoi_gian", "time_mark")


class SourceError(Exception):
    """Message for the user."""


@dataclass
class Zone:
    name: str
    geometry: QgsGeometry  # WGS 84


@dataclass
class Pass:
    when: datetime
    text: str
    sensor: str = ""
    reason: str = ""  # why it could not be used
    visible: int = 100  # % of the monitored region
    picture: str = ""


@dataclass
class Sighting:
    index: int  # of the pass
    lon: float
    lat: float
    type: str
    track: str | None = None
    length: float | None = None


@dataclass
class Source:
    name: str
    tracked: bool
    passes: list[Pass]
    sightings: list[Sighting]
    region: QgsGeometry | None = None  # what the images cover, when known
    warning: str = ""


@dataclass
class Event:
    zone: str
    index: int  # of the pass
    kind: str
    sighting: Sighting  # leaving: the last one in the zone
    lon: float = 0.0
    lat: float = 0.0


@dataclass
class Result:
    source: Source
    zones: list[Zone]
    events: list[Event] = field(default_factory=list)  # STAY included: every object seen in a zone has one per pass
    rows: list[tuple[int, list[str]]] = field(default_factory=list)  # (index of the pass, cells under HEADERS)

    def notable(self) -> list[Event]:
        return [e for e in self.events if e.kind not in (STAY, MISSED)]

    def alerts(self) -> list[Event]:
        return [e for e in self.events if e.kind in ALERTS]


# -------------------------------------------------------------------- reading
def _parse(text: str) -> tuple[datetime, str] | None:
    """Times written by the tools: (value, as printed)."""
    text = str(text or "").strip().removeprefix("Ngay_")
    for pattern, printed in (("%H:%M:%S.%f %d/%m/%Y", "%d/%m/%Y %H:%M:%S"), ("%H:%M:%S %d/%m/%Y", "%d/%m/%Y %H:%M:%S"),
                             ("%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M"), ("%d-%m-%Y", "%d/%m/%Y"), ("%Y-%m-%d", "%d/%m/%Y"),
                             ("%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M:%S")):
        try:
            when = datetime.strptime(text, pattern)
        except ValueError:
            continue
        return when, when.strftime(printed)
    day = re.fullmatch(r"(\d\d?)-(\d\d?)", text)  # Theo dõi tàu thuyền on files without a year
    if day:
        try:
            return datetime(2000, int(day[2]), int(day[1])), f"{int(day[1]):02d}/{int(day[2]):02d}"
        except ValueError:
            pass
    return None


def _value(feature, name):
    value = feature[name] if name else None
    if isinstance(value, (QDate, QTime, QDateTime)):  # GeoJSON: OGR recognises them
        return value.toString(Qt.DateFormat.ISODate)
    return None if value is None or (hasattr(value, "isNull") and value.isNull()) else value


def _number(value) -> float | None:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def layer_kind(layer) -> str:
    """"sea", "track" or "" (cannot be used)."""
    if not isinstance(layer, QgsVectorLayer) or not layer.isValid() or layer.customProperty(PIXEL_PROPERTY):
        return ""
    names = set(layer.fields().names())
    if "canh_bao" in names:  # our own result
        return ""
    if {"luot", "ngay", "cam_bien", "co_dinh"} <= names:
        return "sea"
    if layer.geometryType().value == 1:  # the lines hold no time per position
        return ""
    timed = names.intersection(TIME_FIELDS)
    if ("track_id" in names and timed) or {"track", "date"} <= names or {"ship_id", "date_mark"} <= names:
        return "track"
    return ""


def _positions(layer):
    """(feature, lon, lat) of the centres."""
    if not layer.crs().isValid():
        raise SourceError("Lớp kết quả không có hệ tọa độ.")
    transform = QgsCoordinateTransform(layer.crs(), QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance())
    for feature in layer.getFeatures():
        geometry = feature.geometry()
        if geometry.isNull() or geometry.isEmpty():
            continue
        try:
            p = transform.transform(geometry.centroid().asPoint())
        except QgsCsException:
            continue
        if abs(p.x()) > 180 or abs(p.y()) > 90:  # GeoJSON of images without georeferencing: pixels
            raise SourceError("Kết quả tính theo pixel, không có tọa độ địa lý. Cần ảnh GeoTIFF có tọa độ.")
        yield feature, p.x(), p.y()


def saved_results(folder: str) -> list[tuple[str, str]]:
    """(name, summary.json) of the runs of Giám sát biển kept in `folder`, the newest first."""
    found = []
    for path in Path(folder).glob("*/summary.json"):
        try:
            summary = json.loads(path.read_text(encoding="utf-8"))
            if "ships" not in summary:
                continue
            days = [_parse(p["time"])[0] for p in summary["passes"] if not p["reason"]]
            west, south, east, north = (float(v) for v in summary["region"].split(","))
            changed = path.stat().st_mtime
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not days:
            continue  # nothing was seen: nothing to examine
        name = summary.get("area") or ""
        if not name and not re.fullmatch(r"\d{8}_\d{6}", path.parent.name):
            name = path.parent.name.replace("_", " ")
        if not name:
            name = f"Khu vực {(south + north) / 2:.2f}°B {(west + east) / 2:.2f}°Đ".replace(".", ",")
        found.append((changed, f"{name}: {min(days):%d/%m} – {max(days):%d/%m/%Y}", str(path)))
    return [(name, path) for _, name, path in sorted(found, reverse=True)]


def area_of(source: Source) -> QgsRectangle:
    """Where a zone makes sense: the monitored region, or the surroundings of the tracks."""
    if source.region is not None:
        return source.region.boundingBox()
    box = QgsRectangle()
    box.setNull()
    for s in source.sightings:
        box.combineExtentWith(s.lon, s.lat)
    box.grow(max(box.width(), box.height(), 0.0005))
    return box


def open_source(path: str) -> Source:
    """`path`: a result file, or the source of a layer of the project (its filter is ignored)."""
    path = path.split("|subset=")[0]
    file = Path(path.split("|")[0])
    if file.name == "summary.json":
        file = file.parent / "ships.gpkg"
        path = str(file)
    if not file.is_file():
        raise SourceError(f"Không thấy file kết quả: {file}")
    if file.suffix.lower() != ".gpkg":
        return _read(path, file)
    # A copy: SQLite sometimes fails ("unable to open database file") when the file is open on the map as well, and
    # no ship may be left out without a word
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        copy = shutil.copy(file, folder)
        return _read(copy + path[len(str(file)):], file)


def _read(path: str, file: Path) -> Source:
    layer = QgsVectorLayer(path, file.stem, "ogr")
    kind = layer_kind(layer)
    if not kind:
        raise SourceError("File này không phải kết quả Giám sát biển hoặc điểm quỹ đạo có mã đối tượng và thời gian.")
    return _read_sea(layer, file) if kind == "sea" else _read_tracks(layer, file)


def _read_sea(layer, file: Path) -> Source:
    passes, places, region, warning = [], {}, None, ""
    try:
        summary = json.loads((file.parent / "summary.json").read_text(encoding="utf-8"))
        for p in summary["passes"]:
            places[p["index"]] = len(passes)
            picture = file.parent / Path(p["picture"]).name if p["picture"] else None
            passes.append(Pass(_parse(p["time"])[0], p["time"], p["sensor"], p["reason"], p["visible"],
                               str(picture) if picture and picture.is_file() else ""))
        region = QgsGeometry.fromRect(QgsRectangle(*(float(v) for v in summary["region"].split(","))))
    except (OSError, ValueError, KeyError, TypeError):
        passes, places, region = [], {}, None
        warning = "Không đọc được summary.json cạnh file kết quả, nên không biết lượt nào bị mây che."
    sightings = []
    found = list(_positions(layer))
    if not passes:
        for number in sorted({f["luot"] for f, _, _ in found}):
            f = next(f for f, _, _ in found if f["luot"] == number)
            places[number] = len(passes)
            passes.append(Pass(_parse(f["ngay"])[0], f["ngay"], f["cam_bien"]))
    for f, lon, lat in found:
        if f["co_dinh"] == 0 and f["luot"] in places:  # not the structures, rafts and doubtful objects
            sightings.append(Sighting(places[f["luot"]], lon, lat, "Tàu thuyền", None, _number(_value(f, "length_m"))))
    return Source(f"Giám sát biển {file.parent.name}", False, passes, sightings, region, warning)


def _read_tracks(layer, file: Path) -> Source:
    names = layer.fields().names()
    type_field = next((n for n in TYPE_FIELDS if n in names), None)
    satellite = "track" in names and "date" in names
    ships = "date_mark" in names
    track_field = "track" if satellite else "ship_id" if ships else "track_id"
    time_field = next((n for n in TIME_FIELDS if n in names), None)
    default = "Tàu thuyền" if satellite or ships else DEFAULT_TYPE
    sensor = "Ảnh vệ tinh" if satellite or ships else "Ảnh chụp liên tiếp"
    read, times = [], {}
    for f, lon, lat in _positions(layer):
        if satellite:
            # Several scenes of one day cover different ground: they are one pass. The times are UTC
            parsed = _parse(_value(f, "date"))
            hour = re.match(r"(\d\d):(\d\d)", str(_value(f, "time_utc") or ""))
            if parsed and hour:
                local = parsed[0] + timedelta(hours=int(hour[1]) + 7, minutes=int(hour[2]))
                key = local.date()
                parsed = local, local.strftime("%d/%m/%Y %H:%M")
            elif parsed:
                key = parsed[0].date()
        else:
            parsed = _parse(_value(f, "date_mark" if ships else time_field))
            key = parsed and parsed[0]
        if parsed is None:
            continue
        times[key] = min(times.get(key, parsed), parsed)
        track = _value(f, track_field)
        if (track_field == "track_id" and not track) or (ships and str(track).startswith("Pt_")):
            track = None  # not linked to a track
        kind = str(_value(f, type_field) or "") if type_field else ""
        kind = TYPE_NAMES.get(kind.lower(), kind) or default
        read.append((key, lon, lat, kind, None if track is None else str(track), _number(_value(f, "length_m"))
                     if "length_m" in names else None))
    if not read:
        raise SourceError("Kết quả không có đối tượng nào kèm thời gian.")
    order = {key: i for i, key in enumerate(sorted(times))}
    passes = [Pass(*times[key], sensor) for key in sorted(times)]
    folder = file.parent.parent if file.parent.name.lower() == "shapefile" else file.parent
    return Source(f"Quỹ đạo {folder.name}", True, passes,
                  [Sighting(order[key], *rest) for key, *rest in read])


# ------------------------------------------------------------------- analysis
def _pairs(before: list[Sighting], after: list[Sighting]) -> dict[int, tuple[int, float]]:
    """{index in `after`: (index in `before`, metres)}: the nearest ones within SAME_PLACE, each used once."""
    candidates = []
    for i, a in enumerate(before):
        for j, b in enumerate(after):
            d = distance(a, b)
            if d <= SAME_PLACE:
                candidates.append((d, i, j))
    pairs, used = {}, set()
    for d, i, j in sorted(candidates):
        if i not in used and j not in pairs:
            used.add(i)
            pairs[j] = (i, d)
    return pairs


def distance(a: Sighting, b: Sighting) -> float:
    """Metres; good for the few hundred metres it is used for."""
    return math.hypot((a.lon - b.lon) * 111320 * math.cos(math.radians((a.lat + b.lat) / 2)), (a.lat - b.lat) * 110574)


def _event(zone, index, kind, sighting, place=None) -> Event:
    lon, lat = place or (sighting.lon, sighting.lat)
    return Event(zone, index, kind, sighting, lon, lat)


def _compare_passes(source: Source, zone: Zone) -> list[Event]:
    events, last = [], {}
    by_pass = {}
    for s in source.sightings:
        by_pass.setdefault(s.index, []).append(s)
    for index, p in enumerate(source.passes):
        if p.reason:
            continue
        now = by_pass.get(index, [])
        inside = [zone.geometry.contains(QgsPointXY(s.lon, s.lat)) for s in now]
        if p.sensor not in last:
            events += [_event(zone.name, index, PRESENT, s) for s, there in zip(now, inside) if there]
        else:
            before, was_inside = last[p.sensor]
            pairs = _pairs(before, now)
            for j, (i, metres) in pairs.items():
                if metres <= STILL:
                    inside[j] = was_inside[i]
            for j, s in enumerate(now):
                if inside[j]:
                    kind = APPEAR if j not in pairs else STAY if was_inside[pairs[j][0]] else ENTER
                    events.append(_event(zone.name, index, kind, s))
            followed = {i: j for j, (i, _) in pairs.items()}
            for i, s in enumerate(before):
                if was_inside[i] and i not in followed:
                    events.append(_event(zone.name, index, LOST, s))
                elif was_inside[i] and not inside[followed[i]]:
                    events.append(_event(zone.name, index, LEAVE, s))
        last[p.sensor] = now, inside
    return events


def _follow_tracks(source: Source, zone: Zone) -> list[Event]:
    events, tracks = [], {}
    for n, s in enumerate(source.sightings):
        tracks.setdefault(s.track if s.track is not None else ("alone", n), []).append(s)
    for sightings in tracks.values():
        sightings.sort(key=lambda s: s.index)
        before, was_inside = None, False
        for s in sightings:
            there = zone.geometry.contains(QgsPointXY(s.lon, s.lat))
            if was_inside:
                events += [_event(zone.name, i, MISSED, before) for i in range(before.index + 1, s.index)]
            if there:
                kind = (PRESENT if s.index == 0 else APPEAR) if before is None else STAY if was_inside else ENTER
                events.append(_event(zone.name, s.index, kind, s))
            elif was_inside:
                events.append(_event(zone.name, s.index, LEAVE, before))
            elif before is not None:
                way = QgsGeometry.fromPolylineXY([QgsPointXY(before.lon, before.lat), QgsPointXY(s.lon, s.lat)])
                part = zone.geometry.intersection(way)
                if not part.isEmpty() and part.length() > 0:
                    middle = part.interpolate(part.length() / 2).asPoint()
                    events.append(_event(zone.name, s.index, CROSS, s, (middle.x(), middle.y())))
            before, was_inside = s, there
        # Seen for the last time in the zone, though there are later images (only for an object that was followed)
        if was_inside and before.track is not None and before.index < len(source.passes) - 1:
            events.append(_event(zone.name, before.index + 1, LOST, before))
    return events


def covered_share(source: Source, zone: Zone) -> float:
    """Share of the zone inside the monitored region; 1 when the region is not known."""
    if source.region is None or zone.geometry.area() <= 0:
        return 1.0
    return source.region.intersection(zone.geometry).area() / zone.geometry.area()


def evaluate(source: Source, zones: list[Zone]) -> Result:
    result = Result(source, zones)
    for zone in zones:
        find = _follow_tracks if source.tracked else _compare_passes
        result.events += find(source, zone)
    order = {zone.name: i for i, zone in enumerate(zones)}
    result.events.sort(key=lambda e: (e.index, order[e.zone]))
    kinds_of = {}
    for e in result.events:
        kinds_of.setdefault((e.index, e.zone), []).append(e.kind)
    shares = {zone.name: covered_share(source, zone) for zone in zones}
    previous, last = {}, {}  # of the same sensor
    for i, p in enumerate(source.passes):
        if not p.reason:
            previous[i] = last.get(p.sensor)
            last[p.sensor] = i
    for index, p in enumerate(source.passes):
        for zone in zones:
            kinds, share = kinds_of.get((index, zone.name), []), shares[zone.name]
            notes = []
            if share < 0.005:
                notes.append("Vùng nằm ngoài khu vực giám sát")
            elif p.reason:
                notes.append("Không dùng được: " + p.reason)
            else:
                if share < 0.995:
                    notes.append(f"Chỉ {share * 100:.0f}% vùng nằm trong khu vực giám sát")
                if p.visible < 90:
                    notes.append(f"Chỉ quan sát được {p.visible}% khu vực")
                before = previous.get(index)
                if before is not None and source.passes[before].visible < 90:
                    notes.append(f"Lượt trước chỉ quan sát được {source.passes[before].visible}%, có thể đã có từ trước")
                if CROSS in kinds:
                    notes.append(f"{kinds.count(CROSS)} đi ngang qua")
                if MISSED in kinds:
                    notes.append(f"{kinds.count(MISSED)} không thấy ở lượt này, sau đó thấy lại")
            if p.reason or share < 0.005:
                counts = ["–"] * 3
            else:
                inside = sum(k in (PRESENT, ENTER, APPEAR, STAY) for k in kinds)
                changes = ["–"] * 2 if previous[index] is None else [
                    str(sum(k in group for k in kinds)) for group in (ARRIVALS, DEPARTURES)]
                counts = [str(inside), *changes]
            result.rows.append((index, [p.text, p.sensor, zone.name, *counts, "; ".join(notes)]))
    return result


def object_name(sighting: Sighting) -> str:
    text = sighting.type[:1].upper() + sighting.type[1:]
    if sighting.track is not None:
        number = re.search(r"\d+$", sighting.track)
        text += f" số {int(number[0]) if number else sighting.track}"
    return text


# --------------------------------------------------------------------- output
def write_result(result: Result, folder: Path):
    """vung.gpkg, doi_tuong.gpkg and su_kien.csv. Two files: with both layers in one, filtering one of them while the
    other is open makes SQLite fail now and then ("unable to open database file")."""
    folder.mkdir(parents=True, exist_ok=True)
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    def create(name, kind, fields):
        ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(folder / f"{name}.gpkg"))
        layer = ds.CreateLayer(name, srs, kind)
        for field_name, field_type in fields:
            layer.CreateField(ogr.FieldDefn(field_name, field_type))
        return ds, layer

    def add(layer, geometry, values):
        f = ogr.Feature(layer.GetLayerDefn())
        for key, value in values.items():
            if value is not None:
                f.SetField(key, value)
        f.SetGeometry(geometry)
        layer.CreateFeature(f)

    ds, zones = create("vung", ogr.wkbUnknown, (("ten", ogr.OFTString), ("so_canh_bao", ogr.OFTInteger)))
    for zone in result.zones:
        add(zones, ogr.CreateGeometryFromWkt(zone.geometry.asWkt(8)),
            {"ten": zone.name, "so_canh_bao": sum(e.zone == zone.name for e in result.alerts())})
    zones = ds = None  # written
    ds, objects = create("doi_tuong", ogr.wkbPoint, (
        ("luot", ogr.OFTInteger), ("thoi_gian", ogr.OFTString), ("vung", ogr.OFTString), ("su_kien", ogr.OFTString),
        ("loai", ogr.OFTString), ("track_id", ogr.OFTInteger), ("length_m", ogr.OFTReal), ("canh_bao", ogr.OFTString)))
    numbers = {}  # the tracks are not always numbers, and one is 0
    objects.StartTransaction()
    together = {}  # an object in two zones that overlap is one object
    for e in result.events:
        if e.kind not in (*DEPARTURES, MISSED):
            together.setdefault((e.index, id(e.sighting)), []).append(e)
    for events in together.values():
        e = next((e for e in events if e.kind != STAY), events[0])
        p, s = result.source.passes[e.index], e.sighting
        point = ogr.Geometry(ogr.wkbPoint)
        point.AddPoint_2D(e.lon, e.lat)
        track = None if s.track is None else numbers.setdefault(s.track, len(numbers) + 1)
        name = f"{object_name(s)}: " if s.track is not None else ""
        add(objects, point, {
            "luot": e.index, "thoi_gian": p.text, "vung": ", ".join(x.zone for x in events), "su_kien": e.kind,
            "loai": s.type, "track_id": track, "length_m": s.length,
            "canh_bao": f"{name}{', '.join(sentence(x) for x in events)} lúc {p.text}"})
    objects.CommitTransaction()
    objects = ds = None
    with open(folder / "su_kien.csv", "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["thoi_gian", "anh", "vung", "su_kien", "doi_tuong", "vi_do", "kinh_do", "dai_m"])
        for e in result.notable():
            p = result.source.passes[e.index]
            writer.writerow([p.text, p.sensor, e.zone, e.kind, object_name(e.sighting), f"{e.lat:.6f}", f"{e.lon:.6f}",
                             "" if e.sighting.length is None else round(e.sighting.length)])


def sentence(event: Event) -> str:
    """"đi vào vùng" -> "đi vào Vùng 1"."""
    text = event.kind[:1].lower() + event.kind[1:]
    return text.replace("vùng", event.zone, 1)


def report_timeline(result: Result, most: int = 40) -> tuple[list[list[str]], str]:
    """Rows for Lập báo cáo tin and a remark: a long series of UAV images is cut to those where something changes."""
    rows = [cells for _, cells in result.rows]
    if len(rows) <= most:
        return rows, ""
    changed = [c for c in rows if c[4] not in ("0", "–") or c[5] not in ("0", "–") or "ngang qua" in c[6]]
    kept = [rows[0], *(c for c in changed if c is not rows[0])]
    return kept[:most], "Bảng chỉ liệt kê ảnh đầu tiên và các ảnh có thay đổi." + (
        f" Còn {len(kept) - most} dòng nữa không đưa vào." if len(kept) > most else "")
