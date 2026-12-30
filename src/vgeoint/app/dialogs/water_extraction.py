"""Tách mặt nước: water map of a Sentinel-2 image with a UNet++ model (CPU). Not in the C++ app.

The work is done by vgeoint.ai.scripts.water_extraction; the result is a GeoTIFF (1 = land, 2 = water) and the water
area. Model: giswqs/s2-water-unetplusplus-efficientnet-b4, CC BY 4.0 (author shown in the dialog, as it asks).
"""

import os

from qgis.core import QgsPalettedRasterRenderer, QgsProject, QgsRasterLayer
from qgis.PyQt.QtCore import QFileInfo
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QApplication, QFileDialog, QMessageBox

from vgeoint.app.dialogs._yolo_detection_base import AiScriptDialog, InputError
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import settings

Ui_WaterExtractionDialog = load_ui_class("app", "WaterExtractionDialog")

WATER_VALUE = 2  # water_extraction.WATER
WATER_COLOR = QColor(40, 110, 190)


def number(value: float, decimals: int = 0) -> str:
    """1234.5 -> "1.234,5"."""
    return f"{value:,.{decimals}f}".replace(",", " ").replace(".", ",").replace(" ", ".")


def same_file(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


class WaterExtractionDialog(AiScriptDialog, Ui_WaterExtractionDialog):
    NAME = "WaterExtraction"
    VN_NAME = "Tách mặt nước từ ảnh Sentinel-2"
    ICON = "LandCoverChange.svg"
    SCRIPT = "water_extraction.py"
    MODEL = "models/water_s2_unetpp_b4.pth"
    MODEL_TEXT = "UNet++ mặt nước Sentinel-2 (Qiusheng Wu, CC BY 4.0)"
    MODEL_KIND = "UNet++"
    READY_TEXT = "Hệ thống tách mặt nước đã sẵn sàng"
    START_TEXT = "=== BẮT ĐẦU TÁCH MẶT NƯỚC ==="

    # ------------------------------------------------------------- inputs
    @staticmethod
    def open_in_project(path: str) -> bool:
        """The file is a layer of the project: it cannot be written over."""
        return any(same_file(layer.source().split("|")[0], path) for layer in QgsProject.instance().mapLayers().values()
                   if layer.providerType() in ("gdal", "ogr"))

    def default_output(self, source: str) -> str:
        """<image>_nuoc.tif next to the image; _nuoc_2.tif... while an earlier result is on the map."""
        stem = f"{QFileInfo(source).dir().path()}/{QFileInfo(source).completeBaseName()}_nuoc"
        path, n = f"{stem}.tif", 2
        while self.open_in_project(path):
            path, n = f"{stem}_{n}.tif", n + 1
        return path

    def set_output(self, path: str, automatic: bool):
        self.output_path, self._automatic_output = path, automatic
        self.outputLineEdit.setText(path)

    def on_input_layer_changed(self, index: int):
        if not 0 <= index < len(self.raster_layers):
            return
        layer = self.raster_layers[index]
        self.add_log(f"Đã chọn layer: {layer.name()} ({layer.bandCount()} kênh)")
        self.set_output(self.default_output(layer.source()), True)

    def browse_output(self, *_):
        layer = self.current_layer()
        if layer is None:
            QMessageBox.warning(self, "Cảnh báo", "Vui lòng chọn layer đầu vào trước")
            return
        s = settings()
        directory = s.value(f"{self.NAME}/OutputDir", QFileInfo(layer.source()).dir().path())
        name = f"{directory}/{QFileInfo(self.output_path).fileName()}"
        file_name, _ = QFileDialog.getSaveFileName(self, "Chọn file đầu ra", name, "GeoTIFF (*.tif *.tiff)")
        if not file_name:
            return
        if not file_name.lower().endswith((".tif", ".tiff")):
            file_name += ".tif"
        self.set_output(file_name, False)
        s.setValue(f"{self.NAME}/OutputDir", QFileInfo(file_name).dir().path())

    def validate_inputs(self):
        layer = self.current_layer()
        if layer is not None and self.output_path and self.open_in_project(self.output_path):
            if not self._automatic_output:
                raise InputError("File đầu ra đang mở trên bản đồ. Hãy chọn tên khác, hoặc gỡ lớp đó khỏi bản đồ.")
            self.set_output(self.default_output(layer.source()), True)  # result of the previous run
        super().validate_inputs()

    def script_arguments(self, input_path: str) -> list[str]:
        return [*super().script_arguments(input_path), *(["--accurate"] if self.accurateCheckBox.isChecked() else [])]

    # ------------------------------------------------------------- run
    def run_python_script(self, arguments: list[str]):
        self._error, self._summary = "", ""
        self.accurateCheckBox.setEnabled(False)
        super().run_python_script(arguments)

    def on_stdout_line(self, line: str):
        warning = line.startswith("[WARN]")
        self.add_log(line.removeprefix("[WARN]").strip(), "WARNING" if warning else "PROCESS")

    def on_stderr_line(self, line: str):
        self.add_log(line, "WARNING" if "warning" in line.lower() else "ERROR")

    def on_event(self, event: dict):
        kind = event.get("type")
        if kind == "progress":
            self.progressBar.setMaximum(100)
            self.progressBar.setValue(int(event["value"]))
        elif kind == "error":
            self._error = event["message"]
            self.add_log(self._error, "ERROR")
        elif kind == "result":
            percent = f"{number(event['percent'], 1)}% diện tích ảnh"
            hectares = event.get("hectares")
            self._summary = percent if hectares is None else f"{number(hectares, 1)} ha ({percent})"
            self.add_log(f"Mặt nước: {self._summary}", "RESULT")

    def on_process_error(self, error):
        self.accurateCheckBox.setEnabled(True)
        super().on_process_error(error)

    def stop_process(self):
        super().stop_process()
        self.accurateCheckBox.setEnabled(True)

    def on_process_finished(self, exit_code: int, crashed: bool):
        time_str = self.log_finished_header(exit_code, crashed)
        self.accurateCheckBox.setEnabled(True)
        if crashed:
            return  # reported by on_process_error
        if self._error:
            self.statusLabel.setText("Xử lý thất bại!")
            QMessageBox.critical(self, "Lỗi", self._error)
            return
        if exit_code != 0 or not self._summary:
            self.failure_details(exit_code, time_str)
            return
        self.statusLabel.setText(f"Mặt nước: {self._summary}")
        self.output_files = [self.output_path]
        if self.autoAddOutputCheckBox.isChecked():
            self.add_output_to_map()
        QApplication.beep()
        self.complete.emit()
        QMessageBox.information(
            self, "Thành công",
            f"Mặt nước: {self._summary}\n\nKết quả: {self.output_path}\nThời gian xử lý: {time_str}")

    def add_output_to_map(self) -> bool:
        """Water in blue over the image; land is left transparent."""
        layer = QgsRasterLayer(self.output_path, QFileInfo(self.output_path).completeBaseName(), "gdal")
        if not layer.isValid():
            self.add_log(f"Không mở được kết quả: {self.output_path}", "ERROR")
            return False
        layer.setRenderer(QgsPalettedRasterRenderer(layer.dataProvider(), 1, [
            QgsPalettedRasterRenderer.Class(WATER_VALUE, WATER_COLOR, "Mặt nước")]))
        layer.setOpacity(0.6)
        self.add_layer_to_project(layer, layer.name())
        return True

    def save_log(self, *_):
        s = settings()
        directory = s.value(f"{self.NAME}/LogDir", self.documents_dir())
        file_name, _ = QFileDialog.getSaveFileName(
            self, "Lưu log", f"{directory}/water_extraction_log.txt", "Text Files (*.txt)")
        if not file_name:
            return
        if self.write_log_file(file_name, "Water Extraction Log\n====================\n"):
            self.add_log(f"Log đã được lưu: {QFileInfo(file_name).fileName()}", "SUCCESS")
            s.setValue(f"{self.NAME}/LogDir", QFileInfo(file_name).dir().path())
        else:
            QMessageBox.critical(self, "Lỗi", f"Không thể lưu file log:\n{file_name}")
