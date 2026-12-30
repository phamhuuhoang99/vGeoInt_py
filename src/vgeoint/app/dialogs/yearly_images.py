"""Diễn biến khu vực qua nhiều năm: one image a year on the map, shown one after the other, as a video and in Lập báo cáo
tin. Not in the C++ app.

The window of Giám sát biển (region, table, map, small panel) with other inputs; the images are made by
vgeoint.ai.scripts.yearly_images.
"""

from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsCsException, QgsProject, QgsRasterLayer, QgsRectangle
from qgis.PyQt.QtCore import QDate, Qt, QTimer
from qgis.PyQt.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
)

from vgeoint.app.dialogs._feedback import notify_success
from vgeoint.app.dialogs.google_earth_engine import WGS84
from vgeoint.app.dialogs.sea_monitor import DAY_PROPERTY, PASS_PROPERTY, PassPanel, SeaMonitorDialog

FIRST_YEAR = 2016  # yearly_images.FIRST_YEAR
STEP = 1300  # ms of a year when they are played on the map
GRID = 12  # images in a figure of the report
MONTHS = [("Cả năm, chọn ảnh quang mây nhất", "1-12"), ("Tháng 1 – 3", "1-3"), ("Tháng 4 – 6", "4-6"),
          ("Tháng 7 – 9", "7-9"), ("Tháng 10 – 12", "10-12")]
HEADERS = ["Năm", "Ảnh chính", "Quan sát được", "Ghi chú"]
NOTE = ("Mỗi năm một ảnh màu tự nhiên, nét 10 m, cùng một thang màu để so được với nhau: không thấy nhà nhỏ, đường hẹp. Cây và "
        "ruộng đổi màu theo mùa, nên khác nhau giữa hai năm chưa chắc là biến động; muốn so cùng mùa thì chọn một quý. Chỗ mây "
        "che được lấp bằng ảnh khác trong cùng năm. Mỗi năm tải khoảng 15–30 giây, tùy mạng và khu vực.")


class YearPanel(PassPanel):
    def __init__(self, dialog: "YearlyImagesDialog"):
        super().__init__(dialog)
        self.previous_btn.setText("◀ Năm trước")
        self.next_btn.setText("Năm sau ▶")
        self.compare_btn.setToolTip("Kéo thanh trượt giữa năm đầu tiên và năm đang xem")
        self.play_btn = QPushButton("▶ Chạy", self)
        self.play_btn.setToolTip("Hiện lần lượt từng năm trên bản đồ")
        self.play_btn.clicked.connect(dialog.play_clicked)
        self.video_btn = QPushButton("Lưu video...", self)
        self.video_btn.setToolTip("Video của phần bản đồ đang xem")
        self.video_btn.clicked.connect(lambda *_: dialog.save_video(dialog.view()))
        self.report_btn = QPushButton("Báo cáo tin...", self)
        self.report_btn.setToolTip("Hình các năm của phần bản đồ đang xem")
        self.report_btn.clicked.connect(lambda *_: dialog.make_report(dialog.view()))
        row = QHBoxLayout()
        for button in (self.play_btn, self.video_btn, self.report_btn):
            row.addWidget(button)
        self.layout().addLayout(row)


