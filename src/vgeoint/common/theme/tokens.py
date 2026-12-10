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
