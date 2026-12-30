"""Open an image in vGeoInt: in the one that is running, else in a new one."""

import subprocess

from qgis.PyQt.QtCore import QObject, QTimer, pyqtSignal

from vgeoint.common.open_files import launch, send_files


class AppOpener(QObject):
    said = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process: subprocess.Popen | None = None
        self.waiting: list[str] = []  # chosen while vGeoInt is starting
        self.timer = QTimer(self)
        self.timer.setInterval(700)
        self.timer.timeout.connect(self._send_waiting)

    def open(self, path: str):
        if send_files([path]):
            self.said.emit("Đã mở ảnh trong vGeoInt.")
        elif self.process is not None and self.process.poll() is None:
            self.waiting.append(path)
            self.timer.start()
            self.said.emit("vGeoInt đang khởi động, ảnh sẽ mở ngay khi xong.")
        else:
            try:
                self.process = launch("vgeoint.app", path)
                self.said.emit("Đang khởi động vGeoInt để mở ảnh...")
            except OSError as e:
                self.said.emit(f"Không khởi động được vGeoInt: {e}")

    def _send_waiting(self, *_):
        if send_files(self.waiting):
            self.said.emit("Đã mở ảnh trong vGeoInt.")
        elif self.process.poll() is None:
            return
        else:
            self.said.emit("vGeoInt đã đóng trước khi mở được ảnh.")
        self.waiting.clear()
        self.timer.stop()
