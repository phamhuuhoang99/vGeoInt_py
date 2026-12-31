"""Ảnh hưởng của ngập, cháy: the roads, bridges, settlements, hospitals of the open map in the zones of one pass of Giám sát
ngập lụt or Giám sát cháy, opened from there. Not in the C++ app. They are found by vgeoint.ai.scripts.impact; the window is
that of Tra cứu hạ tầng, without a point to click.
"""

from dataclasses import dataclass
from pathlib import Path

from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsCoordinateTransformContext,
    QgsFillSymbol,
    QgsGeometry,
    QgsLineSymbol,
    QgsProject,
    QgsRectangle,
    QgsRendererCategory,
    QgsSingleSymbolRenderer,
    QgsVectorFileWriter,
    QgsVectorLayer,
)
from qgis.PyQt.QtWidgets import QHeaderView

from vgeoint.ai.scripts import impact
from vgeoint.app import coordinates as cd
from vgeoint.app.dialogs._map_run import temporary_folder
from vgeoint.app.dialogs.bases import IN_REPORT, SOURCE, BasesDialog, name_text
from vgeoint.app.intel_report import lat_text, lon_text

# group -> name, color, sign on the map, shown at first
LOOKS = {
    impact.CUT: ("Có thể bị chia cắt", "#8a1538", "triangle", True),
    impact.ROAD: ("Đường chính, đường sắt", "#d03b3b", "circle", True),
    impact.BRIDGE: ("Cầu", "#4a3aa7", "square", True),
    impact.DWELLING: ("Khu dân cư", "#c98500", "circle", True),
    impact.HEALTH: ("Cơ sở y tế", "#d03b3b", "cross_fill", True),
    impact.SCHOOL: ("Trường học", "#0b8f9c", "pentagon", True),
    impact.SUPPLY: ("Điện, xăng dầu", "#5b3a1e", "diamond", True),
    impact.OTHER: ("Cảng, ga, công trình khác", "#5f6b7a", "hexagon", True),
    impact.SMALL: ("Đường nhỏ", "#eb6834", "circle", True),
}
LINES = (impact.ROAD, impact.SMALL)
EDGE = "#3c3c3c"  # of the region: orange is that of the small roads here
ZONE = {impact.FLOOD: "vùng ngập", impact.BURNT: "vùng đã cháy", impact.SPOTS: "ô có điểm cháy"}
CAUSE = {impact.FLOOD: "ngập lụt", impact.BURNT: "cháy", impact.SPOTS: "cháy"}
ZONE_COLOR = {impact.FLOOD: "#0078ff", impact.BURNT: "#ff7800", impact.SPOTS: "#ff7800"}  # as the monitoring draws them
MAP_NOTE = "Đường sá, công trình lấy từ bản đồ mở OpenStreetMap, có thể thiếu hoặc cũ."
NOTES = {
    impact.FLOOD: "Kết quả là nghi vấn, cần kiểm tra tại chỗ trước khi điều động. Radar không thấy nước giữa nhà cửa và dưới tán cây, nên nơi "
                  "không nêu ở đây chưa chắc là không ngập; đường đắp cao qua ruộng ngập có thể vẫn đi được. “Có thể bị chia cắt” là mọi "
                  "đường ô tô trên bản đồ đi ra ngoài khu vực đều qua vùng ngập, chưa tính đường mòn và đường thủy.",
    impact.BURNT: "Kết quả là nghi vấn, cần kiểm tra tại chỗ. Vùng đã cháy lấy từ ảnh 20 m, ranh giới chỉ gần đúng; nơi ở trong hoặc gần vùng "
                  "cháy chưa chắc đã bị hư hại.",
    impact.SPOTS: "Kết quả là nghi vấn, cần kiểm tra tại chỗ. Điểm cháy là ô ảnh 375 m hoặc 1 km, ngọn lửa có thể ở bất cứ đâu trong ô.",
}


@dataclass
class Source:
    """One pass of a monitoring."""
    zones: str  # the file
    layer: str  # its layer
    where: str  # the features of the pass
    hazard: str
    region: str  # west,south,east,north
    time: str
    sensor: str
    shown: str = ""  # id of the layer of the zones on the map


def kilometres(places: list[dict]) -> str:
    return impact.length_text(sum(p["metres"] for p in places))


