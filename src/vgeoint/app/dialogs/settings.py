"""Port of SettingsDialog.cpp."""

from qgis.core import Qgis, QgsCoordinateReferenceSystem, QgsProject
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QColorDialog, QDialog

from vgeoint.common import theme
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import settings

Ui_SettingsDialog = load_ui_class("app", "SettingsDialog")

CRS_ITEMS = (
    ("GEO: WGS 84", 4326),
    ("PROJ: WGS 84 / UTM zone 48N", 32648),
    ("PROJ: WGS 84 / UTM zone 49N", 32649),
    ("GEO: VN2000", 4756),
    ("PROJ: VN2000 / UTM zone 48N", 3405),
    ("PROJ: VN2000 / UTM zone 49N", 3406),
)


def _main_window():
    from vgeoint.app.main_window import MainWindow

    return MainWindow.instance()


class SettingsDialog(QDialog, Ui_SettingsDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)
        for text, epsg in CRS_ITEMS:
            self.crsCbx.addItem(text, epsg)

        s = settings()
        epsg_id = int(s.value("MapCanvas/EPSG", 4326))
        self.crsCbx.setCurrentIndex(self.crsCbx.findData(epsg_id))
        for key, text in theme.THEMES.items():
            self.themeCbx.addItem(text, key)
        self.themeCbx.setCurrentIndex(self.themeCbx.findData(theme.current()))
        self.set_color(
            QColor(int(s.value("MapCanvas/Red", 255)), int(s.value("MapCanvas/Green", 255)), int(s.value("MapCanvas/Blue", 255)))
        )

        self.defaultBtn.clicked.connect(self._default)
        self.colorPickerBtn.clicked.connect(self._pick_color)
        self.okBtn.clicked.connect(self._ok)
        self.cancelBtn.clicked.connect(self.close)

    def set_color(self, color: QColor):
        # C++ đọc lại màu từ palette của colorLbl; ở đây giữ trong self.color
        self.color = QColor(color)
        self.colorLbl.setStyleSheet(f"background-color: rgb({color.red()}, {color.green()}, {color.blue()})")

    def _default(self, *_):
        self.crsCbx.setCurrentIndex(0)
        self.themeCbx.setCurrentIndex(self.themeCbx.findData(theme.CLASSIC))
        self.set_color(QColor(255, 255, 255))

    def _pick_color(self, *_):
        init_color = _main_window().map_canvas.canvasColor()
        color = QColorDialog.getColor(init_color, self, "Chọn màu nền")
        if color.isValid():
            self.set_color(color)

    def _ok(self, *_):
        epsg_id = int(self.crsCbx.currentData())
        QgsProject.instance().setCrs(QgsCoordinateReferenceSystem.fromEpsgId(epsg_id))
        _main_window().map_canvas.setCanvasColor(self.color)

        s = settings()
        s.setValue("MapCanvas/EPSG", epsg_id)
        s.setValue("MapCanvas/Red", self.color.red())
        s.setValue("MapCanvas/Green", self.color.green())
        s.setValue("MapCanvas/Blue", self.color.blue())

        name = self.themeCbx.currentData()
        if name != theme.current():
            theme.save_theme(name)
            theme.apply(name)
            window = _main_window()
            if window is not None:
                window._push(
                    "Giao diện",
                    f"Đã chuyển sang giao diện {theme.THEMES[name]}. Khởi động lại phần mềm để giao diện "
                    "hiển thị đầy đủ và chính xác.",
                    Qgis.MessageLevel.Info,
                )
        self.close()
