"""Tạo lớp mới (điểm / đường / vùng): name, where it is saved, coordinate system and attribute fields.

Opened by "Thêm đối tượng điểm/đường/vùng" (the C++ app and the first port only added an empty temporary
layer without fields). The layer can be a Shapefile, a layer of a GeoPackage, or a temporary layer kept in
memory; when "Vẽ ngay" is ticked, editing starts on it with the drawing tool.
"""

import os
import re
from dataclasses import dataclass, field

from qgis.core import (Qgis, QgsCoordinateReferenceSystem, QgsField, QgsFields, QgsProject, QgsVectorFileWriter,
                       QgsVectorLayer, QgsWkbTypes)
from qgis.gui import QgsProjectionSelectionWidget
from qgis.PyQt.QtCore import QMetaType, Qt
from qgis.PyQt.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                                 QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
                                 QPushButton, QRadioButton, QSpinBox, QTableWidget, QVBoxLayout, QWidget)

from vgeoint.common.utils import get_icon, settings


class LayerError(Exception):
    pass


GEOMETRIES = {
    Qgis.GeometryType.Point: ("Điểm", QgsWkbTypes.Type.Point, "Point", "AddPoint.svg"),
    Qgis.GeometryType.Line: ("Đường", QgsWkbTypes.Type.LineString, "LineString", "AddLine.svg"),
    Qgis.GeometryType.Polygon: ("Vùng", QgsWkbTypes.Type.Polygon, "Polygon", "AddPolygon.svg"),
}

# key -> (label, QMetaType, default length, default precision, memory-provider type)
FIELD_TYPES = {
    "string": ("Chuỗi ký tự", QMetaType.Type.QString, 80, 0, "string"),
    "integer": ("Số nguyên", QMetaType.Type.Int, 10, 0, "integer"),
    "double": ("Số thực", QMetaType.Type.Double, 12, 3, "double"),
    "date": ("Ngày", QMetaType.Type.QDate, 0, 0, "date"),
}

# key -> (label, OGR driver, extension)
STORAGES = {
    "shp": ("Shapefile (*.shp)", "ESRI Shapefile", ".shp"),
    "gpkg": ("GeoPackage (*.gpkg)", "GPKG", ".gpkg"),
    "memory": ("Lớp tạm (chỉ trong bộ nhớ)", None, ""),
}

SHP_NAME_MAX = 10
_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass
class FieldSpec:
    name: str
    type: str = "string"
    length: int = 80
    precision: int = 0

    def qgs_field(self) -> QgsField:
        _, meta, *_ = FIELD_TYPES[self.type]
        return QgsField(self.name, meta, len=self.length if self.type != "date" else 0,
                        prec=self.precision if self.type == "double" else 0)


@dataclass
class LayerSpec:
    name: str
    geometry: Qgis.GeometryType
    crs: QgsCoordinateReferenceSystem
    storage: str = "shp"
    path: str = ""
    fields: list[FieldSpec] = field(default_factory=list)


def validate(spec: LayerSpec, project: QgsProject | None = None):
    """Raise LayerError (Vietnamese message) when the layer cannot be created as given."""
    if not spec.name.strip():
        raise LayerError("Chưa nhập tên lớp")
    if not spec.crs.isValid():
        raise LayerError("Chưa chọn hệ tọa độ")
    seen = set()
    for f in spec.fields:
        name = f.name.strip()
        if not name:
            raise LayerError("Có trường chưa đặt tên")
        if not _NAME_RE.match(name):
            raise LayerError(f"Tên trường \"{name}\" chỉ được dùng chữ cái không dấu, chữ số và dấu _ "
                             "(không bắt đầu bằng chữ số)")
        if spec.storage == "shp" and len(name) > SHP_NAME_MAX:
            raise LayerError(f"Tên trường \"{name}\" dài quá {SHP_NAME_MAX} ký tự (giới hạn của Shapefile)")
        if name.lower() in seen:
            raise LayerError(f"Tên trường \"{name}\" bị trùng")
        if spec.storage == "gpkg" and name.lower() == "fid":
            raise LayerError("Tên trường \"fid\" đã được GeoPackage dùng sẵn")
        seen.add(name.lower())
        if f.type == "string" and not 1 <= f.length <= 254 and spec.storage == "shp":
            raise LayerError(f"Trường \"{name}\": độ dài chuỗi của Shapefile từ 1 đến 254")
    if spec.storage == "memory":
        return
    path = spec.path.strip()
    if not path:
        raise LayerError("Chưa chọn nơi lưu file")
    folder = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(folder):
        raise LayerError(f"Thư mục không tồn tại: {folder}")
    if project is not None:
        target = os.path.normcase(os.path.abspath(path))
        for layer in project.mapLayers().values():
            source = layer.source().split("|")[0]
            if os.path.normcase(os.path.abspath(source)) == target:
                if spec.storage == "shp":
                    raise LayerError("File đang được mở trong phần mềm: gỡ lớp đó ra hoặc chọn tên khác")
                layer_name = re.search(r"layername=([^|]+)", layer.source())
                if layer_name and layer_name.group(1) == spec.name:
                    raise LayerError(f"GeoPackage đã có lớp \"{spec.name}\" đang mở trong phần mềm")


