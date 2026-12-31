"""Báo cáo tin: targets read from the detection layers, the map sheet, and the DOCX / PDF / PNG files.

Not in the C++ app. No widgets here (dialog: vgeoint.app.dialogs.intel_report). DOCX and PDF are written from the
same list of blocks (`build_blocks`), so they always say the same thing. The DOCX is plain OOXML written with
zipfile: the GUI environment has no python-docx.
"""

import math
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, QMarginsF, QPointF, QRectF, QSize, Qt
from qgis.PyQt.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPageLayout,
    QPageSize,
    QPainter,
    QPdfWriter,
    QPen,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)

from vgeoint.app.report_sections import Section

# Set on result layers drawn in pixel coordinates (image without georeferencing): their CRS is a stand-in,
# so their positions must never be reported as latitude / longitude.
PIXEL_PROPERTY = "vgeoint/pixel_coordinates"

TYPE_FIELDS = ("loai", "loai_vn", "class", "class_name")
CONFIDENCE_FIELDS = ("confidence", "conf", "do_tin", "score")
ID_FIELD_TYPES = {"ship_id": "Tàu thuyền", "tank_id": "Xe tăng/xe bọc thép", "bld_id": "Tòa nhà"}
TRACK_FIELDS = ("track_id", "track")
TYPE_NAMES = {
    "armored_vehicle": "Xe tăng/xe bọc thép", "tank": "Xe tăng/xe bọc thép", "aircraft": "Máy bay",
    "plane": "Máy bay", "airplane": "Máy bay", "helicopter": "Trực thăng", "ship": "Tàu thuyền", "boat": "Tàu thuyền",
    "car": "Ô tô con", "truck": "Ô tô tải", "bus": "Ô tô khách", "van": "Ô tô con", "motorcycle": "Xe máy",
    "motorbike": "Xe máy", "bicycle": "Xe đạp", "person": "Người", "vehicle": "Phương tiện", "building": "Tòa nhà",
}
DEFAULT_TYPE = "Đối tượng"
TIMELINE_HEADERS = ["Thời gian chụp", "Ảnh", "Quan sát được", "Số tàu", "Xuất hiện", "Rời đi", "Ghi chú"]
ALERT_HEADERS = ["Thời gian chụp", "Ảnh", "Vùng", "Trong vùng", "Vào vùng", "Rời vùng", "Ghi chú"]
FLOOD_HEADERS = ["Thời gian chụp", "Ảnh", "Quan sát được", "Ngập (ha)", "Tăng, giảm (ha)", "Ruộng ngập (ha)", "Ghi chú"]
FIRE_HEADERS = ["Thời gian", "Nguồn", "Quan sát được", "Điểm cháy", "Đã cháy (ha)", "Cháy thêm (ha)", "Ghi chú"]
CONSTRUCTION_HEADERS = ["Thời gian chụp", "Ảnh", "Quan sát được", "Mới (ha)", "Thêm (ha)", "Số vùng", "Ghi chú"]
MAX_NUMBERED = 300  # more numbers than this only hide the map


@dataclass(frozen=True)
class Template:
    label: str
    subtitle: str
    noun: str  # what the report counts: "đối tượng" / "mục tiêu"
    area_label: str
    timeline_headers: tuple = tuple(TIMELINE_HEADERS)
    timeline_text: str = ("Số tàu xuất hiện, rời đi được tính bằng cách so vị trí (trong phạm vi 500 m) với lượt trước "
                          "của cùng loại ảnh, không phải nhận dạng từng tàu.")
    timeline_unit: str = "lượt chụp"


TEMPLATES = {
    "sea": Template("Đối tượng di động trên biển", "Kết quả trinh sát, theo dõi các đối tượng di động trên biển",
                    "đối tượng", "Khu vực trinh sát"),
    "land": Template("Mục tiêu trên đất liền, khu vực biên giới",
                     "Kết quả trinh sát các mục tiêu trên đất liền, khu vực biên giới",
                     "mục tiêu", "Khu vực trinh sát"),
    "flood": Template("Ngập lụt", "Kết quả theo dõi tình hình ngập lụt bằng ảnh vệ tinh", "vùng ngập lớn",
                      "Khu vực theo dõi", tuple(FLOOD_HEADERS),
                      "Diện tích ngập là phần đất có nước so với thời gian khô; cột tăng, giảm so với lượt trước, trên "
                      "phần đất cả hai lượt cùng chụp được. Radar không thấy nước trong khu dân cư và dưới tán cây."),
    "fire": Template("Cháy", "Kết quả theo dõi tình hình cháy bằng ảnh vệ tinh", "điểm cháy, vùng cháy",
                     "Khu vực theo dõi", tuple(FIRE_HEADERS),
                     "Điểm cháy là ô ảnh có nhiệt độ cao bất thường, một đám cháy có thể gồm nhiều điểm; diện tích đã cháy "
                     "là phần đất mất lớp phủ so với ảnh trước thời gian giám sát. Vệ tinh có thể bỏ sót đám cháy nhỏ, "
                     "cháy dưới mây hoặc cháy giữa hai lượt bay.", "lượt quan sát"),
    "construction": Template(
        "Công trình mới", "Kết quả theo dõi xây dựng công trình mới bằng ảnh vệ tinh", "vùng nghi công trình mới",
        "Khu vực theo dõi", tuple(CONSTRUCTION_HEADERS),
        "Vùng mới là nơi trong năm trước còn cây xanh hoặc mặt nước, sau đó trơ đất hoặc đã xây và giữ nguyên đến ảnh cuối. "
        "Khai thác rừng, sạt lở, ruộng bỏ hoang có thể bị nhầm là công trình; công trình nhỏ có thể bị sót."),
    "alert": Template("Vùng cảnh báo", "Kết quả theo dõi các đối tượng trong vùng cảnh báo", "đối tượng",
                      "Khu vực theo dõi", tuple(ALERT_HEADERS),
                      "Cột vào vùng gồm cả đối tượng mới xuất hiện, cột rời vùng gồm cả đối tượng không còn thấy, so với "
                      "lượt trước. Giữa hai lượt chụp không biết được đối tượng có vào vùng rồi ra hay không."),
    "terrain": Template("Địa hình, cơ động, quan sát", "Kết quả phân tích địa hình phục vụ cơ động, quan sát", "mục tiêu",
                        "Khu vực"),
    "regions": Template("Tổng hợp nhiều khu vực", "Kết quả theo dõi các khu vực bằng ảnh vệ tinh", "đối tượng", "Khu vực"),
    "yearly": Template("Diễn biến qua nhiều năm", "Kết quả theo dõi diễn biến khu vực qua các năm bằng ảnh vệ tinh", "đối tượng",
                       "Khu vực"),
    "targets": Template("Hồ sơ mục tiêu", "Kết quả theo dõi các mục tiêu trên ảnh qua thời gian", "mục tiêu", "Khu vực"),
    "bases": Template("Sân bay, khu quân sự", "Kết quả tra cứu sân bay, khu quân sự trong khu vực", "mục tiêu", "Khu vực"),
    "infrastructure": Template("Hạ tầng khu vực", "Kết quả tra cứu hạ tầng trong khu vực", "công trình", "Khu vực"),
    "ground_change": Template("Thay đổi giữa hai năm", "Kết quả dò thay đổi mặt đất giữa hai năm", "vị trí", "Khu vực"),
    "similar": Template("Nơi tương tự", "Kết quả tìm các nơi có mặt đất tương tự nơi mẫu", "vị trí", "Khu vực"),
    "critical": Template("Cầu, nút giao trọng yếu", "Kết quả xếp hạng cầu, nút giao trọng yếu trong khu vực", "vị trí", "Khu vực"),
    "impact": Template("Ảnh hưởng của ngập, cháy", "Kết quả đánh giá ảnh hưởng của ngập, cháy đến đường sá, công trình", "công trình",
                       "Khu vực"),
    "accuracy": Template("Đánh giá độ chính xác", "Kết quả đánh giá độ chính xác phát hiện đối tượng trên ảnh", "đối tượng",
                         "Khu vực"),
    "compare": Template("So sánh ảnh trước/sau", "Kết quả đối chiếu ảnh vệ tinh ở hai thời điểm", "mục tiêu", "Khu vực"),
}


