"""Port of vGeoEngine MainWindow.cpp."""

import logging

from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QMainWindow, QMessageBox, QPushButton

from vgeoint.common.database import is_auth_error
from vgeoint.common.defines import ENGINE_NAME
from vgeoint.common.minimize import add_minimize_button
from vgeoint.common.storage_dialog import StorageDialog, place_text
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import app_settings
from vgeoint.engine import context
from vgeoint.engine.change_password_dialog import ChangePasswordDialog
from vgeoint.engine.defines import ADMIN, USER, md5_hex, red
from vgeoint.engine.entities import exec_query
from vgeoint.engine.login_dialog import LoginDialog
from vgeoint.engine.setting_dialog import SettingDialog

log = logging.getLogger(__name__)
Ui_MainWindowClass = load_ui_class("engine", "MainWindow")

INFO_TEXT = (
    "Phần mềm vGeoEngine phiên bản 1.0.2 (2026)\n(C) Bản quyền thuộc về Cục Tác chiến/Bộ Tổng Tham mưu.\n"
    "\nNhóm tác giả:\n"
    "Phạm Xuân Hoàn, 0989.875.111, hoanpx@gmail.com\n"
    "Phạm Hữu Hoàng, 0941.688.367, phamhuuhoang99@gmail.com\n"
)


class MainWindow(QMainWindow, Ui_MainWindowClass):
    # (attribute, settings key) of the splitters whose geometry/state are saved
    _SPLITTERS = (("mediaSplitter", "MediaSplitter"), ("searchingSplitter", "SearchingSplitter"), ("mainSplitter", "MainSplitter"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.open_db_connection()
        self.setupUi(self)
        self._add_storage_button()
        self.login_dlg = add_minimize_button(LoginDialog(self))
        self.setting_dlg = add_minimize_button(SettingDialog(self))
        self.mediaDetail.set_mode(2)
        self.mediaDetail.set_view_btn_visible(True)
        self.mediaDetail.set_enabled_controls(False)
        self.account = ""
        self.permission = 0
        self.restore_settings()
        self.create_connections()
        self.open_aircraft_searching_page()

    def open_db_connection(self):
        db = context.database(self)
        if not db.isOpen():
            log.error("Cannot open database: %s", db.lastError().text())
            if is_auth_error(db.lastError().text()):  # other failures were already reported with their reason
                QMessageBox.warning(self, "Lỗi khởi động", "Không thể kết nối đến Cơ sở dữ liệu.")
            QTimer.singleShot(0, self._choose_or_close)  # once the loop runs

    def _choose_or_close(self):
        """Without data the C++ app closed; here another place can be chosen first."""
        if not context.database().isOpen():
            self.choose_storage()
        if not context.database().isOpen():
            self.close()

    def _add_storage_button(self):
        """Beside the settings: where the data are kept. Not in the C++ app."""
        self.storageBtn = QPushButton(QIcon(":/myicon/Drive.svg"), "", self)
        self.storageBtn.setIconSize(self.settingBtn.iconSize())
        self.storageBtn.setMinimumSize(self.settingBtn.minimumSize())
        self.storageBtn.setSizePolicy(self.settingBtn.sizePolicy())
        self.horizontalLayout.insertWidget(self.horizontalLayout.indexOf(self.settingBtn) + 1, self.storageBtn)
        self._show_storage()

    def _show_storage(self):
        self.storageBtn.setToolTip("Nơi lưu dữ liệu: " + place_text(context.STORAGE))

    def choose_storage(self, *_):
        dialog = add_minimize_button(StorageDialog(context.STORAGE, self.login_dlg if self.login_dlg.isVisible() else self))
        dialog.exec()
        if dialog.changed:
            self._show_storage()
            self.reload()

    def reload(self):
        """Other data, and other accounts: who works here has to log in again."""
        if self.permission > 0:
            self.login_dlg.rejected.connect(self.close)
        self.account, self.permission = "", 0
        self.databaseBtn.setVisible(True)
        self.login_dlg.passwordLed.clear()
        self.login_dlg.set_notice("")
        self.objectTable.table.setRowCount(0)
        self.mediaDetail.clear()
        self.databaseWidget.load()
        self.accountWidget.load_accounts()
        self.open_aircraft_searching_page()
        if self.isVisible():
            self.login_dlg.show()

    @staticmethod
    def database():
        return context.database()

    def showEvent(self, event):
        super().showEvent(event)
        if self.permission == 0:
            self.login_dlg.show()

    def closeEvent(self, event):
        self.save_settings()
        super().closeEvent(event)

    # ------------------------------------------------------------------------------------------ pages
    def open_database_page(self, *_):
        self.stackedWidget.setCurrentWidget(self.databasePage)

    def open_account_page(self, *_):
        if self.permission == ADMIN:
            self.stackedWidget.setCurrentWidget(self.accountPage)
        else:
            dlg = add_minimize_button(ChangePasswordDialog(self))
            dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dlg.set_account(self.account)
            dlg.show()

    def _open_searching_page(self, group_name: str, code: str):
        self.stackedWidget.setCurrentWidget(self.searchingPage)
        self.searchingWidget.set_group_name(group_name)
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

    # ---------------------------------------------------------------------------------------- account
    def set_permission(self, permission: int):
        if permission == USER:
            # self.databaseWidget.set_mode(USER)
            self.databaseBtn.setVisible(False)

    def login(self, account: str, password: str):
        query = exec_query(context.database(), "select func_kiemtra_dangnhap(?::varchar, ?::varchar)", account, md5_hex(password))
        if query is None:
            return
        query.next()
        self.permission = int(query.value(0) or 0)
        if self.permission > 0:
            self.set_permission(self.permission)
            self.account = account
            self.login_dlg.rejected.disconnect(self.close)
            self.login_dlg.close()
        else:
            self.login_dlg.set_notice(red("Sai tên đăng nhập hoặc mật khẩu"))

    def create_connections(self):
        self.aircraftBtn.clicked.connect(self.open_aircraft_searching_page)
        self.tankBtn.clicked.connect(self.open_tank_searching_page)
        self.rocketBtn.clicked.connect(self.open_rocket_searching_page)
        self.shipBtn.clicked.connect(self.open_ship_searching_page)
        self.infoBtn.clicked.connect(self.show_info)
        self.databaseBtn.clicked.connect(self.open_database_page)
        self.accountBtn.clicked.connect(self.open_account_page)
        self.settingBtn.clicked.connect(self.setting_dlg.show)
        self.login_dlg.rejected.connect(self.close)
        self.login_dlg.login.connect(self.login)
        self.login_dlg.choose_storage.connect(self.choose_storage)
        self.storageBtn.clicked.connect(self.choose_storage)
        self.searchingWidget.searching_complete.connect(self.objectTable.set_query_result)
        self.searchingWidget.view_ido.connect(self.mediaDetail.view_media)
        self.objectTable.show_detail_object_id.connect(self.mediaDetail.view_media)
        self.mediaDetail.view_image.connect(self.mediaViewer.view_image)
        self.mediaDetail.view_video.connect(self.mediaViewer.view_video)
        self.mediaDetail.view_document.connect(self.mediaViewer.view_document)
