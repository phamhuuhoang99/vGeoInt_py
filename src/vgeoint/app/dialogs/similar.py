"""Tìm nơi tương tự: a click on a place that is known, and the places around it whose ground is like it. Not in the C++ app.
They are found by vgeoint.ai.scripts.similar; the window is that of Sân bay, doanh trại.
"""

import json
from pathlib import Path

from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProject,
    QgsRendererCategory,
    QgsVectorLayer,
)
from qgis.PyQt.QtWidgets import QHBoxLayout, QHeaderView, QPushButton

from vgeoint.ai.scripts import similar
from vgeoint.ai.scripts.bases import distance_km
from vgeoint.app import coordinates as cd
from vgeoint.app import report_sections
from vgeoint.app.dialogs._map_run import temporary_folder
from vgeoint.app.dialogs.bases import IN_REPORT, ORANGE, BasesDialog, area_text
from vgeoint.app.dialogs.landing import circle
from vgeoint.app.dialogs.route import distance
from vgeoint.app.dialogs.terrain import number
from vgeoint.app.intel_report import lat_text, lon_text

GROUP = "Nơi tương tự"  # in the layer panel
SOURCE = "AlphaEarth Foundations Satellite Embedding © Google, Google DeepMind (CC BY 4.0)"
# group -> name, color, sign on the map, shown at first
LOOKS = {
    similar.VERY: ("Rất giống", "#d03b3b", "square", True),
    similar.LIKE: ("Giống", "#c98500", "square", True),
    similar.SOMEWHAT: ("Hơi giống", "#7a7a7a", "circle", False),
}
SIGNS = {"mau": ("Nơi mẫu", "#0ca30c", "star"), "sai": ("Chỗ đã loại", "#7a7a7a", "cross2")}
HEADERS = ["Tên", "Mức độ", "Độ giống", "Diện tích", "Cách tâm vùng"]
NOTE = ("Độ giống do mô hình AI tính từ ảnh vệ tinh của cả một năm, chi tiết {} m; nó cho biết mặt đất trông giống nhau, không cho biết "
        "nơi đó là gì. Không thấy được xe, tàu, nhà nhỏ. Cần xem lại từng nơi trên ảnh trước khi dùng.")
GOOD, BAD = "good", "bad"


