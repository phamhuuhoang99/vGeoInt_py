"""Biểu tượng Fluent UI (MIT, resources/themes/modern/icons/fluent) cho chủ đề Hiện đại.

Lệnh được nhận theo chữ hiển thị (duy nhất trong thực đơn). Khi bật Hiện đại, biểu tượng của lệnh được thay
bằng biểu tượng Fluent; khi về Cổ điển, biểu tượng cũ được trả lại nguyên vẹn.
"""

from qgis.PyQt.QtCore import QByteArray, Qt
from qgis.PyQt.QtGui import QAction, QIcon, QPainter, QPixmap
from qgis.PyQt.QtSvg import QSvgRenderer

from vgeoint.common import theme

ICON_BY_TEXT = {
    # Tệp
    "Dự án mới": "document_add",
    "Mở dự án...": "folder_open",
    "Lưu dự án": "save",
    "Lưu dự án với tên...": "save_edit",
    "Mở file vector...": "shapes",
    "Mở file raster...": "image_add",
    "vGeoCatalog": "library",
    "vGeoEngine": "database",
    "Cài đặt chung": "settings",
    "Giao diện hiện đại": "dark_theme",
    "Hiện đại": "sunny",
    "Hiện đại (tối)": "moon",
    "Export": "export",
    "Xuất bản đồ (PDF, GeoTIFF...)": "document_pdf",
    "Lập báo cáo tin...": "table",
    "Thoát": "power",
    # Xem
    "Chọn đối tượng": "cursor",
    "Kéo / Dịch": "hand",
    "Phóng to": "zoom_in",
    "Thu nhỏ": "zoom_out",
    "Xem toàn bộ": "zoom_fit",
    "Bảng điều khiển layer": "layer",
    "Cửa sổ tổng quan": "map",
    "Công cụ vẽ đối tượng": "pen",
    # Layer
    "Thêm vector": "shapes",
    "Thêm raster": "image_add",
    "Gỡ bỏ layer": "delete",
    "Add Group": "folder_add",
    "Expand All": "expand",
    "Collapse All": "collapse",
    # Vector
    "Bật/tắt chỉnh sửa": "edit",
    "Tạo đối tượng": "draw_shape",
    "Lưu thay đổi": "save_check",
    "Hoàn tác": "undo",
    "Làm lại": "redo",
    "Thêm đối tượng điểm": "point",
    "Thêm đối tượng đường": "line",
    "Thêm đối tượng vùng": "polygon",
    # Raster
    "Lũy tích cục bộ": "histogram",
    "Lũy tích toàn bộ": "histogram",
    "Độ lệch chuẩn cục bộ": "bar",
    "Độ lệch chuẩn toàn bộ": "bar",
    "Lược đồ mức xám cục bộ": "area",
    "Lược đồ mức xám toàn bộ": "area",
    "Tính toán trên ảnh": "calculator",
    "Tổ hợp màu": "color",
    "Độ sáng/ Độ tương phản": "brightness",
    # Công cụ
    "Lọc ảnh": "filter",
    "Tách kênh ảnh": "split",
    "Gộp kênh ảnh": "stack",
    "Chuyển đổi không gian màu": "color_fill",
    "Chuyển đổi định dạng dữ liệu": "swap",
    "Tăng cường ảnh": "image_edit",
    "Phân tích thành phần chính (PCA)": "chart_multiple",
    "Phát hiện thay đổi": "compare",
    "Phát hiện biến động": "earth",
    "Phân tích địa hình...": "terrain",
    "Theo dõi đối tượng": "video",
    "Theo dõi tàu thuyền": "ship",
    "Theo dõi phương tiện": "car",
    "Phân đoạn tòa nhà": "building",
    "Tách mặt nước": "water",
    "Trộn ảnh": "image_multiple",
    "Phân loại tự động": "grid",
    "Chèn ghi chú văn bản": "note_add",
    "Chèn Tag đếm đối tượng": "number_square",
    "Cấu hình Tag đếm đối tượng": "options",
    "Xóa ghi chú": "note_dismiss",
    "Quản lý ghi chú": "notebook",
    "Đo độ dài": "ruler",
    "Đo diện tích": "resize",
    # Phát hiện đối tượng, quỹ đạo, ảnh vệ tinh
    "Xe tăng...": "tank",
    "Máy bay...": "airplane",
    "Tàu thuyền...": "ship",
    "Phát hiện quỹ đạo trên ảnh UAV...": "takeoff",
    "Phát hiện quỹ đạo bằng ảnh vệ tinh...": "satellite",
    "Tải ảnh miễn phí (không cần tài khoản)...": "cloud_down",
    "Tải ảnh từ Google Earth Engine...": "globe_down",
    "Giám sát biển bằng ảnh miễn phí...": "ship",
    "Giám sát ngập lụt bằng ảnh radar miễn phí...": "flood",
    "Giám sát cháy bằng ảnh vệ tinh miễn phí...": "fire",
    "Giám sát công trình mới bằng ảnh miễn phí...": "construction",
    "Giám sát định kỳ...": "history",
    "Vùng cảnh báo...": "alert_zone",
    "Sổ theo dõi mục tiêu...": "target_book",
    "Nạp danh sách của đơn vị...": "unit_list",
    "Tìm sân bay, doanh trại...": "bases",
    "Tra cứu hạ tầng quanh khu vực...": "infrastructure",
    "Tìm cầu, nút giao trọng yếu...": "critical",
    "Tìm nơi tương tự...": "similar",
    "Dò thay đổi giữa hai năm bằng AI...": "ground_change",
    "Bản đồ ngoại tuyến...": "map",
    "So sánh ảnh trước/sau": "swipe",
    "Diễn biến khu vực qua nhiều năm...": "history",
    "Tọa độ VN-2000, UTM, MGRS...": "coordinates",
    "Nhiều điểm đứng chân...": "posts",
    "Đường cơ động...": "route",
    "Tìm bãi đáp trực thăng...": "helipad",
    "Đánh giá độ chính xác...": "target",
    # Trợ giúp
    "Thông tin chương trình": "info",
    "Liên hệ": "call",
    "Trợ giúp": "question",
}

