"""Chuyển đổi định dạng dữ liệu (File → Export, Công cụ, menu chuột phải của lớp).

Replaces the old "save as" which wrote the *rendered* image of a raster (RGBA 8 bit whatever the source: an
8-band UInt16 scene came out as 4 Byte bands) and always wrote GeoTIFF whatever the extension, and which
could only write Shapefiles for vectors.

Raster (GDAL):
  * content: the original pixel values (chosen bands, kept or converted data type, optional rescaling)
    or the image as displayed on the map (RGB/RGBA 8 bit, e.g. for a picture to paste in a report);
  * formats: GeoTIFF, Cloud Optimized GeoTIFF, JPEG2000, Erdas Imagine (.img), ENVI, PNG / JPEG (+ world
    file and .aux.xml for the coordinates);
  * reprojection (gdal.Warp, chosen resampling), clip to the current map view, GeoTIFF/COG compression.
  Steps are chained through in-memory VRTs: translate (bands, window, type) → warp (CRS) → final driver.
Vector (QgsVectorFileWriter): Shapefile, GeoPackage, GeoJSON, KML, CSV (WKT geometry), DXF, MapInfo TAB,
FlatGeobuf, GML; reprojection, selected features only, features in the current map view only, encoding.
"""

import os
import tempfile
import uuid
from dataclasses import dataclass

from osgeo import gdal, osr
from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsFeedback,
    QgsMapLayer,
    QgsProject,
    QgsRasterFileWriter,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.gui import QgsProjectionSelectionWidget
from qgis.PyQt.QtCore import QCoreApplication, QFileInfo, Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
)

from vgeoint.app.dialogs._feedback import notify_failure, notify_success
from vgeoint.app.plugins import RASTER, VECTOR
from vgeoint.common.utils import get_icon, settings

gdal.UseExceptions()

TITLE = "Chuyển đổi định dạng dữ liệu"


# ------------------------------------------------------------------------------------------------ formats
@dataclass(frozen=True)
class RasterFormat:
    key: str
    driver: str
    ext: str
    label: str
    compress: tuple = ()        # COMPRESS values offered
    types: tuple = ()           # allowed GDAL data type names (empty: all)
    band_counts: tuple = ()     # allowed band counts (empty: all)
    worldfile: bool = False


RASTER_FORMATS = [
    RasterFormat("gtiff", "GTiff", ".tif", "GeoTIFF (*.tif)", ("NONE", "LZW", "DEFLATE", "JPEG")),
    RasterFormat("cog", "COG", ".tif", "Cloud Optimized GeoTIFF (*.tif)", ("NONE", "LZW", "DEFLATE", "JPEG")),
    RasterFormat("jp2", "JP2OpenJPEG", ".jp2", "JPEG2000 (*.jp2)",
                 types=("Byte", "UInt16", "Int16", "UInt32", "Int32")),
    RasterFormat("img", "HFA", ".img", "Erdas Imagine (*.img)"),
    RasterFormat("envi", "ENVI", ".dat", "ENVI (*.dat + *.hdr)"),
    RasterFormat("png", "PNG", ".png", "PNG (*.png + world file)", types=("Byte", "UInt16"),
                 band_counts=(1, 2, 3, 4), worldfile=True),
    RasterFormat("jpeg", "JPEG", ".jpg", "JPEG (*.jpg + world file)", types=("Byte",), band_counts=(1, 3),
                 worldfile=True),
]
RASTER_BY_KEY = {f.key: f for f in RASTER_FORMATS}

COMPRESS_LABELS = {"NONE": "Không nén", "LZW": "LZW (không mất dữ liệu)", "DEFLATE": "DEFLATE (không mất dữ liệu)",
                   "JPEG": "JPEG (mất dữ liệu, chỉ ảnh 8 bit)"}

DATA_TYPES = ["Byte", "UInt16", "Int16", "UInt32", "Int32", "Float32", "Float64"]
TYPE_RANGES = {"Byte": (0, 255), "UInt16": (0, 65535), "Int16": (-32768, 32767), "UInt32": (0, 4294967295),
               "Int32": (-2147483648, 2147483647)}

RESAMPLING = [("near", "Láng giềng gần nhất (giữ nguyên giá trị)"), ("bilinear", "Song tuyến"),
              ("cubic", "Bậc ba"), ("average", "Trung bình")]


@dataclass(frozen=True)
class VectorFormat:
    key: str
    driver: str
    ext: str
    label: str
    layer_options: tuple = ()
    force_crs: str = ""         # the format only stores this CRS
    geometry_only: bool = False  # the format cannot store attributes


