"""Port of vGeoCatalog MainWindow.cpp."""

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QLabel, QMainWindow, QMessageBox, QPushButton, QVBoxLayout

from vgeoint.catalog import context
from vgeoint.common.defines import CATALOG_NAME
from vgeoint.common.minimize import add_minimize_button
from vgeoint.common.storage_dialog import TITLE as STORAGE_TITLE
from vgeoint.common.storage_dialog import StorageDialog, place_text
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import app_settings

Ui_MainWindowClass = load_ui_class("catalog", "MainWindow")
VERSION = "1.0.2"


class MainWindow(QMainWindow, Ui_MainWindowClass):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)
        self._add_storage_button()
        self.restore_settings()
        self.create_connections()

    def _add_storage_button(self):
        """Beside the pages: where the catalog is kept. Not in the C++ app."""
        self.storageBtn = QPushButton(QIcon(":/myicon/Database.svg"), "", self)
        self.storageBtn.setIconSize(self.infoBtn.iconSize())
        label = QLabel("Nơi lưu", self)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        column = QVBoxLayout()
        column.setSpacing(0)
        column.addWidget(self.storageBtn)
        column.addWidget(label)
        self.horizontalLayout.insertLayout(2, column)
        self._show_storage()

    def _show_storage(self):
        self.storageBtn.setToolTip("Kho ảnh đang lưu ở: " + place_text(context.STORAGE))

    def choose_storage(self, *_):
        if self.libraryWidget.scanner_thread.isRunning():
            QMessageBox.information(self, STORAGE_TITLE, "Đang quét thư viện. Hãy đợi quét xong hoặc dừng lại.")
            return
        dialog = add_minimize_button(StorageDialog(context.STORAGE, self))
        dialog.exec()
        if dialog.changed:
            db = context.database(self)
            self.mainWidget.set_database(db)
            self.libraryWidget.set_database(db)
            self._show_storage()

    def restore_settings(self):
        s = app_settings(CATALOG_NAME)
        for key, restore in (("Geometry", self.restoreGeometry), ("WindowState", self.restoreState)):
            value = s.value(key)
            if value is not None:
                restore(value)
        self.mainWidget.restore_settings()
        self.libraryWidget.restore_settings()

    def save_settings(self):
        s = app_settings(CATALOG_NAME)
        s.setValue("Geometry", self.saveGeometry())
        s.setValue("WindowState", self.saveState())
        self.mainWidget.save_settings()
        self.libraryWidget.save_settings()

    def closeEvent(self, event):
        if QMessageBox.question(self, "Thoát chương trình", "Bạn có chắc chắn muốn thoát?") == QMessageBox.StandardButton.Yes:
            self.libraryWidget.shutdown()
            self.save_settings()
            super().closeEvent(event)
        else:
            event.ignore()

    def create_connections(self):
        self.mainPageBtn.clicked.connect(lambda *_: self.stackedWidget.setCurrentWidget(self.mainWidget))
        self.libraryPageBtn.clicked.connect(lambda *_: self.stackedWidget.setCurrentWidget(self.libraryWidget))
        self.stackedWidget.currentChanged.connect(lambda idx, *_: idx == 0 and self.mainWidget.refresh())
        self.storageBtn.clicked.connect(self.choose_storage)
        self.infoBtn.clicked.connect(
            lambda *_: QMessageBox.information(
                self,
                "Thông tin phần mềm",
                f"Phần mềm vGeoCatalog phiên bản {VERSION} (2026)\n"
                "Bản quyền thuộc về Cục Tác chiến/Bộ Tổng Tham mưu\n"
                "\nNhóm tác giả:\n"
                "Phạm Xuân Hoàn, 0989.875.111, hoanpx@gmail.com\n"
                "Phạm Hữu Hoàng, 0941.688.367, phamhuuhoang99@gmail.com",
            )
        )