FLUENT_DIR = theme.MODERN_DIR / "icons" / "fluent"
FILE_COLOR = "#3B4250"  # màu nét vẽ trong các tệp SVG (chế độ sáng)
_cache: dict[tuple[str, str], QIcon] = {}
_CLASSIC_ICON = "_vgClassicIcon"  # thuộc tính động trên QAction: biểu tượng gốc, trả lại khi về Cổ điển


def _svg_icon(data: bytes) -> QIcon:
    renderer = QSvgRenderer(QByteArray(data))
    icon = QIcon()
    for size in (16, 20, 24, 32, 48):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter)
        painter.end()
        icon.addPixmap(pixmap)
    return icon


def fluent(key: str) -> QIcon:
    """Biểu tượng Fluent, tô theo chế độ sáng/tối đang dùng."""
    color = theme.icon_color()
    if (key, color) not in _cache:
        path = FLUENT_DIR / f"{key}.svg"
        if not path.is_file():
            icon = QIcon()
        elif color.upper() == FILE_COLOR:
            icon = QIcon(str(path))
        else:
            icon = _svg_icon(path.read_text(encoding="utf-8").replace(FILE_COLOR, color).encode("utf-8"))
        _cache[(key, color)] = icon
    return _cache[(key, color)]


def icon_for(action: QAction) -> QIcon:
    """Modern icon of `action` (its own icon when it has no Fluent counterpart)."""
    key = ICON_BY_TEXT.get(action.text().replace("&", ""))
    return fluent(key) if key else action.icon()


def apply_icons(actions, modern: bool) -> None:
    for act in actions:
        # Menu titles (e.g. the "Trợ giúp" menu) share texts with commands but keep their look.
        key = None if act.menu() is not None else ICON_BY_TEXT.get(act.text().replace("&", ""))
        if key is None:
            continue
        if modern:
            if act.property(_CLASSIC_ICON) is None:
                act.setProperty(_CLASSIC_ICON, act.icon())
            act.setIcon(fluent(key))
        elif act.property(_CLASSIC_ICON) is not None:
            act.setIcon(act.property(_CLASSIC_ICON))
            act.setProperty(_CLASSIC_ICON, None)
