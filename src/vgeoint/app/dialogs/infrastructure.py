"""Hạ tầng quanh khu vực: a click on the map, and the bridges, ports, fuel, power, hospitals and stations around it that the
open map knows. Not in the C++ app. They are found by vgeoint.ai.scripts.infrastructure; the window is that of Sân bay, doanh
trại.
"""

from qgis.PyQt.QtWidgets import QHeaderView

from vgeoint.ai.scripts import infrastructure as infra
from vgeoint.app import coordinates as cd
from vgeoint.app.dialogs.bases import IN_REPORT, ORANGE, SOURCE, BasesDialog, name_text
from vgeoint.app.dialogs.landing import circle
from vgeoint.app.dialogs.route import distance
from vgeoint.app.dialogs.terrain import number
from vgeoint.app.intel_report import lat_text, lon_text

GROUP = "Hạ tầng khu vực"  # in the layer panel
# group -> name, color, sign on the map, shown at first
LOOKS = {
    infra.BRIDGE: ("Cầu", "#2a78d6", "square", True),
    infra.PORT: ("Cảng, bến phà", "#0b8f9c", "triangle", True),
    infra.FUEL: ("Kho xăng dầu", "#5b3a1e", "pentagon", True),
    infra.POWER: ("Nhà máy, trạm điện", "#c98500", "diamond", True),
    infra.HOSPITAL: ("Bệnh viện", "#d03b3b", "cross_fill", True),
    infra.STATION: ("Ga tàu", "#8a5cd1", "circle", True),
    infra.WATER: ("Đập, nhà máy nước", "#0ca30c", "hexagon", True),
    infra.FLYOVER: ("Cầu vượt, cầu dưới 50 m", "#7a7a7a", "square", False),
    infra.PUMP: ("Cây xăng", "#eb6834", "circle", False),
}
NEAREST = (infra.BRIDGE, infra.PORT, infra.HOSPITAL)  # told at once
NOTE = ("Lấy từ bản đồ mở OpenStreetMap do cộng đồng vẽ, không phải số liệu chính thức: có thể thiếu, cũ hoặc sai; nơi không có trong "
        "kết quả chưa chắc là không có. Chiều dài cầu chỉ gần đúng, tính cả đường dẫn trên cao; tải trọng cầu phải lấy theo biển báo tại chỗ hoặc cơ quan quản "
        "lý. Cần đối chiếu với ảnh trước khi dùng.")


class InfrastructureDialog(BasesDialog):
    TITLE, SCRIPT, RESULT = "Tra cứu hạ tầng quanh khu vực", "infrastructure.py", "infrastructure"
    LAYER_PROPERTY, GROUP, SETTINGS_GROUP = "vgeoint/infrastructure", GROUP, "Infrastructure"
    ICON, TEMPLATE, FILE = "mActionIdentify.svg", "infrastructure", "ha_tang"
    LOOKS, HEADERS, NOTE = LOOKS, ["Tên", "Loại", "Cách điểm chọn", "Thông tin"], NOTE
    RADIUS = (1, 10, infra.MAX_KM)
    LARGE, SIZES, RIGHT = infra.BRIDGE, {infra.HOSPITAL: 4, infra.PORT: 4}, (2,)
    COMPACT, WIDE = (560, 300), (780, 640)
    PICTURES = False
    FIELDS = ("&field=ten:string&field=loai:string&field=nhom:string&field=cach_km:double&field=thong_tin:string"
              "&field=mgrs:string&field=osm:string&field=nhan:string")

    def _build_ui(self):
        super()._build_ui()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 210)

    def headline(self) -> str:
        radius, places = number(self.found["radius"]), self.places()
        if not places:
            return (f"<b>Bản đồ mở không ghi công trình nào</b> trong bán kính {radius} km. Chưa chắc là không có; hãy tăng bán kính "
                    "hoặc xem trên ảnh.")
        of = {g: [p for p in places if p["group"] == g] for g in infra.GROUPS}
        counts = [f"{len(of[g])} {LOOKS[g][0][0].lower()}{LOOKS[g][0][1:]}" for g, look in LOOKS.items() if look[3] and of[g]]
        text = f"<b>{', '.join(counts) or 'Chỉ có cầu vượt, cầu nhỏ, cây xăng'}</b> trong bán kính {radius} km."
        near = [f"{of[g][0]['name'] or of[g][0]['kind'].lower()} ({distance(1000 * of[g][0]['distance'])})" for g in NEAREST if of[g]]
        return text + (f" Gần nhất: {', '.join(near)}." if near else "")

    @staticmethod
    def row_of(p: dict) -> list[str]:
        return [name_text(p), p["kind"], distance(1000 * p["distance"]), p["info"]]

    @staticmethod
    def more_of(p: dict) -> str:
        return f"\n{p['info']}" if p["info"] else ""

    @staticmethod
    def words_of(p: dict) -> str:
        return f"{p['name']} {p['kind']} {p['info']}"

    @staticmethod
    def attributes_of(p: dict) -> list:
        return [name_text(p), p["kind"], p["group"], p["distance"], p["info"], cd.mgrs(p["lon"], p["lat"]), p["osm"], p["name"]]

    def report_section(self, layer: str, groups: list[str]) -> dict:
        r, places = self.found, self.shown()
        lon, lat = r["centre"]
        box = circle(lon, lat, r["radius"] * 1000).boundingBox()
        of = {g: [p for p in places if p["group"] == g] for g in groups}
        cut = any(len(found) > IN_REPORT for found in of.values())
        paragraphs = [f"Khu vực tìm: bán kính {number(r['radius'])} km quanh điểm {lat_text(lat)}, {lon_text(lon)} (WGS-84).",
                      "Số công trình được nêu: " + ", ".join(f"{LOOKS[g][0].lower()} {len(of[g])}" for g in groups) + "."
                      + (f" Mỗi bảng nêu {IN_REPORT} nơi gần nhất." if cut else ""), NOTE]
        if self.name_edit.text().strip():
            paragraphs[1] += f" Đã lọc theo “{self.name_edit.text().strip()}”."
        area = self._layer("vung")
        return {"key": self.SCRIPT, "name": f"{GROUP}: {len(places)} nơi", "heading": GROUP, "source": SOURCE, "paragraphs": paragraphs,
                "figures": [{"caption": "Sơ đồ hạ tầng khu vực", "title": "Sơ đồ hạ tầng khu vực",
                             "legend": [*([LOOKS[g][1], LOOKS[g][2], LOOKS[g][0]] for g in groups), [ORANGE, "line", "Khu vực tìm"]],
                             "layers": [layer, *([area.id()] if area is not None else [])],
                             "extent": [box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()],
                             "background": r["background"]}],
                "tables": [{"caption": LOOKS[g][0], "headers": ["Tên", "Loại", "Tọa độ (WGS-84)", "Cách điểm chọn", "Thông tin"],
                            "rows": [[name_text(p), p["kind"], f"{lat_text(p['lat'])}, {lon_text(p['lon'])}", *self.row_of(p)[2:]]
                                     for p in of[g][:IN_REPORT]],
                            "widths": [27, 17, 21, 12, 23], "aligns": "llccl"} for g in groups]}
