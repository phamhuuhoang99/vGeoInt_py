"""Port of ImageFilterDialog.cpp."""

import logging

import cv2
import numpy as np
from osgeo import gdal, gdal_array
from qgis.core import Qgis, QgsCoordinateReferenceSystem, QgsRasterLayer, QgsRectangle
from qgis.PyQt.QtCore import QCoreApplication, QFileInfo, pyqtSignal
from qgis.PyQt.QtGui import QImage, QPixmap
from qgis.PyQt.QtWidgets import QDialog, QFileDialog, QMessageBox

from vgeoint.app.dialogs._feedback import notify_failure, notify_success
from vgeoint.app.dialogs.image_concatenating import NUMPY_TYPES, tif_path
from vgeoint.app.filter_widgets import LaplacianWidget, PrewittWidget
from vgeoint.app.plugins import RASTER
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import get_icon, settings

log = logging.getLogger(__name__)

Ui_ImageFilterDialog = load_ui_class("app", "ImageFilterDialog")

T_IMAGE_FILTER = "T_ImageFilterPlugin"

LOC_TB = "LOC_TB"
LOC_TV = "LOC_TV"
LOC_GAUSS = "LOC_GAUSS"
LOC_SOBEL = "LOC_SOBEL"
LOC_SCHARR = "LOC_SCHARR"
LOC_CANNY = "LOC_CANNY"
LOC_PREWITT = "LOC_PREWITT"  # not in the C++ app
LOC_LAPLACIAN = "LOC_LAPLACIAN"  # not in the C++ app

# Prewitt kernels (3x3): x = horizontal gradient (vertical edges), y = vertical gradient
PREWITT_X = np.array([[-1, 0, 1], [-1, 0, 1], [-1, 0, 1]], np.float32)
PREWITT_Y = PREWITT_X.T.copy()


def prewitt(src: np.ndarray, axis: str) -> np.ndarray:
    """|Prewitt gradient| as uint8; axis "x", "y" or "both" (magnitude sqrt(gx² + gy²))."""
    gx = cv2.filter2D(src, cv2.CV_32F, PREWITT_X) if axis in ("x", "both") else None
    gy = cv2.filter2D(src, cv2.CV_32F, PREWITT_Y) if axis in ("y", "both") else None
    grad = cv2.magnitude(gx, gy) if axis == "both" else (gx if gx is not None else gy)
    return cv2.convertScaleAbs(grad)


# ----------------------------------------------------------------- raster helpers (shared with color_space_convertion)
def canvas_raster_layers(map_canvas) -> list[QgsRasterLayer]:
    return [lyr for lyr in map_canvas.layers() if lyr.type() == Qgis.LayerType.Raster]


def populate_raster_combo(combo, raster_layers, layer_tree_view):
    """Fill the combo with raster layers and select the layer selected in the layer tree (C++ populateRasterLayers)."""
    combo.clear()
    for layer in raster_layers:
        combo.addItem(get_icon("Raster.svg"), layer.name(), layer)

    selected = layer_tree_view.selectedLayers() if layer_tree_view is not None else []
    if selected and selected[0].type() == Qgis.LayerType.Raster:
        ids = [lyr.id() for lyr in raster_layers]
        combo.setCurrentIndex(ids.index(selected[0].id()) if selected[0].id() in ids else -1)
    else:
        combo.setCurrentIndex(0)


def read_band_u8(layer: QgsRasterLayer, band: int) -> np.ndarray | None:
    """Read a whole band through the data provider as uint8 (C++: cv::Mat CV_8U on block->bits()).

    Return None when the band is not 1 byte per pixel.
    """
    width, height = layer.width(), layer.height()
    block = layer.dataProvider().block(band, layer.extent(), width, height)
    if block is None or block.dataTypeSize() != 1:
        return None
    return np.frombuffer(bytes(block.data()), dtype=np.uint8, count=width * height).reshape(height, width).copy()


