"""Port of ShipDetectionDialog.cpp.

Not in the C++ app: PlanetScope 4/8-band scenes (3 m) are detected with the PlanetScope oriented-box model
(the one of Phát hiện quỹ đạo bằng ảnh vệ tinh); the script picks it from the input. Large images are
processed tile by tile.
"""

import os

from qgis.core import QgsProject, QgsRasterLayer
from qgis.PyQt.QtWidgets import QFileDialog, QMessageBox, QPushButton

from vgeoint.ai.runner import model_path
from vgeoint.app.dialogs._yolo_detection_base import YoloDetectionDialog
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import get_icon, settings

Ui_ShipDetectionDialog = load_ui_class("app", "ShipDetectionDialog")

PLANET_MODEL = "models/ship_obb_v2.pt"
IMAGE_FILTER = "Ảnh (*.tif *.tiff *.jpg *.jpeg *.png *.jp2 *.img *.vrt);;Tất cả tệp (*.*)"


class ShipDetectionDialog(YoloDetectionDialog, Ui_ShipDetectionDialog):
    NAME = "ShipDetection"
    VN_NAME = "Phát hiện tàu thuyền"
    ICON = "ship_detection.svg"  # C++ used "Ship.svg", which does not exist
    SCRIPT = "ship_detection.py"
    MODEL = "models/best.pt"
    READY_TEXT = "Hệ thống phát hiện tàu thuyền đã sẵn sàng"
    START_TEXT = "=== BẮT ĐẦU QUÁ TRÌNH PHÁT HIỆN TÀU THUYỀN ==="
    OBJECT_TEXT = "tàu thuyền"
    OUTPUT_TAG = "ships"
    LOG_TITLE = "Ship Detection"
    LOG_PREFIX = "ship_detection"

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent, map_canvas, layer_tree_view)
        # The model follows the input (PlanetScope 4/8 bands or other images): nothing to choose.
        self.modelLabel.hide()
        self.modelComboBox.hide()
        # Not in the C++ app: the input can also be an image file picked on disk (not only a map layer).
        self.browseInputButton = QPushButton(get_icon("mActionFileOpen.svg"), "Chọn tệp...", self)
        self.browseInputButton.setToolTip("Chọn ảnh từ thư mục trong máy (ảnh được thêm vào bản đồ)")
        self.browseInputButton.clicked.connect(self.browse_input)
        self.inputLayout.addWidget(self.browseInputButton, 0, 3)

    def browse_input(self, *_):
        s = settings()
        start = s.value("ShipDetection/InputDir", "")
        path, _ = QFileDialog.getOpenFileName(self, "Chọn ảnh đầu vào", start, IMAGE_FILTER)
        if not path:
            return
        s.setValue("ShipDetection/InputDir", os.path.dirname(path))
        layer = next((lyr for lyr in self.raster_layers
                      if os.path.normcase(os.path.abspath(lyr.source())) == os.path.normcase(os.path.abspath(path))),
                     None)
        if layer is None:  # add it to the map, so that the result is drawn over the image
            layer = QgsRasterLayer(path, os.path.splitext(os.path.basename(path))[0], "gdal")
            if not layer.isValid():
                self.add_log(f"Không mở được ảnh: {path}", "ERROR")
                QMessageBox.warning(self, "Lỗi", f"Không mở được ảnh:\n{path}")
                return
            QgsProject.instance().addMapLayer(layer)
            self.add_log(f"Đã thêm ảnh vào bản đồ: {layer.name()}")
            self.update_layers_list()
        self.inputLayerComboBox.setCurrentIndex(self.raster_layers.index(layer))

    def processing_parameters(self, layer):
        params = super().processing_parameters(layer)
        params[2] = ("  - Mô hình: tự chọn theo ảnh (PlanetScope 4/8 kênh: ship_obb_v2.pt, "
                     f"ảnh khác: {os.path.basename(self.model_path)})")
        return params

    def script_arguments(self, input_path):
        return [*super().script_arguments(input_path), "--planet-model", str(model_path(PLANET_MODEL))]