class YearlyImagesDialog(SeaMonitorDialog):
    title, panel_title, icon = "Diễn biến khu vực qua nhiều năm", "Diễn biến nhiều năm", "Date.svg"
    script, settings_group, folder_name = "yearly_images.py", "YearlyImages", "DienBienNhieuNam"
    headers, note, max_side_km = HEADERS, NOTE, 30  # yearly_images.MAX_SIDE
    area_example, default_region = "sân bay Long Thành, Đồng Nai", (106.99, 10.74, 107.08, 10.82)
    result_key = "folder"  # there is no layer of results
    region_title, result_title, run_text = "1. Khu vực", "Ảnh từng năm", "▶ Tải ảnh các năm"
    can_watch, panel_class = False, YearPanel

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._timer = QTimer(self)
        self._timer.setInterval(STEP)
        self._timer.timeout.connect(self._next_year)
        self.video_btn = QPushButton("Lưu video...", self)
        self.video_btn.setAutoDefault(False)
        self.video_btn.setToolTip("Video cả khu vực; muốn một phần thì xem trên bản đồ, phóng to rồi bấm Lưu video ở ô nhỏ")
        self.video_btn.clicked.connect(lambda *_: self.save_video(None))
        self.show_btn.parentWidget().layout().itemAt(1).layout().insertWidget(3, self.video_btn)
        self.report_btn.setToolTip("Hình cả khu vực qua các năm; muốn một phần thì xem trên bản đồ, phóng to rồi bấm ở ô nhỏ")
        self._update_buttons()

    # ----------------------------------------------------------------- inputs
    def _build_time_box(self, dates) -> QGroupBox:
        for i in range(dates.count()):  # the years take their place
            if dates.itemAt(i).widget() is not None:
                dates.itemAt(i).widget().hide()
        this_year = QDate.currentDate().year()
        self.first_spin, self.last_spin = QSpinBox(self), QSpinBox(self)
        for spin in (self.first_spin, self.last_spin):
            spin.setRange(FIRST_YEAR, this_year)
            spin.valueChanged.connect(self._years_changed)
        self.first_spin.setToolTip(f"Ảnh miễn phí nét 10 m có từ năm {FIRST_YEAR}")
        row = QHBoxLayout()
        row.addWidget(self.first_spin)
        row.addWidget(QLabel("đến", self))
        row.addWidget(self.last_spin)
        row.addStretch(1)
        self.months_combo = QComboBox(self)
        for text, months in MONTHS:
            self.months_combo.addItem(text, months)
        self.max_spin = QSpinBox(self)
        self.max_spin.setRange(1, 6)
        self.max_spin.setSuffix(" ảnh")
        self.max_spin.setToolTip("Chỗ mây che trên ảnh quang nhất được lấp bằng các ảnh kế tiếp trong năm. Chọn 1 để không ghép.")
        box = QGroupBox("2. Thời gian", self)
        form = QFormLayout(box)
        form.addRow("Từ năm:", row)
        form.addRow("Trong năm:", self.months_combo)
        form.addRow("Ghép mỗi năm tối đa:", self.max_spin)
        return box

    def _years_changed(self, *_):
        self.start_date.setDate(QDate(self.first_spin.value(), 1, 1))
        self.end_date.setDate(min(QDate(self.last_spin.value(), 12, 31), QDate.currentDate()))

    def _load_options(self, value):
        self.max_spin.setValue(int(value("MaxPasses", 4)))
        self.first_spin.setValue(int(value("FirstYear", FIRST_YEAR)))
        self.last_spin.setValue(int(value("LastYear", QDate.currentDate().year())))
        self.months_combo.setCurrentIndex(max(0, self.months_combo.findData(value("Months", "1-12"))))
        self._years_changed()

    def _options(self) -> list[tuple]:
        return [("FirstYear", self.first_spin.value()), ("LastYear", self.last_spin.value()),
                ("Months", self.months_combo.currentData())]

    def _option_problem(self) -> str:
        return "" if self.first_spin.value() < self.last_spin.value() else "Hãy chọn ít nhất 2 năm."

    def _script_options(self) -> list[str]:
        return ["--months", self.months_combo.currentData(), f"--area={self.area_edit.text().strip()}"]

    # ---------------------------------------------------------------- results
    @staticmethod
    def pass_row(p: dict) -> list[str]:
        if p["reason"]:
            return [str(p["year"]), "–", "–", "Không có ảnh: " + p["reason"]]
        note = "; ".join(f"lấp mây {f['percent']:g}%".replace(".", ",") + f" bằng ảnh {f['date']}" for f in p["filled"])
        return [str(p["year"]), p["time"].split()[0], f"{p['visible']}%", note[:1].upper() + note[1:]]

    def panel_text(self, p: dict) -> str:
        return f"<b>{p['year']}</b> · ảnh ngày {p['time'].split()[0]} · quan sát được {p['visible']}%"

    def years(self) -> list[dict]:
        return [p for p in self.summary["passes"] if p["picture"]] if self.summary else []

    def load_summary(self, path: str) -> bool:
        self._stop_playing()
        loaded = super().load_summary(path)
        if loaded:
            years, total = self.years(), len(self.summary["passes"])
            self.status_label.setText(f"Có ảnh của {len(years)}/{total} năm")
            if self.summary["area"]:
                self.area_edit.setText(self.summary["area"])
            self._update_panel()
            self.table.resizeRowsToContents()  # the notes may take several lines
        return loaded

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.table.resizeRowsToContents()

    def _on_finished(self, exit_code: int, crashed: bool):
        super()._on_finished(exit_code, crashed)
        if self.summary is not None and self.map_canvas is not None:
            self._show_clicked()  # at once: there is nothing to read in the table first

    def _update_buttons(self, *_):
        super()._update_buttons()
        usable = len(self.years()) > 1 and not self._running()
        self.report_btn.setEnabled(usable)
        if hasattr(self, "video_btn"):
            self.video_btn.setEnabled(usable)
        self._update_panel()

    def _update_panel(self):
        super()._update_panel()
        if self.panel is None:
            return
        # Nothing to play, save or report until the images are there; and first stop the years that are played
        usable = len(self.years()) > 1 and not self._running()
        self.panel.play_btn.setEnabled(usable)
        for button in (self.panel.video_btn, self.panel.report_btn):
            button.setEnabled(usable and not self._timer.isActive())

    # -------------------------------------------------------------------- map
    def add_pass(self, p: dict) -> tuple[QgsRasterLayer] | None:
        """The image of the year. All the years are in one group, the last one on top."""
        project = QgsProject.instance()
        for q in self.years():
            key = f"{self.summary['folder']}|{q['index']}"
            if any(lyr.customProperty(PASS_PROPERTY) == key for lyr in project.mapLayers().values()):
                continue
            image = QgsRasterLayer(q["picture"], f"{q['year']} – Sentinel-2 {q['time']}", "gdal")
            if image.isValid():
                image.setCustomProperty(PASS_PROPERTY, key)
                self.add_to_day(q, image)
        key = f"{self.summary['folder']}|{p['index']}"
        found = next((lyr for lyr in project.mapLayers().values() if lyr.customProperty(PASS_PROPERTY) == key), None)
        if found is None:
            QMessageBox.warning(self, self.title, "Không mở được ảnh của năm này (file đã bị xóa hoặc di chuyển?).")
            return None
        return (found,)

    def add_to_day(self, p: dict, layer):
        project = QgsProject.instance()
        root, key = project.layerTreeRoot(), f"{self.settings_group}|{self.summary['folder']}"
        group = next((g for g in root.findGroups(True) if g.customProperty(DAY_PROPERTY) == key), None)
        if group is None:
            years = self.years()
            name = f"{years[0]['year']}–{years[-1]['year']} – {self.area_edit.text().strip() or self.panel_title}"
            group = root.insertGroup(0, name)
            group.setCustomProperty(DAY_PROPERTY, key)
        project.addMapLayer(layer, False)
        group.insertLayer(0, layer).setExpanded(False)

    def _go_to(self, image):
        """Only from elsewhere: a place that was zoomed in stays in view from year to year."""
        try:
            transform = QgsCoordinateTransform(image.crs(), self.map_canvas.mapSettings().destinationCrs(), QgsProject.instance())
            place = transform.transformBoundingBox(image.extent())
        except QgsCsException:
            place = QgsRectangle()
        if self._shown_row < 0 or not place.intersects(self.map_canvas.extent()):
            super()._go_to(image)

    def play_clicked(self, *_):
        if self._timer.isActive():
            self._stop_playing()
            return
        if len(self._shown_rows()) > 1:
            self._timer.start()
            self.panel.play_btn.setText("Dừng")
            self._update_panel()
            self._next_year()

    def _stop_playing(self):
        self._timer.stop()
        if self.panel is not None:
            self.panel.play_btn.setText("▶ Chạy")
            self._update_panel()

    def _next_year(self, *_):
        if self.map_canvas.isDrawing():  # a slow map: each year is seen
            return
        rows = self._shown_rows()
        if len(rows) < 2:
            self._stop_playing()
            return
        self.table.selectRow(next((r for r in rows if r > self._shown_row), rows[0]))
        if self._show_pass():
            self._update_panel()
        else:
            self._stop_playing()

    def expand(self, *_):
        self._stop_playing()
        super().expand()

    # ----------------------------------------------------------- video, report
    def view(self) -> QgsRectangle | None:
        """What the map shows, in WGS 84; None (the whole region) when the map shows another place."""
        settings, region = self.map_canvas.mapSettings(), self._region()
        try:
            seen = QgsCoordinateTransform(settings.destinationCrs(), WGS84, QgsProject.instance()).transformBoundingBox(
                settings.visibleExtent())
        except QgsCsException:
            return None
        part = seen.intersect(region)
        return None if part.isEmpty() else part

    def _region(self) -> QgsRectangle:
        """Of the result: the inputs may have been changed since."""
        return QgsRectangle(*(float(v) for v in self.summary["region"].split(",")))

    def save_video(self, view: QgsRectangle | None):
        from vgeoint.app import yearly_video

        self._stop_playing()
        years = self.years()
        path, _ = QFileDialog.getSaveFileName(self.window_of_map(), "Lưu video",
                                              f"dien_bien_{years[0]['year']}_{years[-1]['year']}.mp4", "Video MP4 (*.mp4)")
        if not path:
            return
        crs = QgsCoordinateReferenceSystem("EPSG:3857")
        extent = QgsCoordinateTransform(WGS84, crs, QgsProject.instance()).transformBoundingBox(view or self._region())
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            name = self.area_edit.text().strip()
            yearly_video.write_video(path, [yearly_video.frame_of(p, name, extent, crs) for p in years])
        except OSError as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self.window_of_map(), self.title, f"Không lưu được video: {e}")
            return
        QApplication.restoreOverrideCursor()
        notify_success(self.title, f"Đã lưu video {len(years)} năm", path)

    def window_of_map(self):
        return self if self.isVisible() or self.parentWidget() is None else self.parentWidget()

    def section(self, view: QgsRectangle | None) -> dict:
        years, box = self.years(), view or self._region()
        name = self.area_edit.text().strip()
        first, last = years[0], years[-1]
        missing = [str(p["year"]) for p in self.summary["passes"] if not p["picture"]]
        paragraphs = [f"Mỗi năm chọn một ảnh ít mây, từ năm {first['year']} đến năm {last['year']}, cùng phạm vi, cùng tỉ lệ và cùng "
                      "thang màu, để đối chiếu bằng mắt. Màu của cây và ruộng thay đổi theo mùa."]
        if missing:
            paragraphs.append(f"Không có ảnh dùng được của năm {', '.join(missing)}.")
        figures = []
        for i in range(0, len(years), GRID):
            part = years[i:i + GRID]
            figures.append({"caption": f"Ảnh Sentinel-2 từ năm {part[0]['year']} đến năm {part[-1]['year']}"
                            if len(part) > 1 else f"Ảnh Sentinel-2 năm {part[0]['year']}",
                            "grid": [[f"{p['year']} ({p['time'].split()[0]})", p["picture"]] for p in part],
                            "extent": [box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()]})
        return {"key": f"yearly|{self.summary['folder']}", "name": f"Diễn biến các năm {first['year']}–{last['year']}"
                + (f": {name}" if name else ""), "heading": "Diễn biến qua các năm", "source": self.sources["Sentinel-2"],
                "paragraphs": paragraphs, "figures": figures,
                "tables": [{"caption": "Ảnh sử dụng của từng năm", "headers": HEADERS,
                            "rows": [self.pass_row(p) for p in self.summary["passes"]], "widths": [12, 20, 18, 50], "aligns": "cccl"}]}

    def make_report(self, view: QgsRectangle | None):
        from vgeoint.app.dialogs.intel_report import open_section_report
        from vgeoint.app.report_sections import Section

        self._stop_playing()
        section = Section(**self.section(view))
        self.report_dialog = open_section_report(self.parentWidget(), self.map_canvas, [section.key], "yearly", [section])
        self.report_dialog.area_edit.setText(self.area_edit.text().strip())

    def _report_clicked(self, *_):
        self.make_report(None)

    def done(self, result: int):
        self._stop_playing()
        super().done(result)
