"""Sổ theo dõi mục tiêu: targets that are watched over a long time, each with its pictures. Not in the C++ app.

The book is a folder: so_muc_tieu.json and the pictures cut out of the images of the user, so it stays when a project is
closed or an image is deleted. Whether a target is still there is said by a person, never by the program.
"""

import json
import math
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
)
from qgis.PyQt.QtCore import QSize
from qgis.PyQt.QtGui import QColor

from vgeoint.app import coordinates as cd
from vgeoint.app import intel_report as rep
from vgeoint.app import report_sections
from vgeoint.app.accuracy import Measure

FILE = "so_muc_tieu.json"
OPEN, THERE, CHANGED, GONE, UNSURE = "chưa xem", "còn", "có thay đổi", "không còn", "không rõ"
SEEN = (THERE, CHANGED)
PICTURE = 480  # pixels
LEAST, MOST = 100, 3000  # metres, the side of a picture
MOST_PICTURES = 6  # of a target, in a report
MOST_DETAILED = 30  # targets with a section of their own


class BookError(Exception):
    """Its text is for the user."""


@dataclass
class Sighting:
    date: str = ""  # yyyy-mm-dd, "" when it is not known
    state: str = OPEN
    lon: float = 0.0
    lat: float = 0.0
    source: str = ""  # name of the image
    picture: str = ""  # file name in the folder of the book, "" for none
    note: str = ""


@dataclass
class Target:
    id: int
    name: str
    type: str
    window: float  # metres, the side of its pictures: the same for all, so that they can be compared
    note: str = ""
    sightings: list[Sighting] = field(default_factory=list)

    def sort(self):
        self.sightings.sort(key=lambda s: s.date or "9999")

    @property
    def place(self) -> tuple[float, float]:
        """Where it was seen last; else where it was put."""
        s = next((s for s in reversed(self.sightings) if s.state in SEEN and s.date), self.sightings[0])
        return s.lon, s.lat

    @property
    def first(self) -> str:
        return min((s.date for s in self.sightings if s.state in SEEN and s.date), default="")

    @property
    def last(self) -> str:
        return max((s.date for s in self.sightings if s.state in SEEN and s.date), default="")

    @property
    def open(self) -> int:
        return sum(s.state == OPEN for s in self.sightings)

    @property
    def state(self) -> str:
        """What was said last about it."""
        said = [s for s in self.sightings if s.state != OPEN]
        dated = [s for s in said if s.date]
        return (dated or said)[-1].state if said else OPEN


def day_text(day: str) -> str:
    return f"{day[8:]}/{day[5:7]}/{day[:4]}" if day else "chưa rõ ngày"


def read_day(text: str) -> str | None:
    """dd/mm/yyyy (or d-m-yyyy) as it is kept; "" for an empty text, None for what is no day."""
    text = text.strip()
    if not text:
        return ""
    found = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})", text)
    try:
        day = date(int(found[3]), int(found[2]), int(found[1])) if found else None
    except ValueError:
        day = None
    return day.isoformat() if day and day <= date.today() else None


