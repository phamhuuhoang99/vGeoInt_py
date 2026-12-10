"""Phần 4: hộp thoại ở giao diện Hiện đại (nút chính, nhãn, màu viết cứng, khung log)."""

import pytest


@pytest.fixture
def theme(qgis_app):
    from vgeoint.common import theme

    yield theme
    theme.apply(theme.CLASSIC)
    theme.save_theme(theme.CLASSIC)


def _tracking(window):
    from vgeoint.app.dialogs.object_tracking import ObjectTrackingDialog

    return ObjectTrackingDialog(window, window.map_canvas, window.layer_tree_view)


def _snapshot(dlg):
    from qgis.PyQt.QtWidgets import QGroupBox, QLabel, QPushButton

    return (
        [(b.text(), b.isDefault(), b.autoDefault(), b.styleSheet(), b.property("vgRole"))
         for b in dlg.findChildren(QPushButton)],
        [g.title() for g in dlg.findChildren(QGroupBox)],
        [(lbl.text(), lbl.styleSheet()) for lbl in dlg.findChildren(QLabel)],
    )


def test_classic_dialogs_untouched(theme, window, qtbot):
    dlg = _tracking(window)
    before = _snapshot(dlg)
    dlg.show()
    qtbot.waitExposed(dlg)
    after = _snapshot(dlg)
    strip = lambda snap: ([b[:1] + b[2:] for b in snap[0]], snap[1], snap[2])  # noqa: E731 (isDefault: Qt's)
    assert strip(after) == strip(before)
    # Classic keeps the old behaviour: the focused "Duyệt" becomes the blue default button
    assert dlg.browseVideoBtn.text() == "Duyệt" and dlg.browseVideoBtn.isDefault()
    dlg.close()


def test_modern_tracking_dialog(theme, window, qtbot):
    dlg = _tracking(window)
    before = _snapshot(dlg)
    theme.apply(theme.MODERN)
    dlg.show()
    qtbot.waitExposed(dlg)
    assert dlg.startBtn.isDefault() and dlg.startBtn.property("vgRole") == "primary"
    for b in (dlg.browseVideoBtn, dlg.browseOutputBtn, dlg.clearLogBtn, dlg.closeBtn):
        assert not b.isDefault() and not b.autoDefault()  # focus no longer makes "Duyệt" the blue button
    assert dlg.browseVideoBtn.text() == "Chọn…" and dlg.clearLogBtn.text() == "Xóa nhật ký"
    titles = [g.title() for g in dlg.findChildren(__import__("qgis.PyQt.QtWidgets", fromlist=["QGroupBox"]).QGroupBox)]
    assert "Tiến trình xử lý" in titles and "Log" not in titles
    assert dlg.logTextEdit.property("vgRole") == "log"

    theme.apply(theme.CLASSIC)  # everything comes back
    assert _snapshot(dlg) == before
    dlg.close()


def test_dialog_opened_after_switch_and_hardcoded_colours(theme, window, qtbot):
    from vgeoint.app.dialogs.image_blending import ImageBlendingDialog

    theme.apply(theme.MODERN)
    dlg = ImageBlendingDialog(window)
    green = dlg.process_btn.styleSheet()
    assert "#4CAF50" in green
    dlg.show()
    qtbot.waitExposed(dlg)
    assert dlg.process_btn.styleSheet() == "" and dlg.process_btn.property("vgRole") == "primary"
    theme.apply(theme.CLASSIC)
    assert dlg.process_btn.styleSheet() == green
    dlg.close()


def test_apply_button_and_ellipsis(theme, window, qtbot):
    from vgeoint.app.dialogs.color_composite import ColorCompositeDialog

    theme.apply(theme.MODERN)
    dlg = ColorCompositeDialog(window, window.map_canvas, window.layer_tree_view)
    dlg.show()
    qtbot.waitExposed(dlg)
    assert dlg.applyBtn.text() == "Áp dụng" and dlg.okBtn.property("vgRole") == "primary"
    dlg.close()


def test_labels_cleaned():
    from vgeoint.app.modern.dialogs import clean

    assert clean("▶  Phát hiện xe tăng") == "Phát hiện xe tăng"
    assert clean("🤖 ML Phân tích thay đổi") == "ML Phân tích thay đổi"
    assert clean("&Đồng ý") == "Đồng ý"
    assert clean("Chạy phát hiện && nối quỹ đạo") == "Chạy phát hiện & nối quỹ đạo"


def test_log_colours_follow_theme(theme):
    assert theme.log_colors() == {"error": "#ff6b6b", "ok": "#7ee787", "warn": "#f0c674"}  # classic unchanged
    theme.apply(theme.MODERN)
    t = theme.tokens()
    assert theme.log_colors() == {"error": t["danger"], "ok": t["success"], "warn": t["warning"]}


def test_preview_empty_state_and_left_panel(theme, window, qtbot):
    from qgis.PyQt.QtWidgets import QSplitter

    from vgeoint.app.dialogs.uav_trajectory import UavTrajectoryDialog
    from vgeoint.app.modern.dialogs import PreviewEmptyState

    theme.apply(theme.MODERN)
    dlg = UavTrajectoryDialog(window)
    dlg.image_list.clear()
    scroll = dlg.findChild(QSplitter).widget(0)
    old_min = scroll.minimumWidth()
    dlg.show()
    qtbot.waitExposed(dlg)
    empty = dlg.findChild(PreviewEmptyState)
    assert empty is not None and empty.isVisible()  # no black viewer before the first result
    assert scroll.minimumWidth() >= scroll.widget().minimumSizeHint().width()  # no clipped options
    dlg.image_list.addItem("anh_1.jpg")
    assert not empty.isVisible()
    dlg.image_list.clear()
    assert empty.isVisible()

    theme.apply(theme.CLASSIC)
    qtbot.waitUntil(lambda: dlg.findChild(PreviewEmptyState) is None)
    assert scroll.minimumWidth() == old_min
    dlg.close()
