"""Search the catalog by area, country or region and show the results on a map (MainWidget.cpp, with a page of its own: one
search form and one button, the C++ had three)."""

import logging
from pathlib import Path

from qgis.core import (
    QgsExpression,
    QgsFillSymbol,
    QgsGeometry,
    QgsPalLayerSettings,
    QgsRasterLayer,
    QgsRectangle,
    QgsSimpleFillSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
    QgsVectorLayerCache,
    QgsVectorLayerSimpleLabeling,
)
from qgis.gui import (
    QgsAttributeTableFilterModel,
    QgsAttributeTableModel,
    QgsMapCanvas,
    QgsMapToolExtent,
    QgsMapToolPan,
    QgsMapToolZoom,
)
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QDate, Qt
from qgis.PyQt.QtGui import QColor, QCursor, QIcon, QPixmap
from qgis.PyQt.QtWidgets import QApplication, QCompleter, QGridLayout, QSizePolicy, QWidget

from vgeoint.catalog import context, file_store
from vgeoint.catalog.app_opener import AppOpener
from vgeoint.catalog.explorer import show_in_explorer
from vgeoint.catalog.models import LibraryModel
from vgeoint.catalog.preview import ImagePreview
from vgeoint.common.defines import CATALOG_NAME
from vgeoint.common.paths import CATALOG_DATA_DIR
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import app_settings

log = logging.getLogger(__name__)
Ui_MainWidget = load_ui_class("catalog", "MainWidget")

RASTER_BG = CATALOG_DATA_DIR / "Data.ras"
VECTOR_BG = CATALOG_DATA_DIR / "Data.shp"
# Field of the result layer: its title in the table. The number is the one on the map
COLUMNS = {"id": "Số", "ten": "Tên ảnh", "datetime": "Ngày tạo", "coordinatesystem": "Hệ tọa độ", "name": "Thư viện"}


def _g10(value: float) -> str:
    return f"{value:.10g}"


def _fill_symbol(stroke_width: float, stroke_color: QColor) -> QgsFillSymbol:
    layer = QgsSimpleFillSymbolLayer()
    layer.setBrushStyle(Qt.BrushStyle.NoBrush)
    layer.setStrokeWidth(stroke_width)
    layer.setStrokeColor(stroke_color)
    return QgsFillSymbol([layer])