def write_geotiff_u8(path: str, bands: list[np.ndarray], extent: QgsRectangle, crs: QgsCoordinateReferenceSystem):
    """Write Byte bands like QgsRasterFileWriter(path) (GTiff driver, whatever the file extension)."""
    height, width = bands[0].shape
    ds = gdal.GetDriverByName("GTiff").Create(path, width, height, len(bands), gdal.GDT_Byte)
    if ds is None:
        return False
    ds.SetGeoTransform(
        (extent.xMinimum(), extent.width() / width, 0.0, extent.yMaximum(), 0.0, -extent.height() / height)
    )
    if crs.isValid():
        ds.SetProjection(crs.toWkt(Qgis.CrsWktVariant.PreferredGdal))
    for i, data in enumerate(bands, start=1):
        ds.GetRasterBand(i).WriteArray(data)
    ds.FlushCache()
    ds = None
    return True


def gray_pixmap(img: np.ndarray | None) -> QPixmap:
    if img is None or img.size == 0:
        return QPixmap()
    img = np.ascontiguousarray(img, dtype=np.uint8)
    h, w = img.shape
    qimage = QImage(img.data, w, h, int(img.strides[0]), QImage.Format.Format_Grayscale8)
    return QPixmap.fromImage(qimage.copy())


def read_band(layer: QgsRasterLayer, band: int) -> tuple[np.ndarray, np.ndarray | None] | None:
    """A whole band in its own data type (Byte, UInt16, Float32...) and its no-data mask (None without
    no-data); None when the type is not a plain numeric one."""
    width, height = layer.width(), layer.height()
    provider = layer.dataProvider()
    block = provider.block(band, layer.extent(), width, height)
    dtype = NUMPY_TYPES.get(block.dataType()) if block is not None else None
    if dtype is None:
        return None
    data = np.frombuffer(bytes(block.data()), dtype=dtype, count=width * height).reshape(height, width).copy()
    mask = None
    if provider.sourceHasNoDataValue(band) and provider.useSourceNoDataValue(band):
        mask = data == provider.sourceNoDataValue(band)
    if np.issubdtype(data.dtype, np.floating):
        mask = np.isnan(data) if mask is None else mask | np.isnan(data)
    return data, (mask if mask is not None and mask.any() else None)


def stretch_u8(data: np.ndarray, mask: np.ndarray | None = None) -> np.ndarray:
    """2-98 % linear stretch to 0..255 (display, and Canny on 16-bit / float images)."""
    if data.dtype == np.uint8:
        return data
    valid = data[~mask] if mask is not None else data.ravel()
    valid = valid[np.isfinite(valid)] if np.issubdtype(data.dtype, np.floating) else valid
    if valid.size == 0:
        return np.zeros(data.shape, np.uint8)
    lo, hi = np.percentile(valid, (2, 98))
    scaled = (data.astype(np.float64) - lo) * (255.0 / (hi - lo if hi > lo else 1.0))
    return np.nan_to_num(np.clip(scaled, 0, 255)).astype(np.uint8)


