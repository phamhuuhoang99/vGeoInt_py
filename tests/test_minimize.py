"""The minimize button of the dialogs (vgeoint.common.minimize)."""

import re
from pathlib import Path

import pytest
from qgis.PyQt.QtCore import QSize, Qt, QTimer
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import QDialog, QLineEdit, QPushButton, QToolButton, QVBoxLayout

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
    dlg.showMinimized()  # what the button of the title bar does
    qtbot.waitUntil(lambda: dlg.width() <= 240 and not dlg.isMinimized())


def _expand_button(dlg):
    return dlg.findChildren(QToolButton, "vgExpandButton")[-1]


def test_small_at_the_corner_of_the_map_then_back(dialog, window, qtbot):
    flags = dialog.windowFlags()
    assert flags & Qt.WindowType.WindowMinimizeButtonHint and flags & Qt.WindowType.WindowCloseButtonHint
    dialog.show()
    dialog.resize(500, 400)
    dialog.edit.setText("abc")
    before, run_at = dialog.geometry(), dialog.run.geometry()
    _minimize(dialog, qtbot)
    canvas = window.map_canvas
    corner = canvas.mapToGlobal(canvas.rect().bottomRight())
    assert dialog.isVisible() and dialog.height() < 100
    assert abs(dialog.frameGeometry().right() - corner.x()) < 30 and abs(dialog.frameGeometry().bottom() - corner.y()) < 30
    assert dialog.run.geometry() == run_at  # the content is not squeezed
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    assert dialog.isVisible()
    button = _expand_button(dialog)
    assert button.text() == "" and not button.icon().isNull() and button.toolTip()
    button.click()
    assert dialog.geometry() == before and dialog.edit.text() == "abc" and dialog.minimumSize() == QSize(420, 300)
    dialog.resize(700, 450)  # the layout works again
    QTest.qWait(20)
    assert dialog.edit.width() > 600


def test_dialog_run_by_exec_goes_on(dialog, qtbot):
    seen = []

    def steps():
        _minimize(dialog, qtbot)
        seen.append(dialog.isVisible())
        _expand_button(dialog).click()
        seen.append(dialog.width() >= 420)
        dialog.accept()

    QTimer.singleShot(50, steps)
    assert dialog.exec() == QDialog.DialogCode.Accepted and seen == [True, True]


def test_minimize_again_or_close_gives_the_size_back(dialog, qtbot):
    dialog.show()
    dialog.resize(500, 400)
    _minimize(dialog, qtbot)
    dialog.showMinimized()
    qtbot.waitUntil(lambda: dialog.size() == QSize(500, 400) and not dialog.isMinimized())
    _minimize(dialog, qtbot)
    dialog.close()
    assert dialog.size() == QSize(500, 400)
    dialog.show()  # e.g. the measuring dialog, used again
    assert dialog.size() == QSize(500, 400) and dialog.run.isVisible()


def test_enter_opens_the_dialog_again_and_runs_nothing(dialog, qtbot):
    dialog.run.setDefault(True)
    pressed = []
    dialog.run.clicked.connect(lambda *_: pressed.append(1))
    dialog.show()
    _minimize(dialog, qtbot)
    QTest.keyClick(_expand_button(dialog), Qt.Key.Key_Return)
    assert dialog.width() >= 420 and pressed == []


def test_two_small_dialogs_do_not_overlap(dialog, window, qtbot):
    from vgeoint.common.minimize import add_minimize_button

    other = add_minimize_button(QDialog(window))
    qtbot.addWidget(other)
    other.resize(400, 300)
    for dlg in (dialog, other):
        dlg.show()
        _minimize(dlg, qtbot)
    assert not dialog.frameGeometry().intersects(other.frameGeometry())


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
