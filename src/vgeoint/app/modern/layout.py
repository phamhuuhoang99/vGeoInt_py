"""Bố cục cửa sổ chính của chủ đề Hiện đại: ribbon, bảng lệnh Ctrl+K, màn hình bắt đầu, toast, ô trạng thái.

Mọi thành phần được tạo sẵn nhưng ẩn ở chủ đề Cổ điển. Khi khởi động ở Cổ điển, lớp này không đụng tới
thanh công cụ hay thực đơn nào, nên giao diện giữ nguyên như báo cáo. Khi đổi chủ đề lúc đang chạy:
Hiện đại ẩn thực đơn và các thanh công cụ cũ, hiện ribbon; Cổ điển làm ngược lại.
"""

from qgis.core import QgsProject
from qgis.PyQt.QtCore import QEvent, QObject, Qt
from qgis.PyQt.QtGui import QAction, QActionGroup, QKeySequence, QShortcut
from qgis.PyQt.QtWidgets import QLabel, QMenu, QSlider, QToolBar, QToolButton, QVBoxLayout, QWidget

from vgeoint.app.modern import icons, ribbon
from vgeoint.app.modern.command_palette import CommandPalette, collect
from vgeoint.app.modern.start_screen import StartScreen
from vgeoint.app.modern.status import StatusExtras
from vgeoint.app.modern.toast import ToastManager
from vgeoint.common import theme

RIBBON_TOOLBAR = "RibbonToolBar"


class _EnabledMirror(QObject):
    """Keeps `target` enabled/disabled like `source`."""

    def __init__(self, source, target):
        super().__init__(target)
        self.target = target
        source.installEventFilter(self)
        target.setEnabled(source.isEnabled())

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.EnabledChange:
            self.target.setEnabled(obj.isEnabled())
        return False


def mirror_slider(source: QSlider, caption: str, color: str, suffix: str = "") -> QWidget:
    """A ribbon copy of a toolbar slider: both always show the same value; moving either one acts."""
    box = QWidget()
    v = QVBoxLayout(box)
    v.setContentsMargins(6, 6, 6, 0)
    v.setSpacing(2)
    label = QLabel(box)
    label.setObjectName("RibbonSliderLabel")
    copy = QSlider(Qt.Orientation.Horizontal, box)
    copy.setObjectName("RibbonSlider")
    copy.setRange(source.minimum(), source.maximum())
    copy.setFixedWidth(150)
    theme.bind(copy, "", theme.modern_slider(color))
    copy.setToolTip(source.toolTip())

    def show(value: int):
        label.setText(f"{caption}: {value}{suffix}")
        if copy.value() != value:
            copy.blockSignals(True)
            copy.setValue(value)
            copy.blockSignals(False)

    copy.valueChanged.connect(source.setValue)
    source.valueChanged.connect(show)
    show(source.value())
    v.addWidget(label)
    v.addWidget(copy)
    v.addStretch(1)
    box._mirror = _EnabledMirror(source, copy)  # noqa: SLF001
    box.slider = copy
    return box