@dataclass
class Target:
    key: tuple  # (layer id, feature id)
    type: str
    position: tuple[str, str]  # as printed
    kind: str  # "geo", "pixel" or "local" (layer without a CRS)
    confidence: float | None
    note: str
    geometry: QgsGeometry
    crs: QgsCoordinateReferenceSystem


@dataclass
class Report:
    template: str = "sea"
    secrecy: str = ""
    parent_agency: str = ""
    agency: str = ""
    number: str = ""
    place: str = ""
    day: date = field(default_factory=date.today)
    area: str = ""
    source: str = ""
    image_date: str = ""
    extent_text: str = ""
    assessment: str = ""
    targets: list[Target] = field(default_factory=list)
    # Giám sát biển / ngập lụt: one row per image of the period (Template.timeline_headers)
    timeline: list[list[str]] = field(default_factory=list)
    timeline_note: str = ""
    sections: list[Section] = field(default_factory=list)  # of the terrain tools
    detection: bool = True  # False: only the sections, no image was searched


# ------------------------------------------------------------------ positions
def dms(value: float, positive: str, negative: str) -> str:
    """5.166919 -> 5°10'00.91" B. Works in 1/100 second so that 59.996" carries to the minute."""
    total = round(abs(value) * 360000)
    degrees, rest = divmod(total, 360000)
    minutes, hundredths = divmod(rest, 6000)
    return f"{degrees}°{minutes:02d}'{hundredths / 100:05.2f}\" {positive if value >= 0 else negative}"


def lat_text(value: float) -> str:
    return dms(value, "B", "N")


def lon_text(value: float) -> str:
    return dms(value, "Đ", "T")


def _wgs84_transform(crs: QgsCoordinateReferenceSystem) -> QgsCoordinateTransform:
    return QgsCoordinateTransform(crs, QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance())


def extent_text(extent: QgsRectangle, crs: QgsCoordinateReferenceSystem) -> str:
    """"vĩ độ … – …, kinh độ … – …" of a map extent ("" when it has no geographic position)."""
    if extent.isEmpty() or not crs.isValid():
        return ""
    try:
        box = _wgs84_transform(crs).transformBoundingBox(extent)
    except QgsCsException:
        return ""
    if not box.isFinite():
        return ""
    return (f"vĩ độ {lat_text(box.yMinimum())} – {lat_text(box.yMaximum())}, "
            f"kinh độ {lon_text(box.xMinimum())} – {lon_text(box.xMaximum())}")


# -------------------------------------------------------------------- targets
def _first(names: list[str], candidates) -> str | None:
    lower = {n.lower(): n for n in names}
    return next((lower[c] for c in candidates if c in lower), None)


def can_report(layer) -> bool:
    """Point or polygon layer: something with a position. Lines are the tracks of targets listed elsewhere."""
    return isinstance(layer, QgsVectorLayer) and layer.isValid() and layer.geometryType() in (
        Qgis.GeometryType.Point, Qgis.GeometryType.Polygon)


def is_detection_layer(layer) -> bool:
    """Looks like the output of a detection tool: an object id or a confidence column."""
    if not can_report(layer):
        return False
    names = layer.fields().names()
    return _first(names, (*CONFIDENCE_FIELDS, *ID_FIELD_TYPES, *TRACK_FIELDS)) is not None


def _number(value) -> float | None:
    try:
        value = float(value)
    except (TypeError, ValueError):  # None, NULL, text
        return None
    return value if math.isfinite(value) else None


def _text(value) -> str:
    """"" for None and for a NULL QVariant."""
    return value.strip() if isinstance(value, str) else ""