# ----------------------------------------------------------------------- book
class Book:
    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self.targets: list[Target] = []
        self.next = 1
        self._stamp = None
        self.load()

    @property
    def path(self) -> Path:
        return self.folder / FILE

    def _now(self):
        try:
            found = self.path.stat()
        except OSError:
            return None
        return found.st_mtime_ns, found.st_size

    def load(self):
        self.targets, self.next, self._stamp = [], 1, self._now()
        if self._stamp is None:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            targets = [Target(**{**t, "sightings": [Sighting(**s) for s in t["sightings"]]}) for t in data["targets"]]
            following = int(data["next"])
        except (OSError, ValueError, TypeError, KeyError) as e:
            raise BookError(f"Không đọc được sổ mục tiêu {self.path}. File được giữ nguyên, hãy lấy bản {FILE}.bak cạnh nó.") from e
        self.targets, self.next = [t for t in targets if t.sightings], following

    def save(self):
        """The file before is kept as .bak. Never over what another window of the app wrote meanwhile."""
        if self._now() != self._stamp:
            self.load()
            raise BookError("Sổ vừa được sửa ở một cửa sổ khác. Đã đọc lại sổ, hãy làm lại thao tác vừa rồi.")
        text = json.dumps({"version": 1, "next": self.next, "targets": [asdict(t) for t in self.targets]}, ensure_ascii=False,
                          indent=1)
        new = self.path.with_suffix(".tmp")
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            new.write_text(text, encoding="utf-8")
            if self.path.exists():
                os.replace(self.path, f"{self.path}.bak")
            os.replace(new, self.path)
        except OSError as e:
            raise BookError(f"Không ghi được sổ mục tiêu vào {self.folder}: {e.strerror or e}") from e
        self._stamp = self._now()

    def get(self, target_id: int | None) -> Target | None:
        return next((t for t in self.targets if t.id == target_id), None)

    def add(self, kind: str, window: float, sighting: Sighting) -> Target:
        target = Target(self.next, f"MT-{self.next:03d}", kind, window, sightings=[sighting])
        self.next += 1
        self.targets.append(target)
        self.save()
        return target

    def add_sighting(self, target: Target, sighting: Sighting):
        target.sightings.append(sighting)
        target.sort()

    def merge(self, target: Target, into: Target):
        """The two are the same: the pictures go to the other one."""
        into.sightings += target.sightings
        into.sort()
        into.note = ". ".join(t for t in (into.note.rstrip(". "), target.note) if t)
        self.targets.remove(target)
        self.save()

    def remove(self, target: Target):
        self.targets.remove(target)
        self.save()
        for s in target.sightings:
            self._forget(s)

    def remove_sighting(self, target: Target, sighting: Sighting):
        target.sightings.remove(sighting)
        self.save()
        self._forget(sighting)

    def _forget(self, sighting: Sighting):
        if sighting.picture and os.path.basename(sighting.picture) == sighting.picture:
            for path in (self.folder / sighting.picture, self.folder / f"{sighting.picture}.aux.xml"):
                path.unlink(missing_ok=True)

    def picture(self, sighting: Sighting) -> str:
        """Path of the picture, "" when there is none (any more)."""
        path = self.folder / sighting.picture
        return str(path) if sighting.picture and path.is_file() else ""

    def near(self, lon: float, lat: float, metres: float) -> tuple[Target, float] | None:
        """The nearest target within a distance, by the place where it was seen last."""
        found = [(distance((lon, lat), t.place), t) for t in self.targets]
        found = [f for f in found if f[0] <= metres]
        if not found:
            return None
        away, target = min(found, key=lambda f: f[0])
        return target, away


def distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Metres between two near places."""
    east = (a[0] - b[0]) * 111320 * math.cos(math.radians((a[1] + b[1]) / 2))
    return math.hypot(east, (a[1] - b[1]) * 110574)


# --------------------------------------------------------------------- images
def images_on_map() -> list[QgsRasterLayer]:
    """Images of the user with a position, top first; not the online basemaps, whose pictures may not be kept."""
    found = []
    for node in QgsProject.instance().layerTreeRoot().findLayers():
        layer = node.layer()
        if isinstance(layer, QgsRasterLayer) and layer.isValid() and layer.providerType() == "gdal" and layer.crs().isValid() \
                and not report_sections.of_a_tool(layer) and os.path.exists(layer.source().split("|")[0]):
            found.append(layer)
    return found


def image_day(layer) -> str:
    """The day the image was taken, from its name or that of its file; "" when they do not say it."""
    for d, m, y in re.findall(r"(?<!\d)(\d{1,2})[/.](\d{1,2})[/.](20\d\d)(?!\d)", layer.name()):
        day = read_day(f"{d}/{m}/{y}")
        if day:
            return day
    for name in (layer.name(), Path(layer.source().split("|")[0]).name):
        day = read_day(rep.image_date(name))
        if day:
            return day
    return ""


def _to(layer, lon: float, lat: float) -> QgsPointXY | None:
    try:
        return QgsCoordinateTransform(cd.geographic(), layer.crs(), QgsProject.instance()).transform(QgsPointXY(lon, lat))
    except QgsCsException:
        return None


def covers(layer, lon: float, lat: float) -> bool:
    point = _to(layer, lon, lat)
    return point is not None and layer.extent().contains(point)


def fitting_window(layer, lon: float, lat: float, size: float = 0) -> float:
    """The side of the pictures of a target of `size` metres: with some of its surroundings, and not only a few pixels."""
    window = 6 * size
    point = _to(layer, lon, lat) if layer is not None else None
    if point is not None:
        beside = QgsPointXY(point.x() + layer.rasterUnitsPerPixelX(), point.y())
        window = max(window, 60 * Measure(layer).between(point, beside))
    return round(min(MOST, max(LEAST, window)))


def window_box(lon: float, lat: float, window: float) -> QgsRectangle:
    """In EPSG:3857, where a metre on the ground is longer the farther it is from the equator."""
    web = QgsCoordinateReferenceSystem("EPSG:3857")
    middle = QgsCoordinateTransform(cd.geographic(), web, QgsProject.instance()).transform(QgsPointXY(lon, lat))
    side = window / math.cos(math.radians(lat))
    return QgsRectangle.fromCenterAndSize(middle, side, side)


def cut_out(book: Book, layer, lon: float, lat: float, window: float) -> str | None:
    """The file name of the picture of the place on the image, as the map shows the image; None where it shows nothing."""
    from osgeo import gdal

    web, box = QgsCoordinateReferenceSystem("EPSG:3857"), window_box(lon, lat, window)
    ms = QgsMapSettings()
    ms.setLayers([layer])
    ms.setDestinationCrs(web)
    ms.setExtent(box)
    ms.setOutputSize(QSize(PICTURE, PICTURE))
    ms.setBackgroundColor(QColor(0, 0, 0, 0))
    ms.setTransformContext(QgsProject.instance().transformContext())
    job = QgsMapRendererParallelJob(ms)
    job.start()
    job.waitForFinished()
    image = job.renderedImage()
    middle = PICTURE // 2
    if not any(image.pixelColor(middle + dx, middle + dy).alpha() for dx in (-20, 0, 20) for dy in (-20, 0, 20)):
        return None
    book.folder.mkdir(parents=True, exist_ok=True)
    stem = f"anh_{datetime.now():%Y%m%d_%H%M%S}"
    n = 1
    while (book.folder / f"{stem}_{n}.png").exists():
        n += 1
    name = f"{stem}_{n}.png"
    path = str(book.folder / name)
    if not image.save(path):
        raise BookError(f"Không ghi được ảnh vào {book.folder}.")
    ds = gdal.Open(path)  # its place, beside it in .aux.xml
    ds.SetGeoTransform((box.xMinimum(), box.width() / PICTURE, 0, box.yMaximum(), 0, -box.height() / PICTURE))
    ds.SetProjection(web.toWkt())
    ds = None
    return name


def sighting_of(book: Book, layer, lon: float, lat: float, window: float, state: str) -> Sighting | None:
    """None when the image shows nothing there."""
    name = cut_out(book, layer, lon, lat, window)
    return Sighting(image_day(layer), state, lon, lat, layer.name(), name) if name else None


def has_image(target: Target, layer) -> bool:
    return any(s.source == layer.name() and s.date == image_day(layer) and s.picture for s in target.sightings)


def to_look_at(book: Book, layer) -> list[Target]:
    """The targets that are on the image and have no picture of it yet."""
    return [t for t in book.targets if not has_image(t, layer) and covers(layer, *t.place)]


# --------------------------------------------------------------------- report
SUMMARY_HEADERS = ["Mục tiêu", "Loại", "Tọa độ (WGS-84)", "Thấy đầu tiên", "Thấy gần nhất", "Hiện trạng"]
SIGHTING_HEADERS = ["Ngày ảnh", "Ảnh", "Kết quả xem", "Ghi chú"]


def position(target: Target) -> str:
    lon, lat = target.place
    return f"{rep.lat_text(lat)}, {rep.lon_text(lon)}"


def summary_row(t: Target) -> list[str]:
    return [t.name, t.type, position(t), day_text(t.first) if t.first else "–", day_text(t.last) if t.last else "–", t.state]


def _chosen(target: Target, book: Book) -> list[Sighting]:
    """The first picture and the newest ones."""
    shown = [s for s in target.sightings if book.picture(s)]
    return shown if len(shown) <= MOST_PICTURES else shown[:1] + shown[1 - MOST_PICTURES:]


def sections(book: Book, targets: list[Target]) -> list[report_sections.Section]:
    parts = []
    note = ("Kết quả xem do người xác nhận trên ảnh, không phải máy tự nhận dạng. Giữa hai lần chụp không biết được mục tiêu có "
            "rời đi rồi trở lại hay không.")
    if len(targets) > 1:
        gone, waiting = sum(t.state == GONE for t in targets), sum(t.open for t in targets)
        text = f"Đang theo dõi {len(targets)} mục tiêu" + (f", trong đó {gone} mục tiêu không còn thấy." if gone else ".")
        if waiting:
            text += f" Còn {waiting} ảnh chưa xem."
        if len(targets) > MOST_DETAILED:
            text += f" Hồ sơ dưới đây chỉ gồm {MOST_DETAILED} mục tiêu đầu; các mục tiêu khác có trong bảng."
        parts.append(report_sections.Section(
            "so|tong_hop", "Bảng tổng hợp mục tiêu", "Tổng hợp mục tiêu", "", [text, note],
            [{"caption": "Các mục tiêu đang theo dõi", "headers": SUMMARY_HEADERS, "rows": [summary_row(t) for t in targets],
              "widths": [14, 18, 26, 14, 14, 14], "aligns": "llcccc"}]))
    for t in targets[:MOST_DETAILED]:
        lon, lat = t.place
        lines = [f"Loại: {t.type}. Tọa độ WGS-84: {position(t)}; MGRS: {cd.mgrs(lon, lat)}.",
                 (f"Thấy đầu tiên ngày {day_text(t.first)}, gần nhất ngày {day_text(t.last)}. " if t.first else "")
                 + f"Hiện trạng: {t.state}."]
        moved = max((distance((s.lon, s.lat), t.place) for s in t.sightings), default=0)
        if moved > 100:
            lines.append(f"Vị trí giữa các lần thấy cách nhau đến {moved / 1000:.1f} km; việc coi là cùng một mục tiêu do người xác "
                         "nhận.".replace(".", ",", 1))
        if t.note:
            lines.append(f"Ghi chú: {t.note}")
        if len(targets) == 1:
            lines.append(note)
        figures = []
        chosen = _chosen(t, book)
        if chosen:
            cells = []
            for s in chosen:
                box = QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:3857"), cd.geographic(), QgsProject.instance()
                                             ).transformBoundingBox(window_box(s.lon, s.lat, t.window))
                cells.append([day_text(s.date), book.picture(s),
                              [box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()]])
            figures = [{"caption": f"{t.name} trên các ảnh", "grid": cells, "extent": cells[0][2]}]
        rows = [[day_text(s.date), s.source or "–", s.state, s.note] for s in t.sightings]
        count = 4 if any(r[3] for r in rows) else 3
        parts.append(report_sections.Section(
            f"so|{t.id}", t.name, f"{t.name}: {t.type}", "; ".join(dict.fromkeys(s.source for s in chosen if s.source)), lines,
            [{"caption": f"Các lần quan sát {t.name}", "headers": SIGHTING_HEADERS[:count], "rows": [r[:count] for r in rows],
              "widths": [16, 38, 18, 28] if count == 4 else [22, 54, 24], "aligns": "clcl"[:count]}], figures))
    return parts
