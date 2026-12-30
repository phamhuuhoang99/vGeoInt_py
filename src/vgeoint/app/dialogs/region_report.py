"""Báo cáo tổng hợp nhiều khu vực: the period, the regions of Giám sát định kỳ with what was found, one Báo cáo tin."""

from qgis.PyQt.QtCore import QDate, Qt
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from vgeoint.app import region_report
from vgeoint.app.watches import KINDS
from vgeoint.common.utils import get_icon, settings

TITLE = "Báo cáo tổng hợp nhiều khu vực"
HEADERS = ["Khu vực", "Loại", "Lượt dùng được", "Lượt gần nhất", "Kết quả gần nhất", "Biến động trong kỳ"]
PERIODS = [("7 ngày qua", 7), ("14 ngày qua", 14), ("30 ngày qua", 30), ("90 ngày qua", 90), ("Tự chọn", 0)]
SETTINGS_KEY = "RegionReport/Days"


class RegionReportDialog(QDialog):
    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent)
        self.window_, self.map_canvas = parent, map_canvas
        self.scheduler = parent.watch_scheduler
        self.entries: list[region_report.Entry] = []
        self._left_out: set[str] = set()  # ids of the watches unticked by the user
        self._filling = False
        self.setWindowTitle(TITLE)
        self.setWindowIcon(get_icon("mIconReport.svg"))
        self.resize(980, 400)

        self.period_combo = QComboBox(self)
        for text, days in PERIODS:
            self.period_combo.addItem(text, days)
        self.start_date, self.end_date = QDateEdit(self), QDateEdit(self)
        for edit in (self.start_date, self.end_date):
            edit.setCalendarPopup(True)
            edit.setDisplayFormat("dd/MM/yyyy")
        self.end_date.setMaximumDate(QDate.currentDate())
        top = QHBoxLayout()
        for widget in (QLabel("Thời gian:", self), self.period_combo, QLabel("từ", self), self.start_date,
                       QLabel("đến", self), self.end_date):
            top.addWidget(widget)
        top.addStretch(1)

        self.table = QTableWidget(0, len(HEADERS), self)
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(len(HEADERS) - 1, QHeaderView.ResizeMode.Stretch)
        header.sectionResized.connect(lambda *_: self.table.resizeRowsToContents())
        self.table.itemChanged.connect(self._item_changed)
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        self.details_check = QCheckBox("Kèm chi tiết cả những khu vực không có biến động", self)
        self.report_btn = QPushButton("Lập báo cáo tin...", self)
        self.report_btn.clicked.connect(self._report)
        self.close_btn = QPushButton("Đóng", self)
        self.close_btn.clicked.connect(self.close)
        bottom = QHBoxLayout()
        bottom.addWidget(self.details_check)
        bottom.addStretch(1)
        bottom.addWidget(self.report_btn)
        bottom.addWidget(self.close_btn)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status_label)
        layout.addLayout(bottom)

        row = self.period_combo.findData(settings().value(SETTINGS_KEY, 7, type=int))
        self.period_combo.setCurrentIndex(max(0, row))
        self._period_chosen()
        self.period_combo.currentIndexChanged.connect(self._period_chosen)
        for edit in (self.start_date, self.end_date):
            edit.dateChanged.connect(self._date_edited)
        self._checks = self._state()
        self.scheduler.changed.connect(self._scheduler_changed)

    # ----------------------------------------------------------------- period
    def _period_chosen(self, *_):
        days = self.period_combo.currentData()
        if not days:
            return
        self._filling = True
        today = QDate.currentDate()
        self.end_date.setDate(today)
        self.start_date.setDate(today.addDays(-days))
        self._filling = False
        settings().setValue(SETTINGS_KEY, days)
        self.refresh()

    def _date_edited(self, *_):
        if not self._filling:
            self.period_combo.setCurrentIndex(self.period_combo.findData(0))
            self.refresh()

    # ------------------------------------------------------------------ table
    def _state(self) -> list:
        """`changed` also tells the progress of a check: the results are read again only when there are others."""
        return [(w.id, w.name, w.threshold, w.checked, w.summary, len(w.history)) for w in self.scheduler.watches]

    def _scheduler_changed(self, *_):
        state = self._state()
        if state != self._checks:
            self._checks = state
            self.refresh()

    def refresh(self, *_):
        start, end = self.start_date.date().toPyDate(), self.end_date.date().toPyDate()
        self.entries = [region_report.summarize(w, start, end) for w in self.scheduler.watches]
        self._filling = True
        self.table.setRowCount(len(self.entries))
        for r, e in enumerate(self.entries):
            cells = [e.watch.name, KINDS[e.watch.kind].name, str(len(e.usable)), e.latest, e.result, e.change]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip("; ".join(e.notes).capitalize() or text)
                font = item.font()
                font.setBold(e.changed)
                item.setFont(font)
                if c == 0:
                    item.setCheckState(Qt.CheckState.Unchecked if e.watch.id in self._left_out else Qt.CheckState.Checked)
                self.table.setItem(r, c, item)
        self._filling = False
        self.table.resizeRowsToContents()
        self._update()

    def _item_changed(self, item: QTableWidgetItem, *_):
        if self._filling or item.column() != 0:
            return
        key = self.entries[item.row()].watch.id
        (self._left_out.discard if item.checkState() == Qt.CheckState.Checked else self._left_out.add)(key)
        self._update()

    def chosen(self) -> list[region_report.Entry]:
        return [e for e in self.entries if e.watch.id not in self._left_out]

    def _update(self):
        chosen, changed = self.chosen(), [e for e in self.chosen() if e.changed]
        right_order = self.start_date.date() <= self.end_date.date()
        self.report_btn.setEnabled(bool(chosen) and right_order)
        if not self.entries:
            text = "Chưa theo dõi khu vực nào. Hãy thêm khu vực trong Giám sát định kỳ trước."
        elif not right_order:
            text = "Ngày bắt đầu phải trước ngày kết thúc."
        elif not chosen:
            text = "Hãy đánh dấu ít nhất một khu vực."
        else:
            text = f"{len(changed)}/{len(chosen)} khu vực có biến động từ mức báo trở lên (chữ đậm), có phần chi tiết và hình trong báo cáo."
            short = [e.watch.name for e in chosen if e.notes]
            if short:
                text += f" Số liệu chưa đủ kỳ: {', '.join(short)} (di chuột vào dòng để xem lý do)."
        self.status_label.setText(text)

    # ----------------------------------------------------------------- report
    def _report(self, *_):
        from vgeoint.app.dialogs.intel_report import open_section_report

        parts = region_report.sections(self.chosen(), self.start_date.date().toPyDate(), self.end_date.date().toPyDate(),
                                       self.details_check.isChecked())
        self.close()
        self.window_.region_report_dialog = open_section_report(self.window_, self.map_canvas, [s.key for s in parts],
                                                                 "regions", parts)

    def done(self, result: int):
        self.scheduler.changed.disconnect(self._scheduler_changed)
        super().done(result)
