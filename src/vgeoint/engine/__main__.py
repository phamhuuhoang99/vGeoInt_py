"""vGeoEngine entry point (port of vGeoEngine/main.cpp)."""

import sys

from qgis.core import QgsApplication

from vgeoint.common.bootstrap import (
    create_app,
    install_ctrl_c_handler,
    install_exception_hook,
    install_file_log,
    set_taskbar_identity,
)
from vgeoint.common.defines import ENGINE_APP_ID, ENGINE_NAME


def main() -> int:
    set_taskbar_identity(ENGINE_APP_ID)
    app = create_app(ENGINE_NAME)
    install_file_log(ENGINE_NAME)
    install_exception_hook(ENGINE_NAME)
    install_ctrl_c_handler()

    from vgeoint.engine.main_window import MainWindow

    window = MainWindow()
    window.show()
    result = app.exec()
    QgsApplication.exitQgis()
    return result


if __name__ == "__main__":
    sys.exit(main())
