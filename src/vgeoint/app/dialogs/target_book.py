"""Sổ theo dõi mục tiêu: a click on a target on the map puts it into the book, with a picture. Not in the C++ app.

When a new image comes, "Thêm ảnh mới" cuts out its picture of every target that is on it, and a person says for each if
the target is still there. The book itself: vgeoint.app.target_book.
"""

from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsRendererCategory,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QDir, QSize, Qt
from qgis.PyQt.QtGui import QIcon, QPixmap
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from vgeoint.app import coordinates as cd
from vgeoint.app import intel_report as rep
from vgeoint.app import report_sections
from vgeoint.app import target_book as tb
from vgeoint.app.dialogs._map_run import MapRunDialog
from vgeoint.app.dialogs.terrain import number
from vgeoint.common.utils import get_icon, settings

TITLE = GROUP = "Sổ mục tiêu"
SETTINGS_KEY = "TargetBook/Folder"
LAYER_PROPERTY = "vgeoint/targets"
HEADERS = ["Mục tiêu", "Loại", "Thấy gần nhất", "Hiện trạng", "Số ảnh"]
BLUE, AMBER, GREY = "#2a78d6", "#f59f00", "#8a8f98"
SIGNS = [("cho_xem", AMBER, "diamond", "Có ảnh chưa xem"), ("theo_doi", BLUE, "circle", "Đang theo dõi"),
         ("khong_con", GREY, "cross2", "Không còn thấy")]
SAME = 100  # metres: a click this near a target may mean it
REACH = 12  # pixels of the screen
ANSWERS = [(tb.THERE, "Còn"), (tb.CHANGED, "Có thay đổi"), (tb.GONE, "Không còn"), (tb.UNSURE, "Không rõ")]
SHOWN, SMALL = 250, 64  # pixels, of the pictures


def book_folder() -> str:
    return settings().value(SETTINGS_KEY, "") or QDir.home().filePath("Documents/SoMucTieu")


