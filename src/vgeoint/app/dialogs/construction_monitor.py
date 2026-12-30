"""Giám sát công trình mới: ground cleared, new roads, filled water on the free Sentinel-2 images. Not in the C++ app.

The window of Giám sát biển (table, map, small panel, Lập báo cáo tin) with other inputs; the work is done by
vgeoint.ai.scripts.construction_monitor.
"""

from qgis.core import QgsFillSymbol, QgsProject, QgsSingleSymbolRenderer, QgsVectorLayer
from qgis.PyQt.QtWidgets import QCheckBox, QDoubleSpinBox, QFormLayout, QGroupBox, QSpinBox

from vgeoint.app.dialogs.sea_monitor import PASS_PROPERTY, SeaMonitorDialog

REPORT_ZONES = 20  # the largest zones are listed in Lập báo cáo tin
MIN_DAYS, MAX_DAYS = 60, 732  # construction_monitor
HEADERS = ["Thời gian chụp (giờ VN)", "Ảnh", "Quan sát được", "Công trình mới (ha)", "Thêm (ha)", "Số vùng", "Ghi chú"]
NOTE = ("Tìm nơi trong năm trước còn cây xanh hoặc mặt nước, nay trơ đất hoặc đã xây và giữ nguyên như vậy đến ảnh cuối. "
        "Ảnh nét 10 m nên không thấy nhà nhỏ, đường hẹp, công trình xây trên đất đã trống sẵn; nơi mới làm ở ảnh cuối cùng "
        "cũng chưa được tính. Rừng bị khai thác trắng, sạt lở, ruộng bỏ hoang có thể bị nhầm là công trình. Kết quả là "
        "nghi vấn, cần người giải đoán xem lại.")


def area_text(value: float) -> str:
    """One decimal under 10 ha."""
    text = f"{value:.1f}" if abs(value) < 10 else f"{value:,.0f}".replace(",", ".")
    return text.replace(".", ",") if abs(value) < 10 else text


def pass_note(p: dict) -> str:
    if p["reason"]:
        return "Không dùng được: " + p["reason"]
    if p["before"]:
        return "Ảnh trước thời gian giám sát, để so sánh"
    return "; ".join(f"{p[key]} {name}" for key, name in (("roads", "vùng nghi đường mới"), ("filled", "vùng san lấp mặt nước"))
                     if p[key])


