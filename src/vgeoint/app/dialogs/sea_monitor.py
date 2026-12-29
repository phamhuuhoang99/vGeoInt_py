"""Giám sát biển: ships in a region over a period, on the free Sentinel-1 / Sentinel-2 images. Not in the C++ app.

The work is done by vgeoint.ai.scripts.sea_monitor (download and detection, run with the app's own Python: no
account, no AI add-on). The dialog lists the passes; any of them can be put on the map and sent to Lập báo cáo tin.
"""

import json
import math
from pathlib import Path

from qgis.core import (
    QgsCoordinateTransform,
    QgsFillSymbol,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)
from qgis.gui import QgsCollapsibleGroupBox, QgsExtentWidget
from qgis.PyQt.QtCore import QDate, QDateTime, QDir, Qt
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from vgeoint.ai.runner import GUI_ENV, ScriptRunner
from vgeoint.app.dialogs.google_earth_engine import EXTENT_WIDGET_TEXTS, WGS84, estimate, explain_error
from vgeoint.common.utils import get_icon, settings

TITLE = "Giám sát biển bằng ảnh vệ tinh miễn phí"
SCRIPT = "sea_monitor.py"
SETTINGS_GROUP = "SeaMonitor"
MAX_SIDE_KM = 80  # sea_monitor.MAX_SIDE
SOURCES = {"Sentinel-1": "Ảnh radar Sentinel-1, độ phân giải 10 m",
           "Sentinel-2": "Ảnh quang học Sentinel-2, độ phân giải 10 m"}
HEADERS = ["Thời gian chụp (giờ VN)", "Ảnh", "Quan sát được", "Số tàu", "Xuất hiện", "Rời đi", "Ghi chú"]
PASS_PROPERTY = "vgeoint/sea_pass"
NOTE = ("Phát hiện tàu lớn, dài từ khoảng 100 m; tàu nhỏ hơn có thể bị sót. Radar chụp được cả ban đêm và qua mây. "
        "Kết quả là nghi vấn, cần người giải đoán xem lại. “Xuất hiện / Rời đi” so vị trí tàu (trong 500 m) với "
        "lượt trước của cùng loại ảnh, không phải nhận dạng từng con tàu. Tàu nằm trong vùng nghi lồng bè và tàu cập cầu "
        "không được đếm.")


def pass_note(p: dict) -> str:
    if p["reason"]:
        return "Không dùng được: " + p["reason"]
    # .get: results of the first version have no such counts
    left_out = [f"{p[key]} {name}" for key, name in (("fixed", "vật thể cố định"), ("rafts", "vật trong vùng nghi lồng bè"))
                if p.get(key)]
    return "Đã loại " + ", ".join(left_out) if left_out else ""


def pass_row(p: dict) -> list[str]:
    """The cells of a pass, for the table of the dialog and of the report."""
    def number(value):
        return "–" if value is None or p["reason"] else str(value)

    return [p["time"], p["sensor"], f"{p['visible']}%", number(p["ships"]), number(p["new"]), number(p["gone"]),
            pass_note(p)]


