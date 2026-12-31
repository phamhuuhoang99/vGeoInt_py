"""Dò thay đổi giữa hai năm: a click on the map, and where the ground around it is no longer what it was. Not in the C++ app.
The places are found by vgeoint.ai.scripts.ground_change; the window is that of Sân bay, doanh trại.
"""

import json
from datetime import date
from pathlib import Path

from qgis.core import QgsProject, QgsRasterLayer
from qgis.PyQt.QtCore import QPoint, QSize, Qt, QUrl
from qgis.PyQt.QtGui import QPixmap
from qgis.PyQt.QtWidgets import QComboBox, QHBoxLayout, QHeaderView, QLabel, QPushButton

from vgeoint.ai.scripts import ground_change as change
from vgeoint.app import coordinates as cd
from vgeoint.app.dialogs._map_run import temporary_folder
from vgeoint.app.dialogs.bases import IN_REPORT, ORANGE, BasesDialog, area_text
from vgeoint.app.dialogs.landing import circle
from vgeoint.app.dialogs.route import distance
from vgeoint.app.dialogs.terrain import number
from vgeoint.app.intel_report import lat_text, lon_text

GROUP = "Thay đổi giữa hai năm"  # in the layer panel
SOURCE = ("AlphaEarth Foundations Satellite Embedding © Google, Google DeepMind (CC BY 4.0); loại đất học từ ESA WorldCover 2021 "
          "(CC BY 4.0); ảnh Copernicus Sentinel-2")
# group -> name, color, sign on the map, shown at first
LOOKS = {
    change.BUILDING: ("Xây dựng, san nền", "#d03b3b", "square", True),
    change.CLEARED: ("Mất cây", "#c98500", "diamond", True),
    change.WATERS: ("Đổi mặt nước", "#2a78d6", "circle", True),
    change.OTHER: ("Đổi cây trồng, khác", "#7a7a7a", "circle", False),
}
PICTURE = "vgeoint/change_picture"  # not LAYER_PROPERTY: they are images like others, for So sánh ảnh trước/sau
HEADERS = ["Tên", "Ảnh trước | sau", "Loại thay đổi", "Trước → sau", "Diện tích", "Cách tâm vùng"]
NOTE = ("Mô hình AI so ảnh vệ tinh của cả năm này với cả năm kia, chi tiết {} m. Loại đất trước và sau chỉ là ước đoán, hay nhầm giữa đất "
        "trống, ruộng và công trình. Không thấy được nhà nhỏ, thay đổi trong thời gian ngắn. Cần xem lại từng nơi trên ảnh trước khi dùng.")


