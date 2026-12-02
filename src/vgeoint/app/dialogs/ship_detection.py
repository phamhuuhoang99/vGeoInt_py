"""Port of ShipDetectionDialog.cpp.

Not in the C++ app: PlanetScope 4/8-band scenes (3 m) are detected with the PlanetScope oriented-box model
(the one of Phát hiện quỹ đạo bằng ảnh vệ tinh); the script picks it from the input. Large images are
processed tile by tile.
"""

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

    def processing_parameters(self, layer):
        return [*super().processing_parameters(layer),
                "  - Ảnh PlanetScope 4/8 kênh: tự dùng mô hình PlanetScope (khung xoay theo hướng tàu)"]

    def script_arguments(self, input_path):
        return [*super().script_arguments(input_path), "--planet-model", str(model_path(PLANET_MODEL))]
