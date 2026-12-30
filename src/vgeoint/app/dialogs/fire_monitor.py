"""Giám sát cháy: active fires (VIIRS, MODIS) and burnt land (Sentinel-2), free data. Not in the C++ app.

The window of Giám sát biển (table, map, small panel, Lập báo cáo tin) with other inputs; the work is done by
vgeoint.ai.scripts.fire_monitor. A row of the table is a day with fires, or a Sentinel-2 image.
"""

from qgis.core import QgsFillSymbol, QgsProject, QgsSingleSymbolRenderer, QgsVectorLayer
from qgis.PyQt.QtWidgets import QCheckBox, QDoubleSpinBox, QFormLayout, QGroupBox, QSpinBox

from vgeoint.app.dialogs.flood_monitor import hectares
from vgeoint.app.dialogs.sea_monitor import PASS_PROPERTY, SeaMonitorDialog

REPORT_ZONES = 20  # the strongest fires or the largest zones are listed in Lập báo cáo tin
MAX_DAYS = 366  # fire_monitor.MAX_DAYS
HEADERS = ["Ngày (giờ VN)", "Nguồn", "Quan sát được", "Điểm cháy", "Đã cháy (ha)", "Cháy thêm (ha)", "Ghi chú"]
NOTE = ("Điểm cháy là ô ảnh nóng bất thường (VIIRS 375 m, MODIS 1 km), không phải vị trí chính xác của ngọn lửa. Vùng đã "
        "cháy tìm trên ảnh Sentinel-2 bằng cách so với ảnh trước thời gian giám sát. Vệ tinh có thể bỏ sót đám cháy nhỏ, "
        "cháy dưới mây hoặc cháy giữa hai lượt bay; đất vừa phát quang có thể bị nhầm là đã cháy. Kết quả là nghi vấn, "
        "cần người giải đoán xem lại.")


def decimal(value: float) -> str:
    return f"{value:g}".replace(".", ",")


def pass_note(p: dict) -> str:
    if p["reason"]:
        return "Không dùng được: " + p["reason"]
    if p["fires"] is None:
        notes = [f"{p['zones']} vùng"]
        if p["forest_ha"]:
            notes.append(f"{hectares(p['forest_ha'])} ha rừng")
        return "; ".join(notes)
    notes = []
    if p["fires"]:
        notes.append(f"{p['groups']} cụm")
        if p["forest_fires"]:
            notes.append(f"{p['forest_fires']} điểm trên đất rừng")
        notes.append(f"mạnh nhất {decimal(p['power_mw'])} MW")
    if p["factories"]:
        notes.append(f"không tính {p['factories']} nguồn nhiệt cố định, nghi nhà máy")
    return "; ".join(notes)


def days_text(summary: dict) -> str:
    """What the days that are not in the table mean."""
    if "spots" not in summary["sources"]:
        return ""
    text = (f"Số liệu điểm cháy có đủ cho {summary['days_checked']} ngày; ngày không có trong bảng là không phát hiện điểm cháy"
            if summary["days_checked"] else "Chưa có số liệu điểm cháy")
    if summary["days_missing"] and summary["days_checked"]:
        text += f", trừ {summary['days_missing']} ngày chưa có số liệu"
    return text + "."


