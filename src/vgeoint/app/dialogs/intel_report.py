"""Lập báo cáo tin: a report (DOCX, PDF) and its map sheet (PNG) from the detection layers. Not in the C++ app.

The content is made by vgeoint.app.intel_report. The dialog is not modal: the map can be moved while it is open, and
the list of targets follows the layers added to / removed from the project.
"""

import os
from dataclasses import replace
from pathlib import Path

from qgis.core import QgsCoordinateTransform, QgsCsException, QgsProject, QgsRasterLayer, QgsRectangle
from qgis.PyQt.QtCore import QDate, QDir, Qt
from qgis.PyQt.QtGui import QPixmap
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from vgeoint.app import intel_report as rep
from vgeoint.app import report_sections
from vgeoint.app.dialogs._feedback import notify_success
from vgeoint.common.minimize import add_minimize_button
from vgeoint.common.utils import get_icon, settings

TITLE = "Lập báo cáo tin"
SETTINGS_GROUP = "IntelReport"
SECRECY_LEVELS = ("", "MẬT", "TỐI MẬT", "TUYỆT MẬT")
COL_TYPE, COL_LAT, COL_LON, COL_CONF, COL_NOTE = range(5)
HEADERS = ["Loại", "Vĩ độ", "Kinh độ", "Độ tin cậy", "Ghi chú"]


def open_section_report(parent, map_canvas, keys: list[str], template: str = "terrain", sections=()):
    """The report on results of the terrain tools alone, from the button of such a tool. `sections`: not on the map."""
    from vgeoint.app.dialogs._input_notes import add_input_note

    dialog = IntelReportDialog(parent, map_canvas, None)
    add_input_note(dialog)
    add_minimize_button(dialog)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    dialog.extra_sections = list(sections)
    dialog.prefill_sections(keys, template)
    dialog.show()
    return dialog


