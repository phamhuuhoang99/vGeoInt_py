"""Tọa độ: click on the map and read the position in VN-2000, UTM, MGRS and WGS 84; or type a position in any of them
and the map goes there. Not in the C++ app. The conversions are in vgeoint.app.coordinates.
"""

from qgis.core import QgsCoordinateTransform, QgsCsException, QgsPointXY, QgsProject, QgsRectangle
from qgis.gui import QgsMapToolEmitPoint, QgsVertexMarker
from qgis.PyQt.QtCore import QPoint, Qt, QThread
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from vgeoint.app import coordinates as cd
from vgeoint.app.dialogs.terrain import PICK_STYLE
from vgeoint.app.modern.start_screen import StartScreen
from vgeoint.common import theme
from vgeoint.common.utils import get_icon, settings

TITLE = "Tọa độ VN-2000, UTM, MGRS"
SETTINGS_GROUP = "Coordinates"
RED = "#d03b3b"
CLOSE_SCALE = 25000  # what is typed is looked at no farther than this
START_HINT = "Bấm vào một điểm trên bản đồ để xem tọa độ, hoặc gõ tọa độ vào ô trên rồi nhấn Enter."
EMPTY_HINT = ("Bản đồ đang trống. Hãy mở ảnh có tọa độ, hoặc bật Ảnh nền trực tuyến trong mục Ảnh vệ tinh, để biết mình đang "
              "bấm vào đâu. Gõ tọa độ thì vẫn dùng được.")
PICK_TEXT, PICKING_TEXT = "⌖  Bấm điểm trên bản đồ", "⌖  Đang bật: hãy bấm vào bản đồ"


