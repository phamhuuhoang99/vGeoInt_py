"""Port of BrightnessContrastDialog.cpp.

Changes from the C++ dialog: live preview while dragging (Cancel restores the values the layer had),
contrast limited to the -100..100 range of QgsBrightnessContrastFilter, a gamma control, the project is
marked modified on apply, and hidden raster layers are listed too.
"""

import math

from qgis.core import QgsProject, QgsRasterLayer
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import QDialog, QDoubleSpinBox, QLabel, QPushButton, QSlider

from vgeoint.app.dialogs.color_composite import fill_raster_layer_combo
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import get_icon

Ui_BrightnessContrastDialog = load_ui_class("app", "BrightnessContrastDialog")

CONTRAST_RANGE = (-100, 100)  # QgsBrightnessContrastFilter clamps the contrast to this range
GAMMA_RANGE = (0.1, 10.0)
GAMMA_STEPS = 100  # slider -100..100 -> gamma 10^(v/100) = 0.1..10


def gamma_to_slider(gamma: float) -> int:
    return round(math.log10(min(max(gamma, GAMMA_RANGE[0]), GAMMA_RANGE[1])) * GAMMA_STEPS)


def slider_to_gamma(value: int) -> float:
    return round(10 ** (value / GAMMA_STEPS), 2)


