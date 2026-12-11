"""Quick-look window: a scene preview image fetched from a URL (Tải ảnh vệ tinh, not in the C++ app)."""

from qgis.core import QgsNetworkContentFetcher
from qgis.PyQt.QtCore import Qt, QUrl
from qgis.PyQt.QtGui import QPixmap
from qgis.PyQt.QtNetwork import QNetworkReply
from qgis.PyQt.QtWidgets import QDialog, QLabel, QScrollArea, QVBoxLayout

from vgeoint.common.utils import get_icon


class ImagePreviewDialog(QDialog):
    """Downloads the image in the background (QGIS network settings: proxy, timeouts) and shows it."""

    def __init__(self, url: str, title: str, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(f"Ảnh xem nhanh - {title}")
        self.setWindowIcon(get_icon("Earth.svg"))
        self.resize(760, 720)
        self.image_label = QLabel("Đang tải ảnh xem nhanh...", self)
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        scroll.setWidget(self.image_label)
        self.info_label = QLabel(title, self)
        self.info_label.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(scroll, 1)
        layout.addWidget(self.info_label)
        self.pixmap = QPixmap()
        self.fetcher = QgsNetworkContentFetcher()  # kept by self (no parent argument in this binding)
        self.fetcher.finished.connect(self._loaded)
        self.fetcher.fetchContent(QUrl(url))

    def _loaded(self, *_):
        reply = self.fetcher.reply()
        data = reply.readAll() if reply is not None else b""
        # (PyQt6 enums are always truthy: compare with NoError explicitly)
        failed = reply is None or reply.error() != QNetworkReply.NetworkError.NoError
        if failed or not self.pixmap.loadFromData(bytes(data)):
            error = reply.errorString() if reply is not None else ""
            self.image_label.setText(f"Không tải được ảnh xem nhanh.\n{error}")
            return
        self._fit()

    def _fit(self):
        if self.pixmap.isNull():
            return
        area = self.image_label.parentWidget().size()  # the scroll area viewport
        self.image_label.setPixmap(self.pixmap.scaled(area.width() - 4, area.height() - 4,
                                                      Qt.AspectRatioMode.KeepAspectRatio,
                                                      Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()