def read_targets(layer: QgsVectorLayer) -> list[Target]:
    names = layer.fields().names()
    type_field = _first(names, TYPE_FIELDS)
    conf_field = _first(names, CONFIDENCE_FIELDS)
    id_field = _first(names, ID_FIELD_TYPES)
    length_field = _first(names, ("length_m",))
    area_field = _first(names, ("dien_tich_ha",))
    alert_field = _first(names, ("canh_bao",))  # Vùng cảnh báo
    since_field = _first(names, ("xuat_hien",))  # Giám sát công trình mới
    default_type = ID_FIELD_TYPES[id_field.lower()] if id_field else DEFAULT_TYPE
    track_field = _first(names, TRACK_FIELDS)
    if track_field is None and id_field and _first(names, ("date_mark",)):
        track_field = id_field  # Theo dõi tàu thuyền: one point per ship and date
    if track_field and not id_field and _first(names, ("mov_hdg", "band_sh_m")):
        default_type = ID_FIELD_TYPES["ship_id"]  # Phát hiện quỹ đạo bằng ảnh vệ tinh

    crs = layer.crs()
    if layer.customProperty(PIXEL_PROPERTY):
        kind = "pixel"
    else:
        kind = "geo" if crs.isValid() else "local"
    transform = _wgs84_transform(crs) if kind == "geo" else None

    targets: list[Target] = []
    by_track: dict = {}
    for feature in layer.getFeatures():
        geometry = feature.geometry()
        if geometry.isNull() or geometry.isEmpty():
            continue
        point = geometry.centroid().asPoint()
        if kind == "geo":
            try:
                geo = transform.transform(point)
            except QgsCsException:
                continue
            position = (lat_text(geo.y()), lon_text(geo.x()))
        elif kind == "pixel":
            position = (f"hàng {-point.y():.0f}", f"cột {point.x():.0f}")
        else:
            position = (f"Y {point.y():.2f}", f"X {point.x():.2f}")
        name = _text(feature[type_field]) if type_field else ""
        name = TYPE_NAMES.get(name.lower(), name) or default_type
        length = _number(feature[length_field]) if length_field else None
        area = _number(feature[area_field]) if area_field else None
        size = f"Dài khoảng {length:.0f} m" if length else f"Rộng khoảng {area:.0f} ha" if area else ""
        alert = _text(feature[alert_field]) if alert_field else ""
        since = f"Thấy từ ảnh {_text(feature[since_field])}" if since_field else ""
        size = ". ".join(t for t in (alert[:1].upper() + alert[1:], since, size) if t)
        target = Target(
            (layer.id(), feature.id()), name[:1].upper() + name[1:], position, kind,
            _number(feature[conf_field]) if conf_field else None,
            size, QgsGeometry(geometry), crs)
        # Tracking results hold one row per image: report each object once, at its last position.
        track = _number(feature[track_field]) if track_field else None
        if track:  # 0 / NULL: not linked to a track
            if track in by_track:
                targets[by_track[track]] = target
                continue
            by_track[track] = len(targets)
        targets.append(target)
    return targets


def count_types(targets: list[Target]) -> list[tuple[str, int]]:
    return Counter(t.type for t in targets).most_common()


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


def summary(report: Report) -> str:
    """"15 đối tượng: 15 tàu thuyền"."""
    noun = TEMPLATES[report.template].noun
    if not report.detection:
        return "Nội dung: " + "; ".join(s.name for s in report.sections)
    if not report.targets:
        return f"Chưa phát hiện {noun}"
    parts = ", ".join(f"{n} {_lower_first(name)}" for name, n in count_types(report.targets))
    return f"Phát hiện {len(report.targets)} {noun}: {parts}"


# ---------------------------------------------------------------- image facts
def image_date(name: str, today: date | None = None) -> str:
    """dd/mm/yyyy found in a file name (20260404_…, 2026-04-04), "" when there is none."""
    for y, m, d in re.findall(r"(?<!\d)(20\d\d)[-_]?(\d\d)[-_]?(\d\d)(?!\d)", name):
        try:
            found = date(int(y), int(m), int(d))
        except ValueError:
            continue
        if found <= (today or date.today()):
            return f"{found:%d/%m/%Y}"
    return ""


def image_source(layer: QgsRasterLayer) -> str:
    """"PlanetScope 8 kênh, độ phân giải 3 m" from the layer (the resolution only when it is in metres)."""
    file_name = Path(layer.source().split("|")[0]).name
    planet = re.search(r"_3B_AnalyticMS", file_name) is not None
    text = f"{'PlanetScope' if planet else 'Ảnh ' + layer.name()} {layer.bandCount()} kênh"
    if layer.crs().isValid() and layer.crs().mapUnits() == Qgis.DistanceUnit.Meters \
            and Path(file_name).suffix.lower() != ".vrt":
        text += f", độ phân giải {layer.rasterUnitsPerPixelX():.2f}".rstrip("0").rstrip(".").replace(".", ",") + " m"
    return text


# ------------------------------------------------------------------ map sheet
def agency_lines(report: Report) -> list[str]:
    return [f"{label}: {value}" for label, value in (("Cơ quan phân tích", report.agency),
                                                     ("Ngày phân tích", f"{report.day:%d/%m/%Y}")) if value]


def sheet_lines(report: Report) -> list[str]:
    rows = (
        ("Ảnh vệ tinh", report.source), ("Ngày khai thác ảnh", report.image_date),
        ("Cơ quan phân tích", report.agency), ("Ngày phân tích", f"{report.day:%d/%m/%Y}"),
        ("Phạm vi", report.extent_text),
    )
    return [f"{label}: {value}" for label, value in rows if value]


def _fit_extent(extent: QgsRectangle, min_ratio=0.45, max_ratio=0.95) -> tuple[QgsRectangle, float]:
    """Grow the extent to a height / width ratio that suits the page."""
    width, height = extent.width(), extent.height()
    ratio = min(max(height / width, min_ratio), max_ratio)
    if height / width < ratio:
        height = width * ratio
    else:
        width = height / ratio
    c = extent.center()
    return QgsRectangle(c.x() - width / 2, c.y() - height / 2, c.x() + width / 2, c.y() + height / 2), ratio


def _render_layers(layers, extent, crs, size: QSize, dpi: int = 150) -> QImage:
    project = QgsProject.instance()
    ms = QgsMapSettings()
    names = ms.labelingEngineSettings()
    names.setFlag(Qgis.LabelingFlag.UsePartialCandidates, False)  # no name is cut by the edge
    ms.setLabelingEngineSettings(names)
    ms.setLayers(layers)
    ms.setDestinationCrs(crs)
    ms.setExtent(extent)
    ms.setOutputSize(size)
    ms.setOutputDpi(dpi)
    ms.setBackgroundColor(QColor("white"))
    ms.setTransformContext(project.transformContext())
    ms.setPathResolver(project.pathResolver())
    ms.setFlag(Qgis.MapSettingsFlag.Antialiasing, True)
    job = QgsMapRendererParallelJob(ms)
    job.start()
    job.waitForFinished()
    return job.renderedImage()


