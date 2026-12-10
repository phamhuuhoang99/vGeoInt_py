"""Chủ đề giao diện: Cổ điển (giao diện của báo cáo, không đổi gì), Hiện đại và Hiện đại (tối).

- Cổ điển: không đặt kiểu ứng dụng, bảng màu hay stylesheet chung; các widget giữ đúng stylesheet riêng
  như trước. Ứng dụng khởi động ở chủ đề này trông y hệt bản trước khi có chủ đề.
- Hiện đại: bảng màu + phông + stylesheet chung sinh từ tokens.py và resources/themes/modern/style.qss.
  Hiện đại (tối) là cùng giao diện đó với bảng thông số DARK; is_modern() đúng cho cả hai.
  Kiểu vẽ (QStyle) của hệ thống được giữ nguyên: thay QStyle khi đang chạy làm hỏng các widget còn giữ kiểu
  cũ (QgsProxyStyle...) và gây crash khi đặt stylesheet sau đó.

Widget có stylesheet riêng đặt qua bind(widget, classic, modern): chủ đề nào thì dùng chuỗi đó, và được đặt
lại khi đổi chủ đề. Đổi chủ đề khi đang chạy áp dụng ngay cho màu và kiểu; biểu tượng và bố cục (thực đơn,
thanh công cụ) theo chủ đề lúc khởi động.
"""

from string import Template

from qgis.PyQt.QtCore import QObject, pyqtSignal
from qgis.PyQt.QtGui import QColor, QFont, QPalette
from qgis.PyQt.QtWidgets import QApplication, QWidget

from vgeoint.common.paths import RESOURCES_DIR
from vgeoint.common.theme.tokens import DARK as DARK_TOKENS
from vgeoint.common.theme.tokens import FONT_FAMILIES, FONT_POINT_SIZE, ICON_COLOR, LIGHT

CLASSIC = "classic"
MODERN = "modern"
DARK = "modern_dark"
THEMES = {CLASSIC: "Cổ điển", MODERN: "Hiện đại", DARK: "Hiện đại (tối)"}
MODERN_THEMES = (MODERN, DARK)
SETTING_KEY = "UI/Theme"
MODERN_DIR = RESOURCES_DIR / "themes" / "modern"

_PROP_CLASSIC = "_vgeointClassicQss"
_PROP_MODERN = "_vgeointModernQss"

_current = CLASSIC
_original: dict | None = None  # palette and font before the first switch to Modern


class _Notifier(QObject):
    changed = pyqtSignal(str)


_notifier: _Notifier | None = None


def notifier() -> _Notifier:
    """Object whose `changed(str)` signal fires after the theme changed."""
    global _notifier
    if _notifier is None:
        _notifier = _Notifier()
    return _notifier


def current() -> str:
    return _current


def is_modern() -> bool:
    """Hiện đại, sáng hoặc tối."""
    return _current in MODERN_THEMES


def is_dark() -> bool:
    return _current == DARK


def icon_color() -> str:
    return ICON_COLOR["dark" if is_dark() else "light"]


def saved_theme() -> str:
    from vgeoint.common.utils import settings

    name = str(settings().value(SETTING_KEY, CLASSIC))
    return name if name in THEMES else CLASSIC


def save_theme(name: str) -> None:
    from vgeoint.common.utils import settings

    settings().setValue(SETTING_KEY, name if name in THEMES else CLASSIC)


def tokens(name: str | None = None) -> dict:
    """Thông số màu của chủ đề `name` (mặc định: chủ đề đang dùng; Cổ điển dùng bảng sáng)."""
    return dict(DARK_TOKENS if (name or _current) == DARK else LIGHT)


def modern_stylesheet(name: str | None = None) -> str:
    dark = (name or _current) == DARK
    values = tokens(name) | {
        "dir": MODERN_DIR.as_posix(),
        "assets": (MODERN_DIR / "dark" if dark else MODERN_DIR).as_posix(),  # mũi tên theo nền sáng/tối
    }
    return Template((MODERN_DIR / "style.qss").read_text(encoding="utf-8")).substitute(values)


