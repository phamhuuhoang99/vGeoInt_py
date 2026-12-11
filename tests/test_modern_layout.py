"""Bố cục cửa sổ chính của chủ đề Hiện đại: ribbon, Ctrl+K, màn hình bắt đầu, toast, trạng thái."""

import pytest
from qgis.core import Qgis, QgsProject, QgsRasterLayer
from qgis.PyQt.QtWidgets import QToolBar

from tests.conftest import make_raster


@pytest.fixture
def theme(qgis_app):
    from vgeoint.common import theme

    yield theme
    theme.apply(theme.CLASSIC)


def _leaf_actions(window):
    found = []

    def walk(menu):
        for a in menu.actions():
            if a.isSeparator():
                continue
            if a.menu() is not None:
                walk(a.menu())
            else:
                found.append(a)

    for top in window.menuBar().actions():
        if top.menu() is not None:
            walk(top.menu())
    return found


def test_classic_start_untouched(window):
    layout = window.modern_layout
    assert not layout.modern
    assert layout.toolbar.isHidden() and not window.menuBar().isHidden()
    assert layout.start_screen.isHidden() and layout.status.isHidden()
    assert not layout.shortcut.isEnabled()
    assert window.createPopupMenu() is not None
    # The ribbon toolbar is not offered in the toolbar list.
    assert not layout.toolbar.toggleViewAction().isVisible()


def test_every_menu_command_is_reachable(window):
    layout = window.modern_layout
    assert layout.leftover == []
    in_ribbon = {id(b.action_) for b in layout.ribbon.buttons()}
    file_menu = window.menu_bar_.file_menu
    basemap_items = {id(a) for a in window.menu_bar_.basemap_menu.actions()}
    missing = [a.text() for a in _leaf_actions(window)
               if id(a) not in in_ribbon and a not in file_menu.actions() and id(a) not in basemap_items]
    assert missing == []


def test_switch_to_modern_and_back(theme, window):
    layout = window.modern_layout
    visible_before = {t.objectName() for t in layout.classic_toolbars() if not t.isHidden()}
    zoom = window.menu_bar_.zoom_in_act
    help_menu = window.menu_bar_.help_menu.menuAction()
    zoom_key, help_key = zoom.icon().cacheKey(), help_menu.icon().cacheKey()

    theme.apply(theme.MODERN)
    assert layout.modern and not layout.toolbar.isHidden() and window.menuBar().isHidden()
    assert all(t.isHidden() for t in layout.classic_toolbars())
    assert layout.shortcut.isEnabled() and not layout.status.isHidden()
    assert window.createPopupMenu() is None
    assert zoom.icon().cacheKey() != zoom_key
    assert help_menu.icon().cacheKey() == help_key  # menu titles keep their look

    theme.apply(theme.CLASSIC)
    assert not layout.modern and layout.toolbar.isHidden() and not window.menuBar().isHidden()
    assert {t.objectName() for t in layout.classic_toolbars() if not t.isHidden()} == visible_before
    assert zoom.icon().cacheKey() == zoom_key


def test_ribbon_button_drives_action(theme, window):
    theme.apply(theme.MODERN)
    layout = window.modern_layout
    act = window.layer_panel_widget.toggleViewAction()
    button = next(b for b in layout.ribbon.buttons() if b.action_ is act)
    assert button.isCheckable() and button.isChecked() == act.isChecked()
    before = act.isChecked()
    button.click()
    assert act.isChecked() is not before and button.isChecked() == act.isChecked()
    button.click()
    assert act.isChecked() is before

    undo = next(b for b in layout.ribbon.buttons() if b.action_ is window.undo_act)
    assert not undo.isEnabled()
    window.undo_act.setEnabled(True)
    assert undo.isEnabled()
    window.undo_act.setEnabled(False)


def test_ribbon_sliders_mirror_toolbar_sliders(window):
    layout = window.modern_layout
    from qgis.PyQt.QtWidgets import QSlider

    sliders = {s.toolTip(): s for s in layout.ribbon.findChildren(QSlider)}
    copy = sliders[window.transparent_sdr.toolTip()]
    copy.setValue(40)
    assert window.transparent_sdr.value() == 40
    window.transparent_sdr.setValue(70)
    assert copy.value() == 70
    window.set_brightness_contrast_enabled(False)
    assert not sliders[window.brightness_sdr.toolTip()].isEnabled()
    window.set_brightness_contrast_enabled(True)
    assert sliders[window.brightness_sdr.toolTip()].isEnabled()
    window.transparent_sdr.setValue(100)