VECTOR_FORMATS = [
    VectorFormat("shp", "ESRI Shapefile", ".shp", "ESRI Shapefile (*.shp)"),
    VectorFormat("gpkg", "GPKG", ".gpkg", "GeoPackage (*.gpkg)"),
    VectorFormat("geojson", "GeoJSON", ".geojson", "GeoJSON (*.geojson)"),
    VectorFormat("kml", "KML", ".kml", "KML – Google Earth (*.kml)", force_crs="EPSG:4326"),
    VectorFormat("csv", "CSV", ".csv", "CSV, hình học dạng WKT (*.csv)", ("GEOMETRY=AS_WKT",)),
    VectorFormat("dxf", "DXF", ".dxf", "AutoCAD DXF, chỉ hình học (*.dxf)", geometry_only=True),
    VectorFormat("tab", "MapInfo File", ".tab", "MapInfo TAB (*.tab)"),
    VectorFormat("fgb", "FlatGeobuf", ".fgb", "FlatGeobuf (*.fgb)"),
    VectorFormat("gml", "GML", ".gml", "GML (*.gml)"),
]
VECTOR_BY_KEY = {f.key: f for f in VECTOR_FORMATS}

ENCODINGS = [("UTF-8", "UTF-8 (khuyên dùng)"), ("windows-1258", "Windows-1258 (TCVN tiếng Việt cũ)"),
             ("windows-1252", "Windows-1252"), ("System", "Mặc định của hệ điều hành")]


class ConversionError(RuntimeError):
    pass


# ------------------------------------------------------------------------------------------------ helpers
def layer_file(layer: QgsMapLayer) -> str:
    return layer.source().split("|")[0] if layer is not None else ""


