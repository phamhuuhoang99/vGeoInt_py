"""Port of ImageConcatenatingDialog.cpp."""

import logging
import os

import numpy as np
from qgis.core import Qgis, QgsRasterBlock, QgsRasterFileWriter, QgsRasterLayer
from qgis.PyQt.QtCore import QByteArray, QFileInfo, Qt, pyqtSignal
from qgis.PyQt.QtWidgets import QApplication, QDialog, QFileDialog, QListWidgetItem

from vgeoint.app.dialogs._feedback import notify_failure, notify_success
from vgeoint.app.dialogs.color_composite import fill_raster_layer_combo
from vgeoint.app.dialogs.image_split import green, red
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import get_icon, settings

Ui_ImageConcatenatingDialog = load_ui_class("app", "ImageConcatenatingDialog")
log = logging.getLogger(__name__)
USER_ROLE = Qt.ItemDataRole.UserRole

# Qgis.DataType <-> numpy, to give the result the "widest" type of its bands (Byte + UInt16 -> UInt16,
# any Float32 -> Float32...): the C++ used the first image's type, so the other images' values were cut off
# (UInt16 -> 0..255) or turned into garbage (Float32, or a Byte band read into a UInt16 result).
NUMPY_TYPES = {
    Qgis.DataType.Byte: np.uint8, Qgis.DataType.Int8: np.int8, Qgis.DataType.UInt16: np.uint16,
    Qgis.DataType.Int16: np.int16, Qgis.DataType.UInt32: np.uint32, Qgis.DataType.Int32: np.int32,
    Qgis.DataType.Float32: np.float32, Qgis.DataType.Float64: np.float64,
}
QGIS_TYPES = {np.dtype(v): k for k, v in NUMPY_TYPES.items()}


def widest_type(types: list) -> Qgis.DataType:
    """The data type that holds every value of all the given band types (numpy promotion rules)."""
    dtype = np.result_type(*[NUMPY_TYPES.get(t, np.float64) for t in types])
    return QGIS_TYPES.get(np.dtype(dtype), Qgis.DataType.Float64)


def tif_path(path: str) -> str:
    """The result is always a GeoTIFF: give it a .tif extension (QgsRasterFileWriter writes GTiff anyway)."""
    root, ext = os.path.splitext(path)
    return path if ext.lower() in (".tif", ".tiff") else root + ".tif"