class SeaMonitorDialog(QDialog):
    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent)
        self.map_canvas = map_canvas
        self.setWindowTitle(TITLE)
        self.setWindowIcon(get_icon("ship_detection.svg"))
        self.resize(1120, 700)
        self.summary: dict | None = None
        self.report_dialog = None
        self._runner: ScriptRunner | None = None
        self._summary_path = ""
        self._errors: list[str] = []
        self._stopped = False
        self._build_ui()
        self._load_settings()
        self._update_estimate()
        self._update_buttons()

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        self.extent_widget = QgsExtentWidget(self, QgsExtentWidget.WidgetStyle.ExpandedStyle)
        self.extent_widget.setOutputCrs(WGS84)
        if self.map_canvas is not None:
            self.extent_widget.setMapCanvas(self.map_canvas)
        for name, text in EXTENT_WIDGET_TEXTS.items():
            child = self.extent_widget.findChild(QWidget, name)
            if child is not None:
                child.setVisible(False) if text is None else child.setText(text)
        self.extent_widget.toggleDialogVisibility.connect(self.setVisible)
        self.extent_widget.extentChanged.connect(self._update_estimate)
        self.estimate_label = QLabel(self)
        self.estimate_label.setWordWrap(True)
        self.area_edit = QLineEdit(self)
        self.area_edit.setPlaceholderText("dùng trong báo cáo tin, ví dụ: vùng biển Vũng Tàu")
        region_box = QGroupBox("1. Khu vực giám sát", self)
        v = QVBoxLayout(region_box)
        v.addWidget(self.extent_widget)
        v.addWidget(self.estimate_label)
        form = QFormLayout()
        form.addRow("Tên khu vực:", self.area_edit)
        v.addLayout(form)

        today = QDate.currentDate()
        self.start_date = QDateEdit(today.addDays(-30), self)
        self.end_date = QDateEdit(today, self)
        for edit in (self.start_date, self.end_date):
            edit.setCalendarPopup(True)
            edit.setDisplayFormat("dd/MM/yyyy")
            edit.setMaximumDate(today)
        dates = QHBoxLayout()
        dates.addWidget(self.start_date)
        dates.addWidget(QLabel("đến", self))
        dates.addWidget(self.end_date)
        dates.addStretch(1)
        self.s1_check = QCheckBox("Sentinel-1 (radar, chụp xuyên mây, cả ban đêm)", self)
        self.s2_check = QCheckBox("Sentinel-2 (quang học, cần trời quang)", self)
        self.max_spin = QSpinBox(self)
        self.max_spin.setRange(1, 60)
        self.max_spin.setToolTip("Nếu có nhiều ảnh hơn, chỉ phân tích chừng này ảnh, chọn trải đều trong thời gian giám sát")
        self.coast_spin = QSpinBox(self)
        self.coast_spin.setRange(0, 5000)
        self.coast_spin.setSingleStep(100)
        self.coast_spin.setSuffix(" m")
        self.coast_spin.setToolTip("Không tìm tàu trong dải này: sóng, bãi cạn, cầu cảng dễ gây báo nhầm.\n"
                                   "Giảm xuống nếu cần xem tàu đậu sát cảng.")
        self.length_spin = QSpinBox(self)
        self.length_spin.setRange(0, 400)
        self.length_spin.setSingleStep(10)
        self.length_spin.setSuffix(" m")
        self.length_spin.setToolTip("Không đếm vật ngắn hơn: phần lớn là lồng bè, phao, thuyền nhỏ.\n"
                                    "Chiều dài đo trên ảnh 10 m chỉ là ước lượng.")
        time_box = QGroupBox("2. Thời gian và loại ảnh", self)
        form = QFormLayout(time_box)
        form.addRow("Từ ngày:", dates)
        form.addRow("Loại ảnh:", self.s1_check)
        form.addRow("", self.s2_check)
        form.addRow("Số ảnh tối đa mỗi loại:", self.max_spin)
        form.addRow("Bỏ dải ven bờ:", self.coast_spin)
        form.addRow("Chiều dài tàu tối thiểu:", self.length_spin)

        self.folder_edit = QLineEdit(self)
        browse = QPushButton("Chọn...", self)
        browse.setAutoDefault(False)
        browse.clicked.connect(self._browse)
        output_box = QGroupBox("3. Lưu kết quả", self)
        row = QHBoxLayout(output_box)
        row.addWidget(QLabel("Thư mục:", self))
        row.addWidget(self.folder_edit, 1)
        row.addWidget(browse)

        self.table = QTableWidget(0, len(HEADERS), self)
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(len(HEADERS) - 1, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.itemDoubleClicked.connect(self._show_clicked)
        self.open_btn = QPushButton("Mở kết quả cũ...", self)
        self.open_btn.clicked.connect(self._open_clicked)
        self.show_btn = QPushButton("Xem trên bản đồ", self)
        self.show_btn.clicked.connect(self._show_clicked)
        self.report_btn = QPushButton("Lập báo cáo tin...", self)
        self.report_btn.setToolTip("Báo cáo tin của lượt chụp đang chọn, kèm bảng diễn biến cả thời gian giám sát")
        self.report_btn.clicked.connect(self._report_clicked)
        result_box = QGroupBox("Kết quả từng lượt chụp", self)
        v = QVBoxLayout(result_box)
        v.addWidget(self.table, 1)
        row = QHBoxLayout()
        row.addWidget(self.open_btn)
        row.addStretch(1)
        row.addWidget(self.show_btn)
        row.addWidget(self.report_btn)
        v.addLayout(row)
        note = QLabel(NOTE, self)
        note.setWordWrap(True)
        v.addWidget(note)

        self.log_group = QgsCollapsibleGroupBox("Chi tiết tiến trình", self)
        self.log_group.setCollapsed(True)
        self.log_edit = QPlainTextEdit(self)
        self.log_edit.setReadOnly(True)
        self.log_edit.setMinimumHeight(110)
        QVBoxLayout(self.log_group).addWidget(self.log_edit)

        self.status_label = QLabel("Sẵn sàng", self)
        self.progress_bar = QProgressBar(self)
        self.progress_bar.setVisible(False)
        self.run_btn = QPushButton("▶ Bắt đầu giám sát", self)
        self.run_btn.setDefault(True)
        self.run_btn.clicked.connect(self._run_clicked)
        self.stop_btn = QPushButton("Dừng", self)
        self.stop_btn.clicked.connect(self.stop)
        close_btn = QPushButton("Đóng", self)
        close_btn.clicked.connect(self.close)
        for button in (self.open_btn, self.show_btn, self.report_btn, self.stop_btn, close_btn):
            button.setAutoDefault(False)

        left = QVBoxLayout()
        for box in (region_box, time_box, output_box):
            left.addWidget(box)
        left.addStretch(1)
        columns = QHBoxLayout()
        columns.addLayout(left, 4)
        columns.addWidget(result_box, 6)
        buttons = QHBoxLayout()
        buttons.addWidget(self.status_label, 1)
        buttons.addWidget(self.progress_bar, 1)
        for button in (self.run_btn, self.stop_btn, close_btn):
            buttons.addWidget(button)
        main = QVBoxLayout(self)
        main.addLayout(columns, 1)
        main.addWidget(self.log_group)
        main.addLayout(buttons)

    # --------------------------------------------------------------- settings
    def _load_settings(self):
        s = settings()

        def value(key, default):
            return s.value(f"{SETTINGS_GROUP}/{key}", default)

        try:
            region = QgsRectangle(*(float(v) for v in str(value("Region", "")).split(",")))
        except (TypeError, ValueError):
            region = QgsRectangle(106.95, 10.15, 107.25, 10.40)  # off Vũng Tàu
        self.extent_widget.setOutputExtentFromUser(region, WGS84)
        self.area_edit.setText(value("Area", "") or "")
        self.max_spin.setValue(int(value("MaxPasses", 8)))
        self.coast_spin.setValue(int(value("Coast", 200)))
        self.length_spin.setValue(int(value("MinLength", 60)))
        self.s1_check.setChecked(str(value("Sentinel1", "true")) == "true")
        self.s2_check.setChecked(str(value("Sentinel2", "true")) == "true")
        self.folder_edit.setText(QDir.toNativeSeparators(
            value("Folder", "") or QDir.home().filePath("Documents/GiamSatBien")))

    def _save_settings(self):
        s = settings()
        for key, value in (("Region", self.region_text()), ("Area", self.area_edit.text().strip()),
                           ("MaxPasses", self.max_spin.value()), ("Coast", self.coast_spin.value()),
                           ("MinLength", self.length_spin.value()),
                           ("Sentinel1", "true" if self.s1_check.isChecked() else "false"),
                           ("Sentinel2", "true" if self.s2_check.isChecked() else "false"),
                           ("Folder", self.folder_edit.text().strip())):
            s.setValue(f"{SETTINGS_GROUP}/{key}", value)

    # ------------------------------------------------------------------ state
    def region(self) -> QgsRectangle:
        return self.extent_widget.outputExtent()

    def region_text(self) -> str:
        r = self.region()
        return ",".join(f"{v:.6f}" for v in (r.xMinimum(), r.yMinimum(), r.xMaximum(), r.yMaximum()))

    def region_size(self) -> tuple[float, float]:
        """(width, height) in km."""
        region = self.region()
        if region.isEmpty() or not region.isFinite():
            return 0.0, 0.0
        _, width, height, _ = estimate(region, 10, 1, 1)
        return width / 100, height / 100

    def _update_estimate(self, *_):
        width, height = self.region_size()
        text = f"Khu vực {width:.0f} × {height:.0f} km" if width else "Chưa chọn khu vực"
        if max(width, height) > MAX_SIDE_KM:
            text += f": quá lớn, tối đa {MAX_SIDE_KM} km mỗi chiều"
        elif width:
            # Sentinel-1: 2 bands of 4 bytes per pixel, Sentinel-2: about the same
            text += f", tải khoảng {max(1, math.ceil(width * height * 0.08)):.0f} MB mỗi ảnh"
        self.estimate_label.setText(text)

    def _running(self) -> bool:
        return self._runner is not None and self._runner.is_running()

    def selected_pass(self) -> dict | None:
        rows = {i.row() for i in self.table.selectedIndexes()}
        return self.summary["passes"][rows.pop()] if self.summary and len(rows) == 1 else None

    def _update_buttons(self, *_):
        running = self._running()
        self.run_btn.setEnabled(not running)
        self.open_btn.setEnabled(not running)
        self.stop_btn.setEnabled(running)
        self.progress_bar.setVisible(running)
        p = self.selected_pass()
        usable = p is not None and not p["reason"] and bool(p["picture"])
        self.show_btn.setEnabled(p is not None and bool(p["picture"]))
        self.report_btn.setEnabled(usable)

    # -------------------------------------------------------------------- run
    def _browse(self, *_):
        folder = QFileDialog.getExistingDirectory(self, "Thư mục lưu kết quả", self.folder_edit.text())
        if folder:
            self.folder_edit.setText(QDir.toNativeSeparators(folder))

    def _problem(self) -> str:
        width, height = self.region_size()
        if not width:
            return "Hãy chọn khu vực giám sát."
        if max(width, height) > MAX_SIDE_KM:
            return f"Khu vực quá lớn ({width:.0f} × {height:.0f} km): tối đa {MAX_SIDE_KM} km mỗi chiều."
        if self.start_date.date() > self.end_date.date():
            return "Ngày bắt đầu phải trước ngày kết thúc."
        if not (self.s1_check.isChecked() or self.s2_check.isChecked()):
            return "Hãy chọn ít nhất một loại ảnh."
        if not self.folder_edit.text().strip():
            return "Hãy chọn thư mục lưu kết quả."
        return ""

    def _run_clicked(self, *_):
        problem = self._problem()
        if problem:
            QMessageBox.warning(self, TITLE, problem)
            return
        # A new folder for each run: the layers of an earlier run may still be open on the map
        output = Path(self.folder_edit.text().strip()) / QDateTime.currentDateTime().toString("yyyyMMdd_HHmmss")
        try:
            output.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, TITLE, f"Không tạo được thư mục lưu kết quả: {e}")
            return
        self._save_settings()
        self.summary, self._summary_path, self._errors, self._stopped = None, "", [], False
        self.table.setRowCount(0)
        self.log_edit.clear()
        if self._runner is not None:
            self._runner.deleteLater()
        self._runner = ScriptRunner(self, env=GUI_ENV)
        self._runner.output_line.connect(self._on_output)
        self._runner.error_line.connect(self.log_edit.appendPlainText)
        self._runner.event_received.connect(self._on_event)
        self._runner.finished.connect(self._on_finished)
        self._runner.started.connect(self._update_buttons)
        sensors = [key for key, check in (("s1", self.s1_check), ("s2", self.s2_check)) if check.isChecked()]
        self.status_label.setText("Đang tìm ảnh...")
        self.progress_bar.setRange(0, 0)
        self._runner.start_script(SCRIPT, [
            f"--region={self.region_text()}", "--start", self.start_date.date().toString("yyyy-MM-dd"),
            "--end", self.end_date.date().toString("yyyy-MM-dd"), "--sensors", ",".join(sensors),
            "--max_passes", str(self.max_spin.value()), "--coast", str(self.coast_spin.value()),
            "--min_length", str(self.length_spin.value()), "--output", str(output)])
        self._update_buttons()

    def stop(self, *_):
        if self._running():
            self._stopped = True
            self._runner.kill()

    def _on_output(self, line: str):
        self.log_edit.appendPlainText(line)
        if "[ERROR]" in line:
            self._errors.append(line.split("[ERROR]", 1)[1].strip())

    def _on_event(self, event: dict):
        if event.get("type") == "progress":
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(round(event.get("value", 0)))
            self.status_label.setText(f"Đang phân tích {event.get('message', '')}...")
        elif event.get("type") == "result":
            self._summary_path = event.get("summary", "")

    def _on_finished(self, exit_code: int, crashed: bool):
        self._update_buttons()
        if self._stopped:
            self.status_label.setText("Đã dừng")
            return
        if crashed or exit_code != 0 or not self._summary_path:
            self.status_label.setText("Không hoàn thành")
            # the last error is the one that ended the run
            QMessageBox.critical(self, TITLE, "Không hoàn thành.\n\n" + explain_error(self._errors[-1:], ""))
            return
        self.load_summary(self._summary_path)

    # ---------------------------------------------------------------- results
    def load_summary(self, path: str) -> bool:
        try:
            summary = json.loads(Path(path).read_text(encoding="utf-8"))
            rows = [pass_row(p) for p in summary["passes"]]
            folder = Path(path).parent  # the folder may have been moved or copied
            summary["ships"] = str(folder / Path(summary["ships"]).name)
            for p in summary["passes"]:
                p["picture"] = str(folder / Path(p["picture"]).name) if p["picture"] else ""
        except (OSError, ValueError, KeyError, TypeError):
            QMessageBox.warning(self, TITLE, f"Không đọc được kết quả giám sát: {path}")
            return False
        self.summary = summary
        self.table.setRowCount(len(rows))
        for r, (p, cells) in enumerate(zip(summary["passes"], rows)):
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if 2 <= c <= 5:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if p["reason"]:
                    item.setForeground(Qt.GlobalColor.gray)
                self.table.setItem(r, c, item)
        usable = [i for i, p in enumerate(summary["passes"]) if not p["reason"]]
        self.status_label.setText(f"{len(rows)} lượt chụp, {len(usable)} lượt dùng được")
        if usable:
            self.table.selectRow(usable[-1])
        self._update_buttons()
        return True

    def _open_clicked(self, *_):
        path, _ = QFileDialog.getOpenFileName(self, "Mở kết quả giám sát (summary.json)", self.folder_edit.text(),
                                              "Kết quả giám sát (summary.json)")
        if path:
            self.load_summary(path)

    def add_pass(self, p: dict) -> tuple[QgsRasterLayer, QgsVectorLayer] | None:
        """Image and ships of the pass, added to the map (once)."""
        project = QgsProject.instance()
        key = f"{self.summary['ships']}|{p['index']}"
        found = {layer.type(): layer for layer in project.mapLayers().values()
                 if layer.customProperty(PASS_PROPERTY) == key}
        if len(found) == 2:
            ships = next(lyr for lyr in found.values() if isinstance(lyr, QgsVectorLayer))
            return next(lyr for lyr in found.values() if lyr is not ships), ships
        name = f"{p['sensor']} {p['time']}"
        image = QgsRasterLayer(p["picture"], name, "gdal")
        ships = QgsVectorLayer(f"{self.summary['ships']}|layername=ships", f"Tàu {name}", "ogr")
        if not image.isValid() or not ships.isValid():
            QMessageBox.warning(self, TITLE, "Không mở được kết quả của lượt chụp này (file đã bị xóa hoặc di chuyển?).")
            return None
        ships.setSubsetString(f'"luot" = {int(p["index"])} AND "co_dinh" = 0')
        ships.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(
            {"style": "no", "outline_color": "255,0,0", "outline_width": "0.5"})))
        for layer in (image, ships):
            layer.setCustomProperty(PASS_PROPERTY, key)
            project.addMapLayer(layer)
        return image, ships

    def _show_clicked(self, *_):
        p = self.selected_pass()
        layers = self.add_pass(p) if p is not None and p["picture"] else None
        if layers is None or self.map_canvas is None:
            return
        # Only this pass is visible among the passes of the monitoring
        root = QgsProject.instance().layerTreeRoot()
        for node in root.findLayers():
            if node.layer() is not None and node.layer().customProperty(PASS_PROPERTY):
                node.setItemVisibilityChecked(node.layer() in layers)
        image = layers[0]
        canvas_crs = self.map_canvas.mapSettings().destinationCrs()
        extent = QgsCoordinateTransform(image.crs(), canvas_crs, QgsProject.instance()).transformBoundingBox(image.extent())
        self.map_canvas.setExtent(extent)
        self.map_canvas.refresh()

    def _report_clicked(self, *_):
        p = self.selected_pass()
        if p is None or p["reason"]:
            return
        self._show_clicked()
        layers = self.add_pass(p)
        if layers is None:
            return
        from vgeoint.app.dialogs._input_notes import add_input_note
        from vgeoint.app.dialogs.intel_report import IntelReportDialog

        shortest = self.summary.get("min_length_m", 0)
        dialog = IntelReportDialog(self.parentWidget(), self.map_canvas, None)
        add_input_note(dialog)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.prefill(image=layers[0], targets=layers[1], source=SOURCES[p["sensor"]], image_date=p["time"],
                       area=self.area_edit.text().strip(), timeline=[pass_row(q) for q in self.summary["passes"]],
                       timeline_note=f"Chỉ tính tàu dài từ khoảng {shortest} m." if shortest else "")
        dialog.show()
        self.report_dialog = dialog

    # ------------------------------------------------------------------ close
    def done(self, result: int):
        if self._running():
            self._stopped = True
            self._runner.kill()
        self._save_settings()
        super().done(result)