def _draw_targets(p: QPainter, report: Report, frame: QRectF, extent: QgsRectangle, crs, numbered: bool):
    scale = frame.width() / extent.width()

    def to_sheet(x, y):
        return QPointF(frame.left() + (x - extent.xMinimum()) * scale, frame.top() + (extent.yMaximum() - y) * scale)

    red = QColor(255, 0, 0)
    p.save()
    p.setClipRect(frame)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    anchors = []
    for number, target in enumerate(report.targets, 1):
        geometry = QgsGeometry(target.geometry)
        if target.crs.isValid() and crs.isValid() and target.crs != crs:
            try:
                geometry.transform(QgsCoordinateTransform(target.crs, crs, QgsProject.instance()))
            except QgsCsException:
                continue
        box = geometry.boundingBox()
        area = QRectF(to_sheet(box.xMinimum(), box.yMaximum()), to_sheet(box.xMaximum(), box.yMinimum()))
        if not area.adjusted(-1, -1, 1, 1).intersects(frame):
            continue
        p.setPen(QPen(red, 3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if geometry.type() == Qgis.GeometryType.Polygon:
            for polygon in geometry.asMultiPolygon() if geometry.isMultipart() else [geometry.asPolygon()]:
                for ring in polygon:
                    p.drawPolyline([to_sheet(pt.x(), pt.y()) for pt in ring])
        else:
            p.drawEllipse(area.center(), 7, 7)
        anchors.append((number, area))

    if numbered and len(report.targets) <= MAX_NUMBERED:
        font = QFont("Tahoma")
        font.setPixelSize(30 if len(anchors) <= 40 else 22)
        font.setBold(True)
        p.setFont(font)
        fm = QFontMetricsF(font)
        placed = [area for _, area in anchors]  # numbers do not hide the targets
        for number, area in anchors:
            text = str(number)
            w, h = fm.horizontalAdvance(text) + 14, fm.height() + 2
            c, gap = area.center(), 12
            spots = [
                QRectF(c.x() - w / 2, area.top() - gap - h, w, h), QRectF(c.x() - w / 2, area.bottom() + gap, w, h),
                QRectF(area.right() + gap, c.y() - h / 2, w, h), QRectF(area.left() - gap - w, c.y() - h / 2, w, h),
                QRectF(area.right() + gap, area.top() - gap - h, w, h),
                QRectF(area.left() - gap - w, area.top() - gap - h, w, h),
                QRectF(area.right() + gap, area.bottom() + gap, w, h),
                QRectF(area.left() - gap - w, area.bottom() + gap, w, h),
            ]
            inside = [s for s in spots if frame.contains(s)] or spots
            spot = min(inside, key=lambda s: sum(s.intersects(o) for o in placed))  # first of the least crowded
            placed.append(spot)
            p.setPen(QPen(red, 2))
            p.drawLine(spot.center(), c)
            p.setPen(QPen(QColor("black"), 2))
            p.setBrush(QColor("white"))
            p.drawRect(spot)
            p.setPen(red)
            p.drawText(spot, Qt.AlignmentFlag.AlignCenter, text)
    p.restore()


def map_frame(title: str, lines: list[str], layers, extent: QgsRectangle, crs, width: int = 2000,
              dpi: int = 150) -> tuple[QImage, QRectF, QgsRectangle]:
    """(picture with title, lines and map; frame of the map in it; what the frame shows)."""
    extent, ratio = _fit_extent(extent)
    margin = 16
    body = QFont("Tahoma")
    body.setPixelSize(32)
    title_font = QFont("Tahoma")
    title_font.setBold(True)
    for size in range(60, 27, -2):  # long names: smaller first, wrapped only if still too wide
        title_font.setPixelSize(size)
        if QFontMetricsF(title_font).horizontalAdvance(title) <= width - 2 * margin:
            break
    wrap = Qt.TextFlag.TextWordWrap.value
    text_area = QRectF(margin, 0, width - 2 * margin, 4000)
    title_flags = Qt.AlignmentFlag.AlignHCenter.value | wrap
    text_flags = Qt.AlignmentFlag.AlignLeft.value | wrap
    title_height = QFontMetricsF(title_font).boundingRect(text_area, title_flags, title).height()
    heights = [QFontMetricsF(body).boundingRect(text_area, text_flags, line).height() + 6 for line in lines]
    top = int(margin * 2 + title_height + sum(heights) + 8)
    frame = QRectF(1, top, width - 2, round((width - 2) * ratio))

    image = QImage(width, int(frame.bottom()) + 3, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    rendered = _render_layers(layers, extent, crs, frame.size().toSize(), dpi)
    p = QPainter(image)
    p.setPen(QColor("black"))
    p.setFont(title_font)
    p.drawText(QRectF(margin, margin, width - 2 * margin, title_height), title_flags, title)
    p.setFont(body)
    y = margin + title_height + 8
    for line, height in zip(lines, heights):
        p.drawText(QRectF(margin, y, width - 2 * margin, height), text_flags, line)
        y += height
    p.drawImage(frame.topLeft(), rendered)
    p.end()
    return image, frame, extent


def render_sheet(report: Report, layers, extent: QgsRectangle, crs, numbered: bool = True, width: int = 2000) -> QImage:
    """The report map sheet: title, image facts, framed map with the numbered targets, summary box.

    `layers` are the background layers (top first), without the detection layers: the targets of the report
    are drawn here, so one that the user left out of the list is not on the map either.
    """
    title = (report.area or TEMPLATES[report.template].label).upper()
    image, frame, extent = map_frame(title, sheet_lines(report), layers, extent, crs, width)
    margin = 16
    text_flags = Qt.AlignmentFlag.AlignLeft.value | Qt.TextFlag.TextWordWrap.value
    p = QPainter(image)
    _draw_targets(p, report, frame, extent, crs, numbered)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor("black"), 2))
    p.drawRect(frame)

    box_font = QFont("Tahoma")
    box_font.setPixelSize(27)
    box_font.setBold(True)
    text = summary(report) + "."
    bounds = QFontMetricsF(box_font).boundingRect(QRectF(0, 0, width * 0.6, 1000), text_flags, text)
    w, h = bounds.width() + 34, bounds.height() + 26
    box = QRectF(margin, frame.bottom() - margin - h, w, h)
    p.setBrush(QColor("white"))
    p.drawRect(box)
    p.setFont(box_font)
    p.drawText(box.adjusted(16, 12, -8, -8), text_flags, text)
    p.end()
    return image


def png_bytes(image: QImage) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise RuntimeError("Không tạo được ảnh tờ bản đồ")
    buffer.close()
    return bytes(data)


# --------------------------------------------------------------- report text
@dataclass
class Paragraph:
    text: str
    style: str  # title, subtitle, heading, body, caption (tables), figure, date


@dataclass
class Table:
    headers: list[str]
    rows: list[list[str]]
    widths: list[int]  # percent of the text width
    aligns: str  # one letter per column: l / c
    total_row: bool = False


@dataclass
class Picture:
    image: QImage | None = None  # None: the map sheet
    text: str = "Tờ bản đồ báo cáo tin khu vực trinh sát"


def build_blocks(report: Report) -> list:
    """The report below its heading (secrecy, agencies, motto, number), in order."""
    template = TEMPLATES[report.template]
    targets = report.targets
    d = report.day
    place = f"{report.place}, " if report.place else ""
    blocks: list = [
        Paragraph(f"{place}{'ngày' if place else 'Ngày'} {d.day:02d} tháng {d.month:02d} năm {d.year}", "date"),
        Paragraph("BÁO CÁO TIN", "title"),
        Paragraph(template.subtitle, "subtitle"),
        Paragraph("1. Thông tin chung", "heading"),
    ]
    facts = [("Phạm vi", report.extent_text), ("Nguồn dữ liệu", report.source), ("Thời gian thu nhận ảnh", report.image_date)]
    if not report.detection:
        facts = [("Nguồn dữ liệu", "; ".join(dict.fromkeys(s.source for s in report.sections if s.source)))]
    for label, value in [(template.area_label, report.area), *facts]:
        if value:
            blocks.append(Paragraph(f"- {label}: {value.rstrip('.')}.", "body"))
    section, tables, figures = 1, 0, 0  # the last numbers in use
    if report.detection:
        blocks += _detection_blocks(report)
        section, tables, figures = 2, 2 if targets else 0, 1
    if report.detection and report.timeline:
        section, tables = section + 1, tables + 1
        blocks += _timeline_blocks(report, section, tables)
    for part in report.sections:
        section += 1
        blocks.append(Paragraph(f"{section}. {part.heading}", "heading"))
        blocks += [Paragraph(text, "body") for text in part.paragraphs]
        for table in part.tables:
            tables += 1
            blocks.append(Paragraph(f"Bảng {tables}. {table['caption']}", "caption"))
            blocks.append(Table(table["headers"], table["rows"], table["widths"], table["aligns"]))
        for caption, image in part.images:
            figures += 1
            blocks += [Picture(image, caption), Paragraph(f"Hình {figures}. {caption}", "figure")]
    if report.assessment.strip():
        blocks.append(Paragraph(f"{section + 1}. Nhận định, kiến nghị", "heading"))
        blocks += [Paragraph(line.strip(), "body") for line in report.assessment.splitlines() if line.strip()]
    return blocks


def _detection_blocks(report: Report) -> list:
    template = TEMPLATES[report.template]
    noun, targets = template.noun, report.targets
    blocks: list = []

    blocks.append(Paragraph("2. Kết quả phát hiện", "heading"))
    sentence = f"Qua phân tích {_source_phrase(report.source)}"
    if report.image_date:
        sentence += f" chụp {report.image_date}"
    if report.area:
        area = report.area.rstrip(".")
        sentence += f" trên {_lower_first(area) if area.lower().startswith('khu vực') else 'khu vực ' + area}"
    if not targets:
        blocks.append(Paragraph(f"{sentence}, chưa phát hiện {noun}.", "body"))
    else:
        parts = ", ".join(f"{n} {_lower_first(name)}" for name, n in count_types(targets))
        blocks.append(Paragraph(
            f"{sentence}, đã phát hiện tổng số {len(targets)} {noun}, gồm: {parts}. "
            f"Vị trí chi tiết các {noun} tại bảng kèm theo.", "body"))
        blocks.append(Paragraph(f"Bảng 1. Tổng hợp {noun} phát hiện", "caption"))
        rows = [[str(i), name, str(n)] for i, (name, n) in enumerate(count_types(targets), 1)]
        blocks.append(Table(["STT", f"Loại {noun}", "Số lượng"], rows + [["", "Tổng cộng", str(len(targets))]],
                            [12, 63, 25], "clc", total_row=True))
    blocks += [Picture(), Paragraph("Hình 1. Tờ bản đồ báo cáo tin khu vực trinh sát", "figure")]
    if targets:
        kinds = {t.kind for t in targets}
        frame, columns = "WGS-84", ["Vĩ độ", "Kinh độ"]
        if kinds == {"pixel"}:
            frame, columns = "toạ độ điểm ảnh, ảnh không có toạ độ địa lý", ["Hàng", "Cột"]
        elif kinds == {"local"}:
            frame, columns = "toạ độ của lớp, lớp không khai báo hệ toạ độ", ["Y", "X"]
        elif kinds != {"geo"}:
            frame = "WGS-84; dòng ghi hàng/cột hoặc Y/X: dữ liệu không có toạ độ địa lý"
        blocks.append(Paragraph(f"Bảng 2. Vị trí các {noun} phát hiện ({frame})", "caption"))
        blocks.append(Table(
            ["STT", f"Loại {noun}", *columns, "Độ tin cậy", "Ghi chú"],
            [[str(i), t.type, *t.position, "" if t.confidence is None else f"{t.confidence * 100:.0f}%", t.note]
             for i, t in enumerate(targets, 1)],
            [8, 19, 19, 21, 10, 23], "clcccl"))
    return blocks


def _timeline_blocks(report: Report, section: int, number: int) -> list:
    template = TEMPLATES[report.template]
    blocks: list = []
    if report.timeline:
        blocks.append(Paragraph(f"{section}. Diễn biến trong thời gian giám sát", "heading"))
        first, last = report.timeline[0][0].split()[0], report.timeline[-1][0].split()[0]
        blocks.append(Paragraph(
            f"Từ ngày {first} đến ngày {last} có {len({tuple(r[:2]) for r in report.timeline})} {template.timeline_unit}. Số liệu trong bảng là kết quả phát "
            f"hiện tự động. {template.timeline_text}"
            + (f" {report.timeline_note}" if report.timeline_note else ""), "body"))
        blocks.append(Paragraph(f"Bảng {number}. Kết quả từng {template.timeline_unit}", "caption"))
        blocks.append(Table(list(template.timeline_headers), report.timeline, [19, 15, 12, 9, 11, 9, 25], "clccccl"))
    return blocks


def _source_phrase(source: str) -> str:
    """The source inside "Qua phân tích …": "ảnh PlanetScope 8 kênh", without doubling "ảnh"."""
    source = source.strip().rstrip(".")
    if not source:
        return "ảnh"
    return _lower_first(source) if source.lower().startswith("ảnh") else f"ảnh {source}"


# ----------------------------------------------------------------------- DOCX
_NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
       'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
       'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
       'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
       'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"')