class CoordinatesDialog(QDialog):
    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent)
        self.map_canvas = map_canvas
        self.position: tuple[float, float] | None = None  # (lon, lat) in WGS 84
        self._placed = False
        self._previous_tool = None
        self._marker = None
        self._tool = None
        self.setWindowTitle(TITLE)
        self.setWindowIcon(get_icon("mActionCapturePoint.svg"))
        self._build_ui()
        if map_canvas is not None:
            self._tool = QgsMapToolEmitPoint(map_canvas)
            self._tool.setCursor(Qt.CursorShape.CrossCursor)
            self._tool.canvasClicked.connect(self._map_clicked)
            map_canvas.mapToolSet.connect(self._tool_changed)
        else:
            self.pick_btn.setEnabled(False)
        self._text_changed()
        self._fill()

    def showEvent(self, event):
        super().showEvent(event)
        if self._placed:
            return
        self._placed = True
        longest = self.fontMetrics().horizontalAdvance("VN-2000, múi 3°, kinh tuyến trục 107°00'")
        self.grid.setColumnMinimumWidth(0, longest + 12)  # it does not grow with the first point
        self.adjustSize()
        if self.map_canvas is not None and self.map_canvas.isVisible():  # beside the map, which is clicked meanwhile
            corner = self.map_canvas.mapToGlobal(QPoint(self.map_canvas.width(), 0))
            self.move(corner.x() - self.width() - 24, corner.y() + 48)
        self.start_picking()
        self.input_edit.setFocus()

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        self.input_edit = QLineEdit(self)
        self.input_edit.setPlaceholderText("Gõ hoặc dán tọa độ, ví dụ 48Q WJ 88135 25789")
        self.input_edit.setClearButtonEnabled(True)
        self.input_edit.setToolTip("Độ thập phân: 21.0285, 105.8542\nĐộ phút giây: 21°01'42\"B 105°51'15\"Đ, hoặc 21 1 42 105 51 15\n"
                                   "Mét (X trước hay Y trước đều được): 2325789 588135\nMGRS: 48Q WJ 88135 25789")
        self.input_edit.textChanged.connect(self._text_changed)
        self.input_edit.returnPressed.connect(self.go)
        self.go_btn = QPushButton("Đi tới", self)
        self.go_btn.clicked.connect(self.go)
        # Degrees and metres do not say in which system they are
        self.system_label = QLabel("Tọa độ này thuộc hệ:", self)
        self.degree_combo = QComboBox(self)
        self.degree_combo.addItem("WGS 84 (GPS, Google Maps)", "wgs")
        self.degree_combo.addItem("VN-2000", "vn")
        self.plane_combo = QComboBox(self)
        for zone in (48, 49, 50):
            self.plane_combo.addItem(f"VN-2000, UTM múi {zone} (6°)", f"vn_utm:{zone}")
        for zone in (48, 49, 50):
            self.plane_combo.addItem(f"WGS 84, UTM múi {zone}N", f"utm:{zone}")
        for meridian in cd.MERIDIANS:
            self.plane_combo.addItem(f"VN-2000, múi 3°, kinh tuyến trục {cd.meridian_text(meridian)}", f"tm3:{meridian}")
        stored = self.plane_combo.findData(settings().value(f"{SETTINGS_GROUP}/Plane", ""))
        self.plane_combo.setCurrentIndex(max(stored, 0))

        self.pick_btn = QPushButton(PICK_TEXT, self)
        self.pick_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.bind(self.pick_btn, PICK_STYLE.format("#2563EB", "#1D4ED8", "#d9d9d9", "#7a7a7a"),
                   PICK_STYLE.format("${accent}", "${accent_hover}", "${surface_alt}", "${text_disabled}"))
        self.pick_btn.clicked.connect(self.start_picking)

        self.message = QLabel(self)
        self.message.setWordWrap(True)

        self.meridian_combo = QComboBox(self)
        self.meridian_combo.setToolTip("Kinh tuyến trục của tỉnh. Để tự động thì lấy kinh tuyến gần điểm nhất, có thể khác "
                                       "kinh tuyến mà tỉnh đang dùng.")
        self.meridian_combo.addItem("Tự động", None)
        for meridian in cd.MERIDIANS:
            self.meridian_combo.addItem(cd.meridian_text(meridian), meridian)
        stored = settings().value(f"{SETTINGS_GROUP}/Meridian", "")
        self.meridian_combo.setCurrentIndex(max(self.meridian_combo.findText(str(stored)), 0))
        self.meridian_combo.currentIndexChanged.connect(self._fill)

        grid = self.grid = QGridLayout()
        grid.setVerticalSpacing(5)
        self.rows = {}
        for r, key in enumerate(("vn_utm", "vn_tm3", "vn_dms", "mgrs", "utm", "dms", "degrees")):
            name, value = QLabel(self), QLineEdit(self)
            value.setReadOnly(True)
            value.setMinimumWidth(250)
            copy = QPushButton("Chép", self)
            copy.setToolTip("Chép dòng này để dán sang chỗ khác")
            copy.clicked.connect(lambda *_, k=key: self._copy(k))
            grid.addWidget(name, r, 0)
            grid.addWidget(value, r, 1)
            grid.addWidget(copy, r, 2)
            self.rows[key] = (name, value, copy)
        grid.setColumnStretch(1, 1)

        self.copy_all_btn = QPushButton("Chép tất cả", self)
        self.copy_all_btn.clicked.connect(self._copy_all)
        close_btn = QPushButton("Đóng", self)
        close_btn.clicked.connect(self.close)

        main = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(self.input_edit, 1)
        row.addWidget(self.go_btn)
        main.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(self.system_label)
        row.addWidget(self.degree_combo, 1)
        row.addWidget(self.plane_combo, 1)
        main.addLayout(row)
        main.addWidget(self.pick_btn)
        main.addWidget(self.message)
        main.addLayout(grid)
        row = QHBoxLayout()
        row.addWidget(QLabel("Kinh tuyến trục múi 3°:", self))
        row.addWidget(self.meridian_combo)
        row.addStretch(1)
        row.addWidget(self.copy_all_btn)
        row.addWidget(close_btn)
        main.addLayout(row)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)

    def _say(self, text: str, wrong: bool = False):
        self.message.setText(text)
        self.message.setStyleSheet(f"color: {RED}; font-weight: 600;" if wrong else "")

    # ------------------------------------------------------------------ typed
    def _text_changed(self, *_):
        """The system is asked only when the text leaves it open."""
        try:
            read = cd.read(self.input_edit.text())
        except cd.CoordinateError:
            read = ("",)
        self.degree_combo.setVisible(read[0] == "geo")
        self.plane_combo.setVisible(read[0] == "plane")
        self.system_label.setVisible(read[0] in ("geo", "plane"))
        self.go_btn.setEnabled(bool(self.input_edit.text().strip()))
        if read[0] == "plane" and read[3]:  # the zone was typed: 48588135
            i = self.plane_combo.findData(f"{self._plane_system()[0]}:{read[3]}")
            self.plane_combo.setCurrentIndex(i if i >= 0 else self.plane_combo.currentIndex())

    def _plane_system(self) -> tuple[str, float]:
        """("vn_utm" / "utm" / "tm3", zone or meridian); a zone that was typed is one of 6 degrees."""
        kind, number = self.plane_combo.currentData().split(":")
        return kind, float(number)

    def go(self, *_):
        try:
            kind, *values = cd.read(self.input_edit.text())
            if kind == "plane":
                east, north, zone = values
                system, number = self._plane_system()
                if zone and system == "tm3":
                    raise cd.CoordinateError(f"Tọa độ có số múi {zone} ở đầu là của múi 6°. Hãy chọn một hệ UTM.")
                position = cd.from_plane(east, north, system, zone or number)
            elif kind == "geo" and self.degree_combo.currentData() == "vn":
                position = cd.convert(*values, cd.geographic(True), cd.geographic())
            else:
                position = tuple(values)
            cd.describe(*position)
        except cd.CoordinateError as e:
            self._say(str(e), wrong=True)
            return
        if self._show_on_map(position, move=True):
            self.set_position(position)
        if kind == "plane" and not cd.in_vietnam(*position):
            self._say("Điểm này nằm ngoài Việt Nam. Hãy kiểm tra lại hệ tọa độ đã chọn.", wrong=True)

    # ---------------------------------------------------------------- the map
    def start_picking(self, *_):
        """Pressing the button never turns it off: it is on from the start, and is pressed to begin."""
        if self._tool is None:
            return
        self._hide_start_screen()
        view = self.map_canvas.mapSettings()
        if view.destinationCrs().isValid() and not view.hasValidSettings():
            # An empty map has no extent, and a click on it no position: Viet Nam is shown
            self.map_canvas.setExtent(self._transform(to_map=True).transformBoundingBox(QgsRectangle(*cd.VIETNAM)))
            self.map_canvas.refresh()
        if self.map_canvas.mapTool() is not self._tool:
            self._previous_tool = self.map_canvas.mapTool()
            self.map_canvas.setMapTool(self._tool)

    def _stop_picking(self):
        if self.map_canvas.mapTool() is self._tool:
            if self._previous_tool is not None:
                self.map_canvas.setMapTool(self._previous_tool)
            else:
                self.map_canvas.unsetMapTool(self._tool)

    def _tool_changed(self, tool, *_):
        self.pick_btn.setText(PICKING_TEXT if tool is self._tool else PICK_TEXT)

    def _hide_start_screen(self):
        for screen in self.map_canvas.window().findChildren(StartScreen):
            screen.hide()  # shown over an empty map; it comes back by itself

    def _transform(self, to_map: bool) -> QgsCoordinateTransform:
        crs = self.map_canvas.mapSettings().destinationCrs()
        ends = (cd.geographic(), crs) if to_map else (crs, cd.geographic())
        return QgsCoordinateTransform(*ends, QgsProject.instance())

    def _map_clicked(self, point: QgsPointXY, *_):
        if not self.map_canvas.mapSettings().destinationCrs().isValid():
            self._say("Bản đồ không có hệ tọa độ nên không đọc được vị trí. Hãy mở ảnh có tọa độ.", wrong=True)
            return
        try:
            p = self._transform(to_map=False).transform(point)
            position = (p.x(), p.y())
            cd.describe(*position)
        except (QgsCsException, cd.CoordinateError):
            self._say("Điểm này không có tọa độ địa lý.", wrong=True)
            return
        self._mark(point)
        self.set_position(position)

    def _show_on_map(self, position, move: bool) -> bool:
        if self.map_canvas is None:
            return True
        if not self.map_canvas.mapSettings().destinationCrs().isValid():
            self._say("Bản đồ không có hệ tọa độ nên không đi tới được. Hãy mở ảnh có tọa độ.", wrong=True)
            return False
        try:
            point = self._transform(to_map=True).transform(QgsPointXY(*position))
        except QgsCsException:
            self._say("Hệ tọa độ của bản đồ không dùng được cho điểm này.", wrong=True)
            return False
        self._hide_start_screen()
        self._mark(point)
        if move:
            if not self.map_canvas.mapSettings().hasValidSettings() or self.map_canvas.scale() > CLOSE_SCALE:  # too far, or an empty map, which has no extent
                half = 0.01 if self.map_canvas.mapSettings().destinationCrs().isGeographic() else 1000
                self.map_canvas.setExtent(QgsRectangle(point.x() - half, point.y() - half, point.x() + half, point.y() + half))
                self.map_canvas.zoomScale(CLOSE_SCALE)
            shift = self._covered() / 2 * self.map_canvas.mapUnitsPerPixel()
            self.map_canvas.setCenter(QgsPointXY(point.x() + shift, point.y()))
            self.map_canvas.refresh()
        return True

    def _covered(self) -> int:
        """Pixels at the right of the map that this dialog hides; 0 when it is elsewhere or leaves too little."""
        left = self.x() - self.map_canvas.mapToGlobal(QPoint(0, 0)).x()
        width = self.map_canvas.width()
        return width - left if self.isVisible() and width // 4 < left < width else 0

    def _mark(self, point: QgsPointXY):
        if self._marker is None:
            self._marker = QgsVertexMarker(self.map_canvas)
            self._marker.setIconType(QgsVertexMarker.IconType.ICON_CROSS)
            self._marker.setColor(QColor("#e34948"))
            self._marker.setIconSize(22)
            self._marker.setPenWidth(3)
        self._marker.setCenter(point)

    # ----------------------------------------------------------------- result
    def set_position(self, position: tuple[float, float]):
        self.position = position
        self._fill()

    def _fill(self, *_):
        lon, lat = self.position or (105.8542, 21.0285)  # the names of the systems are there from the start
        found = cd.describe(lon, lat, self.meridian_combo.currentData())
        for key, (name, value, copy) in self.rows.items():
            text = found[key][1] if self.position else ""
            name.setText(found[key][0] if self.position else found[key][0].split(" múi ")[0].split(", kinh")[0])
            value.setText(text)
            value.setCursorPosition(0)
            copy.setEnabled(bool(text))
        self.copy_all_btn.setEnabled(self.position is not None)
        if self.position is None:
            self._say(START_HINT if self.map_canvas is None or self.map_canvas.layers() else EMPTY_HINT)
        elif not cd.in_vietnam(lon, lat):
            self._say("Điểm nằm ngoài Việt Nam nên không có tọa độ VN-2000.")
        elif not found["vn_tm3"][1]:
            self._say("Điểm ở quá xa kinh tuyến trục nên không có tọa độ múi 3°.")
        else:
            self._say("VN-2000 đổi theo 7 tham số quốc gia, sai số khoảng 1 m.")

    def _to_clipboard(self, text: str, said: str):
        clipboard = QApplication.clipboard()
        for _ in range(5):  # another program may be holding it for a moment
            clipboard.setText(text)
            if clipboard.text().replace("\r\n", "\n") == text:
                self._say(said)
                return
            QThread.msleep(50)
        self._say("Chưa chép được, một phần mềm khác đang giữ bộ nhớ tạm. Hãy bấm lại.", wrong=True)

    def _copy(self, key: str):
        text = self.rows[key][1].text()
        self._to_clipboard(text, f"Đã chép: {text}")

    def _copy_all(self, *_):
        lines = [f"{name.text()}: {value.text()}" for name, value, _ in self.rows.values() if value.text()]
        self._to_clipboard("\n".join(lines), "Đã chép tất cả các hệ tọa độ.")

    def done(self, result):
        settings().setValue(f"{SETTINGS_GROUP}/Plane", self.plane_combo.currentData())
        settings().setValue(f"{SETTINGS_GROUP}/Meridian", self.meridian_combo.currentText())
        if self._tool is not None:
            self._stop_picking()
            self.map_canvas.mapToolSet.disconnect(self._tool_changed)
            self._tool.deleteLater()
            self._tool = None
        if self._marker is not None:
            self.map_canvas.scene().removeItem(self._marker)
            self._marker = None
        super().done(result)