class ImpactDialog(BasesDialog):
    TITLE, SCRIPT, RESULT = "Đánh giá ảnh hưởng của ngập, cháy", "impact.py", "impact"
    LAYER_PROPERTY, GROUP, SETTINGS_GROUP = "vgeoint/impact", "Ảnh hưởng của ngập, cháy", "Impact"
    ICON, TEMPLATE, FILE = "mIconWarning.svg", "impact", "anh_huong"
    LOOKS, HEADERS, NOTE = LOOKS, ["Tên", "Loại", "Mức ảnh hưởng", "Thông tin"], MAP_NOTE
    LARGE, SIZES, RIGHT = impact.CUT, {impact.CUT: 4, impact.HEALTH: 4, impact.ROAD: 2, impact.DWELLING: 2.4, impact.SMALL: 1}, ()
    COMPACT, WIDE = (600, 250), (820, 580)
    PICTURES = False
    FAILED = "Không đánh giá được. Hãy thử lại."
    FIELDS = ("&field=ten:string&field=loai:string&field=nhom:string&field=muc_do:string&field=thong_tin:string&field=duong_m:integer"
              "&field=mgrs:string&field=osm:string&field=nhan:string")

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None, source: Source | None = None):
        self.source = source
        if source is not None:
            self.TITLE = f"Ảnh hưởng của {CAUSE[source.hazard]}, {source.time}"
            self.GROUP = f"{source.time.split()[0]} – Ảnh hưởng của {CAUSE[source.hazard]}"
            self.NOTE = f"{NOTES[source.hazard]} {MAP_NOTE}"
        super().__init__(parent, map_canvas, layer_tree_view)
        if source is not None:
            self.compute()

    def _listen(self):
        """Nothing is clicked on the map."""

    def _build_ui(self):
        super()._build_ui()
        for widget in (self.radius_label, self.radius_spin, self.pick_btn):
            widget.hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 190)

    def _say_next(self):
        self._say("Hãy mở Giám sát ngập lụt hoặc Giám sát cháy, chọn một lượt rồi bấm “Ảnh hưởng...”.")

    def compute(self, *_):
        if self.source is None:
            return
        s = self.source
        self._stop()
        self.found = None
        self._remove_layers()
        self._drop_data()
        self._data = temporary_folder("anh_huong_")
        self._show_area()
        self._start(["--zones", s.zones, "--layer", s.layer, "--where", s.where, "--hazard", s.hazard, f"--region={s.region}",
                     "--output", self._data.name], "Đang tra bản đồ mở...")

    # ----------------------------------------------------------------- result
    def headline(self) -> str:
        zone = ZONE[self.found["hazard"]]
        if not self.places():
            return (f"<b>Chưa thấy đường sá, công trình nào của bản đồ mở trong hoặc gần {zone}.</b> Chưa chắc là không có, bản đồ có thể "
                    "thiếu.")
        of = {g: [p for p in self.places() if p["group"] == g] for g in impact.GROUPS}
        parts = []
        if of[impact.CUT]:
            parts.append(f"{len(of[impact.CUT])} khu dân cư có thể bị chia cắt")
        if of[impact.ROAD]:
            parts.append(f"{kilometres(of[impact.ROAD])} đường chính, đường sắt trong {zone}")
        if of[impact.BRIDGE]:
            parts.append(f"{len(of[impact.BRIDGE])} cầu có {zone} tới sát đầu cầu")
        if not parts:
            parts.append(f"Không có đường chính nào trong {zone}")
        text = f"<b>{'; '.join(parts)}.</b>"
        more = [f"{len(of[g])} {LOOKS[g][0][0].lower()}{LOOKS[g][0][1:]}" for g in (impact.DWELLING, impact.HEALTH, impact.SCHOOL,
                                                                                    impact.SUPPLY, impact.OTHER) if of[g]]
        if more:
            text += f" Trong hoặc gần {zone}: {', '.join(more)}."
        worst = [f"{p['name']} ({impact.length_text(p['metres'])})" for p in of[impact.ROAD] if p["name"]][:3]
        return text + (f" Đường bị nhiều nhất: {', '.join(worst)}." if worst else "")

    @staticmethod
    def row_of(p: dict) -> list[str]:
        return [name_text(p), p["kind"], p["state"], p["info"]]

    @staticmethod
    def more_of(p: dict) -> str:
        return f"\n{p['state']}" + (f"\n{p['info']}" if p["info"] else "")

    @staticmethod
    def words_of(p: dict) -> str:
        return f"{p['name']} {p['kind']} {p['state']} {p['info']}"

    @staticmethod
    def attributes_of(p: dict) -> list:
        return [name_text(p), p["kind"], p["group"], p["state"], p["info"], p["metres"], cd.mgrs(p["lon"], p["lat"]), p["osm"], p["name"]]

    # ----------------------------------------------------------------- layers
    def box(self) -> QgsRectangle:
        return QgsRectangle(*(float(v) for v in self.source.region.split(",")))

    def _show_area(self):
        self._remove_layers("vung")
        layer = QgsVectorLayer("Polygon?crs=EPSG:4326&field=ten:string", "Khu vực giám sát", "memory")
        self._features(layer, [(["Khu vực giám sát"], QgsGeometry.fromRect(self.box()))])
        layer.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(
            {"style": "no", "outline_color": EDGE, "outline_width": "0.6", "outline_style": "dash"})))
        self._put(layer, "vung")
        if self.map_canvas is not None:
            self._zoom(layer.extent())

    def _show_places(self):
        self._remove_layers("duong")
        roads = [p for p in self.shown() if p["group"] in LINES]
        if roads:
            layer = QgsVectorLayer("MultiLineString?crs=EPSG:4326&field=nhom:string&field=ten:string&field=loai:string&field=muc_do:string",
                                   f"Đường trong {ZONE[self.found['hazard']]}", "memory")
            self._features(layer, [([p["group"], name_text(p), p["kind"], p["state"]], QgsGeometry.fromWkt(p["outline"])) for p in roads])
            layer.setRenderer(QgsCategorizedSymbolRenderer("nhom", [QgsRendererCategory(g, QgsLineSymbol.createSimple(
                {"line_color": LOOKS[g][1], "line_width": width, "capstyle": "round"}), LOOKS[g][0])
                for g, width in ((impact.SMALL, "0.5"), (impact.ROAD, "1.2")) if any(p["group"] == g for p in roads)]))
            self._put(layer, "duong")
        super()._show_places()

    # ----------------------------------------------------------------- report
    def report_section(self, layer: str, groups: list[str]) -> dict:
        places, s, zone = self.shown(), self.source, ZONE[self.found["hazard"]]
        of = {g: [p for p in places if p["group"] == g] for g in groups}
        box = self.box()
        counts = [f"{LOOKS[g][0].lower()} {kilometres(of[g]) if g in LINES else len(of[g])}" for g in groups]
        paragraphs = [f"Đối chiếu {zone} phát hiện trên ảnh {s.sensor} chụp {s.time} (giờ Việt Nam) với đường sá, công trình của bản đồ mở.",
                      f"Trong hoặc gần {zone}: {', '.join(counts)}."
                      + (f" Mỗi bảng nêu {IN_REPORT} nơi đầu." if any(len(found) > IN_REPORT for found in of.values()) else ""), self.NOTE]
        if self.name_edit.text().strip():
            paragraphs[1] += f" Đã lọc theo “{self.name_edit.text().strip()}”."
        under = [self._layer("duong"), QgsProject.instance().mapLayer(s.shown), self._layer("vung")]
        return {"key": self.SCRIPT, "name": f"{self.GROUP}: {len(places)} nơi", "heading": f"Ảnh hưởng của {CAUSE[s.hazard]}",
                "source": SOURCE, "paragraphs": paragraphs,
                "figures": [{"caption": f"Sơ đồ ảnh hưởng của {CAUSE[s.hazard]}", "title": f"Sơ đồ ảnh hưởng của {CAUSE[s.hazard]}",
                             "legend": [*([LOOKS[g][1], "line" if g in LINES else LOOKS[g][2], LOOKS[g][0]] for g in groups),
                                        [ZONE_COLOR[s.hazard], "area", f"{zone[0].upper()}{zone[1:]}"], [EDGE, "line", "Khu vực giám sát"]],
                             "layers": [layer, *(lyr.id() for lyr in under if lyr is not None)],
                             "extent": [box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()],
                             "background": self.found["background"]}],
                "tables": [{"caption": LOOKS[g][0], "headers": ["Tên", "Loại", "Tọa độ (WGS-84)", "Mức ảnh hưởng", "Thông tin"],
                            "rows": [[name_text(p), p["kind"], f"{lat_text(p['lat'])}, {lon_text(p['lon'])}", p["state"], p["info"]]
                                     for p in of[g][:IN_REPORT]],
                            "widths": [22, 16, 20, 20, 22], "aligns": "llcll"} for g in groups]}

    # ------------------------------------------------------------------- save
    def save(self, path: str) -> bool:
        """The stretches of road as well: a second layer of a GeoPackage, a second file beside a KML."""
        if not super().save(path):
            return False
        roads = self._layer("duong")
        if roads is not None:
            options = QgsVectorFileWriter.SaveVectorOptions()
            if path.lower().endswith(".gpkg"):
                options.driverName, options.layerName = "GPKG", "duong"
                options.actionOnExistingFile = QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteLayer
            else:  # KML takes no second layer
                path = str(Path(path).with_name(f"{Path(path).stem}_duong.kml"))
                options.driverName, options.layerName, options.datasourceOptions = "KML", "duong", ["NameField=ten"]
            QgsVectorFileWriter.writeAsVectorFormatV3(roads, path, QgsCoordinateTransformContext(), options)
        return True
