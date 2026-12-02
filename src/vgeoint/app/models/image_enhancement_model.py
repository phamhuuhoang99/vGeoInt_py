"""Port of ImageEnhancementModel.cpp — histogram stretches and brightness/contrast steps."""

from qgis.core import Qgis, QgsApplication, QgsContrastEnhancement, QgsRasterLayer, QgsRectangle
from qgis.PyQt.QtCore import Qt

from vgeoint.common.utils import message_timeout

TITLE = "Tăng cường chất lượng ảnh"
Limit = Qgis.RasterRangeLimit


class ImageEnhancementModel:
    def __init__(self, main_window):
        self.main_window = main_window

    def local_cumulative_cut_stretch(self):
        self.histogram_stretch(True, Limit.CumulativeCut)

    def full_cumulative_cut_stretch(self):
        self.histogram_stretch(False, Limit.CumulativeCut)

    def local_std_dev_stretch(self):
        self.histogram_stretch(True, Limit.StdDev)

    def full_std_dev_stretch(self):
        self.histogram_stretch(False, Limit.StdDev)

    def local_histogram_stretch(self):
        self.histogram_stretch(True, Limit.MinimumMaximum)

    def full_histogram_stretch(self):
        self.histogram_stretch(False, Limit.MinimumMaximum)

    @staticmethod
    def _step(sign: int) -> int:
        shift = QgsApplication.keyboardModifiers() == Qt.KeyboardModifier.ShiftModifier
        return sign * (10 if shift else 1)

    def increase_brightness(self):
        self.adjust_brightness_contrast(self._step(1), True)

    def decrease_brightness(self):
        self.adjust_brightness_contrast(self._step(-1), True)

    def increase_contrast(self):
        self.adjust_brightness_contrast(self._step(1), False)

    def decrease_contrast(self):
        self.adjust_brightness_contrast(self._step(-1), False)

    def _warn(self, text: str):
        self.main_window.message_bar.pushMessage(TITLE, text, Qgis.MessageLevel.Warning, message_timeout())

    def histogram_stretch(self, visible_area_only: bool, limits: Qgis.RasterRangeLimit):
        layer = self.main_window.layer_tree_view.currentLayer()
        if layer is None:
            self._warn("Không có layer nào được chọn")
            return
        if not isinstance(layer, QgsRasterLayer):
            self._warn("Layer được chọn không phải là raster")
            return

        rectangle = QgsRectangle()
        if visible_area_only:
            canvas = self.main_window.map_canvas
            rectangle = canvas.mapSettings().outputExtentToLayerExtent(layer, canvas.extent())

        layer.setContrastEnhancement(
            QgsContrastEnhancement.ContrastEnhancementAlgorithm.StretchToMinimumMaximum, limits, rectangle
        )
        layer.triggerRepaint()

    def adjust_brightness_contrast(self, delta: int, update_brightness: bool):
        for layer in self.main_window.layer_tree_view.selectedLayers():
            if not isinstance(layer, QgsRasterLayer):
                self._warn("Layer được chọn không phải là raster")
                return
            f = layer.brightnessFilter()
            if update_brightness:
                f.setBrightness(f.brightness() + delta)
            else:
                f.setContrast(f.contrast() + delta)
            layer.triggerRepaint()
