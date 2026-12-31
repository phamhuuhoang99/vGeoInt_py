"""Ribbon theo thẻ của chủ đề Hiện đại.

Các nút dùng lại đúng QAction của thực đơn (cùng hành vi, cùng trạng thái bật/tắt, đánh dấu), chỉ có nhãn
ngắn hơn và biểu tượng Fluent. Lệnh nào có trong thực đơn mà chưa xếp vào thẻ nào thì vẫn nằm trong nút
"Tệp" (thực đơn File) hoặc được gom vào nhóm "Khác" của thẻ tương ứng, nên không lệnh nào bị mất.
"""

from qgis.PyQt.QtCore import QSize, Qt, pyqtSignal
from qgis.PyQt.QtGui import QAction
from qgis.PyQt.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from vgeoint.app.modern.icons import icon_for

LARGE_ICON = QSize(28, 28)
SMALL_ICON = QSize(18, 18)


class RibbonButton(QToolButton):
    """Tool button that mirrors a QAction but keeps its own (shorter, multi-line) label."""

    def __init__(self, action: QAction, label: str | None, large: bool, parent=None):
        super().__init__(parent)
        self.action_ = action
        self.label = label or action.text().replace("&", "").removesuffix("...")
        self.setObjectName("RibbonLargeButton" if large else "RibbonSmallButton")
        self.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextUnderIcon if large else Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.setIconSize(LARGE_ICON if large else SMALL_ICON)
        self.setAutoRaise(True)
        if large:
            self.setMinimumWidth(58)
            self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        if action.menu() is not None:
            self.setMenu(action.menu())
            self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        else:
            self.clicked.connect(self._trigger)
        action.changed.connect(self.sync)
        self.sync()

    def _trigger(self, *_):
        # QAction.trigger() flips a checkable action itself; sync() then overrides the button's own toggle.
        self.action_.trigger()
        self.sync()

    def sync(self, *_):
        a = self.action_
        self.setText(self.label)
        self.setIcon(icon_for(a))
        self.setEnabled(a.isEnabled())
        self.setVisible(a.isVisible())
        self.setCheckable(a.isCheckable())
        if a.isCheckable():
            self.setChecked(a.isChecked())
        tip = a.toolTip() or a.text()
        shortcut = a.shortcut().toString()
        self.setToolTip(f"{tip} ({shortcut})" if shortcut and shortcut not in tip else tip)


class RibbonGroup(QFrame):
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setObjectName("RibbonGroup")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 2, 4, 0)
        outer.setSpacing(0)
        self.row = QHBoxLayout()
        self.row.setSpacing(2)
        outer.addLayout(self.row, 1)
        caption = QLabel(title, self)
        caption.setObjectName("RibbonGroupTitle")
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(caption)
        self.buttons: list[RibbonButton] = []

    def large(self, action: QAction | None, label: str | None = None) -> "RibbonGroup":
        if action is not None:
            b = RibbonButton(action, label, True, self)
            self.buttons.append(b)
            self.row.addWidget(b)
        return self

    def small(self, *items) -> "RibbonGroup":
        """Up to three small buttons stacked in one column; items are actions or (action, label)."""
        column = QVBoxLayout()
        column.setSpacing(0)
        for item in items:
            action, label = item if isinstance(item, tuple) else (item, None)
            if action is None:
                continue
            b = RibbonButton(action, label, False, self)
            self.buttons.append(b)
            column.addWidget(b)
        column.addStretch(1)
        self.row.addLayout(column)
        return self

    def widget(self, w: QWidget) -> "RibbonGroup":
        self.row.addWidget(w)
        return self


class RibbonPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("RibbonPage")
        self.layout_ = QHBoxLayout(self)
        self.layout_.setContentsMargins(6, 4, 6, 2)
        self.layout_.setSpacing(0)
        self.layout_.addStretch(1)
        self.groups: list[RibbonGroup] = []

    def group(self, title: str) -> RibbonGroup:
        g = RibbonGroup(title, self)
        if self.groups:
            line = QFrame(self)
            line.setObjectName("RibbonSeparator")
            line.setFrameShape(QFrame.Shape.VLine)
            self.layout_.insertWidget(self.layout_.count() - 1, line)
        self.layout_.insertWidget(self.layout_.count() - 1, g)
        self.groups.append(g)
        return g


