"""Giám sát biển: ships in a region over a period, on the free Sentinel-1 / Sentinel-2 images. Not in the C++ app.

The work is done by vgeoint.ai.scripts.sea_monitor (download and detection, run with the app's own Python: no
account; the AI add-on is only needed for the optional search with a trained model). The dialog lists the passes; any of them can be put on the map and sent to Lập báo cáo tin.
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
from qgis.PyQt.QtCore import QDate, QDateTime, QDir, QEvent, QPoint, Qt, QTimer
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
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

from vgeoint.ai.runner import GUI_ENV, ScriptRunner, env_available, model_path, python_for
from vgeoint.app.dialogs.google_earth_engine import EXTENT_WIDGET_TEXTS, WGS84, estimate, explain_error
from vgeoint.common.minimize import SMALL_STYLE, SmallTitle, add_minimize_button, place_at_corner
from vgeoint.common.utils import get_icon, settings

TITLE = "Giám sát biển bằng ảnh vệ tinh miễn phí"
SCRIPT = "sea_monitor.py"
AI_MODEL = "models/ship_sentinel1_ai2.pth"
SETTINGS_GROUP = "SeaMonitor"
MAX_SIDE_KM = 80  # sea_monitor.MAX_SIDE
SOURCES = {"Sentinel-1": "Ảnh radar Sentinel-1, độ phân giải 10 m",
           "Sentinel-2": "Ảnh quang học Sentinel-2, độ phân giải 10 m"}
HEADERS = ["Thời gian chụp (giờ VN)", "Ảnh", "Quan sát được", "Số tàu", "Xuất hiện", "Rời đi", "Ghi chú"]
PASS_PROPERTY = "vgeoint/sea_pass"
DAY_PROPERTY = "vgeoint/monitor_day"  # of the group of layers of a day
NOTE = ("Phát hiện tàu lớn, dài từ khoảng 100 m; tàu nhỏ hơn có thể bị sót. Radar chụp được cả ban đêm và qua mây. "
        "Kết quả là nghi vấn, cần người giải đoán xem lại. “Xuất hiện / Rời đi” so vị trí tàu (trong 500 m) với "
        "lượt trước của cùng loại ảnh, không phải nhận dạng từng con tàu. Tàu nằm trong vùng nghi lồng bè "
        "không được đếm; tàu cập cầu có thể bị sót.")


def pass_note(p: dict) -> str:
    if p["reason"]:
        return "Không dùng được: " + p["reason"]
    # .get: results of the first version have no such counts
    left_out = [f"{p[key]} {name}" for key, name in (("fixed", "vật thể cố định"), ("rafts", "vật trong vùng nghi lồng bè"),
                                                        ("doubts", "vật mờ AI không cho là tàu"),
                                                        ("quays", "vật sát cầu cảng chỉ CFAR thấy"))
                if p.get(key)]
    notes = ["Đã loại " + ", ".join(left_out)] if left_out else []
    single = [f"{p[key]} chỉ {name} thấy" for key, name in (("only_ai", "AI"), ("only_cfar", "CFAR")) if p.get(key)]
    if p.get("beside_quay"):
        single.append(f"{p['beside_quay']} sát cầu cảng")
    if single:
        notes.append("Nên xem lại: " + ", ".join(single))
    return ". ".join(notes)


def pass_row(p: dict) -> list[str]:
    """The cells of a pass, for the table of the dialog and of the report."""
    def number(value):
        return "–" if value is None or p["reason"] else str(value)

    return [p["time"], p["sensor"], f"{p['visible']}%", number(p["ships"]), number(p["new"]), number(p["gone"]),
            pass_note(p)]


class PassPanel(QFrame):
    """Small window at the bottom right of the map, in place of the dialog while an image is looked at."""

    def __init__(self, dialog: "SeaMonitorDialog"):
        super().__init__(dialog.parentWidget(), Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.dialog = dialog
        self.setObjectName("vgPassPanel")
        self.setStyleSheet(SMALL_STYLE.format("vgPassPanel"))
        self.setWindowTitle(dialog.panel_title)
        title = SmallTitle(self, dialog.windowIcon(), dialog.panel_title)
        self.expand_btn, self.close_btn = title.expand_btn, title.close_btn
        self.expand_btn.clicked.connect(dialog.expand)
        self.close_btn.clicked.connect(dialog.expand)  # the X must not leave the dialog hidden for good
        self.close_btn.setToolTip("Thôi xem, mở lại hộp thoại")
        self.label = QLabel(self)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.progress_bar = QProgressBar(self)  # follows the one of the dialog
        self.progress_bar.hide()
        self.previous_btn = QPushButton("◀ Lượt trước", self)
        self.previous_btn.clicked.connect(lambda *_: dialog.step_pass(-1))
        self.next_btn = QPushButton("Lượt sau ▶", self)
        self.next_btn.clicked.connect(lambda *_: dialog.step_pass(1))
        self.compare_btn = QPushButton("So sánh", self)
        self.compare_btn.setToolTip("Kéo thanh trượt giữa ảnh đầu tiên và ảnh đang xem")
        self.compare_btn.clicked.connect(dialog.compare)
        row = QHBoxLayout()
        for button in (self.previous_btn, self.next_btn, self.compare_btn):
            row.addWidget(button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 4, 6, 10)
        layout.addWidget(title)
        layout.addWidget(self.label)
        layout.addWidget(self.progress_bar)
        layout.addLayout(row)

    def show_progress(self, running: bool, bar: QProgressBar):
        self.progress_bar.setRange(bar.minimum(), bar.maximum())  # 0, 0 until the first word of the script
        self.progress_bar.setValue(bar.value())
        if self.progress_bar.isHidden() == running:
            self.progress_bar.setVisible(running)
            if self.isVisible():  # another height: the bottom right corner stays where it is, also when it was dragged
                corner = self.frameGeometry().bottomRight()
                self.layout().activate()
                self.adjustSize()
                self.move(corner - QPoint(self.width() - 1, self.height() - 1))

    def show_text(self, text: str, has_previous: bool = False, has_next: bool = False, can_compare: bool = False):
        self.compare_btn.setEnabled(can_compare)
        self.label.setText(text)
        self.previous_btn.setEnabled(has_previous)
        self.next_btn.setEnabled(has_next)

    def place(self, area: QWidget):
        """Bottom right corner of `area` (the map)."""
        self.adjustSize()
        place_at_corner(self, area)

    def closeEvent(self, event):
        # Alt+F4: as the X
        event.ignore()
        self.dialog.expand()


class SeaMonitorDialog(QDialog):
    """Also the base of Giám sát ngập lụt, cháy, công trình mới, which replace the attributes and the methods below."""

    title, panel_title, icon = TITLE, "Giám sát biển", "ship_detection.svg"
    script, settings_group, folder_name = SCRIPT, SETTINGS_GROUP, "GiamSatBien"
    headers, note, max_side_km = HEADERS, NOTE, MAX_SIDE_KM
    area_example, default_region = "vùng biển Vũng Tàu", (106.95, 10.15, 107.25, 10.40)
    result_key, result_layer, result_name = "ships", "ships", "Tàu"  # in summary.json, in its .gpkg, on the map
    sources = SOURCES  # sensor: words of the report
    region_title, result_title, run_text = "1. Khu vực giám sát", "Kết quả từng lượt chụp", "▶ Bắt đầu giám sát"
    can_assess = False  # Đánh giá ảnh hưởng, see impact_of()
    can_watch, panel_class = True, PassPanel  # Giám sát định kỳ; the small window

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent)
        self.map_canvas = map_canvas
        self.setWindowTitle(self.title)
        self.setWindowIcon(get_icon(self.icon))
        # The "_" beside the X of the title bar: changeEvent shows the small panel in place of the dialog
        self.setWindowFlag(Qt.WindowType.WindowMinimizeButtonHint, map_canvas is not None)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.resize(1120, 700)
        self.summary: dict | None = None
        self.report_dialog = None
        self.panel: PassPanel | None = None
        self._shown_row = -1  # row of the pass on the map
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
        self.area_edit.setPlaceholderText(f"dùng trong báo cáo tin, ví dụ: {self.area_example}")
        region_box = QGroupBox(self.region_title, self)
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
        time_box = self._build_time_box(dates)

        self.folder_edit = QLineEdit(self)
        browse = QPushButton("Chọn...", self)
        browse.setAutoDefault(False)
        browse.clicked.connect(self._browse)
        output_box = QGroupBox("3. Lưu kết quả", self)
        row = QHBoxLayout(output_box)
        row.addWidget(QLabel("Thư mục:", self))
        row.addWidget(self.folder_edit, 1)
        row.addWidget(browse)

        self.table = QTableWidget(0, len(self.headers), self)
        self.table.setHorizontalHeaderLabels(self.headers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(len(self.headers) - 1, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.itemClicked.connect(self._item_clicked)
        self.table.itemDoubleClicked.connect(self._show_clicked)
        self.open_btn = QPushButton("Mở kết quả cũ...", self)
        self.open_btn.clicked.connect(self._open_clicked)
        self.show_btn = QPushButton("Xem trên bản đồ", self)
        self.show_btn.setToolTip("Hộp thoại thu nhỏ xuống góc dưới bên phải để nhìn bản đồ; bấm vào ngày chụp cũng được")
        self.show_btn.clicked.connect(self._show_clicked)
        self.alert_btn = QPushButton("Vùng cảnh báo...", self)
        self.alert_btn.setToolTip("Vẽ một vùng trên bản đồ để biết tàu nào ở trong, mới vào hoặc đã rời vùng")
        self.alert_btn.clicked.connect(self._alert_clicked)
        self.alert_btn.setVisible(self.result_key == "ships")
        self.impact_btn = QPushButton("Ảnh hưởng...", self)
        self.impact_btn.setToolTip("Đường sá, cầu, khu dân cư, bệnh viện... nào nằm trong vùng của lượt đang chọn (cần Internet)")
        self.impact_btn.clicked.connect(self._impact_clicked)
        self.impact_btn.setVisible(self.can_assess)
        self.report_btn = QPushButton("Lập báo cáo tin...", self)
        self.report_btn.setToolTip("Báo cáo tin của lượt chụp đang chọn, kèm bảng diễn biến cả thời gian giám sát")
        self.report_btn.clicked.connect(self._report_clicked)
        result_box = QGroupBox(self.result_title, self)
        v = QVBoxLayout(result_box)
        v.addWidget(self.table, 1)
        row = QHBoxLayout()
        row.addWidget(self.open_btn)
        row.addStretch(1)
        row.addWidget(self.show_btn)
        row.addWidget(self.alert_btn)
        row.addWidget(self.impact_btn)
        row.addWidget(self.report_btn)
        v.addLayout(row)
        note = QLabel(self.note, self)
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
        self.run_btn = QPushButton(self.run_text, self)
        self.run_btn.setDefault(True)
        self.run_btn.clicked.connect(self._run_clicked)
        self.watch_btn = QPushButton("Theo dõi định kỳ...", self)
        self.watch_btn.setToolTip("Tự kiểm tra khu vực này khi có ảnh mới, báo khi có thay đổi (Giám sát định kỳ)")
        self.watch_btn.clicked.connect(self._watch_clicked)
        self.watch_btn.setVisible(self.can_watch and hasattr(self.parentWidget(), "watch_scheduler"))
        self.stop_btn = QPushButton("Dừng", self)
        self.stop_btn.clicked.connect(self.stop)
        close_btn = QPushButton("Đóng", self)
        close_btn.clicked.connect(self.close)
        for button in (self.open_btn, self.show_btn, self.alert_btn, self.impact_btn, self.report_btn, self.watch_btn, self.stop_btn, close_btn):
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
        for button in (self.run_btn, self.watch_btn, self.stop_btn, close_btn):
            buttons.addWidget(button)
        main = QVBoxLayout(self)
        main.addLayout(columns, 1)
        main.addWidget(self.log_group)
        main.addLayout(buttons)

    def _build_time_box(self, dates) -> QGroupBox:
        """Second box: `dates` (row of the period) and what is searched."""
        self.s1_check = QCheckBox("Sentinel-1 (radar, chụp xuyên mây, cả ban đêm)", self)
        self.s2_check = QCheckBox("Sentinel-2 (quang học, cần trời quang)", self)
        self.ai_check = QCheckBox("Kết hợp mô hình AI cho ảnh Sentinel-1", self)
        self.max_spin = QSpinBox(self)
        self.max_spin.setRange(1, 60)
        self.max_spin.setToolTip("Nếu có nhiều ảnh hơn, chỉ phân tích chừng này ảnh, chọn trải đều trong thời gian giám sát")
        self.coast_spin = QSpinBox(self)
        self.coast_spin.setRange(0, 5000)
        self.coast_spin.setSingleStep(100)
        self.coast_spin.setSuffix(" m")
        self.coast_spin.setToolTip("Không tìm tàu trong dải này: sóng, bãi cạn, cầu cảng dễ gây báo nhầm.\n"
                                   "Giảm xuống (ví dụ 30 m) để xem sông và cảng. Sát cầu cảng, vật nào\n"
                                   "chỉ CFAR thấy thì không đếm, vì khó phân biệt với cần cẩu, container.")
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
        form.addRow("Nhận diện tàu:", self.ai_check)
        form.addRow("Số ảnh tối đa mỗi loại:", self.max_spin)
        form.addRow("Bỏ dải ven bờ:", self.coast_spin)
        form.addRow("Chiều dài tàu tối thiểu:", self.length_spin)

        self._ai_wanted = True
        self.ai_check.clicked.connect(self._ai_clicked)
        self.s1_check.toggled.connect(self._update_ai_check)
        return time_box

    # --------------------------------------------------------------- settings
    def _load_settings(self):
        value = self._setting
        try:
            region = QgsRectangle(*(float(v) for v in str(value("Region", "")).split(",")))
        except (TypeError, ValueError):
            region = QgsRectangle(*self.default_region)
        self.extent_widget.setOutputExtentFromUser(region, WGS84)
        self.area_edit.setText(value("Area", "") or "")
        self.max_spin.setValue(int(value("MaxPasses", 8)))
        self._load_options(value)
        self.folder_edit.setText(QDir.toNativeSeparators(
            value("Folder", "") or QDir.home().filePath(f"Documents/{self.folder_name}")))

    def _setting(self, key, default):
        return settings().value(f"{self.settings_group}/{key}", default)

    def _load_options(self, value):
        self.coast_spin.setValue(int(value("Coast", 200)))
        self.length_spin.setValue(int(value("MinLength", 60)))
        self.s1_check.setChecked(str(value("Sentinel1", "true")) == "true")
        self.s2_check.setChecked(str(value("Sentinel2", "true")) == "true")
        self._ai_wanted = str(value("UseAI", "true")) == "true"
        self._update_ai_check()

    def _save_settings(self):
        s = settings()
        for key, value in (("Region", self.region_text()), ("Area", self.area_edit.text().strip()),
                           ("MaxPasses", self.max_spin.value()), *self._options(),
                           ("Folder", self.folder_edit.text().strip())):
            s.setValue(f"{self.settings_group}/{key}", value)

    def _options(self) -> list[tuple]:
        return [("Coast", self.coast_spin.value()), ("MinLength", self.length_spin.value()),
                ("Sentinel1", "true" if self.s1_check.isChecked() else "false"),
                ("Sentinel2", "true" if self.s2_check.isChecked() else "false"),
                ("UseAI", "true" if self._ai_wanted else "false")]

    def _ai_clicked(self, checked: bool, *_):
        self._ai_wanted = checked  # kept while the box cannot be ticked (no AI add-on, no radar image)

    def _update_ai_check(self, *_):
        missing = ("Chưa cài gói AI (vGeoInt-AI-Setup)" if not env_available("ai") else
                   f"Không tìm thấy file mô hình {AI_MODEL}" if not model_path(AI_MODEL).exists() else "")
        usable = not missing and self.s1_check.isChecked()
        self.ai_check.setEnabled(usable)
        self.ai_check.setChecked(usable and self._ai_wanted)
        self.ai_check.setToolTip(missing or "Bỏ bớt lồng bè, cầu cảng và tìm thêm tàu mờ. Chạy bằng CPU, thêm khoảng\n"
                                 "10–20 giây mỗi ảnh khu vực 30 km. Ảnh Sentinel-2 không dùng mô hình này.")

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
        if max(width, height) > self.max_side_km:
            text += f": quá lớn, tối đa {self.max_side_km} km mỗi chiều"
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
        self.impact_btn.setEnabled(usable and self.impact_of(p) is not None)
        self.alert_btn.setEnabled(self.map_canvas is not None and self.summary is not None
                                  and any(not q["reason"] for q in self.summary["passes"]))

    # -------------------------------------------------------------------- run
    def _browse(self, *_):
        folder = QFileDialog.getExistingDirectory(self, "Thư mục lưu kết quả", self.folder_edit.text())
        if folder:
            self.folder_edit.setText(QDir.toNativeSeparators(folder))

    def _problem(self) -> str:
        width, height = self.region_size()
        if not width:
            return "Hãy chọn khu vực giám sát."
        if max(width, height) > self.max_side_km:
            return f"Khu vực quá lớn ({width:.0f} × {height:.0f} km): tối đa {self.max_side_km} km mỗi chiều."
        if self.start_date.date() > self.end_date.date():
            return "Ngày bắt đầu phải trước ngày kết thúc."
        problem = self._option_problem()
        if problem:
            return problem
        if not self.folder_edit.text().strip():
            return "Hãy chọn thư mục lưu kết quả."
        return ""

    def _option_problem(self) -> str:
        return "" if self.s1_check.isChecked() or self.s2_check.isChecked() else "Hãy chọn ít nhất một loại ảnh."

    def _script_options(self) -> list[str]:
        sensors = [key for key, check in (("s1", self.s1_check), ("s2", self.s2_check)) if check.isChecked()]
        return ["--sensors", ",".join(sensors), "--coast", str(self.coast_spin.value()),
                "--min_length", str(self.length_spin.value()), f"--area={self.area_edit.text().strip()}", *(
                    ["--ai_model", str(model_path(AI_MODEL)), "--ai_python", python_for("ai")]
                    if self.ai_check.isChecked() else [])]

    def _run_clicked(self, *_):
        problem = self._problem()
        if problem:
            QMessageBox.warning(self, self.title, problem)
            return
        # A new folder for each run: the layers of an earlier run may still be open on the map
        output = Path(self.folder_edit.text().strip()) / QDateTime.currentDateTime().toString("yyyyMMdd_HHmmss")
        try:
            output.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, self.title, f"Không tạo được thư mục lưu kết quả: {e}")
            return
        self._save_settings()
        self.summary, self._summary_path, self._errors, self._stopped = None, "", [], False
        self._shown_row = -1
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
        self.status_label.setText("Đang tìm ảnh...")
        self.progress_bar.setRange(0, 0)
        self._runner.start_script(self.script, [
            f"--region={self.region_text()}", "--start", self.start_date.date().toString("yyyy-MM-dd"),
            "--end", self.end_date.date().toString("yyyy-MM-dd"),
            "--max_passes", str(self.max_spin.value()), "--output", str(output), *self._script_options()])
        self._update_buttons()

    def _watch_clicked(self, *_):
        """Giám sát định kỳ with these inputs: the first check starts at once."""
        problem = self._problem()
        if problem:
            QMessageBox.warning(self, self.title, problem)
            return
        from vgeoint.app.dialogs.watches import add_watch

        window = self.parentWidget()
        if add_watch(self) is not None:
            self.close()
            window.main_controller.watches()

    def show_watch(self, watch, report: bool = False):
        """The last result of a watch: on the map, or in Lập báo cáo tin."""
        self.extent_widget.setOutputExtentFromUser(QgsRectangle(*(float(v) for v in watch.region.split(","))), WGS84)
        self.area_edit.setText(watch.name)
        if not self.load_summary(watch.summary):
            return
        for row, p in enumerate(self.summary["passes"]):
            if p["index"] == watch.index:
                self.table.selectRow(row)
        if report:
            self._report_clicked()
        elif self.selected_pass() is not None and self.selected_pass()["picture"]:
            self._show_clicked()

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
            self._update_panel()
        elif event.get("type") == "result":
            self._summary_path = event.get("summary", "")

    def _on_finished(self, exit_code: int, crashed: bool):
        self._update_buttons()
        if self._stopped:
            self.status_label.setText("Đã dừng")
            return
        if crashed or exit_code != 0 or not self._summary_path:
            self.status_label.setText("Không hoàn thành")
            if self.panel is not None and self.panel.isVisible():
                self.expand()
            # the last error is the one that ended the run
            QMessageBox.critical(self, self.title, "Không hoàn thành.\n\n" + explain_error(self._errors[-1:], ""))
            return
        self.load_summary(self._summary_path)

    # ---------------------------------------------------------------- results
    def load_summary(self, path: str) -> bool:
        try:
            summary = json.loads(Path(path).read_text(encoding="utf-8"))
            rows = [self.pass_row(p) for p in summary["passes"]]
            folder = Path(path).parent  # the folder may have been moved or copied
            summary[self.result_key] = str(folder / Path(summary[self.result_key]).name)
            for p in summary["passes"]:
                p["picture"] = str(folder / Path(p["picture"]).name) if p["picture"] else ""
        except (OSError, ValueError, KeyError, TypeError):
            QMessageBox.warning(self, self.title, f"Không đọc được kết quả giám sát: {path}")
            return False
        self.summary, self._shown_row = summary, -1
        self.table.setRowCount(len(rows))
        for r, (p, cells) in enumerate(zip(summary["passes"], rows)):
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip("Bấm để xem trên bản đồ" if c == 0 and p["picture"] else text)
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
        self._update_panel()
        return True

    def _open_clicked(self, *_):
        path, _ = QFileDialog.getOpenFileName(self, "Mở kết quả giám sát (summary.json)", self.folder_edit.text(),
                                              "Kết quả giám sát (summary.json)")
        if path:
            self.load_summary(path)

    # What a pass gives: cells of the table, words of the small panel, features shown and their look
    @staticmethod
    def pass_row(p: dict) -> list[str]:
        return pass_row(p)

    @staticmethod
    def pass_found(p: dict) -> str:
        return f"{p['ships']} tàu"

    @staticmethod
    def pass_filter(p: dict) -> str:
        return f'"luot" = {int(p["index"])} AND "co_dinh" = 0'

    @staticmethod
    def pass_symbol() -> QgsFillSymbol:
        return QgsFillSymbol.createSimple({"style": "no", "outline_color": "255,0,0", "outline_width": "0.5"})

    def add_pass(self, p: dict) -> tuple[QgsRasterLayer, QgsVectorLayer] | None:
        """Image and ships of the pass, added to the map (once)."""
        project = QgsProject.instance()
        key = f"{self.summary[self.result_key]}|{p['index']}"
        found = {layer.type(): layer for layer in project.mapLayers().values()
                 if layer.customProperty(PASS_PROPERTY) == key}
        if len(found) == 2:
            ships = next(lyr for lyr in found.values() if isinstance(lyr, QgsVectorLayer))
            return next(lyr for lyr in found.values() if lyr is not ships), ships
        name = f"{p['sensor']} {p['time']}"
        image = QgsRasterLayer(p["picture"], name, "gdal")
        ships = QgsVectorLayer(f"{self.summary[self.result_key]}|layername={self.result_layer}",
                               f"{self.result_name} {name}", "ogr")
        if not image.isValid() or not ships.isValid():
            QMessageBox.warning(self, self.title, "Không mở được kết quả của lượt chụp này (file đã bị xóa hoặc di chuyển?).")
            return None
        ships.setSubsetString(self.pass_filter(p))
        ships.setRenderer(QgsSingleSymbolRenderer(self.pass_symbol()))
        for layer in (image, ships):
            layer.setCustomProperty(PASS_PROPERTY, key)
            self.add_to_day(p, layer)
        return image, ships

    def add_to_day(self, p: dict, layer):
        """On top of the group of the day of this pass: one group for all that the tool found on that day."""
        project, day = QgsProject.instance(), p["time"].split()[0]
        root, key = project.layerTreeRoot(), f"{self.settings_group}|{day}"
        group = next((g for g in root.findGroups(True) if g.customProperty(DAY_PROPERTY) == key), None)
        if group is None:
            group = root.insertGroup(0, f"{day} – {self.panel_title}")  # the day first: the panel is narrow
            group.setCustomProperty(DAY_PROPERTY, key)
        project.addMapLayer(layer, False)
        node = group.insertLayer(0, layer)
        node.setExpanded(False)  # not the list of bands

    def _item_clicked(self, item: QTableWidgetItem, *_):
        if item.column() == 0:  # the date; a click elsewhere only selects the row
            self._show_clicked()

    def _show_clicked(self, *_):
        """The selected pass on the map, with the dialog out of the way."""
        if self._show_pass():
            self.collapse()

    def _shown_rows(self) -> list[int]:
        return [i for i, p in enumerate(self.summary["passes"]) if p["picture"]] if self.summary else []

    def step_pass(self, step: int):
        """Next (1) or previous (-1) pass that has an image."""
        rows = [r for r in self._shown_rows() if (r - self._shown_row) * step > 0]
        if rows:
            self.table.selectRow(rows[0] if step > 0 else rows[-1])
            if self._show_pass():
                self._update_panel()

    def panel_text(self, p: dict) -> str:
        found = "không dùng được" if p["reason"] else self.pass_found(p)
        return f"<b>{p['time']}</b> · {p['sensor']} · {found}"

    def _update_panel(self):
        if self.panel is None:
            return
        rows, current = self._shown_rows(), self._shown_row
        text = self.status_label.text()
        if self.summary and current >= 0:
            p = self.summary["passes"][current]
            text = self.panel_text(p)
        self.panel.show_progress(self._running(), self.progress_bar)
        self.panel.show_text(text, any(r < current for r in rows), any(r > current for r in rows),
                              current >= 0 and self._other_image(current) is not None)

    def _other_image(self, row: int) -> dict | None:
        """What an image is compared with: the first of the same kind that can be used, else the last."""
        shown = self.summary["passes"][row]
        # The radar and the optical images do not look alike; the days of fires share one picture
        same = [p for p in self.summary["passes"] if p["picture"] and not p["reason"] and p["sensor"] == shown["sensor"]
                and p["picture"] != shown["picture"]]
        return None if not same else same[0] if same[0]["index"] < shown["index"] else same[-1]

    def compare(self, *_):
        """So sánh ảnh trước/sau on the image that is looked at; a second click puts it away."""
        view = getattr(self.parentWidget(), "compare_view", None)
        if view is None or self._shown_row < 0:
            return
        if view.active:
            view.stop()
            return
        shown = self.summary["passes"][self._shown_row]
        pair = sorted((p for p in (shown, self._other_image(self._shown_row)) if p), key=lambda p: p["index"])
        layers = [self.add_pass(p) for p in pair]
        if len(layers) == 2 and None not in layers:
            self._show_pass()  # the ticks of the layers just added
            view.start(layers[0][0], layers[1][0])

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and self.isMinimized() and self.map_canvas is not None:
            QTimer.singleShot(0, self._minimized)  # not while Qt is changing the state

    def _minimized(self):
        if self.isMinimized():
            self.collapse()
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)  # as it was, when reopened

    def collapse(self, *_):
        if self.map_canvas is None:
            return
        if self.panel is None:
            self.panel = self.panel_class(self)
        self._update_panel()
        self.hide()
        self.panel.show()
        self.panel.place(self.map_canvas)

    def expand(self, *_):
        if self.panel is not None:
            self.panel.hide()
        self.show()
        self.raise_()
        self.activateWindow()

    def _show_pass(self) -> bool:
        p = self.selected_pass()
        layers = self.add_pass(p) if p is not None and p["picture"] else None
        if layers is None or self.map_canvas is None:
            return False
        # Only this pass is visible among the passes of the monitoring. The group of another day is unticked as a whole:
        # a tick on it shows that day again
        root = QgsProject.instance().layerTreeRoot()
        nodes = [node for node in (root.findLayer(lyr.id()) for lyr in layers) if node is not None]
        shown = {node.parent().customProperty(DAY_PROPERTY) for node in nodes}
        for node in root.findLayers():
            if node.layer() is None or not node.layer().customProperty(PASS_PROPERTY):
                continue
            group = node.parent()
            day = group.customProperty(DAY_PROPERTY)
            if day and day not in shown:
                group.setItemVisibilityChecked(False)
                group.setExpanded(False)
            else:
                node.setItemVisibilityChecked(node.layer() in layers)
        for node in nodes:
            node.setItemVisibilityCheckedParentRecursive(True)
            node.parent().setExpanded(True)
        image = layers[0]
        self._go_to(image)
        self.map_canvas.refresh()
        self._shown_row = self.table.currentRow()
        view = getattr(self.parentWidget(), "compare_view", None)
        if view is not None:
            view.set_after(image)
        return True

    def _go_to(self, image):
        canvas_crs = self.map_canvas.mapSettings().destinationCrs()
        extent = QgsCoordinateTransform(image.crs(), canvas_crs, QgsProject.instance()).transformBoundingBox(image.extent())
        self.map_canvas.setExtent(extent)

    def impact_of(self, p: dict) -> tuple[str, str] | None:
        """(what the zones of this pass are for impact.py, their filter); None: there are none."""
        return None

    def _impact_clicked(self, *_):
        """Đánh giá ảnh hưởng of the selected pass, which is shown on the map."""
        p = self.selected_pass()
        found = self.impact_of(p) if p is not None and not p["reason"] else None
        if found is None or not self._show_pass():
            return
        from vgeoint.app.dialogs._input_notes import add_input_note
        from vgeoint.app.dialogs.impact import ImpactDialog, Source

        for other in self.parentWidget().findChildren(ImpactDialog) if self.parentWidget() is not None else ():
            other.close()
        layers = self.add_pass(p)
        self.collapse()
        dialog = ImpactDialog(self.parentWidget(), self.map_canvas, None, Source(
            self.summary[self.result_key], self.result_layer, found[1], found[0], self.summary["region"], p["time"], p["sensor"],
            layers[1].id() if layers else ""))
        add_input_note(dialog)
        add_minimize_button(dialog)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.panel.hide()  # it would lie on the buttons of the dialog
        dialog.finished.connect(self._impact_closed)
        dialog.show()
        self.impact_dialog = dialog

    def _impact_closed(self, *_):
        if self.panel is not None and self.isHidden():
            self.panel.show()

    def _alert_clicked(self, *_):
        """Vùng cảnh báo on the result shown here, which makes room for it."""
        from vgeoint.app.dialogs._input_notes import add_input_note
        from vgeoint.app.dialogs.alert_zones import AlertZonesDialog

        for other in self.parentWidget().findChildren(AlertZonesDialog) if self.parentWidget() is not None else ():
            other.close()
        dialog = AlertZonesDialog(self.parentWidget(), self.map_canvas, None)
        add_input_note(dialog)
        add_minimize_button(dialog)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.collapse()
        dialog.set_source(str(Path(self.summary[self.result_key]).parent / "summary.json"))
        dialog.show()

    def _report_clicked(self, *_):
        p = self.selected_pass()
        if p is None or p["reason"]:
            return
        self._show_pass()
        layers = self.add_pass(p)
        if layers is None:
            return
        from vgeoint.app.dialogs._input_notes import add_input_note
        from vgeoint.app.dialogs.intel_report import IntelReportDialog

        dialog = IntelReportDialog(self.parentWidget(), self.map_canvas, None)
        add_input_note(dialog)
        add_minimize_button(dialog)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.prefill(image=layers[0], source=self.sources[p["sensor"]], image_date=p["time"],
                       area=self.area_edit.text().strip(), timeline=[self.pass_row(q) for q in self.summary["passes"]],
                       **self._report_values(p, layers[1]))
        dialog.show()
        self.report_dialog = dialog

    def _report_values(self, p: dict, targets: QgsVectorLayer) -> dict:
        shortest = self.summary.get("min_length_m", 0)
        return {"targets": targets, "timeline_note": f"Chỉ tính tàu dài từ khoảng {shortest} m." if shortest else ""}

    # ------------------------------------------------------------------ close
    def done(self, result: int):
        if self._running():
            self._stopped = True
            self._runner.kill()
        self._save_settings()
        if self.panel is not None:
            self.panel.hide()
            self.panel.deleteLater()
            self.panel = None
        super().done(result)
