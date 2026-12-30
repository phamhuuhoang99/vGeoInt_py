"""Giám sát ngập lụt: flooded land on the free Sentinel-1 radar images. Not in the C++ app.

The window of Giám sát biển (table of the passes, map, small panel, Lập báo cáo tin) with other inputs; the work is
done by vgeoint.ai.scripts.flood_monitor.
"""

from qgis.core import QgsFillSymbol, QgsProject, QgsSingleSymbolRenderer, QgsVectorLayer
from qgis.PyQt.QtWidgets import QDateEdit, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QSpinBox

from vgeoint.app.dialogs.sea_monitor import PASS_PROPERTY, SeaMonitorDialog

REPORT_ZONES = 20  # the largest zones are listed in Lập báo cáo tin
HEADERS = ["Thời gian chụp (giờ VN)", "Ảnh", "Quan sát được", "Ngập (ha)", "Tăng, giảm (ha)", "Ruộng ngập (ha)",
           "Ghi chú"]
NOTE = ("Vùng ngập là đất khô trong “thời gian khô” nhưng thành mặt nước ở lượt chụp đang xét. Radar chụp được cả ban "
        "đêm và qua mây, nhưng không thấy nước trong khu dân cư và dưới tán cây, nên diện tích thực có thể lớn hơn. "
        "Ruộng lúa vừa cho nước vào cũng hiện như ngập: hãy chọn thời gian khô cùng vụ. Kết quả là nghi vấn, cần "
        "người giải đoán xem lại.")


def hectares(value: float) -> str:
    return f"{value:,.0f}".replace(",", ".")


def pass_note(p: dict) -> str:
    if p["reason"]:
        return "Không dùng được: " + p["reason"]
    notes = [f"{p['zones']} vùng"]
    if p["built_ha"]:
        notes.append(f"{hectares(p['built_ha'])} ha đất xây dựng")
    if p["wet_before_ha"]:
        notes.append(f"không tính {hectares(p['wet_before_ha'])} ha đã có nước trong thời gian khô")
    if p["references"] < 2:
        notes.append("chỉ có 1 ảnh lúc khô, kém tin cậy")
    return "; ".join(notes)


