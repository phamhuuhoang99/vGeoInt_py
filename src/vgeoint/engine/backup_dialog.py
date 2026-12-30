"""The copies of the data, and the data of other machines: made, looked at, brought in. Not in the C++ app."""

import logging
from os.path import exists
from pathlib import Path
from sqlite3 import Error as SqliteError

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from vgeoint.common.minimize import add_minimize_button
from vgeoint.catalog.explorer import show_in_explorer
from vgeoint.engine import backup, context, merge
from vgeoint.engine.drive_searching import DriveSearching

log = logging.getLogger(__name__)
TITLE = "Sao lưu và gộp dữ liệu"
FILES = "Dữ liệu vGeoEngine (*.sqlite)"


def _table(headers: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setWordWrap(True)
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    header.setMinimumSectionSize(90)
    return table


def _cell(text) -> QTableWidgetItem:
    text = f"{text:g}" if isinstance(text, float) else str(text)
    item = QTableWidgetItem(text)
    item.setToolTip(text)
    return item


class MergeDialog(QDialog):
    """What the other file has more, to be ticked, and where the two differ, to be answered."""

    def __init__(self, items, conflicts, source: str, other: str = "Máy kia", ticked: bool = True, parent=None):
        super().__init__(parent)
        self.items, self.conflicts = items, conflicts
        self.setWindowTitle("Gộp dữ liệu" if ticked else "Lấy lại phần đã mất")
        self.resize(900, 620)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"{other}: {source}"))
        splitter = QSplitter(Qt.Orientation.Vertical)
        layout.addWidget(splitter, 1)

        self.newBox = QGroupBox(f"{other} có, máy này chưa có ({len(items)})")
        box = QVBoxLayout(self.newBox)
        self.newTable = _table(["Tên", "Nội dung thêm"])
        for item in items:
            row = self.newTable.rowCount()
            self.newTable.insertRow(row)
            name = _cell(item.entity.text())
            name.setFlags(name.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            name.setCheckState(Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked)
            self.newTable.setItem(row, 0, name)
            self.newTable.setItem(row, 1, _cell(", ".join(t for t in ("mục mới" if item.new else "", item.text()) if t)))
        box.addWidget(self.newTable)
        self.allBtn, self.noneBtn = QPushButton("Chọn tất cả"), QPushButton("Bỏ chọn tất cả")
        self.allBtn.clicked.connect(lambda *_: self.tick(True))
        self.noneBtn.clicked.connect(lambda *_: self.tick(False))
        box.addLayout(self._row(self.allBtn, self.noneBtn))
        self.newBox.setVisible(bool(items))
        splitter.addWidget(self.newBox)

        self.differBox = QGroupBox(f"Hai bên khác nhau, chọn bên cần giữ ({len(conflicts)})")
        box = QVBoxLayout(self.differBox)
        self.differTable = _table(["Tên", "Mục", "Máy này", other, "Giữ lại"])
        for conflict in conflicts:
            row = self.differTable.rowCount()
            self.differTable.insertRow(row)
            for column, text in enumerate((conflict.entity.names[-1], conflict.label, conflict.mine, conflict.theirs)):
                self.differTable.setItem(row, column, _cell(text))
            self.differTable.item(row, 0).setToolTip(conflict.entity.text())
            choice = QComboBox()
            choice.addItem("Máy này", merge.MINE)
            choice.addItem(other, merge.THEIRS)
            if conflict.column == merge.NOTE:
                choice.addItem("Cả hai", merge.BOTH)
            self.differTable.setCellWidget(row, 4, choice)
        box.addWidget(self.differTable)
        self.mineBtn, self.theirsBtn = QPushButton("Giữ hết của máy này"), QPushButton(f"Lấy hết của {other.lower()}")
        self.mineBtn.clicked.connect(lambda *_: self.answer(merge.MINE))
        self.theirsBtn.clicked.connect(lambda *_: self.answer(merge.THEIRS))
        box.addLayout(self._row(self.mineBtn, self.theirsBtn))
        self.differBox.setVisible(bool(conflicts))
        splitter.addWidget(self.differBox)

        self.filesLbl = QLabel(self._missing_files())
        self.filesLbl.setWordWrap(True)
        self.filesLbl.setVisible(bool(self.filesLbl.text()))
        layout.addWidget(self.filesLbl)
        buttons = QDialogButtonBox()
        self.okBtn = buttons.addButton("Gộp vào máy này" if ticked else "Lấy lại", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("Hủy", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def _row(*buttons) -> QHBoxLayout:
        row = QHBoxLayout()
        for button in buttons:
            button.setAutoDefault(False)
            row.addWidget(button)
        row.addStretch()
        return row

    def _missing_files(self) -> str:
        label = DriveSearching.drive_label()
        paths = {label + i.entity.media[m][p][0] for i in self.items for m, found in i.media.items() for p in found}
        missing = sum(not exists(p) for p in paths)
        if not missing:
            return ""
        return (f"{missing} tệp ảnh, video, tài liệu gốc chưa có trên ổ {label} của máy này. Tệp dữ liệu chỉ chứa đường dẫn "
                "và ảnh thu nhỏ: muốn mở được tệp gốc thì chép thêm thư mục chứa chúng sang.")

    def tick(self, value: bool):
        for row in range(self.newTable.rowCount()):
            self.newTable.item(row, 0).setCheckState(Qt.CheckState.Checked if value else Qt.CheckState.Unchecked)

    def answer(self, choice: int):
        for row in range(self.differTable.rowCount()):
            combo = self.differTable.cellWidget(row, 4)
            combo.setCurrentIndex(combo.findData(choice))

    def chosen(self) -> tuple[list, list]:
        items = [i for row, i in enumerate(self.items)
                 if self.newTable.item(row, 0).checkState() == Qt.CheckState.Checked]
        return items, [(c, self.differTable.cellWidget(row, 4).currentData()) for row, c in enumerate(self.conflicts)]


class BackupDialog(QDialog):
    data_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(TITLE)
        self.setModal(True)
        self.resize(720, 460)
        layout = QVBoxLayout(self)

        box = QGroupBox("Gộp dữ liệu giữa các máy")
        inner = QVBoxLayout(box)
        text = QLabel("Trên máy kia, bấm “Xuất ra tệp...” rồi chép tệp đó sang đây. Đối tượng, ảnh và ghi chú mới được "
                      "thêm vào; chỗ hai máy khác nhau thì được hỏi. Dữ liệu của máy này không bị xóa.")
        text.setWordWrap(True)
        inner.addWidget(text)
        self.mergeBtn = QPushButton(QIcon(":/myicon/Add.svg"), "Gộp tệp của máy khác...")
        self.exportBtn = QPushButton(QIcon(":/myicon/Explorer.svg"), "Xuất ra tệp...")
        inner.addLayout(MergeDialog._row(self.mergeBtn, self.exportBtn))
        layout.addWidget(box)

        box = QGroupBox("Bản sao lưu")
        inner = QVBoxLayout(box)
        text = QLabel("Tự sao lưu mỗi ngày và trước khi xóa, gộp, khôi phục.")
        text.setWordWrap(True)
        inner.addWidget(text)
        self.table = _table(["Thời điểm", "Loại", "Dung lượng"])
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._selected)
        inner.addWidget(self.table)
        self.recoverBtn = QPushButton("Lấy lại phần đã mất...")
        self.recoverBtn.setToolTip("Chọn những mục có trong bản sao lưu mà nay không còn; dữ liệu mới vẫn giữ nguyên")
        self.restoreBtn = QPushButton("Khôi phục toàn bộ...")
        self.restoreBtn.setToolTip("Đưa mọi thứ về như lúc sao lưu; những gì thêm sau đó sẽ mất")
        self.makeBtn, self.folderBtn = QPushButton("Sao lưu ngay"), QPushButton("Mở thư mục")
        inner.addLayout(MergeDialog._row(self.recoverBtn, self.restoreBtn, self.makeBtn, self.folderBtn))
        layout.addWidget(box, 1)

        self.mergeBtn.clicked.connect(self.merge_file)
        self.exportBtn.clicked.connect(self.export)
        self.recoverBtn.clicked.connect(self.recover)
        self.restoreBtn.clicked.connect(self.restore)
        self.makeBtn.clicked.connect(self.make)
        self.folderBtn.clicked.connect(self.open_folder)
        self.load()

    def showEvent(self, event):
        self.load()
        super().showEvent(event)

    # ------------------------------------------------------------------------------------------ list
    def load(self):
        self.backups = backup.backups(context.path())
        self.table.setRowCount(0)
        for row, b in enumerate(self.backups):
            self.table.insertRow(row)
            for column, text in enumerate((b.text(), backup.REASONS[b.reason], f"{b.path.stat().st_size / 1e6:.1f} MB")):
                self.table.setItem(row, column, _cell(text))
        self._selected()

    def current(self) -> backup.Backup | None:
        rows = self.table.selectionModel().selectedRows()
        return self.backups[rows[0].row()] if rows else None

    def _selected(self):
        for button in (self.recoverBtn, self.restoreBtn):
            button.setEnabled(self.current() is not None)

    # --------------------------------------------------------------------------------------- actions
    def _try(self, action) -> bool:
        """Run what reads or writes files; tell why when it cannot be done."""
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            action()
            return True
        except (OSError, SqliteError) as e:
            log.exception(TITLE)
            error = e
        finally:
            QApplication.restoreOverrideCursor()
        QMessageBox.warning(self, TITLE, f"Không thực hiện được, dữ liệu giữ nguyên như cũ:\n{error}")
        return False

    def make(self, *_):
        self._try(lambda: backup.make(context.path()))
        self.load()

    def open_folder(self, *_):
        folder = backup.folder(context.path())
        folder.mkdir(parents=True, exist_ok=True)
        show_in_explorer(str(self.backups[0].path if self.backups else folder))

    def export(self, *_):
        path = QFileDialog.getSaveFileName(self, "Xuất ra tệp", "doi_tuong_may_nay.sqlite", FILES)[0]
        if not path:
            return
        if Path(path).resolve() == Path(context.path()).resolve():
            QMessageBox.warning(self, TITLE, "Đây chính là tệp dữ liệu đang dùng, hãy chọn tên khác.")
        elif self._try(lambda: backup.copy(context.path(), path)):
            QMessageBox.information(self, TITLE, f"Đã xuất ra:\n{path}")

    def merge_file(self, *_):
        path = QFileDialog.getOpenFileName(self, "Chọn tệp dữ liệu của máy khác", "", FILES)[0]
        if path:
            self._merge(path, "Máy kia", True)

    def recover(self, *_):
        chosen = self.current()
        if chosen:
            self._merge(str(chosen.path), "Bản sao lưu", False)

    def _merge(self, path: str, other: str, ticked: bool):
        problem = "" if Path(path).exists() and Path(path).stat().st_size else "Tệp không có hoặc rỗng."
        problem = problem or context.STORAGE.problem_of(path)
        if not problem and Path(path).resolve() == Path(context.path()).resolve():
            problem = "Đây chính là tệp dữ liệu đang dùng."
        if problem:
            QMessageBox.warning(self, TITLE, f"{path}\n\n{problem}")
            return
        found = {}

        def look():
            found["theirs"] = merge.read(path)
            found["items"], found["conflicts"] = merge.compare(merge.read(context.path()), found["theirs"])

        if not self._try(look):
            return
        if not found["items"] and not found["conflicts"]:
            QMessageBox.information(self, TITLE, "Không có gì mới: máy này đã có đủ dữ liệu của tệp đó.")
            return
        dialog = add_minimize_button(MergeDialog(found["items"], found["conflicts"], path, other, ticked, self))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        items, choices = dialog.chosen()
        if not items and all(choice == merge.MINE for _c, choice in choices):
            return

        def write():
            context.reset()  # a query still open would lock the file
            backup.make(context.path(), backup.MERGING)
            found["done"] = merge.apply(context.path(), found["theirs"], items, choices)

        ok = self._try(write)
        self.load()
        self.data_changed.emit()
        if ok:
            QMessageBox.information(self, TITLE, self._summary(found["done"]))

    @staticmethod
    def _summary(done: dict[str, int]) -> str:
        labels = {"new": "nhóm, loại, kiểu, đối tượng mới", **merge.MEDIA, "note": "ghi chú",
                  "attributes": "đối tượng được bổ sung thuộc tính", "changed": "chỗ khác nhau lấy theo bên kia"}
        lines = [f"- {n} {labels[k]}" for k, n in done.items() if n]
        return "\n".join(["Đã xong, đã thêm:", *lines]) if lines else "Đã xong, không có gì phải thêm."

    def restore(self, *_):
        chosen = self.current()
        if chosen is None:
            return
        question = (f"Đưa toàn bộ dữ liệu về bản {backup.REASONS[chosen.reason].lower()} {chosen.text()}?\n\n"
                    "Những gì thêm hoặc sửa sau đó sẽ không còn. Dữ liệu hiện tại được sao lưu trước. "
                    "Nếu chỉ cần lấy lại mục lỡ xóa, hãy dùng “Lấy lại phần đã mất”.")
        if QMessageBox.question(self, TITLE, question) != QMessageBox.StandardButton.Yes:
            return
        problem = context.STORAGE.problem_of(str(chosen.path))
        if problem:
            QMessageBox.warning(self, TITLE, problem)
            return

        def write():
            context.reset()
            backup.restore(context.path(), chosen.path)

        ok = self._try(write)
        self.load()
        self.data_changed.emit()
        if ok:
            QMessageBox.information(self, TITLE, "Đã khôi phục.")
