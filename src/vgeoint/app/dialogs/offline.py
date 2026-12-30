"""Bản đồ ngoại tuyến: the area seen on the map is downloaded for work without the Internet, looked at, copied to another
computer. Not in the C++ app.

The work is done by vgeoint.ai.scripts.offline; the other tools find what is stored by themselves (offline_store), nothing
has to be chosen there."""

import math
from datetime import datetime
from pathlib import Path

from qgis.core import (
    QgsCoordinateTransform,
    QgsCsException,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsRuleBasedLabeling,
    QgsRuleBasedRenderer,
    QgsSingleSymbolRenderer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from vgeoint.ai.runner import offline_folder
from vgeoint.ai.scripts import offline, offline_store
from vgeoint.app import coordinates as cd
from vgeoint.app.dialogs._map_run import MapRunDialog
from vgeoint.app.dialogs.terrain import number

GROUP = "Bản đồ ngoại tuyến"  # in the layer panel
LAYER_PROPERTY = "vgeoint/offline"
HEADERS = ["Vùng", "Rộng", "Dung lượng", "Dữ liệu ngày"]
FILTER = "Bản đồ ngoại tuyến vGeoInt (*.vgeomap)"
MB_PER_KM2 = (0.01, 0.05)  # of the country and of a large city
LEAST_KM = 1
NOTE = ("Dùng được khi không có mạng: Đường cơ động, Tìm bãi đáp, Nhiều điểm đứng chân, Phân tích địa hình, Sân bay và doanh trại, "
        "Hạ tầng khu vực, Đánh giá ảnh hưởng.")


def size_text(megabytes: float) -> str:
    return f"{number(megabytes / 1024, 1)} GB" if megabytes >= 1000 else f"{number(max(1, megabytes))} MB"


def folder_megabytes(folder: Path) -> float:
    return sum(f.stat().st_size for f in folder.iterdir() if f.is_file()) / 1e6


def date_text(day: str) -> str:
    return "/".join(reversed(day.split("-")))


def new_folder() -> Path:
    root, name = Path(offline_folder()), datetime.now().strftime("%Y%m%d_%H%M%S")
    folder, n = root / name, 1
    while folder.exists():
        folder, n = root / f"{name}_{n}", n + 1
    return folder


# -------------------------------------------------------------------- layers
def _rules(rows):
    root = QgsRuleBasedRenderer.Rule(None)
    for label, expression, symbol, smallest in rows:
        root.appendChild(QgsRuleBasedRenderer.Rule(symbol, 0, smallest, expression, label))
    return QgsRuleBasedRenderer(root)


def _names():
    """The names of the places: the smaller ones when the map is near enough."""
    root = QgsRuleBasedLabeling.Rule(QgsPalLayerSettings())
    for rank, size, bold, smallest in ((0, 12, True, 0), (1, 10, True, 1_500_000), (2, 9, False, 250_000), (3, 8, False, 60_000),
                                       (4, 8, False, 30_000)):
        text = QgsPalLayerSettings()
        text.fieldName = "ten"
        look = QgsTextFormat()
        font = QFont("Segoe UI")
        font.setBold(bold)
        look.setFont(font)
        look.setSize(size)
        halo = QgsTextBufferSettings()
        halo.setEnabled(True)
        halo.setSize(1)
        look.setBuffer(halo)
        text.setFormat(look)
        root.appendChild(QgsRuleBasedLabeling.Rule(text, 0, smallest, f'"hang" = {rank}'))
    return QgsRuleBasedLabeling(root)


def map_layers(folder: Path) -> list:
    """What there is to look at in a stored area, from the top."""
    source, layers = folder / offline_store.MAP, []

    def vector(table, name):
        layer = QgsVectorLayer(f"{source}|layername={table}", name, "ogr")
        layer.setReadOnly(True)
        return layer

    def line(color, width):
        return QgsLineSymbol.createSimple({"line_color": color, "line_width": width, "capstyle": "round", "joinstyle": "round"})

    places = vector("dia_danh", "Địa danh")
    places.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple({"size": "0", "outline_style": "no", "color": "0,0,0,0"})))
    places.setLabeling(_names())
    places.setLabelsEnabled(True)
    layers.append(places)
    roads = vector("duong", "Đường sá")
    roads.setRenderer(_rules([("Đường nhỏ", '"hang" = 2', line("#a3a3a3", "0.2"), 120_000),
                              ("Đường tỉnh, huyện", '"hang" = 1', line("#d9a11f", "0.4"), 1_000_000),
                              ("Quốc lộ, cao tốc", '"hang" = 0', line("#c8501e", "0.7"), 0)]))
    layers.append(roads)
    rivers = vector("song", "Sông, kênh")
    rivers.setRenderer(QgsSingleSymbolRenderer(line("#7fb2d6", "0.35")))
    layers.append(rivers)
    layers.append(QgsRasterLayer(str(folder / offline_store.PICTURE), "Nền địa hình"))
    return [layer for layer in layers if layer.isValid()]


