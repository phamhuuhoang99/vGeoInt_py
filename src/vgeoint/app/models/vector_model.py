"""Port of VectorModel.cpp."""

from pathlib import Path

from qgis.core import Qgis, QgsProviderRegistry, QgsVectorLayer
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
