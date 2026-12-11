"""Port of ImageSplitDialog.cpp (C++ class ImageSplit)."""

import logging
import os
import re

from osgeo import gdal
from qgis.core import QgsRasterFileWriter, QgsRasterLayer
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import QApplication, QDialog, QFileDialog, QListWidgetItem

from vgeoint.app.dialogs._feedback import notify_failure, notify_success
from vgeoint.app.dialogs.color_composite import fill_raster_layer_combo
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import get_icon, settings

Ui_ImageSplitDialog = load_ui_class("app", "ImageSplitDialog")
log = logging.getLogger(__name__)


INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def name_problem(name: str) -> str | None:
    """Why `name` cannot be a Windows file name (None when it can). A ':' would even write an NTFS
    alternate data stream into another file instead of a new file."""
    if not name.strip():
        return "tên trống"
    bad = sorted(set(INVALID_NAME_CHARS.findall(name)))
    if bad:
        return "có ký tự không hợp lệ " + " ".join(repr(c) for c in bad)
    if name != name.rstrip(" ."):
        return "kết thúc bằng dấu chấm hoặc khoảng trắng"
    if name.split(".")[0].upper() in RESERVED_NAMES:
        return "trùng tên dành riêng của Windows"
    return None


def default_band_names(layer: QgsRasterLayer) -> list[str]:
    """<layer>-<band description> (B02, SCL...) when the image names its bands, else <layer>-band<i>."""
    provider = layer.dataProvider()
    names = []
    for i in range(1, layer.bandCount() + 1):
        desc = (provider.bandDescription(i) or "").strip()
        desc = INVALID_NAME_CHARS.sub("_", desc).rstrip(" .")
        names.append(f"{layer.name()}-{desc}" if desc else f"{layer.name()}-band{i}")
    if len({n.lower() for n in names}) != len(names):  # the descriptions repeat: number them
        names = [f"{layer.name()}-band{i}" for i in range(1, len(names) + 1)]
    return names


def green(text: str) -> str:
    return f"<font color='green'>{text}</font>"


def red(text: str) -> str:
    return f"<font color='red'>{text}</font>"


