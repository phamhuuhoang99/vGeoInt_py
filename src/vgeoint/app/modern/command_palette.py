"""Bảng lệnh Ctrl+K: gõ tên công cụ (có hoặc không dấu) để mở nhanh mọi lệnh trong thực đơn."""

import unicodedata

from qgis.PyQt.QtCore import QEvent, Qt
from qgis.PyQt.QtGui import QAction, QKeySequence
from qgis.PyQt.QtWidgets import QDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout

from vgeoint.app.modern.icons import icon_for


def fold(text: str) -> str:
    """Lower case without Vietnamese diacritics: "Phát hiện tàu" -> "phat hien tau"."""
    text = text.replace("đ", "d").replace("Đ", "D")
    text = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    return text.lower()


def collect(menu_bar) -> list[tuple[str, QAction]]:
    """(path, action) for every leaf action of the menu bar, e.g. ("Công cụ › Lọc ảnh", action)."""
    found = []

    def walk(menu, path):
        for a in menu.actions():
            if a.isSeparator() or not a.text():
                continue
            text = a.text().replace("&", "")
            if a.menu() is not None:
                walk(a.menu(), path + [text])
            else:
                found.append((" › ".join(path + [text.removesuffix("...")]), a))

    for top in menu_bar.actions():
        if top.menu() is not None:
            walk(top.menu(), [top.text().replace("&", "")])
    return found


def matches(query: str, path: str) -> bool:
    words = fold(query).split()
    target = fold(path)
    return all(w in target for w in words)


class CommandPalette(QDialog):
    def __init__(self, window):
        super().__init__(window, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("CommandPalette")
        self.window_ = window
        self.setMinimumWidth(560)
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(6)
        self.edit = QLineEdit(self)
        self.edit.setObjectName("CommandPaletteEdit")
        self.edit.setPlaceholderText("Gõ tên công cụ, ví dụ: tau thuyen, loc anh, do dien tich…")
        self.edit.setClearButtonEnabled(True)
        v.addWidget(self.edit)
        self.list = QListWidget(self)
        self.list.setObjectName("CommandPaletteList")
        self.list.setMinimumHeight(320)
        v.addWidget(self.list)
        self.hint = QLabel("↑↓ chọn · Enter mở · Esc đóng", self)
        self.hint.setObjectName("CommandPaletteHint")
        v.addWidget(self.hint)
        self.edit.textChanged.connect(self.refresh)
        self.edit.installEventFilter(self)
        self.list.itemActivated.connect(self._run)
        self.list.itemClicked.connect(self._run)

    def open_palette(self, *_):
        self.entries = collect(self.window_.menuBar())
        self.edit.clear()
        self.refresh("")
        w = self.window_
        self.resize(max(560, w.width() // 3), 420)
        top_left = w.mapToGlobal(w.rect().topLeft())
        self.move(top_left.x() + (w.width() - self.width()) // 2, top_left.y() + 70)
        self.show()
        self.edit.setFocus()

    def refresh(self, query: str):
        self.list.clear()
        for path, action in self.entries:
            if not action.isVisible() or not matches(query, path):
                continue
            shortcut = action.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
            item = QListWidgetItem(icon_for(action), f"{path}    ({shortcut})" if shortcut else path)
            item.setData(Qt.ItemDataRole.UserRole, action)
            if action.toolTip() and action.toolTip() != action.text().replace("&", ""):
                item.setToolTip(action.toolTip())
            if not action.isEnabled():
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            self.list.addItem(item)
        for i in range(self.list.count()):
            if self.list.item(i).flags() & Qt.ItemFlag.ItemIsEnabled:
                self.list.setCurrentRow(i)
                break

    def eventFilter(self, obj, event):
        if obj is self.edit and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_PageDown, Qt.Key.Key_PageUp):
                self.list.keyPressEvent(event)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                item = self.list.currentItem()
                if item is not None:
                    self._run(item)
                return True
        return super().eventFilter(obj, event)

    def _run(self, item: QListWidgetItem, *_):
        action = item.data(Qt.ItemDataRole.UserRole)
        if action is None or not action.isEnabled():
            return
        self.hide()
        action.trigger()