class FloodMonitorDialog(SeaMonitorDialog):
    title, panel_title, icon = "Giám sát ngập lụt bằng ảnh radar miễn phí", "Giám sát ngập lụt", "ChangeDetection.svg"
    script, settings_group, folder_name = "flood_monitor.py", "FloodMonitor", "GiamSatNgapLut"
    headers, note, max_side_km = HEADERS, NOTE, 50  # flood_monitor.MAX_SIDE
    area_example, default_region = "đồng bằng Thừa Thiên Huế", (107.40, 16.38, 107.75, 16.65)
    result_key, result_layer, result_name = "zones", "flood", "Vùng ngập"
    can_assess = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.resize(1300, 700)  # the notes are longer than those of the ships

    # ----------------------------------------------------------------- inputs
    def _build_time_box(self, dates) -> QGroupBox:
        self.dry_start_date, self.dry_end_date = QDateEdit(self), QDateEdit(self)
        dry = QHBoxLayout()
        for edit in (self.dry_start_date, self.dry_end_date):
            edit.setCalendarPopup(True)
            edit.setDisplayFormat("dd/MM/yyyy")
            edit.setToolTip("Khoảng thời gian không ngập, ngay trước đợt mưa lũ, dài ít nhất 40 ngày để có đủ ảnh")
        dry.addWidget(self.dry_start_date)
        dry.addWidget(QLabel("đến", self))
        dry.addWidget(self.dry_end_date)
        dry.addStretch(1)
        self._dry_chosen = False  # True: the user's own dates, no longer moved with the start of the period
        self._move_dry_period()
        self.start_date.dateChanged.connect(self._move_dry_period)
        for edit in (self.dry_start_date, self.dry_end_date):
            edit.dateChanged.connect(self._dry_edited)

        self.max_spin = QSpinBox(self)
        self.max_spin.setRange(1, 30)
        self.max_spin.setToolTip("Nếu có nhiều ảnh hơn, chỉ phân tích chừng này ảnh, chọn trải đều trong thời gian giám sát")
        self.area_spin = QDoubleSpinBox(self)
        self.area_spin.setRange(0.1, 1000)
        self.area_spin.setDecimals(1)
        self.area_spin.setSuffix(" ha")
        self.area_spin.setToolTip("Không tính vùng ngập nhỏ hơn")
        box = QGroupBox("2. Thời gian", self)
        form = QFormLayout(box)
        form.addRow("Giám sát từ ngày:", dates)
        form.addRow("Thời gian khô để so sánh:", dry)
        form.addRow("Số ảnh tối đa:", self.max_spin)
        form.addRow("Vùng ngập tối thiểu:", self.area_spin)
        return box

    def _move_dry_period(self, *_):
        if self._dry_chosen:
            return
        for edit, days in ((self.dry_start_date, -80), (self.dry_end_date, -20)):
            edit.blockSignals(True)
            edit.setDate(self.start_date.date().addDays(days))
            edit.blockSignals(False)

    def _dry_edited(self, *_):
        self._dry_chosen = True

    def _load_options(self, value):
        self.area_spin.setValue(float(value("MinArea", 1)))

    def _options(self) -> list[tuple]:
        return [("MinArea", self.area_spin.value())]

    def _option_problem(self) -> str:
        if self.dry_start_date.date() > self.dry_end_date.date():
            return "Ngày bắt đầu của thời gian khô phải trước ngày kết thúc."
        if self.dry_start_date.date() <= self.end_date.date() and self.dry_end_date.date() >= self.start_date.date():
            return "Thời gian khô không được trùng với thời gian giám sát."
        return ""

    def _script_options(self) -> list[str]:
        return ["--dry_start", self.dry_start_date.date().toString("yyyy-MM-dd"),
                "--dry_end", self.dry_end_date.date().toString("yyyy-MM-dd"), "--min_area", str(self.area_spin.value())]

    # ---------------------------------------------------------------- results
    def load_summary(self, path: str) -> bool:
        loaded = super().load_summary(path)
        self.table.resizeRowsToContents()  # the notes take several lines
        return loaded

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.table.resizeRowsToContents()

    @staticmethod
    def pass_row(p: dict) -> list[str]:
        def number(value, sign=""):
            return "–" if value is None or p["reason"] else (sign if value > 0 else "") + hectares(value)

        return [p["time"], p["sensor"], f"{p['visible']}%", number(p["flood_ha"]), number(p["change_ha"], "+"),
                number(p["crop_ha"]), pass_note(p)]

    @staticmethod
    def pass_found(p: dict) -> str:
        return f"ngập {hectares(p['flood_ha'])} ha"

    @staticmethod
    def pass_filter(p: dict) -> str:
        return f'"luot" = {int(p["index"])}'

    @staticmethod
    def pass_symbol() -> QgsFillSymbol:
        return QgsFillSymbol.createSimple({"color": "0,120,255,150", "outline_color": "0,70,200", "outline_width": "0.1"})

    def impact_of(self, p: dict) -> tuple[str, str] | None:
        return ("flood", self.pass_filter(p)) if p["flood_ha"] else None

    def _report_values(self, p: dict, targets: QgsVectorLayer) -> dict:
        """A flood has hundreds of zones: the largest are the targets, the others are drawn under them."""
        project, key = QgsProject.instance(), f"{self.summary['zones']}|{p['index']}|report"
        largest = next((lyr for lyr in project.mapLayers().values() if lyr.customProperty(PASS_PROPERTY) == key), None)
        if largest is None:
            largest = QgsVectorLayer(targets.source().split("|subset=")[0],
                                     f"{REPORT_ZONES} vùng ngập lớn nhất {p['time']}", "ogr")
            largest.setSubsetString(f'{self.pass_filter(p)} AND "hang" <= {REPORT_ZONES}')
            largest.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(
                {"style": "no", "outline_color": "255,0,0", "outline_width": "0.4"})))
            largest.setCustomProperty(PASS_PROPERTY, key)
            self.add_to_day(p, largest)
        text = f"Tổng diện tích ngập phát hiện được khoảng {hectares(p['flood_ha'])} ha"
        if p["crop_ha"]:
            text += f", trong đó đất canh tác khoảng {hectares(p['crop_ha'])} ha"
        if p["zones"] > REPORT_ZONES:
            text += f". Bảng 2 liệt kê {REPORT_ZONES} vùng lớn nhất trong tổng số {p['zones']} vùng ngập"
        smallest = f"{self.summary.get('min_area_ha', 1):g}".replace(".", ",")
        return {"targets": largest, "template": "flood", "assessment": text + ".",
                "timeline_note": f"Chỉ tính vùng ngập rộng từ {smallest} ha."}
