"""Phần 4: hộp thoại ở giao diện Hiện đại.

Mỗi hộp thoại của vGeoInt được chỉnh một lần lúc hiện ra (chỉ khi đang ở Hiện đại), không sửa từng file:

* đúng một nút chính (tô màu nhấn, nhận phím Enter); các nút khác không tự thành nút mặc định khi có focus,
  nên "Duyệt" không còn bị tô xanh thay cho "Bắt đầu";
* nhãn thống nhất: Chọn… / Đóng / Áp dụng, tên nhóm Đầu vào / Kết quả / Tiến trình xử lý, bỏ nhãn tiếng Anh
  và ký hiệu ▶ ■ 🤖 trong nút;
* bỏ màu viết cứng (nút xanh lá, chữ xám, khung log đen, hộp thông tin xanh nhạt) để chủ đề tô lại;
  ô màu chú giải và bộ đếm có màu riêng thì giữ nguyên;
* khung log dùng chung một kiểu (vgRole="log").

Mọi thay đổi được ghi lại để hoàn tác khi về Cổ điển; ở Cổ điển module này không làm gì (bộ lọc sự kiện
chỉ được cài khi bật Hiện đại), nên giao diện dùng trong báo cáo giữ nguyên.
"""

from __future__ import annotations

import re

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QEvent, QObject, QSize, Qt
from qgis.PyQt.QtWidgets import (
    QAbstractButton,
    QApplication,
    QDialog,
    QGraphicsView,
    QGroupBox,
    QLabel,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QTextEdit,
    QToolButton,
    QWidget,
)

from vgeoint.common import theme

ROLE = "vgRole"
_DONE = "_vgModernDialog"

# ------------------------------------------------------------------ nhãn
_GLYPHS = re.compile(r"^[\s▶■🤖►▷●]+")

RUN_LABELS = {
    "Đồng ý", "Thực hiện", "Tạo lớp", "Tải ảnh", "Bắt đầu", "Bắt đầu phân đoạn", "Xử lý",
    "Phân tích thay đổi", "ML Phân tích thay đổi",
}
BUTTON_TEXT = {
    "Thoát": "Đóng",
    "Duyệt": "Chọn…",
    "Duyệt...": "Chọn…",
    "Chọn...": "Chọn…",
    "Chọn tệp...": "Chọn…",
    "Xóa tất": "Xóa tất cả",
    "Xóa log": "Xóa nhật ký",
    "Lưu log": "Lưu nhật ký",
    "Lưu log...": "Lưu nhật ký",
    "ML Phân tích thay đổi": "Phân tích thay đổi",
}
APPLY_TEXT = ("Xác nhận", "Áp dụng")  # applyBtn: áp dụng mà không đóng
GROUP_TITLE = {
    "Dữ liệu đầu vào": "Đầu vào",
    "Thông tin đầu vào": "Đầu vào",
    "Đầu ra": "Kết quả",
    "Kết quả đầu ra": "Kết quả",
    "Log": "Tiến trình xử lý",
    "Tiến trình & Nhật ký": "Tiến trình xử lý",
}
LABEL_TEXT = {
    "Raster layers:": "Lớp ảnh:",
    "Layer ảnh:": "Lớp ảnh:",
    "Raster layer trước:": "Ảnh trước:",
    "Raster layer sau:": "Ảnh sau:",
    "Thư mục output:": "Thư mục kết quả:",
    "File video:": "Tệp video:",
    "Ẩn/Hiện cùng layer:": "Ẩn/Hiện cùng lớp:",
    "Dialog này hiện dùng để chọn nguồn video, vị trí lưu output và theo dõi log thao tác.":
        "Chọn video nguồn, thư mục lưu kết quả và theo dõi nhật ký xử lý.",
}

# ------------------------------------------------------- màu viết cứng
_HINT = re.compile(r"color:\s*#(555|666|888)\b", re.I)


def clean(text: str) -> str:
    """Nhãn để so sánh: bỏ ký hiệu đầu dòng, dấu & tắt phím và khoảng trắng thừa."""
    text = text.replace("&&", "\0").replace("&", "").replace("\0", "&")
    return " ".join(_GLYPHS.sub("", text).split())


def _is_ellipsis(text: str) -> bool:
    return text.strip() in ("...", "…")


def is_primary_candidate(button: QPushButton) -> bool:
    raw = button.text()
    return clean(raw) in RUN_LABELS or raw.lstrip().startswith("▶")


def _is_ours(dialog: QWidget) -> bool:
    return type(dialog).__module__.startswith("vgeoint.") and not getattr(dialog, "VG_NO_MODERN_POLISH", False)