_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
TEXT_WIDTH = 9071  # twips: A4 less 30 mm (left) and 20 mm (right)
_PICTURE_MAX = (5400000, 7200000)  # EMU: 15 cm × 20 cm
_HEAD_WIDTHS = (3871, 5200)
COUNTRY = "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM"
MOTTO = "Độc lập - Tự do - Hạnh phúc"

# style -> (style id, name, paragraph properties, run properties)
_DOCX_STYLES = {
    "title": ("BcTitle", '<w:keepNext/><w:spacing w:before="120" w:after="120"/><w:jc w:val="center"/>',
              '<w:b/><w:sz w:val="32"/><w:szCs w:val="32"/>'),
    "subtitle": ("BcSubtitle", '<w:keepNext/><w:spacing w:before="0" w:after="160"/><w:jc w:val="center"/>', "<w:b/>"),
    "heading": ("Heading1", '<w:keepNext/><w:spacing w:before="160" w:after="80"/><w:outlineLvl w:val="0"/>', "<w:b/>"),
    "body": ("BcBody", '<w:spacing w:before="60" w:after="60"/><w:ind w:firstLine="567"/><w:jc w:val="both"/>', ""),
    "caption": ("BcTableCaption", '<w:keepNext/><w:spacing w:before="160" w:after="60"/><w:jc w:val="center"/>',
                '<w:b/><w:i/><w:sz w:val="26"/><w:szCs w:val="26"/>'),
    "figure": ("BcFigureCaption", '<w:spacing w:before="60" w:after="120"/><w:jc w:val="center"/>',
               '<w:i/><w:sz w:val="26"/><w:szCs w:val="26"/>'),
    "date": ("BcDate", '<w:spacing w:before="160" w:after="60"/><w:jc w:val="right"/>', "<w:i/>"),
    "head": ("BcHead", '<w:spacing w:before="0" w:after="0"/><w:jc w:val="center"/>',
             '<w:sz w:val="24"/><w:szCs w:val="24"/>'),
    "cell": ("BcCell", '<w:spacing w:before="20" w:after="20"/>', '<w:sz w:val="24"/><w:szCs w:val="24"/>'),
}
_STYLE_NAMES = {
    "title": "Tên báo cáo", "subtitle": "Trích yếu", "heading": "heading 1", "body": "Nội dung báo cáo",
    "caption": "Tên bảng", "figure": "Tên hình", "date": "Ngày tháng", "head": "Phần đầu", "cell": "Ô bảng",
}