class Ribbon(QWidget):
    search_requested = pyqtSignal()

    def __init__(self, file_menu: QMenu, parent=None):
        super().__init__(parent)
        self.setObjectName("Ribbon")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        head = QWidget(self)
        head.setObjectName("RibbonHeader")
        head.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        h = QHBoxLayout(head)
        h.setContentsMargins(6, 4, 8, 0)
        h.setSpacing(6)
        self.file_button = QToolButton(head)
        self.file_button.setObjectName("RibbonFileButton")
        self.file_button.setText("Tệp")
        self.file_button.setMenu(file_menu)
        self.file_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        h.addWidget(self.file_button)
        self.tabs = QTabBar(head)
        self.tabs.setObjectName("RibbonTabs")
        self.tabs.setDrawBase(False)
        self.tabs.setExpanding(False)
        h.addWidget(self.tabs)
        h.addStretch(1)
        self.search_button = QPushButton("Tìm công cụ…    Ctrl+K", head)
        self.search_button.setObjectName("RibbonSearch")
        self.search_button.setCursor(Qt.CursorShape.IBeamCursor)
        self.search_button.setAutoDefault(False)
        self.search_button.clicked.connect(self.search_requested.emit)
        h.addWidget(self.search_button)
        v.addWidget(head)

        self.stack = QStackedWidget(self)
        self.stack.setObjectName("RibbonStack")
        self.stack.setFixedHeight(100)
        v.addWidget(self.stack)
        self.tabs.currentChanged.connect(self.stack.setCurrentIndex)
        self.pages: dict[str, RibbonPage] = {}

    def page(self, title: str) -> RibbonPage:
        p = RibbonPage(self.stack)
        self.stack.addWidget(p)
        self.tabs.addTab(title)
        self.pages[title] = p
        return p

    def buttons(self) -> list[RibbonButton]:
        return [b for p in self.pages.values() for g in p.groups for b in g.buttons]


