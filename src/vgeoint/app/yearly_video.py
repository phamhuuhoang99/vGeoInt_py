"""Video of Diễn biến khu vực qua nhiều năm: the image of each year with the year written on it. Not in the C++ app."""

import os
import shutil
import tempfile

import numpy as np
from qgis.core import QgsBilinearRasterResampler, QgsRasterLayer, QgsRectangle
from qgis.PyQt.QtCore import QRectF, QSize, Qt
from qgis.PyQt.QtGui import QColor, QFont, QImage, QPainter

LONG_SIDE = 1920  # pixels
BAND = 90  # under the image: name of the region, source, scale
FPS, HOLD, FADE, END = 25, 38, 8, 40  # pictures a second; of a year; between two years; more of the last year


def _font(pixels: int, bold: bool = False) -> QFont:
    font = QFont("Tahoma")
    font.setPixelSize(pixels)
    font.setBold(bold)
    return font


def frame_of(p: dict, name: str, extent: QgsRectangle, crs) -> QImage:
    """The image of a year (a row of summary.json) on `extent`."""
    from vgeoint.app import intel_report as rep
    from vgeoint.app.report_sections import _scale_bar

    ratio = extent.height() / extent.width()
    wide, high = (LONG_SIDE, LONG_SIDE * ratio) if ratio <= 1080 / LONG_SIDE else (1080 / ratio, 1080)
    size = QSize(max(640, round(wide / 2) * 2), max(200, round(high / 2) * 2))  # the codec wants even numbers
    layer = QgsRasterLayer(p["picture"], "nam", "gdal")
    layer.resampleFilter().setZoomedInResampler(QgsBilinearRasterResampler())
    image = QImage(size.width(), size.height() + BAND, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.drawImage(0, 0, rep._render_layers([layer], extent, crs, size, 96))
    plate = QRectF(24, 24, 270, 142)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(20, 24, 32, 200))
    painter.drawRoundedRect(plate, 8, 8)
    painter.setPen(QColor("white"))
    painter.setFont(_font(84, True))
    painter.drawText(plate.adjusted(0, 4, 0, -38), Qt.AlignmentFlag.AlignCenter, str(p["year"]))
    painter.setFont(_font(26))
    painter.drawText(plate.adjusted(0, 98, 0, -6), Qt.AlignmentFlag.AlignCenter, p["time"].split()[0])
    area = QRectF(0, size.height(), size.width(), BAND)
    painter.setPen(QColor("black"))
    painter.setFont(_font(28, True))
    painter.drawText(area.adjusted(24, 10, -540, -44), Qt.AlignmentFlag.AlignVCenter, name or "Diễn biến khu vực qua các năm")
    painter.setFont(_font(22))
    painter.drawText(area.adjusted(24, 46, -540, -8), Qt.AlignmentFlag.AlignVCenter, "Ảnh vệ tinh Sentinel-2 (Copernicus)")
    _scale_bar(painter, QRectF(0, 0, size.width() - 16, size.height()), size.height() + 4, extent, crs)
    painter.end()
    return image


def _array(image: QImage) -> np.ndarray:
    image = image.convertToFormat(QImage.Format.Format_BGR888)
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    rows = np.frombuffer(bits, np.uint8).reshape(image.height(), image.bytesPerLine())
    return rows[:, :image.width() * 3].reshape(image.height(), image.width(), 3).copy()


def write_video(path: str, frames: list[QImage]):
    """MP4 (H.264, which Windows, phones and PowerPoint play). Raises OSError when it cannot be written."""
    import cv2

    pictures = [_array(f) for f in frames]
    size = pictures[0].shape[1::-1]
    # OpenCV may not take a path with Vietnamese letters: written elsewhere, then moved
    handle, temporary = tempfile.mkstemp(suffix=".mp4")
    os.close(handle)
    try:
        # On the processor: no work for the graphics card
        # FFmpeg first: the encoder of Windows (MSMF) makes files twenty times as large
        for backend, codec in ((cv2.CAP_FFMPEG, "avc1"), (cv2.CAP_MSMF, "avc1"), (cv2.CAP_FFMPEG, "mp4v")):
            writer = cv2.VideoWriter(temporary, backend, cv2.VideoWriter_fourcc(*codec), FPS, size,
                                     [cv2.VIDEOWRITER_PROP_HW_ACCELERATION, cv2.VIDEO_ACCELERATION_NONE])
            if writer.isOpened():
                break
        else:
            raise OSError("máy này không có bộ mã hóa video MP4")
        for n, picture in enumerate(pictures):
            for _ in range(HOLD + (END if n == len(pictures) - 1 else 0)):
                writer.write(picture)
            if n + 1 < len(pictures):
                for k in range(1, FADE + 1):
                    share = k / (FADE + 1)
                    writer.write(cv2.addWeighted(picture, 1 - share, pictures[n + 1], share, 0))
        writer.release()
        if not os.path.getsize(temporary):
            raise OSError("không ghi được video")
        shutil.move(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
