"""Đường cơ động: two clicks on the map, and the quickest way between them for people on foot or a vehicle, around flooded or
burning zones and the bridges and roads that are marked as broken. Not in the C++ app. It is found by vgeoint.ai.scripts.route (a separate process of the app's own Python).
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
    QgsSingleSymbolRenderer,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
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
from vgeoint.ai.scripts.bases import distance_km
from vgeoint.app import coordinates as cd
from vgeoint.app import report_sections
from vgeoint.app.dialogs._feedback import notify_success
from vgeoint.app.dialogs._map_run import RED, MapRunDialog, keep_folder, temporary_folder
from vgeoint.app.dialogs.sea_monitor import PASS_PROPERTY
from vgeoint.app.dialogs.terrain import ProfileChart, number
from vgeoint.app.intel_report import lat_text, lon_text
from vgeoint.common.utils import get_icon, settings

TITLE = "Đường cơ động"
SCRIPT = "route.py"
SETTINGS_GROUP = "Route"
LAYER_PROPERTY = "vgeoint/route"  # "duong", "diem", "thuong" (the usual way, beside a detour) or "hong" (marked places)
MODES = (("wheeled", "Xe bánh lốp"), ("tracked", "Xe bánh xích"), ("foot", "Đi bộ"))
ROAD, BRIDGE, GROUND = "Đường có sẵn", "Cầu", "Ngoài đường"
KINDS = {"road": ROAD, "bridge": BRIDGE, "ground": GROUND}
LOOKS = ((ROAD, "#2a78d6", "solid"), (BRIDGE, "#8e44ad", "solid"), (GROUND, "#eb6834", "dash"))
USUAL_COLOR = "#5f6b7a"
LIMITS = {"vùng ngập": "Vùng ngập lấy từ ảnh radar lúc chụp: có thể sót nước giữa nhà cửa, dưới tán cây, và nước có thể đã lên hoặc rút. "
                       "Cầu được coi là cao hơn mặt nước.",
          "vùng cháy": "Vùng cháy là lúc ảnh chụp, đám cháy có thể đã lan."}
CLICK = 14  # pixels: a mark means the bridge or the road this near to the click
NOTE = ("Thời gian là ước tính theo tốc độ giả định, chưa tính tắc đường, chướng ngại, đường một chiều. Không biết tải trọng "
        "cầu, tình trạng đường, chỗ ngầm, phà; mương và suối hẹp dưới 10 m có thể bị bỏ sót. Phải trinh sát lại ngoài "
        "thực địa.")


def duration(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    hours, minutes = divmod(minutes, 60)
    return f"{hours} giờ {minutes:02d} phút" if hours else f"{minutes} phút"


def distance(metres: float) -> str:
    return f"{number(metres / 1000, 1)} km" if metres >= 950 else f"{number(metres)} m"


def zone_kind(layer) -> str:
    """What a layer that may be avoided holds; "" for the others."""
    if not isinstance(layer, QgsVectorLayer) or layer.geometryType() != QgsWkbTypes.GeometryType.PolygonGeometry:
        return ""
    key = str(layer.customProperty(PASS_PROPERTY) or "")
    if key:  # of a monitoring: ships are no obstacle, and "|report" are the largest zones once more
        if key.endswith("|report"):
            return ""
        return next((kind for part, kind in (("layername=flood", "vùng ngập"), ("layername=fire", "vùng cháy"))
                     if part in layer.source()), "")
    return "" if report_sections.of_a_tool(layer) else "vùng phải tránh"


class RouteDialog(MapRunDialog):
    TITLE, SCRIPT, RESULT, LAYER_PROPERTY = TITLE, SCRIPT, "route", LAYER_PROPERTY
    GROUP = TITLE
    COMPACT, WIDE = (520, 300), (760, 680)
    FAILED = "Không tìm được đường. Hãy thử lại."

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent, map_canvas)
        self.route: dict | None = None  # self.points: where from, where to
        self._data: tempfile.TemporaryDirectory | None = None  # the area last looked at, for the next runs
        self.marks: list[tuple[float, float, float]] = []  # broken places: lon, lat, metres within which the road is
        self._marking = False  # the clicks on the map are marks, not the two points
        self._word = ""  # what the last run avoided
        self.setWindowIcon(get_icon("mActionMeasure.svg"))
        self.resize(*self.COMPACT)
        self._build_ui()
        self._listen()
        project = QgsProject.instance()
        for signal in (project.layersAdded, project.layersRemoved):
            signal.connect(self._fill_zones)
        self._fill_zones()
        self._choose_zone()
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

        self.avoid_combo = QComboBox(self)
        self.avoid_combo.setToolTip("Vùng ngập, vùng cháy của các công cụ giám sát, hoặc lớp vùng bất kỳ trên bản đồ")
        self.avoid_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.avoid_combo.currentIndexChanged.connect(self._changed)
        self.mark_btn = QPushButton("Đánh dấu chỗ hỏng", self)
        self.mark_btn.setCheckable(True)
        self.mark_btn.setToolTip("Rồi bấm vào cầu, đoạn đường bị hỏng hoặc bị cấm trên bản đồ; bấm lại vào dấu để bỏ")
        self.mark_btn.clicked.connect(self._mark_clicked)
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
        note = self.note = QLabel(self.details)
        self._say_limits()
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
        row = QHBoxLayout()
        row.addWidget(QLabel("Tránh:", self))
        row.addWidget(self.avoid_combo, 1)
        row.addWidget(self.mark_btn)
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
        if self._marking and not active:  # another tool of the map was chosen
            self._marking = False
        self.mark_btn.setEnabled(self.clicks is not None)
        self.mark_btn.setChecked(self._marking)
        self.mark_btn.setText("Xong đánh dấu" if self._marking else
                              f"Đánh dấu chỗ hỏng ({len(self.marks)})" if self.marks else "Đánh dấu chỗ hỏng")
        active = active and not self._marking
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
            self._remove_layers("diem")  # the broken places stay
            self._say_next()
        self._marking = False
        self.clicks.start()
        self._update()

    def _map_clicked(self, lon: float, lat: float, *_):
        if self._marking:
            self._mark(lon, lat)
            return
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

    # ---------------------------------------------------------- what to avoid
    def _fill_zones(self, *_):
        """The layers of zones on the map now, the monitored ones first; what was chosen stays chosen."""
        chosen, combo = self.avoid_combo.currentData(), self.avoid_combo
        found = []
        layers = [node.layer() for node in QgsProject.instance().layerTreeRoot().findLayers()]
        # A layer just added has no place in the layer panel yet
        for layer in [*layers, *(lyr for lyr in QgsProject.instance().mapLayers().values() if lyr not in layers)]:
            kind = zone_kind(layer)
            if kind:
                found.append((kind == "vùng phải tránh", layer.name(), layer.id()))
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("Không tránh vùng nào", "")
        for _, name, key in sorted(found, key=lambda f: f[0]):
            combo.addItem(name, key)
        combo.setCurrentIndex(max(0, combo.findData(chosen)))
        combo.blockSignals(False)

    def _choose_zone(self):
        """At first: the flood or the fires that the map shows. Land that has burnt can be driven through."""
        for node in QgsProject.instance().layerTreeRoot().findLayers():
            layer = node.layer()
            if node.isVisible() and zone_kind(layer) in ("vùng ngập", "vùng cháy") and "Cháy Sentinel-2" not in layer.name():
                self.avoid_combo.blockSignals(True)
                self.avoid_combo.setCurrentIndex(max(0, self.avoid_combo.findData(layer.id())))
                self.avoid_combo.blockSignals(False)
                return

    def avoided_layer(self):
        return QgsProject.instance().mapLayer(self.avoid_combo.currentData() or "")

    def _mark_clicked(self, *_):
        self._marking = not self._marking
        if self._marking:
            self.clicks.start()
            self._say("Bấm vào cầu hoặc đoạn đường bị hỏng, bị cấm. Bấm lại vào dấu để bỏ, xong thì bấm “Xong đánh dấu”.")
        elif len(self.points) == 2:
            self.clicks.stop()
            if self.route is not None:
                self._say(self.headline(), strong=True)
        else:
            self._say_next()  # the clicks go on with the two points
        self._update()

    def _mark(self, lon: float, lat: float):
        near = self._click_metres()
        kept = [m for m in self.marks if 1000 * distance_km((lon, lat), m[:2]) > near]
        self.marks = kept if len(kept) < len(self.marks) else [*self.marks, (lon, lat, near)]
        self._show_marks()
        self._update()
        self._changed()

    def _click_metres(self) -> float:
        """The size of a click on the ground, at the scale of the map now."""
        view = self.map_canvas.mapSettings()
        middle, crs = view.extent().center(), view.destinationCrs()
        a, b = (cd.convert(middle.x() + dx, middle.y(), crs, cd.geographic()) for dx in (0, CLICK * view.mapUnitsPerPixel()))
        return min(500.0, max(30.0, 1000 * distance_km(a, b)))

    def _write_avoided(self) -> list[str]:
        """The arguments of the script for what is to be avoided; the zones are written out, whatever they are kept in."""
        layer, folder = self.avoided_layer(), Path(self._data.name)
        self._word = zone_kind(layer) if layer is not None else ""
        if layer is None and not self.marks:
            return []
        zones = ""
        if layer is not None:
            zones = str(folder / f"tranh_{len(list(folder.glob('tranh_*.gpkg')))}.gpkg")  # the last one may still be read
            options = QgsVectorFileWriter.SaveVectorOptions()
            options.driverName, options.attributes, options.skipAttributeCreation = "GPKG", [], True
            error, text, *_ = QgsVectorFileWriter.writeAsVectorFormatV3(layer, zones, QgsCoordinateTransformContext(), options)
            if error != QgsVectorFileWriter.WriterError.NoError:
                raise RuntimeError(f"Không đọc được vùng phải tránh: {text}")
        path = folder / "tranh.json"
        path.write_text(json.dumps({"zones": zones, "marks": self.marks}), encoding="utf-8")
        return ["--avoid", str(path)]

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
        try:
            avoided = self._write_avoided()
        except RuntimeError as e:
            self._say(str(e), wrong=True)
            return
        start, end = (f"{lon:.7f},{lat:.7f}" for lon, lat in self.points)
        self._start([f"--start={start}", f"--end={end}", "--mode", self.mode_combo.currentData(),
                     "--max_slope", str(self.slope_spin.value()), "--output", self._data.name, *avoided], "Đang tìm đường...")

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
        self._say_limits()
        self._show_usual()
        self._show_route()
        self._say(self.headline(), strong=True)
        self._update()

    def headline(self) -> str:
        r = self.route
        ground = r["length"] - r["road"]
        avoid = r.get("avoid")
        detour = avoid is not None and avoid["state"] == "detour"
        text = (f"<b>{'Đường tránh ' if detour else ''}{distance(r['length'])}, khoảng {duration(r['seconds'])}</b> "
                f"({self.mode_combo.currentText().lower()}). ")
        if avoid is not None:
            text = self.avoid_text(avoid, text)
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

    def avoid_text(self, avoid: dict, text: str) -> str:
        """The first words of the result, when something was to be avoided."""
        r, word = self.route, self._word or "chỗ đánh dấu hỏng"
        through = f"qua {distance(avoid['metres'])} {word if not self.marks or not self._word else word + ' hoặc chỗ đánh dấu hỏng'}"
        if avoid["state"] == "detour":
            usual = avoid["usual"]
            # In minutes as they are told, so that the difference is that of the two numbers read
            longer, later = r["length"] - usual["length"], 60 * (round(r["seconds"] / 60) - round(usual["seconds"] / 60))
            text += (f"Đường bình thường {distance(usual['length'])}, {duration(usual['seconds'])} nhưng {through}. Đường tránh "
                     + (f"dài hơn {distance(longer)}" if longer >= 50 else f"ngắn hơn {distance(-longer)}" if longer <= -50 else
                        "dài tương đương") + (f", lâu hơn {duration(later)}" if later >= 30 else "") + ".<br>")
        elif avoid["state"] == "same":
            text += f"Đường bình thường không qua {word}, không phải đi tránh.<br>"
        else:
            more = (" Chưa tải được dữ liệu của khu vực rộng hơn nên có thể vẫn còn đường; hãy thử lại sau ít phút." if avoid.get("narrow")
                    else "")
            text = (f"<span style='color:{RED}'><b>Không tìm được đường tránh.</b></span> {avoid['reason']}.{more} Đường đang vẽ là đường "
                    f"bình thường, {through}:<br>{text}")
        names = [m["name"] or ("cầu chưa có tên" if m["kind"] == "bridge" else "đường chưa có tên") for m in avoid["marks"] if m["kind"]]
        if names:
            text += f"Đã đánh dấu hỏng: {', '.join(dict.fromkeys(names))}.<br>"
        lost = sum(not m["kind"] for m in avoid["marks"])
        if lost:
            text += f"{lost} dấu không nằm gần cầu, đường nào; chỉ tránh chỗ đất quanh đó.<br>"
        return text

    def _clear_route(self):
        self.route = None
        self.table.setRowCount(0)
        self.chart.set_profile(None, None)
        self._remove_layers("duong", "thuong")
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

    def folder(self) -> str:
        """Of the heights and the picture of the ground for this way: a long detour has its own, larger area."""
        return self.route.get("data") or (self._data.name if self._data is not None else "")

    def _fill_chart(self):
        try:
            ds = gdal.Open(str(Path(self.folder()) / "dem.tif"))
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

    def _show_marks(self):
        self._remove_layers("hong")
        if not self.marks:
            return
        layer = QgsVectorLayer("Point?crs=EPSG:4326&field=ten:string", "Chỗ hỏng, cấm", "memory")
        known = (self.route or {}).get("avoid", {}).get("marks", [])
        names = [m["name"] for m in known] if len(known) == len(self.marks) else [""] * len(self.marks)
        self._features(layer, [([name], QgsGeometry.fromPointXY(QgsPointXY(*m[:2]))) for name, m in zip(names, self.marks)])
        layer.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple(
            {"name": "cross2", "color": RED, "outline_color": RED, "outline_width": "1.1", "size": "4.6"})))
        self._label(layer, "ten")
        self._put(layer, "hong")

    def _show_usual(self):
        self._remove_layers("thuong")
        usual = self.route.get("avoid", {}).get("usual")
        if not usual:
            return
        layer = QgsVectorLayer("LineString?crs=EPSG:4326&field=dai_m:double", "Đường bình thường", "memory")
        self._features(layer, [([usual["length"]], QgsGeometry.fromPolylineXY([QgsPointXY(*p) for line in usual["lines"] for p in line]))])
        layer.setRenderer(QgsSingleSymbolRenderer(QgsLineSymbol.createSimple(
            {"line_color": USUAL_COLOR, "line_width": "0.9", "line_style": "dash"})))
        self._put(layer, "thuong")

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
            box = layer.extent()
            usual = self._layer("thuong")
            if usual is not None:
                box.combineExtentWith(usual.extent())
            self._zoom(box)

    def _layer(self, kind: str):
        return next((lyr for lyr in QgsProject.instance().mapLayers().values() if lyr.customProperty(LAYER_PROPERTY) == kind), None)

    def _route_layer(self):
        return self._layer("duong")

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

    def limits(self) -> str:
        """What the result does not know, with what holds for the avoided zones."""
        return f"{LIMITS.get(self._word, '')} {NOTE}".strip()

    def _say_limits(self):
        self.note.setText(self.limits() + " Nguồn: Copernicus DEM, ESA WorldCover, © OpenStreetMap contributors.")

    def _marks_for_report(self):
        """The marks, which are drawn before the way is."""
        self._show_marks()
        return self._layer("hong")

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
        usual, zones = r.get("avoid", {}).get("usual"), self.avoided_layer() if r.get("avoid") else None
        points = [p for s in r["sections"] for p in s["points"]] + [list(p) for p in self.points]
        if usual:
            legend.append([USUAL_COLOR, "line", "Đường bình thường"])
            points += [p for line in usual["lines"] for p in line]
        if self.marks and r.get("avoid"):
            legend.append([RED, "cross_fill", "Chỗ hỏng, cấm"])
            points += [list(m[:2]) for m in self.marks]
        if zones is not None:
            symbol = zones.renderer().symbol() if isinstance(zones.renderer(), QgsSingleSymbolRenderer) else None
            legend.append([symbol.color().name() if symbol is not None else "#0078ff", "area",
                           f"{self._word[0].upper()}{self._word[1:]}" if self._word else "Vùng phải tránh"])
        under = [self._marks_for_report(), self._layer("thuong"), zones]
        extent = [f(p[i] for p in points) for f, i in ((min, 0), (min, 1), (max, 0), (max, 1))]
        extent[2] += 0.1 * (extent[2] - extent[0])  # the names stand to the right of their points
        marks = next((lyr.id() for lyr in QgsProject.instance().mapLayers().values()
                      if lyr.customProperty(LAYER_PROPERTY) == "diem"), "")
        figures = [{"caption": "Sơ đồ đường cơ động", "title": "Sơ đồ đường cơ động", "legend": legend,
                    "layers": [marks, layer.id(), *(lyr.id() for lyr in under if lyr is not None)], "extent": extent,
                    "background": str(Path(self.folder()) / route.BACKGROUND) if self.folder() else ""}]
        if self.chart.distances is not None:
            figures.append({"caption": "Độ cao dọc đường cơ động", "profile": {
                "distances": report_sections.thinned(self.chart.distances),
                "heights": report_sections.thinned(self.chart.heights)}})
        return {"key": SCRIPT, "name": f"{TITLE}: {distance(r['length'])}, {duration(r['seconds'])}", "heading": TITLE,
                "source": "Copernicus DEM (độ cao 30 m), ESA WorldCover (lớp phủ 10 m), © OpenStreetMap contributors (đường, cầu)",
                "figures": figures, "paragraphs": [
                    f"Điểm xuất phát: {start}. Điểm đến: {end} (WGS-84). Độ dốc tối đa khi đi ngoài đường: "
                    f"{number(r['max_slope'])}°.", f"Kết quả: {text}", self.limits()],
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
        project = QgsProject.instance()
        for signal in (project.layersAdded, project.layersRemoved):
            try:
                signal.disconnect(self._fill_zones)
            except TypeError:  # closed twice
                pass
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