class ConstructionMonitorDialog(SeaMonitorDialog):
    title, panel_title = "Giám sát công trình mới bằng ảnh miễn phí", "Giám sát công trình mới"
    icon = "BuildingSegmentation.svg"
    script, settings_group, folder_name = "construction_monitor.py", "ConstructionMonitor", "GiamSatCongTrinh"
    headers, note, max_side_km = HEADERS, NOTE, 30  # construction_monitor.MAX_SIDE
    area_example, default_region = "sân bay Long Thành, Đồng Nai", (106.99, 10.74, 107.08, 10.82)
    result_key, result_layer, result_name = "constructions", "construction", "Công trình mới"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.resize(1300, 700)

    # ----------------------------------------------------------------- inputs
    def _build_time_box(self, dates) -> QGroupBox:
        self.start_date.setDate(self.end_date.date().addDays(-365))
        self.max_spin = QSpinBox(self)
        self.max_spin.setRange(3, 24)
        self.max_spin.setToolTip("Chia đều thời gian giám sát, mỗi phần lấy ảnh ít mây nhất. Nhiều ảnh thì biết thời điểm\n"
                                 "xuất hiện sát hơn nhưng chạy lâu hơn.")
        self.area_spin = QDoubleSpinBox(self)
        self.area_spin.setRange(0.1, 1000)
        self.area_spin.setDecimals(1)
        self.area_spin.setSuffix(" ha")
        self.area_spin.setToolTip("Không tính vùng nhỏ hơn")
        self.crops_check = QCheckBox("Tính cả trên đất canh tác", self)
        self.crops_check.setToolTip("Ruộng chỉ được tính khi trơ đất lâu hơn một vụ (gần 4 tháng). Bỏ chọn nếu ruộng gây nhiều báo nhầm.")
        box = QGroupBox("2. Thời gian", self)
        form = QFormLayout(box)
        form.addRow("Từ ngày:", dates)
        form.addRow("Số ảnh tối đa:", self.max_spin)
        form.addRow("Diện tích tối thiểu:", self.area_spin)
        form.addRow("", self.crops_check)
        return box

    def _load_options(self, value):
        self.max_spin.setValue(int(value("MaxPasses", 12)))
        self.area_spin.setValue(float(value("MinArea", 0.5)))
        self.crops_check.setChecked(str(value("Crops", "true")) == "true")

    def _options(self) -> list[tuple]:
        return [("MinArea", self.area_spin.value()), ("Crops", "true" if self.crops_check.isChecked() else "false")]

    def _option_problem(self) -> str:
        days = self.start_date.date().daysTo(self.end_date.date())
        return "" if MIN_DAYS <= days <= MAX_DAYS else "Thời gian giám sát phải từ 2 tháng đến 2 năm."

    def _script_options(self) -> list[str]:
        return ["--min_area", str(self.area_spin.value()), *(["--crops"] if self.crops_check.isChecked() else [])]

    # ---------------------------------------------------------------- results
    def load_summary(self, path: str) -> bool:
        loaded = super().load_summary(path)
        self.table.resizeRowsToContents()  # the notes take several lines
        return loaded

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.table.resizeRowsToContents()

    def _update_buttons(self, *_):
        super()._update_buttons()
        p = self.selected_pass()
        if p is not None and p.get("before"):  # nothing to report on it
            self.report_btn.setEnabled(False)

    @staticmethod
    def pass_row(p: dict) -> list[str]:
        shown = not p["reason"] and not p["before"]
        return [p["time"], p["sensor"], f"{p['visible']}%", area_text(p["new_ha"]) if shown else "–",
                ("+" if p["added_ha"] > 0 else "") + area_text(p["added_ha"]) if shown else "–",
                str(p["zones"]) if shown else "–", pass_note(p)]

    @staticmethod
    def pass_found(p: dict) -> str:
        return "ảnh trước để so sánh" if p["before"] else f"{p['zones']} vùng mới, {area_text(p['new_ha'])} ha"

    @staticmethod
    def pass_filter(p: dict) -> str:
        return f'"luot" = {int(p["index"])}'

    @staticmethod
    def pass_symbol() -> QgsFillSymbol:
        return QgsFillSymbol.createSimple({"color": "255,0,160,40", "outline_color": "255,0,160", "outline_width": "0.5"})

    def _report_values(self, p: dict, targets: QgsVectorLayer) -> dict:
        if p["zones"] > REPORT_ZONES:
            project, key = QgsProject.instance(), f"{self.summary['constructions']}|{p['index']}|report"
            largest = next((lyr for lyr in project.mapLayers().values() if lyr.customProperty(PASS_PROPERTY) == key), None)
            if largest is None:
                largest = QgsVectorLayer(targets.source().split("|subset=")[0],
                                         f"{REPORT_ZONES} công trình mới lớn nhất {p['time']}", "ogr")
                largest.setSubsetString(f'{self.pass_filter(p)} AND "hang" <= {REPORT_ZONES}')
                largest.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(
                    {"style": "no", "outline_color": "255,0,0", "outline_width": "0.4"})))
                largest.setCustomProperty(PASS_PROPERTY, key)
                self.add_to_day(p, largest)
            targets = largest
        text = f"Tổng diện tích công trình mới, đất mới san ủi phát hiện được khoảng {area_text(p['new_ha'])} ha"
        if p["zones"] > REPORT_ZONES:
            text += f". Bảng 2 liệt kê {REPORT_ZONES} vùng lớn nhất trong tổng số {p['zones']} vùng"
        return {"targets": targets, "template": "construction", "assessment": text + ".",
                "timeline_note": f"Chỉ tính vùng rộng từ {f'{self.summary['min_area_ha']:g}'.replace('.', ',')} ha."}
