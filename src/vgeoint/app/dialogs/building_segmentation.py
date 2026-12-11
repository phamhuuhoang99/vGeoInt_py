"""Port of BuildingSegmentationDialog.cpp.

Not in the C++ app: the UNet model (building_unet.pth) found almost no buildings on satellite imagery; a
YOLOv8 segmentation model trained on satellite buildings is used instead. Besides the mask GeoTIFF, the
outline of each building is written to a shapefile (area, confidence) and added to the map.

The output can also be a Shapefile (.shp) chosen in "Duyệt...": the outlines are then the result (added to
the map) and the mask is written next to it as <name>_mask.tif. This needs an image with coordinates.
"""

import os

from qgis.core import (
    QgsFillSymbol,
    QgsPalettedRasterRenderer,
    QgsRasterLayer,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QFileInfo
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QApplication, QFileDialog, QMessageBox

from vgeoint.app.dialogs._yolo_detection_base import AiScriptDialog, InputError
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import settings

Ui_BuildingSegmentationDialog = load_ui_class("app", "BuildingSegmentationDialog")

CONFIDENCE = 0.25  # YOLO threshold used in the tests on Phú Lâm (no widget in the C++ dialog)
BUILDING_VALUE = 255  # value of building pixels in the mask (0 = no data)
BUILDING_COLOR = QColor(255, 200, 0)
GEOTIFF_FILTER = "GeoTIFF Files (*.tif *.tiff)"
SHAPEFILE_FILTER = "Shapefile (*.shp)"


class BuildingSegmentationDialog(AiScriptDialog, Ui_BuildingSegmentationDialog):
    NAME = "BuildingSegmentation"
    VN_NAME = "Phân đoạn tòa nhà từ ảnh vệ tinh"
    ICON = "BuildingSegmentation.svg"
    SCRIPT = "building_segmentation.py"
    MODEL = "models/building_yolov8m_seg.pt"
    MODEL_TEXT = "YOLOv8m - tòa nhà trên ảnh vệ tinh"
    MODEL_KIND = "YOLOv8"
    READY_TEXT = "Hệ thống phân đoạn tòa nhà đã sẵn sàng"
    START_TEXT = "=== BẮT ĐẦU QUÁ TRÌNH PHÂN ĐOẠN TÒA NHÀ ==="
    ERROR_STATUS_TEXT = "Lỗi xử lý"
    LOG_INTERRUPTED = False

    @property
    def shapefile_output(self) -> bool:
        """The chosen output is a Shapefile: the building outlines are the result."""
        return self.output_path.lower().endswith(".shp")

    @property
    def mask_path(self) -> str:
        """Mask GeoTIFF: the output itself, or <name>_mask.tif next to a Shapefile output."""
        if self.shapefile_output:
            return os.path.splitext(self.output_path)[0] + "_mask.tif"
        return self.output_path

    @property
    def vector_path(self) -> str:
        """Shapefile of the building outlines: the output itself, or <image>_buildings_polygons.shp next to the mask."""
        if not self.output_path:
            return ""
        if self.shapefile_output:
            return self.output_path
        stem = os.path.splitext(self.output_path)[0]
        return stem.removesuffix("_mask") + "_polygons.shp"

    def validate_inputs(self):
        super().validate_inputs()
        layer = self.current_layer()
        if self.shapefile_output and layer is not None and not layer.crs().isValid():
            self.add_log("Lỗi: Ảnh không có tọa độ, không thể xuất Shapefile", "ERROR")
            raise InputError("Ảnh đầu vào không có tọa độ nên không thể xuất Shapefile.\n"
                             "Hãy dùng ảnh GeoTIFF có tọa độ, hoặc chọn đầu ra GeoTIFF (.tif).")

    def script_arguments(self, input_path: str) -> list[str]:
        args = super().script_arguments(input_path)
        args[args.index("--output") + 1] = self.mask_path  # the script always writes the mask
        return [*args, "--vector-output", self.vector_path, "--confidence", f"{CONFIDENCE:g}"]

    @staticmethod
    def is_geotiff(file_path: str) -> bool:
        return QFileInfo(file_path).suffix().lower() in ("tif", "tiff") and "geo" in file_path.lower()

    def on_input_layer_changed(self, index: int):
        if not 0 <= index < len(self.raster_layers):
            return
        layer = self.raster_layers[index]
        path = layer.source()
        self.add_log(f"Đã chọn layer: {layer.name()}")
        self.add_log(f"Đường dẫn: {path}")

        info = QFileInfo(path)
        base, directory = info.completeBaseName(), info.dir().path()
        if self.is_geotiff(path):
            self.output_path = f"{directory}/{base}_buildings.tif"
            self.outputLineEdit.setText(self.output_path)
            self.add_log("Phát hiện GeoTIFF - sẽ tạo mặt nạ phân đoạn", "INFO")
        else:
            self.output_path = f"{directory}/{base}_buildings_mask.tif"
            self.outputLineEdit.setText(self.output_path)
            self.add_log("Phát hiện ảnh thường - sẽ tạo mặt nạ phân đoạn", "INFO")
        self.add_log(f"Đường dẫn đầu ra được tạo: {self.output_path}")

    def browse_output(self, *_):
        layer = self.current_layer()
        if layer is None:
            self.add_log("Vui lòng chọn layer đầu vào trước khi chọn đầu ra", "WARNING")
            QMessageBox.warning(self, "Cảnh báo", "Vui lòng chọn layer đầu vào trước")
            return

        self.add_log("Mở dialog chọn đường dẫn đầu ra...")
        s = settings()
        directory = s.value("BuildingSegmentation/OutputDir", QFileInfo(layer.source()).dir().path())
        file_name, selected = QFileDialog.getSaveFileName(
            self, "Chọn file đầu ra", directory, f"{GEOTIFF_FILTER};;{SHAPEFILE_FILTER}")
        if file_name and selected == SHAPEFILE_FILTER and not file_name.lower().endswith(".shp"):
            file_name = os.path.splitext(file_name)[0] + ".shp"
        if file_name:
            self.output_path = file_name
            self.outputLineEdit.setText(file_name)
            self.add_log(f"Đã chọn đường dẫn đầu ra: {QFileInfo(file_name).fileName()}")
            if self.shapefile_output:
                self.add_log(f"Đầu ra Shapefile - mặt nạ được lưu kèm: {QFileInfo(self.mask_path).fileName()}", "INFO")
            store_dir = QFileInfo(file_name).dir().path()
            if store_dir != directory:
                s.setValue("BuildingSegmentation/OutputDir", store_dir)

    def on_stdout_line(self, line: str):
        line = line.strip()
        if not line:
            return
        if "[OK]" in line or line.startswith("Loading model:"):
            self.add_log(f"🔄 {line}", "PROCESS")
        elif line.startswith("Processing image:"):
            self.add_log("🖼️ Đang xử lý ảnh đầu vào...", "PROCESS")
        elif "Building segmentation completed" in line:
            self.add_log("✅ Phân đoạn tòa nhà hoàn tất!", "SUCCESS")
        elif "GeoTIFF" in line and "Confirmed" in line:
            self.add_log("🗺️ Xác nhận đầu vào là GeoTIFF", "PROCESS")
        elif "All Python dependencies loaded" in line:
            self.add_log("✅ Đã tải tất cả thư viện Python", "SUCCESS")
        elif "Model loaded successfully" in line:
            self.add_log(f"✅ Mô hình {self.MODEL_KIND} đã được tải thành công", "SUCCESS")
        else:
            clean = line.replace("[OK]", "✓").replace("[ERROR]", "❌").replace("[WARN]", "⚠️")
            self.add_log(f"Python: {clean}", "PROCESS")

    def on_event(self, event: dict):
        if event.get("type") != "result":
            return
        if event.get("seconds") is not None:
            self.add_log(f"⚡ Inference hoàn tất trong {event['seconds']:.2f} giây", "RESULT")
        if event.get("count") is not None:
            self.add_log(f"🏠 Phát hiện được {event['count']} tòa nhà", "RESULT")
        if event.get("output"):
            self.add_log("🎯 Đã tạo mặt nạ phân đoạn thành công", "RESULT")
        if event.get("vector"):
            self._vector_written = True
            self.add_log("📐 Đã tạo Shapefile ranh giới tòa nhà", "RESULT")

    def run_python_script(self, arguments: list[str]):
        # Set by the script's result event: a Shapefile left by an earlier run must not count as this result.
        self._vector_written = False
        super().run_python_script(arguments)

    def on_stderr_line(self, line: str):
        line = line.strip()
        if not line:
            return
        if "Missing dependencies:" in line:
            self.add_log(f"❌ Thiếu thư viện Python: {line}", "ERROR")
        elif "Error loading model:" in line:
            self.add_log(f"❌ Lỗi tải mô hình: {line}", "ERROR")
        elif "Error during segmentation:" in line:
            self.add_log(f"❌ Lỗi trong quá trình phân đoạn: {line}", "ERROR")
        elif "Error creating mask:" in line:
            self.add_log(f"❌ Lỗi tạo mặt nạ: {line}", "ERROR")
        elif "Warning" in line or "WARNING" in line:
            self.add_log(f"⚠️ Cảnh báo: {line}", "WARNING")
        else:
            self.add_log(f"Python Error: {line}", "ERROR")

    def on_process_finished(self, exit_code: int, crashed: bool):
        time_str = self.log_finished_header(exit_code, crashed)
        if crashed or exit_code != 0:
            self.failure_details(exit_code, time_str)
            return

        self.statusLabel.setText("Xử lý hoàn tất!")
        self.add_log("✅ Quá trình phân đoạn hoàn tất thành công!", "SUCCESS")

        if self.shapefile_output and not getattr(self, "_vector_written", False):
            self.shapefile_missing(time_str)
            return

        info = QFileInfo(self.output_path)
        if info.exists():
            self.add_log(f"📁 File đầu ra: {info.fileName()} ({info.size() / (1024.0 * 1024.0):.2f} MB)", "RESULT")
            # The C++ autoAddOutputFiles() returned true: the result is always added (checkbox ignored).
            self.output_files = [self.mask_path] + ([self.vector_path] if os.path.exists(self.vector_path) else [])
            self.add_log("🗺️ Đang thêm kết quả vào bản đồ...", "SYSTEM")
            if self.add_output_to_map():
                self.add_log("✅ Đã thêm kết quả vào bản đồ thành công", "SUCCESS")
            else:
                self.add_log("⚠️ Không thể thêm kết quả vào bản đồ", "WARNING")
            QApplication.beep()
            self.complete.emit()

        QMessageBox.information(
            self,
            "Thành công",
            f"Phân đoạn tòa nhà hoàn thành!\n\nKết quả: {self.output_path}\nThời gian xử lý: {time_str}",
        )

    def shapefile_missing(self, time_str: str):
        """Shapefile output chosen but the script wrote none (it found no coordinates it could use in the image):
        say so and put the mask on the map instead of reporting a result that does not exist."""
        self.statusLabel.setText("Không tạo được Shapefile")
        self.add_log("❌ Không tạo được Shapefile: script không đọc được tọa độ của ảnh, chỉ có mặt nạ", "ERROR")
        self.output_files = [self.mask_path] if os.path.exists(self.mask_path) else []
        if self.output_files and self.add_mask_to_map():
            self.add_log("✅ Đã thêm mặt nạ phân đoạn vào bản đồ", "SUCCESS")
        QMessageBox.warning(
            self,
            "Không tạo được Shapefile",
            "Phân đoạn tòa nhà đã chạy xong nhưng không tạo được Shapefile vì không đọc được tọa độ của ảnh.\n\n"
            f"Mặt nạ phân đoạn: {self.mask_path}\nThời gian xử lý: {time_str}\n\n"
            "Hãy dùng ảnh GeoTIFF có tọa độ để xuất Shapefile.",
        )

    def add_output_to_map(self) -> bool:
        if self.shapefile_output:  # the outlines are the result; the mask stays on disk
            return self.add_vector_to_map()
        if not self.add_mask_to_map():
            return False
        if os.path.exists(self.vector_path):  # no Shapefile for an image without coordinates: mask only
            self.add_vector_to_map()
        return True

    def add_mask_to_map(self) -> bool:
        """Mask GeoTIFF with the building pixels in one colour, half transparent."""
        info = QFileInfo(self.mask_path)
        if not self.mask_path or not info.exists():
            self.add_log(f"❌ File đầu ra không tồn tại: {self.mask_path}", "ERROR")
            return False

        layer_name = info.completeBaseName()
        extension = info.suffix().lower()
        if extension not in ("tif", "tiff"):
            self.add_log(f"❌ Định dạng file không được hỗ trợ: {extension}", "ERROR")
            return False

        self.add_log("🖼️ Đang thêm mặt nạ phân đoạn vào bản đồ...", "SYSTEM")
        layer = QgsRasterLayer(self.mask_path, layer_name, "gdal")
        if not layer.isValid():
            self.add_log("❌ Mặt nạ phân đoạn không hợp lệ", "ERROR")
            return False
        self.add_log(f"✅ Mặt nạ phân đoạn hợp lệ - {layer.width()}x{layer.height()} pixels", "SUCCESS")
        # One colour for the building pixels: the default grey stretch has min = max = 255 and draws them black.
        layer.setRenderer(QgsPalettedRasterRenderer(layer.dataProvider(), 1, [
            QgsPalettedRasterRenderer.Class(BUILDING_VALUE, BUILDING_COLOR, "Tòa nhà")]))
        layer.setOpacity(0.5)  # building pixels over the image (no data = transparent)
        self.add_layer_to_project(layer, layer_name)
        return True

    def add_vector_to_map(self) -> bool:
        """Building outlines in red; False when the Shapefile is missing or invalid."""
        if not os.path.exists(self.vector_path):
            self.add_log(f"❌ Shapefile không tồn tại: {self.vector_path}", "ERROR")
            return False
        vlayer = QgsVectorLayer(self.vector_path, QFileInfo(self.vector_path).completeBaseName(), "ogr")
        if not vlayer.isValid():
            self.add_log("❌ Shapefile không hợp lệ", "ERROR")
            return False
        vlayer.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(
            {"color": "0,0,0,0", "outline_color": "255,0,0,255", "outline_width": "0.5"})))
        self.add_layer_to_project(vlayer, vlayer.name())
        self.add_log(f"✅ Đã thêm {vlayer.featureCount()} tòa nhà (Shapefile)", "SUCCESS")
        return True

    def save_log(self, *_):
        s = settings()
        directory = s.value("BuildingSegmentation/LogDir", self.documents_dir())
        file_name, _ = QFileDialog.getSaveFileName(
            self, "Lưu log", f"{directory}/building_segmentation_log.txt", "Text Files (*.txt)"
        )
        if not file_name:
            return
        header = "Building Segmentation Log\n=========================\n"
        if self.write_log_file(file_name, header):
            self.add_log(f"✅ Log đã được lưu: {QFileInfo(file_name).fileName()}", "SUCCESS")
            store_dir = QFileInfo(file_name).dir().path()
            if store_dir != directory:
                s.setValue("BuildingSegmentation/LogDir", store_dir)
        else:
            self.add_log("❌ Lỗi lưu log: Không thể ghi file", "ERROR")
            QMessageBox.critical(self, "Lỗi", f"Không thể lưu file log:\n{file_name}")
