"""Small images of places for a table, from the online satellite basemap, with the outline of each place. Not in the C++ app.
Only to be looked at, as the basemap itself: they stay in memory and go into no file or report."""

import math

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, QObject, QPointF, QSize, Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor, QImage, QPainter, QPen, QPolygonF

from vgeoint.app.basemaps import basemap_layer

SIZE = QSize(480, 320)
LEAST = 300  # metres of ground across an image, at least
ROOM = 1.5  # around the outline
AT_ONCE = 3  # images drawn
YELLOW = QColor("#ffeb00")


def outline_of(wkt: str, lon: float, lat: float) -> QgsGeometry:
    """In the projection of the basemap; the point where nothing more is known."""
    shape = QgsGeometry.fromWkt(wkt) if wkt else QgsGeometry()
    if shape.isNull() or shape.isEmpty():
        shape = QgsGeometry.fromPointXY(QgsPointXY(lon, lat))
    shape.transform(QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:4326"), QgsCoordinateReferenceSystem("EPSG:3857"),
                                           QgsProject.instance()))
    return shape


def window_of(shape: QgsGeometry, lat: float) -> QgsRectangle:
    """The ground that the image shows, with the proportions of SIZE."""
    box, across = shape.boundingBox(), SIZE.width() / SIZE.height()
    width = max(LEAST / math.cos(math.radians(lat)), ROOM * box.width(), ROOM * box.height() * across)
    middle = box.center()
    return QgsRectangle(middle.x() - width / 2, middle.y() - width / across / 2, middle.x() + width / 2, middle.y() + width / across / 2)


def draw_outline(image: QImage, shape: QgsGeometry, window: QgsRectangle):
    scale = image.width() / window.width()

    def line(points):
        return QPolygonF([QPointF((p.x() - window.xMinimum()) * scale, (window.yMaximum() - p.y()) * scale) for p in points])

    kind, lines = QgsWkbTypes.geometryType(shape.wkbType()), []
    if kind == QgsWkbTypes.GeometryType.PolygonGeometry:
        lines = [line(ring) for part in (shape.asMultiPolygon() if shape.isMultipart() else [shape.asPolygon()]) for ring in part]
    elif kind == QgsWkbTypes.GeometryType.LineGeometry:
        lines = [line(part) for part in (shape.asMultiPolyline() if shape.isMultipart() else [shape.asPolyline()])]
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    for color, width in ((QColor(0, 0, 0, 170), 6), (YELLOW, 3)):
        painter.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        for points in lines:
            painter.drawPolyline(points)
        if not lines:
            painter.drawEllipse(QPointF(image.width() / 2, image.height() / 2), 24, 24)
    painter.end()


def as_html(image: QImage) -> str:
    """For a tooltip, without a file."""
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "JPG", 88)
    return f'<img src="data:image/jpeg;base64,{bytes(data.toBase64()).decode()}">'


class GroundPictures(QObject):
    """Images are asked for with want() and come one by one with `ready` (key); they are then in `images`, None where none came."""
    ready = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.images: dict[object, QImage | None] = {}
        self._layer = None
        self._waiting: list[tuple] = []  # key, wkt, lon, lat
        self._jobs: dict[object, tuple] = {}  # key -> job, shape

    def want(self, places: list[tuple]):
        """[(key, wkt, lon, lat)], in this order; what was asked for before and has not begun is dropped."""
        self._waiting = [p for p in places if p[0] not in self.images and p[0] not in self._jobs]
        self._next()

    def stop(self):
        self._waiting = []
        jobs, self._jobs = self._jobs, {}
        for job, _ in jobs.values():
            job.finished.connect(job.deleteLater)
            job.cancelWithoutBlocking()

    def forget(self):
        self.stop()
        self.images = {}

    def _next(self):
        while self._waiting and len(self._jobs) < AT_ONCE:
            key, wkt, lon, lat = self._waiting.pop(0)
            if self._layer is None:
                self._layer = basemap_layer("esri_imagery")
            try:
                shape = outline_of(wkt, lon, lat)
            except QgsCsException:
                self.images[key] = None
                continue
            settings = QgsMapSettings()
            settings.setLayers([self._layer])
            settings.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
            settings.setOutputSize(SIZE)
            settings.setExtent(window_of(shape, lat))
            settings.setBackgroundColor(QColor(0, 0, 0, 0))
            job = QgsMapRendererParallelJob(settings)
            job.setParent(self)
            self._jobs[key] = (job, shape)
            job.finished.connect(lambda *_, key=key, job=job: self._drawn(key, job))
            job.start()

    def _drawn(self, key, job):
        if self._jobs.get(key, (None,))[0] is not job:
            return  # stopped
        _, shape = self._jobs.pop(key)
        image = job.renderedImage()
        spots = [image.pixelColor(x, y).alpha() for x in range(20, SIZE.width(), 40) for y in range(20, SIZE.height(), 40)]
        if sum(a > 0 for a in spots) < len(spots) / 2:
            image = None  # no network
        else:
            image = image.convertToFormat(QImage.Format.Format_RGB32)
            draw_outline(image, shape, job.mapSettings().visibleExtent())
        job.deleteLater()
        self.images[key] = image
        self.ready.emit(key)
        self._next()
