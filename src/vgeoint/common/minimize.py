"""The "_" beside the X of a dialog: a small bar at the bottom right of the map takes the place of the dialog.

The dialog is put out of the screen, not hidden, because hiding a dialog run by exec() ends it (as if it had been
cancelled); and Windows would leave a minimized dialog as a bare title bar at the other corner of the screen. What runs
in it goes on.
"""

from qgis.PyQt.QtCore import QEvent, QObject, QPoint, QPointF, QSize, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from qgis.PyQt.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QToolButton, QWidget

SIZE = QSize(260, 38)
MARGIN = 12
_small_windows: list[QWidget] = []  # at the corner now


def place_at_corner(widget: QWidget, area: QWidget | None):
    """Bottom right corner of `area`, above the small windows that are already there."""
    if area is not None:
        corner = area.mapToGlobal(QPoint(area.width(), area.height()))
    else:
        corner = widget.screen().availableGeometry().bottomRight()
    frame = widget.frameGeometry()  # with the title bar, known once the window has been shown
    frame.moveBottomRight(corner - QPoint(MARGIN, MARGIN))
    others = [w.frameGeometry() for w in _small_windows if w is not widget and w.isVisible()]
    for other in sorted(others, key=lambda r: -r.bottom()):
        if frame.intersects(other):
            frame.moveBottom(other.top() - MARGIN // 2)
    widget.move(frame.topLeft())
    if widget not in _small_windows:
        _small_windows.append(widget)
        widget.destroyed.connect(lambda *_, w=widget: _forget(w))


class ExpandButton(QToolButton):
    """Icon that gives the dialog back: two arrows to opposite corners, in the text colour of the theme."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("vgExpandButton")
        self.setToolTip("Mở lại hộp thoại")
        self.setAccessibleName("Mở lại hộp thoại")
        self.setAutoRaise(True)
        self.setIconSize(QSize(20, 20))
        self.setIcon(_line_icon(parent.palette().windowText().color(), EXPAND))


# Lines of the icons, in a square of 64
EXPAND = (((36, 10), (54, 10), (54, 28)), ((54, 10), (37, 27)), ((28, 54), (10, 54), (10, 36)), ((10, 54), (27, 37)))
CLOSE = (((14, 14), (50, 50)), ((50, 14), (14, 50)))


def _line_icon(color: QColor, lines) -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(color, 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    for line in lines:
        painter.drawPolyline([QPointF(x, y) for x, y in line])
    painter.end()
    return QIcon(pixmap)


def _forget(widget: QWidget):
    if widget in _small_windows:
        _small_windows.remove(widget)


SMALL_STYLE = "#{0} {{ background: palette(window); border: 1px solid palette(mid); }}"  # of a window without a frame


class SmallTitle(QWidget):
    """Title bar of the small windows, which have no frame: icon, title, the button that brings the dialog back and the X
    beside it. The window is dragged by it."""

    def __init__(self, window: QWidget, icon: QIcon, title: str):
        super().__init__(window)
        picture = QLabel(self)
        picture.setPixmap(icon.pixmap(QSize(16, 16)))
        self.label = QLabel(title, self)
        self.expand_btn = ExpandButton(self)
        self.expand_btn.setIconSize(QSize(16, 16))
        self.close_btn = QToolButton(self)
        self.close_btn.setAutoRaise(True)
        self.close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_btn.setIconSize(QSize(16, 16))
        self.close_btn.setIcon(_line_icon(self.palette().windowText().color(), CLOSE))
        self.close_btn.setToolTip("Đóng")
        self.close_btn.setAccessibleName("Đóng")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(picture)
        row.addWidget(self.label, 1)
        row.addWidget(self.expand_btn)
        row.addWidget(self.close_btn)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.window().windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, event):
        self.expand_btn.click()


class _Bar(QFrame):
    """Stands for a dialog put away: its title, the button that brings it back (where the "_" was) and the X. Child of
    the dialog, so that it can be used while the dialog is modal."""

    def __init__(self, dialog: QDialog):
        super().__init__(dialog, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("vgSmallDialog")
        self.setStyleSheet(SMALL_STYLE.format("vgSmallDialog"))
        self.setFixedSize(SIZE)
        bar = SmallTitle(self, dialog.windowIcon(), "")
        self.title, self.expand_btn, self.close_btn = bar.label, bar.expand_btn, bar.close_btn
        self.close_btn.clicked.connect(lambda *_: dialog.close())
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 2, 4, 2)
        row.addWidget(bar)
        self.show_title(dialog.windowTitle())

    def show_title(self, title: str):
        self.title.setToolTip(title)
        self.title.setText(self.title.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, SIZE.width() - 110))

    def keyPressEvent(self, event):
        # Not passed on to the dialog, where Escape would close it and Enter press its default button
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.expand_btn.click()


class _Minimizer(QObject):
    def __init__(self, dialog: QDialog):
        super().__init__(dialog)
        self.dialog = dialog
        self.bar: _Bar | None = None  # while the dialog is put away
        self._place: tuple[QPoint, bool] | None = None  # where the dialog was, and whether it was maximized
        dialog.installEventFilter(self)

    def eventFilter(self, obj, event):
        if obj is not self.dialog:
            return False
        kind = event.type()
        if kind == QEvent.Type.WindowStateChange:
            if obj.isMinimized():
                QTimer.singleShot(0, self._minimized)  # not while Qt is changing the state
        elif self.bar is not None:
            if kind == QEvent.Type.WindowTitleChange:
                self.bar.show_title(obj.windowTitle())
            elif kind == QEvent.Type.Close or (kind == QEvent.Type.Hide and not event.spontaneous()):
                self._bring_back()  # a question on closing is asked over it; and some dialogs are shown again
        return False

    def _minimized(self):
        dialog = self.dialog
        if dialog.isMinimized():
            dialog.setWindowState(dialog.windowState() & ~Qt.WindowState.WindowMinimized)
            self.collapse()

    def collapse(self):
        dialog = self.dialog
        if self.bar is not None or not dialog.isVisible():
            return
        maximized = dialog.isMaximized()
        if maximized:
            dialog.setWindowState(dialog.windowState() & ~Qt.WindowState.WindowMaximized)
        self._place = (dialog.pos(), maximized)
        self.bar = _Bar(dialog)
        self.bar.expand_btn.clicked.connect(self.expand)
        self.bar.show()
        place_at_corner(self.bar, _map_of(dialog))
        # Below every screen
        dialog.move(dialog.x(), dialog.screen().virtualGeometry().bottom() + 200)
        self.bar.activateWindow()
        self.bar.expand_btn.setFocus()

    def _bring_back(self):
        bar, (position, maximized) = self.bar, self._place
        self.bar = None
        _forget(bar)
        bar.hide()
        bar.deleteLater()
        self.dialog.move(position)
        if maximized:
            self.dialog.setWindowState(self.dialog.windowState() | Qt.WindowState.WindowMaximized)

    def expand(self, *_):
        if self.bar is not None:
            self._bring_back()
        self.dialog.raise_()
        self.dialog.activateWindow()


def _map_of(dialog: QWidget) -> QWidget | None:
    """The map of the window the dialog belongs to, else that window."""
    parent = dialog.parentWidget()
    top = None
    while parent is not None:
        top = parent.window()
        canvas = getattr(top, "map_canvas", None)
        if isinstance(canvas, QWidget) and canvas.isVisible():
            return canvas
        parent = top.parentWidget()
    return top


def add_minimize_button(dialog):
    """Returns `dialog`. Call before it is shown. Nothing to do for a dialog that has the button already."""
    if not dialog.windowFlags() & Qt.WindowType.WindowMinimizeButtonHint:
        dialog.setWindowFlag(Qt.WindowType.WindowMinimizeButtonHint, True)
        _Minimizer(dialog)
    return dialog


def minimize(dialog):
    """As a click on the "_". Without that button the dialog stays where it is."""
    minimizer = dialog.findChild(_Minimizer)
    if minimizer is not None:
        minimizer.collapse()


def restore(dialog):
    """The dialog in front again, if it was put away."""
    minimizer = dialog.findChild(_Minimizer)
    if minimizer is not None and minimizer.bar is not None:
        minimizer.expand()