class IntelReportDialog(QDialog):
    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent)
        self.map_canvas = map_canvas
        self.setWindowTitle(TITLE)
        self.setWindowIcon(get_icon("mIconReport.svg"))
        self.resize(1080, 700)
        self.targets: list[rep.Target] = []
        # What the user changed, by target key: kept when the list is read again from the layers
        self._types: dict[tuple, str] = {}
        self._notes: dict[tuple, str] = {}
        self._excluded: set[tuple] = set()
        self._layer_checks: dict[str, bool] = {}
        self._section_checks: dict[str, bool] = {}
        self.extra_sections: list[report_sections.Section] = []  # Báo cáo tổng hợp nhiều khu vực
        self._loading = False
        self.timeline: list[list[str]] = []  # from Giám sát biển
        self.timeline_note = ""
        self._build_ui()
        self._load_settings()
        self.reload_layers()
        project = QgsProject.instance()
        project.layersAdded.connect(self.reload_layers)
        project.layersRemoved.connect(self.reload_layers)
        self.finished.connect(self._disconnect)

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        self.layer_list = QListWidget(self)
        self.layer_list.setMaximumHeight(110)
        self.layer_list.itemChanged.connect(self._layer_checked)
        layers_box = QGroupBox("Lớp kết quả phát hiện", self)
        QVBoxLayout(layers_box).addWidget(self.layer_list)

        self.section_list = QListWidget(self)
        self.section_list.setMaximumHeight(90)
        self.section_list.itemChanged.connect(self._section_checked)
        self.sections_box = QGroupBox("Các phần khác đưa vào báo cáo", self)
        QVBoxLayout(self.sections_box).addWidget(self.section_list)

        self.table = QTableWidget(0, len(HEADERS), self)
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_NOTE, QHeaderView.ResizeMode.Stretch)
        self.table.itemChanged.connect(self._cell_changed)
        self.count_label = QLabel(self)
        self.count_label.setWordWrap(True)
        self.type_btn = QPushButton("Đổi loại các dòng đã chọn...", self)
        self.type_btn.setAutoDefault(False)
        self.type_btn.clicked.connect(self.change_types)
        targets_box = QGroupBox("Danh sách mục tiêu (bỏ dấu tích để không đưa vào báo cáo)", self)
        v = QVBoxLayout(targets_box)
        v.addWidget(self.table)
        row = QHBoxLayout()
        row.addWidget(self.count_label, 1)
        row.addWidget(self.type_btn)
        v.addLayout(row)

        self.template_combo = QComboBox(self)
        for key, template in rep.TEMPLATES.items():
            self.template_combo.addItem(template.label, key)
        self.template_combo.currentIndexChanged.connect(self._update_count)
        self.secrecy_combo = QComboBox(self)
        for level in SECRECY_LEVELS:
            self.secrecy_combo.addItem(level or "(Không ghi)", level)
        self.parent_agency_edit = QLineEdit(self)
        self.agency_edit = QLineEdit(self)
        self.number_edit = QLineEdit(self)
        self.number_edit.setPlaceholderText("ví dụ 01/BC-ĐH")
        self.place_edit = QLineEdit(self)
        self.day_edit = QDateEdit(QDate.currentDate(), self)
        self.day_edit.setDisplayFormat("dd/MM/yyyy")
        self.day_edit.setCalendarPopup(True)
        general_box = QGroupBox("Thông tin báo cáo", self)
        form = QFormLayout(general_box)
        form.addRow("Mẫu báo cáo:", self.template_combo)
        form.addRow("Độ mật:", self.secrecy_combo)
        form.addRow("Cơ quan cấp trên:", self.parent_agency_edit)
        form.addRow("Cơ quan phân tích:", self.agency_edit)
        form.addRow("Số báo cáo:", self.number_edit)
        form.addRow("Địa danh:", self.place_edit)
        form.addRow("Ngày báo cáo:", self.day_edit)

        self.area_edit = QLineEdit(self)
        self.area_edit.setPlaceholderText("tên khu vực, dùng làm tiêu đề tờ bản đồ")
        self.image_combo = QComboBox(self)
        self.image_combo.currentIndexChanged.connect(self._image_changed)
        self.source_edit = QLineEdit(self)
        self.image_date_edit = QLineEdit(self)
        self.image_date_edit.setPlaceholderText("dd/mm/yyyy")
        self.extent_combo = QComboBox(self)
        self.extent_combo.addItem("Toàn bộ ảnh", "image")
        self.extent_combo.addItem("Vùng có mục tiêu", "targets")
        self.extent_combo.addItem("Khung nhìn bản đồ hiện tại", "view")
        self.number_check = QCheckBox("Đánh số mục tiêu trên bản đồ (theo STT trong bảng)", self)
        self.number_check.setChecked(True)
        self.timeline_check = QCheckBox("Kèm bảng diễn biến trong thời gian giám sát", self)
        self.timeline_check.setChecked(True)
        self.timeline_check.hide()
        self.assessment_edit = QPlainTextEdit(self)
        self.assessment_edit.setPlaceholderText("Không bắt buộc. Để trống thì báo cáo không có mục này.")
        self.assessment_edit.setMaximumHeight(80)
        image_box = QGroupBox("Khu vực và ảnh", self)
        form = QFormLayout(image_box)
        form.addRow("Khu vực trinh sát:", self.area_edit)
        form.addRow("Lớp ảnh:", self.image_combo)
        form.addRow("Nguồn dữ liệu:", self.source_edit)
        form.addRow("Ngày chụp ảnh:", self.image_date_edit)
        form.addRow("Phạm vi tờ bản đồ:", self.extent_combo)
        form.addRow("", self.number_check)
        form.addRow("", self.timeline_check)
        form.addRow("Nhận định, kiến nghị:", self.assessment_edit)

        self.folder_edit = QLineEdit(self)
        browse = QPushButton("Duyệt", self)
        browse.setAutoDefault(False)
        browse.clicked.connect(self._browse)
        self.name_edit = QLineEdit(self)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(browse)
        self.format_checks = {key: QCheckBox(label, self) for key, label in (
            ("docx", "Word (.docx)"), ("pdf", "PDF (.pdf)"), ("png", "Tờ bản đồ (.png)"))}
        format_row = QHBoxLayout()
        for check in self.format_checks.values():
            check.setChecked(True)
            format_row.addWidget(check)
        format_row.addStretch(1)
        output_box = QGroupBox("Kết quả", self)
        form = QFormLayout(output_box)
        form.addRow("Thư mục lưu:", folder_row)
        form.addRow("Tên file:", self.name_edit)
        form.addRow("Định dạng:", format_row)

        self.preview_btn = QPushButton("Xem trước", self)
        self.preview_btn.setAutoDefault(False)
        self.preview_btn.clicked.connect(self.preview)
        self.export_btn = QPushButton("▶ Xuất báo cáo", self)
        self.export_btn.setDefault(True)
        self.export_btn.clicked.connect(self._export_clicked)
        close_btn = QPushButton("Đóng", self)
        close_btn.setAutoDefault(False)
        close_btn.clicked.connect(self.close)

        left = QWidget(self)
        v = QVBoxLayout(left)
        v.setContentsMargins(0, 0, 0, 0)
        for box in (general_box, image_box, output_box):
            v.addWidget(box)
        v.addStretch(1)
        columns = QHBoxLayout()
        columns.addWidget(left, 4)
        right = QVBoxLayout()
        right.addWidget(self.sections_box)
        right.addWidget(layers_box)
        right.addWidget(targets_box, 1)
        columns.addLayout(right, 6)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        for button in (self.preview_btn, self.export_btn, close_btn):
            buttons.addWidget(button)
        main = QVBoxLayout(self)
        main.addLayout(columns, 1)
        main.addLayout(buttons)

    # --------------------------------------------------------------- settings
    def _load_settings(self):
        s = settings()

        def value(key, default=""):
            return s.value(f"{SETTINGS_GROUP}/{key}", default) or ""

        self.parent_agency_edit.setText(value("ParentAgency", "Cục Tác chiến"))
        self.agency_edit.setText(value("Agency", "Phòng Địa hình quân sự"))
        self.place_edit.setText(value("Place", "Hà Nội"))
        self.template_combo.setCurrentIndex(max(0, self.template_combo.findData(value("Template", "sea"))))
        self.folder_edit.setText(QDir.toNativeSeparators(value("Folder", QDir.homePath())))
        self.name_edit.setText(f"BaoCaoTin_{QDate.currentDate().toString('yyyyMMdd')}")

    def _save_settings(self):
        # Not the secrecy level: it is decided for each report
        s = settings()
        for key, text in (("ParentAgency", self.parent_agency_edit.text()), ("Agency", self.agency_edit.text()),
                          ("Place", self.place_edit.text()), ("Template", self.template_combo.currentData()),
                          ("Folder", self.folder_edit.text())):
            if text in ("terrain", "compare", "regions", "yearly", "accuracy", "targets", "bases", "infrastructure", "impact"):  # by the button of a tool
                continue
            s.setValue(f"{SETTINGS_GROUP}/{key}", text)

    def _disconnect(self, *_):
        project = QgsProject.instance()
        for signal in (project.layersAdded, project.layersRemoved):
            try:
                signal.disconnect(self.reload_layers)
            except TypeError:  # already disconnected
                pass

    def closeEvent(self, event):
        self._disconnect()  # close() of a dialog that was never shown does not emit finished
        super().closeEvent(event)

    # ----------------------------------------------------------------- layers
    @staticmethod
    def _project_layers() -> list:
        """Layers in the order of the layer panel."""
        return [n.layer() for n in QgsProject.instance().layerTreeRoot().findLayers() if n.layer() is not None]

    def reload_layers(self, *_):
        layers = self._project_layers()
        # layersAdded comes before the layer enters the layer tree
        layers += [lyr for lyr in QgsProject.instance().mapLayers().values() if lyr not in layers]
        self._loading = True
        self.layer_list.clear()
        for layer in layers:
            if not rep.can_report(layer) or report_sections.of_a_tool(layer):
                continue
            count = layer.featureCount()
            if count < 0:  # SQLite can fail to count when several layers of the same GeoPackage are open
                count = sum(1 for _ in layer.getFeatures())
            item = QListWidgetItem(f"{layer.name()} ({count})")
            item.setData(Qt.ItemDataRole.UserRole, layer.id())
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            checked = self._layer_checks.get(layer.id(), rep.is_detection_layer(layer))
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self.layer_list.addItem(item)
        self.section_list.clear()
        for section in self.all_sections():
            item = QListWidgetItem(section.name)
            item.setData(Qt.ItemDataRole.UserRole, section.key)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if self._section_checks.get(section.key, True) else Qt.CheckState.Unchecked)
            self.section_list.addItem(item)
        self.sections_box.setVisible(self.section_list.count() > 0)
        self._loading = False

        current = self.image_combo.currentData()
        self.image_combo.blockSignals(True)
        self.image_combo.clear()
        for layer in layers:
            if isinstance(layer, QgsRasterLayer) and layer.isValid() \
                    and os.path.isfile(layer.source().split("|")[0]) and not report_sections.of_a_tool(layer):
                self.image_combo.addItem(layer.name(), layer.id())
        self.image_combo.addItem("(Không có)", "")
        self.image_combo.setCurrentIndex(max(0, self.image_combo.findData(current) if current else 0))
        self.image_combo.blockSignals(False)
        if self.image_combo.currentData() != current:
            self._image_changed()
        self.reload_targets()

    def prefill(self, image, targets, source: str, image_date: str, area: str, timeline: list[list[str]],
                timeline_note: str = "", template: str = "sea", assessment: str = ""):
        """Report on one image of Giám sát biển / ngập lụt / Vùng cảnh báo (`image` None: no image): only the layer
        `targets` is ticked."""
        for i in range(self.layer_list.count()):
            layer_id = self.layer_list.item(i).data(Qt.ItemDataRole.UserRole)
            self._layer_checks[layer_id] = layer_id == targets.id()
        self.reload_layers()
        self.template_combo.setCurrentIndex(self.template_combo.findData(template))
        self.image_combo.setCurrentIndex(self.image_combo.findData(image.id() if image is not None else ""))
        self.source_edit.setText(source)
        self.image_date_edit.setText(image_date)
        self.area_edit.setText(area)
        self.timeline, self.timeline_note = timeline, timeline_note
        self.timeline_check.setVisible(bool(timeline))
        if assessment:
            self.assessment_edit.setPlainText(assessment)

    def prefill_sections(self, keys: list[str], template: str = "terrain"):
        """Only these results of the terrain tools, no detected targets."""
        for i in range(self.layer_list.count()):
            self._layer_checks[self.layer_list.item(i).data(Qt.ItemDataRole.UserRole)] = False
        for section in self.all_sections():
            self._section_checks[section.key] = section.key in keys
        self.reload_layers()
        self.template_combo.setCurrentIndex(self.template_combo.findData(template))

    def _section_checked(self, item: QListWidgetItem, *_):
        if not self._loading:
            self._section_checks[item.data(Qt.ItemDataRole.UserRole)] = item.checkState() == Qt.CheckState.Checked
            self._update_count()

    def all_sections(self) -> list[report_sections.Section]:
        return self.extra_sections + report_sections.on_map()

    def checked_sections(self) -> list[report_sections.Section]:
        """Read again from the map: the tools may have gone on since."""
        return [s for s in self.all_sections() if self._section_checks.get(s.key, True)]

    def _layer_checked(self, item: QListWidgetItem, *_):
        if self._loading:
            return
        self._layer_checks[item.data(Qt.ItemDataRole.UserRole)] = item.checkState() == Qt.CheckState.Checked
        self.reload_targets()

    def checked_layers(self) -> list:
        project = QgsProject.instance()
        items = [self.layer_list.item(i) for i in range(self.layer_list.count())]
        layers = [project.mapLayer(i.data(Qt.ItemDataRole.UserRole)) for i in items
                  if i.checkState() == Qt.CheckState.Checked]
        return [layer for layer in layers if layer is not None]

    def image_layer(self) -> QgsRasterLayer | None:
        return QgsProject.instance().mapLayer(self.image_combo.currentData() or "")

    def _image_changed(self, *_):
        layer = self.image_layer()
        self.source_edit.setText(rep.image_source(layer) if layer else "")
        self.image_date_edit.setText(rep.image_date(Path(layer.source().split("|")[0]).name) if layer else "")

    # ---------------------------------------------------------------- targets
    def reload_targets(self):
        self.targets = [t for layer in self.checked_layers() for t in rep.read_targets(layer)]
        self._loading = True
        self.table.setRowCount(len(self.targets))
        for row, target in enumerate(self.targets):
            confidence = "" if target.confidence is None else f"{target.confidence * 100:.0f}%"
            values = [self._types.get(target.key, target.type), *target.position, confidence,
                      self._notes.get(target.key, target.note)]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                if column in (COL_TYPE, COL_NOTE):
                    flags |= Qt.ItemFlag.ItemIsEditable
                if column == COL_TYPE:
                    flags |= Qt.ItemFlag.ItemIsUserCheckable
                item.setFlags(flags)
                if column == COL_TYPE:
                    item.setCheckState(Qt.CheckState.Unchecked if target.key in self._excluded else
                                       Qt.CheckState.Checked)
                self.table.setItem(row, column, item)
        self._loading = False
        self._update_count()

    def _cell_changed(self, item: QTableWidgetItem, *_):
        if self._loading:
            return
        key = self.targets[item.row()].key
        if item.column() == COL_NOTE:
            self._notes[key] = item.text().strip()
        elif item.column() == COL_TYPE:
            self._types[key] = item.text().strip() or self.targets[item.row()].type
            if item.checkState() == Qt.CheckState.Checked:
                self._excluded.discard(key)
            else:
                self._excluded.add(key)
        self._update_count()

    def change_types(self, *_):
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        if not rows:
            QMessageBox.information(self, TITLE, "Hãy chọn các dòng cần đổi loại trong danh sách mục tiêu.")
            return
        text, ok = QInputDialog.getText(self, TITLE, f"Loại của {len(rows)} dòng đã chọn:",
                                        text=self.table.item(rows[0], COL_TYPE).text())
        if ok and text.strip():
            for row in rows:
                self.table.item(row, COL_TYPE).setText(text.strip())

    def report_targets(self) -> list[rep.Target]:
        """The ticked targets with the user's corrections, in the order of the list."""
        return [replace(t, type=self._types.get(t.key, t.type), note=self._notes.get(t.key, t.note))
                for t in self.targets if t.key not in self._excluded]

    def _update_count(self, *_):
        sections = self.checked_sections()
        report = rep.Report(template=self.template_combo.currentData(), targets=self.report_targets(), sections=sections,
                            detection=bool(self.checked_layers()) or not sections)
        self.count_label.setText(rep.summary(report))
        for widget in (self.table, self.type_btn, self.image_combo, self.source_edit, self.image_date_edit, self.extent_combo,
                       self.number_check):  # they are about the detected targets
            widget.setEnabled(report.detection)

    # ----------------------------------------------------------------- report
    def _targets_extent(self, targets, crs) -> QgsRectangle:
        extent = QgsRectangle()
        for t in targets:
            box = t.geometry.boundingBox()
            if t.crs.isValid() and crs.isValid() and t.crs != crs:
                try:
                    box = QgsCoordinateTransform(t.crs, crs, QgsProject.instance()).transformBoundingBox(box)
                except QgsCsException:
                    continue
            if extent.isNull():
                extent = QgsRectangle(box)
            else:
                extent.combineExtentWith(box)
        if extent.isNull():
            return extent
        # room around the targets; a single point still gets a map
        margin = max(extent.width(), extent.height()) * 0.12
        if margin == 0:
            margin = 0.005 if crs.isGeographic() else 500
        return extent.buffered(margin)

    def map_extent(self, targets, crs) -> QgsRectangle:
        mode = self.extent_combo.currentData()
        image = self.image_layer()
        if mode == "image" and image is not None:
            if image.crs().isValid() and crs.isValid() and image.crs() != crs:
                transform = QgsCoordinateTransform(image.crs(), crs, QgsProject.instance())
                return transform.transformBoundingBox(image.extent())
            return image.extent()
        if mode != "view" and targets:
            return self._targets_extent(targets, crs)
        return self.map_canvas.extent()

    def background_layers(self) -> list:
        """What is visible on the map, without the detection layers (the report draws its own targets) and the
        online basemaps (view only: their terms do not allow saving the imagery)."""
        checked = {layer.id() for layer in self.checked_layers()}
        layers = [lyr for lyr in self.map_canvas.layers()
                  if lyr.id() not in checked and not lyr.customProperty("vgeoint/basemap")]
        image = self.image_layer()
        if image is not None and image not in layers:
            layers.append(image)
        return layers

    def make_report(self):
        """(report, map sheet or None without detected targets); None after a message when something is missing."""
        sections, detection = self.checked_sections(), bool(self.checked_layers())
        if not detection and not sections:
            QMessageBox.warning(self, TITLE, "Chưa chọn lớp kết quả phát hiện hoặc kết quả địa hình nào.")
            return None
        targets = self.report_targets()
        crs = self.map_canvas.mapSettings().destinationCrs()
        try:
            extent = self.map_extent(targets, crs) if detection else QgsRectangle()
        except QgsCsException:
            extent = QgsRectangle()
        if detection and (extent.isEmpty() or not extent.isFinite()):
            QMessageBox.warning(self, TITLE, "Không xác định được phạm vi tờ bản đồ. Hãy chọn phạm vi khác.")
            return None
        day = self.day_edit.date()
        # An image without georeferencing is shown in a stand-in CRS: its extent is not a place on Earth
        geographic = all(t.kind == "geo" for t in targets) and not any(
            layer.customProperty(rep.PIXEL_PROPERTY) for layer in self.checked_layers())
        report = rep.Report(
            template=self.template_combo.currentData(), secrecy=self.secrecy_combo.currentData(),
            parent_agency=self.parent_agency_edit.text().strip(), agency=self.agency_edit.text().strip(),
            number=self.number_edit.text().strip(), place=self.place_edit.text().strip(), day=day.toPyDate(),
            area=self.area_edit.text().strip(), source=self.source_edit.text().strip(),
            image_date=self.image_date_edit.text().strip(),
            extent_text=rep.extent_text(extent, crs) if geographic and detection else "",
            assessment=self.assessment_edit.toPlainText(), targets=targets,
            timeline=self.timeline if self.timeline_check.isChecked() else [],
            timeline_note=self.timeline_note, sections=sections, detection=detection)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            sheet = rep.render_sheet(report, self.background_layers(), extent, crs, self.number_check.isChecked()) \
                if detection else None
            for section in sections:
                report_sections.draw(section, [f"Nguồn: {section.source}"] + rep.agency_lines(report))
        finally:
            QApplication.restoreOverrideCursor()
        return report, sheet

    def preview(self, *_):
        made = self.make_report()
        if made is None:
            return None
        dialog = add_minimize_button(QDialog(self))
        dialog.setWindowTitle("Xem trước báo cáo tin")
        dialog.resize(960, 800)
        pages = QWidget(dialog)
        column = QVBoxLayout(pages)
        column.setSpacing(12)
        for image in rep.page_images(*made):
            page = QLabel(pages)
            page.setPixmap(QPixmap.fromImage(image))
            column.addWidget(page, 0, Qt.AlignmentFlag.AlignHCenter)
        scroll = QScrollArea(dialog)
        scroll.setWidgetResizable(True)
        scroll.setWidget(pages)
        QVBoxLayout(dialog).addWidget(scroll)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.show()
        return dialog

    # ----------------------------------------------------------------- output
    def _browse(self, *_):
        folder = QFileDialog.getExistingDirectory(self, "Thư mục lưu báo cáo", self.folder_edit.text())
        if folder:
            self.folder_edit.setText(QDir.toNativeSeparators(folder))

    def output_paths(self) -> dict[str, Path]:
        base = Path(self.folder_edit.text().strip()) / self.name_edit.text().strip()
        endings = {"docx": ".docx", "pdf": ".pdf", "png": "_bando.png"}
        paths = {key: base.with_name(base.name + endings[key])
                 for key, check in self.format_checks.items() if check.isChecked()}
        if "png" in paths:  # one picture for each map
            maps = bool(self.checked_layers()) + sum("profile" not in f for s in self.checked_sections() for f in s.figures)
            paths |= {f"png{i}": base.with_name(f"{base.name}_bando_{i}.png") for i in range(2, maps + 1)}
        return paths

    def _export_clicked(self, *_):
        self.export_report()

    def export_report(self) -> list[Path]:
        name = self.name_edit.text().strip()
        if not self.folder_edit.text().strip() or not name:
            QMessageBox.warning(self, TITLE, "Chưa nhập thư mục lưu hoặc tên file.")
            return []
        if any(c in name for c in '\\/:*?"<>|'):
            QMessageBox.warning(self, TITLE, 'Tên file không được chứa các ký tự \\ / : * ? " < > |')
            return []
        paths = self.output_paths()
        if not paths:
            QMessageBox.warning(self, TITLE, "Chưa chọn định dạng nào.")
            return []
        existing = [p.name for p in paths.values() if p.exists()]
        if existing and QMessageBox.question(
                self, TITLE, "Đã có file trong thư mục lưu:\n" + "\n".join(existing) + "\n\nGhi đè?"
        ) != QMessageBox.StandardButton.Yes:
            return []
        made = self.make_report()
        if made is None:
            return []
        report, sheet = made
        maps = [] if sheet is None else [sheet]
        maps += [image for s in report.sections for f, (_, image) in zip(s.figures, s.images) if "profile" not in f]
        path = None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        error = ""
        try:
            next(iter(paths.values())).parent.mkdir(parents=True, exist_ok=True)
            for key, path in paths.items():
                if key == "docx":
                    rep.write_docx(str(path), report, sheet)
                elif key == "pdf":
                    rep.write_pdf(str(path), report, sheet)
                else:
                    path.write_bytes(rep.png_bytes(maps[int(key.removeprefix("png") or 1) - 1]))
        except PermissionError:
            error = f"Không ghi được {path or self.folder_edit.text()}.\nFile đang mở ở chương trình khác (Word, trình " \
                    "đọc PDF) hoặc thư mục không cho phép ghi."
        except (OSError, RuntimeError) as e:
            error = f"Không ghi được báo cáo: {e}"
        finally:
            QApplication.restoreOverrideCursor()
        if error:
            QMessageBox.critical(self, TITLE, error)
            return []
        self._save_settings()
        first = next(iter(paths.values()))
        kinds = ", ".join(key.upper() for key, check in self.format_checks.items() if check.isChecked())
        notify_success(TITLE, f"Đã xuất báo cáo ({kinds}), {rep.summary(report).lower()}", str(first))
        QMessageBox.information(self, TITLE, "Đã xuất báo cáo:\n" + "\n".join(
            QDir.toNativeSeparators(str(p)) for p in paths.values()))
        return list(paths.values())
