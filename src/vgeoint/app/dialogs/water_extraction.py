"""Tách mặt nước: water map of a Sentinel-2 image with a UNet++ model (CPU). Not in the C++ app.

The work is done by vgeoint.ai.scripts.water_extraction; the result is a GeoTIFF (1 = land, 2 = water) and the water
area. Model: giswqs/s2-water-unetplusplus-efficientnet-b4, CC BY 4.0 (author shown in the dialog, as it asks).
"""

import os

from qgis.core import (
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsPalettedRasterRenderer,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsWkbTypes,
)
from qgis.gui import QgsExtentWidget, QgsRubberBand
from qgis.PyQt.QtCore import QFileInfo
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QApplication, QFileDialog, QLabel, QMessageBox, QVBoxLayout, QWidget

from vgeoint.app.dialogs._yolo_detection_base import AiScriptDialog, InputError
from vgeoint.app.dialogs.google_earth_engine import EXTENT_WIDGET_TEXTS
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import get_icon, settings

Ui_WaterExtractionDialog = load_ui_class("app", "WaterExtractionDialog")

WATER_VALUE = 2  # water_extraction.WATER
WATER_COLOR = QColor(40, 110, 190)
REGION_COLOR = QColor(230, 30, 30)
WHOLE_IMAGE, PART = 0, 1  # regionComboBox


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

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        self._layer_id = ""
        self._automatic_output = True
        self._region_band: QgsRubberBand | None = None
        super().__init__(parent, map_canvas, layer_tree_view)
        # Not modal (the region is drawn on the map): the layers may change while the dialog is open.
        self.setModal(False)
        QgsProject.instance().layersAdded.connect(self._layers_changed)
        QgsProject.instance().layersRemoved.connect(self._layers_changed)

    def setup_connections(self):
        super().setup_connections()
        self.extent_widget = QgsExtentWidget(self, QgsExtentWidget.WidgetStyle.ExpandedStyle)
        if self.map_canvas is not None:
            self.extent_widget.setMapCanvas(self.map_canvas)
        for name, text in EXTENT_WIDGET_TEXTS.items():
            child = self.extent_widget.findChild(QWidget, name)
            if child is not None:
                child.setVisible(False) if text is None else child.setText(text)
        self.region_size_label = QLabel(self)
        self.region_size_label.setWordWrap(True)
        self.region_panel = QWidget(self)
        panel = QVBoxLayout(self.region_panel)
        panel.setContentsMargins(0, 0, 0, 0)
        panel.addWidget(self.extent_widget)
        panel.addWidget(self.region_size_label)
        self.inputLayout.addWidget(self.region_panel, 4, 1)
        self.region_panel.hide()
        self.extent_widget.toggleDialogVisibility.connect(self.setVisible)  # out of the way while drawing
        self.extent_widget.extentChanged.connect(self._region_changed)
        self.regionComboBox.currentIndexChanged.connect(self._region_mode_changed)

    # ------------------------------------------------------------- layers
    def _layers_changed(self, *_):
        """The list again, with the same image chosen; a run in progress keeps its inputs until it ends."""
        if self.runner.is_running():
            return
        project = QgsProject.instance()
        self.inputLayerComboBox.blockSignals(True)
        self.inputLayerComboBox.clear()
        self.raster_layers = [layer for layer in project.mapLayers().values()
                              if isinstance(layer, QgsRasterLayer) and layer.providerType() == "gdal"]
        for layer in self.raster_layers:
            self.inputLayerComboBox.addItem(get_icon("Raster.svg"), layer.name())
        ids = [layer.id() for layer in self.raster_layers]
        kept = self._layer_id in ids
        self.inputLayerComboBox.setCurrentIndex(ids.index(self._layer_id) if kept else (0 if ids else -1))
        self.inputLayerComboBox.blockSignals(False)
        if not kept:
            self._layer_id = ""
            self.set_output("", True)
            self.on_input_layer_changed(self.inputLayerComboBox.currentIndex())
            self._region_changed()

    # ------------------------------------------------------------- region
    def _region_mode_changed(self, index: int):
        self.region_panel.setVisible(index == PART)
        layer = self.current_layer()
        if index == PART and layer is not None and self.extent_widget.outputExtent().isEmpty():
            view = self._map_view(layer)  # first: what the map shows of the image, else the whole image
            self.extent_widget.setOutputExtentFromUser(layer.extent() if view.isEmpty() else view, layer.crs())
        if layer is not None and self._automatic_output:
            self.set_output(self.default_output(layer.source()), True)
        self._region_changed()

    def _map_view(self, layer: QgsRasterLayer) -> QgsRectangle:
        """The part of the image in the map view, in its coordinates; empty when there is none."""
        if self.map_canvas is None:
            return QgsRectangle()
        transform = QgsCoordinateTransform(
            self.map_canvas.mapSettings().destinationCrs(), layer.crs(), QgsProject.instance())
        try:
            view = transform.transformBoundingBox(self.map_canvas.extent())
        except QgsCsException:
            return QgsRectangle()
        return view.intersect(layer.extent()) if view.intersects(layer.extent()) else QgsRectangle()

    def region(self) -> QgsRectangle | None:
        """The chosen part of the image in its coordinates; None: the whole image. Empty: outside the image."""
        layer = self.current_layer()
        if self.regionComboBox.currentIndex() != PART or layer is None:
            return None
        chosen, image = self.extent_widget.outputExtent(), layer.extent()
        return chosen.intersect(image) if chosen.intersects(image) else QgsRectangle()

    def _region_changed(self, *_):
        """Size of the region under its coordinates, and its outline on the map."""
        region, layer = self.region(), self.current_layer()
        self._clear_band()
        if region is None:
            return
        if region.isEmpty():
            self.region_size_label.setText("⚠️ Khu vực đang chọn nằm ngoài ảnh. Hãy vẽ lại trên bản đồ.")
            return
        cols = round(region.width() / layer.rasterUnitsPerPixelX())
        rows = round(region.height() / layer.rasterUnitsPerPixelY())
        self.region_size_label.setText(
            f"Trong ảnh: {number(cols)} × {number(rows)} điểm ảnh ({cols * rows / layer.width() / layer.height():.0%} ảnh).")
        if self.map_canvas is not None:
            self._region_band = QgsRubberBand(self.map_canvas, QgsWkbTypes.GeometryType.PolygonGeometry)
            self._region_band.setStrokeColor(REGION_COLOR)
            self._region_band.setFillColor(QColor(0, 0, 0, 0))
            self._region_band.setWidth(2)
            self._region_band.setToGeometry(QgsGeometry.fromRect(region), layer.crs())

    def _clear_band(self):
        if self._region_band is not None:
            self.map_canvas.scene().removeItem(self._region_band)
            self._region_band = None

    def done(self, result):
        self._clear_band()
        super().done(result)

    def closeEvent(self, event):
        self._clear_band()
        super().closeEvent(event)

    # ------------------------------------------------------------- inputs
    @staticmethod
    def open_in_project(path: str) -> bool:
        """The file is a layer of the project: it cannot be written over."""
        return any(same_file(layer.source().split("|")[0], path) for layer in QgsProject.instance().mapLayers().values()
                   if layer.providerType() in ("gdal", "ogr"))

    def default_output(self, source: str) -> str:
        """<image>_nuoc.tif (_nuoc_khu_vuc.tif for a region) next to the image; _nuoc_2.tif... while an earlier result is on the map."""
        stem = f"{QFileInfo(source).dir().path()}/{QFileInfo(source).completeBaseName()}_nuoc"
        if self.regionComboBox.currentIndex() == PART:
            stem += "_khu_vuc"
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
        self._layer_id = layer.id()
        self.add_log(f"Đã chọn layer: {layer.name()} ({layer.bandCount()} kênh)")
        self.extent_widget.setOutputCrs(layer.crs())  # the region is cut in the pixels of this image
        self._region_changed()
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
        region = self.region()
        if region is not None and region.isEmpty():
            raise InputError("Khu vực đã chọn nằm ngoài ảnh. Hãy vẽ lại khu vực trên bản đồ, hoặc chọn “Toàn bộ ảnh”.")

    def script_arguments(self, input_path: str) -> list[str]:
        args = super().script_arguments(input_path)
        if self.accurateCheckBox.isChecked():
            args.append("--accurate")
        region = self.region()
        if region is not None:  # "=": the first number may be negative
            args.append("--region=" + ",".join(
                f"{v:.8f}" for v in (region.xMinimum(), region.yMinimum(), region.xMaximum(), region.yMaximum())))
        return args

    # ------------------------------------------------------------- run
    def run_python_script(self, arguments: list[str]):
        self._error, self._summary = "", ""
        self.inputGroupBox.setEnabled(False)  # the output path must stay that of this run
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
            what = "khu vực" if self.regionComboBox.currentIndex() == PART else "ảnh"
            percent = f"{number(event['percent'], 1)}% diện tích {what}"
            hectares = event.get("hectares")
            self._summary = percent if hectares is None else f"{number(hectares, 1)} ha ({percent})"
            self.add_log(f"Mặt nước: {self._summary}", "RESULT")

    def on_process_error(self, error):
        self.inputGroupBox.setEnabled(True)
        super().on_process_error(error)

    def stop_process(self):
        super().stop_process()
        self.inputGroupBox.setEnabled(True)

    def on_process_finished(self, exit_code: int, crashed: bool):
        time_str = self.log_finished_header(exit_code, crashed)
        self.inputGroupBox.setEnabled(True)
        output = self.output_path
        self._layers_changed()  # layers added or removed during the run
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
        self.output_files = [output]
        if self.autoAddOutputCheckBox.isChecked():
            self.add_output_to_map(output)
        QApplication.beep()
        self.complete.emit()
        QMessageBox.information(
            self, "Thành công",
            f"Mặt nước: {self._summary}\n\nKết quả: {output}\nThời gian xử lý: {time_str}")

    def add_output_to_map(self, output: str) -> bool:
        """Water in blue over the image; land is left transparent."""
        layer = QgsRasterLayer(output, QFileInfo(output).completeBaseName(), "gdal")
        if not layer.isValid():
            self.add_log(f"Không mở được kết quả: {output}", "ERROR")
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
