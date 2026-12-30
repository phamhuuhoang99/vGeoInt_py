import sys

from qgis.core import QgsApplication
from qgis.PyQt.QtCore import QTimer
from qgis.PyQt.QtGui import QPixmap
from qgis.PyQt.QtWidgets import QSplashScreen

from vgeoint.common import theme
from vgeoint.common.bootstrap import (
    create_app,
    install_ctrl_c_handler,
    install_exception_hook,
    install_file_log,
)
from vgeoint.common.defines import SOFT_NAME
from vgeoint.common.open_files import OpenFilesServer


def main() -> int:
    files = sys.argv[1:]
    app = create_app(SOFT_NAME)
    install_file_log(SOFT_NAME)
    install_exception_hook(SOFT_NAME)
    install_ctrl_c_handler()
    theme.apply(theme.saved_theme(), app)

    splash = QSplashScreen(QPixmap(":/myicon/vietnam.jpg"))
    splash.show()
    QgsApplication.processEvents()

    from vgeoint.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    splash.finish(window)
    server = OpenFilesServer(window)
    server.received.connect(window.open_from_outside)
    server.listen()
    if files:
        QTimer.singleShot(0, lambda: window.open_from_outside(files))

    result = app.exec()
    QgsApplication.exitQgis()
    return result
