"""The list of the objects of the open page. What is selected is shown; what is typed narrows it down."""

import unicodedata

from qgis.PyQt.QtCore import QCollator, QLocale, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtSql import QSqlQuery
from qgis.PyQt.QtWidgets import QAbstractItemView, QHeaderView, QLabel, QTableWidgetItem, QVBoxLayout, QWidget

from vgeoint.common.ui import load_ui_class
from vgeoint.engine.defines import make_ido

Ui_ObjectTableWidget = load_ui_class("engine", "ObjectTableWidget")

IDO_ROLE = Qt.ItemDataRole.UserRole
PLAIN_ROLE = Qt.ItemDataRole.UserRole + 1

_collator = QCollator(QLocale("vi_VN"))
_collator.setNumericMode(True)  # T-62 before T-100
_collator.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)


def _text(value) -> str:
    return "" if value is None else str(value)


def plain(text: str) -> str:
    """Without accents and capitals: "tau san bay" finds "Tàu sân bay"."""
    text = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return "".join(c for c in text if not unicodedata.combining(c))


class _Item(QTableWidgetItem):
    def __init__(self, text: str):
        super().__init__(text)
        self.setToolTip(text)

    def __lt__(self, other):
        return _collator.compare(self.text(), other.text()) < 0


class ObjectTableWidget(QWidget, Ui_ObjectTableWidget):
    show_detail_object_id = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)
        self._code = ""
        self._words: list[str] = []
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setTabKeyNavigation(False)
        self.table.setWordWrap(False)
        # The style of Windows 11 writes in black on its dark blue
        self.table.setStyleSheet("QTableView::item:selected { background: #cce4f7; color: black; }")
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)  # columns fill the table
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.horizontalHeader().setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        self.emptyLbl = QLabel(self.table.viewport())
        self.emptyLbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.emptyLbl.setWordWrap(True)
        self.emptyLbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        QVBoxLayout(self.table.viewport()).addWidget(self.emptyLbl)

        # Not at once: with an arrow key held down only the object it stops at is loaded
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self._show_detail)
        self.table.currentCellChanged.connect(self._row_changed)
        self.table.cellClicked.connect(lambda *_: self._timer.start())  # the one selected already: show it again

    def _row_changed(self, row: int, _col: int, old_row: int, _old_col: int):
        if row >= 0 and row != old_row:
            self._timer.start()

    def _show_detail(self):
        if ido := self.current_ido():
            self.show_detail_object_id.emit(ido)

    def current_ido(self) -> str:
        item = self.table.item(self.table.currentRow(), 0)
        return item.data(IDO_ROLE) if item is not None else ""

    def code(self) -> str:
        return self._code

    def set_code(self, code: str):
        self._code = code
        if code in ("XET", "TTL"):
            headers = ["Tên", "Nước sở hữu"]
        else:
            headers = ["Tên", "Kiểu đối tượng", "Loại đối tượng"]
        self._timer.stop()
        self.table.setRowCount(0)
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.horizontalHeader().setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        for i in range(self.table.columnCount()):
            item = self.table.horizontalHeaderItem(i)
            font = item.font()
            font.setBold(True)
            item.setFont(font)

    def set_query_result(self, query: QSqlQuery):
        """Fill the table from rows (id, name, text2[, text3 for MBA and TAU]). The selected object stays selected."""
        selected = self.current_ido()
        self.table.blockSignals(True)
        self.table.setSortingEnabled(False)  # a row would move while it is being filled
        self.table.setRowCount(0)
        columns = self.table.columnCount()
        while query.next():
            row = self.table.rowCount()
            self.table.insertRow(row)
            texts = [_text(query.value(i + 1)) for i in range(columns)]
            for col, text in enumerate(texts):
                self.table.setItem(row, col, _Item(text))
            first = self.table.item(row, 0)
            first.setData(IDO_ROLE, make_ido(self._code, int(query.value(0))))
            first.setData(PLAIN_ROLE, plain(" ".join(texts)))
        self.table.setSortingEnabled(True)
        self._select(selected)
        self.table.blockSignals(False)
        self._narrow()

    def _select(self, ido: str):
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).data(IDO_ROLE) == ido:
                self.table.setCurrentCell(row, 0)
                return
        self.table.setCurrentCell(-1, -1)

    def clear_selection(self):
        self._timer.stop()
        self.table.setCurrentCell(-1, -1)

    def select_first(self, *_):
        """The first one that is not hidden."""
        for row in range(self.table.rowCount()):
            if not self.table.isRowHidden(row):
                self.table.setCurrentCell(row, 0)
                return

    def set_filter_text(self, text: str):
        """Only the objects that have every word, in any column."""
        self._words = plain(text).split()
        self._narrow()

    def _narrow(self):
        total, shown = self.table.rowCount(), 0
        for row in range(total):
            text = self.table.item(row, 0).data(PLAIN_ROLE)
            found = all(word in text for word in self._words)
            self.table.setRowHidden(row, not found)
            shown += found
        self.noticeLbl.setText(f"{shown} đối tượng" if shown == total else f"{shown} / {total} đối tượng")
        self.emptyLbl.setVisible(not shown)
        self.emptyLbl.setText("Không có đối tượng nào khớp với từ đang tìm." if total else
                              "Không có đối tượng nào.\nThử bớt điều kiện trong Bộ lọc, hoặc thêm đối tượng"
                              " ở mục Cơ sở dữ liệu.")
