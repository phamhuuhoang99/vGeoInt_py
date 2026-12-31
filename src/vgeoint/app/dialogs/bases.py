"""Sân bay, doanh trại: a click on the map, and the airfields and military areas around it that the open map knows. Not in
the C++ app. They are found by vgeoint.ai.scripts.bases (a separate process of the app's own Python).
"""

import html
import json
import tempfile
import unicodedata
from pathlib import Path

from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsCoordinateTransformContext,
    QgsFillSymbol,
    QgsGeometry,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsPointXY,
    QgsProject,
    QgsProperty,
    QgsRendererCategory,
    QgsSingleSymbolRenderer,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import QDir, QSize, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QPixmap
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from vgeoint.ai.scripts import bases
from vgeoint.app import coordinates as cd
from vgeoint.app import report_sections
from vgeoint.app.basemaps import BASEMAPS
from vgeoint.app.dialogs._feedback import notify_success
from vgeoint.app.dialogs._signs import SIGNS, icon_of, symbol_of
from vgeoint.app.dialogs._ground_pictures import GroundPictures, as_html
from vgeoint.app.dialogs._map_run import MapRunDialog, keep_folder, temporary_folder
from vgeoint.app.dialogs.landing import circle
from vgeoint.app.dialogs.route import distance
from vgeoint.app.dialogs.terrain import number
from vgeoint.app.intel_report import lat_text, lon_text
from vgeoint.common.utils import get_icon, settings

TITLE = "Tìm sân bay, doanh trại"
GROUP = "Sân bay, doanh trại"  # in the layer panel
SCRIPT = "bases.py"
SETTINGS_GROUP = "Bases"
LAYER_PROPERTY = "vgeoint/bases"  # "vung", "khu" or "noi"
ORANGE = "#eb6834"
# group -> name, color, sign on the map, shown at first
LOOKS = {
    bases.AIR: ("Sân bay", "#2a78d6", "plane", True),
    bases.BARRACKS: ("Doanh trại, đơn vị", "#d03b3b", "flag", True),
    bases.UNKNOWN: ("Khu quân sự chưa rõ loại", "#7a7a7a", "question", True),
    bases.OFFICE: ("Cơ quan, trường, kho", "#8a5cd1", "building", False),
    bases.HELI: ("Bãi trực thăng", "#0ca30c", "heli", False),
}
HEADERS = ["Tên", "Loại", "Cách điểm chọn", "Diện tích", "Đường băng"]
NO_NAME = "(chưa có tên)"
IN_REPORT = 60  # rows of the table
NOTE = ("Lấy từ bản đồ mở OpenStreetMap do cộng đồng vẽ, không phải danh sách chính thức: có thể thiếu, cũ hoặc sai, ranh giới "
        "chỉ gần đúng; nơi không có trong kết quả chưa chắc là không có. Loại được xếp theo tên và nhãn trên bản đồ. Cần đối "
        "chiếu với ảnh trước khi dùng.")
SOURCE = "© OpenStreetMap contributors"


def plain(text: str) -> str:
    """Small letters without marks, to compare what is typed."""
    text = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    return "".join(c for c in text if not unicodedata.combining(c))


def runway_text(p: dict) -> str:
    """The longest runway, and how many there are."""
    runways = p["runways"]
    if not runways:
        return "chưa rõ" if p["group"] == bases.AIR else ""
    best = runways[0]
    text = f"{number(best['length'])} m" + (f", {best['surface']}" if best["surface"] else "")
    return text if len(runways) == 1 else f"{len(runways)} đường, dài nhất {text}"


def name_text(p: dict) -> str:
    return p["name"] or NO_NAME


def area_text(p: dict) -> str:
    if p["hectares"] is None:
        return ""
    return f"{number(p['hectares'], 0 if p['hectares'] >= 10 else 1)} ha" if p["hectares"] >= 0.1 else "dưới 0,1 ha"


