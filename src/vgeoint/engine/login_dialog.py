"""Port of LoginDialog.cpp."""

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import QDialog, QPushButton

from vgeoint.common.ui import load_ui_class

Ui_LoginDialog = load_ui_class("engine", "LoginDialog")


class LoginDialog(QDialog, Ui_LoginDialog):
    login = pyqtSignal(str, str)  # (account, password)
    choose_storage = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        # Where the accounts are looked up. Not in the C++ app.
        self.storageBtn = QPushButton("Nơi lưu dữ liệu...", self)
        self.storageBtn.setAutoDefault(False)
        self.gridLayout_2.addWidget(self.storageBtn, self.gridLayout_2.rowCount(), 0, 1, -1, Qt.AlignmentFlag.AlignRight)
        self.storageBtn.clicked.connect(lambda *_: self.choose_storage.emit())
        self.cancelBtn.clicked.connect(self.close)
        self.loginBtn.clicked.connect(lambda *_: self.login.emit(self.accountLed.text(), self.passwordLed.text()))

    def set_notice(self, notice: str):
        self.noticeLbl.setText(notice)
