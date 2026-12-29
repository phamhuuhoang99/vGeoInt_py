"""Vùng cảnh báo: zones drawn on the map, and the ships or vehicles that are in, enter or leave them. Not in the C++ app.

Two steps: the result to look at (the runs of Giám sát biển are listed, the newest is chosen), whose image and objects
appear on the map; and the zone. What is in it is said at once, by vgeoint.app.alert_zones. The layers are kept in
memory; files are written on request. The zones are kept from one session to the next.
"""

import json
import tempfile
from pathlib import Path

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsFeature,
    QgsFeatureRequest,
    QgsFillSymbol,
    QgsGeometry,
    QgsLayerTreeLayer,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsRuleBasedRenderer,
    QgsSingleSymbolRenderer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QDateTime, QDir, QPoint, Qt, QTimer
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from vgeoint.app import alert_zones as az
from vgeoint.app.dialogs._feedback import notify_success
from vgeoint.app.dialogs.sea_monitor import SETTINGS_GROUP as SEA_SETTINGS
from vgeoint.app.dialogs.sea_monitor import SOURCES
from vgeoint.app.dialogs.terrain import PICK_STYLE
from vgeoint.app.intel_report import PIXEL_PROPERTY, is_detection_layer, lat_text, lon_text
from vgeoint.app.maptools.pick import POLYGON, MapPicker
from vgeoint.common import theme
from vgeoint.common.minimize import add_minimize_button, restore
from vgeoint.common.utils import get_icon, settings

TITLE = "Vùng cảnh báo"
WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
RESULT_PROPERTY = "vgeoint/alert_result"
LAYERS = ("vung", "doi_tuong")  # values of RESULT_PROPERTY; also "xem_truoc" (every object) and "anh"
RED, AMBER, BLUE = "#d03b3b", "#d98b00", "#2a78d6"
COMPACT, WIDE = (470, 300), (800, 720)
MOST_ZONES = 50
EVENT_HEADERS = ["Thời gian", "Vùng", "Sự kiện", "Đối tượng", "Vị trí"]
NOTE_SEA = ("So với lượt trước của cùng loại ảnh, theo vị trí tàu (trong 500 m), không phải nhận dạng từng tàu. Giữa hai lượt "
            "chụp không biết được tàu có vào vùng rồi ra hay không. Dấu “–”: lượt không dùng được hoặc chưa có gì để so.")
NOTE_TRACK = ("Tính theo từng quỹ đạo. “Đi ngang qua” là đường nối hai lần thấy cắt qua vùng. “Không còn thấy” có thể do bị "
              "che khuất hoặc ra ngoài khung ảnh.")


