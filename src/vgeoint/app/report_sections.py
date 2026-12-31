"""What the terrain tools (Đường cơ động, Nhiều điểm đứng chân, Phân tích địa hình) put into the Báo cáo tin. Not in the
C++ app.

A tool keeps the text and the tables of its result, as JSON, on its result layer (`attach`): the report finds them on the
map, also after the tool was closed or the project opened again, and they go away with the layer. The figures are drawn
when the report is made. Online basemaps may not be printed, so a figure has the picture of heights, water and roads that
the scripts write (`terrain.write_background`), or the layers of the result.
"""

import json
import os
from dataclasses import dataclass, field

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsDistanceArea,
    QgsFillSymbol,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QPointF, QRectF, QSizeF, Qt
from qgis.PyQt.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPen

PROPERTY = "vgeoint/report"
MOST_ROWS = 30
FIGURE_WIDTH = 2000  # pixels, 15 cm in the report
FIGURE_DPI = 300  # so that signs and labels keep their size there
SIGN, LINE = 60, 48  # pixels, in the legend
BAR = 500  # the longest scale bar


SIGNS = {  # corners, as QGIS draws the signs of these names
    "triangle": [(0, -15), (15, 13), (-15, 13)],
    "diamond": [(0, -16), (16, 0), (0, 16), (-16, 0)],
    "pentagon": [(0, -15), (15, -4), (9, 13), (-9, 13), (-15, -4)],
    "hexagon": [(0, -15), (13, -7), (13, 7), (0, 15), (-13, 7), (-13, -7)],
    "star": [(0, -17), (4, -6), (16, -5), (7, 2), (10, 14), (0, 7), (-10, 14), (-7, 2), (-16, -5), (-4, -6)],
    "cross_fill": [(-5, -15), (5, -15), (5, -5), (15, -5), (15, 5), (5, 5), (5, 15), (-5, 15), (-5, 5), (-15, 5), (-15, -5), (-5, -5)],
}


@dataclass
class Section:
    key: str
    name: str  # in the list of the report dialog
    heading: str
    source: str
    paragraphs: list[str]
    tables: list[dict] = field(default_factory=list)  # caption, headers, rows, widths, aligns
    figures: list[dict] = field(default_factory=list)  # caption, title, layers, background, extent, legend; or profile; or pair; or grid
    images: list[tuple[str, QImage]] = field(default_factory=list)  # (caption, picture), filled by draw()


def attach(layer, section: dict):
    layer.setCustomProperty(PROPERTY, json.dumps(section, ensure_ascii=False))


def of_a_tool(layer) -> bool:
    """A result layer of these tools: neither an image nor detected targets."""
    return any(layer.customProperty(f"vgeoint/{name}") for name in ("route", "posts", "terrain", "landing", "accuracy", "targets",
                                                                "bases", "unit_list", "infrastructure", "impact", "critical",
                                                                "similar", "ground_change"))


def on_map() -> list[Section]:
    """In the order of the layer panel, each result once."""
    project = QgsProject.instance()
    layers = [n.layer() for n in project.layerTreeRoot().findLayers() if n.layer() is not None]
    layers += [lyr for lyr in project.mapLayers().values() if lyr not in layers]
    found: dict[str, Section] = {}
    for layer in layers:
        text = layer.customProperty(PROPERTY)
        if text:
            try:
                section = Section(**json.loads(text))
            except (TypeError, ValueError):  # of another version of the app
                continue
            found.setdefault(section.key, section)
    return list(found.values())


