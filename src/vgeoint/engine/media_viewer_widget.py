"""The large image of the object that is selected (MediaViewerWidget.cpp in the C++ app)."""

from pathlib import Path

from qgis.PyQt.QtCore import QUrl, pyqtSignal
from qgis.PyQt.QtGui import QDesktopServices, QImage
from qgis.PyQt.QtWidgets import QMessageBox, QWidget

from vgeoint.common.ui import load_ui_class

Ui_MediaViewerWidget = load_ui_class("engine", "MediaViewerWidget")


class MediaViewerWidget(QWidget, Ui_MediaViewerWidget):
    step = pyqtSignal(int)  # to the image before (-1) or after (1)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)
        self.previousBtn.clicked.connect(lambda *_: self.step.emit(-1))
        self.nextBtn.clicked.connect(lambda *_: self.step.emit(1))
        self.zoomInBtn.clicked.connect(lambda *_: self.imageViewer.zoom(1.25))
        self.zoomOutBtn.clicked.connect(lambda *_: self.imageViewer.zoom(0.8))
        self.fitBtn.clicked.connect(self.imageViewer.fit)
        self.show_message("Chọn một đối tượng trong danh sách để xem.")

    def show_message(self, text: str):
        self.messageLbl.setText(text)
        self.stackedWidget.setCurrentWidget(self.messagePage)
        self.set_position(0, 0)

    def set_position(self, index: int, count: int):
        """The image `index` (from 0) of `count`."""
        self.imageBar.setVisible(count > 0)
        self.positionLbl.setText(f"{index + 1} / {count}")
        self.previousBtn.setEnabled(index > 0)
        self.nextBtn.setEnabled(index < count - 1)

    def view_image(self, file_name: str):
        img = QImage()
        loaded = img.load(file_name)
        if loaded:
            self.stackedWidget.setCurrentWidget(self.imageViewer)
            self.imageViewer.set_image(img)
        else:
            # Not in a message box: the disk of the images may not be plugged in, and every object would bring one up
            reason = "Ảnh bị lỗi, không đọc được" if Path(file_name).exists() else "Không tìm thấy tệp ảnh"
            self.messageLbl.setText(f"{reason}:\n{file_name}\n\nNếu ảnh nằm ở ổ đĩa khác, hãy cắm ổ đĩa đó"
                                    " hoặc chọn lại ổ đĩa trong mục Cài đặt.")
            self.stackedWidget.setCurrentWidget(self.messagePage)
        for button in (self.zoomInBtn, self.zoomOutBtn, self.fitBtn):
            button.setEnabled(loaded)

    def _open(self, file_name: str):
        if not Path(file_name).exists():
            QMessageBox.warning(self, "Mở tệp", f"Không tìm thấy tệp:\n{file_name}\n\nNếu tệp nằm ở ổ đĩa khác, hãy cắm"
                                                " ổ đĩa đó hoặc chọn lại ổ đĩa trong mục Cài đặt.")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(file_name))

    def view_video(self, file_name: str):
        self._open(file_name)

    def view_document(self, file_name: str):
        self._open(file_name)