def with_extension(path: str, storage: str) -> str:
    ext = STORAGES[storage][2]
    if not ext or not path:
        return path
    root, current = os.path.splitext(path)
    return path if current.lower() == ext else root + ext


def create_layer(spec: LayerSpec, project: QgsProject | None = None) -> QgsVectorLayer:
    """Create the file (or the temporary layer) and return the layer, not yet added to the project."""
    validate(spec, project)
    label, wkb, wkb_name, _ = GEOMETRIES[spec.geometry]
    fields = QgsFields()
    for f in spec.fields:
        fields.append(f.qgs_field())
    if spec.storage == "memory":
        parts = [f"{wkb_name}?crs={spec.crs.authid() or 'wkt:' + spec.crs.toWkt()}", "index=yes"]
        for f in spec.fields:
            kind = FIELD_TYPES[f.type][4]
            size = {"string": f"({f.length})", "integer": f"({f.length})", "double": f"({f.length},{f.precision})"}
            parts.append(f"field={f.name}:{kind}{size.get(f.type, '')}")
        layer = QgsVectorLayer("&".join(parts), spec.name, "memory")
        if not layer.isValid():
            raise LayerError("Không tạo được lớp tạm")
        return layer

    driver = STORAGES[spec.storage][1]
    path = with_extension(spec.path.strip(), spec.storage)
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = driver
    options.fileEncoding = "UTF-8"
    if spec.storage == "gpkg":
        options.layerName = spec.name
        if os.path.exists(path):  # add the layer to the existing GeoPackage
            options.actionOnExistingFile = QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteLayer
    writer = QgsVectorFileWriter.create(path, fields, wkb, spec.crs,
                                        (project or QgsProject.instance()).transformContext(), options)
    error = writer.errorMessage() if writer.hasError() != QgsVectorFileWriter.WriterError.NoError else ""
    del writer
    if error:
        raise LayerError(f"Không tạo được file: {error}")
    uri = f"{path}|layername={spec.name}" if spec.storage == "gpkg" else path
    layer = QgsVectorLayer(uri, spec.name, "ogr")
    if not layer.isValid():
        raise LayerError(f"Không mở được lớp vừa tạo: {path}")
    return layer


def gpkg_layer_names(path: str) -> list[str]:
    from osgeo import ogr

    ds = ogr.Open(path)
    return [ds.GetLayer(i).GetName() for i in range(ds.GetLayerCount())] if ds is not None else []


def unique_name(base: str, project: QgsProject) -> str:
    existing = {layer.name() for layer in project.mapLayers().values()}
    name, n = base, 1
    while name in existing:
        n += 1
        name = f"{base} {n}"
    return name