class ImageSplitDialog(QDialog, Ui_ImageSplitDialog):
    complete = pyqtSignal()

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent)
        self.setupUi(self)
        self.setModal(True)
        self.setWindowIcon(self.get_icon())
        self.setWindowTitle(self.vn_name())
        self.map_canvas = map_canvas
        self.layer_tree_view = layer_tree_view
        self.raster_layers: list[QgsRasterLayer] = []
        self.output_files: list[str] = []
        self._error = ""

        self.progressBar.hide()

        self.rasterLayerCbx.currentIndexChanged.connect(self.raster_layer_changed)
        self.okBtn.clicked.connect(self._ok)
        self.cancelBtn.clicked.connect(self.close)
        self.selectFolderBtn.clicked.connect(self._select_folder)
        self.editBandNameBtn.clicked.connect(self._edit_band_name)
        self.defaultBandNameBtn.clicked.connect(self._default_band_names)
        self.populate()

    # BPluginInterface
    def name(self) -> str:
        return "T_ImageSplit"

    def vn_name(self) -> str:
        return "Tách kênh ảnh"

    def get_icon(self):
        return get_icon("SplitImage.svg")

    def auto_add_output_files(self) -> bool:
        return self.autoAddOutputChbx.isChecked()

    def populate(self):
        """BPluginInterface::show() of the C++ dialog: list the canvas raster layers."""
        self.raster_layers = fill_raster_layer_combo(self.rasterLayerCbx, self.map_canvas, self.layer_tree_view)

    def _ok(self, *_):
        # The C++ closed the dialog whatever happened, hiding the result; keep it open on failure.
        if self.apply():
            self.close()

    def _select_folder(self, *_):
        s = settings()
        directory = s.value("SaveImage/Dir", QApplication.applicationDirPath())
        folder = QFileDialog.getExistingDirectory(self, "Folder chứa ảnh kết quả", directory)
        if folder:
            self.outputFolderLedr.setText(folder)
            if folder != directory:
                s.setValue("SaveImage/Dir", folder)

    def _edit_band_name(self, *_):
        item = self.bandLswg.currentItem()
        if item:
            self.bandLswg.editItem(item)

    def _default_band_names(self, *_):
        layer = self.rasterLayerCbx.currentData()
        if not (layer and layer.isValid()):
            return
        for i, name in enumerate(default_band_names(layer)[: self.bandLswg.count()]):
            self.bandLswg.item(i).setText(name)

    def raster_layer_changed(self, idx: int):
        if idx < 0 or idx >= self.rasterLayerCbx.count():
            return
        raster_layer = self.rasterLayerCbx.itemData(idx)
        if not (raster_layer and raster_layer.isValid()):
            return
        band_count = raster_layer.bandCount()
        pixel_type = raster_layer.dataProvider().dataTypeSize(1)
        self.bandCountLedr.setText(str(band_count))
        self.pixelTypeLedr.setText(f"{pixel_type * 8} bit")
        self.bandLswg.clear()
        for name in default_band_names(raster_layer):
            item = QListWidgetItem(get_icon("Band.svg"), name, self.bandLswg)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)

    def _fail(self, text: str) -> bool:
        self.noticeLbl.setText(red(text))
        notify_failure(self.vn_name(), text)
        QApplication.beep()
        return False

    def apply(self) -> bool:
        raster_layer = self.rasterLayerCbx.currentData()
        if not (raster_layer and raster_layer.isValid()):
            return self._fail("Chưa chọn raster layer")
        if raster_layer.bandCount() < 2:
            return self._fail(f"Ảnh {raster_layer.name()} chỉ có 1 kênh: cần ít nhất 2 kênh để tách")
        folder = self.outputFolderLedr.text().strip()
        if not folder:
            # The C++ then wrote "/<band>.tif" at the drive root.
            return self._fail("Chưa chọn thư mục lưu kết quả")
        names = [self.bandLswg.item(i).text().strip() for i in range(self.bandLswg.count())]
        for name in names:
            problem = name_problem(name)
            if problem:
                return self._fail(f"Tên kênh \"{name}\" {problem}")
        seen = set()
        for name in names:
            if name.lower() in seen:  # Windows file names ignore case
                return self._fail(f"Hai kênh cùng tên \"{name}\": kênh sau sẽ ghi đè kênh trước")
            seen.add(name.lower())
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            return self._fail(f"Không tạo được thư mục {folder}: {e.strerror or e}")
        file_names = [f"{folder}/{name}.tif" for name in names]
        if not self.split_image(raster_layer, file_names):
            return self._fail(self._error or "Không thể tách kênh ảnh")
        self.noticeLbl.setText(green("Tách kênh ảnh đã hoàn thành"))
        self.output_files = file_names
        notify_success(self.vn_name(), f"Đã tách {len(file_names)} kênh ảnh vào thư mục", folder)
        self.complete.emit()
        QApplication.beep()
        return True

    def split_image(self, raster_layer: QgsRasterLayer, file_names: list[str]) -> bool:
        if not raster_layer or not raster_layer.isValid():
            log.critical("Raster layer isn't valid")
            return False

        self._error = ""
        self.progressBar.show()
        self.progressBar.setValue(0)

        provider = raster_layer.dataProvider()
        band_count = provider.bandCount()
        if band_count < 2:
            log.critical("BandCount < 2")
            self.progressBar.hide()
            return False
        if band_count != len(file_names):
            log.critical("BandCount != number of output files")
            self.progressBar.hide()
            return False

        extent = raster_layer.extent()
        width = raster_layer.width()
        height = raster_layer.height()
        crs = raster_layer.crs()
        for i in range(band_count):
            writer = QgsRasterFileWriter(file_names[i])
            out_provider = writer.createOneBandRaster(provider.dataType(i + 1), width, height, extent, crs)
            if out_provider is None:
                # C++ không kiểm tra nullptr (crash); ở đây báo lỗi
                log.critical("Cannot create %s", file_names[i])
                self.progressBar.hide()
                return False
            block = provider.block(i + 1, extent, width, height)
            written = out_provider.writeBlock(block, 1)
            if provider.sourceHasNoDataValue(i + 1):
                out_provider.setNoDataValue(1, provider.sourceNoDataValue(i + 1))
            del block
            del out_provider  # đóng file (delete outputDataProv)
            # GDAL may hand back a provider although the file could not be created: check the file itself.
            ds = gdal.OpenEx(file_names[i], gdal.OF_RASTER | gdal.OF_UPDATE) if written else None
            if ds is None:
                log.critical("Cannot write %s", file_names[i])
                self._error = f"Không ghi được {file_names[i]}"
                self.progressBar.hide()
                return False
            description = (provider.bandDescription(i + 1) or "").strip()
            if description:
                ds.GetRasterBand(1).SetDescription(description)
            ds = None
            self.progressBar.setValue((i + 1) * 100 // band_count)
        self.progressBar.hide()
        return True
