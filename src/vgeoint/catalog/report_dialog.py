"""Port of ReportDialog.cpp — the files of a scan one by one. Opened from the library page, closing it stops nothing."""

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QDialog

from vgeoint.common.ui import load_ui_class

Ui_ReportDialog = load_ui_class("catalog", "ReportDialog")


class ReportDialog(QDialog, Ui_ReportDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.total_count = 0
        self.geo_data_count = 0
        self.closeBtn.clicked.connect(self.close)

    def clear(self, *_):
        self.textEdit.clear()
        self.total_count = 0
        self.geo_data_count = 0
        self.geoDataCountLbl.setText("0")
        self.totalCountLbl.setText("0")

    def report(self, file_name: str, is_geo_data: bool):
        self.total_count += 1
        if is_geo_data:
            self.geo_data_count += 1
            self.textEdit.append("<font color='green'>[GeoData] </font>" + file_name)
        else:
            # The C++ also appended the bare file name first, printing every non-geo file twice.
            self.textEdit.append("<font color='red'>[Non-Geo] </font>" + file_name)
        self.geoDataCountLbl.setText(str(self.geo_data_count))
        self.totalCountLbl.setText(str(self.total_count))

    def finished(self, message: str):
        self.textEdit.append("\n---------- Quét xong! ----------")
        self.textEdit.append(message.strip())
        self.textEdit.append("----------------------------------\n")