class NewLayerDialog(QDialog):
    """Asks for the new layer; `layer` is set (not yet in the project) once it has been created."""

    COLUMNS = ("Tên trường", "Kiểu", "Độ dài", "Thập phân")

    def __init__(self, parent, geometry: Qgis.GeometryType, crs: QgsCoordinateReferenceSystem,
                 project: QgsProject | None = None):
        super().__init__(parent)
        self.project = project or QgsProject.instance()
        self.geometry = geometry
        self.layer: QgsVectorLayer | None = None
        label, _, _, icon = GEOMETRIES[geometry]
        self.setWindowTitle(f"Tạo lớp {label.lower()} mới")
        self.setWindowIcon(get_icon(icon))
        self.resize(600, 640)

        # --- general
        general = QGroupBox("Lớp", self)
        form = QFormLayout(general)
        self.name_edit = QLineEdit(unique_name(label, self.project), general)
        form.addRow("Tên lớp:", self.name_edit)
        form.addRow("Kiểu hình học:", QLabel(f"<b>{label}</b>", general))
        self.crs_widget = QgsProjectionSelectionWidget(general)
        self.crs_widget.setCrs(crs)
        form.addRow("Hệ tọa độ:", self.crs_widget)

        # --- storage
        storage = QGroupBox("Nơi lưu", self)
        sv = QVBoxLayout(storage)
        row = QHBoxLayout()
        self.storage_combo = QComboBox(storage)
        for key, (text, *_rest) in STORAGES.items():
            self.storage_combo.addItem(text, key)
        row.addWidget(QLabel("Định dạng:", storage))
        row.addWidget(self.storage_combo, 1)
        sv.addLayout(row)
        row = QHBoxLayout()
        self.path_edit = QLineEdit(storage)
        self.browse_btn = QPushButton("Chọn...", storage)
        row.addWidget(QLabel("File:", storage))
        row.addWidget(self.path_edit, 1)
        row.addWidget(self.browse_btn)
        self.path_row = QWidget(storage)
        self.path_row.setLayout(row)
        sv.addWidget(self.path_row)
        self.storage_note = QLabel(storage)
        self.storage_note.setWordWrap(True)
        self.storage_note.setStyleSheet("color: #555")
        sv.addWidget(self.storage_note)

        # --- fields
        fields_box = QGroupBox("Trường thuộc tính", self)
        fv = QVBoxLayout(fields_box)
        self.table = QTableWidget(0, len(self.COLUMNS), fields_box)
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in ((1, 130), (2, 80), (3, 80)):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(col, width)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setMinimumHeight(170)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().hide()
        fv.addWidget(self.table)
        row = QHBoxLayout()
        self.add_field_btn = QPushButton(get_icon("mActionNewAttribute.svg"), "Thêm trường", fields_box)
        self.remove_field_btn = QPushButton(get_icon("mActionDeleteAttribute.svg"), "Xóa trường", fields_box)
        row.addWidget(self.add_field_btn)
        row.addWidget(self.remove_field_btn)
        row.addStretch(1)
        fv.addLayout(row)

        self.start_drawing_chk = QCheckBox("Bật chỉnh sửa và vẽ ngay trên lớp mới", self)
        self.start_drawing_chk.setChecked(True)
        self.notice = QLabel(self)
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet("color: red")
        buttons = QDialogButtonBox(self)
        self.ok_btn = buttons.addButton("Tạo lớp", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("Hủy", QDialogButtonBox.ButtonRole.RejectRole)

        layout = QVBoxLayout(self)
        for w in (general, storage, fields_box, self.start_drawing_chk, self.notice, buttons):
            layout.addWidget(w)
        layout.setStretchFactor(fields_box, 1)

        self.add_field("ten", "string", 80)  # a name field to start with; removable
        self.storage_combo.currentIndexChanged.connect(self._storage_changed)
        self.name_edit.textEdited.connect(self._name_edited)
        self.browse_btn.clicked.connect(self._browse)
        self.add_field_btn.clicked.connect(lambda *_: self.add_field())
        self.remove_field_btn.clicked.connect(self.remove_selected_fields)
        buttons.accepted.connect(self.apply)
        buttons.rejected.connect(self.reject)
        self._path_from_user = False
        self._storage_changed()

    # ------------------------------------------------------------------ fields
    def add_field(self, name: str = "", kind: str = "string", length: int | None = None, precision: int | None = None):
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setCellWidget(r, 0, QLineEdit(name))
        combo = QComboBox()
        for key, (text, *_rest) in FIELD_TYPES.items():
            combo.addItem(text, key)
        combo.setCurrentIndex(combo.findData(kind))
        self.table.setCellWidget(r, 1, combo)
        length_spin, prec_spin = QSpinBox(), QSpinBox()
        length_spin.setRange(0, 254)
        prec_spin.setRange(0, 15)
        self.table.setCellWidget(r, 2, length_spin)
        self.table.setCellWidget(r, 3, prec_spin)

        def type_changed(*_, first=False):
            key = combo.currentData()
            _, _, default_len, default_prec, _ = FIELD_TYPES[key]
            if not first or length is None:
                length_spin.setValue(default_len)
            if not first or precision is None:
                prec_spin.setValue(default_prec)
            length_spin.setEnabled(key in ("string", "integer", "double"))
            prec_spin.setEnabled(key == "double")

        combo.currentIndexChanged.connect(type_changed)
        if length is not None:
            length_spin.setValue(length)
        if precision is not None:
            prec_spin.setValue(precision)
        type_changed(first=True)
        if not name:
            self.table.cellWidget(r, 0).setFocus()
        return r

    def remove_selected_fields(self, *_):
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        if not rows and self.table.rowCount():
            rows = [self.table.rowCount() - 1]
        for r in rows:
            self.table.removeRow(r)

    def field_specs(self) -> list[FieldSpec]:
        specs = []
        for r in range(self.table.rowCount()):
            specs.append(FieldSpec(self.table.cellWidget(r, 0).text().strip(), self.table.cellWidget(r, 1).currentData(),
                                   self.table.cellWidget(r, 2).value(), self.table.cellWidget(r, 3).value()))
        return specs

    # ----------------------------------------------------------------- storage
    def storage(self) -> str:
        return self.storage_combo.currentData()

    def set_storage(self, key: str):
        self.storage_combo.setCurrentIndex(self.storage_combo.findData(key))

    def _default_path(self) -> str:
        folder = settings().value("SaveVector/Dir", os.path.expanduser("~"))
        if self.storage() == "gpkg":
            current = self.path_edit.text().strip()
            if current.lower().endswith(".gpkg"):
                return current
            return os.path.join(folder, "du_lieu.gpkg")
        return os.path.join(folder, self._file_safe(self.name_edit.text()) + ".shp")

    @staticmethod
    def _file_safe(name: str) -> str:
        return re.sub(r'[\\/:*?"<>|]+', "_", name.strip()) or "lop_moi"

    def _storage_changed(self, *_):
        key = self.storage()
        self.path_row.setVisible(key != "memory")
        if key != "memory":
            current = self.path_edit.text().strip()
            self.path_edit.setText(with_extension(current, key) if current and self._path_from_user
                                   else self._default_path())
        self.storage_note.setText({
            "shp": f"Mỗi lớp là một bộ file .shp/.dbf/.shx/.prj; tên trường tối đa {SHP_NAME_MAX} ký tự.",
            "gpkg": "Một file .gpkg chứa được nhiều lớp: chọn file đã có để thêm lớp vào, tên lớp là tên bảng.",
            "memory": "Lớp chỉ nằm trong bộ nhớ, đóng phần mềm sẽ mất: dùng chuột phải → Export để lưu ra file.",
        }[key])

    def _name_edited(self, *_):
        if self.storage() == "shp" and not self._path_from_user:
            self.path_edit.setText(self._default_path())

    def _browse(self, *_):
        key = self.storage()
        text, _, _ext = STORAGES[key]
        start = self.path_edit.text().strip() or self._default_path()
        if key == "gpkg":  # an existing GeoPackage is fine (the layer is added to it)
            path, _ = QFileDialog.getSaveFileName(self, "Chọn file GeoPackage", start, text,
                                                  options=QFileDialog.Option.DontConfirmOverwrite)
        else:
            path, _ = QFileDialog.getSaveFileName(self, "Lưu lớp mới", start, text)
        if path:
            self._path_from_user = True
            self.path_edit.setText(with_extension(path, key))

    # ------------------------------------------------------------------- apply
    def spec(self) -> LayerSpec:
        return LayerSpec(self.name_edit.text().strip(), self.geometry, self.crs_widget.crs(), self.storage(),
                         with_extension(self.path_edit.text().strip(), self.storage()), self.field_specs())

    def apply(self) -> bool:
        spec = self.spec()
        try:
            validate(spec, self.project)
            if spec.storage == "shp" and os.path.exists(spec.path):
                answer = QMessageBox.question(self, self.windowTitle(),
                                              f"File {os.path.basename(spec.path)} đã có. Ghi đè?")
                if answer != QMessageBox.StandardButton.Yes:
                    return False
            if spec.storage == "gpkg" and os.path.exists(spec.path):
                if spec.name in gpkg_layer_names(spec.path):
                    answer = QMessageBox.question(self, self.windowTitle(),
                                                  f"GeoPackage đã có lớp \"{spec.name}\". Ghi đè lớp đó?")
                    if answer != QMessageBox.StandardButton.Yes:
                        return False
            self.layer = create_layer(spec, self.project)
        except LayerError as e:
            self.notice.setText(str(e))
            return False
        if spec.storage != "memory":
            settings().setValue("SaveVector/Dir", os.path.dirname(os.path.abspath(spec.path)))
        self.accept()
        return True

    def start_drawing(self) -> bool:
        return self.start_drawing_chk.isChecked()
