"""Đánh giá độ chính xác: how many detected objects are right, wrong and missed. Not in the C++ app.

No labels are needed: the detected objects are shown one after another, and a person says "Đúng" or "Báo nhầm" and clicks
on the map where one was missed. The marks stay with the layer, so the work can be left and gone on with. With a layer of
labels the answer is there at once (vgeoint.app.accuracy).
"""

import json
from pathlib import Path

from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsCsException,
    QgsFillSymbol,
    QgsGeometry,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsRendererCategory,
    QgsSingleSymbolRenderer,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.gui import QgsRubberBand
from qgis.PyQt.QtCore import QDir, Qt, QTimer
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from vgeoint.app import accuracy as ac
from vgeoint.app import coordinates as cd
from vgeoint.app import intel_report as rep
from vgeoint.app import report_sections
from vgeoint.app.dialogs._feedback import notify_success
from vgeoint.app.dialogs._map_run import RED, MapRunDialog
from vgeoint.app.dialogs.terrain import number
from vgeoint.common.utils import get_icon, settings

TITLE = GROUP = "Đánh giá độ chính xác"
KEY = "accuracy"
SETTINGS_GROUP = "Accuracy"
LAYER_PROPERTY = "vgeoint/accuracy"  # "ket_qua" or "khung"
MARKS_PROPERTY = "vgeoint/accuracy_marks"  # on the layer of the detected objects
BY_HAND, FROM_FILE = "tay", "file"
GREEN, AMBER, GREY = "#0ca30c", "#f59f00", "#9aa0a6"
SIGNS = {ac.RIGHT: (GREEN, "circle", "Đúng"), ac.WRONG: (RED, "square", "Báo nhầm"),
         ac.MISSED: (AMBER, "triangle", "Bỏ sót"), ac.OPEN: (GREY, "circle", "Chưa soát")}
SCORE_HEADERS = ["Loại", "Máy báo", "Đúng", "Báo nhầm", "Bỏ sót", "Precision", "Recall", "F1"]
THRESHOLD_HEADERS = ["Ngưỡng tin cậy", "Đúng", "Báo nhầm", "Bỏ sót", "Precision", "Recall", "F1"]
MISTAKE_HEADERS = ["Kết quả", "Loại", "Vị trí", "Độ tin cậy", "Ghi chú"]
MEANING = ("Precision: trong số máy báo, bao nhiêu là đúng (thấp: báo nhầm nhiều). Recall: trong số có thật, máy tìm được bao nhiêu "
           "(thấp: bỏ sót nhiều). F1: điểm chung của hai số. Trong ngoặc là khoảng tin cậy 95 %: càng ít đối tượng thì khoảng càng rộng.")
NOTE = "Không dùng ảnh đã đưa vào huấn luyện mô hình: kết quả sẽ cao hơn thực tế."
FEW = 30  # with fewer real objects the numbers say little
REACH = 12  # pixels of the screen: a click this near an object means it


def percent(value: float | None) -> str:
    return "–" if value is None else f"{number(value * 100, 1)} %"


def with_interval(part: int, whole: int) -> str:
    if not whole:
        return "–"
    low, high = ac.interval(part, whole)
    return f"{percent(part / whole)} ({number(low * 100)}–{number(high * 100)})"


