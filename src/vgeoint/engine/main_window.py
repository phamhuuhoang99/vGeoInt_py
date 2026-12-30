"""Port of vGeoEngine MainWindow.cpp, without its accounts: the program opens at once, with every page."""

import logging
from sqlite3 import Error as SqliteError

from qgis.PyQt.QtCore import QRect, Qt, QTimer
from qgis.PyQt.QtGui import QIcon, QPainter, QPixmap
from qgis.PyQt.QtWidgets import QMainWindow, QMessageBox

from vgeoint.common.defines import ENGINE_NAME
from vgeoint.common.minimize import add_minimize_button
from vgeoint.common.ui import icon, load_ui_class
from vgeoint.common.utils import app_settings
from vgeoint.engine import backup, context
from vgeoint.engine.backup_dialog import BackupDialog
from vgeoint.engine.defines import USER
from vgeoint.engine.setting_dialog import SettingDialog

log = logging.getLogger(__name__)
Ui_MainWindowClass = load_ui_class("engine", "MainWindow")

INFO_TEXT = (
    "Phần mềm vGeoEngine phiên bản 1.0.2 (2026)\n(C) Bản quyền thuộc về Cục Tác chiến/Bộ Tổng Tham mưu.\n"
    "\nNhóm tác giả:\n"
    "Phạm Xuân Hoàn, 0989.875.111, hoanpx@gmail.com\n"
    "Phạm Hữu Hoàng, 0941.688.367, phamhuuhoang99@gmail.com\n"
)


def square_icon(source: QIcon) -> QIcon:
    """The icon in the middle of a square: a flat one (the ship) would pull up the text under it."""
    pixmap = QPixmap(160, 160)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    source.paint(painter, QRect(0, 0, 160, 160))
    painter.end()
    return QIcon(pixmap)


class MainWindow(QMainWindow, Ui_MainWindowClass):
    # (attribute, settings key) of the splitters whose geometry/state are saved
    _SPLITTERS = (("mediaSplitter", "MediaSplitter"), ("searchingSplitter", "SearchingSplitter"), ("mainSplitter", "MainSplitter"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.open_db_connection()
        self.setupUi(self)
        self.shipBtn.setIcon(square_icon(self.shipBtn.icon()))
        self.tankBtn.setIcon(square_icon(self.tankBtn.icon()))
        self.backupBtn.setIcon(icon(":/myicon/Engine/Backup.svg"))
        self.backup_dlg = add_minimize_button(BackupDialog(self))
        self.setting_dlg = add_minimize_button(SettingDialog(self))
        self.mediaDetail.set_mode(USER)
        self.mediaDetail.set_view_btn_visible(True)
        self.mediaDetail.set_enabled_controls(False)
        self.restore_settings()
        self.create_connections()
        self.open_aircraft_searching_page()
        self.daily_backup()
        self._backup_timer = QTimer(self)  # for a program that is left open for days
        self._backup_timer.timeout.connect(self.daily_backup)
        self._backup_timer.start(3600 * 1000)

    def daily_backup(self):
        if not context.database().isOpen():
            return
        try:
            backup.daily(context.path())
        except (OSError, SqliteError) as e:
            log.exception("daily backup")
            self.statusBar.showMessage(f"Không sao lưu được dữ liệu hôm nay: {e}")

    def reload(self):
        """The data in the file have changed: nothing of the old ones stays on the screen."""
        self.databaseWidget.load()
        self.objectTable.table.setRowCount(0)
        code = self.objectTable.code()
        self.mediaDetail.show_blank(code)
        self.searchingWidget.set_group_name(self.searchingWidget.titleLbl.text())

    def open_db_connection(self):
        db = context.database(self)
        if not db.isOpen():
            log.error("Cannot open database: %s", db.lastError().text())
            QTimer.singleShot(0, self.close)  # once the loop runs

    @staticmethod
    def database():
        return context.database()

    def closeEvent(self, event):
        self.save_settings()
        super().closeEvent(event)

    # ------------------------------------------------------------------------------------------ pages
    def open_database_page(self, *_):
        self.stackedWidget.setCurrentWidget(self.databasePage)

    def _open_searching_page(self, group_name: str, code: str):
        self.stackedWidget.setCurrentWidget(self.searchingPage)
        self.searchingWidget.set_group_name(group_name)
        if code != self.objectTable.code():  # the object shown is of another kind
            self.mediaDetail.show_blank(code)
        self.objectTable.set_code(code)

    def open_aircraft_searching_page(self, *_):
        self._open_searching_page("Máy bay", "MBA")

    def open_tank_searching_page(self, *_):
        self._open_searching_page("Xe tăng", "XET")

    def open_rocket_searching_page(self, *_):
        self._open_searching_page("Trận địa tên lửa", "TTL")

    def open_ship_searching_page(self, *_):
        self._open_searching_page("Tàu thuyền", "TAU")

    def show_info(self, *_):
        QMessageBox.information(self, "Thông tin", INFO_TEXT)

    # --------------------------------------------------------------------------------------- settings
    def restore_settings(self):
        s = app_settings(ENGINE_NAME)
        for key, restore in (("MainWindow/Geometry", self.restoreGeometry), ("MainWindow/WindowState", self.restoreState)):
            value = s.value(key)
            if value is not None:
                restore(value)
        for attr, key in self._SPLITTERS:
            splitter = getattr(self, attr)
            for suffix, restore in (("Geometry", splitter.restoreGeometry), ("State", splitter.restoreState)):
                value = s.value(f"{key}/{suffix}")
                if value is not None:
                    restore(value)

    def save_settings(self):
        s = app_settings(ENGINE_NAME)
        s.setValue("MainWindow/Geometry", self.saveGeometry())
        s.setValue("MainWindow/WindowState", self.saveState())
        for attr, key in self._SPLITTERS:
            splitter = getattr(self, attr)
            s.setValue(f"{key}/Geometry", splitter.saveGeometry())
            s.setValue(f"{key}/State", splitter.saveState())

    def create_connections(self):
        self.aircraftBtn.clicked.connect(self.open_aircraft_searching_page)
        self.tankBtn.clicked.connect(self.open_tank_searching_page)
        self.rocketBtn.clicked.connect(self.open_rocket_searching_page)
        self.shipBtn.clicked.connect(self.open_ship_searching_page)
        self.infoBtn.clicked.connect(self.show_info)
        self.databaseBtn.clicked.connect(self.open_database_page)
        self.backupBtn.clicked.connect(self.backup_dlg.show)
        self.backup_dlg.data_changed.connect(self.reload)
        self.settingBtn.clicked.connect(self.setting_dlg.show)
        self.searchingWidget.searching_complete.connect(self.objectTable.set_query_result)
        self.searchingWidget.view_ido.connect(self.mediaDetail.view_media)
        self.objectTable.show_detail_object_id.connect(self.mediaDetail.view_media)
        self.mediaDetail.view_image.connect(self.mediaViewer.view_image)
        self.mediaDetail.view_video.connect(self.mediaViewer.view_video)
        self.mediaDetail.view_document.connect(self.mediaViewer.view_document)
