"""Manage libraries, their folders and kinds of images, and scan them (LibraryWidget.cpp, with a page of its own: what is
changed is saved at once, and the scan is followed in the page)."""

import logging
from dataclasses import replace
from pathlib import Path, PurePath

from qgis.PyQt.QtCore import QFile, QSize, Qt, QTimer
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import (
    QApplication,
    QListView,
    QListWidgetItem,
    QMessageBox,
    QStyledItemDelegate,
    QWidget,
)

from vgeoint.catalog import context, formats
from vgeoint.catalog.add_library_dialog import AddLibraryDialog, choose_folder
from vgeoint.catalog.explorer import show_in_explorer
from vgeoint.catalog.models import Directory, DirectoryModel, GeoDataModel, Library, LibraryModel
from vgeoint.catalog.report_dialog import ReportDialog
from vgeoint.catalog.scanner import ScannerThread
from vgeoint.common.defines import CATALOG_NAME
from vgeoint.common.minimize import add_minimize_button
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import app_settings

log = logging.getLogger(__name__)
Ui_LibraryWidget = load_ui_class("catalog", "LibraryWidget")
Btn = QMessageBox.StandardButton
CHECKED, PARTLY, UNCHECKED = Qt.CheckState.Checked, Qt.CheckState.PartiallyChecked, Qt.CheckState.Unchecked


class FileNameDelegate(QStyledItemDelegate):
    """The name of the file; its path is under the table."""

    def displayText(self, value, locale):
        return PurePath(str(value)).name


