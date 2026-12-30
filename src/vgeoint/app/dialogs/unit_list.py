"""Nạp danh sách của đơn vị: an Excel or CSV file with names and positions goes on the map and, when wanted, into the Sổ mục
tiêu. Not in the C++ app. Reading the file: vgeoint.app.unit_list.
"""

from pathlib import Path

from qgis.core import (
    QgsGeometry,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QDir, Qt, QTimer
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from vgeoint.app import coordinates as cd
from vgeoint.app import target_book as tb
from vgeoint.app import unit_list as ul
from vgeoint.app.dialogs._map_run import MapRunDialog
from vgeoint.app.intel_report import lat_text, lon_text
from vgeoint.common.utils import get_icon, settings

TITLE = "Nạp danh sách của đơn vị"
GROUP = "Danh sách của đơn vị"  # in the layer panel
SETTINGS_GROUP = "UnitList"
LAYER_PROPERTY = "vgeoint/unit_list"  # the path of the file, or "nhom"
PURPLE = "#8a5cd1"
FILES = "Danh sách (*.xlsx *.xlsm *.xls *.ods *.csv *.txt *.tsv)"
GOOD_HEADERS = ["Dòng", "Tên", "Loại", "Tọa độ (WGS-84)", "MGRS", "Ghi chú"]
WRONG_HEADERS = ["Dòng", "Tên", "Ghi trong tệp", "Lý do"]
COLUMNS = [("first", "Vĩ độ, X hoặc cả tọa độ:"), ("second", "Kinh độ hoặc Y:"), ("name", "Tên:"), ("type", "Loại:"),
           ("note", "Ghi chú:"), ("day", "Ngày:")]
START = ("Chọn tệp Excel hoặc CSV có tên và tọa độ. Phần mềm tự tìm cột và đưa các điểm lên bản đồ. Tọa độ là kinh vĩ độ, VN-2000, "
         "UTM hoặc MGRS đều được.")


class UnitListDialog(MapRunDialog):
    TITLE, LAYER_PROPERTY = TITLE, LAYER_PROPERTY
    COMPACT, WIDE = (520, 150), (760, 560)

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent, map_canvas)
        self.setWindowIcon(get_icon("mActionOpenTable.svg"))
        self.path = ""
        self.tables: list[ul.Table] = []
        self.layout_: ul.Layout | None = None
        self.result = ul.Result()
        self._stated = (None, None)  # the system, as the file says it
        self._chosen: set[str] = set()  # "geo", "plane": what the user chose
        self._added = False  # these points are in the book
        self._filling = False
        self._zoom_later = QTimer(self)  # an empty map takes its own extent from its first layer: after that
        self._zoom_later.setSingleShot(True)
        self._zoom_later.setInterval(50)
        self._zoom_later.timeout.connect(self._zoom_to_all)
        self.setAcceptDrops(True)
        self._build_ui()
        self.resize(*self.COMPACT)
        self._say(START)
        self._update()

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        self.report_btn.hide()
        self.pick_btn.clicked.connect(self._choose_clicked)
        self.again_btn = QPushButton("Đọc lại tệp", self)
        self.again_btn.setToolTip("Sau khi sửa các dòng sai và lưu tệp")
        self.again_btn.clicked.connect(self._again_clicked)

        self.sheet_label, self.sheet_combo = QLabel("Trang tính:", self), QComboBox(self)
        self.sheet_combo.currentIndexChanged.connect(self._sheet_changed)
        self.system_label = QLabel("Hệ tọa độ:", self)
        self.degree_combo, self.plane_combo = QComboBox(self), QComboBox(self)
        for text, data in cd.DEGREE_SYSTEMS:
            self.degree_combo.addItem(text, data)
        for text, data in cd.plane_systems():
            self.plane_combo.addItem(text, data)
        self.degree_combo.activated.connect(lambda *_: self._system_chosen("geo"))
        self.plane_combo.activated.connect(lambda *_: self._system_chosen("plane"))
        self.outside_check = QCheckBox("Nhận cả điểm ngoài Việt Nam", self)
        self.outside_check.toggled.connect(self._outside_toggled)

        self.good_table = self._table(GOOD_HEADERS)
        self.good_table.setToolTip("Bấm vào một dòng để đến điểm đó trên bản đồ")
        self.good_table.itemClicked.connect(self._point_clicked)
        self.wrong_table = self._table(WRONG_HEADERS)
        self.tabs = QTabWidget(self)
        self.tabs.addTab(self.good_table, "")
        self.tabs.addTab(self.wrong_table, "")

        self.details_btn.setText("Chọn cột")
        self.details_btn.setToolTip("Khi phần mềm nhận nhầm cột")
        grid = QGridLayout(self.details)
        grid.setContentsMargins(0, 0, 0, 0)
        self.column_combos: dict[str, QComboBox] = {}
        for i, (key, text) in enumerate(COLUMNS):
            combo = self.column_combos[key] = QComboBox(self.details)
            combo.activated.connect(self._columns_chosen)
            grid.addWidget(QLabel(text, self.details), i // 2, i % 2 * 2)
            grid.addWidget(combo, i // 2, i % 2 * 2 + 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        self.copy_btn = QPushButton("Chép dòng sai", self)
        self.copy_btn.setToolTip("Chép các dòng sai để dán vào Excel hoặc gửi lại người lập danh sách")
        self.copy_btn.clicked.connect(self._copy_wrong)
        self.book_btn = QPushButton(self)
        self.book_btn.clicked.connect(self._book_clicked)
        close_btn = QPushButton("Đóng", self)
        close_btn.clicked.connect(self.close)

        main = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(self.pick_btn, 1)
        row.addWidget(self.again_btn)
        main.addLayout(row)
        main.addWidget(self.message)
        row = QHBoxLayout()
        for w in (self.sheet_label, self.sheet_combo, self.system_label, self.degree_combo, self.plane_combo, self.outside_check):
            row.addWidget(w)
        row.addStretch(1)
        main.addLayout(row)
        main.addWidget(self.details)
        main.addWidget(self.tabs, 1)
        main.addStretch(0)
        row = QHBoxLayout()
        row.addWidget(self.details_btn)
        row.addWidget(self.copy_btn)
        row.addStretch(1)
        row.addWidget(self.book_btn)
        row.addWidget(close_btn)
        main.addLayout(row)
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)

    def _table(self, headers: list[str]) -> QTableWidget:
        table = QTableWidget(0, len(headers), self)
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().hide()
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table.horizontalHeader().setStretchLastSection(True)
        return table

    def _show_details(self, shown: bool, *_):
        self.details.setVisible(shown)
        self.details_btn.setText("Ẩn chọn cột" if shown else "Chọn cột")

    def _shown_layer(self):
        return None

    def _update(self, *_):
        loaded, points = bool(self.tables), self.points_taken()
        self.pick_btn.setText("Chọn tệp khác..." if loaded else "Chọn tệp Excel hoặc CSV...")
        self.again_btn.setVisible(bool(self.path))
        self.tabs.setVisible(loaded)
        self.tabs.setTabText(0, f"Lên bản đồ ({len(points)})")
        self.tabs.setTabText(1, f"Dòng sai ({len(self.wrong_rows())})")
        several = len(self.tables) > 1
        self.sheet_label.setVisible(several)
        self.sheet_combo.setVisible(several)
        kinds = self.result.kinds
        self.system_label.setVisible(bool(kinds & {"geo", "plane"}))
        self.degree_combo.setVisible("geo" in kinds)
        self.plane_combo.setVisible("plane" in kinds)
        self.outside_check.setVisible(any(p.outside for p in self.result.points))
        self.details_btn.setEnabled(loaded)
        self.copy_btn.setEnabled(bool(self.wrong_rows()))
        self.book_btn.setEnabled(bool(points))
        self.book_btn.setText("Mở Sổ mục tiêu" if self._added else "Đưa vào Sổ mục tiêu")

    # ------------------------------------------------------------------- file
    def dragEnterEvent(self, event):
        if self._dropped(event):
            event.acceptProposedAction()

    def dropEvent(self, event):
        path = self._dropped(event)
        if path:
            event.acceptProposedAction()
            self.open_file(path)

    @staticmethod
    def _dropped(event) -> str:
        paths = [u.toLocalFile() for u in event.mimeData().urls()] if event.mimeData().hasUrls() else []
        return next((p for p in paths if Path(p).suffix.lower() in (*ul.SHEETS, *ul.TEXTS)), "")

    def _choose_clicked(self, *_):
        folder = settings().value(f"{SETTINGS_GROUP}/Folder", "") or QDir.home().filePath("Documents")
        path, _ = QFileDialog.getOpenFileName(self, "Chọn danh sách", folder, FILES)
        if path:
            settings().setValue(f"{SETTINGS_GROUP}/Folder", str(Path(path).parent))
            self.open_file(path)

    def _again_clicked(self, *_):
        self.open_file(self.path, again=True)

    def open_file(self, path: str, again: bool = False):
        """`again`: the same file after it was corrected; the sheet and the system that were chosen stay."""
        sheet = self.sheet_combo.currentText() if again else ""
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            tables = ul.read_file(path)
        except ul.ListError as e:
            self._say(str(e), wrong=True)  # what was read before stays
            return
        finally:
            QApplication.restoreOverrideCursor()
        first = not self.tables
        self.path, self.tables = path, tables
        if not again:
            self._chosen.clear()
        layouts = [ul.find_layout(t) for t in tables]
        names = [t.name for t in tables]
        best = names.index(sheet) if sheet in names else next((i for i, f in enumerate(layouts) if f.first is not None), 0)
        self._filling = True
        self.sheet_combo.clear()
        self.sheet_combo.addItems(names)
        self.sheet_combo.setCurrentIndex(best)
        self._filling = False
        if first:
            self._widen()
        self._take_sheet(layouts[best])

    def _widen(self):
        """Room for the tables; the right edge stays where it is."""
        right, area = self.geometry().right(), self.screen().availableGeometry()
        self.tabs.show()
        self.resize(*self.WIDE)
        self.move(max(area.left(), right - self.width()), max(area.top(), min(self.y(), area.bottom() - self.frameGeometry().height())))

    def table(self) -> ul.Table:
        return self.tables[max(self.sheet_combo.currentIndex(), 0)]

    def _sheet_changed(self, *_):
        if not self._filling and self.tables:
            self._chosen.clear()
            self._take_sheet(ul.find_layout(self.table()))

    def _take_sheet(self, layout: ul.Layout):
        self.layout_ = layout
        names = ul.column_names(self.table(), layout)
        for key, combo in self.column_combos.items():
            combo.clear()
            combo.addItem("(chung một cột)" if key == "second" else "(không có)", None)
            for c, name in enumerate(names):
                combo.addItem(name, c)
            chosen = getattr(layout, key)
            combo.setCurrentIndex(0 if chosen is None else chosen + 1)
        self._take_system()
        self.read()
        if self.layout_.first is None:
            self.details_btn.setChecked(True)

    def _take_system(self):
        """What the file says; else what was used last."""
        self._stated = datum, plane = ul.stated_system(self.table(), self.layout_, Path(self.path).stem)
        if "geo" not in self._chosen:
            self.degree_combo.setCurrentIndex(max(self.degree_combo.findData(datum or "wgs"), 0))
        if "plane" not in self._chosen:
            last = settings().value(f"{SETTINGS_GROUP}/Plane", "")
            self.plane_combo.setCurrentIndex(max(self.plane_combo.findData(plane or last), 0))

    def _columns_chosen(self, *_):
        for key, combo in self.column_combos.items():
            setattr(self.layout_, key, combo.currentData())
        self._take_system()
        self.read()

    def _system_chosen(self, kind: str):
        self._chosen.add(kind)
        if kind == "plane":
            settings().setValue(f"{SETTINGS_GROUP}/Plane", self.plane_combo.currentData())
        self.read()

    # ----------------------------------------------------------------- points
    def read(self):
        """The points again, after a change of the file, the columns or the system."""
        self.result = ul.read_points(self.table(), self.layout_, self.degree_combo.currentData(), self.plane_combo.currentData())
        outside = sum(p.outside for p in self.result.points)
        self.outside_check.blockSignals(True)
        self.outside_check.setChecked(0 < outside and outside * 2 > len(self.result.points))  # a list of another country
        self.outside_check.blockSignals(False)
        self._show()

    def _outside_toggled(self, *_):
        self._show()

    def points_taken(self) -> list[ul.Point]:
        everywhere = self.outside_check.isChecked()
        return [p for p in self.result.points if everywhere or not p.outside]

    def wrong_rows(self) -> list[ul.Wrong]:
        taken = self.outside_check.isChecked()
        out = [ul.Wrong(p.line, p.name, p.written, ul.OUTSIDE) for p in self.result.points if p.outside and not taken]
        return sorted([*self.result.wrong, *out], key=lambda w: w.line)

    def _show(self):
        self._added = False
        points, wrong = self.points_taken(), self.wrong_rows()
        self._fill(self.good_table, [[str(p.line), p.name, p.type, f"{lat_text(p.lat)}, {lon_text(p.lon)}", self._mgrs(p), p.note]
                                     for p in points])
        self._fill(self.wrong_table, [[str(w.line), w.name, w.written, w.reason] for w in wrong])
        self._show_layer(points)
        self.tabs.setCurrentIndex(0 if points or not wrong else 1)
        self._say_result(points, wrong)
        self._update()

    @staticmethod
    def _mgrs(p: ul.Point) -> str:
        try:
            return cd.mgrs(p.lon, p.lat)
        except cd.CoordinateError:
            return ""

    @staticmethod
    def _fill(table: QTableWidget, rows: list[list[str]]):
        table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                table.setItem(r, c, item)
        for c in range(table.columnCount() - 1):  # the last one takes what is left
            table.resizeColumnToContents(c)
            table.setColumnWidth(c, min(table.columnWidth(c), 230))

    def _say_result(self, points, wrong):
        if self.layout_.first is None:
            self._say("Không tìm thấy cột tọa độ. Hãy chỉ ra cột ở bên dưới.", wrong=True)
            return
        if not points:
            self._say("Không dòng nào đọc được tọa độ. Xem lý do từng dòng, hoặc chọn lại cột ở Chọn cột.", wrong=True)
            return
        text = f"<b>{len(points)} điểm đã lên bản đồ.</b>"
        if wrong:
            text += f" {len(wrong)} dòng bị bỏ lại, xem ở mục Dòng sai."
        kinds = self.result.kinds
        if "plane" in kinds and not self._stated[1] and "plane" not in self._chosen:
            text += (f"<br><b>Tệp không ghi rõ hệ tọa độ</b>, đang hiểu là {self.plane_combo.currentText()}. Nếu các điểm lệch chỗ "
                     "thì chọn lại hệ.")
        elif "geo" in kinds and not self._stated[0] and "geo" not in self._chosen:
            text += "<br>Tệp không ghi hệ tọa độ, đang hiểu là WGS 84 (GPS). Nếu là VN-2000 thì chọn lại, lệch khoảng 200 m."
        if "plane" in kinds and all(p.outside for p in points):
            text += "<br><b>Các điểm nằm ngoài Việt Nam</b>: hãy kiểm tra lại hệ tọa độ."
        self._say(text)

    def _copy_wrong(self, *_):
        rows = [WRONG_HEADERS, *([str(w.line), w.name, w.written, w.reason] for w in self.wrong_rows())]
        QApplication.clipboard().setText("\n".join("\t".join(r) for r in rows))
        self._say(f"Đã chép {len(rows) - 1} dòng sai. Dán được vào Excel, Word hoặc tin nhắn.")

    # -------------------------------------------------------------------- map
    def _show_layer(self, points: list[ul.Point]):
        """One layer for a file; the lists loaded before stay beside it."""
        project, root = QgsProject.instance(), QgsProject.instance().layerTreeRoot()
        self._remove_layers(self.path)
        group = next((g for g in root.findGroups(True) if g.customProperty(LAYER_PROPERTY)), None)
        if not points:
            if group is not None and not group.children():
                group.parent().removeChildNode(group)
            return
        if group is None:
            group = root.insertGroup(0, GROUP)
            group.setCustomProperty(LAYER_PROPERTY, "nhom")
        layer = QgsVectorLayer("Point?crs=EPSG:4326&field=ten:string&field=loai:string&field=ghi_chu:string&field=ngay:string"
                               "&field=mgrs:string&field=dong:integer", Path(self.path).stem, "memory")
        self._features(layer, [([p.name, p.type, p.note, tb.day_text(p.day) if p.day else "", self._mgrs(p), p.line],
                                QgsGeometry.fromPointXY(QgsPointXY(p.lon, p.lat))) for p in points])
        layer.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple(
            {"name": "circle", "color": PURPLE, "outline_color": "white", "outline_width": "0.4", "size": "3.4"})))
        self._label(layer, "ten")
        layer.setCustomProperty(LAYER_PROPERTY, self.path)
        layer.setCustomProperty("skipMemoryLayersCheck", 1)
        project.addMapLayer(layer, False)
        group.insertLayer(0, layer)
        self._zoom_later.start()

    def _zoom_to_all(self, *_):
        points = self.points_taken()
        if self.map_canvas is not None and points:
            box = QgsRectangle()
            box.setNull()
            for p in points:
                box.combineExtentWith(p.lon, p.lat)
            self._zoom(box)

    def _point_clicked(self, item: QTableWidgetItem, *_):
        points = self.points_taken()
        if self.map_canvas is None or item.row() >= len(points):
            return
        p = points[item.row()]
        self._zoom(QgsRectangle(p.lon - 0.004, p.lat - 0.004, p.lon + 0.004, p.lat + 0.004))
        self.map_canvas.flashGeometries([QgsGeometry.fromPointXY(QgsPointXY(p.lon, p.lat))], cd.geographic())

    # ------------------------------------------------------------------- book
    def _book_clicked(self, *_):
        if self._added:
            self.open_book()
        else:
            self.add_to_book()

    def add_to_book(self):
        from vgeoint.app.dialogs.target_book import book_folder

        try:
            added, there = ul.add_to_book(tb.Book(book_folder()), self.points_taken(), Path(self.path).name)
        except tb.BookError as e:
            self._say(str(e), wrong=True)
            return
        self._added = True
        text = f"<b>Đã đưa {added} mục tiêu vào Sổ mục tiêu.</b>" if added else "<b>Không có mục tiêu mới.</b>"
        if there:
            text += f" {there} mục tiêu đã có trong sổ từ trước (cùng tên, cùng chỗ) nên không thêm lại."
        self._say(text)
        dialog = self._open_book_dialog()
        if dialog is not None:
            dialog.reload()
            self._hide_names()
        self._update()

    @staticmethod
    def _open_book_dialog() -> QWidget | None:
        from vgeoint.app.dialogs.target_book import TargetBookDialog

        return next((w for w in QApplication.topLevelWidgets() if isinstance(w, TargetBookDialog) and w.isVisible()), None)

    def _hide_names(self):
        """The book writes the same names at the same places."""
        for layer in QgsProject.instance().mapLayers().values():
            if layer.customProperty(LAYER_PROPERTY) == self.path:
                layer.setLabelsEnabled(False)
                layer.triggerRepaint()

    def open_book(self):
        self._hide_names()
        dialog = self._open_book_dialog()
        if dialog is not None:
            dialog.raise_()
            dialog.activateWindow()
            return
        controller = getattr(self.parentWidget(), "main_controller", None)
        if controller is not None:
            controller.target_book()