class FireMonitorDialog(SeaMonitorDialog):
    title, panel_title, icon = "Giám sát cháy bằng ảnh vệ tinh miễn phí", "Giám sát cháy", "mIconWarning.svg"
    script, settings_group, folder_name = "fire_monitor.py", "FireMonitor", "GiamSatChay"
    headers, note, max_side_km = HEADERS, NOTE, 50  # fire_monitor.MAX_SIDE
    area_example, default_region = "rừng núi Hồng Lĩnh, Hà Tĩnh", (105.67, 18.55, 105.76, 18.64)
    result_key, result_layer, result_name = "fires", "fire", "Cháy"
    can_assess = True
    sources = {"VIIRS": "Điểm cháy của vệ tinh VIIRS (NASA FIRMS), độ phân giải 375 m",
               "MODIS": "Điểm cháy của vệ tinh MODIS (NASA), độ phân giải 1 km",
               "Sentinel-2": "Ảnh quang học Sentinel-2, độ phân giải 20 m"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.resize(1300, 700)

    # ----------------------------------------------------------------- inputs
    def _build_time_box(self, dates) -> QGroupBox:
        self.spots_check = QCheckBox("Điểm đang cháy, từng ngày (VIIRS, MODIS)", self)
        self.burnt_check = QCheckBox("Vùng đã cháy, diện tích (Sentinel-2)", self)
        self.max_spin = QSpinBox(self)
        self.max_spin.setRange(1, 20)
        self.max_spin.setToolTip("Nếu có nhiều ảnh hơn, chỉ phân tích chừng này ảnh, chọn những ảnh ít mây nhất")
        self.area_spin = QDoubleSpinBox(self)
        self.area_spin.setRange(0.5, 1000)
        self.area_spin.setDecimals(1)
        self.area_spin.setSuffix(" ha")
        self.area_spin.setToolTip("Không tính vùng đã cháy nhỏ hơn")
        self.crops_check = QCheckBox("Tính cả vùng cháy trên đất canh tác", self)
        self.crops_check.setToolTip("Đốt rơm rạ, đốt nương. Ruộng vừa thu hoạch hoặc vừa cày có thể bị nhầm là đã cháy.")
        self.burnt_check.toggled.connect(self._update_burnt)
        box = QGroupBox("2. Thời gian và nội dung", self)
        form = QFormLayout(box)
        form.addRow("Từ ngày:", dates)
        form.addRow("Tìm:", self.spots_check)
        form.addRow("", self.burnt_check)
        form.addRow("Số ảnh Sentinel-2 tối đa:", self.max_spin)
        form.addRow("Vùng cháy tối thiểu:", self.area_spin)
        form.addRow("", self.crops_check)
        return box

    def _update_burnt(self, *_):
        for widget in (self.max_spin, self.area_spin, self.crops_check):
            widget.setEnabled(self.burnt_check.isChecked())

    def _load_options(self, value):
        self.max_spin.setValue(int(value("MaxPasses", 6)))
        self.area_spin.setValue(float(value("MinArea", 2)))
        for check, key, default in ((self.spots_check, "Spots", "true"), (self.burnt_check, "Burnt", "true"),
                                    (self.crops_check, "Crops", "false")):
            check.setChecked(str(value(key, default)) == "true")
        self._update_burnt()

    def _options(self) -> list[tuple]:
        return [("MinArea", self.area_spin.value()), *(
            (key, "true" if check.isChecked() else "false")
            for key, check in (("Spots", self.spots_check), ("Burnt", self.burnt_check), ("Crops", self.crops_check)))]

    def _option_problem(self) -> str:
        if not (self.spots_check.isChecked() or self.burnt_check.isChecked()):
            return "Hãy chọn tìm điểm đang cháy, vùng đã cháy hoặc cả hai."
        if self.start_date.date().daysTo(self.end_date.date()) >= MAX_DAYS:
            return "Thời gian giám sát dài nhất là một năm."
        return ""

    def _script_options(self) -> list[str]:
        sources = [key for key, check in (("spots", self.spots_check), ("burnt", self.burnt_check)) if check.isChecked()]
        return ["--sources", ",".join(sources), "--min_area", str(self.area_spin.value()),
                *(["--crops"] if self.crops_check.isChecked() else [])]

    # ---------------------------------------------------------------- results
    def load_summary(self, path: str) -> bool:
        loaded = super().load_summary(path)
        if loaded:
            passes = self.summary["passes"]
            days = sum(p["fires"] is not None for p in passes)
            parts = []
            if "spots" in self.summary["sources"]:
                parts.append(f"{days} ngày có điểm cháy" if days else "Không có điểm cháy")
                missing = self.summary["days_missing"]
                if missing:
                    parts[-1] += f" ({missing} ngày chưa có số liệu)"
            if "burnt" in self.summary["sources"]:
                images = len(passes) - days
                parts.append(f"{images} ảnh Sentinel-2" if images else "không có ảnh Sentinel-2 đủ quang mây")
            text = ", ".join(parts)
            if self.summary["problems"]:
                text = "Kết quả chưa đủ, một nguồn bị lỗi: " + text
            self.status_label.setText(text[:1].upper() + text[1:])
            self.status_label.setToolTip("\n".join([*self.summary["problems"], days_text(self.summary)]))
        self.table.resizeRowsToContents()  # the notes take several lines
        self._update_panel()
        return loaded

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.table.resizeRowsToContents()

    @staticmethod
    def pass_row(p: dict) -> list[str]:
        def number(value, sign=""):
            return "–" if value is None or p["reason"] else (sign if value > 0 else "") + hectares(value)

        return [p["time"], p["sensor"], "–" if p["visible"] is None else f"{p['visible']}%", number(p["fires"]),
                number(p["burnt_ha"]), number(p["new_ha"], "+"), pass_note(p)]

    @staticmethod
    def pass_found(p: dict) -> str:
        return f"đã cháy {hectares(p['burnt_ha'])} ha" if p["fires"] is None else f"{p['fires']} điểm cháy"

    @staticmethod
    def pass_symbol() -> QgsFillSymbol:
        return QgsFillSymbol.createSimple({"color": "255,120,0,90", "outline_color": "230,0,0", "outline_width": "0.4"})

    def impact_of(self, p: dict) -> tuple[str, str] | None:
        if p["fires"] is None:
            return ("burnt", self.pass_filter(p)) if p["burnt_ha"] else None
        return ("spots", f'{self.pass_filter(p)} AND "co_dinh" = 0') if p["fires"] else None  # not the factories

    def _report_values(self, p: dict, targets: QgsVectorLayer) -> dict:
        spots = p["fires"] is not None
        count = p["fires"] if spots else p["zones"]
        project, key = QgsProject.instance(), f"{self.summary['fires']}|{p['index']}|report"
        if count > REPORT_ZONES:
            largest = next((lyr for lyr in project.mapLayers().values() if lyr.customProperty(PASS_PROPERTY) == key), None)
            if largest is None:
                name = "điểm cháy mạnh nhất" if spots else "vùng đã cháy lớn nhất"
                largest = QgsVectorLayer(targets.source().split("|subset=")[0], f"{REPORT_ZONES} {name} {p['time']}", "ogr")
                largest.setSubsetString(f'{self.pass_filter(p)} AND "hang" <= {REPORT_ZONES}')
                largest.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(
                    {"style": "no", "outline_color": "255,0,0", "outline_width": "0.4"})))
                largest.setCustomProperty(PASS_PROPERTY, key)
                self.add_to_day(p, largest)
            targets = largest
        if spots:
            text = f"Ngày {p['time']} phát hiện {p['fires']} điểm cháy"
            if p["fires"]:
                text += f", tập trung thành {p['groups']} cụm" if p["groups"] > 1 else ", nằm trong một cụm"
            if p["forest_fires"]:
                text += f", trong đó {p['forest_fires']} điểm trên đất rừng"
        else:
            text = f"Tổng diện tích đã cháy phát hiện được khoảng {hectares(p['burnt_ha'])} ha"
            if p["forest_ha"]:
                text += f", trong đó rừng khoảng {hectares(p['forest_ha'])} ha"
        if count > REPORT_ZONES:
            text += (f". Bảng 2 liệt kê {REPORT_ZONES} điểm cháy mạnh nhất" if spots else
                     f". Bảng 2 liệt kê {REPORT_ZONES} vùng lớn nhất trong tổng số {count} vùng")
        note = days_text(self.summary)
        if "burnt" in self.summary["sources"]:
            note = f"{note} Chỉ tính vùng cháy rộng từ {decimal(self.summary['min_area_ha'])} ha.".strip()
        return {"targets": targets, "template": "fire", "assessment": text + ".", "timeline_note": note}
