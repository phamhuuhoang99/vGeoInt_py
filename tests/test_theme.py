"""Chủ đề Cổ điển / Hiện đại."""

import re
from pathlib import Path

import pytest


@pytest.fixture
def theme(qgis_app):
    from vgeoint.common import theme

    yield theme
    theme.apply(theme.CLASSIC)
    theme.save_theme(theme.CLASSIC)


def test_classic_by_default_changes_nothing(qgis_app):
    from vgeoint.common import theme

    assert theme.saved_theme() == theme.CLASSIC
    assert theme.current() == theme.CLASSIC
    assert qgis_app.styleSheet() == ""


def test_modern_stylesheet_is_complete(theme):
    qss = theme.modern_stylesheet()
    assert "$" not in qss
    assert qss.count("{") == qss.count("}")
    urls = re.findall(r"url\(([^)]+)\)", qss)
    assert urls and all(Path(u).is_file() for u in urls)
    assert theme.tokens()["accent"] in qss


def test_main_window_classic_styles_unchanged(window):
    from vgeoint.app import main_window as mw

    # Classic must keep exactly the stylesheets the report's screenshots were taken with.
    assert window.styleSheet() == mw.TOOL_BUTTON_STYLE + mw.MENU_BAR_STYLE
    assert window.layer_tree_view.styleSheet() == mw.LAYER_TREE_STYLE
    assert window.brightness_sdr.styleSheet() == mw._slider_style("#FBD362")
    assert window.contrast_sdr.styleSheet() == mw._slider_style("#86BF65")
    assert window.brightness_ledr.styleSheet() == mw.LINE_EDIT_STYLE


def test_switch_to_modern_and_back(theme, window, qgis_app):
    from vgeoint.app import main_window as mw

    original_style = qgis_app.style().name()
    seen = []
    theme.notifier().changed.connect(seen.append)

    theme.apply(theme.MODERN)
    assert theme.is_modern() and seen == [theme.MODERN]
    assert qgis_app.palette().highlight().color().name().upper() == theme.tokens()["accent"]
    assert qgis_app.styleSheet() == theme.modern_stylesheet()
    assert window.styleSheet() == "" and window.layer_tree_view.styleSheet() == ""
    assert "#F5B700" in window.brightness_sdr.styleSheet()
    assert window.brightness_ledr.styleSheet() == mw.MODERN_VALUE_EDIT_STYLE

    theme.apply(theme.CLASSIC)
    assert seen == [theme.MODERN, theme.CLASSIC]
    assert qgis_app.styleSheet() == "" and qgis_app.style().name() == original_style
    assert window.styleSheet() == mw.TOOL_BUTTON_STYLE + mw.MENU_BAR_STYLE
    assert window.brightness_sdr.styleSheet() == mw._slider_style("#FBD362")
    theme.notifier().changed.disconnect(seen.append)


def test_bound_widget_created_while_modern(theme, qgis_app):
    from qgis.PyQt.QtWidgets import QLabel

    theme.apply(theme.MODERN)
    label = theme.bind(QLabel(), "color: red;", "color: blue;")
    assert label.styleSheet() == "color: blue;"
    theme.apply(theme.CLASSIC)
    assert label.styleSheet() == "color: red;"


def test_modern_icon_overrides(theme, tmp_path, monkeypatch):
    from vgeoint.common.utils import get_icon

    icons = tmp_path / "icons"
    icons.mkdir()
    (icons / "ui_theme_test.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><rect width="16" height="16"/></svg>'
    )
    monkeypatch.setattr(theme, "MODERN_DIR", tmp_path)
    assert get_icon("ui_theme_test.svg").isNull()  # classic: modern icons are ignored
    monkeypatch.undo()
    theme.apply(theme.MODERN)
    monkeypatch.setattr(theme, "MODERN_DIR", tmp_path)
    assert not get_icon("ui_theme_test.svg").isNull()
    assert get_icon("Khong_co.svg").isNull()


def test_settings_dialog_theme(theme, window):
    from vgeoint.app.dialogs.settings import SettingsDialog

    dlg = SettingsDialog(window)
    assert [dlg.themeCbx.itemData(i) for i in range(dlg.themeCbx.count())] == [theme.CLASSIC, theme.MODERN, theme.DARK]
    assert dlg.themeCbx.currentData() == theme.CLASSIC
    dlg.themeCbx.setCurrentIndex(1)
    dlg.okBtn.click()
    assert theme.current() == theme.MODERN and theme.saved_theme() == theme.MODERN

    dlg2 = SettingsDialog(window)
    assert dlg2.themeCbx.currentData() == theme.MODERN
    dlg2.defaultBtn.click()
    assert dlg2.themeCbx.currentData() == theme.CLASSIC


def test_dark_variant(theme, window, qgis_app):
    import vgeoint.app.main_window as mw
    from vgeoint.app.modern.icons import fluent

    light_icon = fluent("save").pixmap(24, 24).toImage()
    theme.apply(theme.DARK)
    assert theme.is_modern() and theme.is_dark() and window.modern_layout.modern
    t = theme.tokens()
    assert t["window"] != theme.tokens(theme.MODERN)["window"]
    assert qgis_app.palette().window().color().name().upper() == t["window"]
    assert qgis_app.styleSheet() == theme.modern_stylesheet()
    assert "/dark/chevron-down.svg" in qgis_app.styleSheet() and "${" not in qgis_app.styleSheet()
    assert t["surface"] in window.brightness_sdr.styleSheet() and "${" not in window.brightness_sdr.styleSheet()
    assert fluent("save").pixmap(24, 24).toImage() != light_icon  # icons redrawn in a light colour
    assert theme.log_colors()["error"] == t["danger"]

    theme.apply(theme.MODERN)  # dark -> light keeps the Modern layout
    assert window.modern_layout.modern and not theme.is_dark()
    assert theme.tokens()["surface"] in window.brightness_sdr.styleSheet()
    theme.apply(theme.CLASSIC)
    assert qgis_app.styleSheet() == "" and window.brightness_sdr.styleSheet() == mw._slider_style("#FBD362")
