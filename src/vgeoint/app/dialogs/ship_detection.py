"""Port of ShipDetectionDialog.cpp.

Not in the C++ app: PlanetScope 4/8-band scenes (3 m) are detected with the PlanetScope oriented-box model
(the one of Phát hiện quỹ đạo bằng ảnh vệ tinh); the script picks it from the input. Large images are
processed tile by tile.
"""

import os

from vgeoint.ai.runner import model_path
from vgeoint.app.dialogs._yolo_detection_base import YoloDetectionDialog
from vgeoint.common.ui import load_ui_class

Ui_ShipDetectionDialog = load_ui_class("app", "ShipDetectionDialog")

PLANET_MODEL = "models/ship_obb_v2.pt"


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

    def processing_parameters(self, layer):
        params = super().processing_parameters(layer)
        params[2] = ("  - Mô hình: tự chọn theo ảnh (PlanetScope 4/8 kênh: ship_obb_v2.pt, "
                     f"ảnh khác: {os.path.basename(self.model_path)})")
        return params

    def script_arguments(self, input_path):
        return [*super().script_arguments(input_path), "--planet-model", str(model_path(PLANET_MODEL))]
