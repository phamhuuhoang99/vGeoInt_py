"""Thông số thiết kế của chủ đề Hiện đại: màu, bo góc, phông chữ.

Mọi màu của chủ đề Hiện đại lấy từ đây (style.qss, QPalette, các kiểu riêng của widget), để đổi tông màu
hoặc thêm chế độ tối chỉ cần thêm một bảng thông số.
"""

LIGHT = {
    # nền
    "window": "#F5F6F8",
    "surface": "#FFFFFF",
    "surface_alt": "#F0F2F5",
    "border": "#DDE1E6",
    "border_strong": "#C2C8D0",
    # chữ
    "text": "#1F2328",
    "text_muted": "#5F6875",
    "text_disabled": "#A0A7B1",
    # màu nhấn
    "accent": "#2563EB",
    "accent_hover": "#1D4ED8",
    "accent_pressed": "#1E40AF",
    "accent_subtle": "#E6EEFD",
    "accent_text": "#FFFFFF",
    # trạng thái
    "success": "#16A34A",
    "warning": "#D97706",
    "danger": "#DC2626",
    # chú thích nổi
    "tooltip": "#1F2328",
    "tooltip_text": "#FFFFFF",
    # hình khối
    "radius": "6px",
    "radius_lg": "8px",
}

FONT_FAMILIES = ["Segoe UI Variable Text", "Segoe UI"]
FONT_POINT_SIZE = 9

DARK = {
    # nền
    "window": "#16181D",
    "surface": "#1E2127",
    "surface_alt": "#262A31",
    "border": "#343A42",
    "border_strong": "#4A515B",
    # chữ
    "text": "#E6E9EE",
    "text_muted": "#9AA3AF",
    "text_disabled": "#5E6672",
    # màu nhấn
    "accent": "#3B82F6",
    "accent_hover": "#2F74E8",
    "accent_pressed": "#1D5FD1",
    "accent_subtle": "#1E2A44",
    "accent_text": "#FFFFFF",
    # trạng thái (sáng hơn để đọc được trên nền tối)
    "success": "#22C55E",
    "warning": "#F59E0B",
    "danger": "#F87171",
    # chú thích nổi
    "tooltip": "#E6E9EE",
    "tooltip_text": "#16181D",
    # hình khối
    "radius": "6px",
    "radius_lg": "8px",
}

# Màu biểu tượng Fluent (nét vẽ đơn sắc) theo chế độ
ICON_COLOR = {"light": "#3B4250", "dark": "#C9D1DC"}
