"""The minimize button of the dialogs (vgeoint.common.minimize)."""

import re
from pathlib import Path

import pytest
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import QDialog, QLineEdit, QPushButton, QVBoxLayout

from vgeoint.common.minimize import SIZE

SRC = Path(__file__).parents[1] / "src" / "vgeoint"


@pytest.fixture
def dialog(window, qtbot):
    from vgeoint.common.minimize import add_minimize_button

    window.show()
    dlg = QDialog(window)
    box = QVBoxLayout(dlg)
    dlg.edit, dlg.run = QLineEdit(dlg), QPushButton("Chạy", dlg)
    box.addWidget(dlg.edit)
    box.addWidget(dlg.run)
    dlg.setMinimumSize(420, 300)
    qtbot.addWidget(dlg)
    assert add_minimize_button(dlg) is dlg
    return dlg


def _minimize(dlg, qtbot):
    from vgeoint.common.minimize import _Bar

    dlg.showMinimized()  # what the button of the title bar does
    qtbot.waitUntil(lambda: any(b.isVisible() for b in dlg.findChildren(_Bar)))
    qtbot.wait(100)  # Windows may answer with another place
    bar = next(b for b in dlg.findChildren(_Bar) if b.isVisible())
    assert bar.size() == SIZE and dlg.isVisible() and not dlg.isMinimized()
    assert not dlg.screen().virtualGeometry().intersects(dlg.frameGeometry())
    return bar


def test_bar_at_the_corner_of_the_map_then_back(dialog, window, qtbot):
    flags = dialog.windowFlags()
    assert flags & Qt.WindowType.WindowMinimizeButtonHint and flags & Qt.WindowType.WindowCloseButtonHint
    dialog.setWindowTitle("Xuất bản đồ")
    dialog.show()
    dialog.resize(500, 400)
    qtbot.wait(50)
    dialog.edit.setText("abc")
    before = dialog.geometry()
    for _ in range(2):
        bar = _minimize(dialog, qtbot)
        canvas = window.map_canvas
        corner = canvas.mapToGlobal(canvas.rect().bottomRight())
        assert abs(bar.geometry().right() - corner.x()) < 30 and abs(bar.geometry().bottom() - corner.y()) < 30
        assert bar.title.text() == "Xuất bản đồ"
        assert bar.expand_btn.text() == "" and not bar.expand_btn.icon().isNull() and bar.expand_btn.toolTip()
        bar.expand_btn.click()
        assert not bar.isVisible()
        qtbot.wait(100)
        assert dialog.geometry() == before and dialog.edit.text() == "abc"


def test_dialog_run_by_exec_goes_on(dialog, qtbot):
    seen = []

    def steps():
        bar = _minimize(dialog, qtbot)
        QTest.mouseClick(bar.expand_btn, Qt.MouseButton.LeftButton)  # not blocked by the modal dialog
        seen.append(dialog.screen().virtualGeometry().intersects(dialog.frameGeometry()))
        dialog.accept()

    QTimer.singleShot(50, steps)
    assert dialog.exec() == QDialog.DialogCode.Accepted and seen == [True]


def test_close_from_the_bar_then_show_again(dialog, qtbot):
    dialog.show()
    qtbot.wait(50)
    before = dialog.geometry()
    bar = _minimize(dialog, qtbot)
    bar.close_btn.click()
    assert not dialog.isVisible() and not bar.isVisible()
    dialog.show()  # e.g. the measuring dialog, used again
    qtbot.wait(50)
    assert dialog.geometry() == before


def test_maximized_dialog_comes_back_maximized(dialog, qtbot):
    dialog.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
    dialog.showMaximized()
    qtbot.wait(100)
    bar = _minimize(dialog, qtbot)
    bar.expand_btn.click()
    qtbot.wait(100)
    assert dialog.isMaximized()


def test_keys_on_the_bar(dialog, qtbot):
    dialog.run.setDefault(True)
    pressed = []
    dialog.run.clicked.connect(lambda *_: pressed.append(1))
    dialog.show()
    bar = _minimize(dialog, qtbot)
    QTest.keyClick(bar.expand_btn, Qt.Key.Key_Escape)
    assert dialog.isVisible() and bar.isVisible()
    QTest.keyClick(bar.expand_btn, Qt.Key.Key_Return)
    assert not bar.isVisible() and dialog.isVisible() and pressed == []


def test_two_bars_do_not_overlap(dialog, window, qtbot):
    from vgeoint.common.minimize import add_minimize_button

    other = add_minimize_button(QDialog(window))
    qtbot.addWidget(other)
    bars = []
    for dlg in (dialog, other):
        dlg.show()
        bars.append(_minimize(dlg, qtbot))
    assert not bars[0].geometry().intersects(bars[1].geometry())


def test_every_dialog_gets_the_button():
    """Our dialogs are created through add_minimize_button, but the ones that do it apart."""
    apart = {"ui.py", "main_controller.py"}
    missing = []
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"^(?!class ).*?(?<![\w.])((?!Q)[A-Z]\w*Dialog|QDialog)\((?!\)).*$", text, re.M):
            name = m.group(1)
            line = m.group(0)
            if "add_minimize_button(" in line or path.name in apart or line.lstrip().startswith(("class ", "#")):
                continue
            if f"add_minimize_button({line.split('=')[0].strip()})" in text:
                continue
            missing.append(f"{path.name}: {name}")
    assert missing == []
