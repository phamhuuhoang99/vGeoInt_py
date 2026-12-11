"""Port of ColorCompositeDialog.cpp."""

from qgis.core import Qgis, QgsContrastEnhancement, QgsMultiBandColorRenderer, QgsProject, QgsRasterLayer
from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtWidgets import QDialog

from vgeoint.app.dialogs._feedback import notify_failure
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import get_icon, settings

Ui_ColorCompositeDialogClass = load_ui_class("app", "ColorCompositeDialog")
RangeLimit = Qgis.RasterRangeLimit
Algorithm = QgsContrastEnhancement.ContrastEnhancementAlgorithm
EXACT_STATS = 0  # sampleSize 0 = statistics from every pixel (the default 250000-cell sample is an estimate)


def fill_raster_layer_combo(combo, map_canvas, layer_tree_view, include_hidden=False) -> list[QgsRasterLayer]:
    """Fill combo with the canvas raster layers and select the first selected layer (shared show() logic).

    include_hidden lists every raster layer of the project (layer tree order), also the unchecked ones.
    Returns the raster layer list (m_rasterLayers in the C++ dialogs).
    """
    if include_hidden:
        layers = [node.layer() for node in QgsProject.instance().layerTreeRoot().findLayers()]
    else:
        layers = map_canvas.layers()
    raster_layers = [lyr for lyr in layers if lyr is not None and lyr.type() == Qgis.LayerType.Raster]
    combo.clear()
    for layer in raster_layers:
        combo.addItem(get_icon("Raster.svg"), layer.name(), layer)

    selected = layer_tree_view.selectedLayers() if layer_tree_view else []
    if selected and selected[0].type() == Qgis.LayerType.Raster:
        combo.setCurrentIndex(raster_layers.index(selected[0]) if selected[0] in raster_layers else -1)
    else:
        combo.setCurrentIndex(0)
    return raster_layers


