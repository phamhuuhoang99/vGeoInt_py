"""Port of RasterModel.cpp."""

from pathlib import Path

from qgis.core import (
    Qgis,
    QgsCoordinateTransformContext,
    QgsProviderRegistry,
    QgsRasterBlockFeedback,
    QgsRasterFileWriter,
    QgsRasterLayer,
)
from qgis.PyQt.QtWidgets import QApplication, QFileDialog

from vgeoint.common.utils import message_timeout, settings


class RasterModel:
    def __init__(self, main_window):
        self.main_window = main_window
        self.project = main_window.project

    def add_raster_dialog(self):
        s = settings()
        directory = s.value("AddRasterLayer/Dir", QApplication.applicationDirPath())
        filters = QgsProviderRegistry.instance().fileRasterFilters()
        file_names, _ = QFileDialog.getOpenFileNames(self.main_window, "Chọn raster", directory, filters)

        for file_name in file_names:
            self.add_raster(file_name)
        if file_names:
            s.setValue("AddRasterLayer/Dir", str(Path(file_names[0]).parent))

    def add_raster(self, file_name: str):
        layer = QgsRasterLayer(file_name, Path(file_name).stem)
        if not self.add_raster_layer(layer):
            self.main_window.message_bar.pushMessage(
                "Thêm raster layer thất bại",
                f"Không thể đọc file {file_name}. ",
                Qgis.MessageLevel.Critical,
                message_timeout(),
            )

    def add_raster_layer(self, layer: QgsRasterLayer) -> bool:
        if layer is None or not layer.isValid():
            return False
        self.project.addMapLayer(layer)
        view = self.main_window.layer_tree_view
        view.setCurrentLayer(layer)
        view.selectedLayerNodes()[0].setCustomProperty("overview", 1)
        return True

    def save_as(self, layer: QgsRasterLayer):
        s = settings()
        directory = s.value("SaveImage/Dir", QApplication.applicationDirPath())
        file_name, _ = QFileDialog.getSaveFileName(
            self.main_window, "Lưu ảnh", directory, "Rasters (*.tif *.tiff *.png *.jpg)"
        )
        if not file_name:
            return

        writer = QgsRasterFileWriter(file_name)
        feedback = QgsRasterBlockFeedback()
        result = writer.writeRaster(
            layer.pipe(), layer.width(), layer.height(), layer.extent(), layer.crs(),
            QgsCoordinateTransformContext(), feedback,
        )
        store_dir = str(Path(file_name).parent)
        if store_dir != directory:
            s.setValue("SaveImage/Dir", store_dir)

        if result == Qgis.RasterFileWriterResult.Success:
            self.main_window.message_bar.pushMessage(
                "Lưu raster layer", f"Đã lưu thành công: {file_name}. ", Qgis.MessageLevel.Info, message_timeout()
            )
        else:
            self.main_window.message_bar.pushMessage(
                "Lưu raster layer",
                f"Lưu {file_name} thất bại, mã lỗi {result.value}",
                Qgis.MessageLevel.Critical,
                message_timeout(),
            )
