"""Đường cơ động: two clicks on the map, and the quickest way between them for people on foot or a vehicle. Not in the
C++ app. It is found by vgeoint.ai.scripts.route (a separate process of the app's own Python).
"""

import json
import re
import tempfile
from pathlib import Path

from osgeo import gdal
from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsCoordinateTransformContext,
    QgsGeometry,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProject,
    QgsRendererCategory,
    QgsSimpleLineSymbolLayer,
    QgsVectorFileWriter,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QDir, Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
)

from vgeoint.ai.scripts import route, terrain
from vgeoint.app import coordinates as cd
from vgeoint.app import report_sections
from vgeoint.app.dialogs._feedback import notify_success
from vgeoint.app.dialogs._map_run import RED, MapRunDialog, keep_folder, temporary_folder
from vgeoint.app.dialogs.terrain import ProfileChart, number
from vgeoint.app.intel_report import lat_text, lon_text
from vgeoint.common.utils import get_icon, settings

TITLE = "Đường cơ động"
SCRIPT = "route.py"
SETTINGS_GROUP = "Route"
LAYER_PROPERTY = "vgeoint/route"  # "duong" or "diem"
MODES = (("wheeled", "Xe bánh lốp"), ("tracked", "Xe bánh xích"), ("foot", "Đi bộ"))
ROAD, BRIDGE, GROUND = "Đường có sẵn", "Cầu", "Ngoài đường"
KINDS = {"road": ROAD, "bridge": BRIDGE, "ground": GROUND}
LOOKS = ((ROAD, "#2a78d6", "solid"), (BRIDGE, "#8e44ad", "solid"), (GROUND, "#eb6834", "dash"))
NOTE = ("Thời gian là ước tính theo tốc độ giả định, chưa tính tắc đường, chướng ngại, đường một chiều. Không biết tải trọng "
        "cầu, tình trạng đường, chỗ ngầm, phà; mương và suối hẹp dưới 10 m có thể bị bỏ sót. Phải trinh sát lại ngoài "
        "thực địa.")


