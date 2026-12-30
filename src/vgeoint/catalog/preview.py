"""A small picture of the chosen file, beside the results. Not in the C++ app.

Images are read by GDAL in a thread, only as many pixels as are shown, and can be given up: a scene of some GB without
overviews takes a while. Vector files are drawn by QGIS, which does it in threads of its own.
"""

import logging
import threading
from pathlib import Path

import numpy as np
from osgeo import gdal
from qgis.core import QgsMapRendererParallelJob, QgsMapSettings, QgsVectorLayer
from qgis.PyQt.QtCore import QRect, QSize, Qt, QThread, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QImage, QPainter
from qgis.PyQt.QtWidgets import QSizePolicy, QWidget

log = logging.getLogger(__name__)
SIDE = 640  # pixels
LARGEST_VECTOR = 50_000_000  # bytes; opening a text file (GeoJSON, CSV) reads all of it


def _open(path: str):
    """The dataset; the first image of a file that holds several (HDF, NetCDF)."""
    ds = gdal.Open(path)
    if ds is not None and not ds.RasterCount and ds.GetSubDatasets():
        ds = gdal.Open(ds.GetSubDatasets()[0][0])
    return ds if ds is not None and ds.RasterCount else None


def _stretched(values: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """2 - 98 % of the values over the whole range of grey."""
    if not valid.any():
        return np.zeros(values.shape, np.uint8)
    low, high = np.percentile(values[valid], (2, 98))
    if high <= low:
        low, high = low - 1, high + 1
    return (np.clip((np.where(valid, values, low) - low) / (high - low), 0, 1) * 255).astype(np.uint8)


def read_image(ds, cancelled=lambda: False) -> QImage | None:
    """None when it was given up or could not be read."""
    scale = max(ds.RasterXSize, ds.RasterYSize) / SIDE
    width, height = (max(1, round(n / max(scale, 1))) for n in (ds.RasterXSize, ds.RasterYSize))
    bands = [ds.GetRasterBand(i + 1) for i in range(ds.RasterCount)]
    colors = {b.GetColorInterpretation(): b for b in reversed(bands)}
    rgb = [colors.get(c) for c in (gdal.GCI_RedBand, gdal.GCI_GreenBand, gdal.GCI_BlueBand)]
    alpha = colors.get(gdal.GCI_AlphaBand)
    if any(band is None for band in rgb):  # `in` compares, which a Band takes for arithmetic
        rgb = bands[:3] if len([b for b in bands if b is not alpha]) >= 3 else bands[:1]

    def read(band):
        return band.ReadAsArray(buf_xsize=width, buf_ysize=height, callback=lambda *_: 0 if cancelled() else 1)

    shown = np.full((height, width), True)
    channels = []
    palette = rgb[0].GetColorTable() if len(rgb) == 1 else None
    for band in rgb:
        values = read(band)
        if values is None or cancelled():
            return None
        if np.iscomplexobj(values):  # radar
            values = np.abs(values)
        nodata = band.GetNoDataValue()
        valid = np.isfinite(values)
        if nodata is not None:
            valid &= values != nodata
        shown &= valid
        if palette is not None:
            table = np.array([palette.GetColorEntry(i) for i in range(palette.GetCount())], np.uint8)
            channels = list(np.moveaxis(table[np.clip(values, 0, len(table) - 1).astype(int)][..., :3], -1, 0))
        elif len(rgb) == 3 and band.DataType == gdal.GDT_Byte:  # a picture: as it is
            channels.append(values)
        else:
            channels.append(_stretched(values.astype(float), valid))
    if len(channels) == 1:
        channels *= 3
    opacity = np.where(shown, 255, 0).astype(np.uint8)
    if alpha is not None:
        values = read(alpha)
        if values is None:
            return None
        opacity[values == 0] = 0
    pixels = np.dstack([*channels, opacity]).astype(np.uint8).copy()
    return QImage(pixels.tobytes(), width, height, width * 4, QImage.Format.Format_RGBA8888).copy()


class ImageReader(QThread):
    """read: the image (null when it is no raster file) and what to say about it."""

    read = pyqtSignal(str, QImage, str)
    running: set["ImageReader"] = set()  # a thread must not be deleted before its end

    def __init__(self, path: str):
        super().__init__()
        self.path = path
        self._cancelled = threading.Event()
        self.running.add(self)
        self.finished.connect(lambda *_: self.running.discard(self))

    def cancel(self):
        self._cancelled.set()

    def run(self):
        image, about = QImage(), ""
        try:
            if not Path(self.path).exists():
                about = "Ảnh không còn ở chỗ cũ."
            elif (ds := _open(self.path)) is not None:
                image = read_image(ds, self._cancelled.is_set) or QImage()
                about = f"{ds.RasterXSize} × {ds.RasterYSize} điểm ảnh, {ds.RasterCount} kênh"
                if image.isNull():
                    about = "Không đọc được ảnh."
        except Exception:  # a broken file must not end the app
            log.exception("Preview of %s", self.path)
            image, about = QImage(), "Không đọc được ảnh."
        if not self._cancelled.is_set():
            self.read.emit(self.path, image, about)


class ImagePreview(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.path, self.text, self.image = "", "", QImage()
        self.reader: ImageReader | None = None
        self.job = self.layer = None
        self.timer = QTimer(self)  # going down the table with the arrow keys reads only the last one
        self.timer.setSingleShot(True)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self._read)
        self.show_file("")

    def sizeHint(self) -> QSize:
        return QSize(260, 180)

    def show_file(self, path: str):
        if path and path == self.path:
            return
        self._give_up()
        self.path = path
        self._show(QImage(), "Đang đọc ảnh..." if path else "Chọn một ảnh để xem trước.")
        if path:
            self.timer.start()

    def _show(self, image: QImage, text: str):
        self.image, self.text = image, text
        self.update()

    def _give_up(self):
        self.timer.stop()
        if self.reader is not None:
            self.reader.cancel()
            self.reader = None
        if self.job is not None:
            self.job.cancelWithoutBlocking()

    def _read(self, *_):
        self.reader = ImageReader(self.path)
        self.reader.read.connect(self._image_read)
        self.reader.start()

    def _image_read(self, path: str, image: QImage, about: str):
        if path != self.path:
            return
        self.reader = None
        if about:
            self._show(image, about)
        else:
            self._draw_vector(path)

    def _draw_vector(self, path: str):
        if Path(path).stat().st_size > LARGEST_VECTOR:
            self._show(QImage(), "File lớn, không xem trước.")
            return
        if self.job is not None:  # the one given up may still be stopping
            self.job.cancel()
        layer = QgsVectorLayer(path)
        if not layer.isValid():
            self._show(QImage(), "Không xem trước được file này.")
            return
        extent = layer.extent()
        extent.grow(max(extent.width(), extent.height()) * 0.05 or 0.01)  # one point has no size
        settings = QgsMapSettings()
        settings.setLayers([layer])
        settings.setDestinationCrs(layer.crs())
        settings.setBackgroundColor(QColor(Qt.GlobalColor.white))
        settings.setOutputSize(QSize(SIDE, SIDE * 3 // 4))
        settings.setExtent(extent)
        self.layer, self.job = layer, QgsMapRendererParallelJob(settings)
        about = f"{layer.featureCount()} đối tượng"
        self.job.finished.connect(lambda *_, j=self.job: self._vector_drawn(j, path, about))
        self.job.start()

    def _vector_drawn(self, job, path: str, about: str):
        if job is self.job:
            if path == self.path:
                self._show(job.renderedImage(), about)
            self.job = self.layer = None

    def paintEvent(self, _event):
        painter = QPainter(self)
        area = self.rect()
        if not self.image.isNull():
            line = painter.fontMetrics().height() + 4
            space = area.adjusted(0, 0, 0, -line)
            size = self.image.size().scaled(space.size(), Qt.AspectRatioMode.KeepAspectRatio)
            place = QRect(space.topLeft(), size)
            place.moveCenter(space.center())
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(place, self.image)
            area.setTop(space.bottom() + 1)
        painter.drawText(area, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.text)

    def shutdown(self):
        """Before the window closes."""
        self._give_up()
        if self.job is not None:
            self.job.cancel()
        for reader in list(ImageReader.running):
            reader.wait(10000)
