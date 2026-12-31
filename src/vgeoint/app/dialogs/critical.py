"""Cầu, nút giao trọng yếu: a click on the map, and the bridges and junctions around it whose loss lengthens the ways the most.
Not in the C++ app. They are found by vgeoint.ai.scripts.critical; the window is that of Sân bay, doanh trại.
"""

from qgis.PyQt.QtWidgets import QHeaderView

from vgeoint.ai.scripts import critical
from vgeoint.app import coordinates as cd
from vgeoint.app.dialogs.bases import IN_REPORT, NO_NAME, ORANGE, SOURCE, BasesDialog
from vgeoint.app.dialogs.landing import circle
from vgeoint.app.dialogs.route import distance
from vgeoint.app.dialogs.terrain import number
from vgeoint.app.intel_report import lat_text, lon_text

GROUP = "Cầu, nút giao trọng yếu"  # in the layer panel
# group -> name, color, sign on the map, shown at first
LOOKS = {
    critical.CUT: ("Mất là bị cắt rời", "#d03b3b", "square", True),
    critical.FAR: (f"Đi vòng từ {critical.FAR_KM} km", "#c98500", "square", True),
    critical.NEAR: (f"Đi vòng dưới {critical.FAR_KM} km", "#2a78d6", "square", True),
    critical.JUNCTION: ("Nút giao", "#8a5cd1", "circle", True),
}
HEADERS = ["Hạng", "Tên", "Nếu mất", "Ảnh hưởng", "Thời gian thêm", "Cách điểm chọn"]
FIRST = 3  # places told at once
NOTE = ("Xếp hạng theo số đường đi trong khu vực phải qua đó và thời gian phải đi thêm nếu mất. Các đường đi được tính giữa những điểm "
        "rải đều trong khu vực (ưu tiên nơi đông dân), không phải lưu lượng xe thật; chưa xét tải trọng, đường một chiều và ùn tắc. "
        "Đường, cầu lấy từ bản đồ mở OpenStreetMap, có thể thiếu hoặc cũ. Cần đối chiếu thực địa trước khi dùng.")


def name_text(p: dict) -> str:
    return p["name"] or (p["kind"] + " " + NO_NAME)


def loss_text(p: dict) -> str:
    """What happens without it."""
    if p["group"] == critical.JUNCTION and p["longer"] >= 100:
        return f"đi thêm trung bình {distance(p['longer'])}" + (f", cắt rời {', '.join(p['cut'][:2])}" if p["cut"] and not p["outside"] else "")
    if p["cut"] and not p["outside"]:
        names = ", ".join(p["cut"][:3]) + (f" và {len(p['cut']) - 3} nơi khác" if len(p["cut"]) > 3 else "")
        return f"cắt rời {names}"
    if p["outside"]:
        return "không còn đường vòng trong khu vực, phải vòng ra ngoài"
    if p["group"] == critical.CUT or p["lost"]:
        return "cắt rời một phần khu vực"
    if p["detour"] is not None:
        return f"đi vòng thêm {distance(p['detour'])}"
    return "phải đi đường khác chậm hơn"


def share_text(p: dict) -> str:
    return f"{number(100 * p['share'], 0)}% đường đi" if p["share"] >= 0.01 else "dưới 1% đường đi"


def minutes_text(p: dict) -> str:
    if p["share"] <= p["lost"]:  # nobody gets around
        return ""
    return f"{number(p['minutes'], 0 if p['minutes'] >= 10 else 1)} phút" if p["minutes"] >= 0.1 else "dưới 0,1 phút"


