"""Nhiều điểm đứng chân: every click on the map is one more post, and what the posts see together is shown at once, with
the places that none of them sees. Not in the C++ app. It is computed by vgeoint.ai.scripts.posts (a separate process of
the app's own Python).
"""

import json
import re
import shutil
from pathlib import Path

from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsCoordinateTransformContext,
    QgsGeometry,
    QgsMarkerSymbol,
    QgsPalettedRasterRenderer,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsRendererCategory,
    QgsVectorFileWriter,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QDir
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
)

from vgeoint.ai.scripts import posts
from vgeoint.app import coordinates as cd
from vgeoint.app import report_sections
from vgeoint.app.dialogs._feedback import notify_success
from vgeoint.app.dialogs._map_run import RED, MapRunDialog, keep_folder, temporary_folder
from vgeoint.app.dialogs.terrain import number
from vgeoint.app.intel_report import lat_text, lon_text
from vgeoint.common.utils import get_icon, settings

TITLE = "Nhiều điểm đứng chân"
SCRIPT = "posts.py"
SETTINGS_GROUP = "Posts"
LAYER_PROPERTY = "vgeoint/posts"  # "vung" or "diem"
SEEN = ("#ffd600", "#ff8c00", "#c62828")  # by one post, by two, by more
NOTE = ("Tính theo độ cao mặt đất 30 m (Copernicus DEM), có kể độ cong Trái Đất. Độ cao này gồm một phần cây và nhà nên ở "
        "rừng, khu dân cư chỉ là gần đúng; vật che nhỏ hơn 30 m không thấy được. Phải kiểm tra lại ngoài thực địa.")


def area(hectares: float) -> str:
    return f"{number(hectares / 100, 1)} km²" if hectares >= 100 else f"{number(hectares, 1)} ha"