class ImageConcatenatingDialog(QDialog, Ui_ImageConcatenatingDialog):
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

        self.progressBar.hide()

        self.addBtn.clicked.connect(self._add)
        self.removeBtn.clicked.connect(self._remove)
        self.upBtn.clicked.connect(self._up)
        self.downBtn.clicked.connect(self._down)
        self.selectFileNameBtn.clicked.connect(self._select_file_name)
        self.okBtn.clicked.connect(self._ok)
        self.cancelBtn.clicked.connect(self.close)
        self.populate()

    # BPluginInterface
    def name(self) -> str:
        return "T_ImageConcatenating"

    def vn_name(self) -> str:
        return "Gộp kênh ảnh"

    def get_icon(self):
        return get_icon("ConcatenateImages.svg")

    def auto_add_output_files(self) -> bool:
        return self.autoAddOutputChbx.isChecked()

    def populate(self):
        """BPluginInterface::show() of the C++ dialog: list the canvas raster layers."""
        self.raster_layers = fill_raster_layer_combo(self.rasterLayerCbx, self.map_canvas, self.layer_tree_view)

    def _ok(self, *_):
        # The C++ closed the dialog whatever happened, hiding the result; keep it open on failure.
        if self.apply():
            self.close()

    def _add(self, *_):
        raster_layer = self.rasterLayerCbx.currentData()
        if raster_layer and raster_layer.isValid():
            item = QListWidgetItem(get_icon("Raster.svg"), raster_layer.name(), self.bandLswg)
            item.setData(USER_ROLE, self.raster_layers.index(raster_layer))

    def _remove(self, *_):
        item = self.bandLswg.currentItem()
        if item:
            self.bandLswg.takeItem(self.bandLswg.row(item))

    def _up(self, *_):
        idx = self.bandLswg.currentRow()
        if 0 < idx < self.bandLswg.count():
            item = self.bandLswg.takeItem(idx)
            self.bandLswg.insertItem(idx - 1, item)
            self.bandLswg.setCurrentRow(idx - 1)

    def _down(self, *_):
        idx = self.bandLswg.currentRow()
        if 0 <= idx < self.bandLswg.count() - 1:
            item = self.bandLswg.takeItem(idx)
            self.bandLswg.insertItem(idx + 1, item)
            self.bandLswg.setCurrentRow(idx + 1)

    def _select_file_name(self, *_):
        s = settings()
        directory = s.value("AddRasterLayer/Dir", QApplication.applicationDirPath())
        file_name, _ = QFileDialog.getSaveFileName(
            self, "Đặt ảnh kết quả", directory, "GeoTIFF (*.tif *.tiff)"
        )
        if file_name:
            file_name = tif_path(file_name)
            self.outputFileNameLedr.setText(file_name)
            s.setValue("AddRasterLayer/Dir", QFileInfo(file_name).dir().path())

    def _selected_layers(self) -> list[QgsRasterLayer]:
        return [self.raster_layers[int(self.bandLswg.item(i).data(USER_ROLE))] for i in range(self.bandLswg.count())]

    def _fail(self, text: str) -> bool:
        log.critical("Concatenate images failed: %s", text)
        self.noticeLbl.setText(red(text))
        notify_failure(self.vn_name(), text)
        QApplication.beep()
        return False

    def apply(self) -> bool:
        if self.bandLswg.count() == 0:
            return self._fail("Chưa có ảnh nào được chọn")
        output = self.outputFileNameLedr.text().strip()
        if not output:
            return self._fail("Chưa đặt ảnh kết quả")
        output = tif_path(output)
        self.outputFileNameLedr.setText(output)

        raster_layers = self._selected_layers()
        extent = raster_layers[0].extent()
        crs = raster_layers[0].crs()
        if not all(lyr.extent() == extent and lyr.crs() == crs for lyr in raster_layers[1:]):
            return self._fail("Các ảnh không cùng khu vực hoặc hệ tọa độ")
        if not self.concatenate_images(raster_layers, output):
            return self._fail("Gộp kênh ảnh thất bại")

        log.info("Concatenate images succeeded")
        self.noticeLbl.setText(green("Gộp kênh ảnh đã hoàn thành"))
        # Lưu đường dẫn kết quả và thông báo hoàn thành
        self.output_files = [output]
        notify_success(self.vn_name(), f"Đã gộp {len(raster_layers)} ảnh thành", output)
        self.complete.emit()
        QApplication.beep()
        return True

    def concatenate_images(self, raster_layers: list[QgsRasterLayer], output: str) -> bool:
        self.progressBar.show()
        self.progressBar.setValue(0)

        providers = [lyr.dataProvider() for lyr in raster_layers]
        band_count = sum(p.bandCount() for p in providers)

        width = raster_layers[0].width()
        height = raster_layers[0].height()
        crs = raster_layers[0].crs()
        data_type = widest_type([p.dataType(i + 1) for p in providers for i in range(p.bandCount())])
        dtype = NUMPY_TYPES[data_type] if data_type in NUMPY_TYPES else np.float64
        extent = raster_layers[0].extent()

        writer = QgsRasterFileWriter(output)
        out_provider = writer.createMultiBandRaster(data_type, width, height, extent, crs, band_count)
        if out_provider is None:
            log.critical("Output QgsRasterDataProvider is nullptr")
            self.progressBar.hide()
            return False

        band_idx = 1
        for provider in providers:
            for i in range(provider.bandCount()):
                block = provider.block(i + 1, extent, width, height)
                if block.dataType() != data_type:
                    # raw buffer: QgsRasterBlock.as_numpy() reads Byte as signed int8 (200 -> -56)
                    raw = np.frombuffer(bytes(block.data()), NUMPY_TYPES[block.dataType()])
                    values = raw.reshape(height, width).astype(dtype)
                    block = QgsRasterBlock(data_type, width, height)
                    block.setData(QByteArray(np.ascontiguousarray(values).tobytes()))
                if not out_provider.writeBlock(block, band_idx):
                    log.critical("Writing band %d failed", band_idx)
                    del out_provider
                    self.progressBar.hide()
                    return False
                band_idx += 1
                self.progressBar.setValue((band_idx - 1) * 100 // band_count)
        del out_provider  # đóng file (delete outputDataProv)

        self.progressBar.hide()
        return True
