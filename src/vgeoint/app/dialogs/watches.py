"""Giám sát định kỳ: the list of the watched regions, and the small dialog that adds or changes one."""

from qgis.PyQt.QtCore import QDateTime, Qt, QUrl
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from vgeoint.app.watches import KINDS, Watch, watch_of
from vgeoint.common.minimize import add_minimize_button
from vgeoint.common.utils import get_icon

TITLE = "Giám sát định kỳ"
HEADERS = ["Khu vực", "Loại", "Chu kỳ", "Kiểm tra gần nhất", "Lần tới", "Kết quả mới nhất"]
EMPTY = "Chưa theo dõi khu vực nào. Bấm “Thêm khu vực”, chọn loại giám sát, rồi bấm “Theo dõi định kỳ...” trong hộp thoại đó."
NOTE = ("Phần mềm chỉ kiểm tra khi đang mở, lần lượt từng khu vực. Không có ảnh mới thì không tải lại (điểm cháy thì lần nào cũng "
        "cập nhật). Lần đầu dùng làm mốc "
        "để so sánh; các lần sau có thay đổi thì hiện thông báo ở cửa sổ chính. Vệ tinh vài ngày mới chụp lại một lần nên "
        "đây không phải giám sát tức thời.")


def every_text(days: int) -> str:
    return "Hằng ngày" if days == 1 else f"{days} ngày"


class WatchEditDialog(QDialog):
    """Name, how often, and from what change to tell: for a new watch (`source`: a monitoring dialog) or an old one."""

    def __init__(self, parent, kind: str, watch: Watch | None = None, name: str = ""):
        super().__init__(parent)
        about = KINDS[kind]
        self.setWindowTitle("Sửa theo dõi định kỳ" if watch else "Theo dõi định kỳ khu vực này")
        self.setWindowIcon(get_icon("DateTime.svg"))
        self.name_edit = QLineEdit(watch.name if watch else name, self)
        self.name_edit.setPlaceholderText("ví dụ: cảng Cam Ranh")
        self.name_edit.setMinimumWidth(260)
        self.every_spin = QSpinBox(self)
        self.every_spin.setRange(1, 60)
        self.every_spin.setPrefix("mỗi ")
        self.every_spin.setSuffix(" ngày")
        self.every_spin.setValue(watch.every if watch else about.every)
        self.threshold_spin = QDoubleSpinBox(self)
        whole = kind in ("sea", "fire")
        self.threshold_spin.setDecimals(0 if whole else 1)
        self.threshold_spin.setRange(1 if whole else 0.1, 100_000)
        self.threshold_spin.setSuffix(about.unit)
        self.threshold_spin.setValue(watch.threshold if watch else about.threshold)
        form = QFormLayout(self)
        form.addRow("Tên khu vực:", self.name_edit)
        form.addRow("Kiểm tra:", self.every_spin)
        form.addRow(about.question, self.threshold_spin)
        if kind == "fire":
            form.addRow(QLabel("Vùng đã cháy lan thêm trên ảnh Sentinel-2 thì luôn báo.", self))
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        self.ok_btn = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_btn.setText("Lưu" if watch else "Bắt đầu theo dõi")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Hủy")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        form.addRow(self.buttons)
        self.name_edit.textChanged.connect(self._update)
        self._update()

    def _update(self, *_):
        self.ok_btn.setEnabled(bool(self.name_edit.text().strip()))

    def values(self) -> tuple[str, int, float]:
        return self.name_edit.text().strip(), self.every_spin.value(), self.threshold_spin.value()


def add_watch(source) -> Watch | None:
    """From the button of a monitoring dialog, whose inputs have been checked."""
    window = source.parentWidget()
    kind = source.script.removesuffix("_monitor.py")
    ask = add_minimize_button(WatchEditDialog(source, kind, name=source.area_edit.text().strip()))
    if ask.exec() != QDialog.DialogCode.Accepted:
        return None
    name, every, threshold = ask.values()
    source.area_edit.setText(name)
    watch = watch_of(source, name, every, threshold)
    window.watch_scheduler.add(watch)
    return watch