class BasesDialog(MapRunDialog):
    """Also the frame of the other tools that look things up on the open map (infrastructure.py): they have their own names,
    groups and texts."""
    TITLE, SCRIPT, RESULT, LAYER_PROPERTY = TITLE, SCRIPT, "bases", LAYER_PROPERTY
    GROUP, SETTINGS_GROUP, ICON, TEMPLATE = GROUP, SETTINGS_GROUP, "Engine/Airplane.svg", "bases"
    LOOKS, HEADERS, NOTE, FILE = LOOKS, HEADERS, NOTE, "san_bay_doanh_trai"
    RADIUS = (5, 50, bases.MAX_KM)  # least, at first, most
    LARGE = bases.AIR  # the group whose names are written first
    SOURCE = SOURCE
    PRIORITY = ""  # an expression, where not the group but something else decides that
    SIZES = {bases.AIR: 7, bases.BARRACKS: 5, bases.UNKNOWN: 4.5, bases.OFFICE: 4.5, bases.HELI: 5}  # millimetres, on the map; 3 for others
    RIGHT = (2, 3)  # columns of numbers
    FIELDS = ("&field=ten:string&field=loai:string&field=nhom:string&field=cach_km:double&field=dien_tich_ha:double"
              "&field=duong_bang:string&field=icao:string&field=mgrs:string&field=osm:string&field=nhan:string")
    COMPACT, WIDE = (560, 270), (860, 700)
    PICTURES = True  # a column of satellite images, not for the other tools
    THUMB = QSize(144, 96)
    FAILED = "Không tìm được. Hãy thử lại."

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent, map_canvas)
        self.found: dict | None = None  # self.points: the middle of the area
        self._data: tempfile.TemporaryDirectory | None = None
        self.setWindowIcon(get_icon(self.ICON))
        self.resize(*self.COMPACT)
        self._build_ui()
        self._listen()
        self._say_next()
        self._update()

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        self.radius_spin = QSpinBox(self)
        self.radius_spin.setRange(self.RADIUS[0], self.RADIUS[2])
        self.radius_spin.setSingleStep(5)
        self.radius_spin.setSuffix(" km")
        self.radius_spin.setToolTip("Tìm trong vòng tròn này quanh điểm bấm trên bản đồ")
        self.radius_spin.setValue(int(settings().value(f"{self.SETTINGS_GROUP}/Radius", self.RADIUS[1])))
        self.radius_spin.valueChanged.connect(self._changed)
        self.checks: dict[str, QCheckBox] = {}
        for group, (name, _, _, shown) in self.LOOKS.items():
            box = self.checks[group] = QCheckBox(name, self)
            if self.LOOKS[group][2] in SIGNS:
                box.setIcon(icon_of(self.LOOKS[group][2], self.LOOKS[group][1]))
                box.setIconSize(QSize(18, 18))
            box.setChecked(str(settings().value(f"{self.SETTINGS_GROUP}/{group}", str(shown).lower())) == "true")
            box.toggled.connect(self._filter)
        self.pick_btn.clicked.connect(self._pick_clicked)
        self.save_btn = QPushButton("Lưu...", self)
        self.save_btn.setToolTip("Lưu các nơi đang hiện: KML để mở trên điện thoại, Google Earth; GeoPackage cho phần mềm bản đồ")
        self.save_btn.clicked.connect(self._save_clicked)
        self.report_btn.setToolTip("Lập báo cáo tin (Word, PDF) từ các nơi đang hiện")
        close_btn = QPushButton("Đóng", self)
        close_btn.clicked.connect(self.close)

        self.name_edit = QLineEdit(self.details)
        self.name_edit.setPlaceholderText("Lọc theo tên, loại (gõ không dấu cũng được)")
        self.name_edit.setClearButtonEnabled(True)
        self.name_edit.textChanged.connect(self._filter)
        self.table = QTableWidget(0, len(self.HEADERS) + self.PICTURES, self.details)
        self.table.setHorizontalHeaderLabels([*self.HEADERS, *(["Ảnh vệ tinh"] if self.PICTURES else [])])
        if self.PICTURES:  # the last column, shown beside the name
            self.table.horizontalHeader().moveSection(len(self.HEADERS), 1)
            self.table.setIconSize(self.THUMB)
            self.pictures = GroundPictures(self)
            self.pictures.ready.connect(self._picture_ready)
            self._look = QTimer(self)  # which rows are seen, when the scrolling pauses
            self._look.setSingleShot(True)
            self._look.setInterval(150)
            self._look.timeout.connect(self._want_pictures)
            self.table.verticalScrollBar().valueChanged.connect(lambda *_: self._look.start())
            self.table.verticalScrollBar().rangeChanged.connect(lambda *_: self._look.start())
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setToolTip("Bấm vào một dòng để xem nơi đó trên bản đồ")
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.itemClicked.connect(self._place_clicked)
        images = f" Ảnh vệ tinh: {BASEMAPS['esri_imagery'].attribution}, chỉ để xem, có thể cũ vài năm." if self.PICTURES else ""
        note = QLabel(f"{self.NOTE} {self.SOURCE}.{images}", self.details)
        note.setWordWrap(True)
        layout = QVBoxLayout(self.details)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.name_edit)
        layout.addWidget(self.table, 1)
        layout.addWidget(note)

        main = QVBoxLayout(self)
        row = QHBoxLayout()
        self.radius_label = QLabel("Bán kính tìm:", self)
        row.addWidget(self.radius_label)
        row.addWidget(self.radius_spin)
        row.addStretch(1)
        main.addLayout(row)
        grid = QGridLayout()
        for i, box in enumerate(self.checks.values()):
            grid.addWidget(box, i // 3, i % 3)
        main.addLayout(grid)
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
                  "khu vực." if empty else "Bấm vào giữa khu vực cần tìm. Cần Internet để tra bản đồ mở OpenStreetMap.")

    def _update(self, *_):
        active = self.clicks is not None and self.clicks.active()
        self.pick_btn.setEnabled(self.clicks is not None)
        self.pick_btn.setText("⌖  Hãy bấm vào giữa khu vực trên bản đồ" if active else
                              "⌖  Chọn khu vực khác" if self.points else "⌖  Chọn khu vực trên bản đồ")
        for button in (self.save_btn, self.report_btn):
            button.setEnabled(bool(self.shown()))
        self.details_btn.setEnabled(bool(self.places()) or self.details_btn.isChecked())
        for group, box in self.checks.items():
            count = f" ({sum(p['group'] == group for p in self.places())})" if self.found else ""
            box.setText(self.LOOKS[group][0] + count)

    def places(self) -> list[dict]:
        return self.found["places"] if self.found else []

    def shown(self) -> list[dict]:
        """What the check boxes and the words let through."""
        words = plain(self.name_edit.text()).split()
        return [p for p in self.places() if self.checks[p["group"]].isChecked()
                and all(w in plain(self.words_of(p)) for w in words)]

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
        self.found = None
        self.table.setRowCount(0)
        self._remove_layers()
        if self.PICTURES:
            self.pictures.forget()
        self._drop_data()
        self._data = temporary_folder("san_bay_")
        lon, lat = self.points[0]
        self._start([f"--centre={lon:.7f},{lat:.7f}", "--radius", str(self.radius_spin.value()), "--output", self._data.name],
                    "Đang tra bản đồ mở...")

    # ----------------------------------------------------------------- result
    def _step(self, step: str) -> str:
        return super()._step(step) if step != "xong" else "Đang vẽ..."

    def _shown_layer(self):
        return self._layer("vung")

    def load(self, path: str):
        self.found = json.loads(Path(path).read_text(encoding="utf-8"))
        if self._layer("vung") is None:
            self._show_area()
        self._filter()
        self._say(self.headline(), strong=True)
        if self.places():
            self.details_btn.setChecked(True)

    def headline(self) -> str:
        radius = number(self.found["radius"])
        if not self.places():
            return (f"<b>Bản đồ mở không ghi sân bay hay khu quân sự nào</b> trong bán kính {radius} km. Chưa chắc là không có; hãy "
                    "tăng bán kính hoặc xem trên ảnh.")
        of = {g: [p for p in self.places() if p["group"] == g] for g in bases.GROUPS}
        text = (f"<b>{len(of[bases.AIR])} sân bay, {len(of[bases.BARRACKS])} doanh trại</b> và {len(of[bases.UNKNOWN])} khu quân sự "
                f"chưa rõ loại trong bán kính {radius} km.")
        near = [f"{p['name'] or p['kind'].lower()} ({distance(1000 * p['distance'])})" for g in (bases.AIR, bases.BARRACKS)
                for p in of[g][:1]]
        return text + (f" Gần nhất: {', '.join(near)}." if near else "")

    @staticmethod
    def row_of(p: dict) -> list[str]:
        return [name_text(p), p["kind"], distance(1000 * p["distance"]), area_text(p), runway_text(p)]

    @staticmethod
    def more_of(p: dict) -> str:
        """More lines for the tooltip."""
        text = f"\nMã ICAO: {p['code']}" if p["code"] else ""
        for i, runway in enumerate(p["runways"], 1):
            text += f"\nĐường băng {runway['ref'] or i}: {number(runway['length'])} m {runway['surface']}".rstrip()
        return text

    @staticmethod
    def words_of(p: dict) -> str:
        """What the filter looks in."""
        return f"{p['name']} {p['kind']} {p['code']}"

    @staticmethod
    def attributes_of(p: dict) -> list:
        """For FIELDS."""
        return [name_text(p), p["kind"], p["group"], p["distance"], p["hectares"], runway_text(p), p["code"], cd.mgrs(p["lon"], p["lat"]),
                p["osm"], p["name"]]

    def _filter(self, *_):
        """The table and the map after a check box, a word or a new result."""
        rows = self.shown()
        self.table.setRowCount(len(rows))
        for r, p in enumerate(rows):
            tip = f"{lat_text(p['lat'])}, {lon_text(p['lon'])}\nMGRS {cd.mgrs(p['lon'], p['lat'])}"
            tip += self.more_of(p)
            for c, text in enumerate(self.row_of(p)):
                item = QTableWidgetItem(text)
                item.setToolTip(tip)
                if c in self.RIGHT:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(r, c, item)
            if self.PICTURES:
                self.table.setItem(r, len(self.HEADERS), QTableWidgetItem())
                self.table.setRowHeight(r, self.THUMB.height() + 6)
                self._show_picture(r, p)
        if self.found:
            self._show_places()
        if self.PICTURES:
            self._look.start()
        self._update()

    # --------------------------------------------------------------- pictures
    @staticmethod
    def _picture_key(p: dict) -> tuple:
        return p["lon"], p["lat"], p["osm"]

    def _want_pictures(self, *_):
        """Those of the rows that are seen, and of the next ones."""
        places, top = self.shown(), self.table.rowAt(0)
        if not places or top < 0 or not self.table.isVisible():
            return
        last = top + self.table.viewport().height() // (self.THUMB.height() + 6) + 4
        self.pictures.want([(self._picture_key(p), p["outline"], p["lon"], p["lat"]) for p in places[top:last]])

    def _picture_ready(self, key, *_):
        for r, p in enumerate(self.shown()):
            if self._picture_key(p) == key:
                self._show_picture(r, p)

    def _show_picture(self, r: int, p: dict):
        item, key = self.table.item(r, len(self.HEADERS)), self._picture_key(p)
        if key not in self.pictures.images:
            item.setText("đang tải ảnh...")
            return
        image = self.pictures.images[key]
        if image is None:
            item.setText("không có ảnh")
            item.setToolTip("Không tải được ảnh nền trực tuyến. Kiểm tra Internet rồi tìm lại.")
            return
        item.setText("")
        item.setData(Qt.ItemDataRole.DecorationRole, QPixmap.fromImage(image.scaled(
            self.THUMB, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)))
        item.setToolTip(f"{as_html(image)}<br>{html.escape(name_text(p))}")

    # ----------------------------------------------------------------- layers
    def _layer(self, kind: str):
        return next((lyr for lyr in QgsProject.instance().mapLayers().values()
                     if lyr.customProperty(self.LAYER_PROPERTY) == kind), None)

    def _show_area(self):
        """At once after the click: where is looked."""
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
        self._remove_layers("khu", "noi")
        places = self.shown()
        if not places:
            return
        groups = [g for g in self.LOOKS if any(p["group"] == g for p in places)]
        grounds = QgsVectorLayer("MultiPolygon?crs=EPSG:4326&field=nhom:string&field=ten:string", "Phạm vi", "memory")
        rows = []
        for p in places:
            if "POLYGON" in p["outline"]:
                shape = QgsGeometry.fromWkt(p["outline"])
                shape.convertToMultiType()
                rows.append(([p["group"], name_text(p)], shape))
        if rows:
            self._features(grounds, rows)
            grounds.setRenderer(QgsCategorizedSymbolRenderer("nhom", [QgsRendererCategory(g, QgsFillSymbol.createSimple(
                {"color": "{},{},{},60".format(*QColor(self.LOOKS[g][1]).getRgb()[:3]), "outline_color": self.LOOKS[g][1], "outline_width": "0.6"}), self.LOOKS[g][0]) for g in groups if any(r[0][0] == g for r in rows)]))
            self._put(grounds, "khu")

        layer = QgsVectorLayer(f"Point?crs=EPSG:4326{self.FIELDS}", self.GROUP, "memory")
        self._features(layer, [(self.attributes_of(p),
                                QgsGeometry.fromPointXY(QgsPointXY(p["lon"], p["lat"])))
                               for p in reversed(places)])  # the airfields over the others
        layer.setRenderer(QgsCategorizedSymbolRenderer("nhom", [QgsRendererCategory(g, self._sign(g), self.LOOKS[g][0]) for g in groups]))
        self._label(layer, "nhan")
        look = layer.labeling().settings()  # where there is no room for all the names: those of the airfields
        look.dataDefinedProperties().setProperty(QgsPalLayerSettings.Property.Priority, QgsProperty.fromExpression(
            self.PRIORITY or f"if(nhom = '{self.LARGE}', 10, 3)"))
        layer.setLabeling(QgsVectorLayerSimpleLabeling(look))
        report_sections.attach(layer, self.report_section(layer.id(), groups))
        self._put(layer, "noi")

    def _sign(self, group: str) -> QgsMarkerSymbol:
        _, color, sign, _ = self.LOOKS[group]
        size = self.SIZES.get(group, 3)
        if sign in SIGNS:
            return symbol_of(sign, color, size)
        return QgsMarkerSymbol.createSimple({"name": sign, "color": color, "outline_color": "white", "outline_width": "0.4", "size": str(size)})

    def _place_clicked(self, item: QTableWidgetItem, *_):
        places = self.shown()
        if self.map_canvas is None or item.row() >= len(places):
            return
        p = places[item.row()]
        shape = QgsGeometry.fromWkt(p["outline"]) if p["outline"] else circle(p["lon"], p["lat"], 300)
        box = shape.boundingBox()
        box.combineExtentWith(circle(p["lon"], p["lat"], 300).boundingBox())
        self._zoom(box, 0.15)
        self.map_canvas.flashGeometries([shape], cd.geographic())

    # ----------------------------------------------------------------- report
    def _report_clicked(self, *_):
        from vgeoint.app.dialogs.intel_report import open_section_report

        if self._layer("noi") is None:  # removed by hand from the layer panel
            self._show_places()
        self.report_dialog = open_section_report(self.parentWidget(), self.map_canvas, [self.SCRIPT], self.TEMPLATE)

    def report_section(self, layer: str, groups: list[str]) -> dict:
        r, places = self.found, self.shown()
        lon, lat = r["centre"]
        box = circle(lon, lat, r["radius"] * 1000).boundingBox()
        counts = ", ".join(f"{self.LOOKS[g][0].lower()} {sum(p['group'] == g for p in places)}" for g in groups)
        many = sum(p["group"] != bases.AIR for p in places) > IN_REPORT
        paragraphs = [f"Khu vực tìm: bán kính {number(r['radius'])} km quanh điểm {lat_text(lat)}, {lon_text(lon)} (WGS-84).",
                      f"Số nơi được nêu: {counts}." + (f" Bảng nêu {IN_REPORT} khu quân sự đầu." if many else ""), NOTE]
        if self.name_edit.text().strip():
            paragraphs[1] += f" Đã lọc theo “{self.name_edit.text().strip()}”."
        area = self._layer("vung")

        def table(caption, places, *more):
            return {"caption": caption, "headers": ["Tên", "Loại", "Tọa độ (WGS-84)", *HEADERS[2:4 + len(more)]],
                    "rows": [[name_text(p), p["kind"], f"{lat_text(p['lat'])}, {lon_text(p['lon'])}",
                              *self.row_of(p)[2:4 + len(more)]] for p in places],
                    "widths": [24 if more else 38, 17, 20 if more else 21, 11 if more else 12, 12, *more], "aligns": "llccc" + "l" * len(more)}

        fields = [p for p in places if p["group"] == bases.AIR][:IN_REPORT]
        others = [p for p in places if p["group"] != bases.AIR][:IN_REPORT]
        return {"key": SCRIPT, "name": f"{GROUP}: {len(places)} nơi", "heading": GROUP, "source": SOURCE, "paragraphs": paragraphs,
                "figures": [{"caption": "Sơ đồ vị trí sân bay, khu quân sự", "title": "Sơ đồ sân bay, khu quân sự",
                             "legend": [*([self.LOOKS[g][1], self.LOOKS[g][2], self.LOOKS[g][0]] for g in groups), [ORANGE, "line", "Khu vực tìm"]],
                             "layers": [layer, *([area.id()] if area is not None else [])],
                             "extent": [box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()],
                             "background": r["background"]}],
                "tables": [*([table("Các sân bay", fields, 16)] if fields else []),
                           *([table("Các khu quân sự", others)] if others else [])]}

    # ------------------------------------------------------------------- save
    def _save_clicked(self, *_):
        folder = settings().value(f"{self.SETTINGS_GROUP}/Folder", "") or QDir.home().filePath("Documents")
        path, _ = QFileDialog.getSaveFileName(self, f"Lưu {self.GROUP.lower()}", str(Path(folder) / f"{self.FILE}.kml"),
                                              "Google Earth, điện thoại (*.kml);;GeoPackage (*.gpkg)")
        if path:
            self.save(path)

    def save(self, path: str) -> bool:
        if self._layer("noi") is None:  # removed by hand from the layer panel
            self._show_places()
        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = "GPKG" if path.lower().endswith(".gpkg") else "KML"
        options.layerName = self.FILE
        if options.driverName == "KML":
            options.datasourceOptions = ["NameField=ten"]
        error, text, *_ = QgsVectorFileWriter.writeAsVectorFormatV3(self._layer("noi"), path, QgsCoordinateTransformContext(),
                                                                    options)
        if error != QgsVectorFileWriter.WriterError.NoError:
            QMessageBox.warning(self, self.TITLE, f"Không lưu được: {text}")
            return False
        settings().setValue(f"{self.SETTINGS_GROUP}/Folder", str(Path(path).parent))
        notify_success(self.TITLE, f"Đã lưu {len(self.shown())} nơi", path)
        return True

    def _drop_data(self):
        if self._data is not None:
            self._data.cleanup()
            self._data = None

    def done(self, result: int):
        settings().setValue(f"{self.SETTINGS_GROUP}/Radius", self.radius_spin.value())
        for group, box in self.checks.items():
            settings().setValue(f"{self.SETTINGS_GROUP}/{group}", str(box.isChecked()).lower())
        self._stop()
        if self.PICTURES:
            self.pictures.stop()
        if self.clicks is not None:
            self.clicks.close()
        if self.places() and self._data is not None:
            keep_folder(self._data)  # its picture of the ground is for a report
            self._data = None
        elif not self.places():
            self._remove_layers()
            self._drop_data()
        super().done(result)
