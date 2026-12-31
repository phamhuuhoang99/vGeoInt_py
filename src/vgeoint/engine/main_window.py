"""Port of vGeoEngine MainWindow.cpp, without its accounts: the program opens at once, with every page."""

import logging
from sqlite3 import Error as SqliteError

from qgis.PyQt.QtCore import QRect, Qt, QTimer
from qgis.PyQt.QtGui import QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from qgis.PyQt.QtWidgets import QMainWindow, QMessageBox

from vgeoint.common.defines import ENGINE_NAME
from vgeoint.common.minimize import add_minimize_button
from vgeoint.common.paths import RESOURCES_DIR
from vgeoint.common.ui import icon, load_ui_class
from vgeoint.common.utils import app_settings
from vgeoint.engine import backup, context
from vgeoint.engine.backup_dialog import BackupDialog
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
    # (attribute, settings key) of the splitters whose state is saved. Not "MainSplitter" and "MediaSplitter": those
    # that earlier versions saved, the other way round, would come back
    _SPLITTERS = (("mainSplitter", "ListSplitter"), ("mediaSplitter", "DetailSplitter"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.open_db_connection()
        self.setupUi(self)
        self.setWindowIcon(QIcon(str(RESOURCES_DIR / "vGeoEngine.ico")))
        self.shipBtn.setIcon(square_icon(self.shipBtn.icon()))
        self.tankBtn.setIcon(square_icon(self.tankBtn.icon()))
        self.backupBtn.setIcon(icon(":/myicon/Engine/Backup.svg"))
        self.backup_dlg = add_minimize_button(BackupDialog(self))
        self.setting_dlg = add_minimize_button(SettingDialog(self))
        self.mediaDetail.set_browsing()
        self.mainSplitter.setSizes([400, 700])
        self.mediaSplitter.setSizes([400, 300])
        for i in range(2):
            self.mainSplitter.setStretchFactor(i, i)  # a wider window gives the image more room, not the list
            self.mediaSplitter.setStretchFactor(i, 1 - i)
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
        self.objectTable.clear_selection()
        self._show_nothing()
        self.searchingWidget.set_group_name(self.searchingWidget.titleLbl.text())
        self.searchingWidget.search()
        self.objectTable.select_first()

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
        """All the objects of the group, and the first one shown; or the same one, when the page was open before."""
        from_database = self.stackedWidget.currentWidget() is self.databasePage
        self.stackedWidget.setCurrentWidget(self.searchingPage)
        changed = code != self.objectTable.code()
        if changed:
            self.objectTable.set_code(code)
            self._show_nothing()
        self.searchingWidget.set_group_name(group_name)
        self.searchingWidget.search()
        if changed:
            self.objectTable.select_first()
        elif from_database and (ido := self.mediaDetail.m_ido):  # it may have been changed there, or removed
            if ido[:3] != code or self.objectTable.current_ido() == ido:
                self.mediaDetail.view_media(ido)
            else:
                self._show_nothing()
        self.searchingWidget.searchLed.setFocus()

    def _show_nothing(self):
        self.mediaDetail.show_blank(self.objectTable.code())
        self.mediaViewer.show_message("Chọn một đối tượng trong danh sách để xem.")

    def _view_shared(self, ido: str):
        """What a group, a class or a type has of its own: no object is selected any more."""
        self.objectTable.clear_selection()
        self.mediaDetail.view_media(ido)

    def _go_to_list(self):
        if self.searchingWidget.searchLed.text().strip() or not self.objectTable.current_ido():
            self.objectTable.select_first()
        self.objectTable.table.setFocus()

    def _find(self):
        self.searchingWidget.searchLed.setFocus()
        self.searchingWidget.searchLed.selectAll()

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
            value = s.value(f"{key}/State")
            if value is not None:
                splitter.restoreState(value)

    def save_settings(self):
        s = app_settings(ENGINE_NAME)
        s.setValue("MainWindow/Geometry", self.saveGeometry())
        s.setValue("MainWindow/WindowState", self.saveState())
        for attr, key in self._SPLITTERS:
            splitter = getattr(self, attr)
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
        self.searchingWidget.text_changed.connect(self.objectTable.set_filter_text)
        self.searchingWidget.go_to_list.connect(self._go_to_list)
        self.searchingWidget.view_ido.connect(self._view_shared)
        QShortcut(QKeySequence(QKeySequence.StandardKey.Find), self.searchingPage, self._find)
        self.objectTable.show_detail_object_id.connect(self.mediaDetail.view_media)
        self.mediaDetail.view_image.connect(self.mediaViewer.view_image)
        self.mediaDetail.image_position.connect(self.mediaViewer.set_position)
        self.mediaDetail.no_image.connect(self.mediaViewer.show_message)
        self.mediaViewer.step.connect(self.mediaDetail.step_image)
        self.mediaDetail.view_video.connect(self.mediaViewer.view_video)
        self.mediaDetail.view_document.connect(self.mediaViewer.view_document)