class WatchesDialog(QDialog):
    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent)
        self.window_ = parent
        self.scheduler = parent.watch_scheduler
        self.setWindowTitle(TITLE)
        self.setWindowIcon(get_icon("DateTime.svg"))
        self.resize(1060, 420)
        self._filling = False

        self.table = QTableWidget(0, len(HEADERS), self)
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(len(HEADERS) - 1, QHeaderView.ResizeMode.Stretch)
        header.sectionResized.connect(lambda *_: self.table.resizeRowsToContents())  # the text takes other lines
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.itemChanged.connect(self._item_changed)
        self.table.itemDoubleClicked.connect(self._view)
        self.empty_label = QLabel(EMPTY, self)
        self.empty_label.setWordWrap(True)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.add_btn = QPushButton("Thêm khu vực", self)
        menu = QMenu(self.add_btn)
        for kind, about in KINDS.items():
            menu.addAction(about.name).triggered.connect(lambda *_, k=kind: self._add(k))
        self.add_btn.setMenu(menu)
        self.view_btn = QPushButton("Xem trên bản đồ", self)
        self.view_btn.clicked.connect(self._view)
        self.report_btn = QPushButton("Lập báo cáo tin...", self)
        self.report_btn.clicked.connect(self._report)
        self.regions_btn = QPushButton("Báo cáo tổng hợp...", self)
        self.regions_btn.setToolTip("Một báo cáo tin chung cho nhiều khu vực trong một khoảng thời gian")
        self.regions_btn.clicked.connect(self._region_report)
        self.check_btn = QPushButton("Kiểm tra ngay", self)
        self.check_btn.clicked.connect(self._check)
        self.edit_btn = QPushButton("Sửa...", self)
        self.edit_btn.clicked.connect(self._edit)
        self.folder_btn = QPushButton("Mở thư mục", self)
        self.folder_btn.clicked.connect(self._open_folder)
        self.remove_btn = QPushButton("Bỏ theo dõi", self)
        self.remove_btn.clicked.connect(self._remove)
        self.close_btn = QPushButton("Đóng", self)
        self.close_btn.clicked.connect(self.close)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        row = QHBoxLayout()
        for button in (self.add_btn, self.view_btn, self.report_btn, self.regions_btn, self.check_btn, self.edit_btn,
                       self.folder_btn, self.remove_btn):
            row.addWidget(button)
        row.addStretch(1)
        row.addWidget(self.close_btn)
        note = QLabel(NOTE, self)
        note.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.empty_label, 1)
        layout.addWidget(note)
        layout.addLayout(row)
        self.scheduler.changed.connect(self.refresh)
        self.refresh()

    # ------------------------------------------------------------------ table
    def selected(self) -> Watch | None:
        row = self.table.currentRow()
        return self.scheduler.watches[row] if 0 <= row < len(self.scheduler.watches) else None

    def _cells(self, w: Watch) -> list[str]:
        checked = QDateTime.fromString(w.checked, Qt.DateFormat.ISODate).toString("dd/MM/yyyy HH:mm") if w.checked else "Chưa"
        if self.scheduler.current is w:
            upcoming = f"Đang kiểm tra {self.scheduler.progress}%"
        elif self.scheduler.waiting(w):
            upcoming = "Đang chờ đến lượt"
        elif not w.active:
            upcoming = "Tạm dừng"
        elif w.failed:
            upcoming = "Thử lại sau"
        else:
            upcoming = w.next_date().toString("dd/MM/yyyy")
        text = w.text
        if w.error:
            text = f"Lần kiểm tra vừa rồi không xong: {w.error}" + (f" (trước đó: {text})" if text else "")
        elif w.alert:
            text = f"Có thay đổi: {text}"
        return [w.name, KINDS[w.kind].name, every_text(w.every), checked, upcoming, text]

    def refresh(self, *_):
        self._filling = True
        watches = self.scheduler.watches
        row = self.table.currentRow()
        self.table.setRowCount(len(watches))
        for r, w in enumerate(watches):
            for c, text in enumerate(self._cells(w)):
                item = self.table.item(r, c)
                if item is None:
                    item = QTableWidgetItem()
                    self.table.setItem(r, c, item)
                item.setText(text)
                item.setToolTip("Bỏ chọn để tạm dừng theo dõi" if c == 0 else text)
                font = item.font()
                font.setBold(w.alert)
                item.setFont(font)
                if c == 0:
                    item.setCheckState(Qt.CheckState.Checked if w.active else Qt.CheckState.Unchecked)
        self._filling = False
        if watches and row < 0:
            self.table.selectRow(next((i for i, w in enumerate(watches) if w.alert), 0))
        self.table.resizeRowsToContents()
        self.table.setVisible(bool(watches))
        self.empty_label.setVisible(not watches)
        self._update_buttons()

    def _item_changed(self, item: QTableWidgetItem, *_):
        if self._filling or item.column() != 0:
            return
        self.scheduler.watches[item.row()].active = item.checkState() == Qt.CheckState.Checked
        self.scheduler.save()

    def _update_buttons(self, *_):
        w = self.selected()
        running = w is not None and self.scheduler.current is w
        self.view_btn.setEnabled(w is not None and bool(w.summary))
        self.report_btn.setEnabled(w is not None and bool(w.summary) and w.index is not None)
        self.regions_btn.setEnabled(any(w.summary for w in self.scheduler.watches))
        self.check_btn.setEnabled(w is not None and not self.scheduler.waiting(w))
        self.check_btn.setText("Dừng kiểm tra" if running else "Kiểm tra ngay")
        for button in (self.edit_btn, self.folder_btn, self.remove_btn):
            button.setEnabled(w is not None)

    # ---------------------------------------------------------------- buttons
    def _add(self, kind: str):
        self.close()
        self.window_.main_controller.open_monitor(kind)

    def _view(self, *_):
        w = self.selected()
        if w is not None and w.summary:
            self.close()
            self.window_.main_controller.open_watch(w)

    def _report(self, *_):
        w = self.selected()
        if w is not None:
            self.close()
            self.window_.main_controller.open_watch(w, report=True)

    def _region_report(self, *_):
        self.close()
        self.window_.main_controller.region_report()

    def _check(self, *_):
        w = self.selected()
        if w is None:
            return
        if self.scheduler.current is w:
            self.scheduler.stop()
        else:
            self.scheduler.check_now(w)

    def _edit(self, *_):
        w = self.selected()
        ask = add_minimize_button(WatchEditDialog(self, w.kind, w))
        if ask.exec() == QDialog.DialogCode.Accepted:
            w.name, w.every, w.threshold = ask.values()
            self.scheduler.save()

    def _open_folder(self, *_):
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.selected().folder))

    def _remove(self, *_):
        w = self.selected()
        answer = QMessageBox.question(self, TITLE, f"Bỏ theo dõi “{w.name}”?\n\nCác kết quả đã có vẫn được giữ trong thư mục:\n{w.folder}")
        if answer == QMessageBox.StandardButton.Yes:
            self.scheduler.remove(w)

    def done(self, result: int):
        self.scheduler.changed.disconnect(self.refresh)
        super().done(result)