def test_command_palette(theme, window):
    from vgeoint.app.modern.command_palette import collect, fold, matches

    assert fold("Phát hiện Đường đi") == "phat hien duong di"
    assert matches("tau thuyen", "Công cụ › Theo dõi tàu thuyền")
    assert matches("theo doi tau", "Công cụ › Theo dõi tàu thuyền")
    assert not matches("may bay", "Công cụ › Theo dõi tàu thuyền")
    paths = [p for p, _ in collect(window.menuBar())]
    assert "Công cụ › Lọc ảnh" in paths and "Tải ảnh vệ tinh › Ảnh nền trực tuyến (chỉ xem) › OpenStreetMap" in paths

    theme.apply(theme.MODERN)
    palette = window.modern_layout.palette
    fired = []
    window.menu_bar_.fit_view_act.triggered.connect(lambda *_: fired.append(1))
    palette.open_palette()
    palette.edit.setText("xem toan bo")
    assert palette.list.count() == 1
    palette._run(palette.list.currentItem())
    assert fired == [1] and not palette.isVisible()


def test_start_screen_follows_layers(theme, window, tmp_path):
    layout = window.modern_layout
    theme.apply(theme.MODERN)
    assert not layout.start_screen.isHidden()
    layer = QgsRasterLayer(make_raster(tmp_path / "a.tif"), "a")
    QgsProject.instance().addMapLayer(layer)
    assert layout.start_screen.isHidden()
    QgsProject.instance().removeMapLayer(layer.id())
    assert not layout.start_screen.isHidden()
    theme.apply(theme.CLASSIC)
    assert layout.start_screen.isHidden()


def test_start_screen_recent_projects(theme, window, tmp_path, monkeypatch):
    project_file = tmp_path / "du_an.qgz"
    project_file.write_bytes(b"x")
    model = window.main_controller.project_model
    monkeypatch.setattr(model, "get_recent_projects", lambda: [str(project_file), str(tmp_path / "mat.qgz")])
    opened = []
    screen = window.modern_layout.start_screen
    monkeypatch.setattr(screen, "open_recent", opened.append)
    screen.recent_provider = model.get_recent_projects
    theme.apply(theme.MODERN)
    buttons = [screen.recent_box.itemAt(i).widget() for i in range(screen.recent_box.count())]
    assert [b.toolTip() for b in buttons] == [str(project_file)]  # missing files are not listed
    buttons[0].click()
    assert opened == [str(project_file)]


def test_push_uses_toasts_only_in_modern(theme, window):
    layout = window.modern_layout
    window._push("Tiêu đề", "Nội dung", Qgis.MessageLevel.Info)
    assert layout.toasts.toasts == []
    theme.apply(theme.MODERN)
    window._push("Lưu", "Đã lưu", Qgis.MessageLevel.Success)
    assert [t.kind for t in layout.toasts.toasts] == ["success"]
    theme.apply(theme.CLASSIC)
    assert layout.toasts.toasts == []


def test_window_state_per_theme(theme, window):
    from vgeoint.app import main_window as mw
    from vgeoint.common.utils import settings

    assert mw._window_state_key() == "WindowState"
    theme.apply(theme.MODERN)
    assert mw._window_state_key() == "WindowStateModern"
    window.save_settings()
    assert settings().value("WindowStateModern") is not None
    settings().remove("WindowStateModern")


def test_task_monitor(qgis_app):
    from vgeoint.ai.runner import ScriptRunner, task_monitor
    from vgeoint.app.modern.status import StatusExtras

    status = StatusExtras()
    runner = ScriptRunner()
    runner._script = "detect_track_video_onnx.py"
    runner.started.emit()
    assert task_monitor().names() == ["detect_track_video_onnx"]
    assert status.task_label.text() == "Đang chạy: detect_track_video_onnx"
    runner.finished.emit(0, False)
    assert task_monitor().names() == [] and status.task_label.isHidden()
    runner.started.emit()
    from qgis.PyQt import sip
    sip.delete(runner)  # its dialog was closed while the script ran
    assert task_monitor().names() == [] and status.task_label.isHidden()
    status.set_device("NVIDIA GeForce RTX 2080 Ti")
    assert status.device_label.text() == "Xử lý AI: GPU (RTX 2080 Ti)"
    status.set_device(None)
    assert status.device_label.text() == "Xử lý AI: CPU"


def test_open_recent_project_without_dialog(window, tmp_path, monkeypatch):
    from qgis.PyQt.QtWidgets import QFileDialog

    path = str(tmp_path / "p.qgz")
    QgsProject.instance().addMapLayer(QgsRasterLayer(make_raster(tmp_path / "b.tif"), "b"))
    assert QgsProject.instance().write(path)
    QgsProject.instance().clear()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: pytest.fail("no dialog expected"))
    window.main_controller.project_model.is_modified = False
    window.main_controller.open_project(path)
    assert [lyr.name() for lyr in QgsProject.instance().mapLayers().values()] == ["b"]


def test_ribbon_toolbar_not_in_classic_toolbars(window):
    layout = window.modern_layout
    assert layout.toolbar not in layout.classic_toolbars()
    assert all(isinstance(t, QToolBar) for t in layout.classic_toolbars())