class ColorCompositeDialog(QDialog, Ui_ColorCompositeDialogClass):
    complete = pyqtSignal()

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent)
        self.setupUi(self)
        self.map_canvas = map_canvas
        self.layer_tree_view = layer_tree_view
        self.raster_layers: list[QgsRasterLayer] = []
        self.output_files: list[str] = []

        self.rasterLayerCbx.currentIndexChanged.connect(self.raster_layer_changed)
        self.applyBtn.clicked.connect(self.apply)
        self.okBtn.clicked.connect(self._ok)
        self.cancelBtn.clicked.connect(self.close)
        self.defaultBtn.clicked.connect(self._default)

        # Initialize with current raster layers
        self.populate_raster_layers()

    # BPluginInterface
    def name(self) -> str:
        return "Color Composite"

    def vn_name(self) -> str:
        return "Tổ hợp màu"

    def get_icon(self):
        return get_icon("ColorComposite.svg")

    def auto_add_output_files(self) -> bool:
        return False

    def _ok(self, *_):
        if self.apply():
            self.close()

    def _set_limit(self, limit):
        if limit == RangeLimit.CumulativeCut:
            self.cumulativeCutRbtn.setChecked(True)
        elif limit == RangeLimit.MinimumMaximum:
            self.minMaxRbtn.setChecked(True)
        elif limit == RangeLimit.StdDev:
            self.stdDevRbtn.setChecked(True)
        else:
            self.noneRbtn.setChecked(True)

    def _select_band(self, combo, band: int):
        """Select the item whose data is the band number ("Không" = -1); keep the current one if absent."""
        idx = combo.findData(int(band))
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _default(self, *_):
        s = settings()
        self._select_band(self.redBandCbx, int(s.value("ColorComposite/BandRed", 1)))
        self._select_band(self.greenBandCbx, int(s.value("ColorComposite/BandGreen", 2)))
        self._select_band(self.blueBandCbx, int(s.value("ColorComposite/BandBlue", 3)))
        self._set_limit(RangeLimit(int(s.value("ColorComposite/Limit", RangeLimit.CumulativeCut.value))))

    def populate_raster_layers(self):
        if self.map_canvas is None:
            return
        self.raster_layers = fill_raster_layer_combo(
            self.rasterLayerCbx, self.map_canvas, self.layer_tree_view, include_hidden=True)
        if self.rasterLayerCbx.currentIndex() < 0 and self.rasterLayerCbx.count():
            self.rasterLayerCbx.setCurrentIndex(0)

    @staticmethod
    def band_label(layer: QgsRasterLayer, band: int) -> str:
        description = layer.dataProvider().bandDescription(band).strip() if layer.dataProvider() else ""
        return f"Kênh {band} ({description})" if description and description != f"Band {band}" else f"Kênh {band}"

    def raster_layer_changed(self, idx: int):
        if idx < 0 or idx >= self.rasterLayerCbx.count():
            return
        raster_layer = self.rasterLayerCbx.itemData(idx)
        if not (raster_layer and raster_layer.isValid()):
            return

        band_cbxs = (self.redBandCbx, self.greenBandCbx, self.blueBandCbx)
        for cbx in band_cbxs:
            cbx.clear()
            cbx.addItem("Không", -1)

        band_count = raster_layer.bandCount()
        for i in range(1, band_count + 1):
            label = self.band_label(raster_layer, i)
            for cbx in band_cbxs:
                cbx.addItem(get_icon("Band.svg"), label, i)

        renderer = raster_layer.renderer()
        if isinstance(renderer, QgsMultiBandColorRenderer):
            bands = (renderer.redBand(), renderer.greenBand(), renderer.blueBand())
        elif band_count >= 2:
            # gray / pseudocolor display of a multiband image: suggest bands 1-2-3, applied as an RGB renderer
            bands = (1, 2, 3 if band_count >= 3 else -1)
        else:
            bands = (-1, -1, -1)
        for cbx, band in zip(band_cbxs, bands):
            cbx.setCurrentIndex(band if 0 < band <= band_count else 0)

        self._set_limit(renderer.minMaxOrigin().limits() if renderer else RangeLimit.NotSet)
        self.saveBandIndexesChbx.setEnabled(band_count >= 2)

    def _limit(self):
        if self.cumulativeCutRbtn.isChecked():
            return RangeLimit.CumulativeCut
        if self.minMaxRbtn.isChecked():
            return RangeLimit.MinimumMaximum
        if self.stdDevRbtn.isChecked():
            return RangeLimit.StdDev
        return RangeLimit.NotSet

    def _fail(self, text: str) -> bool:
        notify_failure("Tổ hợp màu", text)
        return False

    def apply(self, *_) -> bool:
        raster_layer = self.rasterLayerCbx.currentData()
        if not (raster_layer and raster_layer.isValid()):
            return self._fail("Chưa chọn lớp ảnh raster")

        band_red = int(self.redBandCbx.currentData() if self.redBandCbx.currentData() is not None else -1)
        band_green = int(self.greenBandCbx.currentData() if self.greenBandCbx.currentData() is not None else -1)
        band_blue = int(self.blueBandCbx.currentData() if self.blueBandCbx.currentData() is not None else -1)
        limit = self._limit()

        if raster_layer.bandCount() >= 2:
            if band_red < 0 and band_green < 0 and band_blue < 0:
                return self._fail("Cần chọn ít nhất một kênh cho R, G hoặc B")
            renderer = raster_layer.renderer()
            if isinstance(renderer, QgsMultiBandColorRenderer):
                renderer.setRedBand(band_red)
                renderer.setGreenBand(band_green)
                renderer.setBlueBand(band_blue)
            else:
                new = QgsMultiBandColorRenderer(raster_layer.dataProvider(), band_red, band_green, band_blue)
                if renderer is not None:
                    new.setOpacity(renderer.opacity())
                raster_layer.setRenderer(new)

        if limit == RangeLimit.NotSet:
            # "Không": show the raw values, no stretch
            raster_layer.setContrastEnhancement(Algorithm.NoEnhancement, limit)
        else:
            raster_layer.setContrastEnhancement(
                Algorithm.StretchToMinimumMaximum, limit, raster_layer.extent(), EXACT_STATS)
        raster_layer.triggerRepaint()

        if self.saveBandIndexesChbx.isChecked() and self.saveBandIndexesChbx.isEnabled():
            s = settings()
            s.setValue("ColorComposite/BandRed", band_red)
            s.setValue("ColorComposite/BandGreen", band_green)
            s.setValue("ColorComposite/BandBlue", band_blue)
            s.setValue("ColorComposite/Limit", limit.value)
        # Thông báo hoàn thành
        self.complete.emit()
        return True
