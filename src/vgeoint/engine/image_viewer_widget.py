"""Port of ImageViewerWidget.cpp."""

from qgis.PyQt.QtCore import QRectF, Qt
from qgis.PyQt.QtGui import QImage, QPixmap
from qgis.PyQt.QtWidgets import QGraphicsScene, QGraphicsView


class ImageViewerWidget(QGraphicsView):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._fitted = True
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.m_scene = QGraphicsScene(self)
        self.m_scene.setBackgroundBrush(Qt.GlobalColor.black)
        self.setScene(self.m_scene)

    def set_image(self, image: QImage):
        self.m_scene.clear()
        item = self.m_scene.addPixmap(QPixmap.fromImage(image))
        item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.setSceneRect(QRectF(0, 0, image.width(), image.height()))
        self.fit()

    def fit(self, *_):
        """The whole image, also after the window has another size, until it is zoomed."""
        self._fitted = True
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def zoom(self, factor: float):
        self._fitted = False
        self.scale(factor, factor)

    def wheelEvent(self, event):
        if event.angleDelta().y():
            self.zoom(1.25 if event.angleDelta().y() > 0 else 0.8)

    def mouseDoubleClickEvent(self, event):
        self.fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._fitted:
            self.fit()