class AccuracyDialog(MapRunDialog):
    TITLE, SCRIPT, LAYER_PROPERTY = TITLE, KEY, LAYER_PROPERTY
    COMPACT, WIDE = (500, 310), (820, 650)

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent, map_canvas)
        self.found: list[ac.Item] = []
        self.marks: dict[int, bool] = {}  # by feature id
        self.missed: list[ac.Item] = []  # marked by hand
        self.items: list[ac.Item] = []  # what is counted
        self.current: int | None = None  # index in found, looked at
        self.area: QgsGeometry | None = None  # in the CRS of the detected objects
        self._loading = False
        self._band = None
        self._problem = ""
        self._hidden: str | None = None  # id of the layer that this dialog switched off
        self.setWindowIcon(get_icon("Classification.svg"))
        self.resize(*self.COMPACT)
        self._build_ui()
        self._listen()
        self.reload_sources()
        self._reload = QTimer(self)  # after the layer panel and the map took the new layer in
        self._reload.setSingleShot(True)
        self._reload.timeout.connect(self.reload_sources)
        project = QgsProject.instance()
        project.layersAdded.connect(self._layers_changed)
        project.layersRemoved.connect(self._layers_changed)

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        def combo(tip, slot):
            box = QComboBox(self)
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(20)
            box.setToolTip(tip)
            box.currentIndexChanged.connect(slot)
            return box

        self.source_combo = combo("Lớp kết quả phát hiện đang có trên bản đồ", self._source_picked)
        self.label_combo = combo("Soát bằng mắt, hoặc so với lớp nhãn do người đánh dấu", self._labels_picked)
        self.match_spin = QSpinBox(self)
        self.match_spin.valueChanged.connect(self._match_changed)
        self.type_combo = combo("Loại của đối tượng bỏ sót sắp đánh dấu", lambda *_: None)
        self.type_combo.setMinimumContentsLength(10)
        self.area_check = QCheckBox("Chỉ tính trong khung bản đồ đang xem", self)
        self.area_check.setToolTip("Khi chỉ soát hoặc chỉ có nhãn ở một phần của ảnh. Khung giữ nguyên khi kéo bản đồ;\n"
                                   "muốn đổi khung thì bỏ chọn rồi chọn lại.")
        self.area_check.toggled.connect(self._area_toggled)

        self.right_btn = QPushButton("✓  Đúng", self)
        self.wrong_btn = QPushButton("✕  Báo nhầm", self)
        self.next_btn = QPushButton("Xem tiếp  ▸", self)
        self.rest_btn = QPushButton("Còn lại đều đúng", self)
        self.right_btn.setToolTip("Đối tượng đang khoanh là đúng, chuyển sang kết quả tiếp theo")
        self.wrong_btn.setToolTip("Đối tượng đang khoanh là báo nhầm, chuyển sang kết quả tiếp theo")
        self.next_btn.setToolTip("Chưa đánh dấu, xem kết quả chưa soát tiếp theo")
        self.rest_btn.setToolTip("Đánh dấu đúng cho mọi kết quả chưa soát. Chỉ dùng khi đã xem hết trên bản đồ.")
        self.right_btn.clicked.connect(lambda *_: self.answer(True))
        self.wrong_btn.clicked.connect(lambda *_: self.answer(False))
        self.next_btn.clicked.connect(lambda *_: self.go_on())
        self.rest_btn.clicked.connect(lambda *_: self.rest_is_right())
        self.pick_btn.clicked.connect(self._pick_clicked)
        self.save_btn = QPushButton("Lưu kết quả...", self)
        self.save_btn.setToolTip("CSV để mở bằng Excel; GeoPackage để dùng lại làm nhãn khi thử mô hình khác trên cùng ảnh")
        self.save_btn.clicked.connect(self._save_clicked)
        close_btn = QPushButton("Đóng", self)
        close_btn.clicked.connect(self.close)

        def table(headers, tip="", stretch=0):
            t = QTableWidget(0, len(headers), self.details)
            t.setHorizontalHeaderLabels(headers)
            t.verticalHeader().hide()
            t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            t.setToolTip(tip)
            t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            t.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
            return t

        self.score_table = table(SCORE_HEADERS)
        self.threshold_table = table(THRESHOLD_HEADERS, "Kết quả nếu chỉ giữ các đối tượng có độ tin cậy từ mức này trở lên")
        self.mistake_table = table(MISTAKE_HEADERS, "Bấm vào một dòng để xem chỗ đó trên bản đồ", 4)
        self.mistake_table.itemClicked.connect(self._mistake_clicked)
        self.tabs = QTabWidget(self.details)
        self.tabs.addTab(self.score_table, "Chỉ số")
        self.tabs.addTab(self.threshold_table, "Theo ngưỡng tin cậy")
        self.tabs.addTab(self.mistake_table, "Chỗ sai")
        note = QLabel(f"{MEANING} {NOTE}", self.details)
        note.setWordWrap(True)
        layout = QVBoxLayout(self.details)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(note)

        main = QVBoxLayout(self)
        form = QFormLayout()
        form.addRow("Kết quả của máy:", self.source_combo)
        row = QHBoxLayout()
        row.addWidget(self.label_combo, 1)
        row.addWidget(self.match_spin)
        form.addRow("So với:", row)
        main.addLayout(form)
        main.addWidget(self.area_check)
        main.addWidget(self.message)
        self.hand = QWidget(self)
        hand = QVBoxLayout(self.hand)
        hand.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        for button in (self.right_btn, self.wrong_btn, self.next_btn, self.rest_btn):
            row.addWidget(button, 1)
        hand.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(self.pick_btn, 1)
        row.addWidget(self.type_combo)
        hand.addLayout(row)
        main.addWidget(self.hand)
        main.addWidget(self.details, 1)
        main.addStretch(0)
        row = QHBoxLayout()
        row.addWidget(self.details_btn)
        row.addStretch(1)
        row.addWidget(self.report_btn)
        row.addWidget(self.save_btn)
        row.addWidget(close_btn)
        main.addLayout(row)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)

    def showEvent(self, event):
        super().showEvent(event)
        if self.by_hand() and self.current is None:
            QTimer.singleShot(0, self._first)

    def _first(self):
        if self.isVisible() and self.by_hand() and self.current is None:
            self.go_on()

    def _update(self, *_):
        if self._loading:
            return
        hand, whole = self.by_hand(), self.all_answered()
        active = self.clicks is not None and self.clicks.active()
        left = any(i.state == ac.OPEN for i in self.items)
        self.hand.setVisible(self.layer() is not None and self.label_combo.currentData() == BY_HAND)
        looked_at = hand and self.current is not None
        self.right_btn.setEnabled(looked_at)
        self.wrong_btn.setEnabled(looked_at)
        self.next_btn.setEnabled(hand and left)
        self.rest_btn.setEnabled(hand and left)
        self.pick_btn.setEnabled(hand and self.clicks is not None)
        self.pick_btn.setText("⌖  Bấm trên bản đồ vào chỗ máy bỏ sót" if active and hand else "⌖  Đánh dấu chỗ máy bỏ sót")
        self.type_combo.setVisible(hand and self.type_combo.count() > 1)
        self.area_check.setEnabled(self.layer() is not None and self.map_canvas is not None)
        for button in (self.report_btn, self.save_btn):
            button.setEnabled(whole)
        self.details_btn.setEnabled(bool(self.items) or self.details_btn.isChecked())

    # ---------------------------------------------------------------- choices
    def layer(self):
        return QgsProject.instance().mapLayer(self.source_combo.currentData() or "")

    def by_hand(self) -> bool:
        return bool(self.found) and self.label_combo.currentData() == BY_HAND

    def all_answered(self) -> bool:
        """Every object has an answer, and there is something to count."""
        return bool(self.items) and not self._problem and all(i.state != ac.OPEN for i in self.items)

    def _layers_changed(self, *_):
        if not self._loading:
            self._reload.start(0)

    def reload_sources(self, *_):
        """The newest result on top; what was chosen stays chosen."""
        if self._loading:
            return
        self._loading = True
        chosen, label = self.source_combo.currentData(), self.label_combo.currentData()
        project = QgsProject.instance()
        order = [n.layer() for n in project.layerTreeRoot().findLayers() if n.layer() is not None]
        layers = [lyr for lyr in order if rep.can_report(lyr) and not report_sections.of_a_tool(lyr)]
        found = [lyr for lyr in layers if rep.is_detection_layer(lyr) and ac.RESULT_FIELD not in lyr.fields().names()]
        self.source_combo.clear()
        for lyr in found:
            self.source_combo.addItem(lyr.name(), lyr.id())
        self.source_combo.setEnabled(bool(found))
        self.source_combo.setCurrentIndex(max(0, self.source_combo.findData(chosen)) if found else -1)
        now = self.source_combo.currentData()
        self.label_combo.clear()
        self.label_combo.addItem("Người soát từng kết quả (không cần nhãn)", BY_HAND)
        for lyr in layers:
            if lyr.id() != now:
                self.label_combo.addItem(f"Lớp nhãn: {lyr.name()}", lyr.id())
        self.label_combo.addItem("Mở file nhãn...", FROM_FILE)
        self.label_combo.setEnabled(bool(found))
        self.label_combo.setCurrentIndex(max(0, self.label_combo.findData(label)) if label != FROM_FILE else 0)
        self._loading = False
        if now != chosen or now is None:
            self._read_source()
        elif self.label_combo.currentData() != label:
            self._start_labels()

    def _source_picked(self, *_):
        if not self._loading:
            self.reload_sources()  # the chosen layer is no label
            self._read_source()

    def _read_source(self):
        """The objects of the layer, and the marks that were made on them earlier."""
        layer = self.layer()
        self._loading = True
        self.area_check.setChecked(False)
        self._loading = False
        self.area, self.current = None, None
        self.found = ac.read_found(layer) if layer is not None else []
        self.marks, self.missed = {}, []
        if layer is not None:
            try:
                kept = json.loads(layer.customProperty(MARKS_PROPERTY) or "{}")
            except ValueError:
                kept = {}
            if kept.get("count") == len(self.found):  # the same objects as then
                self.marks = {int(k): v for k, v in kept["marks"].items()}
                self.missed = [self._missed_at(QgsPointXY(x, y), kind) for x, y, kind in kept["missed"]]
        self.type_combo.clear()
        self.type_combo.addItems(sorted({i.type for i in self.found}))
        self._start_labels()
        if self.isVisible():
            self._first()

    def _labels_picked(self, *_):
        if self._loading:
            return
        if self.label_combo.currentData() == FROM_FILE:
            path, _ = QFileDialog.getOpenFileName(self, "Mở file nhãn", settings().value(f"{SETTINGS_GROUP}/Folder", "") or "",
                                                  "Nhãn (*.gpkg *.shp *.geojson *.json *.kml)")
            if not path or not self.open_labels(path):
                self.label_combo.setCurrentIndex(0)
            return
        self._start_labels()
        if self.by_hand():
            self._first()

    def open_labels(self, path: str) -> bool:
        layer = QgsVectorLayer(path, Path(path).stem, "ogr")
        if not rep.can_report(layer):
            QMessageBox.warning(self, TITLE, "File này không có điểm hoặc đa giác để làm nhãn.")
            return False
        settings().setValue(f"{SETTINGS_GROUP}/Folder", str(Path(path).parent))
        QgsProject.instance().addMapLayer(layer)
        self.reload_sources()
        self.label_combo.setCurrentIndex(self.label_combo.findData(layer.id()))
        return True

    def _label_layer(self):
        return QgsProject.instance().mapLayer(self.label_combo.currentData() or "")

    def _start_labels(self):
        """What the number beside the labels means depends on both layers."""
        layer, labels = self.layer(), self._label_layer()
        self.match_spin.setVisible(layer is not None and labels is not None)
        self._see_through()
        if layer is not None and labels is not None:
            areas = all(x.geometryType() == rep.Qgis.GeometryType.Polygon for x in (layer, labels))
            self._loading = True
            if areas:
                self.match_spin.setRange(1, 95)
                self.match_spin.setSuffix(" % trùng")
                self.match_spin.setToolTip("Khung của máy phải trùng khung nhãn ít nhất bấy nhiêu (IoU) mới tính là đúng.\n"
                                           "Thường dùng 50 %; đối tượng nhỏ vài điểm ảnh thì giảm còn 20–30 %.")
                self.match_spin.setValue(50)
            else:
                self.match_spin.setRange(1, 1000)
                self.match_spin.setSuffix(f" {ac.Measure(layer).unit}")
                self.match_spin.setToolTip("Tính là đúng khi điểm nằm trong khung, hoặc hai tâm cách nhau không quá mức này")
                self.match_spin.setValue(20)
            self._loading = False
        if labels is not None and self.clicks is not None:
            self.clicks.stop()
        elif self.isVisible() and self.by_hand():
            self.clicks.start()
        self._look_at(None)
        self.compute()

    def _match_changed(self, *_):
        if not self._loading:
            self._again.start()

    def _area_toggled(self, on: bool, *_):
        if self._loading:
            return
        self.area = None
        if on:
            view = self.map_canvas.mapSettings()
            box = QgsGeometry.fromRect(view.visibleExtent())
            layer = self.layer()
            try:
                if view.destinationCrs().isValid() and layer.crs().isValid():
                    box.transform(QgsCoordinateTransform(view.destinationCrs(), layer.crs(), QgsProject.instance()))
                self.area = box
            except QgsCsException:
                self.area_check.setChecked(False)
        self.compute()

    def _inside(self, item: ac.Item) -> bool:
        return self.area is None or self.area.contains(item.geometry.centroid())

    # ---------------------------------------------------------------- by hand
    def _see_through(self, closing: bool = False):
        """Filled boxes hide what a person has to look at: the layer is switched off meanwhile, and on again after it."""
        root, layer = QgsProject.instance().layerTreeRoot(), self.layer()
        wanted = layer.id() if self.by_hand() and not closing else None
        if self._hidden not in (None, wanted):
            node = root.findLayer(self._hidden)
            if node is not None:
                node.setItemVisibilityChecked(True)
            self._hidden = None
        node = root.findLayer(wanted) if wanted else None
        if node is not None and self._hidden is None and node.itemVisibilityChecked():
            node.setItemVisibilityChecked(False)
            self._hidden = wanted

    def answer(self, right: bool):
        if self.current is None:
            return
        self.marks[self.found[self.current].fid] = right
        self._keep_marks()
        self.compute()
        self.go_on()

    def rest_is_right(self):
        for item in self.found:
            if self._inside(item):
                self.marks.setdefault(item.fid, True)
        self._keep_marks()
        self._look_at(None)
        self.compute()

    def go_on(self):
        """To the next object without an answer, after the one looked at."""
        count = len(self.found)
        start = -1 if self.current is None else self.current
        order = [(start + k) % count for k in range(1, count + 1)] if count else []
        self._look_at(next((i for i in order if self.found[i].fid not in self.marks and self._inside(self.found[i])), None),
                      move=True)

    def _look_at(self, index: int | None, move: bool = False):
        self.current = index
        if self._band is not None:
            self._band.reset(QgsWkbTypes.GeometryType.PolygonGeometry)
        if index is not None and self.map_canvas is not None:
            self._frame(self.found[index].geometry, move)
        self._say_result()
        self._update()

    def _frame(self, geometry: QgsGeometry, move: bool):
        """A square around it, and the map there."""
        layer = self.layer()
        box = geometry.boundingBox()
        measure = ac.Measure(layer)
        side = max(box.width(), box.height())
        least = measure.units(box.center(), 30 if measure.metres else 20)
        square = QgsRectangle.fromCenterAndSize(box.center(), *(2 * [max(side * 1.6, least)]))
        if self._band is None:
            self._band = QgsRubberBand(self.map_canvas, QgsWkbTypes.GeometryType.PolygonGeometry)
            self._band.setStrokeColor(QColor("#00d0ff"))
            self._band.setFillColor(QColor(0, 0, 0, 0))
            self._band.setWidth(3)
        self._band.setToGeometry(QgsGeometry.fromRect(square), layer if layer.crs().isValid() else None)
        if not move:
            return
        view = QgsRectangle(square)
        view.scale(6)
        if layer.crs().isValid():
            try:
                self._zoom(QgsCoordinateTransform(layer.crs(), cd.geographic(),
                                                  QgsProject.instance()).transformBoundingBox(view), 0)
            except QgsCsException:
                pass
        else:
            self.map_canvas.setExtent(view)
            self.map_canvas.refresh()

    def _pick_clicked(self, *_):
        self.clicks.start()
        self._update()

    def _missed_at(self, point: QgsPointXY, kind: str) -> ac.Item:
        geometry, layer = QgsGeometry.fromPointXY(point), self.layer()
        if layer.customProperty(rep.PIXEL_PROPERTY):
            position = f"hàng {-point.y():.0f}, cột {point.x():.0f}"
        elif layer.crs().isValid():
            p = QgsCoordinateTransform(layer.crs(), cd.geographic(), QgsProject.instance()).transform(point)
            position = f"{rep.lat_text(p.y())}, {rep.lon_text(p.x())}"
        else:
            position = f"Y {point.y():.2f}, X {point.x():.2f}"
        return ac.Item(ac.MISSED, kind, geometry, position=position)

    def _map_clicked(self, lon: float, lat: float, point: QgsPointXY, *_):
        """On a detected object: its answer changes (đúng, báo nhầm, đúng...). On a missed one: it is taken away. Elsewhere:
        one was missed there."""
        if not self.by_hand():
            return
        layer = self.layer()
        reach = REACH * self.map_canvas.mapUnitsPerPixel()
        spot = QgsGeometry.fromRect(QgsRectangle(point.x() - reach, point.y() - reach, point.x() + reach, point.y() + reach))
        here = QgsGeometry.fromPointXY(point)
        if layer.crs().isValid():
            move = QgsCoordinateTransform(self.map_canvas.mapSettings().destinationCrs(), layer.crs(), QgsProject.instance())
            try:
                spot.transform(move)
                here.transform(move)
            except QgsCsException:
                return
        near = [(m.geometry.distance(here), k) for k, m in enumerate(self.missed) if m.geometry.intersects(spot)]
        hits = [(f.geometry.distance(here), k) for k, f in enumerate(self.found) if f.geometry.intersects(spot)]
        if near:
            del self.missed[min(near)[1]]
        elif hits:
            index = min(hits)[1]
            fid = self.found[index].fid
            self.marks[fid] = not self.marks.get(fid, False)
            if index == self.current:
                self.current = None
                self._keep_marks()
                self.compute()
                self.current = index
                self.go_on()
                return
        else:
            self.missed.append(self._missed_at(here.asPoint(), self.type_combo.currentText() or rep.DEFAULT_TYPE))
        self._keep_marks()
        self.compute()

    def _keep_marks(self):
        self.layer().setCustomProperty(MARKS_PROPERTY, json.dumps(
            {"count": len(self.found), "marks": self.marks,
             "missed": [[m.geometry.asPoint().x(), m.geometry.asPoint().y(), m.type] for m in self.missed]}, ensure_ascii=False))

    # ----------------------------------------------------------------- result
    def compute(self, *_):
        layer, labels = self.layer(), self._label_layer()
        self._problem, self.items = "", []
        found = [i for i in self.found if self._inside(i)]
        if labels is not None and self.found:
            truth = [i for i in ac.read_labels(labels, layer) if self._inside(i)]
            if not truth:
                self._problem = "Lớp nhãn không có đối tượng nào" + (" trong khung." if self.area else ".")
            else:
                measure = ac.Measure(layer)
                pairs = ac.match(found, truth, measure, self.match_spin.value() / 100, self.match_spin.value())
                self.items = ac.compare(found, truth, pairs)
                if not pairs:
                    self._problem = "Không có kết quả nào khớp nhãn. Hãy kiểm tra hai lớp có cùng ảnh, cùng vị trí không."
        elif self.found:
            states = {True: ac.RIGHT, False: ac.WRONG, None: ac.OPEN}
            self.items = [ac.Item(states[self.marks.get(i.fid)], i.type, i.geometry, i.confidence, i.position, i.fid)
                          for i in found] + [m for m in self.missed if self._inside(m)]
        self._fill_tables()
        self._show_layers()
        self._say_result()
        self._update()

    def _say_result(self):
        if self._loading:
            return
        if self.layer() is None:
            self._say("Chưa có kết quả phát hiện trên bản đồ. Hãy chạy phát hiện tàu thuyền, xe tăng, máy bay..., hoặc mở file kết "
                      "quả đã lưu, rồi quay lại đây.")
        elif not self.found:
            self._say("Lớp này không có đối tượng nào.", wrong=True)
        elif self._problem:
            self._say(self._problem, wrong=True)
        else:
            self._say(self.headline(), strong=True)

    def headline(self) -> str:
        s, left = ac.score(self.items), sum(i.state == ac.OPEN for i in self.items)
        counts = f"Đúng {s.right}, báo nhầm {s.wrong}, bỏ sót {s.missed}"
        if left:
            detected = sum(i.fid is not None for i in self.items)
            text = f"<b>Đã soát {detected - left}/{detected}.</b> {counts}."
            if self.current is not None:
                item = self.found[self.current]
                sure = "" if item.confidence is None else f", độ tin cậy {number(item.confidence, 2)}"
                text += f"<br>Đang khoanh trên bản đồ: {item.type}{sure}. Có đúng không?"
            return text
        text = f"<b>{counts}.</b><br>Precision {percent(s.precision)}, Recall {percent(s.recall)}, F1 {percent(s.f1)}."
        if self.by_hand() and not s.missed:
            text += (f"<br><span style='color:{RED}'>Chưa đánh dấu chỗ bỏ sót nào.</span> Recall chỉ đúng khi đã xem hết ảnh.")
        elif s.real < FEW:
            text += f"<br>Chỉ có {s.real} đối tượng thật, nên các số này còn dao động nhiều."
        return text

    @staticmethod
    def score_row(name: str, s: ac.Score) -> list[str]:
        return [name, str(s.found), str(s.right), str(s.wrong), str(s.missed), with_interval(s.right, s.found),
                with_interval(s.right, s.real), percent(s.f1)]

    def score_rows(self) -> list[list[str]]:
        kinds = ac.by_type(self.items)
        rows = [self.score_row(name, s) for name, s in kinds]
        return rows if len(kinds) == 1 else [*rows, self.score_row("Tất cả", ac.score(self.items))] if kinds else []

    def threshold_rows(self) -> list[list[str]]:
        if not self.all_answered():
            return []
        return [[number(t, 2), str(s.right), str(s.wrong), str(s.missed), percent(s.precision), percent(s.recall), percent(s.f1)]
                for t, s in ac.by_threshold(self.items)]

    def mistakes(self) -> list[ac.Item]:
        return [i for state in (ac.WRONG, ac.MISSED) for i in self.items if i.state == state]

    @staticmethod
    def mistake_row(i: ac.Item) -> list[str]:
        return [SIGNS[i.state][2], i.type, i.position, "–" if i.confidence is None else number(i.confidence, 2), i.note]

    def _fill_tables(self):
        for table, rows in ((self.score_table, self.score_rows()), (self.threshold_table, self.threshold_rows()),
                            (self.mistake_table, [self.mistake_row(i) for i in self.mistakes()])):
            table.setRowCount(len(rows))
            for r, row in enumerate(rows):
                for c, text in enumerate(row):
                    table.setItem(r, c, QTableWidgetItem(text))
        self.tabs.setTabText(2, f"Chỗ sai ({self.mistake_table.rowCount()})")

    def _mistake_clicked(self, cell: QTableWidgetItem, *_):
        rows = self.mistakes()
        if self.map_canvas is not None and cell.row() < len(rows):
            self._frame(rows[cell.row()].geometry, True)

    # ----------------------------------------------------------------- layers
    def _shown_layer(self):
        return None  # the map stays where the person is looking

    def _show_layers(self):
        root = QgsProject.instance().layerTreeRoot()
        self._loading = True  # these layers are no sources
        self._remove_layers()
        group = next((g for g in root.findGroups(True) if g.customProperty(LAYER_PROPERTY)), None)
        layer = self.layer()
        if not self.items:
            if group is not None:
                group.parent().removeChildNode(group)
            self._loading = False
            return
        if group is None:
            group = root.insertGroup(0, GROUP)
            group.setCustomProperty(LAYER_PROPERTY, "nhom")

        def put(result, kind):
            result.setCrs(layer.crs())
            result.setCustomProperty(LAYER_PROPERTY, kind)
            result.setCustomProperty("skipMemoryLayersCheck", 1)
            if layer.customProperty(rep.PIXEL_PROPERTY):
                result.setCustomProperty(rep.PIXEL_PROPERTY, True)
            QgsProject.instance().addMapLayer(result, False)
            group.insertLayer(0, result)

        frame = None
        if self.area is not None:
            frame = QgsVectorLayer("Polygon?field=ten:string", "Khung đánh giá", "memory")
            self._features(frame, [(["Khung đánh giá"], self.area)])
            frame.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(
                {"style": "no", "outline_color": "#eb6834", "outline_width": "0.6", "outline_style": "dash"})))
            put(frame, "khung")
        result = QgsVectorLayer(f"Point?field=stt:integer&field=loai:string&field={ac.RESULT_FIELD}:string&field=do_tin_cay:double"
                                "&field=vi_tri:string&field=ghi_chu:string", "Đúng, báo nhầm, bỏ sót", "memory")
        self._features(result, [([n, i.type, i.state, i.confidence, i.position, i.note], i.geometry.centroid())
                                for n, i in enumerate(self.items, 1)])
        # Hollow signs: the object itself stays visible
        result.setRenderer(QgsCategorizedSymbolRenderer(ac.RESULT_FIELD, [
            QgsRendererCategory(state, QgsMarkerSymbol.createSimple(
                {"name": kind, "color": "0,0,0,0", "outline_color": color, "size": "5",
                 "outline_width": "0.8" if state != ac.OPEN else "0.4"}), text)
            for state, (color, kind, text) in SIGNS.items() if any(i.state == state for i in self.items)]))
        put(result, "ket_qua")
        if self.all_answered():
            report_sections.attach(result, self.report_section(result, frame))
        self._loading = False

    # ----------------------------------------------------------------- report
    def _report_clicked(self, *_):
        from vgeoint.app.dialogs.intel_report import open_section_report

        self.report_dialog = open_section_report(self.parentWidget(), self.map_canvas, [KEY], KEY)

    def _images(self, box: QgsRectangle) -> list[str]:
        """The images of the user under the objects; basemaps from the Internet may not be printed."""
        layer, found = self.layer(), []
        for n in QgsProject.instance().layerTreeRoot().findLayers():
            image = n.layer()
            if not isinstance(image, QgsRasterLayer) or image.providerType() != "gdal" or not n.isVisible() \
                    or report_sections.of_a_tool(image):
                continue
            extent = image.extent()
            if image.crs().isValid() and layer.crs().isValid():
                try:
                    extent = QgsCoordinateTransform(image.crs(), layer.crs(), QgsProject.instance()).transformBoundingBox(extent)
                except QgsCsException:
                    continue
            if extent.intersects(box):
                found.append(image.id())
        return found

    def report_section(self, result, frame) -> dict:
        layer, labels, s = self.layer(), self._label_layer(), ac.score(self.items)
        box = self.area.boundingBox() if self.area is not None else result.extent()
        images = self._images(box)
        pixel = bool(layer.customProperty(rep.PIXEL_PROPERTY)) or not layer.crs().isValid()
        shown = box
        if layer.crs().isValid():
            shown = QgsCoordinateTransform(layer.crs(), cd.geographic(), QgsProject.instance()).transformBoundingBox(box)
        if labels is None:
            how = ("Người soát xem từng kết quả của máy trên ảnh, đánh dấu đúng hoặc báo nhầm, và đánh dấu thêm đối tượng máy bỏ sót. "
                   "Vì soát trên chính kết quả của máy nên có thể nghiêng về phía máy; số bỏ sót phụ thuộc vào việc xem hết ảnh.")
            if not s.missed:
                how += " Lần soát này không đánh dấu đối tượng bỏ sót nào."
        else:
            rule = f"hai khung trùng nhau (IoU) ít nhất {self.match_spin.value()} %" if "%" in self.match_spin.suffix() else \
                f"điểm nằm trong khung hoặc hai tâm cách nhau không quá {self.match_spin.value()}{self.match_spin.suffix()}"
            how = (f"So với nhãn do người đánh dấu (lớp {labels.name()}, {s.real} đối tượng). Tính là đúng khi {rule} và cùng loại; mỗi "
                   "nhãn chỉ khớp một kết quả, kết quả trùng lặp tính là báo nhầm.")
        if self.area is not None:
            how += " Chỉ tính các đối tượng có tâm nằm trong khung đánh giá."
        few = f" Chỉ có {s.real} đối tượng thật nên các chỉ số còn dao động nhiều." if s.real < FEW else ""
        tables = [{"caption": "Các chỉ số đánh giá", "headers": SCORE_HEADERS, "rows": self.score_rows(),
                   "widths": [17, 9, 9, 9, 9, 18, 18, 11], "aligns": "lccccccc"}]
        rows = self.threshold_rows()
        if len(rows) > 1:
            tables.append({"caption": "Kết quả theo ngưỡng độ tin cậy", "headers": THRESHOLD_HEADERS, "rows": rows,
                           "widths": [16, 14, 14, 14, 14, 14, 14], "aligns": "ccccccc"})
        if self.mistakes():
            rows = [self.mistake_row(i) for i in self.mistakes()]
            count = 5 if any(row[4] for row in rows) else 4  # without a column that would be empty
            tables.append({"caption": "Các chỗ báo nhầm, bỏ sót", "headers": MISTAKE_HEADERS[:count],
                           "rows": [row[:count] for row in rows],
                           "widths": [14, 18, 32, 14, 22] if count == 5 else [18, 25, 39, 18], "aligns": "llccl"[:count]})
        used = [state for state in SIGNS if any(i.state == state for i in self.items)]
        legend = [list(SIGNS[state]) for state in used] + ([["#eb6834", "line", "Khung đánh giá"]] if frame is not None else [])
        names = [QgsProject.instance().mapLayer(i).name() for i in images]
        return {"key": KEY, "name": f"{GROUP}: {layer.name()}", "heading": f"{GROUP} kết quả phát hiện",
                "source": ", ".join(names) or layer.name(),
                "paragraphs": [f"Kết quả được đánh giá: {layer.name()}, {s.found} đối tượng máy phát hiện. {how}",
                               f"Kết quả: đúng {s.right}, báo nhầm {s.wrong}, bỏ sót {s.missed}; Precision {percent(s.precision)}, "
                               f"Recall {percent(s.recall)}, F1 {percent(s.f1)}.{few}", f"{MEANING}"],
                "figures": [{"caption": "Vị trí các kết quả đúng, báo nhầm, bỏ sót", "title": GROUP, "legend": legend,
                             "layers": [result.id(), *([frame.id()] if frame is not None else []), *images], "pixel": pixel,
                             "extent": [shown.xMinimum(), shown.yMinimum(), shown.xMaximum(), shown.yMaximum()]}],
                "tables": tables}

    # ------------------------------------------------------------------- save
    def _save_clicked(self, *_):
        folder = settings().value(f"{SETTINGS_GROUP}/Folder", "") or QDir.home().filePath("Documents")
        path, _ = QFileDialog.getSaveFileName(self, "Lưu kết quả đánh giá", str(Path(folder) / "danh_gia.csv"),
                                              "Excel (*.csv);;GeoPackage, dùng lại làm nhãn (*.gpkg)")
        if path:
            self.save(path)

    def save(self, path: str) -> bool:
        result = next((lyr for lyr in QgsProject.instance().mapLayers().values()
                       if lyr.customProperty(LAYER_PROPERTY) == "ket_qua"), None)
        if result is None:  # removed by hand from the layer panel
            self._show_layers()
            return self.save(path)
        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = "GPKG" if path.lower().endswith(".gpkg") else "CSV"
        options.layerName = "danh_gia"
        options.fileEncoding = "UTF-8"
        if options.driverName == "CSV":
            options.layerOptions = ["WRITE_BOM=YES"]  # Excel reads the accents
        error, text, *_ = QgsVectorFileWriter.writeAsVectorFormatV3(result, path, QgsCoordinateTransformContext(), options)
        if error != QgsVectorFileWriter.WriterError.NoError:
            QMessageBox.warning(self, TITLE, f"Không lưu được kết quả: {text}")
            return False
        settings().setValue(f"{SETTINGS_GROUP}/Folder", str(Path(path).parent))
        notify_success(TITLE, f"Đã lưu {len(self.items)} đối tượng", path)
        return True

    def done(self, result: int):
        project = QgsProject.instance()
        for signal in (project.layersAdded, project.layersRemoved):
            try:
                signal.disconnect(self._layers_changed)
            except TypeError:
                pass
        self._reload.stop()
        self._stop()
        if self._band is not None:
            self.map_canvas.scene().removeItem(self._band)
            self._band = None
        if self.clicks is not None:
            self.clicks.close()
        self._see_through(closing=True)
        if not self.all_answered():  # the marks stay with the layer
            self.items = []
            self._show_layers()
        super().done(result)