class LibraryWidget(QWidget, Ui_LibraryWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)

        db = context.database(self)
        if not db.isOpen():
            QMessageBox.warning(self, "Lỗi khởi động", "Không thể kết nối đến Cơ sở dữ liệu.")
            log.error("Connect to database failed. %s", db.lastError().text())

        self.lib_model = LibraryModel(db)
        self.dir_model = DirectoryModel(db)
        self.geo_data_model = GeoDataModel(db)
        self.scanner_thread = ScannerThread(context.path(), self)
        self.report_dlg = add_minimize_button(ReportDialog(self))
        self.libraries: list[Library] = []
        self.kinds = {"satellite": self.satelliteChk, "photo": self.photoChk, "vector": self.vectorChk}
        self._stopped = False

        self.init_controls()
        self.create_connections()
        self.load_lib()

    # ------------------------------------------------------------ settings
    _SPLITTERS = (("librarySplitter", "LibrarySplitter"), ("dataSplitter", "DataSplitter"))

    def restore_settings(self):
        s = app_settings(CATALOG_NAME)
        for attr, key in self._SPLITTERS:
            splitter = getattr(self, attr)
            for suffix, restore in (("Geometry", splitter.restoreGeometry), ("State", splitter.restoreState)):
                value = s.value(f"{key}/{suffix}")
                if value is not None:
                    restore(value)

    def save_settings(self):
        s = app_settings(CATALOG_NAME)
        for attr, key in self._SPLITTERS:
            splitter = getattr(self, attr)
            s.setValue(f"{key}/Geometry", splitter.saveGeometry())
            s.setValue(f"{key}/State", splitter.saveState())

    # --------------------------------------------------------------- set up
    def init_controls(self):
        self.librarySplitter.setStretchFactor(1, 1)
        self.dataSplitter.setStretchFactor(1, 1)
        self.librarySplitter.setSizes([260, 900])
        self.dataSplitter.setSizes([230, 450])
        self.geoDataTbv.setItemDelegateForColumn(0, FileNameDelegate(self.geoDataTbv))
        self.formatsLwg.setResizeMode(QListView.ResizeMode.Adjust)
        self.formatsLwg.setFlow(QListView.Flow.LeftToRight)
        self.formatsLwg.setWrapping(True)
        for f in formats.supported():
            item = QListWidgetItem(f, self.formatsLwg)
            item.setSizeHint(QSize(110, 24))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(UNCHECKED)
        self.formatsLwg.hide()
        self.scanBar.setRange(0, 0)  # how many files there are is not known before the end
        self._show_scanning(False)
        self.reportBtn.hide()

    def create_connections(self):
        self.addLibBtn.clicked.connect(self.add_lib)
        self.removeLibBtn.clicked.connect(self.remove_lib)
        self.librariesLwg.currentRowChanged.connect(self._library_selected)
        self.addDirBtn.clicked.connect(self.add_dir)
        self.removeDirBtn.clicked.connect(self.remove_dir)
        self.showDirInExplorerBtn.clicked.connect(self.show_dir_in_explorer)
        self.dirLwg.itemChanged.connect(self._dir_changed)
        self.dirLwg.currentRowChanged.connect(self._dir_selected)
        for kind, box in self.kinds.items():
            box.clicked.connect(lambda *_, k=kind: self.toggle_kind(k))
        self.advancedBtn.toggled.connect(self.formatsLwg.setVisible)
        self.formatsLwg.itemChanged.connect(self._format_changed)

        self.scanLibBtn.clicked.connect(self.scan_lib)
        self.stopScanBtn.clicked.connect(self.stop_scan)
        self.reportBtn.clicked.connect(self.show_report)
        self.scanner_thread.report.connect(self.report_dlg.report)
        self.scanner_thread.report.connect(self._file_scanned)
        self.scanner_thread.finished_scanning.connect(self.report_dlg.finished)
        self.scanner_thread.finished.connect(self._scan_finished)

        self.showRecInExplorerBtn.clicked.connect(self.show_rec_in_explorer)
        self.geoDataTbv.doubleClicked.connect(self.show_rec_in_explorer)
        self.copyRecContentBtn.clicked.connect(self.copy_rec_content)
        self.removeRecNotExistsBtn.clicked.connect(self.remove_rec_not_exists)

    # ----------------------------------------------------------- libraries
    def current_library(self) -> Library | None:
        idx = self.librariesLwg.currentRow()
        return self.libraries[idx] if 0 <= idx < len(self.libraries) else None

    def load_lib(self, name: str = ""):
        """List the libraries and choose the one called `name`, else the first."""
        self.libraries = self.lib_model.get_all()
        counts = self.geo_data_model.counts()
        self.librariesLwg.blockSignals(True)
        self.librariesLwg.clear()
        for lib in self.libraries:
            item = QListWidgetItem(QIcon(":/myicon/Library.svg"), f"{lib.name}\n{counts.get(lib.id, 0)} ảnh", self.librariesLwg)
            item.setToolTip(lib.name)
        self.librariesLwg.setCurrentRow(next((i for i, lib in enumerate(self.libraries) if lib.name == name),
                                             0 if self.libraries else -1))
        self.librariesLwg.blockSignals(False)
        self._library_selected()

    def _library_selected(self, *_):
        lib = self.current_library()
        self.titleLbl.setText(lib.name if lib else "Chưa có thư viện nào. Bấm “Thêm thư viện” để bắt đầu.")
        for widget in (self.dirLwg, self.addDirBtn, self.advancedBtn, self.formatsLwg, self.removeRecNotExistsBtn,
                       *self.kinds.values()):
            widget.setEnabled(lib is not None)
        self.load_directories(lib)
        self._show_formats(lib)
        self.load_geo_data_from_lib(lib or Library())
        self._enable_buttons()

    def _enable_buttons(self):
        """While a scan runs the libraries stay: it writes into one of them."""
        idle = not self.scanBar.isVisibleTo(self)
        self.addLibBtn.setEnabled(idle)
        self.scanLibBtn.setEnabled(idle and self.current_library() is not None)
        self.removeLibBtn.setEnabled(idle and self.current_library() is not None)

    def add_lib(self, *_):
        dialog = add_minimize_button(AddLibraryDialog([lib.name for lib in self.libraries], self))
        if dialog.exec():
            self.create_library(dialog.name(), dialog.folders(), dialog.filters())
        dialog.deleteLater()

    def create_library(self, name: str, folders: list[str], filters: list[str]):
        self.lib_model.add_or_update(Library(0, name, filters))
        lib = next((lib for lib in self.lib_model.get_all() if lib.name == name), None)
        if lib is None:
            QMessageBox.warning(self, CATALOG_NAME, "Không lưu được thư viện mới.")
            return
        for folder in folders:
            self.dir_model.add_or_update(Directory(0, folder, True, lib.id))
        self.load_lib(name)
        self.scan_lib()

    def remove_lib(self, *_):
        lib = self.current_library()
        if lib is not None and QMessageBox.question(
                self, CATALOG_NAME, f"Bạn muốn xóa thư viện “{lib.name}”?\nẢnh trên đĩa vẫn còn nguyên.") == Btn.Yes:
            self.lib_model.remove(lib.name)
            self.load_lib()

    def _saved(self):
        self.noticeLbl.setText("<font color='green'>Đã lưu</font>")
        QTimer.singleShot(2000, self.noticeLbl.clear)

    # ------------------------------------------------------------- formats
    def _show_formats(self, lib: Library | None):
        chosen = set(lib.filters) if lib else set()
        self.formatsLwg.blockSignals(True)
        for i in range(self.formatsLwg.count()):
            item = self.formatsLwg.item(i)
            item.setCheckState(CHECKED if item.text() in chosen else UNCHECKED)
        self.formatsLwg.blockSignals(False)
        for kind, box in self.kinds.items():
            has = [f in chosen for f in formats.of_kind(kind)]
            box.setCheckState(CHECKED if all(has) else PARTLY if any(has) else UNCHECKED)
        others = chosen - {f for kind in self.kinds for f in formats.of_kind(kind)}
        self.advancedBtn.setText(f"Nâng cao (+{len(others)})" if others else "Nâng cao")

    def _set_filters(self, chosen: set[str]):
        lib = self.current_library()
        if lib is None:
            return
        lib.filters = [f for f in formats.supported() if f in chosen]
        self.lib_model.add_or_update(lib)
        self._show_formats(lib)
        self._saved()

    def toggle_kind(self, kind: str):
        lib = self.current_library()
        if lib is None:
            return
        chosen, of_kind = set(lib.filters), set(formats.of_kind(kind))
        self._set_filters(chosen - of_kind if of_kind <= chosen else chosen | of_kind)

    def _format_changed(self, item: QListWidgetItem, *_):
        lib = self.current_library()
        if lib is not None:
            chosen = set(lib.filters)
            self._set_filters(chosen | {item.text()} if item.checkState() == CHECKED else chosen - {item.text()})

    # --------------------------------------------------------- directories
    def load_directories(self, lib: Library | None):
        self.dirLwg.blockSignals(True)
        self.dirLwg.clear()
        for d in self.dir_model.get_dirs_from_lib(lib) if lib else []:
            item = QListWidgetItem(QIcon(":/myicon/Folder.svg"), d.path, self.dirLwg)
            item.setToolTip("Bỏ dấu tích để tạm không quét thư mục này")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(CHECKED if d.enabled else UNCHECKED)
        if self.dirLwg.count():
            self.dirLwg.setCurrentRow(0)
        self.dirLwg.blockSignals(False)
        self._dir_selected()

    def _dir_selected(self, *_):
        for button in (self.removeDirBtn, self.showDirInExplorerBtn):
            button.setEnabled(self.dirLwg.currentItem() is not None)

    def _dir_changed(self, item: QListWidgetItem, *_):
        lib = self.current_library()
        if lib is not None:
            self.dir_model.add_or_update(Directory(0, item.text(), item.checkState() == CHECKED, lib.id))
            self._saved()

    def add_dir(self, *_):
        lib = self.current_library()
        folder = choose_folder(self) if lib is not None else ""
        if not folder:
            return
        if any(self.dirLwg.item(i).text() == folder for i in range(self.dirLwg.count())):
            QMessageBox.warning(self, CATALOG_NAME, "Thư mục này đã thêm rồi")
            return
        self.dir_model.add_or_update(Directory(0, folder, True, lib.id))
        self.load_directories(lib)
        self._saved()

    def remove_dir(self, *_):
        lib, item = self.current_library(), self.dirLwg.currentItem()
        if lib is not None and item is not None and QMessageBox.question(
                self, CATALOG_NAME, f"Thôi quét thư mục này?\n{item.text()}\n\nẢnh đã ghi vào thư viện vẫn còn.") == Btn.Yes:
            self.dir_model.remove(item.text(), lib.id)
            self.load_directories(lib)
            self._saved()

    def show_dir_in_explorer(self, *_):
        item = self.dirLwg.currentItem()
        if item is None:
            return
        if Path(item.text()).is_dir():
            show_in_explorer(item.text())
        else:
            QMessageBox.warning(self, CATALOG_NAME, f"Không thấy thư mục:\n{item.text()}")

    # ---------------------------------------------------------------- scan
    def _show_scanning(self, scanning: bool):
        self.scanBar.setVisible(scanning)
        self.stopScanBtn.setVisible(scanning)
        self.stopScanBtn.setEnabled(scanning)
        self._enable_buttons()

    def scan_lib(self, *_):
        lib = self.current_library()
        if lib is None or self.scanner_thread.isRunning():
            return
        folders = [d.path for d in self.dir_model.get_dirs_from_lib(lib) if d.enabled]
        missing = [f for f in folders if not Path(f).is_dir()]
        problem = ("Chưa có thư mục nào để quét." if not folders else
                   "Chưa chọn loại ảnh nào." if not lib.filters else
                   f"Không thấy thư mục: {', '.join(missing)}" if len(missing) == len(folders) else "")
        self.scanLbl.setText(problem)
        if problem:
            return
        self._stopped, self._missing = False, missing
        self.report_dlg.clear()
        self.reportBtn.show()
        self.scanLbl.setText("Đang quét...")
        self.scanner_thread.set_library(replace(lib))  # what is changed in the page meanwhile waits for the next scan
        self._show_scanning(True)
        self.scanner_thread.start()

    def stop_scan(self, *_):
        self._stopped = True
        self.stopScanBtn.setEnabled(False)
        self.scanner_thread.stop()

    def _counts_text(self) -> str:
        return f"{self.report_dlg.total_count} file, {self.report_dlg.geo_data_count} có tọa độ"

    def _file_scanned(self, file_name: str, *_):
        self.scanLbl.setText(f"Đã xem {self._counts_text()}: {PurePath(file_name).name}")

    def _scan_finished(self, *_):
        scanned = self.scanner_thread.library
        text = f"{'Đã dừng' if self._stopped else 'Quét xong'} “{scanned.name}”: {self._counts_text()}."
        if self._missing:
            text += f" Không thấy thư mục: {', '.join(self._missing)}"
        self.scanLbl.setText(text)
        self._show_scanning(False)
        lib = self.current_library()
        self.load_lib(lib.name if lib else "")

    def show_report(self, *_):
        self.report_dlg.show()
        self.report_dlg.raise_()

    # ------------------------------------------------------------- records
    def load_geo_data_from_lib(self, lib: Library):
        model = self.geo_data_model.get_geo_data_from_lib(lib)
        for col, title in enumerate(("Tên ảnh", "Ngày tạo", "Tọa độ khung", "Hệ tọa độ", "SRID")):
            model.setHeaderData(col, Qt.Orientation.Horizontal, title)
        self.geoDataTableLbl.setText(f"Ảnh trong thư viện: {model.rowCount()}")
        self.geoDataTbv.setModel(model)
        self.geoDataTbv.selectionModel().currentRowChanged.connect(self._record_changed)
        self.geoDataTbv.resizeColumnsToContents()
        self.geoDataTbv.horizontalHeader().setStretchLastSection(True)
        self._record_changed()

    def _record(self) -> list:
        """The values of the current row; [] without one."""
        index = self.geoDataTbv.currentIndex()
        return [index.model().data(index.siblingAtColumn(c)) for c in range(5)] if index.isValid() else []

    def _record_changed(self, *_):
        record = self._record()
        self.pathLbl.setText(record[0] if record else "")
        self.pathLbl.setToolTip(self.pathLbl.text())
        self.showRecInExplorerBtn.setEnabled(bool(record))
        self.copyRecContentBtn.setEnabled(bool(record))

    def show_rec_in_explorer(self, *_):
        record = self._record()
        if not record:
            return
        if QFile.exists(record[0]):
            show_in_explorer(record[0])
        else:
            QMessageBox.warning(self, CATALOG_NAME, f"Ảnh không còn ở chỗ cũ:\n{record[0]}")

    def copy_rec_content(self, *_):
        record = self._record()
        if record:
            QApplication.clipboard().setText("\n".join(str(v) for v in record))

    def remove_rec_not_exists(self, *_):
        lib, model = self.current_library(), self.geoDataTbv.model()
        if lib is None:
            return
        paths = [model.data(model.index(i, 0)) for i in range(model.rowCount())]
        missing = [p for p in paths if not QFile.exists(p)]
        if not missing:
            QMessageBox.information(self, CATALOG_NAME, "Mọi ảnh trong thư viện đều còn trên đĩa.")
            return
        if QMessageBox.question(
                self, CATALOG_NAME, f"{len(missing)} ảnh không còn trên đĩa. Bỏ khỏi thư viện?\n\n"
                "Nếu ảnh nằm trên ổ cứng rời hoặc ổ mạng, hãy kết nối ổ đó trước.") != Btn.Yes:
            return
        for path in missing:
            self.geo_data_model.remove(path, lib.id)
        self.load_lib(lib.name)

    def shutdown(self):
        """Stop a running scan before the window closes."""
        if self.scanner_thread.isRunning():
            self.scanner_thread.stop()
            self.scanner_thread.wait(10000)