class AlertZonesDialog(QDialog):
    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent)
        self.map_canvas = map_canvas
        self.setWindowTitle(TITLE)
        self.setWindowIcon(get_icon("mIconWarning.svg"))
        self.resize(*COMPACT)
        self.zones: list[az.Zone] = []  # of every area; `active` has those of the area looked at
        self.active: list[az.Zone] = []
        self.source: az.Source | None = None
        self.result: az.Result | None = None
        self.shown: int | None = None  # the pass on the map; None: all of them
        self.report_dialog = None
        self.picker = MapPicker(self, map_canvas)
        self._problem = ""
        self._loading = False
        self._placed = False
        self._build_ui()
        self._load_settings()
        self.reload_sources()
        project = QgsProject.instance()
        project.layersAdded.connect(self.reload_sources)
        project.layersRemoved.connect(self.reload_sources)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._placed:
            self._placed = True
            if self.map_canvas is not None and self.map_canvas.isVisible():  # beside the zone, not over the map
                corner = self.map_canvas.mapToGlobal(QPoint(self.map_canvas.width(), 0))
                self.move(corner.x() - self.width() - 24, corner.y() + 48)
            if self.source is None:
                QTimer.singleShot(0, self._first_source)

    def _first_source(self):
        if self.source is None:
            self._source_picked()

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        self.source_combo = QComboBox(self)
        self.source_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.source_combo.setMinimumContentsLength(20)
        self.source_combo.setToolTip("Các lần Giám sát biển đã chạy và quỹ đạo đang mở trên bản đồ")
        self.source_combo.currentIndexChanged.connect(self._source_picked)
        self.source_btn = QPushButton("File khác...", self)
        self.source_btn.setToolTip("summary.json của Giám sát biển, hoặc file điểm quỹ đạo (.geojson, .shp)")
        self.source_btn.clicked.connect(self._browse_source)

        self.draw_btn = QPushButton("✏  Vẽ vùng trên bản đồ", self)
        theme.bind(self.draw_btn, PICK_STYLE.format("#2563EB", "#1D4ED8", "#d9d9d9", "#7a7a7a"),
                   PICK_STYLE.format("${accent}", "${accent_hover}", "${surface_alt}", "${text_disabled}"))
        self.draw_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.draw_btn.setToolTip("Bấm trái từng đỉnh của vùng, bấm phải để kết thúc, Esc để hủy")
        self.draw_btn.clicked.connect(self._draw_zone)

        self.remove_zone_btn = QPushButton("Xóa vùng", self)
        self.remove_zone_btn.setToolTip("Xóa các vùng đang chọn trong Chi tiết; chưa chọn thì xóa vùng vẽ sau cùng")
        self.remove_zone_btn.clicked.connect(self._remove_zones)

        self.summary_label = QLabel(self)
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.before_btn, self.after_btn = QToolButton(self), QToolButton(self)
        for button, arrow, tip, step in ((self.before_btn, Qt.ArrowType.LeftArrow, "Lượt chụp trước", -1),
                                         (self.after_btn, Qt.ArrowType.RightArrow, "Lượt chụp sau", 1)):
            button.setArrowType(arrow)
            button.setToolTip(tip)
            button.setAccessibleName(tip)
            button.clicked.connect(lambda *_, n=step: self.step(n))
        self.pass_label = QLabel(self)
        self.pass_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pass_row = QWidget(self)
        row = QHBoxLayout(self.pass_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.before_btn)
        row.addWidget(self.pass_label, 1)
        row.addWidget(self.after_btn)

        self.details_btn = QPushButton("Chi tiết", self)
        self.details_btn.setCheckable(True)
        self.details_btn.toggled.connect(self._show_details)
        self.report_btn = QPushButton("Lập báo cáo tin...", self)
        self.report_btn.clicked.connect(self._make_report)
        close_btn = QPushButton("Đóng", self)
        close_btn.clicked.connect(self.close)

        self.details = self._build_details()
        self.details.hide()
        main = QVBoxLayout(self)
        main.addWidget(QLabel("1. Chọn kết quả cần xem", self))
        row = QHBoxLayout()
        row.addWidget(self.source_combo, 1)
        row.addWidget(self.source_btn)
        main.addLayout(row)
        main.addWidget(QLabel("2. Vẽ vùng cần cảnh báo", self))
        row = QHBoxLayout()
        row.addWidget(self.draw_btn, 1)
        row.addWidget(self.remove_zone_btn)
        main.addLayout(row)
        main.addWidget(self.pass_row)
        main.addWidget(self.summary_label)
        main.addWidget(self.details, 1)
        main.addStretch(0)
        row = QHBoxLayout()
        row.addWidget(self.details_btn)
        row.addStretch(1)
        row.addWidget(self.report_btn)
        row.addWidget(close_btn)
        main.addLayout(row)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)

    def _build_details(self) -> QWidget:
        page = QWidget(self)
        self.zone_list = QListWidget(page)
        self.zone_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.zone_list.setToolTip("Bấm đúp vào tên để đổi tên vùng")
        self.zone_list.setMaximumHeight(110)
        self.zone_list.itemChanged.connect(self._zone_renamed)
        self.layer_zone_btn = QPushButton("Lấy từ lớp vùng...", page)
        self.layer_zone_btn.setToolTip("Dùng các đa giác của một lớp đang mở (chỉ lấy đối tượng đang chọn, nếu có)")
        self.layer_zone_btn.clicked.connect(self._zones_from_layer_clicked)
        zone_box = QGroupBox("Các vùng (bấm đúp để đổi tên)", page)
        row = QHBoxLayout(zone_box)
        row.addWidget(self.zone_list, 1)
        column = QVBoxLayout()
        column.addWidget(self.layer_zone_btn)
        column.addStretch(1)
        row.addLayout(column)

        self.pass_table = self._table(az.HEADERS, 6)
        self.event_table = self._table(EVENT_HEADERS, 3)
        self.tabs = QTabWidget(page)
        self.tabs.addTab(self.pass_table, "Theo lượt chụp")
        self.tabs.addTab(self.event_table, "Từng đối tượng")
        for table in (self.pass_table, self.event_table):
            table.setToolTip("Bấm vào một dòng để xem trên bản đồ")
            table.itemClicked.connect(self._row_clicked)
        self.note_label = QLabel(page)
        self.note_label.setWordWrap(True)

        self.folder_edit = QLineEdit(page)
        browse = QPushButton("Chọn...", page)
        browse.clicked.connect(self._browse_output)
        self.save_btn = QPushButton("Lưu kết quả", page)
        self.save_btn.setToolTip("Các vùng, đối tượng trong vùng (GeoPackage) và bảng sự kiện (CSV)")
        self.save_btn.clicked.connect(self._save_result)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(zone_box)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.note_label)
        row = QHBoxLayout()
        row.addWidget(QLabel("Thư mục lưu:", page))
        row.addWidget(self.folder_edit, 1)
        row.addWidget(browse)
        row.addWidget(self.save_btn)
        layout.addLayout(row)
        return page

    def _show_details(self, shown: bool, *_):
        self.details.setVisible(shown)
        self.details_btn.setText("Thu gọn" if shown else "Chi tiết")
        right = self.geometry().right()
        self.layout().activate()  # the smallest size allowed follows what is shown
        self.resize(*(WIDE if shown else COMPACT))
        area = self.screen().availableGeometry()  # it stays at the right, and whole on the screen
        self.move(max(area.left(), right - self.width()),
                  max(area.top(), min(self.y(), area.bottom() - self.frameGeometry().height())))

    def _table(self, headers: list[str], stretched: int) -> QTableWidget:
        table = QTableWidget(0, len(headers), self)
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(stretched, QHeaderView.ResizeMode.Stretch)
        return table

    # --------------------------------------------------------------- settings
    def _load_settings(self):
        self.folder_edit.setText(QDir.toNativeSeparators(
            settings().value("AlertZones/Folder", "") or QDir.home().filePath("Documents/VungCanhBao")))
        try:
            saved = json.loads(settings().value("AlertZones/Zones", "") or "[]")
            for name, wkt in saved:
                geometry = QgsGeometry.fromWkt(wkt)
                if not geometry.isEmpty():
                    self.zones.append(az.Zone(name, geometry))
        except (TypeError, ValueError):
            self.zones = []

    def _save_settings(self):
        settings().setValue("AlertZones/Folder", self.folder_edit.text().strip())
        settings().setValue("AlertZones/Zones", json.dumps([[z.name, z.geometry.asWkt(7)] for z in self.zones],
                                                           ensure_ascii=False))

    # ------------------------------------------------------------------ zones
    def _free_name(self, wanted: str = "") -> str:
        names = {z.name for z in self.zones if self.source is None or self._concerns(z)}
        if wanted and wanted not in names:
            return wanted
        base, n = (wanted, 2) if wanted else ("Vùng", 1)
        while f"{base} {n}" in names:
            n += 1
        return f"{base} {n}"

    def add_zone(self, geometry: QgsGeometry, crs: QgsCoordinateReferenceSystem, name: str = "") -> bool:
        geometry = QgsGeometry(geometry)
        try:
            if not crs.isValid() or geometry.transform(QgsCoordinateTransform(crs, WGS84, QgsProject.instance())):
                return False
        except QgsCsException:
            return False
        if not geometry.isGeosValid():
            geometry = geometry.makeValid()  # the outline crosses itself
        if geometry.isEmpty() or geometry.area() <= 0:
            return False
        self.zones.append(az.Zone(self._free_name(name), geometry))
        return True

    def _draw_zone(self, *_):
        if self.map_canvas is not None:
            self.picker.start(POLYGON, "Bấm trái từng đỉnh của vùng, bấm phải để kết thúc, Esc để hủy.", self._zone_drawn)

    def _zone_drawn(self, points: list):
        restore(self)
        if not self.add_zone(QgsGeometry.fromPolygonXY([points]), self.map_canvas.mapSettings().destinationCrs()):
            QMessageBox.warning(self, TITLE, "Không tạo được vùng: bản đồ không có hệ tọa độ hoặc các đỉnh nằm thẳng hàng.")
            return
        if self.source is not None and not self._concerns(self.zones[-1]):
            self.zones.pop()
            QMessageBox.warning(self, TITLE, "Vùng vừa vẽ nằm ngoài khu vực của kết quả đang chọn. Hãy vẽ lại trong khu vực đó.")
            return
        self._zones_changed()

    def _zones_from_layer_clicked(self, *_):
        layers = [lyr for lyr in QgsProject.instance().mapLayers().values()
                  if isinstance(lyr, QgsVectorLayer) and lyr.geometryType() == QgsWkbTypes.GeometryType.PolygonGeometry
                  and lyr.crs().isValid() and not lyr.customProperty(PIXEL_PROPERTY)
                  and not lyr.customProperty(RESULT_PROPERTY) and not is_detection_layer(lyr)]
        if not layers:
            QMessageBox.information(self, TITLE, "Chưa có lớp vùng (đa giác) nào trên bản đồ. Hãy mở lớp ranh giới trước, "
                                                 "hoặc vẽ vùng trên bản đồ.")
            return
        names = [f"{i}. {lyr.name()} ({lyr.featureCount()})" for i, lyr in enumerate(layers, 1)]
        text, ok = QInputDialog.getItem(self, TITLE, "Lớp vùng:", names, 0, False)
        if ok:
            self.zones_from_layer(layers[names.index(text)])

    def zones_from_layer(self, layer: QgsVectorLayer):
        features = layer.selectedFeatures() or list(layer.getFeatures())
        if len(features) > MOST_ZONES:
            QMessageBox.warning(self, TITLE, f"Lớp có {len(features)} vùng, tối đa {MOST_ZONES}. Hãy chọn các vùng cần dùng "
                                             "trên bản đồ rồi lấy lại.")
            return
        field = next((n for n in layer.fields().names() if n.lower() in ("ten", "name", "tên")), None)
        for feature in features:
            name = feature[field] if field else None
            self.add_zone(feature.geometry(), layer.crs(), name.strip() if isinstance(name, str) else "")
        self._zones_changed()

    def _zone_renamed(self, item: QListWidgetItem, *_):
        if self._loading:
            return
        zone = self.active[self.zone_list.row(item)]
        name = item.text().strip()
        if name and name != zone.name:
            zone.name = self._free_name(name)
        self._zones_changed()

    def _remove_zones(self, *_):
        rows = [i.row() for i in self.zone_list.selectedIndexes()] if self.details.isVisible() else []
        gone = {id(self.active[r]) for r in rows or [-1]} if self.active else set()
        self.zones = [z for z in self.zones if id(z) not in gone]
        self._zones_changed()

    def _concerns(self, zone: az.Zone) -> bool:
        return zone.geometry.boundingBox().intersects(az.area_of(self.source))

    def _zones_changed(self):
        """The zones of the area looked at are examined again; those of other areas are kept for later."""
        self.active = [z for z in self.zones if self._concerns(z)] if self.source is not None else []
        self._loading = True
        self.zone_list.clear()
        for zone in self.active:
            item = QListWidgetItem(zone.name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
            self.zone_list.addItem(item)
        self._loading = False
        self._evaluate()

    # ----------------------------------------------------------------- source
    def reload_sources(self, *_):
        """What is open in the project (each file once), the files opened here, and the saved runs of Giám sát biển."""
        current = self.source_combo.currentData()
        entries = {}
        for layer in QgsProject.instance().mapLayers().values():
            # The passes of Giám sát biển are in the saved runs, or are opened as a file
            if isinstance(layer, QgsVectorLayer) and layer.providerType() == "ogr" and az.layer_kind(layer) == "track":
                path = layer.source().split("|subset=")[0]
                folder = Path(path.split("|")[0]).parent
                if folder.name.lower() == "shapefile":
                    folder = folder.parent
                entries.setdefault(path, f"{layer.name()} ({folder.name})")
        for i in range(self.source_combo.count()):  # opened here, or in use though its layer was closed
            path, own = self.source_combo.itemData(i)
            if own or (current and path == current[0]):
                entries.setdefault(path, self.source_combo.itemText(i))
        opened = {self.source_combo.itemData(i)[0] for i in range(self.source_combo.count())
                  if self.source_combo.itemData(i)[1]}
        folder = settings().value(f"{SEA_SETTINGS}/Folder", "") or QDir.home().filePath("Documents/GiamSatBien")
        for name, path in az.saved_results(folder):
            entries[path] = name
        self.source_combo.blockSignals(True)
        self.source_combo.clear()
        for path, name in entries.items():
            self.source_combo.addItem(name, (path, path in opened))
        paths = list(entries)
        self.source_combo.setCurrentIndex(paths.index(current[0]) if current else 0 if paths else -1)
        self.source_combo.blockSignals(False)
        if current is None and paths and self._placed:
            QTimer.singleShot(0, self._first_source)  # not while layers are being added
        self._update_buttons()

    def set_source(self, path: str):
        """A result file, put in the list."""
        for i in range(self.source_combo.count()):
            if Path(self.source_combo.itemData(i)[0]) == Path(path):
                self.source_combo.blockSignals(True)
                self.source_combo.setCurrentIndex(i)
                self.source_combo.blockSignals(False)
                self._source_picked()
                return
        file = Path(path)
        folder = file.parent.parent if file.parent.name.lower() == "shapefile" else file.parent
        name = "Giám sát biển" if file.name in ("summary.json", "ships.gpkg") else file.stem
        self.source_combo.blockSignals(True)
        self.source_combo.addItem(f"{name} ({folder.name})", (path, True))
        self.source_combo.setCurrentIndex(self.source_combo.count() - 1)
        self.source_combo.blockSignals(False)
        self._source_picked()

    def _browse_source(self, *_):
        start = settings().value("AlertZones/SourceFolder", "") or QDir.home().filePath("Documents")
        path, _ = QFileDialog.getOpenFileName(
            self, "Mở kết quả tàu, xe", start,
            "Kết quả (summary.json *.geojson *.shp *.gpkg);;Mọi file (*)")
        if path:
            settings().setValue("AlertZones/SourceFolder", str(Path(path).parent.parent))
            self.set_source(path)

    def _browse_output(self, *_):
        folder = QFileDialog.getExistingDirectory(self, "Thư mục lưu kết quả", self.folder_edit.text())
        if folder:
            self.folder_edit.setText(QDir.toNativeSeparators(folder))

    def _source_picked(self, *_):
        """Its image and its objects on the map, to draw over; and the zones already known there."""
        self._remove_layers()
        self.source, self._problem = None, ""
        if self.source_combo.currentIndex() >= 0:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                self.source = az.open_source(self.source_combo.currentData()[0])
            except az.SourceError as e:
                self._problem = str(e)
            finally:
                QApplication.restoreOverrideCursor()
        if self.source is not None:
            self.shown = None if self.source.tracked else self._last_pass()
            if self.map_canvas is not None:
                self._add_preview()
                self.zoom_to(az.area_of(self.source))
        self._zones_changed()

    # ------------------------------------------------------------------ state
    def _update_buttons(self, *_):
        on_map = self.map_canvas is not None
        self.draw_btn.setEnabled(on_map and self.source is not None)
        self.layer_zone_btn.setEnabled(self.source is not None)
        self.remove_zone_btn.setEnabled(bool(self.active))
        self.report_btn.setEnabled(self.result is not None and on_map)
        self.save_btn.setEnabled(self.result is not None)
        self.pass_row.setVisible(self.source is not None and len(self._stops()) > 1)

    def _last_pass(self) -> int:
        """The last one that could be used."""
        passes = self.source.passes
        return max((i for i, p in enumerate(passes) if not p.reason), default=len(passes) - 1)

    def _stops(self) -> list:
        """What the arrows go through: the usable passes, after "all of them" for objects that are followed."""
        if self.source is None:
            return []
        return [None] * self.source.tracked + [i for i, p in enumerate(self.source.passes) if not p.reason]

    def step(self, by: int):
        stops = self._stops()
        if stops:
            here = stops.index(self.shown) if self.shown in stops else 0
            self.show_pass(stops[(here + by) % len(stops)])

    # ----------------------------------------------------------------- result
    def _evaluate(self):
        self.result = az.evaluate(self.source, list(self.active)) if self.active else None
        self._save_settings()
        self._fill()
        if self.map_canvas is not None and self.source is not None:
            self._add_layers()
            self.show_pass(self.shown)
        self._say()
        self._update_buttons()

    def headline(self) -> tuple[str, bool]:
        """(what is in the zones at the pass shown, whether that is an alert)."""
        if self.source is None:
            return self._problem or ("Chưa có kết quả nào. Hãy chạy Giám sát biển hoặc Phát hiện quỹ đạo trước, rồi mở lại."), False
        noun = "tàu" if not self.source.tracked or all(s.type == "Tàu thuyền" for s in self.source.sightings) else "đối tượng"
        if self.result is None:
            seen = sum(self.shown is None or s.index == self.shown for s in self.source.sightings)
            what = f"Lượt này có {seen} {noun} trên bản đồ (chấm xanh). " if self.shown is not None else ""
            return what + "Bấm nút trên rồi khoanh vùng cần cảnh báo.", False
        lines, alarmed = [], False
        for zone in self.active:
            if self.shown is None:
                events = [e for e in self.result.alerts() if e.zone == zone.name]
                objects = {e.sighting.track or id(e.sighting) for e in events}
                parts = ", ".join(f"{n} lượt {kind[:1].lower()}{kind[1:]}" for kind in az.ALERTS
                                  if (n := sum(e.kind == kind for e in events)))
                text = f"{len(objects)} {noun}: {parts}" if events else f"không có {noun} nào vào vùng"
                alarmed |= bool(events)
            else:
                cells = next(c for index, c in self.result.rows if index == self.shown and c[2] == zone.name)
                inside, entered, left, notes = cells[3:]
                if inside == "–":
                    text = notes[:1].lower() + notes[1:]
                else:
                    text = f"{inside} {noun} trong vùng"
                    text += f", {entered} mới vào, {left} đã rời" if entered != "–" else " (lượt đầu, chưa có gì để so)"
                    text += f". {notes}" if notes else ""
                    alarmed |= inside != "0" or "ngang qua" in notes
            lines.append(f"{zone.name}: {text}.")
        if len(lines) > 4:
            lines = [*lines[:4], f"Còn {len(lines) - 4} vùng nữa, xem trong Chi tiết."]
        return "\n".join(lines), alarmed

    def _say(self):
        text, alarmed = self.headline()
        warning = self.source.warning if self.source is not None else ""
        self.summary_label.setText("\n".join(t for t in (text, warning) if t))
        self.summary_label.setStyleSheet(f"font-size: 11pt; font-weight: 600; color: {RED};" if alarmed else "font-size: 10pt;")
        if self.source is not None:
            p = self.source.passes[self.shown] if self.shown is not None else None
            self.pass_label.setText(f"Lượt {p.text} ({p.sensor})" if p else f"Cả {len(self.source.passes)} lượt chụp")

    def _fill(self):
        """The tables of the details."""
        rows = self.result.rows if self.result is not None else []
        events = self.result.notable() if self.result is not None else []
        self.note_label.setText("" if self.source is None else NOTE_TRACK if self.source.tracked else NOTE_SEA)
        self.pass_table.setRowCount(len(rows))
        for r, (_, cells) in enumerate(rows):
            for c, value in enumerate(cells):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if 3 <= c <= 5:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if cells[3] == "–":
                    item.setForeground(Qt.GlobalColor.gray)
                elif c == 4 and value not in ("0", "–"):
                    item.setForeground(QColor(RED))
                self.pass_table.setItem(r, c, item)
        self.event_table.setRowCount(len(events))
        for r, e in enumerate(events):
            size = f", dài khoảng {e.sighting.length:.0f} m" if e.sighting.length else ""
            cells = (self.source.passes[e.index].text, e.zone, e.kind, az.object_name(e.sighting) + size,
                     f"{lat_text(e.lat)}, {lon_text(e.lon)}")
            for c, value in enumerate(cells):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if c == 2 and e.kind in az.ALERTS:
                    item.setForeground(QColor(RED))
                self.event_table.setItem(r, c, item)
        self.tabs.setTabText(1, f"Từng đối tượng ({len(events)})")

    def _save_result(self, *_):
        folder = self.folder_edit.text().strip()
        if self.result is None:
            return
        if not folder:
            QMessageBox.warning(self, TITLE, "Hãy chọn thư mục lưu kết quả.")
            return
        path = Path(folder) / QDateTime.currentDateTime().toString("yyyyMMdd_HHmmss_zzz")
        try:
            az.write_result(self.result, path)
        except (OSError, RuntimeError, AttributeError) as e:  # GDAL gives None instead of an error when it is told to
            QMessageBox.warning(self, TITLE, f"Không ghi được kết quả vào {folder}: {e}")
            return
        self._save_settings()
        notify_success(TITLE, "Đã lưu kết quả", str(path))

    # -------------------------------------------------------------------- map
    def _own_layers(self) -> dict:
        return {lyr.customProperty(RESULT_PROPERTY): lyr for lyr in QgsProject.instance().mapLayers().values()
                if lyr.customProperty(RESULT_PROPERTY)}

    def _remove_layers(self, *kinds):
        """`kinds`: values of RESULT_PROPERTY; without any, everything that this dialog has put on the map."""
        ids = [lyr.id() for lyr in QgsProject.instance().mapLayers().values()
               if lyr.customProperty(RESULT_PROPERTY) and (not kinds or lyr.customProperty(RESULT_PROPERTY) in kinds)]
        if ids:
            QgsProject.instance().removeMapLayers(ids)

    def _put(self, layer, kind: str):
        layer.setCustomProperty(RESULT_PROPERTY, kind)
        layer.setCustomProperty("skipMemoryLayersCheck", 1)
        QgsProject.instance().addMapLayer(layer)

    def _add_preview(self):
        """Every object of the result, in blue under the red ones."""
        layer = QgsVectorLayer("Point?crs=EPSG:4326&field=luot:integer&field=loai:string",
                               "Tàu phát hiện được" if not self.source.tracked else "Đối tượng phát hiện được", "memory")
        features = []
        for s in self.source.sightings:
            f = QgsFeature(layer.fields())
            f.setAttributes([s.index, s.type])
            f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(s.lon, s.lat)))
            features.append(f)
        layer.dataProvider().addFeatures(features)
        layer.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple(
            {"name": "circle", "color": BLUE, "outline_color": "white", "outline_width": "0.3", "size": "2.4"})))
        self._put(layer, "xem_truoc")

    def _add_layers(self):
        """The zones and, in red, what is in them; in the place of those examined before."""
        self._remove_layers(*LAYERS)
        if self.result is None:
            return
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            az.write_result(self.result, Path(folder))
            zones, objects = (QgsVectorLayer(str(Path(folder) / f"{name}.gpkg"), name, "ogr").materialize(QgsFeatureRequest())
                              for name in LAYERS)
        zones.setName(TITLE)
        objects.setName("Đối tượng trong vùng cảnh báo")
        root = QgsRuleBasedRenderer.Rule(None)
        for label, color, rule in (("Có cảnh báo", RED, '"so_canh_bao" > 0'), ("Không có cảnh báo", AMBER, "ELSE")):
            fill = QColor(color)
            symbol = QgsFillSymbol.createSimple({"color": f"{fill.red()},{fill.green()},{fill.blue()},35",
                                                 "outline_color": color, "outline_width": "0.6"})
            root.appendChild(QgsRuleBasedRenderer.Rule(symbol, 0, 0, rule, label))
        zones.setRenderer(QgsRuleBasedRenderer(root))
        label = QgsPalLayerSettings()
        label.fieldName = "ten"
        text = QgsTextFormat()
        text.setSize(10)
        text.setColor(QColor("#7a1f1f"))
        halo = QgsTextBufferSettings()
        halo.setEnabled(True)
        halo.setSize(0.8)
        text.setBuffer(halo)
        label.setFormat(text)
        zones.setLabeling(QgsVectorLayerSimpleLabeling(label))
        zones.setLabelsEnabled(True)
        objects.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple(
            {"name": "circle", "color": RED, "outline_color": "white", "outline_width": "0.4", "size": "3.4"})))
        self._put(zones, "vung")
        self._put(objects, "doi_tuong")

    def _show_picture(self, index: int | None) -> QgsRasterLayer | None:
        """The image of the pass under everything of ours, and nothing of the other passes of Giám sát biển."""
        pictures = {Path(p.picture) for p in self.source.passes if p.picture}
        wanted = Path(self.source.passes[index].picture or "?") if index is not None else None
        project = QgsProject.instance()
        root, shown = project.layerTreeRoot(), None
        for node in root.findLayers():
            layer = node.layer()
            if isinstance(layer, QgsRasterLayer) and Path(layer.source().split("|")[0]) in pictures:
                same = wanted is not None and Path(layer.source().split("|")[0]) == wanted and shown is None
                node.setItemVisibilityChecked(same)
                if same:
                    shown = layer
            elif az.layer_kind(layer) == "sea":
                node.setItemVisibilityChecked(False)  # ships of a pass that may be another one
        if shown is None and wanted in pictures:
            p = self.source.passes[index]
            layer = QgsRasterLayer(str(wanted), f"{p.sensor} {p.text}", "gdal")
            if layer.isValid():
                layer.setCustomProperty(RESULT_PROPERTY, "anh")
                project.addMapLayer(layer, False)
                ours = {lyr.id() for kind, lyr in self._own_layers().items() if kind != "anh"}
                places = [i for i, n in enumerate(root.children()) if isinstance(n, QgsLayerTreeLayer) and n.layerId() in ours]
                root.insertLayer(max(places, default=-1) + 1, layer)
                shown = layer
        return shown

    def zoom_to(self, box: QgsRectangle):
        """`box`: WGS 84."""
        box = QgsRectangle(box)
        box.grow(max(box.width(), box.height()) * 0.1 or 0.001)
        try:
            transform = QgsCoordinateTransform(WGS84, self.map_canvas.mapSettings().destinationCrs(), QgsProject.instance())
            self.map_canvas.setExtent(transform.transformBoundingBox(box))
        except QgsCsException:
            return
        self.map_canvas.refresh()

    def show_pass(self, index: int | None) -> QgsRasterLayer | None:
        """The image and the objects of one pass (None: the objects of all of them), and what is said of it."""
        self.shown = index
        image = None
        if self.map_canvas is not None:
            root = QgsProject.instance().layerTreeRoot()
            for kind, layer in self._own_layers().items():
                if kind == "anh":
                    continue
                layer.setSubsetString("" if index is None or kind == "vung" else f'"luot" = {int(index)}')
                node = root.findLayer(layer.id())
                if node is not None:
                    node.setItemVisibilityCheckedParentRecursive(True)
            image = self._show_picture(index)
            self.map_canvas.refresh()
        self._say()
        return image

    def _row_clicked(self, item: QTableWidgetItem, *_):
        if self.result is None:
            return
        if item.tableWidget() is self.pass_table:
            self.show_pass(self.result.rows[item.row()][0])
            return
        event = self.result.notable()[item.row()]
        # Leaving: where it was in the zone for the last time
        self.show_pass(event.sighting.index if event.kind in az.DEPARTURES else event.index)
        box = next(z for z in self.active if z.name == event.zone).geometry.boundingBox()
        box.combineExtentWith(event.lon, event.lat)
        self.zoom_to(box)

    # ----------------------------------------------------------------- report
    def _make_report(self, *_):
        if self.result is None:
            return
        source = self.source
        if "doi_tuong" not in self._own_layers():  # removed by hand from the layer panel
            self._add_layers()
        self.zoom_to(QgsGeometry.collectGeometry([z.geometry for z in self.active]).boundingBox())
        if source.tracked:
            # Each object once, at the last time it entered or crossed (Lập báo cáo tin keeps the last row of a track)
            image = self.show_pass(None)
            self._own_layers()["doi_tuong"].setSubsetString(f"\"su_kien\" <> '{az.STAY}'")
            first, last = source.passes[0].text, source.passes[-1].text
            date = first if first == last else f"{first} – {last}"
            sensor = source.passes[0].sensor
        else:
            index = self.shown if self.shown is not None and not source.passes[self.shown].reason else self._last_pass()
            image = self.show_pass(index)
            date, sensor = source.passes[index].text, source.passes[index].sensor
        preview = self._own_layers().get("xem_truoc")
        if preview is not None:
            node = QgsProject.instance().layerTreeRoot().findLayer(preview.id())
            node.setItemVisibilityChecked(False)  # the map sheet is about what is in the zones
        rows, remark = az.report_timeline(self.result)
        from vgeoint.app.dialogs._input_notes import add_input_note
        from vgeoint.app.dialogs.intel_report import IntelReportDialog

        dialog = IntelReportDialog(self.parentWidget(), self.map_canvas, None)
        add_input_note(dialog)
        add_minimize_button(dialog)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.prefill(image=image, targets=self._own_layers()["doi_tuong"], source=SOURCES.get(sensor, sensor),
                       image_date=date, area=", ".join(z.name for z in self.result.zones), timeline=rows,
                       timeline_note=remark, template="alert")
        dialog.extent_combo.setCurrentIndex(dialog.extent_combo.findData("view"))  # the zones, whole
        dialog.show()
        self.report_dialog = dialog

    # ------------------------------------------------------------------ close
    def done(self, result: int):
        project = QgsProject.instance()
        for signal in (project.layersAdded, project.layersRemoved):
            try:
                signal.disconnect(self.reload_sources)
            except TypeError:  # already disconnected
                pass
        self.picker.stop()
        if self.result is None:
            self._remove_layers()  # nothing found: the map as it was
        self._save_settings()
        super().done(result)