class SimilarDialog(BasesDialog):
    TITLE, SCRIPT, RESULT = "Tìm nơi tương tự", "similar.py", "similar"
    LAYER_PROPERTY, GROUP, SETTINGS_GROUP = "vgeoint/similar", GROUP, "Similar"
    ICON, TEMPLATE, FILE = "mActionIdentify.svg", "similar", "noi_tuong_tu"
    LOOKS, HEADERS, NOTE = LOOKS, HEADERS, NOTE.format("10 đến 40")
    RADIUS = (3, 10, similar.MAX_KM)
    LARGE, SIZES, RIGHT = similar.VERY, {similar.VERY: 3.5}, (2, 3, 4)
    SOURCE = SOURCE
    PRIORITY = "max(1, do_giong / 10)"
    COMPACT, WIDE = (560, 310), (700, 640)
    PICTURES = False
    FIELDS = ("&field=ten:string&field=muc_do:string&field=nhom:string&field=do_giong:int&field=dien_tich_ha:double&field=cach_km:double"
              "&field=mgrs:string&field=nam:int&field=nhan:string")

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        self.examples: dict[str, list[dict]] = {GOOD: [], BAD: []}  # lon, lat and, once known, their numbers
        self.kind = ""  # what the next click adds; "": it begins anew
        super().__init__(parent, map_canvas, layer_tree_view)

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        self.good_btn = QPushButton("Thêm nơi giống", self)
        self.good_btn.setToolTip("Bấm vào một nơi khác cùng loại: có thêm mẫu thì tìm đúng hơn")
        self.good_btn.clicked.connect(lambda *_: self._add_clicked(GOOD))
        self.bad_btn = QPushButton("Loại chỗ sai", self)
        self.bad_btn.setToolTip("Bấm vào một nơi bị tìm nhầm: nơi đó và những nơi giống nó sẽ bị bỏ")
        self.bad_btn.clicked.connect(lambda *_: self._add_clicked(BAD))
        self.view_btn = QPushButton("Tìm ở vùng đang xem", self)
        self.view_btn.setToolTip("Dùng các nơi mẫu này để tìm ở khu vực khác: kéo bản đồ tới đó rồi bấm nút này")
        self.view_btn.clicked.connect(self._view_clicked)
        super()._build_ui()
        self.name_edit.setPlaceholderText("Lọc theo tên, mức độ (gõ không dấu cũng được)")
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        row = QHBoxLayout()
        for button in (self.good_btn, self.bad_btn, self.view_btn):
            row.addWidget(button)
        row.addStretch(1)
        self.layout().insertLayout(self.layout().indexOf(self.message), row)

    def _say_next(self):
        empty = self.map_canvas is not None and not self.map_canvas.layers()
        self._say("Bản đồ đang trống. Hãy mở ảnh có tọa độ, hoặc bật Ảnh nền trực tuyến trong mục Ảnh vệ tinh, rồi bấm vào nơi mẫu."
                  if empty else "Bấm vào giữa một nơi đã biết, ví dụ mỏ đá, khu kho, nhà máy điện mặt trời. Phần mềm tìm những nơi có mặt "
                  "đất giống vậy quanh đó. Cần Internet.")

    def _update(self, *_):
        super()._update()
        for group, box in self.checks.items():
            if self.found:
                box.setText(f"{LOOKS[group][0]} ({sum(p['group'] == group and not p['example'] for p in self.places())})")
        active = self.clicks is not None and self.clicks.active()
        if not active:
            self.kind = ""
        self.pick_btn.setText("⌖  Hãy bấm vào nơi mẫu trên bản đồ" if active and not self.kind else
                              "⌖  Hãy bấm vào một nơi cùng loại" if active and self.kind == GOOD else
                              "⌖  Hãy bấm vào nơi bị tìm nhầm" if active else
                              "⌖  Chọn nơi mẫu khác" if self.points else "⌖  Chọn nơi mẫu trên bản đồ")
        ready = self.found is not None and not self._running() and self.clicks is not None
        for button in (self.good_btn, self.bad_btn, self.view_btn):
            button.setEnabled(ready)

    # -------------------------------------------------------------------- run
    def _pick_clicked(self, *_):
        self.kind = ""
        super()._pick_clicked()

    def _add_clicked(self, kind: str):
        self.clicks.start()
        self.kind = kind
        self._update()

    def _map_clicked(self, lon: float, lat: float, *_):
        kind = self.kind
        if not kind:
            self.examples = {GOOD: [], BAD: []}
            self.points = [(lon, lat)]
        self.examples[kind or GOOD].append({"lon": round(lon, 7), "lat": round(lat, 7)})
        self.clicks.stop()
        self.compute(again=bool(kind))
        self._update()

    def _view_clicked(self, *_):
        """The same examples, in the area that the map shows."""
        settings = self.map_canvas.mapSettings()
        try:
            box = QgsCoordinateTransform(settings.destinationCrs(), cd.geographic(), QgsProject.instance()).transformBoundingBox(
                settings.visibleExtent())
        except QgsCsException:
            return
        middle = box.center().x(), box.center().y()
        half = max(distance_km(middle, (box.xMaximum(), middle[1])), distance_km(middle, (middle[0], box.yMaximum())))
        self.points = [middle]
        self.radius_spin.blockSignals(True)  # it would run once more
        self.radius_spin.setValue(max(self.RADIUS[0], min(self.RADIUS[2], round(half))))
        self.radius_spin.blockSignals(False)
        self.compute()
        self._update()

    def compute(self, *_, again: bool = False):
        """`again`: the same area with other examples, whose numbers are still there."""
        if not self.points:
            return
        self._stop()
        self.found = None
        self.table.setRowCount(0)
        self._remove_layers(*(["khu", "noi", "mau"] if again else []))
        if not again or self._data is None:
            self._drop_data()
            self._data = temporary_folder("tuong_tu_")
        if not again:
            self._show_area()
        self._show_examples()
        file = Path(self._data.name) / "examples.json"
        file.write_text(json.dumps(self.examples), encoding="utf-8")
        lon, lat = self.points[0]
        self._start([f"--centre={lon:.7f},{lat:.7f}", "--radius", str(self.radius_spin.value()), "--examples", str(file), "--output",
                     self._data.name], "Đang so sánh lại..." if again else "Đang tra kho dữ liệu...")

    # ----------------------------------------------------------------- result
    def load(self, path: str):
        super().load(path)
        self.examples = {k: self.found[k] for k in (GOOD, BAD)}  # with their numbers

    def headline(self) -> str:
        radius, places = number(self.found["radius"]), [p for p in self.places() if not p["example"]]
        if not places:
            return (f"<b>Không có nơi nào giống nơi mẫu</b> trong bán kính {radius} km. Hãy bấm lại vào giữa nơi mẫu, tăng bán kính hoặc tìm ở "
                    "vùng khác.")
        of = {g: [p for p in places if p["group"] == g] for g in LOOKS}
        area = number(sum(p["hectares"] for g in (similar.VERY, similar.LIKE) for p in of[g]), 0)
        text = (f"<b>{len(of[similar.VERY])} nơi rất giống, {len(of[similar.LIKE])} nơi giống</b> trong bán kính {radius} km, tổng {area} ha "
                f"(ảnh vệ tinh năm {self.found['year']}).")
        if not (of[similar.VERY] or of[similar.LIKE]):
            text = f"<b>Chỉ có {len(places)} nơi hơi giống</b> trong bán kính {radius} km (ảnh vệ tinh năm {self.found['year']})."
        text += f" Chỉ nêu {len(places)} nơi giống nhất." if self.found["more"] else ""
        return text + " Nơi nào tìm nhầm, bấm “Loại chỗ sai” rồi bấm vào đó."

    @staticmethod
    def row_of(p: dict) -> list[str]:
        return [p["name"], "Nơi mẫu" if p["example"] else LOOKS[p["group"]][0], f"{round(100 * p['score'])}/100", area_text(p),
                distance(1000 * p["distance"])]

    @staticmethod
    def more_of(p: dict) -> str:
        return ""

    @staticmethod
    def words_of(p: dict) -> str:
        return f"{p['name']} {LOOKS[p['group']][0]}"

    def attributes_of(self, p: dict) -> list:
        return [p["name"], LOOKS[p["group"]][0], p["group"], round(100 * p["score"]), p["hectares"], p["distance"],
                cd.mgrs(p["lon"], p["lat"]), self.found["year"], p["name"]]

    # ----------------------------------------------------------------- layers
    def _show_places(self):
        super()._show_places()
        self._show_examples()  # over them
        layer = self._layer("noi")
        if layer is not None and self.shown():  # its report also shows the examples, which are there only now
            report_sections.attach(layer, self.report_section(layer.id(), [g for g in LOOKS if any(p["group"] == g for p in self.shown())]))

    def _show_examples(self):
        self._remove_layers("mau")
        rows = [([kind], QgsGeometry.fromPointXY(QgsPointXY(p["lon"], p["lat"])))
                for kind, key in (("mau", GOOD), ("sai", BAD)) for p in self.examples[key]]
        if not rows:
            return
        layer = QgsVectorLayer("Point?crs=EPSG:4326&field=loai:string", "Nơi mẫu", "memory")
        self._features(layer, rows)
        layer.setRenderer(QgsCategorizedSymbolRenderer("loai", [QgsRendererCategory(k, QgsMarkerSymbol.createSimple(
            {"name": sign, "color": color, "outline_color": color if sign == "cross2" else "white", "outline_width": "0.8" if sign == "cross2" else "0.4",
             "size": "5"}), name) for k, (name, color, sign) in SIGNS.items() if any(r[0][0] == k for r in rows)]))
        self._put(layer, "mau")

    # ----------------------------------------------------------------- report
    def report_section(self, layer: str, groups: list[str]) -> dict:
        r, places = self.found, self.shown()
        lon, lat = r["centre"]
        box = circle(lon, lat, r["radius"] * 1000).boundingBox()
        ones = "; ".join(f"{lat_text(p['lat'])}, {lon_text(p['lon'])}" for p in r[GOOD])
        others = [p for p in places if not p["example"]]
        paragraphs = [f"Nơi mẫu: {ones} (WGS-84). Khu vực tìm: bán kính {number(r['radius'])} km quanh điểm {lat_text(lat)}, {lon_text(lon)}. "
                      f"Dữ liệu ảnh vệ tinh năm {r['year']}.",
                      "Số nơi được nêu, không kể nơi mẫu: " + ", ".join(
                          f"{LOOKS[g][0].lower()} {sum(p['group'] == g for p in others)}" for g in groups) + "."
                      + (f" Bảng nêu {IN_REPORT} nơi giống nhất." if len(places) > IN_REPORT else ""), NOTE.format(r["cell"])]
        if self.name_edit.text().strip():
            paragraphs[1] += f" Đã lọc theo “{self.name_edit.text().strip()}”."
        area, examples = self._layer("vung"), self._layer("mau")
        near = [p for p in r[GOOD] if box.contains(QgsPointXY(p["lon"], p["lat"]))]
        return {"key": self.SCRIPT, "name": f"{GROUP}: {len(others)} nơi", "heading": GROUP, "source": SOURCE, "paragraphs": paragraphs,
                "figures": [{"caption": "Sơ đồ các nơi tương tự", "title": "Sơ đồ các nơi tương tự",
                             "legend": [*([LOOKS[g][1], LOOKS[g][2], LOOKS[g][0]] for g in groups),
                                        *([[SIGNS["mau"][1], SIGNS["mau"][2], SIGNS["mau"][0]]] if near else []),
                                        [ORANGE, "line", "Khu vực tìm"]],
                             "layers": [*([examples.id()] if examples is not None and near else []), layer,
                                        *([area.id()] if area is not None else [])],
                             "extent": [box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()],
                             "background": r["background"]}],
                "tables": [{"caption": "Các nơi tương tự", "headers": ["Tên", "Mức độ", "Tọa độ (WGS-84)", "Độ giống", "Diện tích"],
                            "rows": [[p["name"], self.row_of(p)[1], f"{lat_text(p['lat'])}, {lon_text(p['lon'])}", *self.row_of(p)[2:4]]
                                     for p in places[:IN_REPORT]],
                            "widths": [20, 20, 30, 15, 15], "aligns": "llccc"}]}