class _Undo:
    """Danh sách thao tác hoàn tác của một hộp thoại (chạy ngược khi về Cổ điển)."""

    def __init__(self):
        self.steps: list = []

    def text(self, w, new: str):
        old = w.text() if not isinstance(w, QGroupBox) else w.title()
        if old == new:
            return
        setter = w.setTitle if isinstance(w, QGroupBox) else w.setText
        getter = w.title if isinstance(w, QGroupBox) else w.text
        setter(new)
        # chỉ trả lại nhãn cũ nếu code chưa đổi nhãn trong lúc đó
        self.steps.append(lambda: getter() == new and setter(old))

    def style(self, w, new: str = ""):
        old = w.styleSheet()
        w.setStyleSheet(new)
        self.steps.append(lambda: w.setStyleSheet(old))

    def role(self, w, role: str):
        old = w.property(ROLE)
        w.setProperty(ROLE, role)
        _repolish(w)
        self.steps.append(lambda: (w.setProperty(ROLE, old), _repolish(w)))

    def default(self, b: QPushButton, default: bool, auto: bool):
        old = (b.isDefault(), b.autoDefault())
        b.setAutoDefault(auto)
        b.setDefault(default)
        self.steps.append(lambda: (b.setAutoDefault(old[1]), b.setDefault(old[0])))

    def icon(self, b: QAbstractButton, icon, tip: str):
        old = (b.icon(), b.iconSize(), b.toolTip())
        b.setIcon(icon)
        b.setIconSize(QSize(16, 16))
        if not b.toolTip():
            b.setToolTip(tip)
        self.steps.append(lambda: (b.setIcon(old[0]), b.setIconSize(old[1]), b.setToolTip(old[2])))

    def fit_width(self, b: QAbstractButton):
        """Nới độ rộng tối đa viết cứng trong .ui khi nhãn mới (vd. "Xóa nhật ký") hoặc lề của chủ đề cần hơn."""
        need = b.sizeHint().width()
        old = b.maximumWidth()
        if old < need:
            b.setMaximumWidth(need)
            self.steps.append(lambda: b.setMaximumWidth(old))

    def run(self):
        for step in reversed(self.steps):
            try:
                step()
            except RuntimeError:  # widget đã bị xóa
                pass
        self.steps = []


def _repolish(w: QWidget):
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()


def _log_widgets(dialog: QWidget) -> list[QWidget]:
    found = [w for w in dialog.findChildren((QTextEdit, QPlainTextEdit)) if "log" in w.objectName().lower()]
    for name, value in vars(dialog).items():
        if "log" in name.lower() and isinstance(value, (QTextEdit, QPlainTextEdit)) and value not in found:
            found.append(value)
    return found


def polish(dialog: QWidget) -> _Undo:
    """Áp dụng giao diện Hiện đại cho `dialog`; trả về đối tượng để hoàn tác."""
    undo = _Undo()
    buttons = dialog.findChildren(QPushButton)

    # nút chính: ưu tiên nút đang là mặc định, sau đó theo thứ tự trong hộp thoại
    candidates = [b for b in buttons if is_primary_candidate(b)]
    primary = next((b for b in candidates if b.isDefault()), candidates[0] if candidates else None)

    from vgeoint.app.modern.icons import fluent

    for b in buttons:
        raw = b.text()
        name = clean(raw)
        if b is primary:
            undo.default(b, True, True)
            undo.role(b, "primary")
        elif primary is not None:  # không có nút chạy: giữ nút mặc định cũ (Enter vẫn dùng được)
            undo.default(b, False, False)
        if b.styleSheet() and (b is primary or "#4CAF50" in b.styleSheet() or "bold" in b.styleSheet()):
            undo.style(b)  # nút xanh lá / in đậm viết cứng: để chủ đề tô
        if name == "Dừng":
            undo.role(b, "danger")
        elif b is not primary and b.maximumWidth() <= 60:  # nút nhỏ (toán tử, ±...): lề gọn, không cắt chữ
            undo.role(b, "compact")
        if _is_ellipsis(raw):
            undo.text(b, "")
            undo.icon(b, fluent("folder_open"), "Chọn…")
        elif b.objectName() == "applyBtn" and name == APPLY_TEXT[0]:
            undo.text(b, APPLY_TEXT[1])
        elif name in BUTTON_TEXT:
            undo.text(b, BUTTON_TEXT[name])
        elif name != raw.strip():  # ▶ / ■ / 🤖 hoặc khoảng trắng thừa
            undo.text(b, name.replace("&", "&&"))
        elif raw.endswith("..."):
            undo.text(b, raw[:-3] + "…")

    for b in buttons:  # sau khi đổi nhãn/vai trò: nút có độ rộng tối đa viết cứng không bị cắt chữ
        if b.text():
            undo.fit_width(b)

    for b in dialog.findChildren(QToolButton):  # nút "..." kiểu QToolButton
        if _is_ellipsis(b.text()) and b.icon().isNull():
            undo.text(b, "")
            undo.icon(b, fluent("folder_open"), "Chọn…")

    for g in dialog.findChildren(QGroupBox):
        title = g.title().replace("&&", "&")
        new = GROUP_TITLE.get(title.strip()) or GROUP_TITLE.get(clean(g.title()))
        if new:
            undo.text(g, new)

    for lbl in dialog.findChildren(QLabel):
        new = LABEL_TEXT.get(lbl.text().strip())
        if new:
            undo.text(lbl, new)
        qss = lbl.styleSheet()
        if not qss:
            continue
        if "#F0F8FF" in qss.upper():
            undo.style(lbl)
            undo.role(lbl, "info")
            old_margin = lbl.margin()
            lbl.setMargin(6)  # không dùng qproperty-margin: giá trị đó ở lại sau khi bỏ stylesheet
            undo.steps.append(lambda w=lbl, m=old_margin: w.setMargin(m))
        elif _HINT.search(qss) and "background" not in qss:
            undo.style(lbl)
            undo.role(lbl, "hint")

    for log in _log_widgets(dialog):
        if log.styleSheet():
            undo.style(log)  # khung đen viết cứng
        undo.role(log, "log")
    _preview_dialog(dialog, undo)
    return undo