class PostsDialog(MapRunDialog):
    TITLE, SCRIPT, RESULT, LAYER_PROPERTY = TITLE, SCRIPT, "posts", LAYER_PROPERTY
    COMPACT, WIDE = (560, 260), (700, 600)

    def __init__(self, parent=None, map_canvas=None, layer_tree_view=None):
        super().__init__(parent, map_canvas)
        self.found: dict | None = None
        self._data = temporary_folder("diem_dung_chan_")  # heights and rasters; the next posts use the heights again
        self._runs = 0
        self._waiting = False  # the posts changed during a run
        self._zoomed = False
        self.setWindowIcon(get_icon("mActionIdentify.svg"))
        self.resize(*self.COMPACT)
        self._build_ui()
        self._listen()
        self._say_next()
        self._update()

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        def spin(key, default, low, high, suffix, tip, decimals=1):
            box = QDoubleSpinBox(self)
            box.setRange(low, high)
            box.setDecimals(decimals)
            box.setSuffix(suffix)
            box.setToolTip(tip)
            box.setMinimumWidth(88)  # else the dialog hides much of the map
            box.setValue(settings().value(f"{SETTINGS_GROUP}/{key}", default, type=float))
            box.valueChanged.connect(self._changed)
            return box

        self.radius_spin = spin("Radius", 5, 0.5, posts.MAX_RADIUS_KM, " km", "Tầm quan sát xa nhất của mỗi điểm")
        self.observer_spin = spin("Observer", 2, 0, 500, " m", "Mắt người hoặc ống kính cao hơn mặt đất bao nhiêu")
        self.target_spin = spin("Target", 2, 0, 500, " m", "Mục tiêu cao hơn mặt đất bao nhiêu")

        self.pick_btn.clicked.connect(self._pick_clicked)
        self.undo_btn = QPushButton("Bỏ điểm cuối", self)
        self.undo_btn.clicked.connect(lambda *_: self.remove(len(self.points) - 1))
        self.clear_btn = QPushButton("Làm lại", self)
        self.clear_btn.setToolTip("Bỏ tất cả các điểm")
        self.clear_btn.clicked.connect(self._clear_clicked)
        self.save_btn = QPushButton("Lưu...", self)
        self.save_btn.setToolTip("Các điểm và chỗ khuất ra KML hoặc GeoPackage, kèm vùng nhìn thấy (GeoTIFF).\n"
                                 "Chưa lưu thì vùng nhìn thấy chỉ còn tới khi tắt phần mềm.")
        self.save_btn.clicked.connect(self._save_clicked)
        close_btn = QPushButton("Đóng", self)
        close_btn.clicked.connect(self.close)

        self.post_table = self._table(["Mặt đất", "Nhìn thấy", "Chỉ điểm này thấy", ""])
        self.post_table.setToolTip("Bấm vào một dòng để xem điểm đó trên bản đồ")
        self.hidden_table = self._table(["Diện tích", "Tọa độ (vĩ độ, kinh độ)"])
        self.hidden_table.setToolTip("Những chỗ không điểm nào nhìn thấy, từ lớn đến nhỏ. Bấm để xem trên bản đồ")
        self.post_table.cellClicked.connect(lambda row, *_: self._show_spot(*self.points[row]))
        self.hidden_table.cellClicked.connect(self._hidden_clicked)
        self.tabs = QTabWidget(self.details)
        self.tabs.addTab(self.post_table, "Từng điểm")
        self.tabs.addTab(self.hidden_table, "Chỗ khuất")
        note = QLabel(NOTE, self.details)
        note.setWordWrap(True)
        layout = QVBoxLayout(self.details)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(note)

        main = QVBoxLayout(self)
        row = QHBoxLayout()
        for name, box in (("Tầm:", self.radius_spin), ("Mắt cao:", self.observer_spin), ("Mục tiêu cao:", self.target_spin)):
            row.addWidget(QLabel(name, self))
            row.addWidget(box, 1)
        main.addLayout(row)
        main.addWidget(self.pick_btn)
        main.addWidget(self.message)
        main.addWidget(self.progress_bar)
        main.addWidget(self.details, 1)
        main.addStretch(0)
        row = QHBoxLayout()
        for button in (self.details_btn, self.undo_btn, self.clear_btn):
            row.addWidget(button)
        row.addStretch(1)
        row.addWidget(self.report_btn)
        row.addWidget(self.save_btn)
        row.addWidget(close_btn)
        main.addLayout(row)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)

    def _table(self, headers: list[str]) -> QTableWidget:
        table = QTableWidget(0, len(headers), self.details)
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        return table

    def _say_next(self):
        empty = self.map_canvas is not None and not self.map_canvas.layers()
        self._say("Bản đồ đang trống. Hãy mở ảnh có tọa độ, hoặc bật Ảnh nền trực tuyến trong mục Ảnh vệ tinh, rồi bấm các điểm."
                  if empty else "Bấm lần lượt từng điểm. Sau mỗi điểm, vùng nhìn thấy và chỗ khuất hiện ngay trên bản đồ.")

    def _update(self, *_):
        active = self.clicks is not None and self.clicks.active()
        full = len(self.points) >= posts.MAX_POSTS
        self.pick_btn.setEnabled(self.clicks is not None and not full)
        what = "điểm đứng chân đầu tiên" if not self.points else f"điểm {len(self.points) + 1}"
        self.pick_btn.setText(f"⌖  Đủ {posts.MAX_POSTS} điểm" if full else f"⌖  Hãy bấm {what} trên bản đồ" if active
                              else f"⌖  Chọn {what}")
        self.undo_btn.setEnabled(bool(self.points))
        self.clear_btn.setEnabled(bool(self.points))
        self.save_btn.setEnabled(self.found is not None and not self._running())
        self.report_btn.setEnabled(self.save_btn.isEnabled())
        self.details_btn.setEnabled(self.found is not None or self.details_btn.isChecked())

    # ----------------------------------------------------------------- points
    def _pick_clicked(self, *_):
        """Only ever turns the picking on."""
        self.clicks.start()
        self._update()

    def _radius(self) -> float:
        return self.radius_spin.value() * 1000

    def _map_clicked(self, lon: float, lat: float, *_):
        if (lon, lat) in self.points[-1:]:
            return  # the second click of a double click
        try:
            posts.check([*self.points, (lon, lat)], self._radius())
        except RuntimeError as e:
            self._say(f"{e}. Điểm vừa bấm không được thêm.", wrong=True)
            return
        self.points.append((lon, lat))
        if len(self.points) >= posts.MAX_POSTS:
            self.clicks.stop()
        self._show_points()
        self.compute()

    def remove(self, index: int):
        if not 0 <= index < len(self.points):
            return
        del self.points[index]
        if not self.points:
            self._clear_clicked()
            return
        self._show_points()
        self.compute()

    def _clear_clicked(self, *_):
        self._stop()
        self._waiting = False
        self.points = []
        self._clear_found()
        self._remove_layers()
        self._zoomed = False
        self._say_next()
        self.clicks.start()
        self._update()

    # -------------------------------------------------------------------- run
    def _changed(self, *_):
        if self.points:
            self._again.start()

    def compute(self, *_):
        """What is shown stays until the new result is there. A run is not stopped by the next click: it may be loading the
        heights that the next one needs."""
        if not self.points:
            return
        if self._running():
            self._waiting = True
            return
        self._stop()
        self._waiting = False
        try:
            posts.check(self.points, self._radius())
        except RuntimeError as e:
            self._clear_found()
            self._say(f"{e}. Hãy giảm tầm hoặc bỏ bớt điểm.", wrong=True)
            return
        self._runs += 1
        points = ";".join(f"{lon:.7f},{lat:.7f}" for lon, lat in self.points)
        self._start([f"--points={points}", "--observer", str(self.observer_spin.value()), "--target",
                     str(self.target_spin.value()), "--radius", str(self._radius()), "--name", f"vung_{self._runs}",
                     "--output", self._data.name], "Đang tính vùng nhìn thấy...")

    def _on_finished(self, runner, exit_code: int, crashed: bool):
        if runner is self._runner and self._waiting:
            self._runner = None
            runner.deleteLater()
            self.compute()
            return
        super()._on_finished(runner, exit_code, crashed)
        if runner is self._runner and (crashed or exit_code):
            self._clear_found()  # it is of other points than those on the map

    # ----------------------------------------------------------------- result
    def load(self, path: str):
        self.found = json.loads(Path(path).read_text(encoding="utf-8"))
        self._fill_tables()
        self._show_found()
        self._say(self.headline(), strong=True)
        self._update()

    def headline(self) -> str:
        f = self.found
        many = len(f["posts"]) > 1
        text = (f"<b>{f'{len(self.points)} điểm nhìn' if many else 'Nhìn'} thấy {number(f['percent'])} %</b> của "
                f"{area(f['whole_ha'])} trong tầm")
        text += f", {number(f['twice_percent'])} % từ hai điểm trở lên" if many else ""
        text += f". Còn khuất {area(f['hidden_ha'])}." if f["hidden_ha"] else ". Không còn chỗ khuất."
        useless = [str(i + 1) for i, p in enumerate(f["posts"]) if p["alone_ha"] < 0.05 * p["seen_ha"]] if many else []
        if useless:
            text += f"<br>Điểm {', '.join(useless)} gần như không thấy thêm chỗ nào mà điểm khác chưa thấy."
        return text

    def _clear_found(self):
        self.found = None
        self.post_table.setRowCount(0)
        self.hidden_table.setRowCount(0)
        self._remove_layers("vung")
        self._update()

    def _fill_tables(self):
        self.post_table.setRowCount(len(self.found["posts"]))
        for r, p in enumerate(self.found["posts"]):
            for c, text in enumerate((f"{number(p['ground'])} m", f"{area(p['seen_ha'])} ({number(p['percent'])} %)",
                                      area(p["alone_ha"]))):
                self.post_table.setItem(r, c, QTableWidgetItem(text))
            button = QPushButton("Bỏ", self.post_table)
            button.setAutoDefault(False)
            button.setToolTip(f"Bỏ điểm {r + 1} rồi tính lại")
            button.clicked.connect(lambda *_, row=r: self.remove(row))
            self.post_table.setCellWidget(r, 3, button)
        self.hidden_table.setRowCount(len(self.found["hidden"]))
        for r, h in enumerate(self.found["hidden"]):
            for c, text in enumerate((area(h["ha"]), f"{h['lat']:.5f}, {h['lon']:.5f}")):
                self.hidden_table.setItem(r, c, QTableWidgetItem(text))

    def _hidden_clicked(self, row: int, *_):
        self._show_spot(self.found["hidden"][row]["lon"], self.found["hidden"][row]["lat"])

    def _show_spot(self, lon: float, lat: float):
        if self.map_canvas is not None:
            self._zoom(QgsRectangle(lon - 0.01, lat - 0.01, lon + 0.01, lat + 0.01))
            self.map_canvas.flashGeometries([QgsGeometry.fromPointXY(QgsPointXY(lon, lat))], cd.geographic())

    # ----------------------------------------------------------------- layers
    def _shown_layer(self):
        """Only its extent is used: the circles of all the posts, in WGS 84."""
        if not self.points:
            return None
        west, south, east, north = posts.region_of(self.points, self._radius())
        layer = QgsVectorLayer("Point?crs=EPSG:4326", "", "memory")
        self._features(layer, [([], QgsGeometry.fromPointXY(QgsPointXY(*p))) for p in ((west, south), (east, north))])
        return layer

    def _points_layer(self, kind: str, name: str, rows, color: str, shape: str, size: str):
        """`rows`: (label, lon, lat). They are above the raster, whatever comes first."""
        self._remove_layers(kind)
        layer = QgsVectorLayer("Point?crs=EPSG:4326&field=ten:string", name, "memory")
        self._features(layer, [([label], QgsGeometry.fromPointXY(QgsPointXY(lon, lat))) for label, lon, lat in rows])
        symbol = QgsMarkerSymbol.createSimple({"name": shape, "color": color, "outline_color": "white", "outline_width": "0.5",
                                               "size": size})
        layer.setRenderer(QgsCategorizedSymbolRenderer("", [QgsRendererCategory(None, symbol, name)]))
        self._label(layer, "ten")
        self._put(layer, kind)

    def _show_points(self):
        self._points_layer("diem", "Điểm đứng chân", [(f"Điểm {i + 1}", *p) for i, p in enumerate(self.points)], "#2563eb",
                           "triangle", "5")

    def _show_found(self):
        self._remove_layers("vung")
        layer = QgsRasterLayer(self.found["raster"], "Vùng nhìn thấy", "gdal")
        if not layer.isValid():
            return
        self._paint(layer)
        layer.setCustomProperty(LAYER_PROPERTY, "vung")
        report_sections.attach(layer, self.report_section(layer))
        QgsProject.instance().addMapLayer(layer, False)
        tree = QgsProject.instance().layerTreeRoot()
        nodes = [n for n in tree.children() if getattr(n, "layer", None) and n.layer() is not None
                 and n.layer().customProperty(LAYER_PROPERTY) == "diem"]
        tree.insertLayer(tree.children().index(nodes[0]) + 1 if nodes else 0, layer)
        if not self._zoomed and self.map_canvas is not None:
            self._zoomed = True  # once: later the user has the map where the next point is wanted
            self._zoom(self._shown_layer().extent())

    def _paint(self, layer):
        most = self.found["most"]
        classes = [QgsPalettedRasterRenderer.Class(posts.HIDDEN, QColor(30, 30, 30, 110), "Không điểm nào thấy")]
        for n in range(1, most + 1):
            color = QColor(SEEN[min(n, len(SEEN)) - 1])
            color.setAlpha(140)
            classes.append(QgsPalettedRasterRenderer.Class(posts.HIDDEN + n, color, f"{n} điểm thấy"))
        layer.setRenderer(QgsPalettedRasterRenderer(layer.dataProvider(), 1, classes))

    # ----------------------------------------------------------------- report
    def report_section(self, layer) -> dict:
        f = self.found
        points = next((lyr.id() for lyr in QgsProject.instance().mapLayers().values()
                       if lyr.customProperty(LAYER_PROPERTY) == "diem"), "")
        count = len(self.points)
        text = re.sub("<.*?>", "", self.headline().replace("<br>", " "))
        tables = [{"caption": "Các điểm đứng chân (WGS-84)", "aligns": "cccccc", "widths": [9, 20, 21, 11, 23, 16],
                   "headers": ["Điểm", "Vĩ độ", "Kinh độ", "Mặt đất", "Nhìn thấy", "Chỉ điểm này thấy"],
                   "rows": [[str(i), lat_text(lat), lon_text(lon), f"{number(p['ground'])} m",
                             f"{area(p['seen_ha'])} ({number(p['percent'])}%)", area(p["alone_ha"])]
                            for i, ((lon, lat), p) in enumerate(zip(self.points, f["posts"]), 1)]}]
        if f["hidden"]:
            tables.append({"caption": "Những chỗ khuất lớn nhất (WGS-84)", "aligns": "cccc", "widths": [10, 30, 32, 28],
                           "headers": ["STT", "Vĩ độ", "Kinh độ", "Diện tích"],
                           "rows": [[str(i), lat_text(h["lat"]), lon_text(h["lon"]), area(h["ha"])]
                                    for i, h in enumerate(f["hidden"], 1)]})
        legend = [["#2563eb", "triangle", "Điểm đứng chân"], ["#9a9a9a", "area", "Không điểm nào thấy"]]
        for n in range(1, min(f["most"], len(SEEN)) + 1):
            color = QColor(SEEN[n - 1])
            legend.append([color.lighter(125).name(), "area", f"{n} điểm thấy" if n < len(SEEN) or f["most"] == n else f"Từ {n} điểm thấy"])
        return {"key": SCRIPT, "name": f"{TITLE}: {count} điểm", "heading": "Điểm đứng chân và vùng quan sát",
                "source": "Copernicus DEM (độ cao 30 m)", "tables": tables, "paragraphs": [
                    f"Tính với tầm quan sát {number(self.radius_spin.value(), 1)} km, mắt quan sát cao "
                    f"{number(self.observer_spin.value(), 1)} m và mục tiêu cao {number(self.target_spin.value(), 1)} m so với mặt "
                    f"đất. {text}", NOTE],
                "figures": [{"caption": "Vùng nhìn thấy từ các điểm đứng chân", "title": "Sơ đồ quan sát", "legend": legend,
                             "layers": [layer.id(), points], "extent": list(posts.region_of(self.points, self._radius())),
                             "background": str(Path(self._data.name) / posts.BACKGROUND)}]}

    # ------------------------------------------------------------------- save
    def _save_clicked(self, *_):
        folder = settings().value(f"{SETTINGS_GROUP}/Folder", "") or QDir.home().filePath("Documents")
        path, _ = QFileDialog.getSaveFileName(self, "Lưu các điểm đứng chân", str(Path(folder) / "diem_dung_chan.kml"),
                                              "Google Earth, điện thoại (*.kml);;GeoPackage (*.gpkg)")
        if path:
            self.save(path)

    def save(self, path: str) -> bool:
        rows = [(f"Điểm {i + 1}", *p) for i, p in enumerate(self.points)]
        rows += [(f"Khuất {area(h['ha'])}", h["lon"], h["lat"]) for h in self.found["hidden"]]
        layer = QgsVectorLayer("Point?crs=EPSG:4326&field=ten:string", "diem", "memory")
        self._features(layer, [([label], QgsGeometry.fromPointXY(QgsPointXY(lon, lat))) for label, lon, lat in rows])
        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = "GPKG" if path.lower().endswith(".gpkg") else "KML"
        options.layerName = "diem_dung_chan"
        if options.driverName == "KML":
            options.datasourceOptions = ["NameField=ten"]
        error, text, *_ = QgsVectorFileWriter.writeAsVectorFormatV3(layer, path, QgsCoordinateTransformContext(), options)
        raster = str(Path(path).with_name(Path(path).stem + "_vung_thay.tif"))
        if error == QgsVectorFileWriter.WriterError.NoError:
            try:
                if Path(raster) != Path(self.found["raster"]):
                    shutil.copyfile(self.found["raster"], raster)
                text = ""
            except OSError as e:
                text = str(e)
        if text:
            QMessageBox.warning(self, TITLE, f"Không lưu được: {text}")
            return False
        self.found["raster"] = raster
        self._show_found()  # from the saved file: a project saved now finds it again
        settings().setValue(f"{SETTINGS_GROUP}/Folder", str(Path(path).parent))
        notify_success(TITLE, "Đã lưu các điểm đứng chân", path)
        return True

    def done(self, result: int):
        for key, box in (("Radius", self.radius_spin), ("Observer", self.observer_spin), ("Target", self.target_spin)):
            settings().setValue(f"{SETTINGS_GROUP}/{key}", box.value())
        self._stop()
        self._waiting = False
        if self.clicks is not None:
            self.clicks.close()
        if self.found is None:
            self._remove_layers()
        if self._data is not None:
            if self.found is None:
                self._data.cleanup()
            else:
                keep_folder(self._data)  # the map shows a raster of it
            self._data = None
        super().done(result)