def _clean(text: str) -> str:
    """Escaped text without the control characters that XML forbids."""
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", text))


def _docx_p(text: str, style: str, ppr: str = "", rpr: str = "") -> str:
    run = f'<w:r>{f"<w:rPr>{rpr}</w:rPr>" if rpr else ""}<w:t xml:space="preserve">{_clean(text)}</w:t></w:r>'
    return f'<w:p><w:pPr><w:pStyle w:val="{_DOCX_STYLES[style][0]}"/>{ppr}</w:pPr>{run if text else ""}</w:p>'


def _docx_rule(indent: int) -> str:
    """The short line under an agency / the motto: a bordered empty paragraph, indented on both sides."""
    return ('<w:p><w:pPr><w:pStyle w:val="BcHead"/><w:pBdr><w:top w:val="single" w:sz="6" w:space="1" '
            f'w:color="000000"/></w:pBdr><w:spacing w:before="30" w:after="0" w:line="120" w:lineRule="exact"/>'
            f'<w:ind w:left="{indent}" w:right="{indent}"/></w:pPr></w:p>')


def _docx_heading(report: Report) -> str:
    left = [_docx_p(report.parent_agency.upper(), "head")] if report.parent_agency else []
    if report.agency:
        left.append(_docx_p(report.agency.upper(), "head", rpr="<w:b/>"))
    left.append(_docx_rule(1200))
    if report.number:
        left.append(_docx_p(f"Số: {report.number}", "head"))
    right = [_docx_p(COUNTRY, "head", rpr="<w:b/>"),
             _docx_p(MOTTO, "head", rpr="<w:b/>"), _docx_rule(1300)]
    cells = "".join(
        f'<w:tc><w:tcPr><w:tcW w:w="{w}" w:type="dxa"/><w:tcMar><w:left w:w="0" w:type="dxa"/>'
        f'<w:right w:w="0" w:type="dxa"/></w:tcMar></w:tcPr>{"".join(cell)}</w:tc>'
        for w, cell in zip(_HEAD_WIDTHS, (left, right)))
    secrecy = _docx_p(report.secrecy, "head", '<w:jc w:val="left"/>', "<w:b/>") if report.secrecy else ""
    return (f'{secrecy}<w:tbl><w:tblPr><w:tblW w:w="{TEXT_WIDTH}" w:type="dxa"/><w:tblLayout w:type="fixed"/></w:tblPr>'
            f'<w:tblGrid>{"".join(f"<w:gridCol w:w={chr(34)}{w}{chr(34)}/>" for w in _HEAD_WIDTHS)}</w:tblGrid>'
            f'<w:tr>{cells}</w:tr></w:tbl>')