# ------------------------------------------- hộp thoại có vùng xem ảnh
LEFT_PANEL_MAX = 600  # px: cột tham số không rộng hơn mức này


class PreviewEmptyState(QWidget):
    """Che danh sách ảnh + trình xem đen khi chưa có ảnh kết quả; tự ẩn khi danh sách có ảnh."""

    def __init__(self, page: QWidget, image_list: QListWidget):
        super().__init__(page)
        from vgeoint.app.modern.icons import fluent

        self.setObjectName("PreviewEmpty")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.image_list = image_list
        layout = QVBoxLayout(self)
        layout.addStretch(1)
        icon = QLabel(self)
        icon.setPixmap(fluent("image_multiple").pixmap(48, 48))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title = QLabel("Chưa có kết quả", self)
        title.setObjectName("PreviewEmptyTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text = QLabel("Chọn dữ liệu và tham số ở cột bên trái rồi bấm chạy.\n"
                      "Ảnh kết quả sẽ hiện ở đây; tiến trình xem ở thẻ \"Nhật ký\".", self)
        text.setObjectName("PreviewEmptyText")
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        for w in (icon, title, text):
            layout.addWidget(w)
        layout.addStretch(2)
        page.installEventFilter(self)
        model = image_list.model()
        for signal in (model.rowsInserted, model.rowsRemoved, model.modelReset):
            signal.connect(self.refresh)  # bound method: disconnected when this widget is deleted
        self.setGeometry(page.rect())
        self.refresh()

    def refresh(self, *_):
        # Khi hộp thoại đóng, danh sách có thể bị xóa trước lớp phủ này: ~QListWidget xóa các mục
        # và model vẫn phát rowsRemoved/modelReset tới đây.
        if sip.isdeleted(self.image_list) or sip.isdeleted(self):
            return
        empty = self.image_list.count() == 0
        self.setVisible(empty)
        if empty:
            self.raise_()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize:
            self.setGeometry(obj.rect())
        return False


def _preview_dialog(dialog: QWidget, undo: _Undo):
    image_list, viewer, tabs = (getattr(dialog, n, None) for n in ("image_list", "viewer", "tabs"))
    if not (isinstance(image_list, QListWidget) and isinstance(viewer, QGraphicsView) and isinstance(tabs, QTabWidget)):
        return
    # cột tham số đủ rộng để không cắt chữ (không còn thanh cuộn ngang)
    splitter = dialog.findChild(QSplitter)
    if splitter is not None and isinstance(splitter.widget(0), QScrollArea) and splitter.widget(0).widget():
        scroll = splitter.widget(0)
        content = scroll.widget()
        need = min(LEFT_PANEL_MAX, max(content.minimumSizeHint().width(), min(content.sizeHint().width(), 460))
                   + scroll.verticalScrollBar().sizeHint().width() + 2 * scroll.frameWidth() + 4)
        old_min, old_sizes = scroll.minimumWidth(), splitter.sizes()
        if need > old_min:
            scroll.setMinimumWidth(need)
            total = sum(old_sizes)
            if total > need and old_sizes[0] < need:
                splitter.setSizes([need, total - need] + old_sizes[2:])
            undo.steps.append(lambda: (scroll.setMinimumWidth(old_min), splitter.setSizes(old_sizes)))
    # vùng xem trước trống: thay bằng hướng dẫn
    page = next((tabs.widget(i) for i in range(tabs.count()) if tabs.widget(i).isAncestorOf(viewer)), None)
    if page is not None:
        overlay = PreviewEmptyState(page, image_list)
        undo.steps.append(lambda: (overlay.hide(), overlay.deleteLater()))