def same_file(a: str, b: str) -> bool:
    try:
        return bool(a) and bool(b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
    except (TypeError, ValueError):
        return False


def with_extension(path: str, ext: str) -> str:
    root, old = os.path.splitext(path)
    return path if old.lower() == ext.lower() or (ext == ".tif" and old.lower() == ".tiff") else root + ext


def is_convertible(layer: QgsMapLayer) -> bool:
    if isinstance(layer, QgsRasterLayer):
        return layer.isValid() and layer.providerType() == "gdal" and not layer.customProperty("vgeoint/basemap")
    return isinstance(layer, QgsVectorLayer) and layer.isValid()


def convertible_layers() -> list[QgsMapLayer]:
    root = QgsProject.instance().layerTreeRoot()
    layers = [node.layer() for node in root.findLayers()]
    return [lyr for lyr in layers if lyr is not None and is_convertible(lyr)]


def sidecar_files(path: str) -> list[str]:
    """Files a writer creates next to `path` (removed before overwriting)."""
    root, ext = os.path.splitext(path)
    ext = ext.lower()
    side = [path, path + ".aux.xml", path + ".ovr", root + ".wld"]
    side += {".shp": [root + e for e in (".shx", ".dbf", ".prj", ".cpg", ".qix", ".sbn", ".sbx", ".qmd")],
             ".tab": [root + e for e in (".dat", ".map", ".id", ".ind")],
             ".dat": [root + ".hdr"],
             ".png": [root + ".pgw", path + ".aux.xml"],
             ".jpg": [root + ".jgw", path + ".aux.xml"],
             ".gml": [root + ".xsd"],
             ".gpkg": [path + "-wal", path + "-shm"]}.get(ext, [])
    return side


def remove_existing(path: str):
    for f in sidecar_files(path):
        if os.path.exists(f):
            try:
                os.remove(f)
            except OSError as e:
                raise ConversionError(f"Không ghi đè được file {f} (đang được chương trình khác mở?)") from e


def check_output(path: str, layer: QgsMapLayer):
    if not path:
        raise ConversionError("Chưa chọn file kết quả")
    if same_file(path, layer_file(layer)):
        raise ConversionError("File kết quả trùng với dữ liệu đầu vào, hãy chọn tên khác")
    outputs = set(os.path.normcase(os.path.abspath(f)) for f in sidecar_files(path))
    for other in QgsProject.instance().mapLayers().values():
        f = layer_file(other)
        if f and os.path.normcase(os.path.abspath(f)) in outputs:
            raise ConversionError(f"File kết quả đang được mở trên bản đồ (lớp «{other.name()}»): "
                                  "hãy gỡ lớp đó hoặc chọn tên khác")
    folder = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(folder):
        raise ConversionError(f"Thư mục lưu kết quả không tồn tại: {folder}")


def gdal_progress(callback):
    if callback is None:
        return None

    def _cb(complete, _message, _data):
        return 1 if callback(complete * 100.0) is not False else 0
    return _cb


def human_size(path: str) -> str:
    size = sum(os.path.getsize(f) for f in sidecar_files(path) if os.path.isfile(f))
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


def window_in_layer_crs(layer: QgsMapLayer, extent: QgsRectangle, extent_crs: QgsCoordinateReferenceSystem):
    """The map view `extent` (in `extent_crs`) in the layer's CRS, clipped to the layer; None if outside."""
    rect = QgsRectangle(extent)
    if extent_crs.isValid() and layer.crs().isValid() and extent_crs != layer.crs():
        ct = QgsCoordinateTransform(extent_crs, layer.crs(), QgsProject.instance())
        rect = ct.transformBoundingBox(rect)
    rect = rect.intersect(layer.extent())
    return None if rect.isEmpty() else rect


# ------------------------------------------------------------------------------------------------ raster
def convert_raster(src: str, dst: str, fmt_key: str, *, bands: list[int] | None = None, data_type: str = "",
                   rescale: bool = False, dst_crs: str = "", window: tuple | None = None,
                   compression: str = "NONE", quality: int = 85, resampling: str = "near",
                   progress=None) -> dict:
    """Convert the raster file `src` to `dst`.

    bands: 1-based band list (None = all); data_type: GDAL type name ("" = keep); rescale: stretch each band's
    min..max to the range of the new type; dst_crs: target CRS (WKT / "EPSG:xxxx", "" = keep);
    window: (xmin, ymin, xmax, ymax) in the source CRS. Returns {"bands", "type", "width", "height", "crs"}.
    """
    fmt = RASTER_BY_KEY[fmt_key]
    if gdal.GetDriverByName(fmt.driver) is None:
        raise ConversionError(f"Bản cài đặt không có trình ghi định dạng {fmt.label}")
    ds = gdal.Open(src)
    if ds is None:
        raise ConversionError(f"Không đọc được ảnh {src}")
    bands = list(bands) if bands else list(range(1, ds.RasterCount + 1))
    if any(b < 1 or b > ds.RasterCount for b in bands):
        raise ConversionError("Kênh được chọn không có trong ảnh")
    src_type = gdal.GetDataTypeName(ds.GetRasterBand(bands[0]).DataType)
    out_type = data_type or src_type
    if fmt.types and out_type not in fmt.types:
        if data_type:
            raise ConversionError(f"{fmt.label} chỉ lưu được kiểu dữ liệu {', '.join(fmt.types)}")
        # keep-type is impossible here (e.g. UInt16 → JPEG): convert to the format's first type, stretched
        out_type, rescale = fmt.types[0], True
    if fmt.band_counts and len(bands) not in fmt.band_counts:
        counts = ", ".join(str(n) for n in fmt.band_counts)
        raise ConversionError(f"{fmt.label} chỉ lưu được ảnh có {counts} kênh (đang chọn {len(bands)} kênh)")
    if compression == "JPEG" and out_type != "Byte":
        raise ConversionError("Nén JPEG chỉ dùng được cho ảnh 8 bit (Byte): chọn kiểu Byte hoặc nén LZW/DEFLATE")

    tag = uuid.uuid4().hex
    vrts = []
    try:
        # 1. bands, window, data type
        opts = {"format": "VRT", "bandList": bands}
        if window is not None:
            xmin, ymin, xmax, ymax = window
            opts["projWin"] = [xmin, ymax, xmax, ymin]
        if out_type != src_type or rescale:
            opts["outputType"] = gdal.GetDataTypeByName(out_type)
        if rescale and out_type in TYPE_RANGES:
            lo, hi = TYPE_RANGES[out_type]
            if out_type == "Byte" or out_type == "UInt16":
                lo = 1 if ds.GetRasterBand(bands[0]).GetNoDataValue() is not None else lo
            params = []
            for b in bands:
                band = ds.GetRasterBand(b)
                smin, smax = band.ComputeRasterMinMax(False)
                params.append([smin, smax if smax > smin else smin + 1, lo, hi])
            opts["scaleParams"] = params
        step = f"/vsimem/conv_{tag}_1.vrt"
        vrts.append(step)
        cur = gdal.Translate(step, ds, **opts)
        if cur is None:
            raise ConversionError("Không cắt / chọn kênh được ảnh")
        # 2. reprojection
        if dst_crs:
            target = osr.SpatialReference()
            target.SetFromUserInput(dst_crs)
            source = osr.SpatialReference(wkt=ds.GetProjection()) if ds.GetProjection() else None
            if source is None or not source.IsSame(target):
                if source is None:
                    raise ConversionError("Ảnh không có hệ tọa độ, không chuyển hệ tọa độ được")
                step = f"/vsimem/conv_{tag}_2.vrt"
                vrts.append(step)
                cur = gdal.Warp(step, cur, format="VRT", dstSRS=target.ExportToWkt(), resampleAlg=resampling,
                                multithread=True)
                if cur is None:
                    raise ConversionError("Không chuyển được hệ tọa độ")
        # 3. final format
        create = []
        if fmt.driver in ("GTiff", "COG"):
            if compression != "NONE":
                create.append(f"COMPRESS={compression}")
                if compression == "JPEG":
                    create.append(f"{'JPEG_QUALITY' if fmt.driver == 'GTiff' else 'QUALITY'}={quality}")
                elif fmt.driver == "GTiff":
                    create.append("PREDICTOR=2" if out_type not in ("Float32", "Float64") else "PREDICTOR=3")
            if fmt.driver == "GTiff":
                create += ["TILED=YES", "BIGTIFF=IF_SAFER"]
                if compression == "JPEG" and len(bands) == 3:
                    create.append("PHOTOMETRIC=YCBCR")
        elif fmt.driver == "JPEG":
            create.append(f"QUALITY={quality}")
        elif fmt.driver == "JP2OpenJPEG":
            create.append(f"QUALITY={quality}")
            if quality >= 100:  # lossless
                create.append("REVERSIBLE=YES")
        if fmt.worldfile:
            create.append("WORLDFILE=YES")
        remove_existing(dst)
        out = gdal.Translate(dst, cur, format=fmt.driver, creationOptions=create,
                             callback=gdal_progress(progress))
        if out is None:
            raise ConversionError("Ghi file kết quả thất bại")
        info = {"bands": out.RasterCount, "type": gdal.GetDataTypeName(out.GetRasterBand(1).DataType),
                "width": out.RasterXSize, "height": out.RasterYSize}
        srs = out.GetSpatialRef()
        info["crs"] = (srs.GetAuthorityName(None) + ":" + srs.GetAuthorityCode(None)
                       if srs is not None and srs.GetAuthorityCode(None) else (srs.GetName() if srs else ""))
        out = None
        return info
    except RuntimeError as e:
        if isinstance(e, ConversionError):
            raise
        raise ConversionError(str(e)) from e
    finally:
        cur = None
        ds = None
        for v in vrts:
            gdal.Unlink(v)


def render_raster(layer: QgsRasterLayer, path: str, extent: QgsRectangle | None = None) -> str:
    """Write the layer as displayed on the map (renderer output, RGBA 8 bit) to the GeoTIFF `path`."""
    extent = extent or layer.extent()
    res_x, res_y = layer.rasterUnitsPerPixelX() or 1.0, layer.rasterUnitsPerPixelY() or 1.0
    cols, rows = max(1, round(extent.width() / res_x)), max(1, round(extent.height() / res_y))
    writer = QgsRasterFileWriter(path)
    writer.setOutputFormat("GTiff")
    result = writer.writeRaster(layer.pipe(), cols, rows, extent, layer.crs(), QgsCoordinateTransformContext())
    if result != Qgis.RasterFileWriterResult.Success:
        raise ConversionError(f"Không ghi được ảnh hiển thị (mã lỗi {result.value})")
    return path


# ------------------------------------------------------------------------------------------------ vector
def convert_vector(layer: QgsVectorLayer, dst: str, fmt_key: str, *, dst_crs: str = "",
                   only_selected: bool = False, extent: QgsRectangle | None = None, encoding: str = "UTF-8",
                   feedback: QgsFeedback | None = None) -> dict:
    """Write `layer` to `dst`. extent: keep only features intersecting it (layer CRS)."""
    fmt = VECTOR_BY_KEY[fmt_key]
    if only_selected and layer.selectedFeatureCount() == 0:
        raise ConversionError("Lớp chưa có đối tượng nào được chọn")
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = fmt.driver
    options.fileEncoding = encoding
    options.onlySelectedFeatures = only_selected
    options.layerName = os.path.splitext(os.path.basename(dst))[0]
    options.layerOptions = list(fmt.layer_options)
    options.actionOnExistingFile = QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteFile
    options.skipAttributeCreation = fmt.geometry_only
    if extent is not None:
        options.filterExtent = extent
    target = QgsCoordinateReferenceSystem(fmt.force_crs or dst_crs) if (fmt.force_crs or dst_crs) else layer.crs()
    if target.isValid() and layer.crs().isValid() and target != layer.crs():
        options.ct = QgsCoordinateTransform(layer.crs(), target, QgsProject.instance())
    if feedback is not None:
        options.feedback = feedback
    remove_existing(dst)
    error, message, new_file, _ = QgsVectorFileWriter.writeAsVectorFormatV3(
        layer, dst, QgsProject.instance().transformContext(), options)
    if error != QgsVectorFileWriter.WriterError.NoError:
        raise ConversionError(message or f"Ghi file thất bại (mã lỗi {error.value})")
    out = QgsVectorLayer(new_file or dst, "out", "ogr")
    return {"features": out.featureCount() if out.isValid() else -1, "file": new_file or dst,
            "crs": target.authid() or target.description()}


# ------------------------------------------------------------------------------------------------ dialog
class FormatConversionDialog(QDialog):
    complete = pyqtSignal()

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None, layer=None):
        super().__init__(parent)
        self.map_canvas = map_canvas
        self.layer_tree_view = layer_tree_view
        self._output_files: list[str] = []
        self._output_type = RASTER
        self.setWindowTitle(TITLE)
        self.setWindowIcon(get_icon("SaveAs.svg"))
        self.setMinimumWidth(620)
        layout = QVBoxLayout(self)

        # input
        box = QGroupBox("Dữ liệu đầu vào", self)
        form = QFormLayout(box)
        self.layer_combo = QComboBox(self)
        form.addRow("Lớp dữ liệu:", self.layer_combo)
        self.info_label = QLabel(self)
        self.info_label.setWordWrap(True)
        self.info_label.setStyleSheet("color: #555;")
        form.addRow("", self.info_label)
        layout.addWidget(box)

        # raster options
        self.raster_box = QGroupBox("Tùy chọn ảnh (raster)", self)
        rf = QFormLayout(self.raster_box)
        self.raster_format = QComboBox(self)
        for f in RASTER_FORMATS:
            self.raster_format.addItem(f.label, f.key)
        rf.addRow("Định dạng:", self.raster_format)
        content = QHBoxLayout()
        self.raw_radio = QRadioButton("Dữ liệu gốc (giữ giá trị điểm ảnh)", self)
        self.rendered_radio = QRadioButton("Ảnh hiển thị (màu như trên bản đồ)", self)
        self.raw_radio.setChecked(True)
        group = QButtonGroup(self)
        group.addButton(self.raw_radio)
        group.addButton(self.rendered_radio)
        content.addWidget(self.raw_radio)
        content.addWidget(self.rendered_radio)
        content.addStretch(1)
        rf.addRow("Nội dung:", content)
        self.band_list = QListWidget(self)
        self.band_list.setMaximumHeight(110)
        rf.addRow("Kênh:", self.band_list)
        type_row = QHBoxLayout()
        self.type_combo = QComboBox(self)
        self.type_combo.addItem("Giữ nguyên", "")
        for t in DATA_TYPES:
            self.type_combo.addItem(t, t)
        self.rescale_check = QCheckBox("Co giãn giá trị về dải của kiểu mới", self)
        type_row.addWidget(self.type_combo)
        type_row.addWidget(self.rescale_check)
        type_row.addStretch(1)
        rf.addRow("Kiểu dữ liệu:", type_row)
        comp_row = QHBoxLayout()
        self.compress_combo = QComboBox(self)
        self.quality_spin = QSpinBox(self)
        self.quality_spin.setRange(10, 100)
        self.quality_spin.setValue(85)
        self.quality_label = QLabel("Chất lượng:", self)
        comp_row.addWidget(self.compress_combo)
        comp_row.addWidget(self.quality_label)
        comp_row.addWidget(self.quality_spin)
        comp_row.addStretch(1)
        rf.addRow("Nén:", comp_row)
        self.resampling_combo = QComboBox(self)
        for key, label in RESAMPLING:
            self.resampling_combo.addItem(label, key)
        rf.addRow("Nội suy khi đổi hệ tọa độ:", self.resampling_combo)
        layout.addWidget(self.raster_box)

        # vector options
        self.vector_box = QGroupBox("Tùy chọn vector", self)
        vf = QFormLayout(self.vector_box)
        self.vector_format = QComboBox(self)
        for f in VECTOR_FORMATS:
            self.vector_format.addItem(f.label, f.key)
        vf.addRow("Định dạng:", self.vector_format)
        self.selected_check = QCheckBox("Chỉ xuất các đối tượng đang chọn", self)
        vf.addRow("", self.selected_check)
        self.encoding_combo = QComboBox(self)
        for key, label in ENCODINGS:
            self.encoding_combo.addItem(label, key)
        vf.addRow("Bảng mã ký tự:", self.encoding_combo)
        layout.addWidget(self.vector_box)

        # CRS + extent
        geo = QGroupBox("Hệ tọa độ và phạm vi", self)
        gf = QFormLayout(geo)
        self.crs_widget = QgsProjectionSelectionWidget(self)
        gf.addRow("Hệ tọa độ kết quả:", self.crs_widget)
        ext_row = QHBoxLayout()
        self.full_radio = QRadioButton("Toàn bộ lớp", self)
        self.view_radio = QRadioButton("Vùng đang xem trên bản đồ", self)
        self.full_radio.setChecked(True)
        eg = QButtonGroup(self)
        eg.addButton(self.full_radio)
        eg.addButton(self.view_radio)
        ext_row.addWidget(self.full_radio)
        ext_row.addWidget(self.view_radio)
        ext_row.addStretch(1)
        gf.addRow("Phạm vi:", ext_row)
        self.view_radio.setEnabled(map_canvas is not None)
        layout.addWidget(geo)

        # output
        out = QGroupBox("Kết quả", self)
        ol = QVBoxLayout(out)
        row = QHBoxLayout()
        self.output_edit = QLineEdit(self)
        browse = QToolButton(self)
        browse.setText("...")
        browse.clicked.connect(self._browse)
        row.addWidget(QLabel("File:", self))
        row.addWidget(self.output_edit, 1)
        row.addWidget(browse)
        ol.addLayout(row)
        self.auto_add_check = QCheckBox("Tự động mở kết quả trên bản đồ khi hoàn thành", self)
        self.auto_add_check.setChecked(True)
        ol.addWidget(self.auto_add_check)
        layout.addWidget(out)

        self.progress = QProgressBar(self)
        self.progress.setRange(0, 100)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.notice = QLabel(self)
        self.notice.setWordWrap(True)
        buttons = QHBoxLayout()
        self.run_btn = QPushButton("Đồng ý", self)
        self.run_btn.setDefault(True)
        close = QPushButton("Đóng", self)
        close.clicked.connect(self.close)
        self.run_btn.clicked.connect(self.apply)
        buttons.addWidget(self.notice, 1)
        buttons.addWidget(self.run_btn)
        buttons.addWidget(close)
        layout.addLayout(buttons)

        self._layers = convertible_layers()
        for lyr in self._layers:
            icon = "Raster.svg" if isinstance(lyr, QgsRasterLayer) else "Vector.svg"
            self.layer_combo.addItem(get_icon(icon), lyr.name(), lyr)
        start = layer if layer is not None else (layer_tree_view.currentLayer() if layer_tree_view else None)
        ids = [lyr.id() for lyr in self._layers]
        if start is not None and start.id() in ids:
            self.layer_combo.setCurrentIndex(ids.index(start.id()))
        self.layer_combo.currentIndexChanged.connect(self._layer_changed)
        self.raster_format.currentIndexChanged.connect(self._format_changed)
        self.vector_format.currentIndexChanged.connect(self._format_changed)
        self.compress_combo.currentIndexChanged.connect(self._update_quality)
        self.rendered_radio.toggled.connect(self._content_changed)
        self.type_combo.currentIndexChanged.connect(self._content_changed)
        self._layer_changed()
        if not self._layers:
            self.notice.setText("<font color='red'>Chưa có lớp ảnh hoặc vector nào trên bản đồ</font>")
            self.run_btn.setEnabled(False)

    # BPluginInterface / processing dialog contract
    def name(self) -> str:
        return "FormatConversionDialog"

    def vn_name(self) -> str:
        return TITLE

    def get_icon(self):
        return get_icon("SaveAs.svg")

    def auto_add_output_files(self) -> bool:
        return self.auto_add_check.isChecked()

    def output_files(self) -> list[str]:
        return list(self._output_files)

    def output_data_type(self) -> int:
        return self._output_type

    # ------------------------------------------------------------------ state
    def layer(self) -> QgsMapLayer | None:
        return self.layer_combo.currentData()

    def is_raster(self) -> bool:
        return isinstance(self.layer(), QgsRasterLayer)

    def raster_fmt(self) -> RasterFormat:
        return RASTER_BY_KEY[self.raster_format.currentData()]

    def vector_fmt(self) -> VectorFormat:
        return VECTOR_BY_KEY[self.vector_format.currentData()]

    def current_ext(self) -> str:
        return self.raster_fmt().ext if self.is_raster() else self.vector_fmt().ext

    def selected_bands(self) -> list[int]:
        return [self.band_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.band_list.count())
                if self.band_list.item(i).checkState() == Qt.CheckState.Checked]

    def set_format(self, key: str):
        combo = self.raster_format if key in RASTER_BY_KEY else self.vector_format
        combo.setCurrentIndex(combo.findData(key))

    def _layer_changed(self, *_):
        layer = self.layer()
        raster = isinstance(layer, QgsRasterLayer)
        self.raster_box.setVisible(raster)
        self.vector_box.setVisible(layer is not None and not raster)
        self.band_list.clear()
        if layer is None:
            self.info_label.clear()
            return
        crs = layer.crs().authid() or layer.crs().description() or "không có"
        if raster:
            ds = gdal.Open(layer_file(layer))
            dtype = gdal.GetDataTypeName(ds.GetRasterBand(1).DataType) if ds is not None else "?"
            self.info_label.setText(f"Ảnh {layer.width()} × {layer.height()} điểm ảnh, {layer.bandCount()} kênh, "
                                    f"kiểu {dtype}, hệ tọa độ {crs}")
            for b in range(1, layer.bandCount() + 1):
                name = layer.bandName(b)
                item = QListWidgetItem(name or f"Kênh {b}")
                item.setData(Qt.ItemDataRole.UserRole, b)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked)
                self.band_list.addItem(item)
        else:
            geom = QgsWkbTypes.geometryDisplayString(layer.geometryType())
            n_sel = layer.selectedFeatureCount()
            self.info_label.setText(f"Lớp vector {geom}, {layer.featureCount()} đối tượng "
                                    f"({n_sel} đang chọn), hệ tọa độ {crs}")
            self.selected_check.setEnabled(n_sel > 0)
            self.selected_check.setChecked(n_sel > 0 and self.selected_check.isChecked())
        self.crs_widget.setCrs(layer.crs())
        src = layer_file(layer)
        if src and os.path.isabs(src):
            base = os.path.splitext(src)[0] + "_chuyen_doi"
        else:
            folder = settings().value("SaveImage/Dir" if raster else "SaveVector/Dir",
                                      os.path.expanduser("~/Documents"))
            base = os.path.join(folder, layer.name())
        self.output_edit.setText(base + self.current_ext())
        self._format_changed()

    def _format_changed(self, *_):
        if self.layer() is None:
            return
        self.output_edit.setText(with_extension(self.output_edit.text().strip(), self.current_ext())
                                 if self.output_edit.text().strip() else "")
        if self.is_raster():
            fmt = self.raster_fmt()
            current = self.compress_combo.currentData()
            self.compress_combo.blockSignals(True)
            self.compress_combo.clear()
            for c in fmt.compress or ("NONE",):
                self.compress_combo.addItem(COMPRESS_LABELS[c], c)
            idx = self.compress_combo.findData(current or ("LZW" if fmt.compress else "NONE"))
            self.compress_combo.setCurrentIndex(max(idx, 0))
            self.compress_combo.blockSignals(False)
            self.compress_combo.setEnabled(bool(fmt.compress))
            self._update_quality()
        else:
            fmt = self.vector_fmt()
            if fmt.force_crs:
                self.crs_widget.setCrs(QgsCoordinateReferenceSystem(fmt.force_crs))
            self.crs_widget.setEnabled(not fmt.force_crs)

    def _update_quality(self, *_):
        fmt = self.raster_fmt() if self.is_raster() else None
        lossy = fmt is not None and (fmt.driver in ("JPEG", "JP2OpenJPEG") or self.compress_combo.currentData() == "JPEG")
        self.quality_spin.setVisible(lossy)
        self.quality_label.setVisible(lossy)

    def _content_changed(self, *_):
        rendered = self.rendered_radio.isChecked()
        self.band_list.setEnabled(not rendered)
        self.type_combo.setEnabled(not rendered)
        self.rescale_check.setEnabled(not rendered and bool(self.type_combo.currentData()))

    def _browse(self, *_):
        raster = self.is_raster()
        key = "SaveImage/Dir" if raster else "SaveVector/Dir"
        s = settings()
        start = self.output_edit.text().strip() or s.value(key, QCoreApplication.applicationDirPath())
        fmt = self.raster_fmt() if raster else self.vector_fmt()
        file_name, _ = QFileDialog.getSaveFileName(self, "Lưu kết quả", start, fmt.label)
        if file_name:
            self.output_edit.setText(with_extension(file_name, fmt.ext))
            s.setValue(key, QFileInfo(file_name).dir().path())

    # ------------------------------------------------------------------ run
    def _progress(self, value: float):
        self.progress.setValue(int(value))
        QApplication.processEvents()

    def _fail(self, reason: str) -> bool:
        self.notice.setText(f"<font color='red'>Thất bại: {reason}</font>")
        notify_failure(TITLE, f"Thất bại: {reason}")
        return False

    def _view_window(self, layer):
        if not self.view_radio.isChecked() or self.map_canvas is None:
            return None
        rect = window_in_layer_crs(layer, self.map_canvas.extent(), self.map_canvas.mapSettings().destinationCrs())
        if rect is None:
            raise ConversionError("Vùng đang xem trên bản đồ không giao với lớp dữ liệu")
        return rect

    def apply(self, *_) -> bool:
        layer = self.layer()
        if layer is None:
            return self._fail("Chưa chọn lớp dữ liệu")
        output = with_extension(self.output_edit.text().strip(), self.current_ext()) \
            if self.output_edit.text().strip() else ""
        self.output_edit.setText(output)
        self.progress.setValue(0)
        self.progress.show()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            check_output(output, layer)
            crs = self.crs_widget.crs()
            dst_crs = crs.toWkt() if crs.isValid() and crs != layer.crs() else ""
            if self.is_raster():
                message = self._apply_raster(layer, output, dst_crs)
                self._output_type = RASTER
            else:
                message = self._apply_vector(layer, output, crs.authid() if dst_crs else "")
                self._output_type = VECTOR
        except ConversionError as e:
            return self._fail(str(e))
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.hide()
        self._output_files = [output]
        self.notice.setText(f"<font color='green'>{message}</font>")
        notify_success(TITLE, message, output)
        QApplication.beep()
        self.complete.emit()
        return True

    def _apply_raster(self, layer, output, dst_crs) -> str:
        window = self._view_window(layer)
        win = (window.xMinimum(), window.yMinimum(), window.xMaximum(), window.yMaximum()) if window else None
        fmt = self.raster_fmt()
        common = dict(dst_crs=dst_crs, compression=self.compress_combo.currentData() or "NONE",
                      quality=self.quality_spin.value(), resampling=self.resampling_combo.currentData(),
                      progress=self._progress)
        if self.rendered_radio.isChecked():
            tmp = os.path.join(tempfile.gettempdir(), f"vgeoint_render_{uuid.uuid4().hex}.tif")
            try:
                render_raster(layer, tmp, window)
                bands = [1, 2, 3] if fmt.band_counts and 4 not in fmt.band_counts else None
                info = convert_raster(tmp, output, fmt.key, bands=bands, **common)
            finally:
                for f in (tmp, tmp + ".aux.xml"):
                    if os.path.exists(f):
                        os.remove(f)
        else:
            bands = self.selected_bands()
            if not bands:
                raise ConversionError("Chưa chọn kênh nào")
            info = convert_raster(layer_file(layer), output, fmt.key, bands=bands,
                                  data_type=self.type_combo.currentData(),
                                  rescale=self.rescale_check.isChecked(), window=win, **common)
        return (f"Đã lưu {fmt.label.split(' (')[0]}: {info['width']} × {info['height']} điểm ảnh, "
                f"{info['bands']} kênh {info['type']}, hệ tọa độ {info['crs'] or 'không có'}, {human_size(output)}")

    def _apply_vector(self, layer, output, dst_crs) -> str:
        extent = self._view_window(layer)
        feedback = QgsFeedback()
        feedback.progressChanged.connect(self._progress)
        fmt = self.vector_fmt()
        info = convert_vector(layer, output, fmt.key, dst_crs=dst_crs, only_selected=self.selected_check.isChecked(),
                              extent=extent, encoding=self.encoding_combo.currentData(), feedback=feedback)
        return f"Đã lưu {fmt.label.split(' (')[0]}: {info['features']} đối tượng, hệ tọa độ {info['crs']}"
