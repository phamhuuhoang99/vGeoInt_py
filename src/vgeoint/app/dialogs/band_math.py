"""Port of BandMathDialog.cpp."""

from qgis.analysis import QgsRasterCalcNode, QgsRasterCalculator, QgsRasterCalculatorEntry
from qgis.core import QgsFeedback, QgsProject, QgsRasterLayer, QgsRectangle
from qgis.PyQt.QtCore import QFileInfo, pyqtSignal
from qgis.PyQt.QtWidgets import QApplication, QComboBox, QDialog, QFileDialog, QGridLayout, QGroupBox, \
    QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from vgeoint.app.dialogs._feedback import notify_success
from vgeoint.app.dialogs.band_ratio_presets import PRESET_BY_KEY, PRESETS, ROLE_LABELS, build_expression, \
    guess_roles
from vgeoint.app.dialogs.image_concatenating import tif_path
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import get_icon, settings

Ui_BandMathDialog = load_ui_class("app", "BandMathDialog")


def _green(text: str) -> str:
    return f"<font color='green'>{text}</font>"


def _red(text: str) -> str:
    return f"<font color='red'>{text}</font>"


def output_grid(extent: QgsRectangle, layers: list[QgsRasterLayer]) -> tuple[int, int]:
    """Columns/rows covering `extent` at the finest pixel size of the input layers.

    The C++ app used extent width/height in map units as the pixel count, which upsampled metric
    rasters (10 m pixels -> 1 m) and produced ~0 columns for rasters in degrees.
    """
    res_x = min((l.rasterUnitsPerPixelX() for l in layers if l.rasterUnitsPerPixelX() > 0), default=1.0)
    res_y = min((l.rasterUnitsPerPixelY() for l in layers if l.rasterUnitsPerPixelY() > 0), default=1.0)
    return max(1, round(extent.width() / res_x)), max(1, round(extent.height() / res_y))


MAX_OUTPUT_PIXELS = 200_000_000  # ~800 MB of Float32: beyond, most likely layers far apart / wrong CRS

# QgsRasterCalculator.Result -> what to tell the user
RESULT_MESSAGES = {
    1: "Không tạo được file kết quả (thư mục không tồn tại, file đang mở hoặc không có quyền ghi?)",
    2: "Không đọc được ảnh đầu vào",
    3: "Đã hủy",
    4: "Biểu thức không hợp lệ",
    5: "Không đủ bộ nhớ (ảnh kết quả quá lớn)",
    6: "Kênh ảnh không tồn tại",
    7: "Lỗi khi tính (tên kênh sai hoặc phép tính không hợp lệ)",
    8: "Lỗi OpenCL",
}


def unique_layer_names(layers: list[QgsRasterLayer]) -> dict[str, str]:
    """layer id -> name used in the band references: two layers named alike (same file name in two
    folders) get "name", "name_2"... (the same "name@k1" for both made the result take an arbitrary one)."""
    used, names = set(), {}
    for layer in layers:
        name, n = layer.name(), 2
        while name in used:
            name, n = f"{layer.name()}_{n}", n + 1
        used.add(name)
        names[layer.id()] = name
    return names


# Button -> text inserted into the expression editor
_OPERATOR_BUTTONS = {
    "mPlusPushButton": " + ",
    "mMinusPushButton": " - ",
    "mMultiplyPushButton": " * ",
    "mDividePushButton": " / ",
    "mSqrtButton": " sqrt ( ",
    "mCosButton": " cos ( ",
    "mSinButton": " sin ( ",
    "mASinButton": " asin ( ",
    "mExpButton": " ^ ",
    "mLnButton": " ln ( ",
    "mLogButton": " log10 ( ",
    "mNotEqualButton": " != ",
    "mTanButton": " tan ( ",
    "mACosButton": " acos ( ",
    "mATanButton": " atan ( ",
    "mOpenBracketPushButton": " ( ",
    "mCloseBracketPushButton": " ) ",
    "mLessButton": " < ",
    "mGreaterButton": " > ",
    "mEqualButton": " = ",
    "mLesserEqualButton": " <= ",
    "mGreaterEqualButton": " >= ",
    "mAndButton": " AND ",
    "mOrButton": " OR ",
}


