"""Đường cơ động: two clicks on the map, and the quickest way between them for people on foot or a vehicle. Not in the
C++ app. It is found by vgeoint.ai.scripts.route (a separate process of the app's own Python).
"""

import json
import tempfile
from pathlib import Path

from osgeo import gdal
from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsCsException,
    QgsFeature,
    QgsGeometry,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsPointXY,
    QgsProject,
    QgsRendererCategory,
    QgsSimpleLineSymbolLayer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import QDir, QPoint, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QFont
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from vgeoint.ai.runner import GUI_ENV, ScriptRunner
from vgeoint.ai.scripts import route, terrain
from vgeoint.app import coordinates as cd
from vgeoint.app.dialogs._feedback import notify_success
from vgeoint.app.dialogs.google_earth_engine import explain_error
from vgeoint.app.dialogs.terrain import PICK_STYLE, ProfileChart, number
from vgeoint.app.maptools.pick import MapClicks
from vgeoint.common import theme
from vgeoint.common.utils import get_icon, settings

TITLE = "Đường cơ động"
SCRIPT = "route.py"
SETTINGS_GROUP = "Route"
LAYER_PROPERTY = "vgeoint/route"  # "duong" or "diem"
MODES = (("wheeled", "Xe bánh lốp"), ("tracked", "Xe bánh xích"), ("foot", "Đi bộ"))
ROAD, BRIDGE, GROUND = "Đường có sẵn", "Cầu", "Ngoài đường"
KINDS = {"road": ROAD, "bridge": BRIDGE, "ground": GROUND}
LOOKS = ((ROAD, "#2a78d6", "solid"), (BRIDGE, "#8e44ad", "solid"), (GROUND, "#eb6834", "dash"))
RED = "#d03b3b"
COMPACT, WIDE = (470, 250), (760, 640)
NOTE = ("Thời gian là ước tính theo tốc độ giả định, chưa tính tắc đường, chướng ngại, đường một chiều. Không biết tải trọng "
        "cầu, tình trạng đường, chỗ ngầm, phà; mương và suối hẹp dưới 10 m có thể bị bỏ sót. Phải trinh sát lại ngoài "
        "thực địa.")


