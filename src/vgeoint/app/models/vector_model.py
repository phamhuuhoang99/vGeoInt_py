"""Port of VectorModel.cpp."""

from pathlib import Path

from qgis.core import Qgis, QgsProviderRegistry, QgsVectorFileWriter, QgsVectorLayer
from qgis.PyQt.QtWidgets import QApplication, QFileDialog

from vgeoint.common.utils import message_timeout, settings


class VectorModel:
    def __init__(self, main_window):
        self.main_window = main_window
        self.project = main_window.project

    def add_vector_dialog(self):
        s = settings()
        directory = s.value("AddVectorLayer/Dir", QApplication.applicationDirPath())
        filters = QgsProviderRegistry.instance().fileVectorFilters()
        file_names, _ = QFileDialog.getOpenFileNames(self.main_window, "Chọn file vector", directory, filters)

        for file_name in file_names:
            self.add_vector(file_name)
        if file_names:
            s.setValue("AddVectorLayer/Dir", str(Path(file_names[0]).parent))

    def add_vector(self, file_name: str):
        layer = QgsVectorLayer(file_name, Path(file_name).stem)
        if not self.add_vector_layer(layer):
            self.main_window.message_bar.pushMessage(
                "Thêm vector layer thất bại",
                f"Không thể đọc file {file_name}. ",
                Qgis.MessageLevel.Critical,
                message_timeout(),
            )

    def add_vector_layer(self, layer: QgsVectorLayer) -> bool:
        if layer is None or not layer.isValid():
            return False
        layer.setProviderEncoding("UTF-8")
        self.project.addMapLayer(layer)
        view = self.main_window.layer_tree_view
        view.setCurrentLayer(layer)
        view.selectedLayerNodes()[0].setCustomProperty("overview", 1)
        return True

    def save_as(self, layer: QgsVectorLayer):
        s = settings()
        directory = s.value("SaveVector/Dir", QApplication.applicationDirPath())
        file_name, _ = QFileDialog.getSaveFileName(
            self.main_window, "Lưu Shapefile", directory, "ESRI Shapefile (*.shp)"
        )
        if not file_name:
            return

        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = QgsVectorFileWriter.driverForExtension("shp")
        options.fileEncoding = layer.dataProvider().encoding()
        error = QgsVectorFileWriter.writeAsVectorFormatV3(layer, file_name, layer.transformContext(), options)[0]

        store_dir = str(Path(file_name).parent)
        if store_dir != directory:
            s.setValue("SaveVector/Dir", store_dir)

        if error == QgsVectorFileWriter.WriterError.NoError:
            self.main_window.message_bar.pushMessage(
                "Lưu vector layer", f"Đã lưu thành công: {file_name}. ", Qgis.MessageLevel.Info, message_timeout()
            )
        else:
            self.main_window.message_bar.pushMessage(
                "Lưu vector layer",
                f"Lưu {file_name} thất bại, mã lỗi {error.value}",
                Qgis.MessageLevel.Critical,
                message_timeout(),
            )