class BandMathDialog(QDialog, Ui_BandMathDialog):
    complete = pyqtSignal()

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent)
        self.setupUi(self)
        self.progressBar.hide()
        self.map_canvas = map_canvas
        self.layer_tree_view = layer_tree_view
        self.output_files: list[str] = []
        self._entries: list[QgsRasterCalculatorEntry] = []
        self._raster_layers: list[QgsRasterLayer] = []
        self._ref_names: dict[str, str] = {}

        self.okBtn.clicked.connect(self.apply)
        self.cancelBtn.clicked.connect(self.close)
        self.clearExpressionBtn.clicked.connect(self.expressionTder.clear)
        self.checkExpressionBtn.clicked.connect(self._check_expression_clicked)
        self.bandLswg.itemDoubleClicked.connect(
            lambda item, *_: self.expressionTder.insertPlainText(self.quote_band_entry(item.text()))
        )
        self.browseBtn.clicked.connect(self._browse)
        for button_name, text in _OPERATOR_BUTTONS.items():
            getattr(self, button_name).clicked.connect(lambda _=False, t=text: self.expressionTder.insertPlainText(t))

        self._build_presets()
        self.populate()

    # ------------------------------------------------------------- presets
    def _build_presets(self):
        """"Công thức chỉ số / tỷ số ảnh có sẵn" above the expression (not in the C++ app)."""
        box = QGroupBox("Công thức chỉ số / tỷ số ảnh có sẵn", self)
        grid = QGridLayout(box)
        self.presetCbx = QComboBox(box)
        for preset in PRESETS:
            self.presetCbx.addItem(preset.name, preset.key)
        self.presetLayerCbx = QComboBox(box)
        self.presetLayerCbx.setMinimumWidth(160)
        grid.addWidget(QLabel("Công thức:", box), 0, 0)
        grid.addWidget(self.presetCbx, 0, 1)
        grid.addWidget(QLabel("Ảnh:", box), 0, 2)
        grid.addWidget(self.presetLayerCbx, 0, 3)
        roles = QWidget(box)
        roles_layout = QGridLayout(roles)
        roles_layout.setContentsMargins(0, 0, 0, 0)
        self.role_boxes: dict[str, QComboBox] = {}
        self._role_widgets: dict[str, QWidget] = {}
        for i, (role, label) in enumerate(ROLE_LABELS.items()):
            cell = QWidget(roles)
            row = QHBoxLayout(cell)
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(QLabel(label + ":", cell))
            combo = QComboBox(cell)
            row.addWidget(combo, 1)
            roles_layout.addWidget(cell, i // 3, i % 3)
            self.role_boxes[role] = combo
            self._role_widgets[role] = cell
        grid.addWidget(roles, 1, 0, 1, 4)
        self.presetFormulaLbl = QLabel(box)
        self.presetFormulaLbl.setWordWrap(True)
        grid.addWidget(self.presetFormulaLbl, 2, 0, 1, 3)
        self.insertPresetBtn = QPushButton("Đưa vào biểu thức", box)
        grid.addWidget(self.insertPresetBtn, 2, 3)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        self.presetBox = box

        layout = self.gridLayout_4  # put the box between the band/operator lists and the expression
        layout.removeWidget(self.groupBox_3)
        column = QVBoxLayout()
        column.addWidget(box)
        column.addWidget(self.groupBox_3)
        layout.addLayout(column, 1, 0, 1, 2)

        self.presetCbx.currentIndexChanged.connect(self._preset_changed)
        self.presetLayerCbx.currentIndexChanged.connect(self._preset_layer_changed)
        self.insertPresetBtn.clicked.connect(self.insert_preset)

    def _preset(self):
        return PRESET_BY_KEY[self.presetCbx.currentData()]

    def _preset_layer(self) -> QgsRasterLayer | None:
        return QgsProject.instance().mapLayer(self.presetLayerCbx.currentData() or "")

    def _fill_preset_layers(self):
        current = self.presetLayerCbx.currentData()
        self.presetLayerCbx.blockSignals(True)
        self.presetLayerCbx.clear()
        for layer in dict.fromkeys(self._raster_layers):
            self.presetLayerCbx.addItem(self._ref_names[layer.id()], layer.id())
        active = self.layer_tree_view.currentLayer() if self.layer_tree_view is not None else None
        for wanted in (current, active.id() if active is not None else None):
            index = self.presetLayerCbx.findData(wanted)
            if index >= 0:
                self.presetLayerCbx.setCurrentIndex(index)
                break
        self.presetLayerCbx.blockSignals(False)
        self._preset_layer_changed()

    @staticmethod
    def band_descriptions(layer: QgsRasterLayer) -> list[str]:
        """GDAL band descriptions ("B04", "NIR"...), "" where there is none."""
        provider = layer.dataProvider()
        result = []
        for band in range(1, layer.bandCount() + 1):
            text = provider.bandDescription(band) if hasattr(provider, "bandDescription") else ""
            if not text:  # bandName(): "Band 1: B04" / "Band 1"
                name = layer.bandName(band)
                text = name.split(":", 1)[1].strip() if ":" in name else ""
            result.append(text)
        return result

    def _preset_layer_changed(self, *_):
        layer = self._preset_layer()
        descriptions = self.band_descriptions(layer) if layer is not None else []
        self._guessed = guess_roles(descriptions)
        for role, combo in self.role_boxes.items():
            combo.clear()
            for band, text in enumerate(descriptions, start=1):
                combo.addItem(f"k{band}" + (f" – {text}" if text else ""), band)
            default = self._guessed.get(role, {"a": 1, "b": min(2, len(descriptions))}.get(role, 1))
            combo.setCurrentIndex(max(0, default - 1))
        self._preset_changed()

    def _preset_changed(self, *_):
        preset = self._preset()
        for role, cell in self._role_widgets.items():
            cell.setVisible(role in preset.roles)
        text = f"<b>{preset.formula()}</b>"
        if preset.note:
            text += f"<br>{preset.note}"
        unknown = [ROLE_LABELS[r] for r in preset.roles if r not in "ab" and r not in getattr(self, "_guessed", {})]
        if unknown and self._preset_layer() is not None:
            text += "<br>" + _red("Chưa nhận ra kênh " + ", ".join(unknown) + " từ tên kênh: hãy chọn lại cho đúng.")
        self.presetFormulaLbl.setText(text)

    def insert_preset(self, *_) -> bool:
        layer = self._preset_layer()
        if layer is None:
            self._fail("Chưa có ảnh raster trong dự án")
            return False
        preset = self._preset()
        name = self._ref_names[layer.id()]
        refs = {role: f"{name}@k{self.role_boxes[role].currentData()}" for role in preset.roles}
        self.expressionTder.setPlainText(build_expression(preset, refs))
        if not self.outputLedr.text().strip():
            source = QFileInfo(layer.source().split("|")[0])
            if source.exists():
                self.outputLedr.setText(f"{source.absolutePath()}/{source.completeBaseName()}_{preset.key.upper()}.tif")
        self.noticeLbl.setText(_green(f"Đã đưa công thức {preset.name.split(' – ')[0]} vào biểu thức"))
        return True

    # BPluginInterface
    def name(self) -> str:
        return "R_BandMathPlugin"

    def vn_name(self) -> str:
        return "Tính toán trên ảnh"

    def get_icon(self):
        return get_icon("BandMath.svg")

    def auto_add_output_files(self) -> bool:
        return self.autoAddOutputChbx.isChecked()

    def populate(self):
        """BandMathDialog::show(): list every band of the project's GDAL raster layers."""
        self._entries.clear()
        self.bandLswg.clear()
        self._raster_layers.clear()
        layers = QgsProject.instance().mapLayers()
        rasters = [layers[layer_id] for layer_id in sorted(layers)  # QMap iterates in key order
                   if isinstance(layers[layer_id], QgsRasterLayer) and layers[layer_id].dataProvider()
                   and layers[layer_id].dataProvider().name() == "gdal"]
        names = unique_layer_names(rasters)
        self._ref_names = names
        for rlayer in rasters:
            for i in range(rlayer.bandCount()):
                entry = QgsRasterCalculatorEntry()
                entry.raster = rlayer
                entry.bandNumber = i + 1
                entry.ref = f"{names[rlayer.id()]}@k{i + 1}"
                self._entries.append(entry)
                self.bandLswg.addItem(entry.ref)
                self._raster_layers.append(rlayer)
        if hasattr(self, "presetLayerCbx"):
            self._fill_preset_layers()

    def _browse(self, *_):
        s = settings()
        default_dir = QApplication.applicationDirPath()
        dir_ = s.value("SaveImage/Dir", default_dir)

        store_dir = ""
        file_name, _ = QFileDialog.getSaveFileName(self, "Lưu ảnh kết quả", dir_, "GeoTIFF (*.tif *.tiff)")
        if file_name:
            file_name = tif_path(file_name)
            store_dir = QFileInfo(file_name).dir().path()
            self.outputLedr.setText(file_name)

        if store_dir and store_dir != dir_:
            s.setValue("SaveImage/Dir", store_dir)

    def _check_expression_clicked(self, *_):
        if self.check_expression():
            self.noticeLbl.setText(_green("Biểu thức hợp lệ"))
        else:
            self.noticeLbl.setText(_red("Biểu thức không hợp lệ"))

    def _on_progress(self, value: float):
        ivalue = int(value)
        if ivalue != self.progressBar.value():
            self.progressBar.setValue(ivalue)
        if ivalue == 100:
            self.progressBar.hide()

    def _fail(self, text: str):
        self.noticeLbl.setText(_red(text))
        QApplication.beep()

    def apply(self, *_):
        output = self.outputLedr.text().strip()
        if output == "":
            return self._fail("Chưa đặt file kết quả")
        output = tif_path(output)  # always a GeoTIFF (the calculator writes GTiff)
        self.outputLedr.setText(output)

        expression = self.expressionTder.toPlainText()
        node = QgsRasterCalcNode.parseRasterCalcString(expression, "")
        if node is None:
            return self._fail("Biểu thức không hợp lệ")

        # The bands the expression really uses (the C++ tested `ref in expression`: "zz@k1" also took
        # "z@k1", "a@k1" also "a@k10", pulling other layers' extents into the result).
        refs = list(dict.fromkeys(node.cleanRasterReferences()))
        if not refs:
            return self._fail("Biểu thức phải dùng ít nhất một kênh ảnh (bấm đúp vào kênh trong danh sách)")
        by_ref = {entry.ref: (entry, layer) for entry, layer in zip(self._entries, self._raster_layers)}
        unknown = [ref for ref in refs if ref not in by_ref]
        if unknown:
            return self._fail("Không có kênh " + ", ".join(f'"{r}"' for r in unknown) + " (chọn trong danh sách)")
        entries = [by_ref[ref][0] for ref in refs]
        layers = list({id(by_ref[ref][1]): by_ref[ref][1] for ref in refs}.values())

        crs = layers[0].crs()
        others = [lyr for lyr in layers[1:] if lyr.crs() != crs]
        if others:
            return self._fail(
                f"Các ảnh không cùng hệ tọa độ: {layers[0].name()} ({crs.authid() or crs.description()}) và "
                f"{others[0].name()} ({others[0].crs().authid() or others[0].crs().description()})")

        extent = QgsRectangle(layers[0].extent())
        for layer in layers[1:]:
            extent.combineExtentWith(layer.extent())
        columns, rows = output_grid(extent, layers)
        if columns * rows > MAX_OUTPUT_PIXELS:
            return self._fail(
                f"Ảnh kết quả quá lớn ({columns:,} × {rows:,} điểm ảnh): các ảnh nằm quá xa nhau "
                f"hoặc độ phân giải chênh lệch lớn")

        feedback = QgsFeedback(self)
        feedback.progressChanged.connect(self._on_progress)
        self.progressBar.show()
        self.progressBar.setValue(0)

        calculator = QgsRasterCalculator(
            expression,
            output,
            "GTiff",
            extent,
            crs,
            columns,
            rows,
            entries,
            QgsProject.instance().transformContext(),
        )
        result = calculator.processCalculation(feedback)
        self.progressBar.hide()
        if result == QgsRasterCalculator.Result.Success:
            self.output_files = [output]
            # The "auto add" checkbox is handled by MainController via the `complete` signal.
            notify_success(self.vn_name(), "Tính toán trên ảnh đã hoàn thành", output)
            QApplication.beep()
            self.complete.emit()
            self.close()
        else:
            code = int(result.value)
            detail = calculator.lastError() if hasattr(calculator, "lastError") else ""
            self._fail(f"Xảy ra lỗi: {RESULT_MESSAGES.get(code, f'mã {code}')}" + (f" ({detail})" if detail else ""))

    @staticmethod
    def quote_band_entry(layer_name: str) -> str:
        return '"' + layer_name.replace('"', '\\"') + '"'

    def check_expression(self) -> bool:
        return QgsRasterCalcNode.parseRasterCalcString(self.expressionTder.toPlainText(), "") is not None
