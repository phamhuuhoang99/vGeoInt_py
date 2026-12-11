"""Thông báo dạng toast ở góc dưới bên phải cửa sổ (chủ đề Hiện đại), tự ẩn sau vài giây."""

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QEvent, QObject, QPropertyAnimation, Qt, QTimer
from qgis.PyQt.QtWidgets import QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget

from vgeoint.app.modern.icons import fluent
from vgeoint.common import theme

KINDS = {  # kind -> (token of the accent bar, Fluent icon)
    "info": ("accent", "info"),
    "success": ("success", "checkmark_circle"),
    "warning": ("warning", "warning"),
    "error": ("danger", "error_circle"),
}
MARGIN = 16
MAX_TOASTS = 4  # cũ nhất bị đóng khi có thêm: cột thông báo không tràn khỏi cửa sổ


class Toast(QFrame):
    def __init__(self, host: QWidget, title: str, text: str, kind: str = "info", msecs: int = 4000):
        super().__init__(host)
        self.setObjectName("Toast")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        token, icon = KINDS.get(kind, KINDS["info"])
        color = theme.tokens()[token]
        self.setStyleSheet(f"QFrame#Toast {{ border-left: 4px solid {color}; }}")
        self.kind = kind
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 10, 8, 10)
        h.setSpacing(10)
        pic = QLabel(self)
        pic.setPixmap(fluent(icon).pixmap(20, 20))
        h.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        v = QVBoxLayout()
        v.setSpacing(2)
        if title:
            t = QLabel(title, self)
            t.setObjectName("ToastTitle")
            v.addWidget(t)
        body = QLabel(text, self)
        body.setObjectName("ToastText")
        body.setWordWrap(True)
        body.setMinimumWidth(260)
        body.setMaximumWidth(360)
        v.addWidget(body)
        h.addLayout(v, 1)
        close = QToolButton(self)
        close.setObjectName("ToastClose")
        close.setIcon(fluent("dismiss"))
        close.setAutoRaise(True)
        close.clicked.connect(self.fade_out)
        h.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        self.opacity = QGraphicsOpacityEffect(self)
        self.opacity.setOpacity(1.0)
        self.setGraphicsEffect(self.opacity)
        if msecs > 0:
            QTimer.singleShot(msecs, self.fade_out)

    def fade_out(self, *_):
        anim = QPropertyAnimation(self.opacity, b"opacity", self)
        anim.setDuration(250)
        anim.setStartValue(self.opacity.opacity())
        anim.setEndValue(0.0)
        anim.finished.connect(self.close)
        anim.start()
        self._anim = anim


class ToastManager(QObject):
    """Stacks toasts in the bottom-right corner of `host`, newest at the bottom."""

    def __init__(self, host: QWidget):
        super().__init__(host)
        self.host = host
        self.toasts: list[Toast] = []
        host.installEventFilter(self)

    def show(self, title: str, text: str, kind: str = "info", msecs: int = 4000) -> Toast:
        t = Toast(self.host, title, text, kind, msecs)
        t.destroyed.connect(lambda *_: self._forget(t))
        self.toasts.append(t)
        while len(self.toasts) > MAX_TOASTS:
            old = self.toasts.pop(0)
            try:
                old.close()
            except RuntimeError:  # đã bị xóa
                pass
        t.adjustSize()
        t.show()
        t.raise_()
        self._place()
        return t

    def clear(self, *_):
        for t in list(self.toasts):
            t.close()
        self.toasts = []

    def _forget(self, t):
        self.toasts = [x for x in self.toasts if x is not t]
        self._place()

    def _place(self):
        if sip.isdeleted(self.host):  # toasts are deleted with the window
            return
        y = self.host.height() - MARGIN - self._bottom_inset()
        for t in reversed(self.toasts):
            try:
                t.adjustSize()
                y -= t.height()
                t.move(self.host.width() - t.width() - MARGIN, y)
                y -= 8
            except RuntimeError:  # already deleted
                continue

    def _bottom_inset(self) -> int:
        bar = self.host.statusBar() if hasattr(self.host, "statusBar") else None
        return bar.height() if bar is not None and bar.isVisible() else 0

    def eventFilter(self, obj, event):
        if obj is self.host and event.type() == QEvent.Type.Resize:
            self._place()
        return False