# -------------------------------------------------------------------- dialog
class OfflineDialog(MapRunDialog):
    TITLE, SCRIPT, RESULT = "Bản đồ ngoại tuyến", "offline.py", "offline"
    LAYER_PROPERTY = LAYER_PROPERTY
    FAILED = "Không hoàn thành. Hãy thử lại."
    COMPACT = (600, 470)

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent, map_canvas)
        self._job = self._file = ""  # what runs: "make", "refresh", "export" or "import"
        self._folder: Path | None = None  # that it works on
        self.report_btn.hide()
        self.details_btn.hide()
        self._build_ui()
        self.resize(*self.COMPACT)
        self._look_again = QTimer(self)  # the map is moved: when it stops
        self._look_again.setSingleShot(True)
        self._look_again.setInterval(150)
        self._look_again.timeout.connect(self._map_moved)
        if self.map_canvas is not None:
            self.map_canvas.extentsChanged.connect(self._look_again.start)
            self.map_canvas.layersChanged.connect(self._look_again.start)
        self.fill()
        self._map_moved()

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        def button(text, tip, slot):
            b = QPushButton(text, self)
            b.setToolTip(tip)
            b.setAutoDefault(False)
            b.clicked.connect(slot)
            return b

        self.pick_btn.setAutoDefault(False)
        self.pick_btn.clicked.connect(self._download_clicked)
        self.name_edit = QLineEdit(self)
        self.name_edit.setPlaceholderText("Tên vùng (để trống: tự đặt theo thành phố, thị trấn trong vùng)")
        self.basemap_btn = button("Thêm bản đồ nền", "Bản đồ OpenStreetMap trực tuyến, để tìm khu vực cần tải", self._basemap_clicked)
        self.table = QTableWidget(0, len(HEADERS), self)
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._update)
        self.table.cellDoubleClicked.connect(self._show_clicked)
        self.show_btn = button("Đưa lên bản đồ", "Đường sá, sông, địa danh, địa hình của vùng này, xem được khi không có mạng", self._show_clicked)
        self.refresh_btn = button("Cập nhật", "Tải lại đường sá, công trình mới nhất của vùng này", self._refresh_clicked)
        self.export_btn = button("Xuất...", "Ghi vùng này ra một tệp để chép sang máy không có mạng", self._export_clicked)
        self.remove_btn = button("Xóa", "Xóa vùng này khỏi máy", self._remove_clicked)
        self.import_btn = button("Nhập...", "Lấy vùng từ tệp .vgeomap chép từ máy khác", self._import_clicked)
        self.close_btn = button("Đóng", "", self.reject)

        main = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(self.name_edit, 1)
        row.addWidget(self.basemap_btn)
        main.addLayout(row)
        main.addWidget(self.pick_btn)
        main.addWidget(self.message)
        main.addWidget(self.progress_bar)
        main.addWidget(self.table, 1)
        row = QHBoxLayout()
        for b in (self.show_btn, self.refresh_btn, self.export_btn, self.remove_btn):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self.import_btn)
        row.addWidget(self.close_btn)
        main.addLayout(row)

    def _shown_layer(self):
        return None

    def _step(self, step: str) -> str:
        return f"Đang {step}... Vẫn dùng được bản đồ và các công cụ khác." if self._job in ("make", "refresh") else f"Đang {step}..."

    # ---------------------------------------------------------------- the map
    def region(self) -> tuple | None:
        """(west, south, east, north) of what the map shows; None when it shows nothing."""
        if self.map_canvas is None or not self.map_canvas.layers():
            return None
        view = self.map_canvas.mapSettings()
        try:
            box = QgsCoordinateTransform(view.destinationCrs(), cd.geographic(), QgsProject.instance()).transformBoundingBox(
                self.map_canvas.extent())
        except QgsCsException:
            return None
        if not box.isFinite() or box.isEmpty():
            return None
        return tuple(round(v, 5) for v in (box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()))

    def problem(self) -> str:
        """Why the area on the map cannot be downloaded; "" when it can."""
        region = self.region()
        if region is None:
            return "Bản đồ đang trống. Bấm “Thêm bản đồ nền” rồi phóng tới khu vực cần tải."
        width, height = offline.size_km(region)
        if not (-180 <= region[0] and region[2] <= 180 and -80 <= region[1] and region[3] <= 80) or width * height > offline.MAX_KM2:
            return f"Bản đồ đang xem quá rộng. Hãy phóng to tới khu vực cần tải (tối đa {number(offline.MAX_KM2)} km²)."
        if min(width, height) < LEAST_KM:
            return "Bản đồ đang phóng quá gần. Hãy thu nhỏ để thấy cả khu vực cần tải."
        return ""

    def hint(self) -> str:
        problem = self.problem()
        if problem:
            return problem
        region = self.region()
        width, height = offline.size_km(region)
        whole = math.prod(offline.size_km(offline.with_margin(region)))
        low, high = (size_text(whole * k) for k in MB_PER_KM2)
        text = f"Vùng đang xem rộng {number(width)} × {number(height)} km, tải khoảng {low} đến {high}."
        if any(p.usable and p.region[0] <= region[0] and p.region[1] <= region[1] and p.region[2] >= region[2]
               and p.region[3] >= region[3] for p in self.packs):
            return f"{text} Vùng này đã có trên máy."
        return text

    def _map_moved(self):
        if not self._running():
            self._say(self.hint())
        self._update()

    def _basemap_clicked(self, *_):
        controller = getattr(self.parentWidget(), "main_controller", None)
        if controller is not None:
            controller.add_basemap("osm")

    # --------------------------------------------------------------- the list
    def fill(self, choose: Path | None = None):
        chosen = choose or (self.chosen().folder if self.chosen() else None)
        self.packs = offline_store.packs(offline_folder())
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.packs))
        for row, p in enumerate(self.packs):
            width, height = offline.size_km(p.region)
            name = p.name or "Vùng chưa đặt tên"
            cells = [name, f"{number(width)} × {number(height)} km", size_text(folder_megabytes(p.folder)),
                     date_text(p.made) if p.usable else "cần cập nhật" if p.done else "chưa tải xong"]
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if column:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, column, item)
        self.table.clearSelection()
        for row, p in enumerate(self.packs):
            if p.folder == chosen or chosen is None and row == 0:
                self.table.selectRow(row)
        self.table.blockSignals(False)
        self._update()

    def chosen(self):
        rows = self.table.selectionModel().selectedRows()
        return self.packs[rows[0].row()] if rows and rows[0].row() < len(self.packs) else None

    def _update(self, *_):
        running, pack = self._running(), self.chosen()
        self.pick_btn.setText("Dừng" if running else "Tải vùng đang xem trên bản đồ")
        self.pick_btn.setEnabled(running or not self.problem())
        self.basemap_btn.setVisible(self.map_canvas is not None and not self.map_canvas.layers())
        self.name_edit.setEnabled(not running)
        self.show_btn.setEnabled(pack is not None and (pack.folder / offline_store.MAP).exists())
        self.refresh_btn.setText("Tải tiếp" if pack is not None and not pack.done else "Cập nhật")
        self.refresh_btn.setEnabled(pack is not None and not running)
        self.export_btn.setEnabled(pack is not None and pack.usable and not running)
        self.remove_btn.setEnabled(pack is not None and not running)
        self.import_btn.setEnabled(not running)

    # -------------------------------------------------------------------- runs
    def _run(self, job: str, folder: Path, args: list[str], text: str, file: str = ""):
        self._job, self._folder, self._file = job, folder, file
        folder.parent.mkdir(parents=True, exist_ok=True)
        self._start([*args, "--output", str(folder)], text)

    def _download_clicked(self, *_):
        if self._running():
            self._stop()
            self.fill(self._folder)
            self._say(self.STOPPED if self._job in ("make", "refresh") else "Đã dừng.")
            return
        if self.problem():
            self._say(self.problem(), wrong=True)
            return
        region = self.region()
        self._run("make", new_folder(), ["--region=" + ",".join(map(str, region)), "--name", self.name_edit.text().strip()],
                  "Đang bắt đầu tải...")

    STOPPED = "Đã dừng. Phần đã tải được giữ lại: chọn vùng trong bảng rồi bấm lại nút Tải tiếp hoặc Cập nhật để tải nốt."

    def _refresh_clicked(self, *_):
        pack = self.chosen()
        if pack is None:
            return
        if pack.done:
            self._run("refresh", pack.folder, ["--refresh"], "Đang bắt đầu tải...")
        else:
            self._run("make", pack.folder, ["--region=" + ",".join(map(str, pack.region)), "--name", pack.name], "Đang tải tiếp...")

    def _export_clicked(self, *_):
        pack = self.chosen()
        if pack is None:
            return
        name = "".join("_" if c in '<>:"/\\|?*' else c for c in pack.name)
        path, _ = QFileDialog.getSaveFileName(self, "Xuất vùng ra tệp", str(Path.home() / f"{name}.vgeomap"), FILTER)
        if path:
            path = path if path.lower().endswith(".vgeomap") else f"{path}.vgeomap"
            self._run("export", pack.folder, ["--export", path], "Đang ghi ra tệp...", path)

    def _import_clicked(self, *_):
        path, _ = QFileDialog.getOpenFileName(self, "Nhập vùng từ tệp", str(Path.home()), FILTER)
        if path:
            self._run("import", new_folder(), ["--import", path], "Đang chép vào máy...", path)

    def _stop(self):
        running = self._running()
        super()._stop()
        if running:
            self._clean()

    def _clean(self):
        """What a copy that did not end leaves behind."""
        if self._job == "export":
            Path(f"{self._file}.part").unlink(missing_ok=True)
        elif self._job == "import" and self._folder is not None and self._folder.exists():
            offline.clear(self._folder)

    def _on_finished(self, runner, exit_code: int, crashed: bool):
        super()._on_finished(runner, exit_code, crashed)
        if runner is self._runner and (crashed or exit_code != 0):
            self._clean()
            self.fill(self._folder)

    def load(self, path: str):
        self.fill(self._folder)
        pack = offline_store.read_pack(self._folder)
        name = pack.name if pack is not None else ""
        if self._job == "export":
            text = f"<b>Đã ghi {Path(path).name}</b>. Chép tệp này sang máy khác, mở Bản đồ ngoại tuyến rồi bấm “Nhập...”."
        elif self._job == "import":
            text = f"<b>Đã nhập vùng {name}</b>. {NOTE}"
        else:
            self.name_edit.clear()
            text = f"<b>{'Đã cập nhật' if self._job == 'refresh' else 'Đã tải xong'} vùng {name}</b>. {NOTE}"
        self._say(text)
        if self._job == "refresh" and self._layers_of(self._folder):  # what the map shows is the older one
            self._show_clicked()

    # ------------------------------------------------------------------ layers
    def _layers_of(self, folder: Path) -> list[str]:
        return [lyr.id() for lyr in QgsProject.instance().mapLayers().values() if lyr.customProperty(LAYER_PROPERTY) == folder.name]

    def _take_off(self, folder: Path):
        ids = self._layers_of(folder)
        if ids:
            QgsProject.instance().removeMapLayers(ids)
        for group in QgsProject.instance().layerTreeRoot().findGroups(True):
            if group.customProperty(LAYER_PROPERTY) == folder.name and not group.children():
                group.parent().removeChildNode(group)

    def _show_clicked(self, *_):
        """Under the data of the user, over the online base maps."""
        pack = self.chosen()
        if pack is None or not (pack.folder / offline_store.MAP).exists():
            return
        self._take_off(pack.folder)
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        nodes = root.children()
        place = next((i for i, n in enumerate(nodes) if hasattr(n, "layer") and n.layer() is not None
                      and n.layer().customProperty("vgeoint/basemap")), len(nodes))
        group = root.insertGroup(place, f"{GROUP}: {pack.name}")
        group.setCustomProperty(LAYER_PROPERTY, pack.folder.name)
        for layer in map_layers(pack.folder):
            layer.setCustomProperty(LAYER_PROPERTY, pack.folder.name)
            project.addMapLayer(layer, False)
            group.addLayer(layer).setExpanded(False)
        if self.map_canvas is not None:
            bridge = getattr(self.parentWidget(), "layer_tree_map_canvas_bridge", None)
            if bridge is not None:
                bridge.setCanvasLayers()  # the first layer zooms to its whole extent: before the zoom, not after it
            self._zoom(QgsRectangle(*pack.region), 0)

    def _remove_clicked(self, *_):
        pack = self.chosen()
        if pack is None:
            return
        text = (f"Xóa vùng “{pack.name or 'chưa đặt tên'}” ({size_text(folder_megabytes(pack.folder))}) khỏi máy?\n"
                "Không lấy lại được, muốn dùng phải tải lại.")
        if QMessageBox.question(self, self.TITLE, text) != QMessageBox.StandardButton.Yes:
            return
        self._take_off(pack.folder)
        try:
            offline.clear(str(pack.folder))
            self._say(f"Đã xóa vùng {pack.name}." if pack.name else "Đã xóa.")
        except OSError:  # a tool reads it now
            self._say("Chưa xóa hết vì có công cụ đang dùng vùng này. Hãy đóng công cụ đó rồi xóa lại.", wrong=True)
        self.fill()

    def done(self, result: int):
        if self._running():
            if QMessageBox.question(self, self.TITLE, "Đang chạy dở. Đóng và dừng lại?\nPhần đã tải được giữ, lần sau tải tiếp được."
                                    ) != QMessageBox.StandardButton.Yes:
                return
        self._stop()
        self._look_again.stop()
        if self.map_canvas is not None:
            for signal in (self.map_canvas.extentsChanged, self.map_canvas.layersChanged):
                try:
                    signal.disconnect(self._look_again.start)
                except TypeError:  # closed twice
                    pass
        super().done(result)
