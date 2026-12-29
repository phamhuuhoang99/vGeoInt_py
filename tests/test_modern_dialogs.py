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


def test_dialog_without_run_button_keeps_default(theme, window, qtbot):
    """No recognised run button: the dialog's own default button stays (Enter still works)."""
    from qgis.PyQt.QtWidgets import QDialog, QPushButton, QVBoxLayout

    theme.apply(theme.MODERN)

    class NotesDialog(QDialog):  # a vgeoint dialog: module path decides _is_ours
        pass

    NotesDialog.__module__ = "vgeoint.app.dialogs.fake_notes"
    dlg = NotesDialog(window)
    v = QVBoxLayout(dlg)
    go, close = QPushButton("Đi tới", dlg), QPushButton("Thoát", dlg)
    v.addWidget(go)
    v.addWidget(close)
    go.setDefault(True)
    dlg.show()
    qtbot.waitExposed(dlg)
    assert go.isDefault()
    assert close.text() == "Đóng"  # still polished
    dlg.close()


def test_child_dialog_polished_on_show(theme, window, qtbot):
    """Dialogs are caught through their parent (no app-wide event filter)."""
    theme.apply(theme.MODERN)
    dlg = _tracking(window)
    dlg.show()
    qtbot.waitExposed(dlg)
    assert dlg.startBtn.property("vgRole") == "primary"
    child = _tracking(dlg)  # dialog of a dialog: caught through the polished parent
    child.show()
    qtbot.waitExposed(child)
    assert child.startBtn.property("vgRole") == "primary"
    child.close()
    dlg.close()


def test_dark_switch_repolishes_open_dialog(theme, window, qtbot):
    from qgis.PyQt.QtWidgets import QDialog, QPushButton, QVBoxLayout

    from vgeoint.app.modern.icons import fluent

    class PickDialog(QDialog):
        pass

    PickDialog.__module__ = "vgeoint.app.dialogs.fake_pick"
    theme.apply(theme.MODERN)
    dlg = PickDialog(window)
    v = QVBoxLayout(dlg)
    pick, run = QPushButton("...", dlg), QPushButton("Chạy", dlg)
    v.addWidget(pick)
    v.addWidget(run)
    dlg.show()
    qtbot.waitExposed(dlg)
    light = pick.icon().cacheKey()
    assert light == fluent("folder_open").cacheKey()
    theme.apply(theme.DARK)
    assert pick.icon().cacheKey() == fluent("folder_open").cacheKey() != light  # icon in the dark colour
    theme.apply(theme.CLASSIC)
    assert pick.text() == "..." and pick.icon().isNull()
    dlg.close()


def test_relabelled_buttons_not_clipped(theme, window, qtbot):
    """"Xóa log" -> "Xóa nhật ký" in a button limited to 80 px in the .ui: it grows, and shrinks back in Classic."""
    from qgis.PyQt.QtWidgets import QPushButton

    from vgeoint.app.dialogs.building_segmentation import BuildingSegmentationDialog

    dlg = BuildingSegmentationDialog(window, window.map_canvas, window.layer_tree_view)
    before = {b.objectName(): b.maximumWidth() for b in dlg.findChildren(QPushButton)}
    theme.apply(theme.MODERN)
    dlg.show()
    qtbot.waitExposed(dlg)
    buttons = [b for b in dlg.findChildren(QPushButton) if b.text()]
    qtbot.waitUntil(lambda: all(b.width() >= b.sizeHint().width() for b in buttons))  # after the layout runs
    assert dlg.clearLogButton.text() == "Xóa nhật ký" and dlg.clearLogButton.maximumWidth() > 80
    theme.apply(theme.CLASSIC)
    assert {b.objectName(): b.maximumWidth() for b in dlg.findChildren(QPushButton)} == before
    dlg.close()


def test_preview_empty_state_survives_list_deleted_first(qgis_app, qtbot):
    """Đóng hộp thoại: danh sách ảnh bị xóa trước lớp phủ, model của nó vẫn phát rowsRemoved/modelReset."""
    from qgis.PyQt import sip
    from qgis.PyQt.QtWidgets import QListWidget, QWidget

    from vgeoint.app.modern.dialogs import PreviewEmptyState

    page = QWidget()
    qtbot.addWidget(page)
    image_list = QListWidget(page)
    image_list.addItems(["a.tif", "b.tif"])
    empty = PreviewEmptyState(page, image_list)
    assert not empty.isVisibleTo(page)
    sip.delete(image_list)  # ~QListWidget xóa các mục -> tín hiệu model tới refresh()
    assert not sip.isdeleted(empty)


def test_dates_not_clipped(theme, window, qtbot):
    """A QDateEdit with a calendar is drawn like a combo box: the whole date must fit next to its arrow."""
    from qgis.PyQt.QtWidgets import QDateEdit, QLineEdit, QStyle, QStyleOptionFrame

    from vgeoint.app.dialogs.sea_monitor import SeaMonitorDialog

    theme.apply(theme.MODERN)
    dlg = SeaMonitorDialog(window, window.map_canvas, window.layer_tree_view)
    dlg.show()
    qtbot.waitExposed(dlg)
    edits = dlg.findChildren(QDateEdit)
    assert len(edits) == 2
    for edit in edits:
        line = edit.findChild(QLineEdit)
        option = QStyleOptionFrame()
        line.initStyleOption(option)
        shown = line.style().subElementRect(QStyle.SubElement.SE_LineEditContents, option, line)  # without the padding
        assert shown.width() >= line.fontMetrics().horizontalAdvance("28/08/2028") + 4  # Qt keeps 2 pixels a side
        assert line.geometry().right() < edit.width() - 22  # clear of the arrow
    dlg.close()