class CriticalDialog(BasesDialog):
    TITLE, SCRIPT, RESULT = "Tìm cầu, nút giao trọng yếu", "critical.py", "critical"
    LAYER_PROPERTY, GROUP, SETTINGS_GROUP = "vgeoint/critical", GROUP, "Critical"
    ICON, TEMPLATE, FILE = "mIconWarning.svg", "critical", "cau_nut_giao_trong_yeu"
    LOOKS, HEADERS, NOTE = LOOKS, HEADERS, NOTE
    RADIUS = (3, 10, critical.MAX_KM)
    LARGE, SIZES, RIGHT = critical.CUT, {critical.CUT: 4.5, critical.FAR: 4}, (0, 3, 4, 5)
    PRIORITY = "max(1, 10 - hang / 4)"
    COMPACT, WIDE = (560, 290), (860, 640)
    PICTURES = False
    FIELDS = ("&field=hang:int&field=ten:string&field=loai:string&field=nhom:string&field=neu_mat:string&field=vong_them_m:double"
              "&field=ti_le_duong_di:double&field=phut_them:double&field=cach_km:double&field=thong_tin:string&field=mgrs:string"
              "&field=osm:string&field=nhan:string")

    def _build_ui(self):
        super()._build_ui()
        self.table.setToolTip("Bấm vào một dòng để xem nơi đó trên bản đồ. Ảnh hưởng: phần các đường đi trong khu vực phải qua nơi đó")
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(1, 220)

    def headline(self) -> str:
        radius, places = number(self.found["radius"]), self.places()
        if not places:
            return (f"<b>Không có cầu hay nút giao nào trọng yếu</b> trong bán kính {radius} km: mất nơi nào cũng có đường khác gần đó, hoặc "
                    "bản đồ mở chưa vẽ đủ đường.")
        first = "; ".join(f"<b>{name_text(p)}</b> ({loss_text(p)})" for p in places[:FIRST])
        text = f"Trọng yếu nhất trong bán kính {radius} km: {first}."
        cut = sum(p["group"] == critical.CUT for p in places)
        text += f" {cut} cầu nếu mất thì có nơi bị cắt rời." if cut else ""
        return text + ("" if self.found["streets"] else " Vùng rộng nên không tính các phố nhỏ.")

    @staticmethod
    def row_of(p: dict) -> list[str]:
        return [str(p["rank"]), name_text(p), loss_text(p), share_text(p), minutes_text(p), distance(1000 * p["distance"])]

    @staticmethod
    def more_of(p: dict) -> str:
        text = f"\n{p['info'][:1].upper()}{p['info'][1:]}" if p["info"] else ""
        return text + (f"\nBị cắt rời: {', '.join(p['cut'][:20])}" if len(p["cut"]) > 3 and not p["outside"] else "")

    @staticmethod
    def words_of(p: dict) -> str:
        return f"{p['name']} {p['kind']} {p['info']} {' '.join(p['cut'])}"

    @staticmethod
    def attributes_of(p: dict) -> list:
        return [p["rank"], name_text(p), p["kind"], p["group"], loss_text(p), p["detour"], p["share"], p["minutes"], p["distance"],
                p["info"], cd.mgrs(p["lon"], p["lat"]), p["osm"], f"{p['rank']}. {name_text(p)}"]

    def report_section(self, layer: str, groups: list[str]) -> dict:
        r, places = self.found, self.shown()
        lon, lat = r["centre"]
        box = circle(lon, lat, r["radius"] * 1000).boundingBox()
        paragraphs = [f"Khu vực: bán kính {number(r['radius'])} km quanh điểm {lat_text(lat)}, {lon_text(lon)} (WGS-84).",
                      "Số nơi được nêu: " + ", ".join(f"{LOOKS[g][0][0].lower()}{LOOKS[g][0][1:]} {sum(p['group'] == g for p in places)}"
                                                      for g in groups) + "."
                      + (f" Bảng nêu {IN_REPORT} nơi xếp đầu." if len(places) > IN_REPORT else "")
                      + ("" if r["streets"] else " Không tính các phố nhỏ."), NOTE]
        if self.name_edit.text().strip():
            paragraphs[1] += f" Đã lọc theo “{self.name_edit.text().strip()}”."
        area = self._layer("vung")
        return {"key": self.SCRIPT, "name": f"{GROUP}: {len(places)} nơi", "heading": GROUP, "source": SOURCE, "paragraphs": paragraphs,
                "figures": [{"caption": "Sơ đồ cầu, nút giao trọng yếu", "title": "Sơ đồ cầu, nút giao trọng yếu",
                             "legend": [*([LOOKS[g][1], LOOKS[g][2], LOOKS[g][0]] for g in groups), [ORANGE, "line", "Khu vực tìm"]],
                             "layers": [layer, *([area.id()] if area is not None else [])],
                             "extent": [box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()],
                             "background": r["background"]}],
                "tables": [{"caption": GROUP, "headers": ["Hạng", "Tên", "Tọa độ (WGS-84)", "Nếu mất", "Ảnh hưởng", "Thời gian thêm"],
                            "rows": [[str(p["rank"]), name_text(p), f"{lat_text(p['lat'])}, {lon_text(p['lon'])}", loss_text(p),
                                      share_text(p), minutes_text(p)] for p in places[:IN_REPORT]],
                            "widths": [7, 24, 20, 27, 11, 11], "aligns": "clclcc"}]}
