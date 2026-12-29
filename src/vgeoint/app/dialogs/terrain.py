"""Phân tích địa hình: slope, contours, ground seen from a point, elevation profile. Not in the C++ app.

The heights, the layers and the ground seen are computed by vgeoint.ai.scripts.terrain (a separate process of the app's
own Python); the profile is read directly from the heights. Points and lines are picked on the map, with the dialog put
away at the corner meanwhile.
"""

import csv
import json
import math
from pathlib import Path

import numpy as np
from osgeo import gdal
from qgis.core import (
    QgsColorRampShader,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsPalettedRasterRenderer,
    QgsPalLayerSettings,
    QgsProject,
    QgsRasterLayer,
    QgsRasterShader,
    QgsRectangle,
    QgsRuleBasedRenderer,
    QgsSingleBandPseudoColorRenderer,
    QgsSingleSymbolRenderer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
    QgsWkbTypes,
)
from qgis.gui import QgsCollapsibleGroupBox, QgsExtentWidget, QgsRubberBand
from qgis.PyQt.QtCore import QDateTime, QDir, QPointF, QRectF, QSize, Qt
from qgis.PyQt.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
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
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from vgeoint.ai.runner import GUI_ENV, ScriptRunner
from vgeoint.ai.scripts import terrain
from vgeoint.app import report_sections
from vgeoint.app.dialogs._feedback import notify_success
from vgeoint.app.dialogs.google_earth_engine import EXTENT_WIDGET_TEXTS, WGS84, estimate, explain_error
from vgeoint.app.maptools.pick import LINE, POINT, MapPicker
from vgeoint.common import theme
from vgeoint.common.minimize import minimize, restore
from vgeoint.common.utils import get_icon, settings

TITLE = "Phân tích địa hình"
SCRIPT = "terrain.py"
LAYER_PROPERTY = "vgeoint/terrain"
FREE, OWN = "free", "own"
SLOPE_NAMES = ("Bằng phẳng", "Thoải", "Dốc nhẹ", "Dốc vừa", "Dốc mạnh", "Rất dốc")
SLOPE_COLORS = ("#fff5eb", "#fdd0a2", "#fdae6b", "#f16913", "#d94801", "#7f2704")  # one hue, darker = steeper
SEA_COLOR = "#9cc3e6"
HEIGHT_COLORS = ((0.0, "#8fc088"), (0.15, "#c3d9a0"), (0.35, "#ece3a4"), (0.6, "#cfa56a"), (0.8, "#9c6b45"),
                 (1.0, "#f4f1ee"))
VIEW_HEADERS = ["Điểm", "Tọa độ (vĩ độ, kinh độ)", "Mặt đất (m)", "Mắt / mục tiêu (m)", "Bán kính (km)",
                "Nhìn thấy (ha)", "Tỷ lệ"]
NOTE = ("Độ cao miễn phí 30 m tính cả ngọn cây và mái nhà, và bỏ sót vật nhỏ hơn 30 m: vùng nhìn thấy và tầm nhìn chỉ là "
        "gần đúng, cần kiểm tra lại ngoài thực địa.")

# The step that everything on its page waits for: larger and in the accent colour. {0} normal, {1} hover, {2} {3} disabled
PICK_STYLE = ("QPushButton {{ background: {0}; color: white; border: none; border-radius: 6px; padding: 10px 16px;"
              " font-size: 11pt; font-weight: 600; }} QPushButton:hover {{ background: {1}; }}"
              " QPushButton:disabled {{ background: {2}; color: {3}; }}")


def number(value: float, decimals: int = 0) -> str:
    """Vietnamese style: 12.345,6"""
    return f"{value:,.{decimals}f}".replace(",", " ").replace(".", ",").replace(" ", ".")


def slope_range(row: dict) -> str:
    return f"trên {row['from']}°" if row["to"] is None else f"{row['from']}–{row['to']}°"


def nice_step(span: float, wanted: int) -> float:
    raw = max(span, 1e-9) / wanted
    power = 10 ** math.floor(math.log10(raw))
    return next(m * power for m in (1, 2, 5, 10) if m * power >= raw * 0.999)