class TargetBookDialog(MapRunDialog):
    TITLE, SCRIPT, LAYER_PROPERTY = TITLE, "targets", LAYER_PROPERTY
    COMPACT, WIDE = (520, 340), (840, 670)

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent, map_canvas)
        self.setWindowIcon(get_icon("Library.svg"))
        self.resize(*self.COMPACT)
        self.selected: int | None = None  # id of the target
        self.pending: tuple | None = None  # (target id, type, size, lon, lat): the same target, or a new one?
        self._filling = False
        self._problem = ""
        try:
            self.book = tb.Book(book_folder())
        except tb.BookError as e:
            self.book, self._problem = None, str(e)
        self._build_ui()
        self._listen()
        self._refresh()
        self._say_next()

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        def button(text, tip, slot):
            b = QPushButton(text, self)
            b.setToolTip(tip)
            b.clicked.connect(lambda *_: slot())
            return b

        self.pick_btn.clicked.connect(self._pick_clicked)
        self.same_btn = button("", "Thêm lần quan sát này vào mục tiêu đã có", lambda: self.answer_pending(True))
        self.new_btn = button("Mục tiêu mới", "Đây là một mục tiêu khác ở gần đó", lambda: self.answer_pending(False))
        self.question = QWidget(self)
        row = QHBoxLayout(self.question)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.same_btn, 1)
        row.addWidget(self.new_btn, 1)

        self.table = QTableWidget(0, len(HEADERS), self)
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setToolTip("Bấm vào một dòng để đến mục tiêu trên bản đồ; giữ Ctrl để chọn nhiều mục tiêu cho báo cáo")
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.currentCellChanged.connect(self._row_changed)
        self.table.itemClicked.connect(self._row_clicked)

        self.images_btn = QPushButton("Thêm ảnh mới", self)
        self.images_btn.setToolTip("Khi vừa mở ảnh mới: cắt ảnh của mọi mục tiêu nằm trong ảnh đó và thêm vào hồ sơ")
        self.images_menu = QMenu(self.images_btn)
        self.images_menu.aboutToShow.connect(self._fill_images_menu)
        self.images_btn.setMenu(self.images_menu)
        self.details_btn.setText("Hồ sơ")
        self.report_menu = QMenu(self.report_btn)
        self.report_menu.aboutToShow.connect(self._fill_report_menu)
        self.report_btn.setMenu(self.report_menu)
        close_btn = QPushButton("Đóng", self)
        close_btn.clicked.connect(self.close)
        self._build_file()

        main = QVBoxLayout(self)
        main.addWidget(self.pick_btn)
        main.addWidget(self.message)
        main.addWidget(self.question)
        main.addWidget(self.table, 1)
        main.addWidget(self.details)
        row = QHBoxLayout()
        row.addWidget(self.details_btn)
        row.addWidget(self.images_btn)
        row.addStretch(1)
        row.addWidget(self.report_btn)
        row.addWidget(close_btn)
        main.addLayout(row)
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)

    def _build_file(self):
        """The file of one target: its data, the pictures, and what a person sees on each."""
        self.name_edit, self.note_edit = QLineEdit(self.details), QLineEdit(self.details)
        self.type_combo = QComboBox(self.details)
        self.type_combo.setEditable(True)
        self.type_combo.addItems(sorted({*rep.TYPE_NAMES.values(), "Công trình", "Trận địa", rep.DEFAULT_TYPE}))
        self.type_combo.lineEdit().editingFinished.connect(self._data_edited)
        self.type_combo.activated.connect(self._data_edited)
        self.note_edit.setPlaceholderText("Ghi chú về mục tiêu")
        for edit in (self.name_edit, self.note_edit):
            edit.editingFinished.connect(self._data_edited)
        self.place_label = QLabel(self.details)
        self.place_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.merge_btn = QPushButton("Gộp vào mục tiêu khác...", self.details)
        self.merge_btn.setToolTip("Khi hai dòng trong sổ thật ra là một mục tiêu, kể cả khi nó đã chuyển chỗ")
        self.merge_btn.clicked.connect(self._merge_clicked)
        self.remove_btn = QPushButton("Xóa khỏi sổ...", self.details)
        self.remove_btn.clicked.connect(self._remove_clicked)

        self.picture = QLabel(self.details)
        self.picture.setFixedSize(SHOWN, SHOWN)
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setWordWrap(True)
        self.strip = QListWidget(self.details)
        self.strip.setViewMode(QListWidget.ViewMode.IconMode)
        self.strip.setFlow(QListWidget.Flow.LeftToRight)
        self.strip.setWrapping(False)
        self.strip.setMovement(QListWidget.Movement.Static)
        self.strip.setIconSize(QSize(SMALL, SMALL))
        self.strip.setFixedHeight(SMALL + 62)
        self.strip.setToolTip("Các lần quan sát theo ngày; bấm để xem")
        self.strip.currentRowChanged.connect(self._sighting_changed)
        self.source_label = QLabel(self.details)
        self.source_label.setWordWrap(True)
        self.day_edit, self.sighting_note = QLineEdit(self.details), QLineEdit(self.details)
        self.day_edit.setPlaceholderText("ngày/tháng/năm")
        self.day_edit.setToolTip("Ngày chụp của ảnh. Phần mềm đọc từ tên ảnh; không đọc được thì cần nhập.")
        self.day_edit.editingFinished.connect(self._sighting_edited)
        self.sighting_note.setPlaceholderText("Ghi chú cho ảnh này")
        self.sighting_note.editingFinished.connect(self._sighting_edited)
        self.answer_btns = {}
        answers = QGridLayout()
        for n, (state, text) in enumerate(ANSWERS):
            b = QPushButton(text, self.details)
            b.setCheckable(True)
            b.setToolTip("Trên ảnh này, mục tiêu có còn không?")
            b.clicked.connect(lambda *_, chosen=state: self.answer(chosen))
            answers.addWidget(b, n // 2, n % 2)
            self.answer_btns[state] = b
        self.drop_btn = QPushButton("Bỏ ảnh này", self.details)
        self.drop_btn.clicked.connect(self._drop_clicked)

        form = QFormLayout()
        form.addRow("Tên:", self.name_edit)
        form.addRow("Loại:", self.type_combo)
        form.addRow("Ghi chú:", self.note_edit)
        form.addRow("Vị trí:", self.place_label)
        form.addRow("Ảnh đang xem:", self.source_label)
        form.addRow("Ngày ảnh:", self.day_edit)
        form.addRow("Còn thấy không:", answers)
        form.addRow("Ghi chú ảnh:", self.sighting_note)
        row = QHBoxLayout()
        row.addWidget(self.drop_btn)
        row.addStretch(1)
        row.addWidget(self.merge_btn)
        row.addWidget(self.remove_btn)
        top = QHBoxLayout()
        top.addWidget(self.picture, 0, Qt.AlignmentFlag.AlignTop)
        top.addLayout(form, 1)
        layout = QVBoxLayout(self.details)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(top)
        layout.addWidget(self.strip)
        layout.addLayout(row)

    def _show_details(self, shown: bool, *_):
        super()._show_details(shown)
        self.details_btn.setText("Đóng hồ sơ" if shown else "Hồ sơ")

    def _shown_layer(self):
        return None

    def _say_next(self):
        if self.book is None:
            self._say(self._problem, wrong=True)
        elif not self.book.targets:
            self._say("Sổ chưa có mục tiêu. Mở ảnh hoặc kết quả phát hiện, rồi bấm vào mục tiêu trên bản đồ: mục tiêu vào sổ cùng "
                      "ảnh cắt tại chỗ.")
        else:
            waiting = sum(t.open for t in self.book.targets)
            text = f"<b>{len(self.book.targets)} mục tiêu trong sổ.</b>"
            self._say(text + (f" Có {waiting} ảnh chưa xem: mở Hồ sơ để xem từng ảnh." if waiting else
                              " Có ảnh mới thì mở ảnh rồi bấm Thêm ảnh mới."))

    def _update(self, *_):
        active = self.clicks is not None and self.clicks.active()
        target = self.target()
        self.pick_btn.setEnabled(self.clicks is not None and self.book is not None)
        self.pick_btn.setText("⌖  Hãy bấm vào mục tiêu trên bản đồ" if active else "⌖  Đưa mục tiêu vào sổ")
        self.question.setVisible(self.pending is not None)
        any_ = self.book is not None and bool(self.book.targets)
        self.images_btn.setEnabled(any_)
        self.report_btn.setEnabled(any_)
        self.details_btn.setEnabled(target is not None or self.details_btn.isChecked())
        self.details.setEnabled(target is not None)
        self.merge_btn.setEnabled(any_ and len(self.book.targets) > 1)

    # ------------------------------------------------------------------- book
    def target(self) -> tb.Target | None:
        return self.book.get(self.selected) if self.book is not None else None

    def sighting(self) -> tb.Sighting | None:
        target, row = self.target(), self.strip.currentRow()
        return target.sightings[row] if target is not None and 0 <= row < len(target.sightings) else None

    def _do(self, change) -> bool:
        """Changes the book; what cannot be written is said, and the book shown as it is."""
        try:
            change()
        except tb.BookError as e:
            self.pending = None
            self._refresh()
            self._say(str(e), wrong=True)
            return False
        return True

    def reload(self):
        """After Nạp danh sách của đơn vị wrote into the book."""
        if self.book is not None and self._do(self.book.load):
            self._refresh()
            self._say_next()

    def _refresh(self, sighting: int | None = None):
        """Table, map and file from the book. `sighting`: the one to show, else the first not looked at."""
        targets = self.book.targets if self.book is not None else []
        self._filling = True
        self.table.setRowCount(len(targets))
        for r, t in enumerate(targets):
            state = f"{t.open} ảnh chưa xem" if t.open else t.state
            row = [t.name, t.type, tb.day_text(t.last) if t.last else "–", state, str(sum(bool(s.picture) for s in t.sightings))]
            for c, text in enumerate(row):
                item = QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, t.id)
                item.setToolTip(t.note)
                self.table.setItem(r, c, item)
        if self.target() is None:
            self.selected = targets[-1].id if targets else None
        self._filling = False
        self._select_row()
        self._show_layer()
        self._fill_file(sighting)
        self._update()

    def _select_row(self):
        self._filling = True
        for r in range(self.table.rowCount()):
            if self.table.item(r, 0).data(Qt.ItemDataRole.UserRole) == self.selected:
                self.table.setCurrentCell(r, 0)
        self._filling = False

    def _row_changed(self, row: int, *_):
        if self._filling or row < 0 or self.table.item(row, 0) is None:
            return
        self.selected = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        self._fill_file()
        self._update()

    def _row_clicked(self, *_):
        target = self.target()
        if target is not None:
            self.go_to(*target.place, target.window)

    def go_to(self, lon: float, lat: float, window: float):
        if self.map_canvas is None:
            return
        box = QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:3857"), cd.geographic(), QgsProject.instance()
                                     ).transformBoundingBox(tb.window_box(lon, lat, window))
        self._zoom(box, 0.3)

    # ------------------------------------------------------------------- file
    def _fill_file(self, sighting: int | None = None):
        target = self.target()
        self._filling = True
        self.name_edit.setText(target.name if target else "")
        self.type_combo.setEditText(target.type if target else "")
        self.note_edit.setText(target.note if target else "")
        self.place_label.setText(tb.position(target) if target else "")
        self.strip.clear()
        sightings = target.sightings if target else []
        for s in sightings:
            path = self.book.picture(s)
            icon = QPixmap(path) if path else QPixmap()
            if icon.isNull():
                icon = QPixmap(SMALL, SMALL)
                icon.fill(Qt.GlobalColor.lightGray)
            item = QListWidgetItem(QIcon(icon), f"{tb.day_text(s.date)}\n{s.state}")
            item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
            self.strip.addItem(item)
        if sighting is None and sightings:
            sighting = next((i for i, s in enumerate(sightings) if s.state == tb.OPEN), len(sightings) - 1)
        self.strip.setCurrentRow(min(sighting, len(sightings) - 1) if sightings else -1)
        self._filling = False
        self._sighting_changed()

    def _sighting_changed(self, *_):
        if self._filling:
            return
        s = self.sighting()
        self._filling = True
        path = self.book.picture(s) if s else ""
        if path:
            self.picture.setPixmap(QPixmap(path).scaled(SHOWN, SHOWN, Qt.AspectRatioMode.KeepAspectRatio,
                                                        Qt.TransformationMode.SmoothTransformation))
        elif s is not None:
            self.picture.setText("Mất file ảnh trong thư mục sổ" if s.picture else
                                 "Không có ảnh: lúc đưa vào sổ chưa mở ảnh nào ở chỗ này (ảnh nền trực tuyến không được lưu)")
        else:
            self.picture.clear()
        self.source_label.setText(s.source or "–" if s else "")
        self.day_edit.setText(tb.day_text(s.date) if s and s.date else "")
        self.sighting_note.setText(s.note if s else "")
        for state, b in self.answer_btns.items():
            b.setChecked(s is not None and s.state == state)
            b.setText(f"{'✓  ' if b.isChecked() else ''}{dict(ANSWERS)[state]}")
        self.drop_btn.setEnabled(self.target() is not None and len(self.target().sightings) > 1)
        self._filling = False

    def _data_edited(self, *_):
        target = self.target()
        if self._filling or target is None:
            return
        new = (self.name_edit.text().strip() or target.name, self.type_combo.currentText().strip() or target.type,
               self.note_edit.text().strip())
        if new == (target.name, target.type, target.note):
            return
        target.name, target.type, target.note = new
        if self._do(self.book.save):
            self._refresh(self.strip.currentRow())

    def _sighting_edited(self, *_):
        target, s = self.target(), self.sighting()
        if self._filling or s is None:
            return
        day, note = tb.read_day(self.day_edit.text()), self.sighting_note.text().strip()
        if day is None:
            self._say("Ngày ảnh phải có dạng ngày/tháng/năm và không sau hôm nay.", wrong=True)
            self._sighting_changed()
            return
        if (day, note) == (s.date, s.note):
            return
        s.date, s.note = day, note
        target.sort()
        if self._do(self.book.save):
            self._refresh(next(i for i, other in enumerate(target.sightings) if other is s))

    def answer(self, state: str):
        """What a person sees on the picture; then on to the next one that nobody has looked at."""
        target, s = self.target(), self.sighting()
        if s is None:
            return
        was_open = s.state == tb.OPEN
        s.state = state
        row = self.strip.currentRow()
        if not self._do(self.book.save):
            return
        waiting = [t for t in self.book.targets if t.open]
        if was_open and waiting:
            self.selected = target.id if target.open else waiting[0].id
            row = None
        self._refresh(row)
        self._say_next()

    def _merge_clicked(self, *_):
        target = self.target()
        others = [t for t in self.book.targets if t is not target]
        names = [f"{t.name} – {t.type}, cách {number(tb.distance(t.place, target.place))} m" for t in others]
        text, ok = QInputDialog.getItem(self, TITLE, f"{target.name} thật ra là:", names, 0, False)
        if ok and text in names:
            self.merge(others[names.index(text)].id)

    def merge(self, into: int):
        target, other = self.target(), self.book.get(into)
        if self._do(lambda: self.book.merge(target, other)):
            self.selected = into
            self._refresh()
            self._say(f"Đã gộp {target.name} vào <b>{other.name}</b>.")

    def _remove_clicked(self, *_):
        target = self.target()
        count = sum(bool(s.picture) for s in target.sightings)
        if QMessageBox.question(self, TITLE, f"Xóa {target.name} khỏi sổ cùng {count} ảnh đã cắt? Không lấy lại được.") \
                == QMessageBox.StandardButton.Yes and self._do(lambda: self.book.remove(target)):
            self._refresh()
            self._say_next()

    def _drop_clicked(self, *_):
        target, s = self.target(), self.sighting()
        if s is not None and QMessageBox.question(self, TITLE, f"Bỏ ảnh ngày {tb.day_text(s.date)} của {target.name}? Không lấy lại "
                                                  "được.") == QMessageBox.StandardButton.Yes \
                and self._do(lambda: self.book.remove_sighting(target, s)):
            self._refresh()

    # -------------------------------------------------------------------- map
    def _pick_clicked(self, *_):
        self.clicks.start()
        self._update()

    def _object_at(self, point: QgsPointXY) -> tuple[str, float, QgsPointXY] | None:
        """(type, size in metres, place in WGS 84) of the detected object that was clicked."""
        reach = REACH * self.map_canvas.mapUnitsPerPixel()
        found = []
        for layer in self.map_canvas.layers():
            if not rep.can_report(layer) or not rep.is_detection_layer(layer) or report_sections.of_a_tool(layer) \
                    or not layer.crs().isValid():
                continue
            here = QgsGeometry.fromPointXY(point)
            box = QgsGeometry.fromRect(QgsRectangle(point.x() - reach, point.y() - reach, point.x() + reach, point.y() + reach))
            move = QgsCoordinateTransform(self.map_canvas.mapSettings().destinationCrs(), layer.crs(), QgsProject.instance())
            try:
                here.transform(move)
                box.transform(move)
            except QgsCsException:
                continue
            if next(iter(layer.getFeatures(box.boundingBox())), None) is None:
                continue  # nothing here: the layer need not be read
            measure = tb.Measure(layer)
            for t in rep.read_targets(layer):
                if t.geometry.intersects(box):
                    away = measure.between(here.asPoint(), t.geometry.nearestPoint(here).asPoint())
                    found.append((away, t, layer, measure))
        if not found:
            return None
        _, t, layer, measure = min(found, key=lambda f: f[0])
        middle, box = t.geometry.centroid().asPoint(), t.geometry.boundingBox()
        size = measure.between(QgsPointXY(box.xMinimum(), box.yMinimum()), QgsPointXY(box.xMaximum(), box.yMaximum()))
        place = QgsCoordinateTransform(layer.crs(), cd.geographic(), QgsProject.instance()).transform(middle)
        return t.type, size, place

    def _without_position(self, point: QgsPointXY) -> bool:
        """An image drawn in rows and columns is there: its place on the map means nothing."""
        for layer in self.map_canvas.layers():
            if layer.customProperty(rep.PIXEL_PROPERTY) or not layer.crs().isValid():
                box = layer.extent()
                box.grow(max(box.width(), box.height()))
                if box.contains(point):
                    return True
        return False

    def _map_clicked(self, lon: float, lat: float, point: QgsPointXY, *_):
        if self.book is None:
            return
        self.pending = None
        reach = REACH * self.map_canvas.mapUnitsPerPixel()
        if self.map_canvas.mapSettings().destinationCrs().isGeographic():
            reach *= 111320
        on_sign = self.book.near(lon, lat, reach)
        found = self._object_at(point)
        if on_sign is not None and (found is None or tb.distance((found[2].x(), found[2].y()), on_sign[0].place) < 1):
            # Its sign: only to look at it, unless another image is there now
            self.selected = on_sign[0].id
            image = self._image_at(lon, lat)
            if image is None or tb.has_image(on_sign[0], image):
                self._refresh()
                self._say(f"<b>{on_sign[0].name}</b> đã có trong sổ" + (", đủ ảnh đang mở." if image is not None else "."))
                return
        if self._without_position(point):
            self._say("Ảnh này không có tọa độ nên không đưa vào sổ được. Hãy dùng ảnh có tọa độ.", wrong=True)
            self._update()
            return
        kind, size, place = found or (rep.DEFAULT_TYPE, 0, QgsPointXY(lon, lat))
        near = self.book.near(place.x(), place.y(), max(SAME, size, reach))
        if near is None:
            self._add(None, kind, size, place.x(), place.y())
            return
        self.pending = (near[0].id, kind, size, place.x(), place.y())
        self.selected = near[0].id
        self._select_row()
        self._fill_file()
        self.same_btn.setText(f"Thêm vào {near[0].name}")
        self._say(f"Cách <b>{near[0].name}</b> ({near[0].type}) {number(near[1])} m. Có phải cùng một mục tiêu không?")
        self._update()

    def answer_pending(self, same: bool):
        if self.pending is None:
            return
        (target_id, *rest), self.pending = self.pending, None
        self._add(self.book.get(target_id) if same else None, *rest)

    def _image_at(self, lon: float, lat: float):
        shown = {layer.id() for layer in self.map_canvas.layers()}
        return next((i for i in tb.images_on_map() if i.id() in shown and tb.covers(i, lon, lat)), None)

    def _add(self, target: tb.Target | None, kind: str, size: float, lon: float, lat: float):
        image = self._image_at(lon, lat)
        window = target.window if target is not None else tb.fitting_window(image, lon, lat, size)
        made = []

        def change():
            s = tb.sighting_of(self.book, image, lon, lat, window, tb.THERE) if image is not None else None
            s = s or tb.Sighting("", tb.THERE, lon, lat)
            made.append(s)
            if target is None:
                made.append(self.book.add(kind, window, s))
            else:
                self.book.add_sighting(target, s)
                self.book.save()
                made.append(target)

        if not self._do(change):
            return
        s, entry = made
        self.selected = entry.id
        self._refresh(next(i for i, other in enumerate(entry.sightings) if other is s))
        text = f"Đã {'thêm vào' if target is not None else 'đưa vào sổ:'} <b>{entry.name}</b> ({entry.type})"
        if not s.picture:
            text += ". Chưa có ảnh vì chỗ này không có ảnh của bạn (ảnh nền trực tuyến không được lưu). Hãy nhập ngày trong Hồ sơ."
        elif not s.date:
            text += ", đã cắt ảnh. Tên ảnh không ghi ngày chụp: hãy nhập ngày trong Hồ sơ."
        else:
            text += f", ảnh ngày {tb.day_text(s.date)}. Đổi tên, loại trong Hồ sơ."
        self._say(text)

    # ----------------------------------------------------------------- images
    def _fill_images_menu(self, *_):
        self.images_menu.clear()
        images = tb.images_on_map()
        for image in images:
            count = len(tb.to_look_at(self.book, image))
            day = tb.image_day(image)
            act = self.images_menu.addAction(f"{image.name()}{f' ({tb.day_text(day)})' if day else ''}: {count} mục tiêu")
            act.setEnabled(count > 0)
            act.triggered.connect(lambda *_, i=image.id(): self.add_images(i))
        if not images:
            self.images_menu.addAction("Chưa mở ảnh nào có tọa độ trên bản đồ").setEnabled(False)

    def add_images(self, layer_id: str):
        image = QgsProject.instance().mapLayer(layer_id)
        if image is None:
            return
        added, empty = [], []

        def change():
            for t in tb.to_look_at(self.book, image):
                s = tb.sighting_of(self.book, image, *t.place, t.window, tb.OPEN)
                if s is None:
                    empty.append(t)
                else:
                    self.book.add_sighting(t, s)
                    added.append(t)
            self.book.save()

        if not self._do(change):
            return
        if added:
            self.selected = added[0].id
        self._refresh()
        text = f"Đã thêm ảnh cho <b>{len(added)} mục tiêu</b>."
        if empty:
            text += f" {len(empty)} mục tiêu nằm ở phần ảnh trống."
        if added:
            text += " Xem từng ảnh rồi bấm Còn, Có thay đổi hoặc Không còn."
            if not tb.image_day(image):
                text += " Tên ảnh không ghi ngày chụp: cần nhập ngày."
            if not self.details_btn.isChecked():
                self.details_btn.setChecked(True)
        self._say(text)

    # ------------------------------------------------------------------ layer
    def _show_layer(self):
        project, root = QgsProject.instance(), QgsProject.instance().layerTreeRoot()
        self._remove_layers()
        group = next((g for g in root.findGroups(True) if g.customProperty(LAYER_PROPERTY)), None)
        targets = self.book.targets if self.book is not None else []
        if not targets:
            if group is not None:
                group.parent().removeChildNode(group)
            return
        if group is not None and not group.children() and root.children()[0] is not group:
            group.parent().removeChildNode(group)  # an image was opened since: the signs go over it again
            group = None
        if group is None:
            group = root.insertGroup(0, GROUP)
            group.setCustomProperty(LAYER_PROPERTY, "nhom")
        layer = QgsVectorLayer("Point?crs=EPSG:4326&field=ten:string&field=loai:string&field=hien_trang:string&field=nhom:string"
                               "&field=thay_gan_nhat:string&field=ghi_chu:string", "Mục tiêu đang theo dõi", "memory")
        kinds = ["cho_xem" if t.open else "khong_con" if t.state == tb.GONE else "theo_doi" for t in targets]
        self._features(layer, [([t.name, t.type, t.state, kind, tb.day_text(t.last) if t.last else "", t.note],
                                QgsGeometry.fromPointXY(QgsPointXY(*t.place))) for t, kind in zip(targets, kinds)])
        layer.setRenderer(QgsCategorizedSymbolRenderer("nhom", [
            QgsRendererCategory(kind, QgsMarkerSymbol.createSimple(
                {"name": sign, "color": "0,0,0,0", "outline_color": color, "outline_width": "0.8", "size": "5"}), text)
            for kind, color, sign, text in SIGNS if kind in kinds]))
        self._label(layer, "ten")
        layer.setCustomProperty(LAYER_PROPERTY, "muc_tieu")
        layer.setCustomProperty("skipMemoryLayersCheck", 1)
        project.addMapLayer(layer, False)
        group.insertLayer(0, layer)

    # ----------------------------------------------------------------- report
    def _report_clicked(self, *_):
        """The button opens its menu."""

    def chosen(self) -> list[tb.Target]:
        ids = {self.table.item(i.row(), 0).data(Qt.ItemDataRole.UserRole) for i in self.table.selectedItems()}
        return [t for t in self.book.targets if t.id in ids]

    def _fill_report_menu(self, *_):
        self.report_menu.clear()
        some, every = self.chosen(), self.book.targets
        if some:
            text = f"Hồ sơ {some[0].name}" if len(some) == 1 else f"{len(some)} mục tiêu đang chọn"
            self.report_menu.addAction(text).triggered.connect(lambda *_: self.open_report(some))
        if len(every) > len(some):
            self.report_menu.addAction(f"Cả sổ ({len(every)} mục tiêu)").triggered.connect(lambda *_: self.open_report(every))

    def open_report(self, targets: list[tb.Target]):
        from vgeoint.app.dialogs.intel_report import open_section_report

        parts = tb.sections(self.book, targets)
        self.report_dialog = open_section_report(self.parentWidget(), self.map_canvas, [s.key for s in parts], "targets", parts)

    def done(self, result: int):
        self._stop()
        if self.clicks is not None:
            self.clicks.close()
        super().done(result)