def _docx_table(table: Table) -> str:
    widths = [TEXT_WIDTH * p // 100 for p in table.widths]
    widths[-1] += TEXT_WIDTH - sum(widths)
    borders = "".join(f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
                      for side in ("top", "left", "bottom", "right", "insideH", "insideV"))

    def row(values, header=False, bold=False):
        cells = []
        for value, width, align in zip(values, widths, table.aligns):
            shade = '<w:shd w:val="clear" w:color="auto" w:fill="D9E2F3"/>' if header else ""
            center = '<w:jc w:val="center"/>' if header or align == "c" else ""
            cells.append(f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{shade}<w:vAlign w:val="center"/></w:tcPr>'
                         f'{_docx_p(value, "cell", center, "<w:b/>" if header or bold else "")}</w:tc>')
        return (f'<w:tr><w:trPr><w:cantSplit/>{"<w:tblHeader/>" if header else ""}</w:trPr>{"".join(cells)}</w:tr>')

    last = len(table.rows) - 1
    body = "".join(row(r, bold=table.total_row and i == last) for i, r in enumerate(table.rows))
    grid = "".join(f'<w:gridCol w:w="{w}"/>' for w in widths)
    return (f'<w:tbl><w:tblPr><w:tblW w:w="{TEXT_WIDTH}" w:type="dxa"/><w:tblBorders>{borders}</w:tblBorders>'
            '<w:tblLayout w:type="fixed"/><w:tblCellMar><w:left w:w="80" w:type="dxa"/><w:right w:w="80" w:type="dxa"/>'
            f'</w:tblCellMar></w:tblPr><w:tblGrid>{grid}</w:tblGrid>{row(table.headers, header=True)}{body}'
            '</w:tbl>')


def _docx_picture(sheet: QImage, number: int, text: str) -> str:
    """`number`: 1 for the first picture; its relation is rId<number + 1>."""
    scale = min(_PICTURE_MAX[0] / sheet.width(), _PICTURE_MAX[1] / sheet.height())
    cx, cy = int(sheet.width() * scale), int(sheet.height() * scale)
    return (
        '<w:p><w:pPr><w:keepNext/><w:spacing w:before="160" w:after="0"/><w:jc w:val="center"/></w:pPr><w:r><w:drawing>'
        f'<wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{cx}" cy="{cy}"/>'
        f'<wp:docPr id="{number}" name="Hình {number}" descr="{_clean(text).replace(chr(34), "")}"/>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:nvPicPr>'
        f'<pic:cNvPr id="{number}" name="map{number}.png"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill>'
        f'<a:blip r:embed="rId{number + 1}"/><a:stretch>'
        f'<a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/>'
        '</a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic>'
        '</wp:inline></w:drawing></w:r></w:p>')


def write_docx(path: str, report: Report, sheet: QImage | None) -> None:
    pictures: list[QImage] = []
    body = [_docx_heading(report)]
    for block in build_blocks(report):
        if isinstance(block, Paragraph):
            body.append(_docx_p(block.text, block.style))
        elif isinstance(block, Table):
            body.append(_docx_table(block))
        else:
            pictures.append(sheet if block.image is None else block.image)
            body.append(_docx_picture(pictures[-1], len(pictures), block.text))
    # Word needs a paragraph between the last table and the section: a tiny one, not to start a page for it
    end = ('<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="20" w:lineRule="exact"/>'
           '<w:rPr><w:sz w:val="2"/></w:rPr></w:pPr></w:p>')
    document = (f'{_XML}<w:document {_NS}><w:body>{"".join(body)}{end}<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
                '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1701" w:header="567" w:footer="567" '
                'w:gutter="0"/></w:sectPr></w:body></w:document>')
    fonts = '<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:eastAsia="Times New Roman" ' \
            'w:cs="Times New Roman"/>'
    styles = "".join(
        f'<w:style w:type="paragraph" {"" if key == "heading" else "w:customStyle=" + chr(34) + "1" + chr(34)} '
        f'w:styleId="{style_id}"><w:name w:val="{_STYLE_NAMES[key]}"/><w:basedOn w:val="Normal"/><w:qFormat/>'
        f'<w:pPr>{ppr}</w:pPr><w:rPr>{rpr}</w:rPr></w:style>' for key, (style_id, ppr, rpr) in _DOCX_STYLES.items())
    styles = (f'{_XML}<w:styles {_NS}><w:docDefaults><w:rPrDefault><w:rPr>{fonts}<w:sz w:val="28"/><w:szCs w:val="28"/>'
              '<w:lang w:val="vi-VN"/></w:rPr></w:rPrDefault><w:pPrDefault/></w:docDefaults>'
              '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
              f'{styles}</w:styles>')
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    rels = "http://schemas.openxmlformats.org/package/2006/relationships"
    word = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", (
            f'{_XML}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
            f'<Override PartName="/word/document.xml" ContentType="{word}.document.main+xml"/>'
            f'<Override PartName="/word/styles.xml" ContentType="{word}.styles+xml"/></Types>'))
        z.writestr("_rels/.rels", (f'{_XML}<Relationships xmlns="{rels}"><Relationship Id="rId1" '
                                   f'Type="{rel}/officeDocument" Target="word/document.xml"/></Relationships>'))
        z.writestr("word/_rels/document.xml.rels", (
            f'{_XML}<Relationships xmlns="{rels}"><Relationship Id="rId1" Type="{rel}/styles" Target="styles.xml"/>' + "".join(f'<Relationship Id="rId{i + 1}" Type="{rel}/image" Target="media/{_media(i)}"/>'
                      for i in range(1, len(pictures) + 1)) + '</Relationships>'))
        z.writestr("word/document.xml", document)
        z.writestr("word/styles.xml", styles)
        for i, picture in enumerate(pictures, 1):
            z.writestr(f"word/media/{_media(i)}", png_bytes(picture), zipfile.ZIP_STORED)


def _media(number: int) -> str:
    return "map.png" if number == 1 else f"map{number}.png"


# --------------------------------------------------------------- pages (PDF, preview)
# QTextDocument cuts table rows in two at the page breaks, so the pages are laid out here. Lengths are in quarter
# points: whole pixel sizes for every font, and the same layout whatever the output resolution.
U = 4
PAGE = (595 * U, 842 * U)  # A4
MARGINS = (85 * U, 57 * U, 57 * U, 57 * U)  # left, top, right, bottom: as in the DOCX
_WIDTH = PAGE[0] - MARGINS[0] - MARGINS[2]
_BOTTOM = PAGE[1] - MARGINS[3]
# style -> (alignment, points, bold, italic, space before, space after, first line indent)
_PAGE_STYLES = {
    "title": ("c", 16, True, False, 6, 6, 0), "subtitle": ("c", 14, True, False, 0, 8, 0),
    "heading": ("l", 14, True, False, 8, 4, 0), "body": ("j", 14, False, False, 3, 3, 28),
    "caption": ("c", 13, True, True, 8, 3, 0), "figure": ("c", 13, False, True, 3, 6, 0),
    "date": ("r", 14, False, True, 8, 3, 0), "head": ("c", 12, False, False, 0, 0, 0),
    "cell": ("l", 12, False, False, 0, 0, 0),
}
_QT_ALIGN = {"l": Qt.AlignmentFlag.AlignLeft, "c": Qt.AlignmentFlag.AlignHCenter,
             "r": Qt.AlignmentFlag.AlignRight, "j": Qt.AlignmentFlag.AlignJustify}


def _text_block(text: str, style: str, width: float, bold: bool | None = None, align: str = "") -> QTextDocument:
    default_align, points, is_bold, italic, _before, _after, indent = _PAGE_STYLES[style]
    font = QFont("Times New Roman")
    font.setPixelSize(points * U)
    font.setBold(is_bold if bold is None else bold)
    font.setItalic(italic)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    doc = QTextDocument()
    doc.setUseDesignMetrics(True)
    doc.setDefaultFont(font)
    doc.setDocumentMargin(0)
    cursor = QTextCursor(doc)
    fmt = QTextBlockFormat()
    fmt.setAlignment(_QT_ALIGN[align or default_align])
    fmt.setTextIndent(indent * U)
    cursor.setBlockFormat(fmt)
    ink = QTextCharFormat()
    ink.setForeground(QColor("black"))  # not the text colour of the dark theme: the page is white
    cursor.insertText(text, ink)
    doc.setTextWidth(width)
    return doc


