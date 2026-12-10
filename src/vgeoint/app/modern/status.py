"""Ô trạng thái của chủ đề Hiện đại: thiết bị xử lý AI (GPU/CPU) và tác vụ đang chạy."""

import shutil

from qgis.PyQt.QtCore import QProcess
from qgis.PyQt.QtWidgets import QHBoxLayout, QLabel, QWidget

from vgeoint.ai.runner import task_monitor
from vgeoint.app.modern.icons import fluent


_gpu_cache: list = []  # [tên card hoặc None] sau lần dò đầu tiên trong phiên


class StatusExtras(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("StatusExtras")
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 8, 0)
        h.setSpacing(6)
        self.task_icon = QLabel(self)
        self.task_icon.setPixmap(fluent("flash").pixmap(14, 14))  # refresh_icons() khi đổi sáng/tối
        self.task_label = QLabel(self)
        self.task_label.setObjectName("StatusTask")
        h.addWidget(self.task_icon)
        h.addWidget(self.task_label)
        self.device_icon = QLabel(self)
        self.device_icon.setPixmap(fluent("gpu").pixmap(14, 14))
        self.device_label = QLabel("Xử lý AI: đang kiểm tra…", self)
        self.device_label.setObjectName("StatusDevice")
        h.addWidget(self.device_icon)
        h.addWidget(self.device_label)
        monitor = task_monitor()
        monitor.changed.connect(self._tasks_changed)
        self._tasks_changed(monitor.names())
        self._detecting = False  # dò GPU khi ô trạng thái hiện lần đầu (chỉ ở Hiện đại), không lúc dựng

    def refresh_icons(self):
        self.task_icon.setPixmap(fluent("flash").pixmap(14, 14))
        self.device_icon.setPixmap(fluent("gpu").pixmap(14, 14))

    def _tasks_changed(self, names: list):
        busy = bool(names)
        self.task_icon.setVisible(busy)
        self.task_label.setVisible(busy)
        if busy:
            self.task_label.setText(f"Đang chạy: {', '.join(names)}")

    def showEvent(self, event):
        super().showEvent(event)
        if _gpu_cache:
            self.set_device(_gpu_cache[0])
        elif not self._detecting:
            self._detect_gpu()

    def _detect_gpu(self):
        smi = shutil.which("nvidia-smi")
        if smi is None:
            _gpu_cache[:] = [None]
            self.set_device(None)
            return
        self._detecting = True
        self._proc = QProcess(self)
        self._proc.finished.connect(self._gpu_detected)
        self._proc.start(smi, ["--query-gpu=name", "--format=csv,noheader"])

    def _gpu_detected(self, code: int, _status):
        out = bytes(self._proc.readAllStandardOutput()).decode(errors="replace").strip().splitlines()
        _gpu_cache[:] = [out[0].strip() if code == 0 and out else None]
        self._detecting = False
        self.set_device(_gpu_cache[0])

    def set_device(self, gpu_name: str | None):
        if gpu_name:
            self.device_label.setText(f"Xử lý AI: GPU ({gpu_name.removeprefix('NVIDIA ').removeprefix('GeForce ')})")
            self.device_label.setToolTip(f"Các công cụ AI chạy trên {gpu_name}")
        else:
            self.device_label.setText("Xử lý AI: CPU")
            self.device_label.setToolTip("Không thấy card NVIDIA: các công cụ AI chạy trên CPU (chậm hơn)")