class BrightnessContrastDialog(QDialog, Ui_BrightnessContrastDialog):
    complete = pyqtSignal()

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent)
        self.setupUi(self)
        self.setModal(True)
        self.setWindowIcon(self.get_icon())
        self.setWindowTitle(self.vn_name())
        self.map_canvas = map_canvas
        self.layer_tree_view = layer_tree_view
        self.raster_layers: list[QgsRasterLayer] = []
        self.output_files: list[str] = []
        self._committed: dict[str, tuple[int, int, float]] = {}  # layer id -> values to restore on cancel
        self._layers: dict[str, QgsRasterLayer] = {}
        self._loading = False
        self._current: QgsRasterLayer | None = None

        for w in (self.contrastSdr, self.contrastSbx):
            w.setRange(*CONTRAST_RANGE)
        self._add_gamma_row()

        self.rasterLayerCbx.currentIndexChanged.connect(self.raster_layer_changed)
        self.applyBtn.clicked.connect(self.apply)
        self.okBtn.clicked.connect(self._ok)
        self.cancelBtn.clicked.connect(self.reject)
        self.brightnessDefaultBtn.clicked.connect(lambda *_: self.brightnessSdr.setValue(0))
        self.contrastDefaultBtn.clicked.connect(lambda *_: self.contrastSdr.setValue(0))
        self.gammaDefaultBtn.clicked.connect(lambda *_: self.gammaSbx.setValue(1.0))
        for signal in (self.brightnessSdr.valueChanged, self.contrastSdr.valueChanged, self.gammaSbx.valueChanged):
            signal.connect(self.preview)
        self.populate()

    def _add_gamma_row(self):
        layout = self.gridLayout
        spacer = layout.itemAtPosition(3, 1)
        if spacer is not None and spacer.widget() is None:
            layout.removeItem(spacer)
        self.gammaLbl = QLabel("Gamma", self)
        self.gammaSdr = QSlider(Qt.Orientation.Horizontal, self)
        self.gammaSdr.setObjectName("gammaSdr")
        self.gammaSdr.setRange(-GAMMA_STEPS, GAMMA_STEPS)
        self.gammaSbx = QDoubleSpinBox(self)
        self.gammaSbx.setObjectName("gammaSbx")
        self.gammaSbx.setRange(*GAMMA_RANGE)
        self.gammaSbx.setSingleStep(0.05)
        self.gammaSbx.setDecimals(2)
        self.gammaSbx.setValue(1.0)
        self.gammaSbx.setToolTip("Gamma < 1: sáng vùng tối; > 1: đậm vùng tối (không làm cháy vùng sáng)")
        self.gammaDefaultBtn = QPushButton(self.brightnessDefaultBtn.text(), self)
        self.gammaDefaultBtn.setObjectName("gammaDefaultBtn")
        for col, widget in enumerate((self.gammaLbl, self.gammaSdr, self.gammaSbx, self.gammaDefaultBtn)):
            layout.addWidget(widget, 3, col)
        self.gammaSdr.valueChanged.connect(lambda v: self._sync_gamma_box(slider_to_gamma(v)))
        self.gammaSbx.valueChanged.connect(self._sync_gamma_slider)

    def _sync_gamma_box(self, gamma: float):
        if abs(self.gammaSbx.value() - gamma) > 1e-9 and gamma_to_slider(self.gammaSbx.value()) != self.gammaSdr.value():
            self.gammaSbx.setValue(gamma)

    def _sync_gamma_slider(self, gamma: float):
        self.gammaSdr.blockSignals(True)
        self.gammaSdr.setValue(gamma_to_slider(gamma))
        self.gammaSdr.blockSignals(False)

    # BPluginInterface
    def name(self) -> str:
        return "R_BrightnessContrast"

    def vn_name(self) -> str:
        return "Độ sáng / Độ tương phản"

    def get_icon(self):
        return get_icon("BrightnessContrast.svg")

    def auto_add_output_files(self) -> bool:
        return False

    def populate(self):
        """BPluginInterface::show() of the C++ dialog: list the project's raster layers (hidden ones too)."""
        self.raster_layers = fill_raster_layer_combo(
            self.rasterLayerCbx, self.map_canvas, self.layer_tree_view, include_hidden=True)
        if self.rasterLayerCbx.currentIndex() < 0 and self.rasterLayerCbx.count():
            self.rasterLayerCbx.setCurrentIndex(0)

    def _ok(self, *_):
        self.apply()
        self.accept()

    @staticmethod
    def values(raster_layer: QgsRasterLayer) -> tuple[int, int, float]:
        f = raster_layer.brightnessFilter()
        return f.brightness(), f.contrast(), f.gamma()

    @staticmethod
    def set_values(raster_layer: QgsRasterLayer, brightness: int, contrast: int, gamma: float) -> bool:
        f = raster_layer.brightnessFilter()
        if (f.brightness(), f.contrast(), f.gamma()) == (brightness, contrast, gamma):
            return False
        f.setBrightness(brightness)
        f.setContrast(contrast)
        f.setGamma(gamma)
        raster_layer.triggerRepaint()
        return True

    @classmethod
    def set_brightness(cls, raster_layer: QgsRasterLayer, brightness: int):
        _, c, g = cls.values(raster_layer)
        cls.set_values(raster_layer, brightness, c, g)

    @classmethod
    def set_contrast(cls, raster_layer: QgsRasterLayer, contrast: int):
        b, _, g = cls.values(raster_layer)
        cls.set_values(raster_layer, b, contrast, g)

    def _dialog_values(self) -> tuple[int, int, float]:
        return self.brightnessSdr.value(), self.contrastSdr.value(), round(self.gammaSbx.value(), 2)

    def _remember(self, raster_layer: QgsRasterLayer):
        if raster_layer.id() not in self._committed:
            self._committed[raster_layer.id()] = self.values(raster_layer)
            self._layers[raster_layer.id()] = raster_layer

    def raster_layer_changed(self, idx: int):
        if self._current is not None:  # leaving a layer: drop its unapplied preview
            self._restore(self._current.id())
        self._current = None
        if idx < 0 or idx >= self.rasterLayerCbx.count():
            return
        raster_layer = self.rasterLayerCbx.itemData(idx)
        if raster_layer and raster_layer.isValid():
            self._remember(raster_layer)
            b, c, g = self.values(raster_layer)
            self._loading = True
            self.brightnessSdr.setValue(b)
            self.contrastSdr.setValue(c)
            self.gammaSbx.setValue(g)
            self._loading = False
            self._current = raster_layer

    def preview(self, *_):
        """Show the slider values on the map right away; Apply/OK keeps them, Cancel restores."""
        if self._loading or self._current is None:
            return
        self.set_values(self._current, *self._dialog_values())

    def apply(self, *_):
        raster_layer = self.rasterLayerCbx.currentData()
        if not (raster_layer and raster_layer.isValid()):
            return
        self._remember(raster_layer)
        values = self._dialog_values()
        self.set_values(raster_layer, *values)
        if self._committed[raster_layer.id()] != values:
            self._committed[raster_layer.id()] = values
            raster_layer.emitStyleChanged()
            QgsProject.instance().setDirty(True)
        self.complete.emit()

    def _restore(self, layer_id: str):
        layer = self._layers.get(layer_id)
        if layer is not None and layer_id in self._committed:
            try:
                self.set_values(layer, *self._committed[layer_id])
            except RuntimeError:  # layer deleted meanwhile
                pass

    def _restore_all(self):
        for layer_id in list(self._committed):
            self._restore(layer_id)

    def reject(self, *_):
        self._restore_all()
        super().reject()

    def closeEvent(self, event):
        self._restore_all()
        super().closeEvent(event)