def duration(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    hours, minutes = divmod(minutes, 60)
    return f"{hours} giờ {minutes:02d} phút" if hours else f"{minutes} phút"


def distance(metres: float) -> str:
    return f"{number(metres / 1000, 1)} km" if metres >= 950 else f"{number(metres)} m"


class RouteDialog(MapRunDialog):
    TITLE, SCRIPT, RESULT, LAYER_PROPERTY = TITLE, SCRIPT, "route", LAYER_PROPERTY
    COMPACT, WIDE = (470, 250), (760, 640)
    FAILED = "Không tìm được đường. Hãy thử lại."

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent, map_canvas)
        self.route: dict | None = None  # self.points: where from, where to
        self._data: tempfile.TemporaryDirectory | None = None  # the area last looked at, for the next runs
        self.setWindowIcon(get_icon("mActionMeasure.svg"))
        self.resize(*self.COMPACT)
        self._build_ui()
        self._listen()
        self._say_next()
        self._update()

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

        self.pick_btn.clicked.connect(self._pick_clicked)
        self.save_btn = QPushButton("Lưu đường...", self)
        self.save_btn.setToolTip("KML để mở trên điện thoại, Google Earth; GeoPackage để mở trong phần mềm bản đồ")
        self.save_btn.clicked.connect(self._save_clicked)
        close_btn = QPushButton("Đóng", self)
        close_btn.clicked.connect(self.close)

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
        row.addWidget(self.report_btn)
        row.addWidget(self.save_btn)
        row.addWidget(close_btn)
        main.addLayout(row)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)

    def _say_next(self):
        if len(self.points) == 1:
            self._say("Bấm tiếp điểm đến.")
        elif not self.points:
            empty = self.map_canvas is not None and not self.map_canvas.layers()
            self._say("Bản đồ đang trống. Hãy mở ảnh có tọa độ, hoặc bật Ảnh nền trực tuyến trong mục Ảnh vệ tinh, rồi bấm hai "
                      "điểm." if empty else f"Hai điểm cách nhau tối đa {route.MAX_KM} km. Cần Internet để tải địa hình, "
                                            "sông nước và đường sá.")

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
        self.report_btn.setEnabled(self.route is not None)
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
            self._data = temporary_folder("duong_co_dong_")
        start, end = (f"{lon:.7f},{lat:.7f}" for lon, lat in self.points)
        self._start([f"--start={start}", f"--end={end}", "--mode", self.mode_combo.currentData(),
                     "--max_slope", str(self.slope_spin.value()), "--output", self._data.name], "Đang tìm đường...")

    # ----------------------------------------------------------------- result
    def _step(self, step: str) -> str:
        return super()._step(step) if step != "xong" else "Đang vẽ đường..."

    def _shown_layer(self):
        return self._route_layer()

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
    def _show_points(self):
        self._remove_layers("diem")
        layer = QgsVectorLayer("Point?crs=EPSG:4326&field=ten:string", "Điểm đi, điểm đến", "memory")
        self._features(layer, [([name], QgsGeometry.fromPointXY(QgsPointXY(*p)))
                               for name, p in zip(("Xuất phát", "Đến"), self.points)])
        layer.setRenderer(QgsCategorizedSymbolRenderer("ten", [
            QgsRendererCategory(name, QgsMarkerSymbol.createSimple(
                {"name": shape, "color": color, "outline_color": "white", "outline_width": "0.5", "size": "4.6"}), name)
            for name, shape, color in (("Xuất phát", "circle", "#0ca30c"), ("Đến", "square", RED))]))
        self._label(layer, "ten")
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
        report_sections.attach(layer, self.report_section(layer))
        self._put(layer, "duong")
        if self.map_canvas is not None:
            self._zoom(layer.extent())

    def _route_layer(self):
        return next((lyr for lyr in QgsProject.instance().mapLayers().values()
                     if lyr.customProperty(LAYER_PROPERTY) == "duong"), None)

    def _section_clicked(self, item: QTableWidgetItem, *_):
        if self.route is None or self.map_canvas is None:
            return
        line = QgsGeometry.fromPolylineXY([QgsPointXY(*p) for p in self.route["sections"][item.row()]["points"]])
        self._zoom(line.boundingBox(), 0.3)
        self.map_canvas.flashGeometries([line], cd.geographic())

    # ----------------------------------------------------------------- report
    def report_rows(self) -> tuple[list[list[str]], bool]:
        """(rows, whether short pieces were left out): the pieces of one road that follow each other are one row."""
        merged: list[dict] = []
        for s in self.route["sections"]:
            last = merged[-1] if merged else None
            if last and last["kind"] == s["kind"] != "ground" and last["name"] == s["name"]:
                last["length"] += s["length"]
                last["seconds"] += s["seconds"]
            else:
                merged.append(dict(s))
        shown = merged
        if len(merged) > report_sections.MOST_ROWS:
            shown = [s for s in merged if s["kind"] == "bridge" or s["length"] >= 200]
        rows = []
        for i, s in enumerate(shown, 1):
            name = s["name"] or "(chưa có tên)"
            if s["kind"] == "ground":
                name = f"{s['name']}, dốc nhất {number(s['slope'])}°"
            rows.append([str(i), KINDS[s["kind"]], name, distance(s["length"]),
                         duration(s["seconds"]) if s["seconds"] >= 60 else "dưới 1 phút"])
        return rows, len(shown) < len(merged)

    def report_section(self, layer) -> dict:
        r = self.route
        start, end = (f"{lat_text(lat)}, {lon_text(lon)}" for lon, lat in self.points)
        text = re.sub("<.*?>", "", self.headline().replace("<br>", " "))
        # What the dialog advises has no place in a report
        text = text.split(" Hãy đổi loại")[0]
        rows, shorter = self.report_rows()
        used = {s["kind"] for s in r["sections"]}
        legend = [["#0ca30c", "circle", "Xuất phát"], [RED, "square", "Đến"]]
        legend += [[color, "line", name] for name, color, _ in LOOKS if name in {KINDS[k] for k in used}]
        points = [p for s in r["sections"] for p in s["points"]] + [list(p) for p in self.points]
        extent = [f(p[i] for p in points) for f, i in ((min, 0), (min, 1), (max, 0), (max, 1))]
        marks = next((lyr.id() for lyr in QgsProject.instance().mapLayers().values()
                      if lyr.customProperty(LAYER_PROPERTY) == "diem"), "")
        figures = [{"caption": "Sơ đồ đường cơ động", "title": "Sơ đồ đường cơ động", "legend": legend,
                    "layers": [layer.id(), marks], "extent": extent,
                    "background": str(Path(self._data.name) / route.BACKGROUND) if self._data is not None else ""}]
        if self.chart.distances is not None:
            figures.append({"caption": "Độ cao dọc đường cơ động", "profile": {
                "distances": report_sections.thinned(self.chart.distances),
                "heights": report_sections.thinned(self.chart.heights)}})
        return {"key": SCRIPT, "name": f"{TITLE}: {distance(r['length'])}, {duration(r['seconds'])}", "heading": TITLE,
                "source": "Copernicus DEM (độ cao 30 m), ESA WorldCover (lớp phủ 10 m), © OpenStreetMap contributors (đường, cầu)",
                "figures": figures, "paragraphs": [
                    f"Điểm xuất phát: {start}. Điểm đến: {end} (WGS-84). Độ dốc tối đa khi đi ngoài đường: "
                    f"{number(r['max_slope'])}°.", f"Kết quả: {text}", NOTE],
                "tables": [{"caption": "Các đoạn của đường cơ động" + (" (không ghi các đoạn dưới 200 m, trừ cầu)" if shorter
                                                                      else ""),
                            "headers": ["STT", "Loại", "Đi qua", "Dài", "Thời gian"], "rows": rows,
                            "widths": [8, 20, 40, 14, 18], "aligns": "cllcc"}]}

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
            if self.route is None:
                self._data.cleanup()
            else:
                keep_folder(self._data)  # its picture of the ground is for a report
            self._data = None
        super().done(result)