class ModernLayout(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.w = window
        mb = window.menu_bar_

        self.ribbon = ribbon.Ribbon(mb.file_menu)
        self.leftover = ribbon.build(window, self.ribbon)
        window._ribbon_opacity_group.widget(mirror_slider(window.transparent_sdr, "Độ trong suốt", "#2563EB", "%"))
        adjust = window._ribbon_adjust_group
        adjust.widget(mirror_slider(window.brightness_sdr, "Độ sáng", "#F5B700"))
        adjust.widget(mirror_slider(window.contrast_sdr, "Độ tương phản", "#16A34A"))

        self.toolbar = QToolBar("Ribbon", window)
        self.toolbar.setObjectName(RIBBON_TOOLBAR)
        self.toolbar.setMovable(False)
        self.toolbar.setFloatable(False)
        self.toolbar.addWidget(self.ribbon)
        self.toolbar.toggleViewAction().setVisible(False)
        self.toolbar.hide()
        first = next((t for t in window.findChildren(QToolBar) if t.parent() is window and t is not self.toolbar
                      and window.toolBarArea(t) == Qt.ToolBarArea.TopToolBarArea), None)
        if first is not None:
            window.insertToolBar(first, self.toolbar)
            window.insertToolBarBreak(first)
        else:
            window.addToolBar(Qt.ToolBarArea.TopToolBarArea, self.toolbar)

        self.palette = CommandPalette(window)
        self.ribbon.search_requested.connect(self.palette.open_palette)
        self.shortcut = QShortcut(QKeySequence("Ctrl+K"), window)
        self.shortcut.activated.connect(self.palette.open_palette)
        self.shortcut.setEnabled(False)

        self.toasts = ToastManager(window)

        by_text = {path.split(" › ")[-1]: a for path, a in collect(window.menuBar())}
        self.start_screen = StartScreen(
            window,
            {
                "Mở ảnh raster": by_text.get("Mở file raster"),
                "Mở dữ liệu vector": by_text.get("Mở file vector"),
                "Mở dự án": by_text.get("Mở dự án"),
                "Tải ảnh vệ tinh": by_text.get("Tải ảnh miễn phí (không cần tài khoản)"),
            },
            [
                ("Phát hiện tàu thuyền", by_text.get("Tàu thuyền")),
                ("Theo dõi đối tượng", by_text.get("Theo dõi đối tượng")),
                ("Phân đoạn tòa nhà", by_text.get("Phân đoạn tòa nhà")),
                ("Phát hiện thay đổi", by_text.get("Phát hiện thay đổi")),
                ("Đo diện tích", by_text.get("Đo diện tích")),
            ],
            window.main_controller.project_model.get_recent_projects,
            window.main_controller.open_project,
        )
        self.start_screen.hide()

        self.status = StatusExtras(window.mainStatusBar)
        window.mainStatusBar.addWidget(self.status)
        self.status.hide()

        project = QgsProject.instance()
        for signal in (project.layersAdded, project.layersRemoved, project.cleared, project.readProject):
            signal.connect(self.update_start_screen)
        self._build_theme_toggle()
        theme.notifier().changed.connect(self._theme_changed)  # bound method: disconnected with this object
        from vgeoint.app.modern import dialogs

        polisher = dialogs.install()  # hộp thoại: một lần cho cả ứng dụng
        if polisher is not None:
            polisher.watch(window)
        self.modern = False
        self._started = False  # apply() lúc dựng cửa sổ: trạng thái thanh công cụ Cổ điển chưa có nghĩa
        self._classic_visible: set[str] | None = None
        if theme.is_modern():
            self.apply(True)
        self._started = True

    # ------------------------------------------------------------------ switching
    def classic_toolbars(self) -> list[QToolBar]:
        return [t for t in self.w.findChildren(QToolBar) if t.parent() is self.w and t is not self.toolbar]

    def apply(self, modern: bool):
        w = self.w
        if modern == self.modern:
            return
        self.modern = modern
        toolbars = self.classic_toolbars()
        if modern:
            # thanh nào đang hiện thì nhớ lại để về Cổ điển chỉ hiện đúng các thanh đó (thanh người dùng đã ẩn
            # vẫn ẩn). Khởi động ở Hiện đại: chưa biết, hiện mọi thanh có lệnh.
            self._classic_visible = {t.objectName() for t in toolbars if not t.isHidden()} if self._started else None
            for t in toolbars:
                t.hide()
        else:
            remembered = self._classic_visible
            for t in toolbars:
                if remembered is not None:
                    t.setVisible(t.objectName() in remembered)
                elif any(not a.isSeparator() for a in t.actions()):
                    t.show()
            if remembered is None:
                # Started in Modern: take the visible toolbars from the last Classic session (toolbars it does
                # not know stay shown), else the toolbars the user hid in Classic come back and are saved so.
                restore = getattr(w, "restore_classic_layout", None)
                if restore is not None:
                    restore()
        w.menuBar().setVisible(not modern)
        self.toolbar.setVisible(modern)
        self.status.setVisible(modern)
        self.shortcut.setEnabled(modern)
        if not modern:
            self.toasts.clear()
            self.palette.hide()
        icons.apply_icons(w.findChildren(QAction), modern)
        for b in self.ribbon.buttons():
            b.sync()
        self.update_start_screen()

    # ------------------------------------------------------------------ bật/tắt giao diện
    TOGGLE_SHORTCUT = "Ctrl+Shift+T"
    LAST_MODERN_KEY = "UI/LastModernTheme"

    def _build_theme_toggle(self):
        """Nút "Giao diện hiện đại" trên thẻ Trang chủ (bấm: về Cổ điển; mũi tên: chọn chủ đề), nút cùng tên ở
        góc phải thanh thực đơn của Cổ điển (bấm: sang Hiện đại) và phím tắt Ctrl+Shift+T ở cả hai giao diện.
        Nút ở góc thực đơn không đẩy lệch thanh công cụ nào: Cổ điển chỉ khác báo cáo đúng chỗ nút này."""
        w = self.w
        self.toggle_action = QAction("Giao diện hiện đại", w)
        self.toggle_action.setCheckable(True)
        self.toggle_action.setChecked(theme.is_modern())
        self.toggle_action.setShortcut(QKeySequence(self.TOGGLE_SHORTCUT))
        self.toggle_action.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
        self.toggle_action.setToolTip("Bật/tắt giao diện hiện đại (tắt: về giao diện Cổ điển)")
        self.toggle_action.triggered.connect(self.toggle_theme)
        w.addAction(self.toggle_action)  # phím tắt chạy cả khi thực đơn / ribbon bị ẩn

        bar = w.menuBar()
        self.classic_toggle = QToolButton(bar)
        self.classic_toggle.setObjectName("ClassicThemeToggle")
        self.classic_toggle.setText("Giao diện hiện đại")
        self.classic_toggle.setIcon(icons.fluent("dark_theme"))
        self.classic_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.classic_toggle.setAutoRaise(True)
        self.classic_toggle.setToolTip(f"Chuyển sang giao diện hiện đại ({self.TOGGLE_SHORTCUT})")
        self.classic_toggle.clicked.connect(self.toggle_theme)
        bar.setCornerWidget(self.classic_toggle, Qt.Corner.TopRightCorner)  # ẩn cùng thực đơn ở Hiện đại

        self.theme_menu = QMenu(w)
        self.theme_group = QActionGroup(self.theme_menu)
        self.theme_actions = {}
        for name, title in theme.THEMES.items():
            a = self.theme_menu.addAction(title)
            a.setCheckable(True)
            a.setData(name)
            self.theme_group.addAction(a)
            self.theme_actions[name] = a
            a.triggered.connect(lambda _c=False, n=name: self.switch_theme(n))
        self._sync_theme_actions()

        group = getattr(w, "_ribbon_view_group", None)
        if group is not None:
            group.large(self.toggle_action, "Giao diện\nhiện đại")
            button = group.buttons[-1]
            button.setMenu(self.theme_menu)
            button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
            self.toggle_button = button

    def _sync_theme_actions(self):
        self.toggle_action.setChecked(theme.is_modern())
        for name, a in self.theme_actions.items():
            a.setChecked(name == theme.current())  # biểu tượng: apply_icons() theo ICON_BY_TEXT

    def toggle_theme(self, *_):
        from vgeoint.common.utils import settings

        if theme.is_modern():
            self.switch_theme(theme.CLASSIC)
        else:
            last = str(settings().value(self.LAST_MODERN_KEY, theme.MODERN))
            self.switch_theme(last if last in theme.MODERN_THEMES else theme.MODERN)

    def switch_theme(self, name: str):
        """Đổi và lưu chủ đề ngay (không cần vào Cài đặt chung)."""
        from qgis.core import Qgis

        from vgeoint.common.utils import settings

        if name not in theme.THEMES:
            return
        if name in theme.MODERN_THEMES:
            settings().setValue(self.LAST_MODERN_KEY, name)
        if name != theme.current():
            to_classic = name == theme.CLASSIC
            theme.save_theme(name)
            theme.apply(name)
            if to_classic:  # Cổ điển chính xác từng điểm ảnh chỉ khi khởi động lại
                self.w._push("Giao diện", "Đã chuyển sang giao diện Cổ điển (Ctrl+Shift+T để bật lại Hiện đại). "
                             "Khởi động lại phần mềm để giao diện hiển thị chính xác như ban đầu.",
                             Qgis.MessageLevel.Info)
        self._sync_theme_actions()

    def _theme_changed(self, name: str):
        modern = name in theme.MODERN_THEMES
        if modern and self.modern:  # sáng <-> tối: tô lại biểu tượng
            icons.apply_icons(self.w.findChildren(QAction), True)
            for b in self.ribbon.buttons():
                b.sync()
            self.status.refresh_icons()
            self.start_screen.refresh_icons()
        else:
            self.apply(modern)
        self.classic_toggle.setIcon(icons.fluent("dark_theme"))  # màu theo chế độ vừa chọn
        self._sync_theme_actions()

    def update_start_screen(self, *_):
        show = self.modern and not QgsProject.instance().mapLayers()
        if show:
            self.start_screen.refresh_recent()
            self.start_screen.raise_()
        self.start_screen.setVisible(show)

    def toast(self, title: str, text: str, kind: str = "info", msecs: int = 4000):
        return self.toasts.show(title, text, kind, msecs)