def median_filter(img: np.ndarray, k: int) -> np.ndarray:
    """k x k median of a float image (cv2.medianBlur only takes 3 or 5 beyond 8 bit), in row blocks."""
    if k in (3, 5) and img.dtype == np.float32:
        return cv2.medianBlur(img, k)
    r = k // 2
    padded = np.pad(img, r, mode="reflect")
    out = np.empty_like(img)
    rows = max(1, 4_000_000 // max(1, img.shape[1] * k * k))
    for y in range(0, img.shape[0], rows):
        part = padded[y:y + rows + 2 * r]
        windows = np.lib.stride_tricks.sliding_window_view(part, (k, k))
        out[y:y + rows] = np.median(windows.reshape(windows.shape[0], windows.shape[1], -1), axis=2)
    return out


def back_to(values: np.ndarray, dtype) -> np.ndarray:
    """Float result back into an integer / float band type (rounded and clipped for integers)."""
    if np.issubdtype(dtype, np.integer):
        info = np.iinfo(dtype)
        return np.clip(np.rint(values), info.min, info.max).astype(dtype)
    return values.astype(dtype)


def write_geotiff(path: str, data: np.ndarray, extent: QgsRectangle, crs: QgsCoordinateReferenceSystem,
                  nodata=None) -> bool:
    """One band in the array's own type (GTiff), georeferenced like the source layer."""
    height, width = data.shape
    gdal_type = gdal_array.NumericTypeCodeToGDALTypeCode(data.dtype)
    ds = gdal.GetDriverByName("GTiff").Create(path, width, height, 1, gdal_type, options=["COMPRESS=DEFLATE"])
    if ds is None:
        return False
    ds.SetGeoTransform(
        (extent.xMinimum(), extent.width() / width, 0.0, extent.yMaximum(), 0.0, -extent.height() / height)
    )
    if crs.isValid():
        ds.SetProjection(crs.toWkt(Qgis.CrsWktVariant.PreferredGdal))
    band = ds.GetRasterBand(1)
    if nodata is not None:
        band.SetNoDataValue(float(nodata))
    ok = band.WriteArray(data) == 0
    ds.FlushCache()
    ds = None
    return ok


# ----------------------------------------------------------------- dialog
class ImageFilterDialog(QDialog, Ui_ImageFilterDialog):
    complete = pyqtSignal()

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent)
        self.setupUi(self)
        self.setModal(True)
        self.map_canvas = map_canvas
        self.layer_tree_view = layer_tree_view
        self._output_files: list[str] = []
        self._raster_layers: list[QgsRasterLayer] = []
        self._src_image: np.ndarray | None = None
        self._src_mask: np.ndarray | None = None
        self._filter_error = ""
        self.setWindowTitle(self.vn_name())
        self.setWindowIcon(self.get_icon())
        # Prewitt is not in the .ui (C++ app): its option widget is added to the stack here
        self.prewittWidget = PrewittWidget(self)
        self.stackedWidget.addWidget(self.prewittWidget)
        self.laplacianWidget = LaplacianWidget(self)
        self.stackedWidget.addWidget(self.laplacianWidget)
        self._init_filters()

        self.filterTypeCbx.currentIndexChanged.connect(self._filter_type_changed)
        self.viewBtn.clicked.connect(self.view)
        self.browseBtn.clicked.connect(self._browse)
        self.rasterLayerCbx.currentIndexChanged.connect(self.raster_layer_changed)
        self.bandCbx.currentIndexChanged.connect(self.raster_band_changed)
        self.okBtn.clicked.connect(self._ok)
        self.cancelBtn.clicked.connect(self.close)

        self._show_widget(self.averagingWidget)
        self.populate_raster_layers()

    # BPluginInterface contract
    def name(self) -> str:
        return T_IMAGE_FILTER

    def vn_name(self) -> str:
        return "Lọc ảnh"

    def get_icon(self):
        return get_icon("ImageFilter.svg")

    def auto_add_output_files(self) -> bool:
        return self.autoAddOutputChbx.isChecked()

    def output_files(self) -> list[str]:
        return list(self._output_files)

    def output_data_type(self) -> int:
        return RASTER

    def _init_filters(self):
        self.filterTypeCbx.addItem(get_icon("SmoothFilter.svg"), "Trung bình", LOC_TB)
        self.filterTypeCbx.addItem(get_icon("SmoothFilter.svg"), "Trung vị", LOC_TV)
        self.filterTypeCbx.addItem(get_icon("SmoothFilter.svg"), "Gaussian", LOC_GAUSS)
        self.filterTypeCbx.addItem(get_icon("EdgeFilter.svg"), "Sobel", LOC_SOBEL)
        self.filterTypeCbx.addItem(get_icon("EdgeFilter.svg"), "Scharr", LOC_SCHARR)
        self.filterTypeCbx.addItem(get_icon("EdgeFilter.svg"), "Prewitt", LOC_PREWITT)
        self.filterTypeCbx.addItem(get_icon("EdgeFilter.svg"), "Laplacian", LOC_LAPLACIAN)
        self.filterTypeCbx.addItem(get_icon("EdgeFilter.svg"), "Canny", LOC_CANNY)

    def _show_widget(self, widget):
        self.stackedWidget.setCurrentWidget(widget)
        self.stackedWidget.setFixedSize(widget.sizeHint())
        self.adjustSize()

    def _filter_type_changed(self, _idx: int):
        widget = {
            LOC_TB: self.averagingWidget,
            LOC_TV: self.medianWidget,
            LOC_GAUSS: self.gaussianWidget,
            LOC_SOBEL: self.sobelWidget,
            LOC_SCHARR: self.scharrWidget,
            LOC_PREWITT: self.prewittWidget,
            LOC_LAPLACIAN: self.laplacianWidget,
            LOC_CANNY: self.cannyWidget,
        }.get(self.filterTypeCbx.currentData())
        if widget is not None:
            self.stackedWidget.setCurrentWidget(widget)
            self.stackedWidget.setFixedSize(widget.sizeHint())
        self.adjustSize()

    def _browse(self, *_):
        s = settings()
        directory = s.value("AddRasterLayer/Dir", QCoreApplication.applicationDirPath())
        file_name, _ = QFileDialog.getSaveFileName(
            self, "Đặt ảnh kết quả", directory, "GeoTIFF (*.tif *.tiff)"
        )
        if file_name:
            file_name = tif_path(file_name)
            self.outputFileLedr.setText(file_name)
            s.setValue("AddRasterLayer/Dir", QFileInfo(file_name).dir().path())

    def populate_raster_layers(self):
        if self.map_canvas is None:
            return
        self._raster_layers = canvas_raster_layers(self.map_canvas)
        populate_raster_combo(self.rasterLayerCbx, self._raster_layers, self.layer_tree_view)

    def raster_layer_changed(self, idx: int):
        if idx < 0 or idx >= self.rasterLayerCbx.count():
            return
        layer = self.rasterLayerCbx.itemData(idx)
        if layer is not None and layer.isValid():
            self.bandCbx.clear()
            for i in range(1, layer.bandCount() + 1):
                self.bandCbx.addItem(get_icon("Band.svg"), f"Kênh {i}", i)
            self.bandCbx.setCurrentIndex(0)
            self._set_source(layer, 1)

    def raster_band_changed(self, idx: int):
        if idx < 0 or idx >= self.bandCbx.count():
            return
        band = int(self.bandCbx.currentData())
        layer = self.rasterLayerCbx.currentData()
        if layer is not None and layer.isValid():
            self._set_source(layer, band)

    def _set_source(self, layer: QgsRasterLayer, band: int):
        """Preview source = the band in its own type; cleared (not left from the previous image) when the
        band cannot be read."""
        read = read_band(layer, band)
        self._src_image, self._src_mask = read if read is not None else (None, None)
        self.srcImageLbl.setPixmap(gray_pixmap(None if read is None else stretch_u8(*read)))
        self.dstImageLbl.setPixmap(QPixmap())

    def run_filter(self, src: np.ndarray, mask: np.ndarray | None = None) -> np.ndarray | None:
        """The selected filter on a band of any type; None (and self._filter_error) when it failed.

        8-bit bands: as the C++ (8-bit result). Other types: smoothing filters keep the band type and its
        values (reflectance...), edge filters give a Float32 gradient, Canny runs on a 2-98 % 8-bit stretch.
        No-data pixels stay no-data and do not leak into their neighbours' averages."""
        self._filter_error = ""
        if src.dtype == np.uint8 and mask is None:
            return self.filter(src)
        if src.dtype == np.uint8 or self.filterTypeCbx.currentData() == LOC_CANNY:
            out = self.filter(stretch_u8(src, mask) if src.dtype != np.uint8 else src)
        else:
            out = self._filter_wide(src, mask)
        if out is not None and mask is not None:
            out = out.copy()
            out[mask] = src[mask] if out.dtype == src.dtype else (0 if out.dtype == np.uint8 else np.nan)
        return out

    def _filter_wide(self, src: np.ndarray, mask: np.ndarray | None) -> np.ndarray | None:
        work = src.astype(np.float64 if src.dtype.itemsize > 4 or src.dtype in (np.int32, np.uint32) else np.float32)
        valid = None
        if mask is not None:
            valid = (~mask).astype(work.dtype)
            work[mask] = work[~mask].mean() if (~mask).any() else 0
        filter_type = self.filterTypeCbx.currentData()

        def smooth(fn):
            if valid is None:
                return fn(work)
            weight = fn(valid)
            return np.divide(fn(work * valid), weight, out=work.copy(), where=weight > 1e-6)

        def pre_gauss(widget):
            if widget.gaussFilterChbx.isChecked():
                return cv2.GaussianBlur(work, (widget.colSbx.value(), widget.rowSbx.value()), 0)
            return work

        try:
            if filter_type == LOC_TB:
                w = self.averagingWidget
                return back_to(smooth(lambda a: cv2.blur(a, (w.colSbx.value(), w.rowSbx.value()))), src.dtype)
            if filter_type == LOC_TV:
                return back_to(median_filter(work, self.medianWidget.kernelSbx.value()), src.dtype)
            if filter_type == LOC_GAUSS:
                w = self.gaussianWidget
                return back_to(smooth(lambda a: cv2.GaussianBlur(
                    a, (w.colSbx.value(), w.rowSbx.value()), w.sigmaXSbx.value(), sigmaY=w.sigmaYSbx.value())),
                    src.dtype)
            depth = cv2.CV_64F if work.dtype == np.float64 else cv2.CV_32F
            if filter_type == LOC_SOBEL:
                w = self.sobelWidget
                dx, dy = (1, 0) if w.xAxisRbtn.isChecked() else (0, 1)
                return np.abs(cv2.Sobel(pre_gauss(w), depth, dx, dy, ksize=w.kernelSbx.value())).astype(np.float32)
            if filter_type == LOC_SCHARR:
                w = self.scharrWidget
                dx, dy = (1, 0) if w.xAxisRbtn.isChecked() else (0, 1)
                return np.abs(cv2.Scharr(pre_gauss(w), depth, dx, dy)).astype(np.float32)
            if filter_type == LOC_PREWITT:
                w = self.prewittWidget
                img = pre_gauss(w)
                axis = "both" if w.bothAxesRbtn.isChecked() else ("x" if w.xAxisRbtn.isChecked() else "y")
                gx = cv2.filter2D(img, depth, PREWITT_X) if axis in ("x", "both") else None
                gy = cv2.filter2D(img, depth, PREWITT_Y) if axis in ("y", "both") else None
                grad = np.hypot(gx, gy) if axis == "both" else np.abs(gx if gx is not None else gy)
                return grad.astype(np.float32)
            if filter_type == LOC_LAPLACIAN:
                w = self.laplacianWidget
                return np.abs(cv2.Laplacian(pre_gauss(w), depth, ksize=w.kernelCbx.currentData())).astype(np.float32)
        except cv2.error as e:
            log.exception("Image filter failed")
            self._filter_error = f"Lỗi khi lọc ảnh (OpenCV): {str(e).strip().splitlines()[-1]}"
        return None

    def filter(self, src: np.ndarray) -> np.ndarray | None:
        """Apply the selected filter; None when no result (invalid Canny thresholds or OpenCV error)."""
        filter_type = self.filterTypeCbx.currentData()
        try:
            if filter_type == LOC_TB:
                w = self.averagingWidget
                return cv2.blur(src, (w.colSbx.value(), w.rowSbx.value()))
            if filter_type == LOC_TV:
                return cv2.medianBlur(src, self.medianWidget.kernelSbx.value())
            if filter_type == LOC_GAUSS:
                w = self.gaussianWidget
                return cv2.GaussianBlur(
                    src, (w.colSbx.value(), w.rowSbx.value()), w.sigmaXSbx.value(), sigmaY=w.sigmaYSbx.value()
                )
            if filter_type == LOC_SOBEL:
                w = self.sobelWidget
                img = src.copy()
                if w.gaussFilterChbx.isChecked():
                    img = cv2.GaussianBlur(img, (w.colSbx.value(), w.rowSbx.value()), 0)
                dx, dy = (1, 0) if w.xAxisRbtn.isChecked() else (0, 1)
                img_16s = cv2.Sobel(img, cv2.CV_16S, dx, dy, ksize=w.kernelSbx.value())
                return cv2.convertScaleAbs(img_16s)
            if filter_type == LOC_SCHARR:
                w = self.scharrWidget
                img = src.copy()
                if w.gaussFilterChbx.isChecked():
                    img = cv2.GaussianBlur(img, (w.colSbx.value(), w.rowSbx.value()), 0)
                dx, dy = (1, 0) if w.xAxisRbtn.isChecked() else (0, 1)
                return cv2.convertScaleAbs(cv2.Scharr(img, cv2.CV_16S, dx, dy))
            if filter_type == LOC_PREWITT:
                w = self.prewittWidget
                img = src.copy()
                if w.gaussFilterChbx.isChecked():
                    img = cv2.GaussianBlur(img, (w.colSbx.value(), w.rowSbx.value()), 0)
                axis = "both" if w.bothAxesRbtn.isChecked() else ("x" if w.xAxisRbtn.isChecked() else "y")
                return prewitt(img, axis)
            if filter_type == LOC_LAPLACIAN:
                w = self.laplacianWidget
                img = src.copy()
                if w.gaussFilterChbx.isChecked():
                    img = cv2.GaussianBlur(img, (w.colSbx.value(), w.rowSbx.value()), 0)
                return cv2.convertScaleAbs(cv2.Laplacian(img, cv2.CV_16S, ksize=w.kernelCbx.currentData()))
            if filter_type == LOC_CANNY:
                w = self.cannyWidget
                low = float(w.lowThresholdSbx.value())
                high = float(w.highThresholdSbx.value())
                if high <= low:
                    self._filter_error = "Ngưỡng cận trên phải lớn hơn cận dưới"
                    QMessageBox.warning(self, "Lỗi nhập liệu", self._filter_error)
                    return None
                img = src.copy()
                if w.averagingFilterChbx.isChecked():
                    img = cv2.blur(img, (w.colSbx.value(), w.rowSbx.value()))
                return cv2.Canny(img, low, high, apertureSize=w.kernelSbx.value())
        except cv2.error as e:
            # C++: cv::Exception không được bắt (vd. Canny kernel > 7) -> crash
            log.exception("Image filter failed")
            self._filter_error = f"Lỗi khi lọc ảnh (OpenCV): {str(e).strip().splitlines()[-1]}"
        return None

    def view(self, *_):
        if self._src_image is not None:
            result = self.run_filter(self._src_image.copy(), self._src_mask)
            self.dstImageLbl.setPixmap(gray_pixmap(None if result is None else stretch_u8(result)))

    def _ok(self, *_):
        # The C++ closed the dialog whatever happened, hiding the result; keep it open on failure.
        if self.apply():
            self.close()

    def _fail(self, text: str) -> bool:
        log.critical(text)
        notify_failure(self.vn_name(), text)
        return False

    def apply(self) -> bool:
        layer = self.rasterLayerCbx.currentData()
        if layer is None or not layer.isValid():
            return self._fail("Chưa chọn raster layer")
        band = int(self.bandCbx.currentData())
        output = self.outputFileLedr.text().strip()
        if not output:
            # C++: QgsRasterFileWriter("") -> null provider -> crash
            return self._fail("Chưa chọn ảnh kết quả")
        output = tif_path(output)  # always a GeoTIFF
        self.outputFileLedr.setText(output)

        read = read_band(layer, band)
        if read is None:
            return self._fail(f"Không đọc được kênh {band} (kiểu dữ liệu không hỗ trợ)")
        src, mask = read
        self._src_image, self._src_mask = src, mask
        result = self.run_filter(src, mask)
        if result is None:
            # C++ wrote the unfiltered band and reported success
            return self._fail(self._filter_error or "Lọc ảnh thất bại")
        nodata = None
        if mask is not None:
            nodata = layer.dataProvider().sourceNoDataValue(band) if result.dtype == src.dtype else (
                None if result.dtype == np.uint8 else float("nan"))
        if not write_geotiff(output, result, layer.extent(), layer.crs(), nodata):
            return self._fail(f"Không thể ghi {output}")

        self._output_files = [output]
        notify_success(self.vn_name(), "Lọc ảnh đã hoàn thành", output)
        self.complete.emit()
        return True