def build(window, ribbon: Ribbon) -> list[QAction]:
    """Fill `ribbon` with the main window's menu actions; return the actions placed nowhere else."""
    mb = window.menu_bar_
    menus = [a.menu() for a in window.menuBar().actions() if a.menu()]
    by_text: dict[str, QAction] = {}

    def leaves(menu):
        for a in menu.actions():
            if a.isSeparator():
                continue
            if a.menu() is not None and menu is not mb.satellite_menu:
                yield from leaves(a.menu())
            else:
                yield a

    for m in menus:
        for a in leaves(m):
            by_text.setdefault(a.text().replace("&", ""), a)
    used: set[int] = set()

    def act(text: str) -> QAction | None:
        a = by_text.get(text)
        if a is not None:
            used.add(id(a))
        return a

    home = ribbon.page("Trang chủ")
    home.group("Dự án").large(act("Dự án mới"), "Dự án\nmới").large(act("Mở dự án..."), "Mở\ndự án").small(
        (act("Lưu dự án"), "Lưu"), (act("Lưu dự án với tên..."), "Lưu với tên"))
    home.group("Dữ liệu").large(act("Thêm raster"), "Thêm\nraster").large(act("Thêm vector"), "Thêm\nvector").small(
        (act("Gỡ bỏ layer"), "Gỡ layer"))
    home.group("Điều hướng").large(act("Chọn đối tượng"), "Chọn\nđối tượng").large(act("Kéo / Dịch"), "Kéo /\nDịch").small(
        act("Phóng to"), act("Thu nhỏ"), act("Xem toàn bộ"))
    window._ribbon_opacity_group = home.group("Độ trong suốt")
    home.group("Bảng").small((act("Bảng điều khiển layer"), "Layer"), (act("Cửa sổ tổng quan"), "Tổng quan"),
                             (act("Công cụ vẽ đối tượng"), "Công cụ vẽ"))
    home.group("Xuất & cài đặt").large(act("Xuất bản đồ (PDF, GeoTIFF...)"), "Xuất\nbản đồ").large(
        act("Lập báo cáo tin..."), "Báo cáo\ntin").small(
        (act("Export"), "Xuất dữ liệu"), act("Cài đặt chung"))
    window._ribbon_view_group = home.group("Giao diện")  # nút bật/tắt giao diện: ModernLayout thêm vào

    vec = ribbon.page("Vector")
    vec.group("Chỉnh sửa").large(act("Bật/tắt chỉnh sửa"), "Chỉnh\nsửa").large(act("Tạo đối tượng"), "Tạo\nđối tượng").small(
        act("Lưu thay đổi"), act("Hoàn tác"), act("Làm lại"))
    vec.group("Lớp mới").small((act("Thêm đối tượng điểm"), "Lớp điểm"), (act("Thêm đối tượng đường"), "Lớp đường"),
                               (act("Thêm đối tượng vùng"), "Lớp vùng"))

    ras = ribbon.page("Raster")
    ras.group("Kéo dãn biểu đồ").small(act("Lũy tích cục bộ"), act("Độ lệch chuẩn cục bộ"), act("Lược đồ mức xám cục bộ")).small(
        act("Lũy tích toàn bộ"), act("Độ lệch chuẩn toàn bộ"), act("Lược đồ mức xám toàn bộ"))
    window._ribbon_adjust_group = ras.group("Điều chỉnh nhanh")
    ras.group("Hiển thị ảnh").large(act("Tổ hợp màu"), "Tổ hợp\nmàu").large(act("Độ sáng/ Độ tương phản"), "Độ sáng/\ntương phản").large(
        act("Tính toán trên ảnh"), "Tính toán\ntrên ảnh")

    img = ribbon.page("Xử lý ảnh")
    img.group("Biến đổi").large(act("Lọc ảnh"), "Lọc\nảnh").large(act("Tăng cường ảnh"), "Tăng cường\nảnh").small(
        (act("Chuyển đổi không gian màu"), "Không gian màu"), (act("Chuyển đổi định dạng dữ liệu"), "Đổi định dạng"),
        (act("Phân tích thành phần chính (PCA)"), "PCA"))
    img.group("Kênh ảnh").small(act("Tách kênh ảnh"), act("Gộp kênh ảnh"), act("Trộn ảnh"))
    img.group("Phân tích").large(act("Phát hiện thay đổi"), "Phát hiện\nthay đổi").large(
        act("Phát hiện biến động"), "Phát hiện\nbiến động").large(act("Phân loại tự động"), "Phân loại\ntự động").large(
        act("Phân tích địa hình..."), "Phân tích\nđịa hình").large(
        act("Nhiều điểm đứng chân..."), "Nhiều điểm\nđứng chân").large(
        act("Đường cơ động..."), "Đường\ncơ động").large(
        act("Tìm bãi đáp trực thăng..."), "Bãi đáp\ntrực thăng")

    ai = ribbon.page("AI")
    ai.group("Phát hiện đối tượng").large(act("Xe tăng..."), "Xe tăng").large(act("Máy bay..."), "Máy bay").large(
        act("Tàu thuyền..."), "Tàu thuyền")
    ai.group("Theo dõi").large(act("Theo dõi đối tượng"), "Đối tượng\n(video)").large(
        act("Theo dõi tàu thuyền"), "Tàu\nthuyền").large(act("Theo dõi phương tiện"), "Phương\ntiện")
    ai.group("Phân đoạn").large(act("Phân đoạn tòa nhà"), "Tòa nhà").large(act("Tách mặt nước"), "Mặt nước")
    ai.group("Quỹ đạo").large(act("Phát hiện quỹ đạo trên ảnh UAV..."), "Ảnh\nUAV").large(
        act("Phát hiện quỹ đạo bằng ảnh vệ tinh..."), "Ảnh\nvệ tinh")
    ai.group("Đánh giá").large(act("Đánh giá độ chính xác..."), "Độ\nchính xác")

    note = ribbon.page("Ghi chú && đo đạc")  # "&&": a single "&" would be a mnemonic
    note.group("Ghi chú").large(act("Chèn ghi chú văn bản"), "Ghi chú\nvăn bản").large(
        act("Chèn Tag đếm đối tượng"), "Tag đếm\nđối tượng").small(
        (act("Cấu hình Tag đếm đối tượng"), "Cấu hình Tag"), act("Xóa ghi chú"), act("Quản lý ghi chú"))
    note.group("Đo đạc").large(act("Đo độ dài"), "Đo\nđộ dài").large(act("Đo diện tích"), "Đo\ndiện tích").large(
        act("Tọa độ VN-2000, UTM, MGRS..."), "Tọa độ\nVN-2000")

    sat = ribbon.page("Ảnh vệ tinh")
    basemap = next((a for a in mb.satellite_menu.actions() if a.menu() is not None), None)
    if basemap is not None:
        used.add(id(basemap))
        for a in leaves(basemap.menu()):
            used.add(id(a))
    sat.group("Tải ảnh").large(act("Tải ảnh miễn phí (không cần tài khoản)..."), "Ảnh miễn phí").large(
        act("Tải ảnh từ Google Earth Engine..."), "Google Earth\nEngine")
    sat.group("Giám sát").large(act("Giám sát biển bằng ảnh miễn phí..."), "Giám sát\nbiển").large(
        act("Giám sát ngập lụt bằng ảnh radar miễn phí..."), "Giám sát\nngập lụt").large(
        act("Giám sát cháy bằng ảnh vệ tinh miễn phí..."), "Giám sát\ncháy").large(
        act("Giám sát công trình mới bằng ảnh miễn phí..."), "Giám sát\ncông trình mới").large(
        act("Giám sát định kỳ..."), "Giám sát\nđịnh kỳ").large(
        act("Vùng cảnh báo..."), "Vùng\ncảnh báo").large(
        act("Sổ theo dõi mục tiêu..."), "Sổ\nmục tiêu").large(
        act("Nạp danh sách của đơn vị..."), "Nạp\ndanh sách")
    sat.group("Tra cứu").large(act("Tìm sân bay, doanh trại..."), "Sân bay,\ndoanh trại").large(
        act("Tra cứu hạ tầng quanh khu vực..."), "Hạ tầng\nkhu vực").large(
        act("Tìm cầu, nút giao trọng yếu..."), "Cầu\ntrọng yếu").large(
        act("Tìm nơi tương tự..."), "Nơi\ntương tự").large(
        act("Bản đồ ngoại tuyến..."), "Bản đồ\nngoại tuyến")
    sat.group("Đối chiếu").large(act("So sánh ảnh trước/sau"), "So sánh\ntrước/sau").large(
        act("Dò thay đổi giữa hai năm bằng AI..."), "Thay đổi\nhai năm").large(
        act("Diễn biến khu vực qua nhiều năm..."), "Diễn biến\nnhiều năm")
    sat.group("Ảnh nền trực tuyến").large(basemap, "Ảnh nền\n(chỉ xem)")

    hlp = ribbon.page("Trợ giúp")
    hlp.group("Trợ giúp").large(act("Thông tin chương trình"), "Thông tin").large(act("Liên hệ"), "Liên hệ").large(
        act("Trợ giúp"), "Trợ giúp")
    hlp.group("Ứng dụng khác").large(act("vGeoCatalog"), "vGeo\nCatalog").large(act("vGeoEngine"), "vGeo\nEngine")

    # Anything else from the menus (new plugins...): not lost, shown in an "Khác" group.
    file_actions = {id(a) for a in leaves(mb.file_menu)}
    rest = [a for a in by_text.values() if id(a) not in used and id(a) not in file_actions]
    if rest:
        other = ribbon.page("Khác").group("Khác")
        for i in range(0, len(rest), 3):
            other.small(*rest[i:i + 3])
    return rest