class GroundChangeDialog(BasesDialog):
    TITLE, SCRIPT, RESULT = "Dò thay đổi giữa hai năm bằng AI", "ground_change.py", "changes"
    LAYER_PROPERTY, GROUP, SETTINGS_GROUP = "vgeoint/ground_change", GROUP, "GroundChange"
    ICON, TEMPLATE, FILE = "mActionIdentify.svg", "ground_change", "thay_doi"
    LOOKS, HEADERS, NOTE = LOOKS, HEADERS, NOTE.format("10 đến 40")
    RADIUS = (3, 10, change.MAX_KM)
    LARGE, SIZES, RIGHT = change.BUILDING, {change.BUILDING: 3.5}, (4, 5)
    SOURCE = SOURCE
    PRIORITY = "min(10, 2 + dien_tich_ha / 10)"
    COMPACT, WIDE = (560, 290), (820, 690)
    PICTURES = False
    THUMB = 96  # pixels, the height of the images in the table
    FIELDS = ("&field=ten:string&field=loai:string&field=nhom:string&field=truoc:string&field=sau:string&field=dien_tich_ha:double"
              "&field=cach_km:double&field=mgrs:string&field=nam:string&field=nhan:string")

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        self._key = None  # the area whose numbers the folder has
        self.pictures: list[dict] = []  # year, time, picture
        self.previews: dict[str, str] = {}  # name of the place -> file with both years side by side
        super().__init__(parent, map_canvas, layer_tree_view)

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        last = date.today().year - 1  # the data of a year come out after it
        self.first_combo, self.last_combo = QComboBox(self), QComboBox(self)
        for combo, chosen in ((self.first_combo, last - 2), (self.last_combo, last)):
            for year in range(change.FIRST_YEAR, last + 1):
                combo.addItem(str(year), year)
            combo.setCurrentIndex(combo.findData(chosen))
            combo.setToolTip("So mặt đất của hai năm này; đổi năm thì phần mềm tính lại, không cần bấm lại bản đồ")
            combo.currentIndexChanged.connect(self._changed)
        self.pictures_btn = QPushButton("Xem ảnh hai năm", self)
        self.pictures_btn.setToolTip("Đặt ảnh hai năm lên bản đồ ở nơi đang chọn trong bảng, kéo vạch giữa để so sánh")
        self.pictures_btn.clicked.connect(self._pictures_clicked)
        super()._build_ui()
        self.name_edit.setPlaceholderText("Lọc theo tên, loại đất (gõ không dấu cũng được)")
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setIconSize(QSize(2 * self.THUMB + 4, self.THUMB))
        self.table.setWordWrap(True)
        self.table.itemSelectionChanged.connect(self._update)
        row = self.layout().itemAt(0).layout()  # that of the radius
        row.insertWidget(0, QLabel("Từ năm:", self))
        row.insertWidget(1, self.first_combo)
        row.insertWidget(2, QLabel("đến năm:", self))
        row.insertWidget(3, self.last_combo)
        row.insertSpacing(4, 12)
        row = QHBoxLayout()
        row.addWidget(self.pictures_btn)
        row.addStretch(1)
        self.details.layout().insertLayout(2, row)

    def years(self) -> list[int]:
        return sorted((self.first_combo.currentData(), self.last_combo.currentData()))

    def _say_next(self):
        empty = self.map_canvas is not None and not self.map_canvas.layers()
        self._say("Bản đồ đang trống. Hãy mở ảnh có tọa độ, hoặc bật Ảnh nền trực tuyến trong mục Ảnh vệ tinh, rồi bấm vào giữa khu vực."
                  if empty else "Chọn hai năm rồi bấm vào giữa khu vực. Phần mềm tìm nơi mới xây, san nền, mất cây, đổi mặt nước. Cần Internet.")

    def _update(self, *_):
        super()._update()
        self.pictures_btn.setEnabled(self._chosen() is not None and bool(self.pictures))

    def _chosen(self) -> dict | None:
        row, places = self.table.currentRow(), self.shown()
        return places[row] if self.table.selectedItems() and 0 <= row < len(places) else None

    # -------------------------------------------------------------------- run
    def compute(self, *_):
        if not self.points:
            return
        years = self.years()
        self._stop()
        self.found, self.pictures, self.previews = None, [], {}
        self._remove_pictures()
        self.table.setRowCount(0)
        if years[0] == years[1]:
            self._remove_layers("khu", "noi")
            self._say("Hãy chọn hai năm khác nhau.", wrong=True)
            self._update()
            return
        key = (self.points[0], self.radius_spin.value())
        if key != self._key or self._data is None:  # else only the years are others
            self._remove_layers()
            self._drop_data()
            self._data = temporary_folder("thay_doi_")
            self._key = key
        else:
            self._remove_layers("khu", "noi")
        self._show_area()
        self.RESULT = "changes"
        self._start(self._arguments(), "Đang tra kho dữ liệu...")

    def _arguments(self) -> list[str]:
        lon, lat = self.points[0]
        return [f"--centre={lon:.7f},{lat:.7f}", "--radius", str(self.radius_spin.value()), "--years", ",".join(map(str, self.years())),
                "--output", self._data.name]

    def _step(self, step: str) -> str:
        """The answer stays to be read while the images come."""
        text = super()._step(step)
        return f"{self.headline()}<br><i>{text}</i>" if self.RESULT == "pictures" and self.found else text

    def _on_finished(self, runner, exit_code: int, crashed: bool):
        pictures = runner is self._runner and self.RESULT == "pictures"
        super()._on_finished(runner, exit_code, crashed)
        if pictures and not self.pictures and self.found:
            self._say(f"{self.headline()}<br><i>Chưa tải được ảnh hai năm: {self.message.text()}</i>", strong=True)
            self._filter()

    # ----------------------------------------------------------------- result
    def load(self, path: str):
        if self.RESULT == "pictures":
            got = json.loads(Path(path).read_text(encoding="utf-8"))
            self.pictures, self.previews = got["pictures"], got["previews"]
            self._say(self.headline(), strong=True)
            self._filter()
            return
        super().load(path)
        if self.places():  # the table can be read meanwhile
            self.RESULT = "pictures"
            self._start([*self._arguments(), "--pictures"], self.headline())
            self._filter()

    def _filter(self, *_):
        super()._filter()
        pending = self.RESULT == "pictures" and self._running() and not self.previews
        for r, p in enumerate(self.shown()):
            item = self.table.item(r, 1)
            image = QPixmap(self.previews.get(p["name"], ""))
            if image.isNull():
                item.setText("đang tải ảnh..." if pending else "chưa có ảnh")
                continue
            item.setData(Qt.ItemDataRole.DecorationRole, image.scaledToHeight(self.THUMB, Qt.TransformationMode.SmoothTransformation))
            item.setToolTip(f'<img src="{QUrl.fromLocalFile(self.previews[p["name"]]).toString()}"><br>{p["name"]}: {self.became(p)}, {area_text(p)}')
            self.table.setRowHeight(r, self.THUMB + 6)

    def headline(self) -> str:
        radius, (first, last) = number(self.found["radius"]), self.found["years"]
        if not self.places():
            return f"<b>Không thấy nơi nào thay đổi đáng kể</b> từ năm {first} đến {last} trong bán kính {radius} km."
        of = {g: [p for p in self.places() if p["group"] == g] for g in LOOKS}

        def text(group, name):
            return f"{len(of[group])} nơi {name} ({number(sum(p['hectares'] for p in of[group]), 0)} ha)"

        return (f"<b>Từ năm {first} đến {last}: {text(change.BUILDING, 'xây dựng, san nền')}</b>, {text(change.CLEARED, 'mất cây')}, "
                f"{text(change.WATERS, 'đổi mặt nước')} trong bán kính {radius} km."
                + (f" Chỉ nêu {len(self.places())} nơi lớn nhất." if self.found["more"] else "")
                + " Rê chuột vào ảnh trong bảng để xem to.")

    @staticmethod
    def became(p: dict) -> str:
        one, other = change.NAMES[p["before"]], change.NAMES[p["after"]]
        if one != other:
            return f"{one} → {other}"
        return "công trình, đã xây lại hoặc sửa" if p["after"] == change.BUILT else f"{one}, đổi cách dùng"

    @staticmethod
    def row_of(p: dict) -> list[str]:
        return [p["name"], "", LOOKS[p["group"]][0], GroundChangeDialog.became(p), area_text(p), distance(1000 * p["distance"])]

    @staticmethod
    def more_of(p: dict) -> str:
        return ""

    @staticmethod
    def words_of(p: dict) -> str:
        return f"{p['name']} {LOOKS[p['group']][0]} {GroundChangeDialog.became(p)}"

    def attributes_of(self, p: dict) -> list:
        return [p["name"], LOOKS[p["group"]][0], p["group"], change.NAMES[p["before"]], change.NAMES[p["after"]], p["hectares"],
                p["distance"], cd.mgrs(p["lon"], p["lat"]), "-".join(map(str, self.found["years"])), p["name"]]

    # ----------------------------------------------------------------- layers
    def _remove_pictures(self):
        ids = [i for i, lyr in QgsProject.instance().mapLayers().items() if lyr.customProperty(PICTURE)]
        if ids:
            QgsProject.instance().removeMapLayers(ids)

    def _pictures_clicked(self, *_):
        """Under the places, and on the two sides of the line of So sánh ảnh trước/sau."""
        row = self.table.currentRow()
        if self._chosen() is None or not self.pictures:
            return
        self._remove_pictures()
        layers = []
        for picture in self.pictures:
            layer = QgsRasterLayer(picture["picture"], f"Ảnh {picture['time']}", "gdal")
            if layer.isValid():
                layer.setCustomProperty(PICTURE, "1")
                QgsProject.instance().addMapLayer(layer, False)
                self._group(make=True).addLayer(layer).setExpanded(False)
                layers.append(layer)
        if len(layers) < 2:
            self._say("Không mở được ảnh. Hãy thử lại.", wrong=True)
            return
        self._place_clicked(self.table.item(row, 0))
        view = getattr(self.parentWidget(), "compare_view", None)
        if view is not None:
            view.start(*layers)
            free = self.x() - self.map_canvas.mapToGlobal(QPoint(0, 0)).x()
            if self.map_canvas.width() // 4 < free < self.map_canvas.width():
                view.move_line(free // 2)  # in the part of the map beside this dialog

    # ----------------------------------------------------------------- report
    def report_section(self, layer: str, groups: list[str]) -> dict:
        r, places = self.found, self.shown()
        lon, lat = r["centre"]
        first, last = r["years"]
        box = circle(lon, lat, r["radius"] * 1000).boundingBox()
        paragraphs = [f"Khu vực: bán kính {number(r['radius'])} km quanh điểm {lat_text(lat)}, {lon_text(lon)} (WGS-84). So mặt đất năm {first} "
                      f"với năm {last}.",
                      "Số nơi thay đổi được nêu: " + ", ".join(
                          f"{LOOKS[g][0].lower()} {sum(p['group'] == g for p in places)} nơi, "
                          f"{number(sum(p['hectares'] for p in places if p['group'] == g), 0)} ha" for g in groups) + "."
                      + (f" Bảng nêu {IN_REPORT} nơi lớn nhất." if len(places) > IN_REPORT else ""), NOTE.format(r["cell"])]
        if self.name_edit.text().strip():
            paragraphs[1] += f" Đã lọc theo “{self.name_edit.text().strip()}”."
        area, title = self._layer("vung"), f"Sơ đồ thay đổi từ năm {first} đến {last}"
        return {"key": self.SCRIPT, "name": f"{GROUP}: {len(places)} nơi", "heading": f"Thay đổi từ năm {first} đến {last}", "source": SOURCE,
                "paragraphs": paragraphs,
                "figures": [{"caption": title, "title": title,
                             "legend": [*([LOOKS[g][1], LOOKS[g][2], LOOKS[g][0]] for g in groups), [ORANGE, "line", "Khu vực tìm"]],
                             "layers": [layer, *([area.id()] if area is not None else [])],
                             "extent": [box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()],
                             "background": r["background"]}],
                "tables": [{"caption": "Các nơi thay đổi", "headers": ["Tên", "Loại thay đổi", "Trước → sau", "Tọa độ (WGS-84)", "Diện tích"],
                            "rows": [[p["name"], *self.row_of(p)[2:4], f"{lat_text(p['lat'])}, {lon_text(p['lon'])}", area_text(p)]
                                     for p in places[:IN_REPORT]],
                            "widths": [11, 20, 31, 26, 12], "aligns": "lllcc"}]}
