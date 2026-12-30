"""Bãi đáp trực thăng: a click on the map, and the open level places around it where a helicopter may land. Not in the C++
app. They are found by vgeoint.ai.scripts.landing (a separate process of the app's own Python).
"""

import json
import math
import re
import tempfile
from pathlib import Path

from qgis.core import (
    QgsCoordinateTransformContext,
    QgsFillSymbol,
    QgsGeometry,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsSingleSymbolRenderer,
    QgsVectorFileWriter,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QDir
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from vgeoint.ai.scripts import landing, route
from vgeoint.app import coordinates as cd
from vgeoint.app import report_sections
from vgeoint.app.dialogs._feedback import notify_success
from vgeoint.app.dialogs._map_run import RED, MapRunDialog, keep_folder, temporary_folder
from vgeoint.app.dialogs.route import distance
from vgeoint.app.dialogs.terrain import number
from vgeoint.app.intel_report import lat_text, lon_text
from vgeoint.common.utils import get_icon, settings

TITLE = "Tìm bãi đáp trực thăng"
GROUP = "Bãi đáp trực thăng"  # in the layer panel
SCRIPT = "landing.py"
SETTINGS_GROUP = "Landing"
LAYER_PROPERTY = "vgeoint/landing"  # "anh", "vung", "vong", "huong" or "bai"
BLUE, GREEN, ORANGE = "#2a78d6", "#0ca30c", "#eb6834"
SHORT = ("B", "ĐB", "Đ", "ĐN", "N", "TN", "T", "TB")  # landing.SIDES
ARROW = 250  # metres, of the lines at the open sides
HEADERS = ["Bãi", "Tọa độ (WGS-84)", "Trống", "Dốc nhất", "Nền đất", "Phía bay vào thoáng", "Đường gần nhất", "Điểm"]
SCORE = ("Trên 100: khoảng trống rộng hơn yêu cầu 25, phẳng 25, nhiều phía thoáng 25,\n"
         "nền cỏ hoặc đất trống 15 (ruộng tính một nửa, nền ướt trừ thêm), gần đường bộ 10")
NOTE = ("Chỉ là gợi ý để chọn nơi trinh sát, không thay cho kiểm tra thực địa. Lớp phủ mặt đất năm 2021 được đối chiếu với ảnh "
        "Sentinel-2 mới để bỏ nơi đã xây, làm đường hoặc ngập nước. Dữ liệu nét 10 m nên không thấy cây lẻ, cột, dây hạ thế, mô "
        "đất, nền yếu. Chiều cao cây, nhà, đường dây điện là giả định.")
SOURCE = ("Copernicus DEM (độ cao 30 m), ESA WorldCover 2021 (lớp phủ 10 m), ảnh Sentinel-2 (10 m), © OpenStreetMap "
          "contributors (đường, đường dây điện)")


def sides_text(sides: list[bool]) -> str:
    return "mọi phía" if all(sides) else ", ".join(name for name, is_open in zip(SHORT, sides) if is_open)


def ground_text(p: dict) -> str:
    return p["ground"] + (", ướt" if p["wet"] else "") + ("" if p["checked"] else " (chưa đối chiếu ảnh mới)")


def moved(lon: float, lat: float, metres: float, degrees: float) -> QgsPointXY:
    """The point at `metres` from another one; 0 degrees is north."""
    angle = math.radians(degrees)
    return QgsPointXY(lon + metres * math.sin(angle) / (111320 * math.cos(math.radians(lat))),
                      lat + metres * math.cos(angle) / 110574)


def circle(lon: float, lat: float, radius: float) -> QgsGeometry:
    return QgsGeometry.fromPolygonXY([[moved(lon, lat, radius, a) for a in range(0, 361, 5)]])


class LandingDialog(MapRunDialog):
    TITLE, SCRIPT, RESULT, LAYER_PROPERTY = TITLE, SCRIPT, "landing", LAYER_PROPERTY
    COMPACT, WIDE = (480, 270), (860, 640)
    FAILED = "Không tìm được bãi đáp. Hãy thử lại."

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent, map_canvas)
        self.found: dict | None = None  # self.points: the middle of the area
        self._data: tempfile.TemporaryDirectory | None = None  # the area last looked at, for the next runs
        self.setWindowIcon(get_icon("Engine/Airplane.svg"))
        self.resize(*self.COMPACT)
        self._build_ui()
        self._listen()
        self._say_next()
        self._update()

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        def spin(key, low, high, default, suffix, tip, step=1):
            box = QSpinBox(self)
            box.setRange(low, high)
            box.setSingleStep(step)
            box.setSuffix(suffix)
            box.setToolTip(tip)
            box.setValue(int(settings().value(f"{SETTINGS_GROUP}/{key}", default)))
            box.valueChanged.connect(self._changed)
            return box

        self.radius_spin = spin("Radius", 1, landing.MAX_KM, 5, " km", "Tìm trong vòng tròn này quanh điểm bấm trên bản đồ")
        self.size_spin = spin("Diameter", 20, 300, 50, " m", "Đường kính khoảng trống tối thiểu, không có cây, nhà, nước, đường\n"
                              "sá, đường dây điện. Đặt theo quy định cho loại máy bay sử dụng.", 5)
        self.slope_spin = spin("Slope", 1, 20, 7, "°", "Không chỗ nào trong bãi dốc hơn mức này. Đặt theo quy định cho loại\n"
                               "máy bay sử dụng.")
        self.fields_check = QCheckBox("Tính cả ruộng, đất trồng", self)
        self.fields_check.setToolTip("Bỏ chọn khi ruộng đang ngập nước hoặc nền yếu: chỉ còn đồng cỏ, đất trống")
        self.fields_check.setChecked(str(settings().value(f"{SETTINGS_GROUP}/Fields", "true")) == "true")
        self.fields_check.toggled.connect(self._changed)

        self.pick_btn.clicked.connect(self._pick_clicked)
        self.save_btn = QPushButton("Lưu bãi đáp...", self)
        self.save_btn.setToolTip("KML để mở trên điện thoại, Google Earth; GeoPackage để mở trong phần mềm bản đồ")
        self.save_btn.clicked.connect(self._save_clicked)
        close_btn = QPushButton("Đóng", self)
        close_btn.clicked.connect(self.close)

        self.table = QTableWidget(0, len(HEADERS), self.details)
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.horizontalHeaderItem(len(HEADERS) - 1).setToolTip(SCORE)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setToolTip("Bấm vào một dòng để xem bãi đó trên bản đồ")
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.itemClicked.connect(self._place_clicked)
        note = QLabel(f"{NOTE} Nguồn: {SOURCE}.", self.details)
        note.setWordWrap(True)
        layout = QVBoxLayout(self.details)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.table, 1)
        layout.addWidget(note)

        main = QVBoxLayout(self)
        row = QHBoxLayout()
        left, right = QFormLayout(), QFormLayout()
        left.addRow("Bán kính tìm:", self.radius_spin)
        left.addRow("Dốc tối đa:", self.slope_spin)
        right.addRow("Khoảng trống:", self.size_spin)
        right.addRow(self.fields_check)
        row.addLayout(left, 1)
        row.addSpacing(16)
        row.addLayout(right, 1)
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
        empty = self.map_canvas is not None and not self.map_canvas.layers()
        self._say("Bản đồ đang trống. Hãy mở ảnh có tọa độ, hoặc bật Ảnh nền trực tuyến trong mục Ảnh vệ tinh, rồi bấm vào giữa "
                  "khu vực." if empty else "Bấm vào giữa khu vực cần tìm. Cần Internet để tải địa hình, lớp phủ, đường sá.")

    def _update(self, *_):
        active = self.clicks is not None and self.clicks.active()
        self.pick_btn.setEnabled(self.clicks is not None)
        self.pick_btn.setText("⌖  Hãy bấm vào giữa khu vực trên bản đồ" if active else
                              "⌖  Chọn khu vực khác" if self.points else "⌖  Chọn khu vực trên bản đồ")
        for button in (self.save_btn, self.report_btn):
            button.setEnabled(bool(self.places()))
        self.details_btn.setEnabled(bool(self.places()) or self.details_btn.isChecked())

    def places(self) -> list[dict]:
        return self.found["places"] if self.found else []

    # -------------------------------------------------------------------- run
    def _pick_clicked(self, *_):
        self.clicks.start()  # never turns the picking off
        self._update()

    def _map_clicked(self, lon: float, lat: float, *_):
        self.points = [(lon, lat)]
        self.clicks.stop()
        self.compute()
        self._show_area()
        self._update()

    def _changed(self, *_):
        if self.points:
            self._again.start()

    def compute(self, *_):
        if not self.points:
            return
        self._stop()
        self._clear()
        if self._data is None:
            self._data = temporary_folder("bai_dap_")
        lon, lat = self.points[0]
        self._start([f"--centre={lon:.7f},{lat:.7f}", "--radius", str(self.radius_spin.value()), "--diameter",
                     str(self.size_spin.value()), "--max_slope", str(self.slope_spin.value()),
                     *(["--fields"] if self.fields_check.isChecked() else []), "--output", self._data.name],
                    "Đang tìm bãi đáp...")

    # ----------------------------------------------------------------- result
    def _step(self, step: str) -> str:
        return super()._step(step) if step != "xong" else "Đang vẽ..."

    def _shown_layer(self):
        return self._layer("vung")

    def load(self, path: str):
        self.found = json.loads(Path(path).read_text(encoding="utf-8"))
        self._fill_table()
        self._show_places()
        self._say(self.headline(), strong=True)
        self._update()

    def headline(self) -> str:
        r, places = self.found, self.places()
        wanted = f"trống {number(r['diameter'])} m, dốc không quá {number(r['max_slope'])}°"
        if not places:
            text = f"<b>Không có bãi nào</b> {wanted} trong bán kính {number(r['radius'])} km."
            if r["closed"]:
                text += f" Có {r['closed']} chỗ đủ rộng nhưng bị che mọi phía."
            text += " Hãy tăng bán kính, giảm khoảng trống" + ("." if r["fields"] else " hoặc tính cả ruộng, đất trồng.")
        else:
            best = places[0]
            count = f"{len(places)} bãi tốt nhất" if len(places) == landing.WANTED else f"{len(places)} bãi"
            text = (f"<b>{count}</b> ({wanted}). Bãi 1: {ground_text(best)}, trống {number(best['wide'])} m, dốc "
                    f"{number(best['slope'], 1)}°, cách điểm chọn {distance(best['distance'])}.")
        if r["image"]:
            text += f" Đã đối chiếu ảnh ngày {r['image']['date']}."
        else:
            text += (f"<br><span style='color:{RED}'><b>Không có ảnh mới để đối chiếu</b>, nơi mới xây có thể bị tính là bãi "
                     "trống.</span>")
        if not r["ways_known"]:
            text += (f"<br><span style='color:{RED}'><b>Chưa tải được đường sá và đường dây điện</b>, nên chưa tránh được dây "
                     "điện. Hãy đổi một thông số để thử lại.</span>")
        return text

    def _clear(self):
        self.found = None
        self.table.setRowCount(0)
        self._remove_layers()
        self._update()

    @staticmethod
    def row_of(i: int, p: dict) -> list[str]:
        return [str(i), f"{lat_text(p['lat'])}, {lon_text(p['lon'])}", f"{number(p['wide'])} m", f"{number(p['slope'], 1)}°",
                ground_text(p), sides_text(p["sides"]), "–" if p["road"] is None else distance(p["road"]), str(p["score"])]

    def _fill_table(self):
        self.table.setRowCount(len(self.places()))
        for r, p in enumerate(self.places()):
            tip = f"MGRS {cd.mgrs(p['lon'], p['lat'])}, cao {number(p['height'])} m"
            if p["power"] is not None:
                tip += f", cách đường dây điện {distance(p['power'])}"
            for c, text in enumerate(self.row_of(r + 1, p)):
                item = QTableWidgetItem(text)
                item.setToolTip(tip)
                self.table.setItem(r, c, item)

    # ----------------------------------------------------------------- layers
    def _layer(self, kind: str):
        return next((lyr for lyr in QgsProject.instance().mapLayers().values()
                     if lyr.customProperty(LAYER_PROPERTY) == kind), None)

    def _group(self, make: bool = False):
        root = QgsProject.instance().layerTreeRoot()
        group = next((g for g in root.findGroups(True) if g.customProperty(LAYER_PROPERTY)), None)
        if group is None and make:
            group = root.insertGroup(0, GROUP)
            group.setCustomProperty(LAYER_PROPERTY, "nhom")
        return group

    def _show_image(self):
        """What the places look like now, under them."""
        image = self.found["image"]
        layer = QgsRasterLayer(image["path"], f"Ảnh Sentinel-2 {image['date']}", "gdal") if image else None
        if layer is not None and layer.isValid():
            layer.setCustomProperty(LAYER_PROPERTY, "anh")
            QgsProject.instance().addMapLayer(layer, False)
            self._group(make=True).insertLayer(-1, layer).setExpanded(False)

    def _put(self, layer, kind: str):
        layer.setCustomProperty(LAYER_PROPERTY, kind)
        layer.setCustomProperty("skipMemoryLayersCheck", 1)
        QgsProject.instance().addMapLayer(layer, False)
        self._group(make=True).insertLayer(0, layer)

    def _remove_layers(self, *kinds):
        super()._remove_layers(*kinds)
        group = self._group()
        if group is not None and not group.children():
            group.parent().removeChildNode(group)

    def _show_area(self):
        """At once after the click: where the places are looked for."""
        self._remove_layers("vung")
        layer = QgsVectorLayer("Polygon?crs=EPSG:4326&field=ten:string", "Khu vực tìm", "memory")
        radius = self.radius_spin.value()
        self._features(layer, [([f"Bán kính {radius} km"], circle(*self.points[0], radius * 1000))])
        layer.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(
            {"style": "no", "outline_color": ORANGE, "outline_width": "0.6", "outline_style": "dash"})))
        self._put(layer, "vung")
        if self.map_canvas is not None:
            self._zoom(layer.extent())

    def _show_places(self):
        places = self.places()
        self._remove_layers("vong", "huong", "bai", "anh")
        if self._layer("vung") is None:
            self._show_area()
        self._show_image()
        if not places:
            return
        size = self.found["diameter"]
        rings = QgsVectorLayer("Polygon?crs=EPSG:4326&field=bai:integer", "Phạm vi bãi", "memory")
        self._features(rings, [([i], circle(p["lon"], p["lat"], size / 2)) for i, p in enumerate(places, 1)])
        rings.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(
            {"color": "42,120,214,60", "outline_color": BLUE, "outline_width": "0.7"})))
        self._put(rings, "vong")

        ways = QgsVectorLayer("MultiLineString?crs=EPSG:4326&field=bai:integer&field=phia:string", "Phía bay vào thoáng", "memory")
        self._features(ways, [([i, sides_text(p["sides"])], QgsGeometry.fromMultiPolylineXY([
            [moved(p["lon"], p["lat"], size / 2, 45 * k), moved(p["lon"], p["lat"], size / 2 + ARROW, 45 * k)]
            for k, is_open in enumerate(p["sides"]) if is_open])) for i, p in enumerate(places, 1)])
        ways.setRenderer(QgsSingleSymbolRenderer(QgsLineSymbol.createSimple({"line_color": GREEN, "line_width": "0.8"})))
        ways.setScaleBasedVisibility(True)  # only noise when the whole area is seen
        ways.setMinimumScale(25000)
        self._put(ways, "huong")

        layer = QgsVectorLayer("Point?crs=EPSG:4326&field=ten:string&field=trong_m:integer&field=doc:double&field=nen_dat:string"
                               "&field=phia_thoang:string&field=duong_m:integer&field=diem:integer&field=mgrs:string", "Bãi đáp",
                               "memory")
        self._features(layer, [([f"Bãi {i}", p["wide"], p["slope"], ground_text(p), sides_text(p["sides"]), p["road"], p["score"],
                                 cd.mgrs(p["lon"], p["lat"])], QgsGeometry.fromPointXY(QgsPointXY(p["lon"], p["lat"])))
                               for i, p in enumerate(places, 1)])
        layer.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple(
            {"name": "circle", "color": BLUE, "outline_color": "white", "outline_width": "0.5", "size": "3.6"})))
        self._label(layer, "ten")
        report_sections.attach(layer, self.report_section(layer.id(), self._layer("vung").id()))
        self._put(layer, "bai")

    def _place_clicked(self, item: QTableWidgetItem, *_):
        if self.map_canvas is None or item.row() >= len(self.places()):
            return
        p = self.places()[item.row()]
        self._zoom(circle(p["lon"], p["lat"], self.found["diameter"] / 2 + ARROW).boundingBox(), 0.1)
        self.map_canvas.flashGeometries([circle(p["lon"], p["lat"], self.found["diameter"] / 2)], cd.geographic())

    # ----------------------------------------------------------------- report
    def report_section(self, layer: str, area: str) -> dict:
        r, places = self.found, self.places()
        lon, lat = r["centre"]
        box = circle(lon, lat, r["radius"] * 1000).boundingBox()
        text = re.sub("<.*?>", "", self.headline().replace("<br>", " ")).split(" Hãy đổi một")[0]
        legend = [[BLUE, "circle", "Bãi đáp"], [ORANGE, "line", "Khu vực tìm"]]
        return {"key": SCRIPT, "name": f"{GROUP}: {len(places)} bãi", "heading": GROUP, "source": SOURCE,
                "paragraphs": [f"Khu vực tìm: bán kính {number(r['radius'])} km quanh điểm {lat_text(lat)}, {lon_text(lon)} (WGS-84). "
                               "Điều kiện: không có cây, nhà, mặt nước, đường sá"
                               + (", đường dây điện" if r["ways_known"] else "")
                               + (" trong khoảng trống." if r["fields"] else ", ruộng trong khoảng trống."),
                               f"Kết quả: {text}",
                               f"Phía bay vào thoáng: trong {number(landing.APPROACH)} m tính từ mép bãi, không có vật nào cao quá "
                               f"đường dốc 1:{landing.RATIO}. " + NOTE],
                "figures": [{"caption": "Sơ đồ các bãi đáp", "title": "Sơ đồ các bãi đáp trực thăng", "legend": legend,
                             "layers": [layer, area], "extent": [box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()],
                             "background": r["image"]["path"] if r["image"] else
                             str(Path(self._data.name) / route.BACKGROUND) if self._data is not None else ""}],
                "tables": [{"caption": "Các bãi đáp, bãi tốt nhất trước", "headers": HEADERS,
                            "rows": [self.row_of(i, p) for i, p in enumerate(places, 1)],
                            "widths": [7, 23, 10, 10, 15, 15, 12, 8], "aligns": "clccllcc"}]}

    # ------------------------------------------------------------------- save
    def _save_clicked(self, *_):
        folder = settings().value(f"{SETTINGS_GROUP}/Folder", "") or QDir.home().filePath("Documents")
        path, _ = QFileDialog.getSaveFileName(self, "Lưu bãi đáp", str(Path(folder) / "bai_dap.kml"),
                                              "Google Earth, điện thoại (*.kml);;GeoPackage (*.gpkg)")
        if path:
            self.save(path)

    def save(self, path: str) -> bool:
        if self._layer("bai") is None:  # removed by hand from the layer panel
            self._show_places()
        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = "GPKG" if path.lower().endswith(".gpkg") else "KML"
        options.layerName = "bai_dap"
        if options.driverName == "KML":
            options.datasourceOptions = ["NameField=ten"]
        error, text, *_ = QgsVectorFileWriter.writeAsVectorFormatV3(self._layer("bai"), path, QgsCoordinateTransformContext(),
                                                                    options)
        if error != QgsVectorFileWriter.WriterError.NoError:
            QMessageBox.warning(self, TITLE, f"Không lưu được bãi đáp: {text}")
            return False
        settings().setValue(f"{SETTINGS_GROUP}/Folder", str(Path(path).parent))
        notify_success(TITLE, f"Đã lưu {len(self.places())} bãi đáp", path)
        return True

    def done(self, result: int):
        for key, value in (("Radius", self.radius_spin.value()), ("Diameter", self.size_spin.value()),
                           ("Slope", self.slope_spin.value()), ("Fields", "true" if self.fields_check.isChecked() else "false")):
            settings().setValue(f"{SETTINGS_GROUP}/{key}", value)
        self._stop()
        if self.clicks is not None:
            self.clicks.close()
        if not self.places():
            self._remove_layers()
        if self._data is not None:
            if self.places():
                keep_folder(self._data)  # its picture of the ground is for a report
            else:
                self._data.cleanup()
            self._data = None
        super().done(result)