def modern_palette(name: str | None = None) -> QPalette:
    t = tokens(name)
    p = QPalette()
    Role, Group = QPalette.ColorRole, QPalette.ColorGroup
    for role, key in (
        (Role.Window, "window"),
        (Role.WindowText, "text"),
        (Role.Base, "surface"),
        (Role.AlternateBase, "surface_alt"),
        (Role.ToolTipBase, "tooltip"),
        (Role.ToolTipText, "tooltip_text"),
        (Role.Text, "text"),
        (Role.Button, "surface"),
        (Role.ButtonText, "text"),
        (Role.Highlight, "accent"),
        (Role.HighlightedText, "accent_text"),
        (Role.PlaceholderText, "text_muted"),
        (Role.Link, "accent"),
        (Role.Mid, "border_strong"),
        (Role.Midlight, "border"),
    ):
        p.setColor(role, QColor(t[key]))
    for role in (Role.WindowText, Role.Text, Role.ButtonText):
        p.setColor(Group.Disabled, role, QColor(t["text_disabled"]))
    return p


def modern_font() -> QFont:
    font = QFont()
    font.setFamilies(FONT_FAMILIES)
    font.setPointSize(FONT_POINT_SIZE)
    return font


def apply(name: str, app: QApplication | None = None) -> None:
    """Switch the running application to `name` (CLASSIC or MODERN)."""
    global _current, _original
    name = name if name in THEMES else CLASSIC
    app = app or QApplication.instance()
    if name == _current or app is None:
        _current = name
        return
    if name in MODERN_THEMES:
        if _original is None:
            _original = {"palette": QPalette(app.palette()), "font": QFont(app.font())}
        app.setPalette(modern_palette(name))
        app.setFont(modern_font())
        app.setStyleSheet(modern_stylesheet(name))
    else:
        app.setStyleSheet("")
        if _original is not None:
            app.setPalette(_original["palette"])
            app.setFont(_original["font"])
    _current = name
    for w in app.allWidgets():
        if w.property(_PROP_CLASSIC) is not None:
            _restyle(w)
    notifier().changed.emit(name)


def bind(widget: QWidget, classic: str, modern: str = "") -> QWidget:
    """Give `widget` its own stylesheet per theme (re-applied when the theme changes)."""
    widget.setProperty(_PROP_CLASSIC, classic)
    widget.setProperty(_PROP_MODERN, modern)
    _restyle(widget)
    return widget


def _restyle(widget: QWidget) -> None:
    if is_modern():  # chuỗi Hiện đại có thể chứa ${token}: lấy màu của chế độ sáng/tối đang dùng
        widget.setStyleSheet(Template(str(widget.property(_PROP_MODERN) or "")).safe_substitute(tokens()))
    else:
        widget.setStyleSheet(str(widget.property(_PROP_CLASSIC) or ""))


# Log colours of the AI tools. Classic: the light colours made for their black log box (unchanged);
# Modern: the log box is light, so the token colours.
_CLASSIC_LOG_COLORS = {"error": "#ff6b6b", "ok": "#7ee787", "warn": "#f0c674"}


def log_colors() -> dict[str, str]:
    if not is_modern():
        return dict(_CLASSIC_LOG_COLORS)
    t = tokens()
    return {"error": t["danger"], "ok": t["success"], "warn": t["warning"]}


def readable_log_color(color: QColor) -> QColor:
    """Màu chữ log đọc được trên nền của chủ đề: ở chế độ tối, màu đậm (đen, xanh, tím...) được làm sáng;
    Cổ điển và Hiện đại sáng giữ nguyên màu."""
    if not is_dark():
        return QColor(color)
    if color.saturation() < 40:  # đen / xám: màu chữ thường
        return QColor(tokens()["text"])
    h, s_, light, a = color.getHsl()
    return QColor.fromHsl(h, s_, max(light, 175), a)


def modern_slider(color: str) -> str:
    """Flat slider whose filled part keeps the tool's own color (brightness, contrast, opacity)."""
    # ${...}: điền khi áp dụng (bind / _restyle), nên đúng cả ở chế độ tối
    return (
        "QSlider::groove:horizontal { height: 4px; background: ${border}; border-radius: 2px; }"
        f"QSlider::sub-page:horizontal {{ background: {color}; border-radius: 2px; }}"
        "QSlider::handle:horizontal { background: ${surface}; border: 1px solid ${border_strong};"
        " width: 14px; height: 14px; margin: -6px 0; border-radius: 7px; }"
        "QSlider::handle:horizontal:hover { border-color: ${accent}; }"
    )