def unpolish(dialog: QWidget):
    undo = getattr(dialog, _DONE, None)
    if undo is not None:
        undo.run()
        setattr(dialog, _DONE, None)


class DialogPolisher(QObject):
    """Chỉnh mỗi hộp thoại của vGeoInt trước khi nó hiện ra (chỉ ở Hiện đại).

    Không lọc mọi sự kiện của ứng dụng: chỉ nghe ChildPolished trên các cửa sổ đã đăng ký (cửa sổ chính, các
    hộp thoại đã chỉnh — cho hộp thoại con), tức lúc Qt chuẩn bị hiện một hộp thoại con. Hộp thoại không có
    cha được bắt khi nhận focus (focusWindowChanged). Ở Cổ điển các bộ lọc được gỡ, không làm gì cả.
    """

    def __init__(self, app: QApplication):
        super().__init__(app)
        self.app = app
        self.modern = False
        self.name = theme.CLASSIC
        self.watched: list = []  # cửa sổ có bộ lọc ChildPolished
        app.focusWindowChanged.connect(self._focus_changed)
        theme.notifier().changed.connect(self._theme_changed)
        self._theme_changed(theme.current())

    # ---------------------------------------------------------------- đăng ký
    def watch(self, widget: QWidget):
        """Nghe các hộp thoại con của `widget` (gọi cho cửa sổ chính)."""
        self.watched = [w for w in self.watched if not sip.isdeleted(w)]
        if widget not in self.watched:
            self.watched.append(widget)
            if self.modern:
                widget.installEventFilter(self)

    def _set_filters(self, on: bool):
        self.watched = [w for w in self.watched if not sip.isdeleted(w)]
        for w in self.watched:
            w.removeEventFilter(self)
            if on:
                w.installEventFilter(self)

    def _dialogs(self) -> list[QDialog]:
        return [w for w in self.app.topLevelWidgets() if isinstance(w, QDialog) and not sip.isdeleted(w)]

    # ---------------------------------------------------------------- theo chủ đề
    def _theme_changed(self, name: str):
        modern = name in theme.MODERN_THEMES
        variant_changed = modern and self.modern and name != self.name  # sáng <-> tối
        self.modern, self.name = modern, name
        self._set_filters(modern)
        for w in self._dialogs():
            if not modern or variant_changed:
                unpolish(w)  # về Cổ điển; hoặc đổi sáng/tối: chỉnh lại để biểu tượng đúng màu
            if modern and (w.isVisible() or variant_changed):
                self._polish(w)

    def _polish(self, dialog: QDialog):
        if getattr(dialog, _DONE, None) is None and _is_ours(dialog):
            setattr(dialog, _DONE, polish(dialog))
            self.watch(dialog)  # hộp thoại con của nó

    def _focus_changed(self, *_):
        if not self.modern:
            return
        for w in (QApplication.activeModalWidget(), QApplication.activeWindow()):
            if isinstance(w, QDialog):
                self._polish(w)

    def eventFilter(self, obj, event):
        if not self.modern:
            return False
        kind = event.type()
        if kind == QEvent.Type.ChildPolished:
            # Qt chuẩn bị một hộp thoại con (có thể còn đang dựng): đợi đến lúc nó hiện mới chỉnh
            child = event.child()
            if isinstance(child, QDialog) and not child.property("_vgShowHook"):
                child.setProperty("_vgShowHook", True)
                child.installEventFilter(self)
        elif kind == QEvent.Type.Show and isinstance(obj, QDialog):
            self._polish(obj)
        return False


_polisher: DialogPolisher | None = None


def install() -> DialogPolisher | None:
    global _polisher
    app = QApplication.instance()
    if app is None:
        return None
    if _polisher is None or sip.isdeleted(_polisher):
        _polisher = DialogPolisher(app)
    return _polisher