def test_theme_toggle_button_and_shortcut(window, qtbot):
    from qgis.PyQt.QtWidgets import QToolButton

    from vgeoint.common import theme

    layout = window.modern_layout
    try:
        assert layout.toggle_action.shortcut().toString() == "Ctrl+Shift+T"
        assert not layout.toggle_action.isChecked()
        assert layout.toggle_action in window.actions()
        corner = window.menuBar().cornerWidget()  # Classic: one button, right of the menus
        assert corner is layout.classic_toggle and corner.text() == "Giao diện hiện đại"

        corner.click()  # Classic -> Modern
        assert theme.current() == theme.MODERN and theme.saved_theme() == theme.MODERN and layout.modern
        button = layout.toggle_button
        assert button in window._ribbon_view_group.buttons and button.isChecked()
        assert button.popupMode() == QToolButton.ToolButtonPopupMode.MenuButtonPopup
        assert [a.data() for a in layout.theme_menu.actions()] == [theme.CLASSIC, theme.MODERN, theme.DARK]

        layout.theme_actions[theme.DARK].trigger()  # menu: dark
        assert theme.current() == theme.DARK and layout.modern and layout.theme_actions[theme.DARK].isChecked()

        button.click()  # toggle off: back to Classic
        assert theme.current() == theme.CLASSIC and not layout.modern and theme.saved_theme() == theme.CLASSIC
        assert not layout.toggle_action.isChecked()
        layout.toggle_action.trigger()  # on again: the last Modern variant (dark)
        assert theme.current() == theme.DARK
    finally:
        theme.apply(theme.CLASSIC)
        theme.save_theme(theme.CLASSIC)


def test_toasts_keep_timeout_zero_and_are_capped(theme, window, monkeypatch):
    from vgeoint.app.modern import toast as toast_mod
    from vgeoint.common.utils import settings

    layout = window.modern_layout
    theme.apply(theme.MODERN)
    shown = []
    real = layout.toasts.show
    monkeypatch.setattr(layout.toasts, "show", lambda *a: shown.append(a) or real(*a))
    old = settings().value("MessageTimeout")
    settings().setValue("MessageTimeout", 0)
    try:
        window._push("Lỗi", "Giữ đến khi đóng", Qgis.MessageLevel.Critical)
    finally:
        settings().setValue("MessageTimeout", 4 if old is None else old)
    assert shown[-1][-1] == 0  # msecs 0: no auto-hide, like the message bar
    for i in range(toast_mod.MAX_TOASTS + 3):
        window._push("Tin", str(i), Qgis.MessageLevel.Info)
    window.show()
    from qgis.PyQt.QtCore import QCoreApplication, QEvent

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert len(layout.toasts.toasts) == toast_mod.MAX_TOASTS


def test_back_to_classic_keeps_hidden_toolbars(theme, window):
    window.show()
    help_bar = window.findChild(QToolBar, "HelpToolBar")
    help_bar.hide()
    theme.apply(theme.MODERN)
    assert help_bar.isHidden()
    theme.apply(theme.CLASSIC)
    assert help_bar.isHidden()  # the user's choice is kept
    assert window.findChild(QToolBar, "mainToolBar").isVisible()


def test_back_to_classic_after_modern_start_keeps_classic_layout(theme, window):
    """Started in Modern, then Classic: the toolbars hidden in the last Classic session stay hidden (and are not
    saved as shown on exit)."""
    from vgeoint.app import main_window as mw
    from vgeoint.common.utils import settings

    window.show()
    help_bar = window.findChild(QToolBar, "HelpToolBar")
    help_bar.hide()
    window.save_settings()  # last Classic session
    try:
        theme.apply(theme.MODERN)
        layout = window.modern_layout
        layout._classic_visible = None  # what a start in Modern leaves: the Classic toolbars are not known
        theme.apply(theme.CLASSIC)
        assert help_bar.isHidden()
        assert window.findChild(QToolBar, "mainToolBar").isVisible()
        assert layout.toolbar.isHidden() and not window.menuBar().isHidden()
        window.save_settings()
        help_bar.show()
        window.restoreState(settings().value(mw.CLASSIC_STATE_KEY), mw.WINDOW_STATE_VERSION)
        assert help_bar.isHidden()  # the saved Classic layout still has it hidden
    finally:
        settings().remove(mw.CLASSIC_STATE_KEY)
        settings().remove(mw.MODERN_STATE_KEY)


def test_gpu_detected_only_when_status_shown(theme, window, monkeypatch):
    from vgeoint.app.modern import status as status_mod

    calls = []
    monkeypatch.setattr(status_mod, "_gpu_cache", [])
    monkeypatch.setattr(status_mod.StatusExtras, "_detect_gpu", lambda self: calls.append(self))
    window.show()  # Classic: the status is hidden, nothing is run
    assert calls == []
    theme.apply(theme.MODERN)
    assert len(calls) == 1


def test_classic_toggle_icon_follows_variant(theme, window):
    from vgeoint.app.modern.icons import fluent

    layout = window.modern_layout
    theme.apply(theme.DARK)
    theme.apply(theme.CLASSIC)
    assert layout.classic_toggle.icon().cacheKey() == fluent("dark_theme").cacheKey()  # light colour again
