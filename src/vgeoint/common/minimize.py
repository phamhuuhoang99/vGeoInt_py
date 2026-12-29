"""The "_" beside the X of a dialog: it shrinks the dialog to a small window at the bottom right of the map.

The dialog is not hidden, because hiding a dialog run by exec() ends it (as if it had been cancelled); and Windows
would leave a minimized dialog as a bare title bar at the other corner of the screen. What runs in it goes on.
"""

from qgis.PyQt.QtCore import QEvent, QObject, QPoint, QPointF, QSize, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from qgis.PyQt.QtWidgets import QDialog, QToolButton, QVBoxLayout, QWidget

SIZE = QSize(240, 40)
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
        self.setIcon(_expand_icon(parent.palette().windowText().color()))


def _expand_icon(color: QColor) -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(color, 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.drawPolyline([QPointF(36, 10), QPointF(54, 10), QPointF(54, 28)])
    painter.drawLine(QPointF(54, 10), QPointF(37, 27))
    painter.drawPolyline([QPointF(28, 54), QPointF(10, 54), QPointF(10, 36)])
    painter.drawLine(QPointF(10, 54), QPointF(27, 37))
    painter.end()
    return QIcon(pixmap)


def _forget(widget: QWidget):
    if widget in _small_windows:
        _small_windows.remove(widget)


class _CoverButton(ExpandButton):
    def focusNextPrevChild(self, _next):
        return True  # the fields under it are not to be reached with Tab


class _Minimizer(QObject):
    def __init__(self, dialog: QDialog):
        super().__init__(dialog)
        self.dialog = dialog
        self.cover: QWidget | None = None  # over the content while the dialog is small
        self._before = None
        dialog.installEventFilter(self)

    def eventFilter(self, obj, event):
        if obj is not self.dialog:
            return False
        kind = event.type()
        if kind == QEvent.Type.WindowStateChange:
            if obj.isMinimized():
                QTimer.singleShot(0, self._minimized)  # not while Qt is changing the state
        elif self.cover is not None:
            if kind == QEvent.Type.Resize:
                self.cover.resize(event.size())
                return True  # the dialog keeps the arrangement of its full size
            if kind == QEvent.Type.KeyPress:
                # Escape would close a dialog that is not seen, Enter would press its default button
                if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self.expand()
                return True
            if kind in (QEvent.Type.Close, QEvent.Type.Hide) and not event.spontaneous():
                self._restore()  # dialogs save their size on closing, and some are shown again
            elif kind == QEvent.Type.Close:
                self._restore()
        return False

    def _minimized(self):
        dialog = self.dialog
        if not dialog.isMinimized():
            return
        dialog.setWindowState(dialog.windowState() & ~Qt.WindowState.WindowMinimized)
        if self.cover is None:
            self.collapse()
        else:
            self.expand()

    def collapse(self):
        dialog = self.dialog
        if self.cover is not None or not dialog.isVisible():
            return
        maximized = dialog.isMaximized()
        if maximized:
            dialog.setWindowState(dialog.windowState() & ~Qt.WindowState.WindowMaximized)
        layout = dialog.layout()
        self._before = (dialog.geometry(), dialog.minimumSize(), dialog.maximumSize(), maximized)
        cover = QWidget(dialog)
        cover.setAutoFillBackground(True)
        button = _CoverButton(cover)
        button.clicked.connect(self.expand)
        box = QVBoxLayout(cover)
        box.setContentsMargins(4, 4, 4, 4)
        box.addWidget(button, 0, Qt.AlignmentFlag.AlignCenter)
        self.cover = cover
        if layout is not None:
            layout.setEnabled(False)
        cover.resize(SIZE)
        cover.show()
        cover.raise_()
        dialog.setFixedSize(SIZE)  # with resize() alone, some dialogs went back to the minimum of their content
        button.setFocus()
        place_at_corner(dialog, _map_of(dialog))

    def _restore(self) -> bool:
        """Back to the full size; True when it was maximized."""
        if self.cover is None:
            return False
        dialog, (geometry, smallest, largest, maximized) = self.dialog, self._before
        _forget(dialog)
        self.cover.hide()
        self.cover.deleteLater()
        self.cover = None
        layout = dialog.layout()
        if layout is not None and smallest == layout.totalMinimumSize():
            smallest = QSize(0, 0)  # it came from the layout, which sets it again
        dialog.setMaximumSize(largest)
        dialog.setMinimumSize(smallest)
        dialog.setGeometry(geometry)
        if layout is not None:
            layout.setEnabled(True)
            layout.activate()
        return maximized

    def expand(self, *_):
        if self._restore():
            self.dialog.setWindowState(self.dialog.windowState() | Qt.WindowState.WindowMaximized)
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
