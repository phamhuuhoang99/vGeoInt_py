"""Where vGeoCatalog or vGeoEngine keeps its data: a file of this computer or a PostgreSQL server. Not in the C++ apps."""

from dataclasses import replace
from pathlib import Path

from qgis.PyQt.QtCore import QDir, Qt
from qgis.PyQt.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from vgeoint.common.database import FILE, SERVER, DbConfig, open_database
from vgeoint.common.minimize import add_minimize_button
from vgeoint.common.storage import CopyError, Storage

TITLE = "Nơi lưu dữ liệu"
PROBE = "vgeoint_probe"


class ServerForm(QWidget):
    def __init__(self, config: DbConfig, parent=None):
        super().__init__(parent)
        self.config = config
        self.host_edit = QLineEdit(config.host, self)
        self.port_spin = QSpinBox(self)
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(config.port)
        self.name_edit = QLineEdit(config.name, self)
        self.user_edit = QLineEdit(config.user, self)
        self.password_edit = QLineEdit(config.password, self)
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        form = QFormLayout(self)
        form.setContentsMargins(20, 0, 0, 0)
        for text, widget in (("Máy chủ:", self.host_edit), ("Cổng:", self.port_spin), ("Cơ sở dữ liệu:", self.name_edit),
                             ("Người dùng:", self.user_edit), ("Mật khẩu:", self.password_edit)):
            form.addRow(text, widget)

    def value(self) -> DbConfig:
        return replace(self.config, kind=SERVER, host=self.host_edit.text().strip(), port=self.port_spin.value(),
                       name=self.name_edit.text().strip(), user=self.user_edit.text().strip(),
                       password=self.password_edit.text())


def probe(parent: QWidget, config: DbConfig):
    """An open connection to the server, else None after saying why."""
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        db = open_database(config, PROBE)
    finally:
        QApplication.restoreOverrideCursor()
    if db.isOpen():
        return db
    QMessageBox.warning(parent, TITLE, f"Không kết nối được máy chủ {config.host}:{config.port} ({config.name}).\n"
                                       "Kiểm tra PostgreSQL đang chạy và mật khẩu đúng.\n\n" + db.lastError().text())
    return None


class CopyDialog(QDialog):
    """The records of a server into the file in use."""

    def __init__(self, storage: Storage, config: DbConfig, parent=None):
        super().__init__(parent)
        self.storage = storage
        self.setWindowTitle("Chép dữ liệu từ PostgreSQL")
        note = QLabel(storage.copy_note, self)
        note.setWordWrap(True)
        self.form = ServerForm(config, self)
        buttons = QDialogButtonBox(self)
        self.copy_btn = buttons.addButton("Chép", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("Hủy", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.copy)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(note)
        layout.addWidget(self.form)
        layout.addWidget(buttons)
        self.resize(440, self.sizeHint().height())

    def copy(self, *_):
        if self.storage.copy_replaces and QMessageBox.question(
                self, TITLE, "Dữ liệu đang có trong tệp sẽ bị thay bằng dữ liệu của máy chủ. Tiếp tục?") \
                != QMessageBox.StandardButton.Yes:
            return
        source = probe(self, self.form.value())
        if source is None:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            copied = self.storage.copy_from(source, self.storage.database())
        except CopyError as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, TITLE, f"Không chép được, tệp giữ nguyên như trước.\n\n{e}")
            return
        finally:
            source.close()
        QApplication.restoreOverrideCursor()
        QMessageBox.information(self, TITLE, f"Đã chép {copied}.")
        self.accept()


class StorageDialog(QDialog):
    def __init__(self, storage: Storage, parent=None):
        super().__init__(parent)
        self.storage = storage
        self.setWindowTitle(TITLE)
        config = storage.config()
        self.changed = False  # another place, or more records
        self.file_radio = QRadioButton("Tệp trên máy này (không cần cài thêm gì)", self)
        self.path_edit = QLineEdit(QDir.toNativeSeparators(config.path), self)
        self.browse_btn = QPushButton("Chọn...", self)
        self.browse_btn.clicked.connect(self._browse)
        self.copy_btn = QPushButton("Chép dữ liệu từ PostgreSQL...", self)
        self.copy_btn.setToolTip(f"Đưa {storage.what} đang có trên máy chủ PostgreSQL vào tệp")
        self.copy_btn.clicked.connect(self._copy)
        self.file_box = QWidget(self)
        box = QVBoxLayout(self.file_box)
        box.setContentsMargins(20, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(self.path_edit, 1)
        row.addWidget(self.browse_btn)
        box.addLayout(row)
        note = QLabel("Muốn đưa sang máy khác thì chép tệp này. Không để nhiều máy cùng ghi vào một tệp.", self)
        note.setWordWrap(True)
        box.addWidget(note)
        box.addWidget(self.copy_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self.server_radio = QRadioButton("Máy chủ PostgreSQL (nhiều máy dùng chung)", self)
        self.server_form = ServerForm(config, self)
        buttons = QDialogButtonBox(self)
        self.ok_btn = buttons.addButton("Dùng", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("Đóng", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self._use)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        for widget in (self.file_radio, self.file_box, self.server_radio, self.server_form, buttons):
            layout.addWidget(widget)
        self.file_radio.toggled.connect(self._show_choice)
        (self.file_radio if config.kind == FILE else self.server_radio).setChecked(True)
        self._show_choice()
        self.resize(520, self.sizeHint().height())

    def _show_choice(self, *_):
        self.file_box.setEnabled(self.file_radio.isChecked())
        self.server_form.setEnabled(self.server_radio.isChecked())

    def _browse(self, *_):
        path, _ = QFileDialog.getSaveFileName(
            self, "Chọn tệp có sẵn hoặc đặt tên tệp mới", self.path_edit.text(), f"{self.storage.what.capitalize()} (*.sqlite)",
            options=QFileDialog.Option.DontConfirmOverwrite)  # a file that exists is opened
        if path:
            self.path_edit.setText(QDir.toNativeSeparators(path))

    def _apply(self) -> bool:
        if self.file_radio.isChecked():
            text = self.path_edit.text().strip().strip('"')
            path = Path(text)
            problem = "Hãy chọn tệp." if not text else "Hãy ghi cả đường dẫn của tệp." if not path.is_absolute() \
                else self.storage.problem_of(str(path))
            if problem:
                QMessageBox.warning(self, TITLE, problem)
                return False
            config = replace(self.storage.config(), kind=FILE, path=str(path))
        else:
            config = self.server_form.value()
            db = probe(self, config)
            if db is None:
                return False
            db.close()
        if config != self.storage.config():
            self.storage.use(config)
            self.changed = True
        if not self.storage.database().isOpen():
            QMessageBox.warning(self, TITLE, "Không ghi được vào tệp này. Hãy chọn thư mục khác.")
            return False
        return True

    def _use(self, *_):
        if self._apply():
            self.accept()

    def _copy(self, *_):
        if self._apply():
            dialog = add_minimize_button(CopyDialog(self.storage, self.server_form.value(), self))
            if dialog.exec():
                self.changed = True


def place_text(storage: Storage) -> str:
    c = storage.config()
    return QDir.toNativeSeparators(c.path) if c.kind == FILE else f"máy chủ PostgreSQL {c.host}:{c.port}/{c.name}"