class _Pages:
    """Draws the report on a painter in page units; `new_page` is called between two pages."""

    def __init__(self, painter: QPainter, new_page):
        self.p = painter
        self.new_page = new_page
        self.y = MARGINS[1]

    def next_page(self):
        self.new_page()
        self.y = MARGINS[1]

    def at_top(self) -> bool:
        return self.y <= MARGINS[1]

    def _draw(self, doc: QTextDocument, x: float, y: float):
        self.p.save()
        self.p.translate(x, y)
        doc.drawContents(self.p)
        self.p.restore()

    def paragraph(self, text: str, style: str, keep: float = 0):
        """`keep`: height that must still fit under the paragraph (a caption stays with its table)."""
        before, after = (v * U for v in _PAGE_STYLES[style][4:6])
        doc = _text_block(text, style, _WIDTH)
        height = doc.size().height()
        if not self.at_top():
            self.y += before
            if self.y + height + after + keep > _BOTTOM:
                self.next_page()
        if height > _BOTTOM - self.y:  # longer than a page: cut between two lines
            line = doc.firstBlock().layout().lineAt(0).height()
            done = 0.0
            while done < height - 1:
                part = min(height - done, (_BOTTOM - self.y) // line * line)
                self.p.save()
                self.p.setClipRect(QRectF(MARGINS[0] - U, self.y, _WIDTH + 2 * U, part))
                self._draw(doc, MARGINS[0], self.y - done)
                self.p.restore()
                done += part
                self.y += part
                if done < height - 1:
                    self.next_page()
        else:
            self._draw(doc, MARGINS[0], self.y)
            self.y += height
        self.y += after

    def heading(self, report: Report):
        """Secrecy, agencies and number on the left; the country's name and motto on the right."""
        if report.secrecy:
            doc = _text_block(report.secrecy, "head", _WIDTH, bold=True, align="l")
            self._draw(doc, MARGINS[0], self.y)
            self.y += doc.size().height()
        left = _WIDTH * _HEAD_WIDTHS[0] / TEXT_WIDTH
        columns = (
            (MARGINS[0], left, 0.38, [(report.parent_agency.upper(), False), (report.agency.upper(), True)],
             f"Số: {report.number}" if report.number else ""),
            (MARGINS[0] + left, _WIDTH - left, 0.5, [(COUNTRY, True), (MOTTO, True)], ""))
        ends = []
        for x, width, rule, lines, below in columns:
            y = self.y
            for text, bold in lines:
                if text:
                    doc = _text_block(text, "head", width, bold=bold)
                    self._draw(doc, x, y)
                    y += doc.size().height()
            y += 3 * U
            self.p.setPen(QPen(QColor("black"), 0.75 * U))
            self.p.drawLine(QPointF(x + width * (1 - rule) / 2, y), QPointF(x + width * (1 + rule) / 2, y))
            y += 3 * U
            if below:
                doc = _text_block(below, "head", width)
                self._draw(doc, x, y)
                y += doc.size().height()
            ends.append(y)
        self.y = max(ends)

    def table(self, table: Table):
        pad_x, pad_y = 4 * U, 2 * U
        widths = [_WIDTH * w / 100 for w in table.widths]

        def layout(values, header, bold):
            docs = [_text_block(v, "cell", w - 2 * pad_x, bold=header or bold, align="c" if header else a)
                    for v, w, a in zip(values, widths, table.aligns)]
            return docs, max(d.size().height() for d in docs) + 2 * pad_y, header

        def draw(row):
            docs, height, header = row
            x = MARGINS[0]
            for doc, width in zip(docs, widths):
                self.p.setPen(QPen(QColor("black"), 0.5 * U))
                self.p.setBrush(QColor("#D9E2F3") if header else Qt.BrushStyle.NoBrush)
                self.p.drawRect(QRectF(x, self.y, width, height))
                self._draw(doc, x + pad_x, self.y + (height - doc.size().height()) / 2)
                x += width
            self.y += height

        head = layout(table.headers, True, False)
        draw(head)
        last = len(table.rows) - 1
        for i, values in enumerate(table.rows):
            row = layout(values, False, table.total_row and i == last)
            if self.y + row[1] > _BOTTOM:
                self.next_page()
                draw(head)
            draw(row)

    def picture(self, sheet: QImage):
        caption = 26 * U
        width = min(_WIDTH, _PICTURE_MAX[0] / 12700 * U)
        height = width * sheet.height() / sheet.width()
        limit = min(_PICTURE_MAX[1] / 12700 * U, _BOTTOM - MARGINS[1] - caption)
        if height > limit:
            width, height = width * limit / height, limit
        if not self.at_top():
            self.y += 8 * U
            if self.y + height + caption > _BOTTOM:
                self.next_page()
        self.p.drawImage(QRectF(MARGINS[0] + (_WIDTH - width) / 2, self.y, width, height), sheet)
        self.y += height


def _draw_pages(painter: QPainter, new_page, report: Report, sheet: QImage):
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    pages = _Pages(painter, new_page)
    pages.heading(report)
    for block in build_blocks(report):
        if isinstance(block, Paragraph):
            # room for what follows: heading + 2 lines, table caption + header + a row
            pages.paragraph(block.text, block.style, {"heading": 40 * U, "caption": 60 * U}.get(block.style, 0))
        elif isinstance(block, Table):
            pages.table(block)
        else:
            pages.picture(sheet if block.image is None else block.image)


def write_pdf(path: str, report: Report, sheet: QImage) -> None:
    open(path, "ab").close()  # QPdfWriter only warns when the file is locked: raise instead
    writer = QPdfWriter(path)
    writer.setResolution(300)
    writer.setTitle("Báo cáo tin")
    writer.setCreator("vGeoInt")
    writer.setPageLayout(QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Portrait, QMarginsF()))
    painter = QPainter()
    if not painter.begin(writer):
        raise RuntimeError(f"Không ghi được {path}")
    painter.scale(writer.width() / PAGE[0], writer.width() / PAGE[0])
    _draw_pages(painter, writer.newPage, report, sheet)
    painter.end()


def page_images(report: Report, sheet: QImage, width: int = 900) -> list[QImage]:
    """The pages of the PDF as images, for "Xem trước"."""
    scale = width / PAGE[0]
    images: list[QImage] = []
    painter = QPainter()

    def new_page():
        if painter.isActive():
            painter.end()
        image = QImage(width, round(PAGE[1] * scale), QImage.Format.Format_RGB32)
        image.fill(QColor("white"))
        images.append(image)
        painter.begin(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.scale(scale, scale)

    new_page()
    _draw_pages(painter, new_page, report, sheet)
    painter.end()
    return images