class ProfileChart(QWidget):
    """The ground along the line, and the sight line from its first point to its last."""

    LEFT, RIGHT, TOP, BOTTOM = 58, 16, 26, 38

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.distances = self.heights = self.line = None
        self.obstacle = None
        self.hover: float | None = None  # distance under the mouse

    def minimumSizeHint(self):
        return QSize(380, 220)

    def set_profile(self, distances, heights, line=None, obstacle=None):
        self.distances, self.heights, self.line, self.obstacle = distances, heights, line, obstacle
        self.hover = None
        self.update()

    def _limits(self):
        values = self.heights if self.line is None else np.concatenate([self.heights, self.line])
        low, high = float(np.nanmin(values)), float(np.nanmax(values))
        step = nice_step(max(high - low, 10), 5)
        return math.floor(low / step) * step, math.ceil((high + step * 0.05) / step) * step, step

    def paintEvent(self, event):
        painter = QPainter(self)
        self.draw(painter, QRectF(self.rect()), self.palette().base().color(), self.palette().text().color())
        painter.end()

    def draw(self, p: QPainter, area: QRectF, surface: QColor, ink: QColor):
        dark = surface.lightness() < 128
        p.fillRect(area, surface)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        muted = QColor("#c3c2b7" if dark else "#52514e")
        if self.distances is None:
            p.setPen(muted)
            p.drawText(area, Qt.AlignmentFlag.AlignCenter, "Bấm “Vẽ đường trên bản đồ...” để xem mặt cắt")
            return
        plot = area.adjusted(self.LEFT, self.TOP, -self.RIGHT, -self.BOTTOM)
        low, high, step = self._limits()
        whole = float(self.distances[-1])

        def at(d, h):
            return QPointF(plot.left() + d / whole * plot.width(), plot.bottom() - (h - low) / (high - low) * plot.height())

        # Grid and axes
        grid = QPen(QColor("#2c2c2a" if dark else "#e1e0d9"), 1)
        count = round((high - low) / step)
        for i in range(count + 1):
            h = low + i * step
            y = at(0, h).y()
            p.setPen(grid)
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            p.setPen(muted)
            p.drawText(QRectF(area.left(), y - 9, self.LEFT - 6, 18),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, number(h))
        unit, name = (1000, "km") if whole >= 2000 else (1, "m")
        d_step = nice_step(whole / unit, max(2, int(plot.width() / 90)))
        for i in range(int(whole / unit / d_step + 1e-6) + 1):
            x = at(i * d_step * unit, low).x()
            decimals = max(0, -math.floor(math.log10(d_step) + 1e-9))
            p.drawText(QRectF(x - 40, plot.bottom() + 3, 80, 16), Qt.AlignmentFlag.AlignCenter,
                       number(i * d_step, decimals))
        p.drawText(QRectF(plot.left(), plot.bottom() + 18, plot.width(), 17), Qt.AlignmentFlag.AlignCenter,
                   f"Khoảng cách từ điểm đầu ({name})")
        p.drawText(QRectF(area.left() + 6, area.top() + 3, 120, 18), Qt.AlignmentFlag.AlignLeft, "Độ cao (m)")

        # Ground: a filled part for each stretch that has heights
        blue = QColor("#3987e5" if dark else "#2a78d6")
        fill = QColor(blue)
        fill.setAlpha(45)
        known = ~np.isnan(self.heights)
        edges = np.flatnonzero(np.diff(np.concatenate([[0], known.astype(int), [0]])))
        for start, end in zip(edges[::2], edges[1::2]):
            stride = max(1, (end - start) // 4000)
            index = np.unique(np.append(np.arange(start, end, stride), end - 1))
            points = [at(float(self.distances[i]), float(self.heights[i])) for i in index]
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawPolygon(QPolygonF([QPointF(points[0].x(), plot.bottom()), *points, QPointF(points[-1].x(), plot.bottom())]))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(blue, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPolyline(QPolygonF(points))

        if self.line is not None:
            clear = QColor("#0ca30c")
            blocked = QColor("#d03b3b")
            color, text = (clear, "Tầm nhìn thông suốt") if self.obstacle is None else (blocked, "Tầm nhìn bị che")
            index = np.unique(np.linspace(0, len(self.line) - 1, 200).astype(int))
            p.setPen(QPen(color, 2, Qt.PenStyle.DashLine))
            p.drawPolyline(QPolygonF([at(float(self.distances[i]), float(self.line[i])) for i in index]))
            if self.obstacle is not None:
                p.setPen(QPen(surface, 2))
                p.setBrush(blocked)
                p.drawEllipse(at(float(self.distances[self.obstacle]), float(self.heights[self.obstacle])), 6, 6)
            # Legend
            x = plot.right() - p.fontMetrics().horizontalAdvance(text)
            y = area.top() + 12
            left = x - 34 - p.fontMetrics().horizontalAdvance("Mặt đất") - 16
            p.setPen(QPen(blue, 2))
            p.drawLine(QPointF(left - 28, y), QPointF(left - 6, y))
            p.setPen(QPen(color, 2, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(x - 28, y), QPointF(x - 6, y))
            p.setPen(ink)
            p.drawText(QPointF(left, y + 4), "Mặt đất")
            p.drawText(QPointF(x, y + 4), text)

        if self.hover is not None:
            i = int(np.abs(self.distances - self.hover).argmin())
            if known[i]:
                d, h = float(self.distances[i]), float(self.heights[i])
                point = at(d, h)
                p.setPen(QPen(muted, 1))
                p.drawLine(QPointF(point.x(), plot.top()), QPointF(point.x(), plot.bottom()))
                p.setPen(QPen(surface, 2))
                p.setBrush(blue)
                p.drawEllipse(point, 5, 5)
                text = f"{number(h)} m, cách {number(d / unit, 2 if unit == 1000 else 0)} {name}"
                width = p.fontMetrics().horizontalAdvance(text) + 14
                x = point.x() + 10 if point.x() + 10 + width < plot.right() else point.x() - 10 - width
                box = QRectF(x, plot.top() + 4, width, 22)
                p.setPen(QPen(muted, 1))
                p.setBrush(surface)
                p.drawRoundedRect(box, 4, 4)
                p.setPen(ink)
                p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    def mouseMoveEvent(self, event):
        width = self.width() - self.LEFT - self.RIGHT
        x = event.position().x() - self.LEFT
        self.hover = None
        if self.distances is not None and -4 <= x <= width + 4:
            self.hover = min(max(x / width, 0), 1) * float(self.distances[-1])
        self.update()

    def leaveEvent(self, event):
        self.hover = None
        self.update()

    def image(self):
        """White picture of the chart, for a document."""
        from qgis.PyQt.QtGui import QImage

        size, scale = QSize(1000, 420), 2
        image = QImage(size * scale, QImage.Format.Format_RGB32)
        image.setDevicePixelRatio(scale)
        painter = QPainter(image)
        painter.setFont(self.font())
        hover, self.hover = self.hover, None
        self.draw(painter, QRectF(0, 0, size.width(), size.height()), QColor("white"), QColor("#0b0b0b"))
        self.hover = hover
        painter.end()
        return image


class TerrainDialog(QDialog):
    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent)
        self.map_canvas = map_canvas
        self.setWindowTitle(TITLE)
        self.setWindowIcon(get_icon("mActionElevationProfile.svg"))
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.resize(1180, 700)
        self.summary: dict | None = None
        self.folder: Path | None = None
        self.profile_points: list | None = None  # in the CRS of the heights
        self._runner: ScriptRunner | None = None
        self._viewing = False  # the run is for a point, not for the region
        self._result: dict = {}
        self._errors: list[str] = []
        self._stopped = False
        self.picker = MapPicker(self, map_canvas)
        self._line_band: QgsRubberBand | None = None
        self._build_ui()
        self._load_settings()
        self._source_changed()
        self._update_buttons()

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        self.source_combo = QComboBox(self)
        self.source_combo.addItem("Độ cao miễn phí Copernicus 30 m (cần Internet)", FREE)
        self.source_combo.addItem("File độ cao (DEM) của tôi", OWN)
        self.source_combo.currentIndexChanged.connect(self._source_changed)
        self.dem_edit = QLineEdit(self)
        self.dem_edit.setPlaceholderText("raster độ cao, đơn vị mét")
        self.dem_btn = QPushButton("Chọn...", self)
        self.dem_btn.clicked.connect(self._browse_dem)
        dem_row = QHBoxLayout()
        dem_row.addWidget(self.dem_edit, 1)
        dem_row.addWidget(self.dem_btn)

        self.extent_widget = QgsExtentWidget(self, QgsExtentWidget.WidgetStyle.ExpandedStyle)
        self.extent_widget.setOutputCrs(WGS84)
        if self.map_canvas is not None:
            self.extent_widget.setMapCanvas(self.map_canvas)
        for name, text in EXTENT_WIDGET_TEXTS.items():
            child = self.extent_widget.findChild(QWidget, name)
            if child is not None:
                child.setVisible(False) if text is None else child.setText(text)
        self.extent_widget.toggleDialogVisibility.connect(self.setVisible)
        self.extent_widget.extentChanged.connect(self._update_size)
        self.size_label = QLabel(self)
        self.size_label.setWordWrap(True)
        self.interval_spin = QSpinBox(self)
        self.interval_spin.setRange(0, 500)
        self.interval_spin.setSpecialValueText("Tự động")
        self.interval_spin.setSuffix(" m")
        self.interval_spin.setToolTip("Khoảng cao đều giữa hai đường đồng mức; 0 = tự động theo chênh cao của khu vực")
        source_box = QGroupBox("1. Nguồn độ cao và khu vực", self)
        v = QVBoxLayout(source_box)
        form = QFormLayout()
        form.addRow("Nguồn:", self.source_combo)
        form.addRow("File:", dem_row)
        v.addLayout(form)
        v.addWidget(self.extent_widget)
        v.addWidget(self.size_label)
        form = QFormLayout()
        form.addRow("Khoảng cao đều:", self.interval_spin)
        v.addLayout(form)

        self.folder_edit = QLineEdit(self)
        browse = QPushButton("Chọn...", self)
        browse.clicked.connect(self._browse_folder)
        output_box = QGroupBox("2. Lưu kết quả", self)
        row = QHBoxLayout(output_box)
        row.addWidget(QLabel("Thư mục:", self))
        row.addWidget(self.folder_edit, 1)
        row.addWidget(browse)

        self.tabs = QTabWidget(self)
        self.tabs.addTab(self._build_slope_tab(), "Độ cao, độ dốc")
        self.tabs.addTab(self._build_view_tab(), "Vùng nhìn thấy")
        self.tabs.addTab(self._build_profile_tab(), "Mặt cắt độ cao")
        note = QLabel(NOTE, self)
        note.setWordWrap(True)
        result_box = QGroupBox("3. Kết quả", self)
        v = QVBoxLayout(result_box)
        v.addWidget(self.tabs, 1)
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
        self.open_btn = QPushButton("Mở kết quả cũ...", self)
        self.open_btn.clicked.connect(self._open_clicked)
        self.run_btn = QPushButton("▶ Phân tích khu vực", self)
        self.run_btn.setDefault(True)
        self.run_btn.clicked.connect(self._run_clicked)
        self.report_btn = QPushButton("Báo cáo...", self)
        self.report_btn.setToolTip("Lập báo cáo tin (Word, PDF) từ kết quả này")
        self.report_btn.clicked.connect(self._report_clicked)
        self.stop_btn = QPushButton("Dừng", self)
        self.stop_btn.clicked.connect(self.stop)
        close_btn = QPushButton("Đóng", self)
        close_btn.clicked.connect(self.close)

        left = QVBoxLayout()
        left.addWidget(source_box)
        left.addWidget(output_box)
        left.addStretch(1)
        columns = QHBoxLayout()
        columns.addLayout(left, 4)
        columns.addWidget(result_box, 6)
        buttons = QHBoxLayout()
        buttons.addWidget(self.status_label, 1)
        buttons.addWidget(self.progress_bar, 1)
        for button in (self.open_btn, self.run_btn, self.stop_btn, self.report_btn, close_btn):
            buttons.addWidget(button)
        main = QVBoxLayout(self)
        main.addLayout(columns, 1)
        main.addWidget(self.log_group)
        main.addLayout(buttons)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)

    def _table(self, headers: list[str], stretched: int) -> QTableWidget:
        table = QTableWidget(0, len(headers), self)
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(stretched, QHeaderView.ResizeMode.Stretch)
        return table

    def _build_slope_tab(self) -> QWidget:
        page = QWidget(self)
        self.heights_label = QLabel("Chưa có kết quả. Chọn khu vực rồi bấm “Phân tích khu vực”.", page)
        self.heights_label.setWordWrap(True)
        self.slope_table = self._table(["", "Độ dốc", "Loại", "Diện tích (ha)", "Tỷ lệ"], 2)
        self.show_btn = QPushButton("Xem trên bản đồ", page)
        self.show_btn.setToolTip("Thêm lại các lớp độ cao, độ dốc, đường đồng mức và thu nhỏ hộp thoại")
        self.show_btn.clicked.connect(self._show_clicked)
        layout = QVBoxLayout(page)
        layout.addWidget(self.heights_label)
        layout.addWidget(self.slope_table, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.show_btn)
        layout.addLayout(row)
        return page

    def _build_view_tab(self) -> QWidget:
        page = QWidget(self)

        def metres(value, highest, tip):
            spin = QDoubleSpinBox(page)
            spin.setRange(0, highest)
            spin.setDecimals(1)
            spin.setSuffix(" m")
            spin.setValue(value)
            spin.setToolTip(tip)
            spin.valueChanged.connect(self._heights_changed)
            return spin

        self.observer_spin = metres(2, 20000, "Độ cao của mắt hoặc ống kính so với mặt đất tại điểm đứng chân")
        self.target_spin = metres(2, 20000, "Độ cao của mục tiêu so với mặt đất; 0 = nhìn thấy chính mặt đất")
        self.radius_spin = QDoubleSpinBox(page)
        self.radius_spin.setRange(0.1, terrain.MAX_SIDE_KM)
        self.radius_spin.setDecimals(1)
        self.radius_spin.setValue(10)
        self.radius_spin.setSuffix(" km")
        self.view_name_edit = QLineEdit(page)
        self.view_name_edit.setPlaceholderText("tự đặt: Điểm 1, Điểm 2...")
        self.pick_btn = QPushButton("📍  Chọn điểm đứng chân trên bản đồ", page)
        theme.bind(self.pick_btn, PICK_STYLE.format("#2563EB", "#1D4ED8", "#d9d9d9", "#7a7a7a"),
                   PICK_STYLE.format("${accent}", "${accent_hover}", "${surface_alt}", "${text_disabled}"))
        self.pick_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pick_btn.clicked.connect(self._pick_view)
        self.view_table = self._table(VIEW_HEADERS, 1)
        self.view_table.itemSelectionChanged.connect(self._update_buttons)
        self.view_table.itemDoubleClicked.connect(self._show_view_clicked)
        self.show_view_btn = QPushButton("Xem trên bản đồ", page)
        self.show_view_btn.clicked.connect(self._show_view_clicked)
        layout = QVBoxLayout(page)
        form = QFormLayout()
        row = QHBoxLayout()
        row.addWidget(self.observer_spin)
        row.addWidget(QLabel("Mục tiêu cao:", page))
        row.addWidget(self.target_spin)
        row.addWidget(QLabel("Bán kính:", page))
        row.addWidget(self.radius_spin)
        row.addStretch(1)
        form.addRow("Mắt quan sát cao:", row)
        form.addRow("Tên điểm:", self.view_name_edit)
        layout.addLayout(form)
        layout.addWidget(self.pick_btn)
        layout.addWidget(self.view_table, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.show_view_btn)
        layout.addLayout(row)
        return page

    def _build_profile_tab(self) -> QWidget:
        page = QWidget(self)
        self.line_btn = QPushButton("Vẽ đường trên bản đồ...", page)
        self.line_btn.setToolTip("Bấm trái từng điểm, bấm phải để kết thúc. Đường thẳng 2 điểm thì xét cả tầm nhìn.")
        self.line_btn.clicked.connect(self._pick_line)
        self.save_profile_btn = QPushButton("Lưu mặt cắt...", page)
        self.save_profile_btn.setToolTip("Hình PNG để chèn vào tài liệu, hoặc bảng số CSV")
        self.save_profile_btn.clicked.connect(self._save_profile)
        self.chart = ProfileChart(page)
        self.profile_label = QLabel(page)
        self.profile_label.setWordWrap(True)
        self.profile_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout = QVBoxLayout(page)
        row = QHBoxLayout()
        row.addWidget(self.line_btn)
        row.addStretch(1)
        row.addWidget(self.save_profile_btn)
        layout.addLayout(row)
        layout.addWidget(self.chart, 1)
        layout.addWidget(self.profile_label)
        return page

    # --------------------------------------------------------------- settings
    def _load_settings(self):
        def value(key, default):
            return settings().value(f"Terrain/{key}", default)

        try:
            region = QgsRectangle(*(float(v) for v in str(value("Region", "")).split(",")))
        except (TypeError, ValueError):
            region = QgsRectangle(107.95, 16.00, 108.35, 16.30)  # Hải Vân, Đà Nẵng
        self.extent_widget.setOutputExtentFromUser(region, WGS84)
        self.folder_edit.setText(QDir.toNativeSeparators(
            value("Folder", "") or QDir.home().filePath("Documents/PhanTichDiaHinh")))
        self.observer_spin.setValue(float(value("Observer", 2)))
        self.target_spin.setValue(float(value("Target", 2)))
        self.radius_spin.setValue(float(value("Radius", 10)))

    def _save_settings(self):
        for key, value in (("Region", self.region_text()), ("Folder", self.folder_edit.text().strip()),
                           ("Observer", self.observer_spin.value()), ("Target", self.target_spin.value()),
                           ("Radius", self.radius_spin.value())):
            settings().setValue(f"Terrain/{key}", value)

    # ------------------------------------------------------------------ state
    def region_text(self) -> str:
        r = self.extent_widget.outputExtent()
        return ",".join(f"{v:.6f}" for v in (r.xMinimum(), r.yMinimum(), r.xMaximum(), r.yMaximum()))

    def region_size(self) -> tuple[float, float]:
        """(width, height) in km."""
        region = self.extent_widget.outputExtent()
        if region.isEmpty() or not region.isFinite():
            return 0.0, 0.0
        _, width, height, _ = estimate(region, 10, 1, 1)
        return width / 100, height / 100

    def _update_size(self, *_):
        width, height = self.region_size()
        text = f"Khu vực {number(width, 1)} × {number(height, 1)} km" if width else "Chưa chọn khu vực"
        if max(width, height) > terrain.MAX_SIDE_KM:
            text += f": quá lớn, tối đa {terrain.MAX_SIDE_KM} km mỗi chiều"
        self.size_label.setText(text)

    def _source_changed(self, *_):
        own = self.source_combo.currentData() == OWN
        self.dem_edit.setEnabled(own)
        self.dem_btn.setEnabled(own)
        self._update_size()

    def _running(self) -> bool:
        return self._runner is not None and self._runner.is_running()

    def selected_view(self) -> dict | None:
        rows = {i.row() for i in self.view_table.selectedIndexes()}
        return self.summary["views"][rows.pop()] if self.summary and len(rows) == 1 else None

    def _update_buttons(self, *_):
        running, ready = self._running(), self.summary is not None
        self.run_btn.setEnabled(not running)
        self.open_btn.setEnabled(not running)
        self.stop_btn.setEnabled(running)
        self.progress_bar.setVisible(running)
        on_map = ready and self.map_canvas is not None
        self.pick_btn.setToolTip("Bấm rồi chọn một điểm trên bản đồ để xem từ đó nhìn thấy những đâu" if on_map else
                                 "Bấm “Phân tích khu vực” trước để có độ cao")
        self.show_btn.setEnabled(on_map)
        self.report_btn.setEnabled(on_map and not running)
        self.pick_btn.setEnabled(on_map and not running)
        self.line_btn.setEnabled(on_map)
        self.show_view_btn.setEnabled(on_map and self.selected_view() is not None)
        self.save_profile_btn.setEnabled(self.chart.distances is not None)

    # -------------------------------------------------------------------- run
    def _browse_dem(self, *_):
        path, _ = QFileDialog.getOpenFileName(self, "Chọn file độ cao", self.dem_edit.text(),
                                              "Raster (*.tif *.tiff *.img *.vrt *.asc *.hgt *.dt1 *.dt2 *.bil);;Mọi file (*)")
        if path:
            self.set_dem(path)

    def set_dem(self, path: str):
        """The file and, as region, all that it covers (up to the largest size allowed)."""
        self.dem_edit.setText(QDir.toNativeSeparators(path))
        layer = QgsRasterLayer(path, "dem", "gdal")
        if not layer.isValid() or not layer.crs().isValid():
            return
        try:
            extent = QgsCoordinateTransform(layer.crs(), WGS84, QgsProject.instance()).transformBoundingBox(layer.extent())
        except QgsCsException:
            return
        self.extent_widget.setOutputExtentFromUser(extent, WGS84)

    def _browse_folder(self, *_):
        folder = QFileDialog.getExistingDirectory(self, "Thư mục lưu kết quả", self.folder_edit.text())
        if folder:
            self.folder_edit.setText(QDir.toNativeSeparators(folder))

    def _problem(self) -> str:
        if self.source_combo.currentData() == OWN and not Path(self.dem_edit.text().strip() or "?").is_file():
            return "Hãy chọn file độ cao."
        width, height = self.region_size()
        if not width:
            return "Hãy chọn khu vực."
        if max(width, height) > terrain.MAX_SIDE_KM:
            return f"Khu vực quá lớn ({width:.0f} × {height:.0f} km): tối đa {terrain.MAX_SIDE_KM} km mỗi chiều."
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
        args = [f"--region={self.region_text()}", "--interval", str(self.interval_spin.value()), "--output", str(output)]
        if self.source_combo.currentData() == OWN:
            args += ["--dem", self.dem_edit.text().strip()]
        self._start(args, viewing=False)

    def _start(self, args: list[str], viewing: bool):
        self._viewing, self._result, self._errors, self._stopped = viewing, {}, [], False
        self.log_edit.clear()
        if self._runner is not None:
            self._runner.deleteLater()
        self._runner = ScriptRunner(self, env=GUI_ENV)
        self._runner.output_line.connect(self._on_output)
        self._runner.error_line.connect(self.log_edit.appendPlainText)
        self._runner.event_received.connect(self._on_event)
        self._runner.finished.connect(self._on_finished)
        self._runner.started.connect(self._update_buttons)
        self.status_label.setText("Đang bắt đầu...")
        self.progress_bar.setRange(0, 0)
        self._runner.start_script(SCRIPT, args)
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
            self.status_label.setText(f"Đang tính {event.get('message', '')}...")
        elif event.get("type") == "result":
            self._result = event

    def _on_finished(self, exit_code: int, crashed: bool):
        self._update_buttons()
        if self._stopped:
            self.status_label.setText("Đã dừng")
            restore(self)
            return
        if crashed or exit_code != 0 or not self._result.get("summary"):
            self.status_label.setText("Không hoàn thành")
            restore(self)
            QMessageBox.critical(self, TITLE, "Không hoàn thành.\n\n" + explain_error(self._errors[-1:], ""))
            return
        if not self.load_summary(self._result["summary"], keep_profile=self._viewing):
            return
        if self._viewing:
            row = int(self._result.get("view", len(self.summary["views"]) - 1))
            self.view_table.selectRow(row)
            self.view_name_edit.clear()
            self.show_view(self.summary["views"][row])  # the dialog stays at the corner: the result is on the map
            notify_success(TITLE, self._view_text(self.summary["views"][row]))
        else:
            self.show_terrain()

    @staticmethod
    def _view_text(view: dict) -> str:
        text = (f"{view['name']}: nhìn thấy {number(view['visible_ha'])} ha, {number(view['percent'])}% trong bán kính "
                f"{number(view['radius'] / 1000, 1)} km")
        return text + (" (chỉ tính phần nằm trong khu vực đã phân tích)" if view["cut"] else "")

    # ---------------------------------------------------------------- results
    def load_summary(self, path: str, keep_profile: bool = False) -> bool:
        try:
            summary = json.loads(Path(path).read_text(encoding="utf-8"))
            if summary["kind"] != "terrain":
                raise ValueError(summary["kind"])
            area = ("Diện tích đất liền" if summary["source"] == terrain.COPERNICUS else
                    "Diện tích có độ cao (gồm cả mặt nước)")
            text = (f"Độ cao từ <b>{number(summary['lowest'])}</b> đến <b>{number(summary['highest'])} m</b>, trung bình "
                    f"{number(summary['mean'])} m. Độ dốc trung bình <b>{number(summary['mean_slope'], 1)}°</b>. "
                    f"{area} {number(summary['land_ha'])} ha.<br>Nguồn: {summary['source']}. Đường đồng mức "
                    f"cách nhau {summary['interval']:g} m.")
            slopes = [["", slope_range(s), name, number(s["ha"]), number(s["percent"], 1) + "%"]
                      for s, name in zip(summary["slopes"], SLOPE_NAMES)]
            views = [[v["name"], f"{number(v['lat'], 5)}; {number(v['lon'], 5)}", number(v["ground"]),
                      f"{number(v['observer'], 1)} / {number(v['target'], 1)}", number(v["radius"] / 1000, 1),
                      number(v["visible_ha"]), number(v["percent"]) + "%" + (" *" if v["cut"] else "")]
                     for v in summary["views"]]
        except (OSError, ValueError, KeyError, TypeError):
            QMessageBox.warning(self, TITLE, f"Không đọc được kết quả phân tích địa hình: {path}")
            return False
        self.summary, self.folder = summary, Path(path).parent
        self.heights_label.setText(text)
        self._fill(self.slope_table, slopes)
        for r, color in enumerate(SLOPE_COLORS[:len(slopes)]):
            self.slope_table.item(r, 0).setBackground(QColor(color))
        self._fill(self.view_table, views, 2)
        for r, view in enumerate(summary["views"]):
            for c in range(len(VIEW_HEADERS)):
                self.view_table.item(r, c).setToolTip(self._view_text(view))
        if not keep_profile:
            self._clear_profile()
        self.status_label.setText("Xong")
        self._update_buttons()
        return True

    @staticmethod
    def _fill(table: QTableWidget, rows: list[list[str]], first_number: int = 3):
        table.setRowCount(len(rows))
        for r, cells in enumerate(rows):
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c >= first_number:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                table.setItem(r, c, item)

    def _open_clicked(self, *_):
        path, _ = QFileDialog.getOpenFileName(self, "Mở kết quả phân tích địa hình (summary.json)",
                                              self.folder_edit.text(), "Kết quả (summary.json)")
        if path and self.load_summary(path):
            self.show_terrain()

    # ----------------------------------------------------------------- layers
    def _layer(self, name: str, make):
        """The layer of a result file, added to the map once. `make`: () -> layer with its look, or None."""
        project, key = QgsProject.instance(), str(self.folder / name)
        found = next((lyr for lyr in project.mapLayers().values() if lyr.customProperty(LAYER_PROPERTY) == key), None)
        if found is not None:
            return found
        layer = make(key)
        if layer is None or not layer.isValid():
            return None
        layer.setCustomProperty(LAYER_PROPERTY, key)
        self._attach_report([*project.mapLayers().values(), layer])
        project.addMapLayer(layer)
        self._attach_report(project.mapLayers().values())
        return layer

    # ----------------------------------------------------------------- report
    def _attach_report(self, layers):
        """Kept on every layer of this result, since any of them may be the one that stays on the map."""
        folder = str(self.folder)
        own = [lyr for lyr in layers if str(Path(lyr.customProperty(LAYER_PROPERTY) or "").parent) == folder]
        section = self.report_section({Path(lyr.customProperty(LAYER_PROPERTY)).name: lyr.id() for lyr in own})
        for layer in own:
            report_sections.attach(layer, section)

    def report_section(self, layers: dict[str, str]) -> dict:
        """`layers`: name of the result file -> id of its layer."""
        from vgeoint.app.intel_report import lat_text, lon_text

        s = self.summary
        box = [float(v) for v in s["region"].split(",")]
        shade = str(self.folder / "hillshade.tif")
        ground = [layers[n] for n in ("dem.tif", "contours.gpkg") if n in layers]
        low, high = s["lowest"], max(s["highest"], s["lowest"] + 1)
        legend = [[HEIGHT_COLORS[i][1], "area", f"{number(low + HEIGHT_COLORS[i][0] * (high - low))} m"] for i in (5, 3, 2, 0)]
        legend += [[SEA_COLOR, "area", "Biển"]] if s.get("sea") else []
        legend += [["#5f3412", "line", f"Đường đồng mức ({s['interval']:g} m)"]] if "contours.gpkg" in layers else []
        figures = [{"caption": "Địa hình khu vực", "title": "Bản đồ địa hình", "legend": legend, "layers": ground,
                    "background": shade, "extent": box}]
        for v in s["views"]:
            if v["raster"] in layers:  # the ones that were shown on the map
                far = v["radius"] / 110574
                wide = far / math.cos(math.radians(v["lat"]))
                figures.append({"caption": f"Vùng nhìn thấy từ {v['name']}", "title": f"Vùng nhìn thấy từ {v['name']}",
                                "layers": [layers[n] for n in (v["raster"], v["point"]) if n in layers], "background": shade,
                                "extent": [max(box[0], v["lon"] - wide), max(box[1], v["lat"] - far),
                                           min(box[2], v["lon"] + wide), min(box[3], v["lat"] + far)],
                                "legend": [["#e34948", "triangle", v["name"]], ["#ffe45c", "area", "Nhìn thấy"],
                                           ["#8c8c8c", "area", "Bị che khuất"]]})
        tables = [{"caption": "Độ dốc của khu vực", "headers": ["Độ dốc", "Loại", "Diện tích (ha)", "Tỷ lệ"],
                   "rows": [[slope_range(r), name, number(r["ha"]), number(r["percent"], 1) + "%"]
                            for r, name in zip(s["slopes"], SLOPE_NAMES)], "widths": [25, 31, 24, 20], "aligns": "clcc"}]
        if s["views"]:
            tables.append({"caption": "Vùng nhìn thấy từ các điểm quan sát (WGS-84)", "aligns": "lccccc",
                           "headers": ["Điểm", "Vĩ độ", "Kinh độ", "Mắt / mục tiêu (m)", "Bán kính (km)", "Nhìn thấy"],
                           "rows": [[v["name"], lat_text(v["lat"]), lon_text(v["lon"]),
                                     f"{number(v['observer'], 1)} / {number(v['target'], 1)}", number(v["radius"] / 1000, 1),
                                     f"{number(v['visible_ha'])} ha ({number(v['percent'])}%)"] for v in s["views"]],
                           "widths": [17, 19, 20, 14, 12, 18]})
        return {"key": f"{SCRIPT}:{self.folder}", "name": f"{TITLE}: {self.folder.name}", "heading": "Địa hình khu vực",
                "source": s["source"], "tables": tables, "figures": figures, "paragraphs": [
                    f"Độ cao từ {number(s['lowest'])} m đến {number(s['highest'])} m, trung bình {number(s['mean'])} m. Độ dốc "
                    f"trung bình {number(s['mean_slope'], 1)}°.",
                    NOTE if s["source"] == terrain.COPERNICUS else "Vùng nhìn thấy chỉ là gần đúng, cần kiểm tra lại ngoài thực địa."]}

    def _report_clicked(self, *_):
        from vgeoint.app.dialogs.intel_report import open_section_report

        if self.show_terrain():
            self.report_dialog = open_section_report(self.parentWidget(), self.map_canvas, [f"{SCRIPT}:{self.folder}"])

    def _hillshade(self, path):
        return QgsRasterLayer(path, "Bóng địa hình", "gdal")

    def _heights(self, path):
        layer = QgsRasterLayer(path, "Độ cao (m)", "gdal")
        low, high = self.summary["lowest"], self.summary["highest"]
        high = max(high, low + 1)
        items = [QgsColorRampShader.ColorRampItem(low + share * (high - low), QColor(color),
                                                  number(low + share * (high - low))) for share, color in HEIGHT_COLORS]
        if self.summary.get("sea"):  # exactly 0 there; the land just above and below keeps its own colour
            ground, sea = QColor(HEIGHT_COLORS[0][1]), QgsColorRampShader.ColorRampItem(0, QColor(SEA_COLOR), "Biển")
            around = [QgsColorRampShader.ColorRampItem(h, ground, "0") for h in (-0.01, 0.01)]
            items = [i for i in items if i.value < -0.01] + [around[0], sea, around[1]] + [i for i in items if i.value > 0.01]
        self._shade(layer, items, QgsColorRampShader.Type.Interpolated)
        layer.setBlendMode(QPainter.CompositionMode.CompositionMode_Multiply)  # over the hillshade
        return layer

    def _slope(self, path):
        layer = QgsRasterLayer(path, "Độ dốc (độ)", "gdal")
        items = [QgsColorRampShader.ColorRampItem(math.inf if s["to"] is None else s["to"], QColor(color),
                                                  f"{slope_range(s)} ({name.lower()})")
                 for s, color, name in zip(self.summary["slopes"], SLOPE_COLORS, SLOPE_NAMES)]
        self._shade(layer, items, QgsColorRampShader.Type.Discrete)
        layer.setBlendMode(QPainter.CompositionMode.CompositionMode_Multiply)
        return layer

    @staticmethod
    def _shade(layer, items, kind):
        ramp = QgsColorRampShader(items[0].value, items[-1].value, None, kind)
        ramp.setColorRampItemList(items)
        shader = QgsRasterShader()
        shader.setRasterShaderFunction(ramp)
        renderer = QgsSingleBandPseudoColorRenderer(layer.dataProvider(), 1, shader)
        layer.setRenderer(renderer)

    def _contours(self, path):
        layer = QgsVectorLayer(f"{path}|layername=contours", f"Đường đồng mức {self.summary['interval']:g} m", "ogr")
        root = QgsRuleBasedRenderer.Rule(None)
        for rule, width, name in (('"chinh" = 1', "0.35", "Đường cái"), ('"chinh" = 0', "0.15", "Đường con")):
            symbol = QgsLineSymbol.createSimple({"line_color": "120,72,32", "line_width": width})
            root.appendChild(QgsRuleBasedRenderer.Rule(symbol, 0, 0, rule, name))
        layer.setRenderer(QgsRuleBasedRenderer(root))
        text = QgsPalLayerSettings()
        text.fieldName = "CASE WHEN \"chinh\" = 1 THEN format_number(\"do_cao\", 0, 'vi') END"
        text.isExpression = True
        text.placement = QgsPalLayerSettings.Placement.Curved
        look = QgsTextFormat()
        font = QFont("Segoe UI")
        look.setFont(font)
        look.setSize(8)
        look.setColor(QColor(95, 52, 18))
        halo = QgsTextBufferSettings()
        halo.setEnabled(True)
        halo.setSize(0.8)
        look.setBuffer(halo)
        text.setFormat(look)
        layer.setLabeling(QgsVectorLayerSimpleLabeling(text))
        layer.setLabelsEnabled(True)
        return layer

    def show_terrain(self) -> bool:
        """The layers of the region on the map; the slope is there too, turned off."""
        added = {name: self._layer(name, make) for name, make in (
            ("hillshade.tif", self._hillshade), ("dem.tif", self._heights), ("slope.tif", self._slope),
            ("contours.gpkg", self._contours))}
        if any(layer is None for layer in added.values()):
            QMessageBox.warning(self, TITLE, "Không mở được kết quả (file đã bị xóa hoặc di chuyển?).")
            return False
        root = QgsProject.instance().layerTreeRoot()
        for name, layer in added.items():
            node = root.findLayer(layer.id())
            if node is not None:
                node.setItemVisibilityChecked(name != "slope.tif")
        self._zoom(added["dem.tif"])
        return True

    def _zoom(self, layer):
        if self.map_canvas is None:
            return
        crs = self.map_canvas.mapSettings().destinationCrs()
        try:
            extent = QgsCoordinateTransform(layer.crs(), crs, QgsProject.instance()).transformBoundingBox(layer.extent())
        except QgsCsException:
            return
        self.map_canvas.setExtent(extent)
        self.map_canvas.refresh()

    def _show_clicked(self, *_):
        if self.summary and self.show_terrain():
            minimize(self)

    # ------------------------------------------------------- seen from a point
    def show_view(self, view: dict) -> bool:
        def seen(path):
            layer = QgsRasterLayer(path, f"Nhìn thấy từ {view['name']}", "gdal")
            layer.setRenderer(QgsPalettedRasterRenderer(layer.dataProvider(), 1, [
                QgsPalettedRasterRenderer.Class(terrain.VISIBLE, QColor(255, 214, 0, 130), "Nhìn thấy"),
                QgsPalettedRasterRenderer.Class(terrain.HIDDEN, QColor(30, 30, 30, 110), "Bị che khuất")]))
            return layer

        def point(path):
            layer = QgsVectorLayer(f"{path}|layername=point", view["name"], "ogr")
            layer.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple(
                {"name": "triangle", "color": "227,73,72", "outline_color": "white", "size": "4.5"})))
            return layer

        layers = [self._layer(view["raster"], seen), self._layer(view["point"], point)]
        if None in layers:
            QMessageBox.warning(self, TITLE, "Không mở được kết quả của điểm này (file đã bị xóa hoặc di chuyển?).")
            return False
        # Only this point is visible among those of the region
        shown = {str(self.folder / v[key]) for v in self.summary["views"] for key in ("raster", "point")}
        for node in QgsProject.instance().layerTreeRoot().findLayers():
            if node.layer() is not None and node.layer().customProperty(LAYER_PROPERTY) in shown:
                node.setItemVisibilityChecked(node.layer() in layers)
        self._zoom(layers[0])
        return True

    def _show_view_clicked(self, *_):
        view = self.selected_view()
        if view is not None and self.map_canvas is not None and self.show_view(view):
            minimize(self)

    def _pick_view(self, *_):
        self._pick(POINT, "Bấm vào điểm đứng chân trên bản đồ (Esc để thôi)", self._view_picked)

    def _view_picked(self, points: list):
        spots = self._to_heights(points)
        if spots is None or self._running():
            restore(self)
            return
        self._save_settings()
        x, y = spots[0]
        args = [f"--view={x:.2f},{y:.2f}", "--observer", str(self.observer_spin.value()), "--target",
                str(self.target_spin.value()), "--radius", str(self.radius_spin.value() * 1000), "--output", str(self.folder)]
        name = self.view_name_edit.text().strip()
        self._start(args + ([f"--name={name}"] if name else []), viewing=True)

    # ---------------------------------------------------------------- picking
    def _pick(self, kind: str, hint: str, then):
        if self.map_canvas is not None and self.summary is not None:
            self.picker.start(kind, hint, then)

    def _dem(self):
        try:
            return gdal.Open(str(self.folder / "dem.tif"))
        except RuntimeError:  # with GDAL exceptions on
            return None

    def _heights_crs(self) -> QgsCoordinateReferenceSystem:
        return QgsRasterLayer(str(self.folder / "dem.tif"), "dem", "gdal").crs()

    def _to_heights(self, points: list) -> list[tuple[float, float]] | None:
        """From the map to the coordinates of the heights; None (and a message) when a point has no height."""
        ds = self._dem()
        if ds is None:
            QMessageBox.warning(self, TITLE, "Không mở được dữ liệu độ cao (file đã bị xóa hoặc di chuyển?).")
            return None
        transform = QgsCoordinateTransform(self.map_canvas.mapSettings().destinationCrs(), self._heights_crs(),
                                           QgsProject.instance())
        try:
            spots = [transform.transform(p) for p in points]
        except QgsCsException:
            spots = []
        if not spots or any(terrain.height_at(ds, p.x(), p.y()) is None for p in spots):
            QMessageBox.warning(self, TITLE, "Điểm vừa chọn nằm ngoài khu vực đã phân tích.")
            return None
        return [(p.x(), p.y()) for p in spots]

    # ---------------------------------------------------------------- profile
    def _pick_line(self, *_):
        self._pick(LINE, "Bấm trái từng điểm của đường, bấm phải để kết thúc (Esc để thôi)", self._line_picked)

    def _line_picked(self, points: list):
        spots = self._to_heights(points)
        if spots is not None and math.dist(spots[0], spots[1]) + len(spots) - 2 > 0:
            self.set_line(spots)
            self._draw_line(points)
        self.tabs.setCurrentIndex(2)
        restore(self)

    def _draw_line(self, points: list):
        self._remove_line()
        self._line_band = QgsRubberBand(self.map_canvas, QgsWkbTypes.GeometryType.LineGeometry)
        self._line_band.setColor(QColor("#e34948"))
        self._line_band.setWidth(3)
        for p in points:
            self._line_band.addPoint(p)

    def _remove_line(self):
        if self._line_band is not None:
            self.map_canvas.scene().removeItem(self._line_band)
            self._line_band = None

    def _clear_profile(self):
        self.profile_points = None
        self.chart.set_profile(None, None)
        self.profile_label.clear()
        self._remove_line()

    def _heights_changed(self, *_):
        if self.profile_points is not None:
            self.set_line(self.profile_points)

    def set_line(self, points: list[tuple[float, float]]):
        """Profile along the points (coordinates of the heights)."""
        distances, heights = terrain.profile(self._dem(), points)
        self.profile_points = points
        line = obstacle = None
        if len(points) == 2:
            line, obstacle = terrain.sight(distances, heights, self.observer_spin.value(), self.target_spin.value())
        self.chart.set_profile(distances, heights, line, obstacle)
        up, down = terrain.climb(heights)
        text = (f"Dài <b>{number(distances[-1] / 1000, 2)} km</b>, độ cao từ {number(np.nanmin(heights))} đến "
                f"{number(np.nanmax(heights))} m, tổng lên {number(up)} m, tổng xuống {number(down)} m.")
        if line is not None:
            eyes = f"mắt cao {number(self.observer_spin.value(), 1)} m, mục tiêu cao {number(self.target_spin.value(), 1)} m"
            if obstacle is None:
                text += f"<br>Từ điểm đầu <b>nhìn thấy</b> điểm cuối ({eyes})."
            else:
                text += (f"<br>Từ điểm đầu <b>không nhìn thấy</b> điểm cuối ({eyes}): bị che từ "
                         f"{number(distances[obstacle] / 1000, 2)} km, chỗ đất cao {number(heights[obstacle])} m.")
        self.profile_label.setText(text)
        self._update_buttons()

    def _save_profile(self, *_):
        path, _ = QFileDialog.getSaveFileName(self, "Lưu mặt cắt", str(self.folder / "mat_cat.png"),
                                              "Hình PNG (*.png);;Bảng số CSV (*.csv)")
        if path:
            self.save_profile(path)

    def save_profile(self, path: str) -> bool:
        try:
            if path.lower().endswith(".csv"):
                with open(path, "w", newline="", encoding="utf-8-sig") as f:
                    writer = csv.writer(f)
                    writer.writerow(["khoang_cach_m", "do_cao_m"])
                    writer.writerows([round(float(d), 1), "" if math.isnan(h) else round(float(h), 1)]
                                     for d, h in zip(self.chart.distances, self.chart.heights))
            elif not self.chart.image().save(path):
                raise OSError("không ghi được file")
        except OSError as e:
            QMessageBox.warning(self, TITLE, f"Không lưu được mặt cắt: {e}")
            return False
        notify_success(TITLE, "Đã lưu mặt cắt", path)
        return True

    # ------------------------------------------------------------------ close
    def done(self, result: int):
        if self._running():
            self._stopped = True
            self._runner.kill()
        self.picker.stop()
        self._remove_line()
        self._save_settings()
        super().done(result)