class MainWidget(QWidget, Ui_MainWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)

        db = context.database(self)
        if not db.isOpen():
            log.error("Connect to database failed. %s", db.lastError().text())
        self.db = db
        self.lib_model = LibraryModel(db)
        self.libraries = []
        self.background_raster: QgsRasterLayer | None = None
        self.background_vector: QgsVectorLayer | None = None
        self.result_layer: QgsVectorLayer | None = None
        self.layer_cache = self.attribute_table_model = self.table_filter_model = None

        self.create_map_canvas()
        self.init_controls()
        self.load_map_background()
        self.create_connections()
        self.refresh()
        self._record_changed()

    # ------------------------------------------------------------ settings
    _SPLITTERS = (("searchSplitter", "SearchSplitter"), ("resultSplitter", "ResultSplitter"),
                  ("previewSplitter", "PreviewSplitter"))

    def restore_settings(self):
        s = app_settings(CATALOG_NAME)
        for attr, key in self._SPLITTERS:
            splitter = getattr(self, attr)
            for suffix, restore in (("Geometry", splitter.restoreGeometry), ("State", splitter.restoreState)):
                value = s.value(f"{key}/{suffix}")
                if value is not None:
                    restore(value)

    def save_settings(self):
        s = app_settings(CATALOG_NAME)
        for attr, key in self._SPLITTERS:
            splitter = getattr(self, attr)
            s.setValue(f"{key}/Geometry", splitter.saveGeometry())
            s.setValue(f"{key}/State", splitter.saveState())
        s.setValue("MapBackgroundType", 1 if self.backgroundCbx.currentIndex() == 0 else 0)

    def shutdown(self):
        """Before the window closes."""
        self.preview.shutdown()

    def refresh(self):
        """Cập nhật các thư viện hiện hành."""
        chosen = self.librariesCbx.currentData()
        self.libraries = self.lib_model.get_all()
        self.librariesCbx.clear()
        self.librariesCbx.addItem(QIcon(":/myicon/Library.svg"), "Tất cả thư viện", None)
        for lib in self.libraries:
            self.librariesCbx.addItem(QIcon(":/myicon/Library.svg"), lib.name, lib.id)
        self.librariesCbx.setCurrentIndex(max(0, self.librariesCbx.findData(chosen)))
        no_library = "Chưa có thư viện nào. Mở trang Thư viện để thêm và quét ảnh."
        if not self.libraries:
            self._say(no_library)
        elif self.messageLbl.text() == no_library:
            self._say("")

    # -------------------------------------------------------------- canvas
    def create_map_canvas(self):
        self.map_canvas = QgsMapCanvas(self.mapViewWidget)
        self.map_canvas.setCanvasColor(QColor(Qt.GlobalColor.black))
        layout = QGridLayout(self.mapViewWidget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.map_canvas)

    def init_controls(self):
        self.searchSplitter.setStretchFactor(1, 1)
        self.resultSplitter.setStretchFactor(0, 3)
        self.resultSplitter.setStretchFactor(1, 2)
        self.searchSplitter.setSizes([290, 900])
        self.resultSplitter.setSizes([420, 260])
        self.previewSplitter.setStretchFactor(0, 1)
        self.previewSplitter.setSizes([640, 280])
        self.previewSplitter.setCollapsible(0, False)
        self.preview = ImagePreview(self.previewWidget)
        layout = QGridLayout(self.previewWidget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.preview)
        self.app_opener = AppOpener(self)
        self.app_opener.said.connect(self._say)
        self.toDateEdt.setDate(QDate.currentDate())
        self.fromDateEdt.setDate(QDate.currentDate().addYears(-1))
        self._dates_wanted(False)
        for name in ("Ảnh vệ tinh", "Ranh giới các nước"):
            self.backgroundCbx.addItem(name)
        # 209 countries: type a part of the name
        self.countryCbx.setEditable(True)
        self.countryCbx.setInsertPolicy(self.countryCbx.InsertPolicy.NoInsert)
        completer = self.countryCbx.completer()
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)

    def create_connections(self):
        self.map_tool_extent = QgsMapToolExtent(self.map_canvas)
        self.map_tool_extent.extentChanged.connect(self._area_drawn)
        self.drawOnCanvasBtn.clicked.connect(self._draw_on_canvas)
        self.currentViewBtn.clicked.connect(self._search_current_view)
        self.clearExtentBtn.clicked.connect(self._clear_extent)
        for edit in (*self._extent_edits(), self.nameLedr):
            edit.returnPressed.connect(self.search)
        self.dateChk.toggled.connect(self._dates_wanted)
        for page, button in enumerate((self.areaModeBtn, self.countryModeBtn, self.regionModeBtn)):
            button.clicked.connect(lambda *_, p=page: self.set_mode(p))

        self.zoom_in_tool = QgsMapToolZoom(self.map_canvas, False)
        self.zoom_out_tool = QgsMapToolZoom(self.map_canvas, True)
        self.pan_tool = QgsMapToolPan(self.map_canvas)
        self.zoomInBtn.clicked.connect(lambda *_: self._set_tool(self.zoom_in_tool, ":/myicon/ZoomIn.svg"))
        self.zoomOutBtn.clicked.connect(lambda *_: self._set_tool(self.zoom_out_tool, ":/myicon/ZoomOut.svg"))
        self.panMapBtn.clicked.connect(lambda *_: self._set_tool(self.pan_tool))
        self.zoomFullExtentBtn.clicked.connect(self.map_canvas.zoomToFullExtent)
        self.map_canvas.mapToolSet.connect(self._tool_changed)
        self.map_canvas.setMapTool(self.pan_tool)
        self.backgroundCbx.currentIndexChanged.connect(self._background_changed)

        self.searchBtn.clicked.connect(self.search)
        self.geoDataRecTbv.doubleClicked.connect(self.view_rec_in_map_view)
        self.gotoRecInMapViewBtn.clicked.connect(self.view_rec_in_map_view)
        self.openInAppBtn.clicked.connect(self.open_rec_in_app)
        self.showRecInExplorerBtn.clicked.connect(self.show_rec_in_explorer)
        self.copyRecAsTextBtn.clicked.connect(self.copy_rec_as_text)
        self.clearRecSelectionBtn.clicked.connect(self.clear_rec_selection)

    def _set_tool(self, tool, cursor_icon: str = ""):
        self.map_canvas.setMapTool(tool)
        if cursor_icon:
            self.map_canvas.setCursor(QCursor(QPixmap(cursor_icon)))
        self._tool_changed(tool)  # no signal when it was already in use, but the click let its button up

    def _tool_changed(self, tool=None, *_):
        """The button of the tool in use stays down."""
        for button, its_tool in ((self.zoomInBtn, self.zoom_in_tool), (self.zoomOutBtn, self.zoom_out_tool),
                                 (self.panMapBtn, self.pan_tool), (self.drawOnCanvasBtn, self.map_tool_extent)):
            button.setChecked(tool is its_tool)

    def _say(self, text: str):
        self.messageLbl.setText(text)

    def set_mode(self, page: int):
        """0: an area, 1: a country, 2: a region."""
        (self.areaModeBtn, self.countryModeBtn, self.regionModeBtn)[page].setChecked(True)
        self.modeStack.setCurrentIndex(page)
        for i in range(self.modeStack.count()):  # as high as the page shown, not as the highest one
            self.modeStack.widget(i).setSizePolicy(
                QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred if i == page else QSizePolicy.Policy.Ignored)
        self._say("")
        if page and self.map_canvas.mapTool() is self.map_tool_extent:
            self.map_canvas.setMapTool(self.pan_tool)

    def _dates_wanted(self, wanted: bool, *_):
        self.fromDateEdt.setEnabled(wanted)
        self.toDateEdt.setEnabled(wanted)

    def _extent_edits(self):
        return self.topValueLedr, self.bottomValueLedr, self.leftValueLedr, self.rightValueLedr

    def _draw_on_canvas(self, *_):
        self._clear_extent_edits()
        self._set_tool(self.map_tool_extent)
        self._say("Kéo chuột trên bản đồ để vẽ vùng tìm kiếm.")

    def _area_drawn(self, extent: QgsRectangle, *_):
        if extent.isNull() or extent.isEmpty():  # a click, not a drag
            return
        self.set_area_searching(extent)
        self.search()

    def _search_current_view(self, *_):
        self.set_area_searching(self.map_canvas.extent())
        self.search()

    def _clear_extent_edits(self):
        for edit in self._extent_edits():
            edit.clear()

    def _clear_extent(self, *_):
        self._clear_extent_edits()
        self._say("")
        tool = self.map_canvas.mapTool()
        if tool is not None:
            self.map_canvas.setMapTool(tool, True)

    def _busy(self, fn):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            fn()
        finally:
            QApplication.restoreOverrideCursor()

    def set_area_searching(self, extent: QgsRectangle):
        self.topValueLedr.setText(_g10(extent.yMaximum()))
        self.bottomValueLedr.setText(_g10(extent.yMinimum()))
        self.rightValueLedr.setText(_g10(extent.xMaximum()))
        self.leftValueLedr.setText(_g10(extent.xMinimum()))

    # ---------------------------------------------------------- background
    def _background_changed(self, *_):
        if self.backgroundCbx.currentIndex() == 0:
            self.view_raster_map_background()
        else:
            self.view_vector_map_background()

    def _set_background(self, layer, color):
        self.map_canvas.setCanvasColor(QColor(color))
        self.map_canvas.setLayers([lyr for lyr in (self.result_layer, layer) if lyr is not None])

    def view_raster_map_background(self):
        self._set_background(self.background_raster, Qt.GlobalColor.black)

    def view_vector_map_background(self):
        self._set_background(self.background_vector, Qt.GlobalColor.white)

    def load_map_background(self):
        self.background_raster = QgsRasterLayer(str(RASTER_BG))
        if not self.background_raster.isValid():
            log.error("Cannot load raster background %s", RASTER_BG)
            self.background_raster = None

        self.background_vector = QgsVectorLayer(str(VECTOR_BG))
        if self.background_vector.isValid():
            # Set style cho nền bản đồ
            self.background_vector.setRenderer(QgsSingleSymbolRenderer(_fill_symbol(0.4, QColor(32, 166, 179))))
            # Set label hiển thị
            pal = QgsPalLayerSettings()
            pal.fieldName = "NAME"
            self.background_vector.setLabeling(QgsVectorLayerSimpleLabeling(pal))
            self.background_vector.setLabelsEnabled(True)
            # Lấy dữ liệu quốc gia và khu vực
            for cbx, field in ((self.countryCbx, 0), (self.regionCbx, 2)):
                for value in sorted(str(v) for v in self.background_vector.uniqueValues(field)):
                    cbx.addItem(value)
        else:
            log.error("Cannot load vector background %s", VECTOR_BG)
            self.background_vector = None

        if int(app_settings(CATALOG_NAME).value("MapBackgroundType", 1)) == 1:
            self.view_raster_map_background()
        else:
            self.backgroundCbx.setCurrentIndex(1)
            self.view_vector_map_background()
        self.map_canvas.zoomToFullExtent()

    # -------------------------------------------------------------- search
    def search(self, *_):
        self._say("")
        self._busy((self.search_by_area, self.search_by_country, self.search_by_region)[self.modeStack.currentIndex()])

    def _search(self, place: QgsGeometry | None):
        """None: anywhere, by the name or the date only."""
        if not self.libraries:
            self.refresh()  # tells how to begin
            return
        inside = not self.intersectsChk.isChecked()
        since = until = ""
        if self.dateChk.isChecked():
            since, until = (e.date().toString("yyyy-MM-dd") for e in (self.fromDateEdt, self.toDateEdt))
            if since > until:
                self._say("Ngày chưa đúng: “Từ” phải trước “đến”.")
                return
        self.show_result(file_store.search(self.db, place, inside, self.librariesCbx.currentData(),
                                           self.nameLedr.text(), since, until))
        if place is None:
            self._show_extent(self.result_layer.extent(), 1.2)
        if not self.result_layer.featureCount():
            hint = " Thử bật “Lấy cả ảnh chỉ nằm một phần trong vùng”." if inside and place is not None else ""
            if self.nameLedr.text().strip() or since:
                hint = " Thử bớt điều kiện tên hoặc ngày."
            self._say(f"Không tìm thấy ảnh nào.{hint}")

    def search_by_area(self):
        texts = [e.text().strip().replace(",", ".") for e in self._extent_edits()]
        if not any(texts):
            if self.nameLedr.text().strip() or self.dateChk.isChecked():
                self._search(None)
                return
            self._say("Chưa có vùng tìm kiếm: bấm “Vẽ vùng trên bản đồ” hoặc “Tìm trong khung đang xem”, "
                      "hoặc nhập tên ảnh, ngày.")
            return
        try:
            top, bottom, left, right = map(float, texts)
        except ValueError:
            self._say("Tọa độ vùng chưa đủ hoặc không phải là số.")
            return
        if top <= bottom or right <= left:
            self._say("Vùng chưa đúng: Bắc phải lớn hơn Nam, Đông phải lớn hơn Tây.")
            return
        self._search(QgsGeometry.fromRect(QgsRectangle(left, bottom, right, top)))

    def _search_boundary(self, field: str, cbx, what: str):
        """The borders are those of the background map, from which the lists were filled."""
        index = cbx.findText(cbx.currentText().strip(), Qt.MatchFlag.MatchFixedString)
        if index < 0:
            self._say(f"Không có {what} “{cbx.currentText().strip()}” trong danh sách.")
            return
        cbx.setCurrentIndex(index)
        expression = QgsExpression.createFieldEqualityExpression(field, cbx.itemText(index))
        parts = [f.geometry() for f in self.background_vector.getFeatures(expression)] if self.background_vector else []
        self._search(QgsGeometry.unaryUnion(parts) if parts else QgsGeometry())

    def search_by_country(self):
        self._search_boundary("NAME", self.countryCbx, "quốc gia")

    def search_by_region(self):
        self._search_boundary("REGION", self.regionCbx, "khu vực")

    def show_result(self, result: QgsVectorLayer):
        """One layer for all searches, with new records each time: the table keeps the selection of its first layer,
        so a layer per search left it on a deleted one (a crash, and no selection from the second search on)."""
        layer = self.result_layer
        if layer is None:
            layer = self.result_layer = result
            self.set_default_style(layer)
        else:
            layer.removeSelection()
            layer.dataProvider().truncate()
            layer.dataProvider().addFeatures(list(result.getFeatures()))
            layer.updateExtents()
            layer.triggerRepaint()
        self.set_rec_table(layer)
        # Hiển thị trên map canvas: kết quả luôn ở trên cùng, nền ở dưới
        layers = self.map_canvas.layers()
        if layer not in layers:
            self.map_canvas.setLayers([layer, *layers])
        self.countLbl.setText(f"Kết quả: {layer.featureCount()} ảnh")
        self._record_changed()

    def set_default_style(self, layer: QgsVectorLayer):
        layer.setRenderer(QgsSingleSymbolRenderer(_fill_symbol(0.2, QColor(Qt.GlobalColor.red))))
        pal = QgsPalLayerSettings()
        pal.fieldName = "ID"
        fmt = pal.format()
        fmt.setColor(QColor(Qt.GlobalColor.green))
        pal.setFormat(fmt)
        layer.setLabeling(QgsVectorLayerSimpleLabeling(pal))
        layer.setLabelsEnabled(True)

    def set_rec_table(self, layer: QgsVectorLayer):
        fields = layer.fields()
        for name, title in COLUMNS.items():
            layer.setFieldAlias(fields.lookupField(name), title)
        # Hiển thị lên bảng kết quả
        table = self.geoDataRecTbv
        for old in (self.table_filter_model, self.attribute_table_model, self.layer_cache):
            if old is not None:
                sip.delete(old)
        self.layer_cache = QgsVectorLayerCache(layer, 2000, table)
        self.attribute_table_model = QgsAttributeTableModel(self.layer_cache, table)
        self.attribute_table_model.loadLayer()
        self.table_filter_model = QgsAttributeTableFilterModel(self.map_canvas, self.attribute_table_model, table)
        # The view keeps its own selection manager bound to the layer selection (the C++ created one
        # explicitly; that class is not exposed in PyQGIS 4).
        table.setModel(self.table_filter_model)
        for i in range(fields.count()):
            table.setColumnHidden(i, fields[i].name() not in COLUMNS)
        table.selectionModel().currentRowChanged.connect(self._row_chosen)
        table.resizeColumnsToContents()
        table.horizontalHeader().setStretchLastSection(True)

    # ------------------------------------------------------------- records
    def _record(self, field: str) -> str:
        """Of the current row; "" without one."""
        index = self.geoDataRecTbv.currentIndex()
        if self.result_layer is None or not index.isValid():
            return ""
        column = self.result_layer.fields().lookupField(field)
        return str(index.model().data(index.siblingAtColumn(column), Qt.ItemDataRole.DisplayRole) or "")

    def _row_chosen(self, current, *_):
        """A click anywhere in a row chooses it; the attribute table of QGIS wants the row number clicked."""
        if current.isValid():
            self.geoDataRecTbv.selectRow(current.row())
        self._record_changed()

    def _record_changed(self, *_):
        path = self._record("filename")
        for button in (self.gotoRecInMapViewBtn, self.openInAppBtn, self.showRecInExplorerBtn, self.copyRecAsTextBtn,
                       self.clearRecSelectionBtn):
            button.setEnabled(bool(path))
        self.preview.show_file(path)
        self.pathLbl.setText(path)
        self.pathLbl.setToolTip(path and f"{path}\nTọa độ khung: {self._record('extent')}")

    def view_rec_in_map_view(self, *_):
        layer = self.result_layer
        index = self.geoDataRecTbv.currentIndex()
        if layer is None or not index.isValid():
            return
        self.geoDataRecTbv.selectRow(index.row())
        self.geoDataRecTbv.setCurrentIndex(index)
        extent = QgsRectangle()
        extent.setNull()
        for fid in layer.selectedFeatureIds():
            geometry = layer.getFeature(fid).geometry()
            if not geometry.isNull():
                extent.combineExtentWith(geometry.boundingBox())
        self._show_extent(extent, 1.5)
        if extent.isNull():
            self._say("Không rõ vị trí của ảnh này trên bản đồ.")
        self.geoDataRecTbv.setFocus()

    def _show_extent(self, extent: QgsRectangle, scale: float):
        """With some ground around it."""
        if not extent.isNull():
            extent = QgsRectangle(extent)
            extent.scale(scale)
            self.map_canvas.setExtent(extent)
            self.map_canvas.refresh()

    def _existing_file(self) -> str:
        """Of the current row; "" without one, or when the file is gone (which is told)."""
        path = self._record("filename")
        gone = path and not Path(path).exists()
        self._say(f"Ảnh không còn ở chỗ cũ: {path}" if gone else "")
        return "" if gone else path

    def open_rec_in_app(self, *_):
        path = self._existing_file()
        if path:
            self.app_opener.open(path)

    def show_rec_in_explorer(self, *_):
        path = self._existing_file()
        if path:
            show_in_explorer(path)

    def copy_rec_as_text(self, *_):
        path = self._record("filename")
        if path:
            QApplication.clipboard().setText(path)
            self._say("Đã sao chép đường dẫn.")

    def clear_rec_selection(self, *_):
        if self.result_layer is not None:
            self.result_layer.removeSelection()
            self.geoDataRecTbv.selectionModel().clearCurrentIndex()