def duration(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    hours, minutes = divmod(minutes, 60)
    return f"{hours} giờ {minutes:02d} phút" if hours else f"{minutes} phút"


def distance(metres: float) -> str:
    return f"{number(metres / 1000, 1)} km" if metres >= 950 else f"{number(metres)} m"


class RouteDialog(QDialog):
    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent)
        self.map_canvas = map_canvas
        self.points: list[tuple[float, float]] = []  # (lon, lat): where from, where to
        self.route: dict | None = None
        self._runner: ScriptRunner | None = None
        self._result: dict = {}
        self._errors: list[str] = []
        self._placed = False
        self._data: tempfile.TemporaryDirectory | None = None  # the area last looked at, for the next runs
        self._again = QTimer(self)  # a change of vehicle or slope: when they stop changing
        self._again.setSingleShot(True)
        self._again.setInterval(500)
        self._again.timeout.connect(self.compute)
        self.setWindowTitle(TITLE)
        self.setWindowIcon(get_icon("mActionMeasure.svg"))
        self.resize(*COMPACT)
        self._build_ui()
        self.clicks = None
        if map_canvas is not None:
            self.clicks = MapClicks(self, map_canvas)
            self.clicks.pointed.connect(self._map_clicked)
            self.clicks.failed.connect(lambda text: self._say(text, wrong=True))
            self.clicks.changed.connect(self._update)
        self._say_next()
        self._update()

    def showEvent(self, event):
        super().showEvent(event)
        if self._placed:
            return
        self._placed = True
        if self.map_canvas is not None and self.map_canvas.isVisible():  # beside the map, which is clicked meanwhile
            corner = self.map_canvas.mapToGlobal(QPoint(self.map_canvas.width(), 0))
            self.move(corner.x() - self.width() - 24, corner.y() + 48)
        if self.clicks is not None and not self.points:
            self.clicks.start()

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        self.mode_combo = QComboBox(self)
        for key, name in MODES:
            self.mode_combo.addItem(name, key)
        self.mode_combo.setCurrentIndex(max(self.mode_combo.findData(settings().value(f"{SETTINGS_GROUP}/Mode", "")), 0))
        self.slope_spin = QSpinBox(self)
        self.slope_spin.setRange(3, 45)
        self.slope_spin.setSuffix("°")
        self.slope_spin.setToolTip("Chỗ dốc hơn mức này thì không đi được khi ra ngoài đường có sẵn")
        self.slope_spin.setValue(route.MODES[self.mode_combo.currentData()]["slope"])
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)
        self.slope_spin.valueChanged.connect(self._changed)

        self.pick_btn = QPushButton(self)
        self.pick_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.bind(self.pick_btn, PICK_STYLE.format("#2563EB", "#1D4ED8", "#d9d9d9", "#7a7a7a"),
                   PICK_STYLE.format("${accent}", "${accent_hover}", "${surface_alt}", "${text_disabled}"))
        self.pick_btn.clicked.connect(self._pick_clicked)
        self.message = QLabel(self)
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.progress_bar = QProgressBar(self)
        self.progress_bar.hide()

        self.details_btn = QPushButton("Chi tiết", self)
        self.details_btn.setCheckable(True)
        self.details_btn.toggled.connect(self._show_details)
        self.save_btn = QPushButton("Lưu đường...", self)
        self.save_btn.setToolTip("KML để mở trên điện thoại, Google Earth; GeoPackage để mở trong phần mềm bản đồ")
        self.save_btn.clicked.connect(self._save_clicked)
        close_btn = QPushButton("Đóng", self)
        close_btn.clicked.connect(self.close)

        self.details = QWidget(self)
        self.table = QTableWidget(0, 4, self.details)
        self.table.setHorizontalHeaderLabels(["Loại", "Đi qua", "Dài", "Thời gian"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setToolTip("Bấm vào một dòng để xem đoạn đó trên bản đồ")
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.itemClicked.connect(self._section_clicked)
        self.chart = ProfileChart(self.details)
        self.tabs = QTabWidget(self.details)
        self.tabs.addTab(self.table, "Từng đoạn")
        self.tabs.addTab(self.chart, "Độ cao dọc đường")
        note = QLabel(NOTE + " Nguồn: Copernicus DEM, ESA WorldCover, © OpenStreetMap contributors.", self.details)
        note.setWordWrap(True)
        layout = QVBoxLayout(self.details)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(note)
        self.details.hide()

        main = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("Đi bằng:", self))
        row.addWidget(self.mode_combo, 1)
        row.addWidget(QLabel("Dốc tối đa:", self))
        row.addWidget(self.slope_spin)
        main.addLayout(row)
        main.addWidget(self.pick_btn)
        main.addWidget(self.message)
        main.addWidget(self.progress_bar)
        main.addWidget(self.details, 1)
        main.addStretch(0)
        row = QHBoxLayout()
        row.addWidget(self.details_btn)
        row.addStretch(1)
        row.addWidget(self.save_btn)
        row.addWidget(close_btn)
        main.addLayout(row)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)

    def _show_details(self, shown: bool, *_):
        self.details.setVisible(shown)
        self.details_btn.setText("Thu gọn" if shown else "Chi tiết")
        right = self.geometry().right()
        self.layout().activate()  # the smallest size allowed follows what is shown
        self.resize(*(WIDE if shown else COMPACT))
        area = self.screen().availableGeometry()  # it stays at the right, and whole on the screen
        self.move(max(area.left(), right - self.width()),
                  max(area.top(), min(self.y(), area.bottom() - self.frameGeometry().height())))
        layer = self._route_layer()
        if layer is not None and self.map_canvas is not None:
            self._zoom(layer.extent())  # beside the dialog, which has another width now

    def _say(self, text: str, wrong: bool = False, strong: bool = False):
        self.message.setText(text)
        self.message.setStyleSheet(f"color: {RED}; font-weight: 600;" if wrong else "font-size: 11pt;" if strong else "")

    def _say_next(self):
        if len(self.points) == 1:
            self._say("Bấm tiếp điểm đến.")
        elif not self.points:
            empty = self.map_canvas is not None and not self.map_canvas.layers()
            self._say("Bản đồ đang trống. Hãy mở ảnh có tọa độ, hoặc bật Ảnh nền trực tuyến trong mục Ảnh vệ tinh, rồi bấm hai "
                      "điểm." if empty else f"Hai điểm cách nhau tối đa {route.MAX_KM} km. Cần Internet để tải địa hình, "
                                            "sông nước và đường sá.")

    def _running(self) -> bool:
        return self._runner is not None and self._runner.is_running()

    def _update(self, *_):
        active = self.clicks is not None and self.clicks.active()
        self.pick_btn.setEnabled(self.clicks is not None)
        if len(self.points) == 2:
            self.pick_btn.setText("⌖  Chọn hai điểm khác")
        elif self.points:
            self.pick_btn.setText("⌖  2. Hãy bấm điểm đến trên bản đồ" if active else "⌖  2. Chọn điểm đến")
        else:
            self.pick_btn.setText("⌖  1. Hãy bấm điểm xuất phát trên bản đồ" if active else "⌖  1. Chọn điểm xuất phát")
        self.save_btn.setEnabled(self.route is not None)
        self.details_btn.setEnabled(self.route is not None or self.details_btn.isChecked())

    # ----------------------------------------------------------------- points
    def _pick_clicked(self, *_):
        """Never turns the picking off; with both points there, it begins again."""
        if len(self.points) == 2:
            self._stop()
            self.points = []
            self._clear_route()
            self._remove_layers()
            self._say_next()
        self.clicks.start()
        self._update()

    def _map_clicked(self, lon: float, lat: float, *_):
        if len(self.points) == 2:
            return
        if self.points:
            try:
                route.region_of(self.points[0], (lon, lat))
            except RuntimeError as e:
                self._say(f"{e}. Hãy bấm lại điểm đến.", wrong=True)
                return
        self.points.append((lon, lat))
        self._show_points()
        if len(self.points) == 2:
            self.clicks.stop()
            self.compute()
        else:
            self._say_next()
        self._update()

    # -------------------------------------------------------------------- run
    def _mode_changed(self, *_):
        self.slope_spin.blockSignals(True)
        self.slope_spin.setValue(route.MODES[self.mode_combo.currentData()]["slope"])
        self.slope_spin.blockSignals(False)
        self._changed()

    def _changed(self, *_):
        if len(self.points) == 2:
            self._again.start()

    def compute(self, *_):
        if len(self.points) < 2:
            return
        self._stop()
        self._clear_route()
        if self._data is None:
            self._data = tempfile.TemporaryDirectory(prefix="duong_co_dong_", ignore_cleanup_errors=True)
        self._result, self._errors = {}, []
        runner = self._runner = ScriptRunner(self, env=GUI_ENV)
        runner.output_line.connect(self._on_output)
        runner.event_received.connect(self._on_event)
        runner.finished.connect(lambda code, crashed: self._on_finished(runner, code, crashed))
        self._say("Đang tìm đường...")
        self.progress_bar.setRange(0, 0)
        self.progress_bar.show()
        start, end = (f"{lon:.7f},{lat:.7f}" for lon, lat in self.points)
        runner.start_script(SCRIPT, [f"--start={start}", f"--end={end}", "--mode", self.mode_combo.currentData(),
                                     "--max_slope", str(self.slope_spin.value()), "--output", self._data.name])
        self._update()

    def _stop(self):
        """The run that is no longer wanted; nothing is heard of it."""
        self._again.stop()
        runner, self._runner = self._runner, None
        if runner is not None:
            if runner.is_running():
                runner.kill()
            runner.deleteLater()
        self.progress_bar.hide()

    def _on_output(self, line: str):
        if "[ERROR]" in line:
            self._errors.append(line.split("[ERROR]", 1)[1].strip())

    def _on_event(self, event: dict):
        if self.sender() is not self._runner and self.sender() is not None:
            return
        if event.get("type") == "progress":
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(round(event.get("value", 0)))
            step = str(event.get("message", "")).removeprefix("đường: ")
            self._say(f"Đang {step}..." if step != "xong" else "Đang vẽ đường...")
        elif event.get("type") == "result":
            self._result = event

    def _on_finished(self, runner, exit_code: int, crashed: bool):
        if runner is not self._runner:
            return  # stopped for another run
        self.progress_bar.hide()
        if crashed or exit_code != 0 or not self._result.get("route"):
            self._say(explain_error(self._errors[-1:] or ["Không tìm được đường. Hãy thử lại."], ""), wrong=True)
            self._update()
            return
        self.load(self._result["route"])

    # ----------------------------------------------------------------- result
    def load(self, path: str):
        self.route = json.loads(Path(path).read_text(encoding="utf-8"))
        self._fill_table()
        self._fill_chart()
        self._show_points()
        self._show_route()
        self._say(self.headline(), strong=True)
        self._update()

    def headline(self) -> str:
        r = self.route
        ground = r["length"] - r["road"]
        text = (f"<b>{distance(r['length'])}, khoảng {duration(r['seconds'])}</b> ({self.mode_combo.currentText().lower()}). ")
        if r["road"] and ground >= 50:
            text += f"Theo đường có sẵn {distance(r['road'])}, ngoài đường {distance(ground)}"
        else:
            text += "Đi hoàn toàn theo đường có sẵn" if r["road"] else "Đi hoàn toàn ngoài đường"
        text += f", qua {r['bridges']} cầu (kể cả cầu vượt)." if r["bridges"] else "."
        if ground >= 50:
            text += f" Chỗ dốc nhất ngoài đường {number(r['slope'])}°."
        gaps = [f"{name} còn cách {gap} m tới chỗ đi được" for name, gap in zip(("điểm xuất phát", "điểm đến"), r["gaps"]) if gap]
        if gaps:
            joined = "; ".join(gaps)
            text += f"<br>Lưu ý: {joined}."
        if not r["roads_known"]:
            text += (f"<br><span style='color:{RED}'><b>Chưa tải được đường sá và cầu</b>, nên đường này chỉ đi ngoài đường và "
                     "không qua sông. Hãy đổi loại phương tiện hoặc chọn lại điểm để thử lại.</span>")
        return text

    def _clear_route(self):
        self.route = None
        self.table.setRowCount(0)
        self.chart.set_profile(None, None)
        self._remove_layers("duong")
        self._update()

    def _fill_table(self):
        self.table.setRowCount(len(self.route["sections"]))
        for r, s in enumerate(self.route["sections"]):
            name = s["name"] or ("(chưa có tên)" if s["kind"] != "ground" else "")
            if s["kind"] == "ground":
                name += f", dốc nhất {number(s['slope'])}°"
            for c, text in enumerate((KINDS[s["kind"]], name, distance(s["length"]),
                                      duration(s["seconds"]) if s["seconds"] >= 60 else "dưới 1 phút")):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(r, c, item)

    def _fill_chart(self):
        try:
            ds = gdal.Open(str(Path(self._data.name) / "dem.tif"))
        except (RuntimeError, AttributeError):
            return
        points = [p for i, s in enumerate(self.route["sections"]) for p in s["xy"][1 if i else 0:]]
        if ds is not None and len(points) > 1:
            self.chart.set_profile(*terrain.profile(ds, points))

    # ----------------------------------------------------------------- layers
    def _remove_layers(self, *kinds):
        ids = [lyr.id() for lyr in QgsProject.instance().mapLayers().values()
               if lyr.customProperty(LAYER_PROPERTY) and (not kinds or lyr.customProperty(LAYER_PROPERTY) in kinds)]
        if ids:
            QgsProject.instance().removeMapLayers(ids)
            if self.map_canvas is not None:
                self.map_canvas.refresh()

    def _put(self, layer, kind: str):
        layer.setCustomProperty(LAYER_PROPERTY, kind)
        layer.setCustomProperty("skipMemoryLayersCheck", 1)
        QgsProject.instance().addMapLayer(layer)

    @staticmethod
    def _features(layer, rows):
        features = []
        for attributes, geometry in rows:
            f = QgsFeature(layer.fields())
            f.setAttributes(attributes)
            f.setGeometry(geometry)
            features.append(f)
        layer.dataProvider().addFeatures(features)
        layer.updateExtents()

    def _show_points(self):
        self._remove_layers("diem")
        layer = QgsVectorLayer("Point?crs=EPSG:4326&field=ten:string", "Điểm đi, điểm đến", "memory")
        self._features(layer, [([name], QgsGeometry.fromPointXY(QgsPointXY(*p)))
                               for name, p in zip(("Xuất phát", "Đến"), self.points)])
        layer.setRenderer(QgsCategorizedSymbolRenderer("ten", [
            QgsRendererCategory(name, QgsMarkerSymbol.createSimple(
                {"name": shape, "color": color, "outline_color": "white", "outline_width": "0.5", "size": "4.6"}), name)
            for name, shape, color in (("Xuất phát", "circle", "#0ca30c"), ("Đến", "square", RED))]))
        text = QgsPalLayerSettings()
        text.fieldName = "ten"
        text.dist = 2
        look = QgsTextFormat()
        look.setFont(QFont("Segoe UI"))
        look.setSize(10)
        halo = QgsTextBufferSettings()
        halo.setEnabled(True)
        halo.setSize(1)
        look.setBuffer(halo)
        text.setFormat(look)
        layer.setLabeling(QgsVectorLayerSimpleLabeling(text))
        layer.setLabelsEnabled(True)
        self._put(layer, "diem")

    def _show_route(self):
        layer = QgsVectorLayer("LineString?crs=EPSG:4326&field=stt:integer&field=loai:string&field=ten:string"
                               "&field=dai_m:double&field=giay:integer", TITLE, "memory")
        self._features(layer, [([i + 1, KINDS[s["kind"]], s["name"], s["length"], s["seconds"]],
                                QgsGeometry.fromPolylineXY([QgsPointXY(*p) for p in s["points"]]))
                               for i, s in enumerate(self.route["sections"])])
        categories = []
        for name, color, style in LOOKS:
            symbol = QgsLineSymbol.createSimple({"line_color": "white", "line_width": "1.9", "capstyle": "round"})
            line = QgsSimpleLineSymbolLayer(QColor(color), 1.2)
            line.setPenStyle(Qt.PenStyle.DashLine if style == "dash" else Qt.PenStyle.SolidLine)
            symbol.appendSymbolLayer(line)
            categories.append(QgsRendererCategory(name, symbol, name))
        layer.setRenderer(QgsCategorizedSymbolRenderer("loai", categories))
        self._put(layer, "duong")
        if self.map_canvas is not None:
            self._zoom(layer.extent())

    def _route_layer(self):
        return next((lyr for lyr in QgsProject.instance().mapLayers().values()
                     if lyr.customProperty(LAYER_PROPERTY) == "duong"), None)

    def _zoom(self, box, room: float = 0.08):
        """`box` in WGS 84, in the part of the map that this dialog leaves free."""
        box.grow(max(box.width(), box.height()) * room + 0.0005)
        try:
            box = QgsCoordinateTransform(cd.geographic(), self.map_canvas.mapSettings().destinationCrs(),
                                         QgsProject.instance()).transformBoundingBox(box)
        except QgsCsException:
            return
        width = self.map_canvas.width()
        free = self.x() - self.map_canvas.mapToGlobal(QPoint(0, 0)).x() if self.isVisible() else width
        if width // 4 < free < width:
            # As wide as the free part shows; the rest of the map goes on at the right
            shown = max(box.width(), box.height() * free / max(1, self.map_canvas.height()))
            middle = box.center().x()
            box.setXMinimum(middle - shown / 2)
            box.setXMaximum(middle - shown / 2 + shown * width / free)
        self.map_canvas.setExtent(box)
        self.map_canvas.refresh()

    def _section_clicked(self, item: QTableWidgetItem, *_):
        if self.route is None or self.map_canvas is None:
            return
        line = QgsGeometry.fromPolylineXY([QgsPointXY(*p) for p in self.route["sections"][item.row()]["points"]])
        self._zoom(line.boundingBox(), 0.3)
        self.map_canvas.flashGeometries([line], cd.geographic())

    # ------------------------------------------------------------------- save
    def _save_clicked(self, *_):
        folder = settings().value(f"{SETTINGS_GROUP}/Folder", "") or QDir.home().filePath("Documents")
        path, _ = QFileDialog.getSaveFileName(self, "Lưu đường cơ động", str(Path(folder) / "duong_co_dong.kml"),
                                              "Google Earth, điện thoại (*.kml);;GeoPackage (*.gpkg)")
        if path:
            self.save(path)

    def save(self, path: str) -> bool:
        if self._route_layer() is None:  # removed by hand from the layer panel
            self._show_route()
        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = "GPKG" if path.lower().endswith(".gpkg") else "KML"
        options.layerName = "duong_co_dong"
        if options.driverName == "KML":
            options.datasourceOptions = ["NameField=ten"]
        error, text, *_ = QgsVectorFileWriter.writeAsVectorFormatV3(self._route_layer(), path, QgsCoordinateTransformContext(),
                                                                    options)
        if error != QgsVectorFileWriter.WriterError.NoError:
            QMessageBox.warning(self, TITLE, f"Không lưu được đường: {text}")
            return False
        settings().setValue(f"{SETTINGS_GROUP}/Folder", str(Path(path).parent))
        notify_success(TITLE, "Đã lưu đường cơ động", path)
        return True

    def done(self, result: int):
        settings().setValue(f"{SETTINGS_GROUP}/Mode", self.mode_combo.currentData())
        self._stop()
        if self.clicks is not None:
            self.clicks.close()
        if self.route is None:
            self._remove_layers()
        if self._data is not None:
            self._data.cleanup()
            self._data = None
        super().done(result)