def thinned(values, most: int = 400) -> list:
    """At most about `most` values, the last one included; None for what is not a number."""
    values = [None if v != v else round(float(v), 2) for v in values]
    step = max(1, -(-len(values) // most))
    return values[::step] + (values[-1:] if (len(values) - 1) % step else [])


# -------------------------------------------------------------------- figures
def draw(section: Section, lines: list[str]) -> Section:
    """`lines`: under the title of the maps."""
    section.images = [(f["caption"], _profile(f["profile"]) if "profile" in f else pair_picture(f) if "pair" in f else
                       grid_picture(f) if "grid" in f else _map(f, lines)) for f in section.figures]
    return section


def _mercator(extent: list) -> tuple[QgsRectangle, QgsCoordinateReferenceSystem]:
    crs = QgsCoordinateReferenceSystem("EPSG:3857")
    box = QgsRectangle(*extent)
    try:
        box = QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:4326"), crs,
                                     QgsProject.instance()).transformBoundingBox(box)
    except QgsCsException:
        pass
    return box, crs


def pair_picture(figure: dict) -> QImage:
    """So sánh ảnh trước/sau: the same place on two images, side by side, with the scale under them."""
    from vgeoint.app.intel_report import map_frame

    project, gap = QgsProject.instance(), 24
    box, crs = _mercator(figure["extent"])
    results = [project.mapLayer(i) for i in figure["layers"] if project.mapLayer(i) is not None]
    halves = []
    for side, layer, name in zip(("Trước", "Sau"), map(project.mapLayer, figure["pair"]), figure["names"]):
        layers = results + ([layer] if layer is not None else [])
        halves.append(map_frame(f"{side}: {name}", [], layers, box, crs, (FIGURE_WIDTH - gap) // 2, 200))
    # Titles of one or two lines: the maps are at the same height
    top = max(frame.top() for _, frame, _ in halves)
    _, frame, extent = halves[0]
    whole = QImage(FIGURE_WIDTH, int(top + frame.height() + 14 + 80), QImage.Format.Format_RGB32)
    whole.fill(QColor("white"))
    p = QPainter(whole)
    for i, (image, frame, _) in enumerate(halves):
        x = i * (image.width() + gap)
        p.drawImage(QPointF(x, top - frame.top()), image)
        p.setPen(QPen(QColor("black"), 2))
        p.drawRect(frame.translated(x, top - frame.top()))
    last = QRectF(frame.left() + image.width() + gap, top, frame.width(), frame.height())
    _scale_bar(p, last, last.bottom() + 14, extent, crs)
    p.end()
    return whole


def grid_picture(figure: dict) -> QImage:
    """Diễn biến khu vực qua nhiều năm: the same place on several images, three in a row, with the scale under them.
    A cell can have an extent of its own, of the same size (Sổ mục tiêu: a target that moved)."""
    from vgeoint.app.intel_report import map_frame

    gap, cells = 16, figure["grid"]
    columns = 2 if len(cells) in (2, 4) else min(3, len(cells))
    box, crs = _mercator(figure["extent"])
    drawn = [map_frame(title, [], [QgsRasterLayer(path, "anh", "gdal")] if os.path.isfile(path) else [],
                       _mercator(own[0])[0] if own else box, crs, (FIGURE_WIDTH - gap * (columns - 1)) // columns, 150)
             for title, path, *own in cells]
    image, frame, extent = drawn[0]
    height = max(i.height() for i, *_ in drawn) + gap
    rows = -(-len(drawn) // columns)
    whole = QImage(FIGURE_WIDTH, int(rows * height + 80), QImage.Format.Format_RGB32)
    whole.fill(QColor("white"))
    p = QPainter(whole)
    p.setPen(QPen(QColor("black"), 2))
    for n, (image, frame, _) in enumerate(drawn):
        corner = QPointF(n % columns * (image.width() + gap), n // columns * height)
        p.drawImage(corner, image)
        p.drawRect(frame.translated(corner))
    # The scale is that of one of the images
    _scale_bar(p, QRectF(FIGURE_WIDTH - frame.width() - 2, 0, frame.width(), frame.height()), rows * height, extent, crs, 300)
    p.end()
    return whole


def _profile(profile: dict) -> QImage:
    from vgeoint.app.dialogs.terrain import ProfileChart

    import numpy as np

    chart = ProfileChart()
    chart.set_profile(np.array(profile["distances"], float), np.array(profile["heights"], float))
    # Few pixels made larger, so that the figures on the axes can be read on the page
    image = QImage(FIGURE_WIDTH, FIGURE_WIDTH * 2 // 5, QImage.Format.Format_RGB32)
    p = QPainter(image)
    scale = FIGURE_WIDTH / 620
    p.scale(scale, scale)
    chart.draw(p, QRectF(0, 0, 620, image.height() / scale), QColor("white"), QColor("black"))
    p.end()
    chart.deleteLater()
    return image


def _map(figure: dict, lines: list[str]) -> QImage:
    from vgeoint.app.intel_report import map_frame

    project = QgsProject.instance()
    order = [n.layerId() for n in project.layerTreeRoot().findLayers()]
    ids = sorted((i for i in figure["layers"] if project.mapLayer(i) is not None),
                 key=lambda i: order.index(i) if i in order else -1)
    layers = [project.mapLayer(i) for i in ids]
    for result in figure.get("results", []):  # of files that are not on the map
        layer = QgsVectorLayer(result["source"], "ket qua", "ogr")
        if layer.isValid():
            layer.setSubsetString(result["filter"])
            layer.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(result["symbol"])))
            layers.append(layer)
    path = figure.get("background") or ""
    if path and os.path.isfile(path):
        layers.append(QgsRasterLayer(path, "nen", "gdal"))
    box, crs = _mercator(figure["extent"])
    box = box.buffered(max(box.width(), box.height(), 200) * 0.08)
    image, frame, extent = map_frame(figure["title"], lines, layers, box, crs, FIGURE_WIDTH, FIGURE_DPI)
    # The legend and the scale are under the map, where they hide nothing
    rows = figure.get("legend", [])
    places, height = _legend_places(rows, frame.width() - BAR - 60)
    top = frame.bottom() + 14
    whole = QImage(image.width(), int(top + max(height, 80)) + 6, image.format())
    whole.fill(QColor("white"))
    p = QPainter(whole)
    p.drawImage(QRectF(image.rect()), image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor("black"), 2))
    p.drawRect(frame)
    p.setBrush(Qt.BrushStyle.NoBrush)
    _legend(p, QPointF(frame.left() + 8, top), rows, places)
    if not figure.get("pixel"):  # an image without a position has no metres
        _scale_bar(p, frame, top, extent, crs)
    p.end()
    return whole


def _font() -> QFont:
    font = QFont("Tahoma")
    font.setPixelSize(32)
    return font


def _legend_places(rows: list, width: float) -> tuple[list[QPointF], float]:
    """(left top corner of each sign, height of all): side by side, in as many lines as it takes."""
    metrics, places, x, y = QFontMetricsF(_font()), [], 0.0, 0.0
    for *_, text in rows:
        wide = SIGN + 14 + metrics.horizontalAdvance(text) + 44
        if x and x + wide > width:
            x, y = 0.0, y + LINE
        places.append(QPointF(x, y))
        x += wide
    return places, y + LINE


def _legend(p: QPainter, corner: QPointF, rows: list, places: list[QPointF]):
    """`rows`: [color, "line" / "area" / "circle" / "square" / one of SIGNS, text]."""
    p.setFont(_font())
    for (color, kind, text), place in zip(rows, places):
        area = QRectF(corner + place, QSizeF(SIGN, LINE))
        c = area.center()
        p.setPen(QPen(QColor(color), 12) if kind == "line" else QPen(QColor("#555555"), 1.5))
        p.setBrush(QColor(color))
        if kind == "line":
            p.drawLine(QPointF(area.left() + 6, c.y()), QPointF(area.right() - 6, c.y()))
        elif kind == "area":
            p.drawRect(area.adjusted(4, 8, -4, -8))
        elif kind == "circle":
            p.drawEllipse(c, 13, 13)
        elif kind == "square":
            p.drawRect(QRectF(c.x() - 13, c.y() - 13, 26, 26))
        else:
            p.drawPolygon([QPointF(c.x() + x, c.y() + y) for x, y in SIGNS[kind]])
        p.setPen(QColor("black"))
        p.drawText(QRectF(area.right() + 14, area.top(), 2000, LINE), Qt.AlignmentFlag.AlignVCenter, text)


def _scale_bar(p: QPainter, frame: QRectF, top: float, extent: QgsRectangle, crs, most: int = BAR):
    from vgeoint.app.dialogs.terrain import nice_step, number

    measure = QgsDistanceArea()
    measure.setSourceCrs(crs, QgsProject.instance().transformContext())
    measure.setEllipsoid("EPSG:7030")  # WGS 84
    y = extent.center().y()
    metres = measure.measureLine(QgsPointXY(extent.xMinimum(), y), QgsPointXY(extent.xMaximum(), y))
    if not metres > 0:
        return
    longest = metres * most / frame.width()
    length = max(n for n in (nice_step(longest, k) for k in (1, 2, 5, 10)) if n <= longest)
    width = frame.width() * length / metres
    text = f"{number(length / 1000)} km" if length >= 1000 else f"{number(length)} m"
    box = QRectF(frame.right() - 8 - width, top, width, 74)
    p.setPen(QColor("black"))
    p.setFont(_font())
    p.drawText(QRectF(box.left(), box.top() + 2, box.width(), 42), Qt.AlignmentFlag.AlignCenter, text)
    p.setPen(QPen(QColor("black"), 5))
    left, right, base = box.left(), box.right(), box.bottom() - 16
    p.drawLine(QPointF(left, base), QPointF(right, base))
    for x in (left, right):
        p.drawLine(QPointF(x, base - 12), QPointF(x, base))
