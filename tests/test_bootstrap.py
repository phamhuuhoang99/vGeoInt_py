"""Start-up helpers shared by the three apps (vgeoint.common.bootstrap)."""

import signal
import sys


def test_ctrl_c_closes_the_windows(qgis_app, qtbot):
    """Ctrl+C in the console closes the app instead of a KeyboardInterrupt logged as an error."""
    from qgis.PyQt.QtWidgets import QWidget

    from vgeoint.common.bootstrap import install_ctrl_c_handler

    previous = signal.getsignal(signal.SIGINT)
    try:
        install_ctrl_c_handler()
        window = QWidget()
        window.show()
        qtbot.addWidget(window)
        signal.raise_signal(signal.SIGINT)
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=3000)
    finally:
        signal.signal(signal.SIGINT, previous)  # keep Ctrl+C working for pytest
        qgis_app._ctrl_c_timer.stop()


def test_keyboard_interrupt_in_a_slot_is_not_an_error(qgis_app, qtbot, monkeypatch):
    from qgis.PyQt.QtWidgets import QMessageBox, QWidget

    from vgeoint.common import bootstrap

    boxes = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a: boxes.append(a))
    previous = sys.excepthook
    try:
        bootstrap.install_exception_hook("vGeoInt_test")
        window = QWidget()
        window.show()
        qtbot.addWidget(window)
        try:
            raise KeyboardInterrupt
        except KeyboardInterrupt:
            sys.excepthook(*sys.exc_info())
        assert not window.isVisible() and boxes == []
    finally:
        sys.excepthook = previous


def test_catalog_has_its_own_icon(qgis_app, qtbot, monkeypatch, tmp_path):
    from vgeoint.catalog import context
    from vgeoint.catalog.main_window import MainWindow
    from vgeoint.common.defines import CATALOG_APP_ID
    from vgeoint.common.paths import RESOURCES_DIR

    monkeypatch.setenv("VGEOINT_DB_PATH", str(tmp_path / "kho.sqlite"))
    context.reset()
    window = MainWindow()
    try:
        assert window.windowIcon().availableSizes()
    finally:
        window.libraryWidget.shutdown()
        window.mainWidget.shutdown()
        window.deleteLater()
        context.reset()
    script = (RESOURCES_DIR.parent / "packaging" / "vgeoint.iss").read_text(encoding="utf-8-sig")
    shortcuts = [line for line in script.splitlines() if line.startswith("Name:") and " vgeoint.catalog" in line]
    assert [line.split('"')[1] for line in shortcuts] == [r"{group}\vGeoCatalog", r"{autodesktop}\vGeoCatalog"]
    for line in shortcuts:
        assert "vGeoCatalog.ico" in line and f'AppUserModelID: "{CATALOG_APP_ID}"' in line
