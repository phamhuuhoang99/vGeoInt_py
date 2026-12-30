"""A new library in one window: its name, its folders and the kinds of images. Not in the C++ app, where these were three
lists, each with its own save button."""

from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QDialog, QFileDialog, QListWidgetItem

from vgeoint.catalog import formats
from vgeoint.common.ui import load_ui_class

Ui_AddLibraryDialog = load_ui_class("catalog", "AddLibraryDialog")


def choose_folder(parent) -> str:
    return QFileDialog.getExistingDirectory(
        parent, "Chọn thư mục chứa ảnh", "",
        QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontResolveSymlinks)


class AddLibraryDialog(QDialog, Ui_AddLibraryDialog):
    def __init__(self, names: list[str], parent=None):
        """`names`: of the libraries that are there."""
        super().__init__(parent)
        self.setupUi(self)
        self.names = {n.casefold() for n in names}
        number = 1
        while f"thư viện {number}" in self.names:
            number += 1
        self.nameLedr.setText(f"Thư viện {number}")
        self.nameLedr.selectAll()
        self.kinds = {"satellite": self.satelliteChk, "photo": self.photoChk, "vector": self.vectorChk}
        self.satelliteChk.setChecked(True)
        self.addDirBtn.clicked.connect(self.add_folder)
        self.removeDirBtn.clicked.connect(self.remove_folder)
        self.createBtn.clicked.connect(self.create_library)
        self.cancelBtn.clicked.connect(self.reject)

    def name(self) -> str:
        return self.nameLedr.text().strip()

    def folders(self) -> list[str]:
        return [self.dirLwg.item(i).text() for i in range(self.dirLwg.count())]

    def filters(self) -> list[str]:
        return [f for kind, box in self.kinds.items() if box.isChecked() for f in formats.of_kind(kind)]

    def add_folder(self, *_):
        folder = choose_folder(self)
        if folder and folder not in self.folders():
            self.dirLwg.addItem(QListWidgetItem(QIcon(":/myicon/Folder.svg"), folder))
            self.dirLwg.setCurrentRow(self.dirLwg.count() - 1)
            self.messageLbl.clear()

    def remove_folder(self, *_):
        self.dirLwg.takeItem(self.dirLwg.currentRow())

    def problem(self) -> str:
        if not self.name():
            return "Chưa đặt tên thư viện."
        if self.name().casefold() in self.names:
            return f"Đã có thư viện “{self.name()}”, hãy đặt tên khác."
        if not self.folders():
            return "Chưa chọn thư mục chứa ảnh."
        if not self.filters():
            return "Chưa chọn loại ảnh nào."
        return ""

    def create_library(self, *_):
        problem = self.problem()
        if problem:
            self.messageLbl.setText(f"<font color='#c00000'>{problem}</font>")
        else:
            self.accept()
