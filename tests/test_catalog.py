"""vGeoCatalog: reading the images, the models, the scanner, the searches and the windows."""

import pytest
from osgeo import gdal

from tests.conftest import make_raster


@pytest.fixture
def catalog(qgis_app, monkeypatch, tmp_path):
    """vGeoCatalog with a new file; returns the open connection."""
    from vgeoint.catalog import context

    monkeypatch.setenv("VGEOINT_DB_PATH", str(tmp_path / "thư mục mới" / "kho.sqlite"))
    context.reset()
    yield context.database()
    context.reset()


@pytest.fixture
def data_dir(tmp_path):
    """Two georeferenced rasters in Vietnam (UTM 48N), one non-georeferenced PNG, one nested folder."""
    d = tmp_path / "anh v'tinh"  # apostrophe: broke the C++ string-built SQL
    (d / "sub").mkdir(parents=True)
    make_raster(d / "a.tif", seed=1)
    make_raster(d / "sub" / "b.tif", seed=2)
    png = gdal.GetDriverByName("PNG").CreateCopy(str(d / "photo.png"), gdal.GetDriverByName("MEM").Create("", 8, 8, 1))
    png = None
    return d


def test_geo_info_reader(qgis_app, data_dir):
    from vgeoint.catalog.geo_info_reader import GeoInfoReader

    r = GeoInfoReader(str(data_dir / "a.tif"))
    r.exec()
    assert r.is_geo_data() and r.srid == 32648
    assert r.extent_str == "(500000, 2299520) (500640, 2300000)"
    assert r.geom_wkt.startswith("POLYGON((500000 2299520, 500000 2300000")

    r.set_file_name(str(data_dir / "photo.png"))
    r.exec()
    assert not r.is_geo_data()


def test_reader_keeps_existing_aux_xml(qgis_app, data_dir):
    from vgeoint.catalog.geo_info_reader import GeoInfoReader

    # the coordinates of a.png are only in a.png.aux.xml
    gdal.Translate(str(data_dir / "a.png"), str(data_dir / "a.tif"), format="PNG", outputType=gdal.GDT_Byte,
                   bandList=[1])
    (data_dir / "v.geojson").write_text(
        '{"type": "Feature", "properties": {}, "geometry": {"type": "Point", "coordinates": [105, 21]}}')
    (data_dir / "v.geojson.aux.xml").write_text("<PAMDataset/>")
    for name, kept in (("a.png", "<GeoTransform>"), ("v.geojson", "<PAMDataset")):
        aux = data_dir / f"{name}.aux.xml"
        assert kept in aux.read_text()
        for _ in range(2):  # the second scan still finds the coordinates
            r = GeoInfoReader(str(data_dir / name))
            r.exec()
            assert r.is_geo_data(), name
        assert kept in aux.read_text()  # QGIS may add statistics to it

    # one made while reading is still removed
    r = GeoInfoReader(str(data_dir / "photo.png"))
    r.exec()
    assert not (data_dir / "photo.png.aux.xml").exists()


def test_models_with_quotes(catalog):
    from vgeoint.catalog.models import Directory, DirectoryModel, Library, LibraryModel

    libs = LibraryModel(catalog)
    libs.add_or_update(Library(0, "Thư viện 'Ảnh'", ["TIF", "PNG"]))
    [lib] = libs.get_all()
    assert lib.name == "Thư viện 'Ảnh'" and lib.filters == ["TIF", "PNG"]

    dirs = DirectoryModel(catalog)
    dirs.add_or_update(Directory(0, r"D:\anh v'tinh", True, lib.id))
    dirs.add_or_update(Directory(0, r"D:\anh v'tinh", False, lib.id))  # update, not duplicate
    assert [(d.path, d.enabled) for d in dirs.get_dirs_from_lib(lib)] == [(r"D:\anh v'tinh", False)]

    libs.remove(lib.name)
    assert libs.get_all() == []
    assert dirs.get_dirs_from_lib(lib) == []  # on delete cascade


def _scan(qtbot, catalog, data_dir):
    from vgeoint.catalog import context
    from vgeoint.catalog.models import Directory, DirectoryModel, Library, LibraryModel
    from vgeoint.catalog.scanner import ScannerThread

    LibraryModel(catalog).add_or_update(Library(0, "Kho ảnh", ["TIF", "PNG"]))
    [lib] = LibraryModel(catalog).get_all()
    DirectoryModel(catalog).add_or_update(Directory(0, str(data_dir), True, lib.id))

    thread = ScannerThread(context.path())
    reports, summaries = [], []
    thread.report.connect(lambda f, geo: reports.append((f.replace("\\", "/").split("/")[-1], geo)))
    thread.finished_scanning.connect(summaries.append)
    thread.set_library(lib)
    with qtbot.waitSignal(thread.finished, timeout=60000):
        thread.start()
    return lib, sorted(reports), summaries


def test_scanner_records_geodata(qtbot, catalog, data_dir):
    from vgeoint.catalog.models import GeoDataModel

    lib, reports, summaries = _scan(qtbot, catalog, data_dir)
    assert reports == [("a.tif", True), ("b.tif", True), ("photo.png", False)]
    assert "TIF PNG" in summaries[0] and str(data_dir) in summaries[0]

    model = GeoDataModel(catalog).get_geo_data_from_lib(lib)
    assert model.rowCount() == 2
    assert {model.data(model.index(r, 4)) for r in range(2)} == {32648}

    from qgis.PyQt.QtSql import QSqlQuery

    q = QSqlQuery(catalog)
    assert q.exec("select xmin, ymin from geodata limit 1") and q.next()
    # stored in WGS84, footprint near 105°E, 20.8°N
    assert abs(q.value(0) - 105.0) < 0.01 and abs(q.value(1) - 20.79) < 0.01


def test_main_widget_searches(qtbot, catalog, data_dir):
    from qgis.core import QgsRectangle

    from vgeoint.catalog.main_widget import MainWidget

    _scan(qtbot, catalog, data_dir)
    w = MainWidget()
    qtbot.addWidget(w)
    assert [w.librariesCbx.itemText(i) for i in range(w.librariesCbx.count())] == ["Tất cả thư viện", "Kho ảnh"]
    assert w.countryCbx.findText("Vietnam") >= 0

    w.set_area_searching(QgsRectangle(104, 20, 106, 22))
    for library in (0, 1):
        w.librariesCbx.setCurrentIndex(library)
        w.searchBtn.click()
        assert w.result_layer.featureCount() == w.geoDataRecTbv.model().rowCount() == 2
        assert "2 ảnh" in w.countLbl.text() and not w.messageLbl.text()

    # images that are only partly in the area
    w.set_area_searching(QgsRectangle(105.001, 20.79, 105.003, 20.8))
    w.searchBtn.click()
    assert w.result_layer.featureCount() == 2
    w.intersectsChk.setChecked(False)
    w.searchBtn.click()
    assert w.result_layer.featureCount() == 0
    assert "Không tìm thấy" in w.messageLbl.text() and "một phần" in w.messageLbl.text()
    w.intersectsChk.setChecked(True)

    for button, cbx, found, empty in ((w.countryModeBtn, w.countryCbx, "vietnam", "Brazil"),
                                      (w.regionModeBtn, w.regionCbx, "Asia", "Europe")):
        button.click()
        if cbx.isEditable():
            cbx.setEditText(found)  # typed, in any case
        else:
            cbx.setCurrentText(found)
        w.searchBtn.click()
        assert w.result_layer.featureCount() == 2
        cbx.setCurrentText(empty)
        w.searchBtn.click()
        assert w.result_layer.featureCount() == 0
    w.countryModeBtn.click()
    w.countryCbx.setEditText("Không có nước này")
    w.searchBtn.click()
    assert "Không có quốc gia" in w.messageLbl.text()


def test_search_tells_what_is_missing(qtbot, catalog, data_dir):
    from vgeoint.catalog.main_widget import MainWidget

    w = MainWidget()
    qtbot.addWidget(w)
    assert "Chưa có thư viện" in w.messageLbl.text()
    _scan(qtbot, catalog, data_dir)
    w.refresh()
    assert not w.messageLbl.text()
    w.searchBtn.click()
    assert "Chưa có vùng" in w.messageLbl.text()
    for texts, said in ((("22", "20", "104", ""), "chưa đủ"), (("20", "22", "104", "106"), "Bắc phải lớn hơn")):
        for edit, text in zip((w.topValueLedr, w.bottomValueLedr, w.leftValueLedr, w.rightValueLedr), texts):
            edit.setText(text)
        w.searchBtn.click()
        assert said in w.messageLbl.text() and w.result_layer is None


def test_draw_an_area_and_find(qtbot, catalog, data_dir):
    from qgis.PyQt.QtCore import QPoint, Qt

    from vgeoint.catalog.main_widget import MainWidget

    _scan(qtbot, catalog, data_dir)
    w = MainWidget()
    qtbot.addWidget(w)
    w.resize(1200, 700)
    w.show()
    qtbot.wait(50)
    w.map_canvas.zoomToFullExtent()
    w.drawOnCanvasBtn.click()
    assert w.drawOnCanvasBtn.isChecked() and not w.panMapBtn.isChecked()
    view, left = w.map_canvas.viewport(), Qt.MouseButton.LeftButton
    a, b = QPoint(view.width() // 2, 5), QPoint(view.width() - 5, view.height() - 5)
    qtbot.mousePress(view, left, pos=a)
    qtbot.mouseMove(view, (a + b) / 2)
    qtbot.mouseMove(view, b)
    qtbot.mouseRelease(view, left, pos=b)
    assert w.topValueLedr.text() and w.result_layer.featureCount() == 2  # found without another click
    w.currentViewBtn.click()
    assert w.result_layer.featureCount() == 2
    high = w.modeStack.height()
    w.countryModeBtn.click()
    qtbot.wait(20)
    assert w.modeStack.height() < high  # no gap under the shorter page
    w.panMapBtn.click()
    assert w.panMapBtn.isChecked() and not w.drawOnCanvasBtn.isChecked()
    w.backgroundCbx.setCurrentIndex(1)
    assert w.map_canvas.layers() == [w.result_layer, w.background_vector]
    w.backgroundCbx.setCurrentIndex(0)
    assert w.map_canvas.layers() == [w.result_layer, w.background_raster]


@pytest.fixture
def page(qtbot, catalog, no_modal):
    from vgeoint.catalog.library_widget import LibraryWidget

    w = LibraryWidget()
    qtbot.addWidget(w)
    w.resize(1000, 700)
    w.show()
    yield w
    w.shutdown()


def _create(qtbot, page, name, folder, filters):
    with qtbot.waitSignal(page.scanner_thread.finished, timeout=60000):
        page.create_library(name, [str(folder)], filters)
    qtbot.waitUntil(lambda: page.scanLibBtn.isEnabled())


def test_add_library_dialog(qtbot, qgis_app, data_dir, monkeypatch):
    from qgis.PyQt.QtWidgets import QDialog, QFileDialog

    from vgeoint.catalog.add_library_dialog import AddLibraryDialog

    d = AddLibraryDialog(["Thư viện 1", "Kho"])
    qtbot.addWidget(d)
    assert d.name() == "Thư viện 2" and "TIF" in d.filters() and "PNG" not in d.filters()

    def refused(said):
        d.createBtn.click()
        return said in d.messageLbl.text() and d.result() != QDialog.DialogCode.Accepted

    assert refused("Chưa chọn thư mục")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(data_dir))
    d.addDirBtn.click()
    d.addDirBtn.click()
    assert d.folders() == [str(data_dir)]
    d.nameLedr.setText("kho")
    assert refused("Đã có thư viện")  # it would have written over the other one
    d.nameLedr.setText(" ")
    assert refused("Chưa đặt tên")
    d.nameLedr.setText("Kho mới")
    d.satelliteChk.setChecked(False)
    assert refused("Chưa chọn loại ảnh")
    d.photoChk.setChecked(True)
    d.createBtn.click()
    assert d.result() == QDialog.DialogCode.Accepted and "PNG" in d.filters()


def test_create_and_scan(qtbot, page, data_dir):
    assert "Chưa có thư viện" in page.titleLbl.text() and not page.scanLibBtn.isEnabled()
    _create(qtbot, page, "Kho d'A", data_dir, ["TIF", "PNG"])
    assert "3 file, 2 có tọa độ" in page.scanLbl.text() and "Quét xong" in page.scanLbl.text()
    assert not page.scanBar.isVisible() and not page.stopScanBtn.isVisible()
    assert page.titleLbl.text() == "Kho d'A" and "2 ảnh" in page.librariesLwg.currentItem().text()
    assert page.geoDataTbv.model().rowCount() == 2  # shown without asking
    page.reportBtn.click()
    assert page.report_dlg.totalCountLbl.text() == "3" and "photo.png" in page.report_dlg.textEdit.toPlainText()
    page.report_dlg.close()
    with qtbot.waitSignal(page.scanner_thread.finished, timeout=60000):
        page.scanLibBtn.click()
        assert page.scanBar.isVisible() and not page.removeLibBtn.isEnabled() and not page.addLibBtn.isEnabled()
    qtbot.waitUntil(lambda: page.scanLibBtn.isEnabled())
    assert page.geoDataTbv.model().rowCount() == 2 and "3 file" in page.scanLbl.text()  # counted from 0 again


def test_changes_are_saved_at_once(qtbot, page, data_dir, monkeypatch):
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtWidgets import QFileDialog

    _create(qtbot, page, "Kho", data_dir, ["TIF"])

    def saved():
        return set(page.lib_model.get_all()[0].filters)

    assert page.satelliteChk.checkState() == Qt.CheckState.PartiallyChecked
    page.satelliteChk.click()
    assert {"TIF", "JP2"} <= saved() and page.satelliteChk.checkState() == Qt.CheckState.Checked
    page.satelliteChk.click()
    assert not saved() and page.satelliteChk.checkState() == Qt.CheckState.Unchecked
    page.scanLibBtn.click()
    assert "Chưa chọn loại ảnh" in page.scanLbl.text() and not page.scanner_thread.isRunning()  # it read every file
    page.photoChk.click()
    page.advancedBtn.click()
    assert page.formatsLwg.isVisible()
    [dem] = page.formatsLwg.findItems("DEM", Qt.MatchFlag.MatchExactly)
    dem.setCheckState(Qt.CheckState.Checked)
    assert {"PNG", "DEM"} <= saved() and "+1" in page.advancedBtn.text()

    lib = page.current_library()
    page.dirLwg.item(0).setCheckState(Qt.CheckState.Unchecked)
    assert [d.enabled for d in page.dir_model.get_dirs_from_lib(lib)] == [False]
    page.scanLibBtn.click()
    assert "Chưa có thư mục" in page.scanLbl.text()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(data_dir / "sub"))
    page.addDirBtn.click()
    page.addDirBtn.click()  # twice: told, not added
    assert page.dirLwg.count() == len(page.dir_model.get_dirs_from_lib(lib)) == 2
    page.dirLwg.setCurrentRow(1)
    page.removeDirBtn.click()
    assert len(page.dir_model.get_dirs_from_lib(lib)) == 1


def test_records_and_removal(qtbot, page, data_dir, monkeypatch):
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtWidgets import QApplication

    _create(qtbot, page, "Một", data_dir, ["TIF"])
    _create(qtbot, page, "Hai", data_dir / "sub", ["TIF"])
    assert page.current_library().name == "Hai" and page.geoDataTbv.model().rowCount() == 1
    page.librariesLwg.setCurrentRow(1)
    assert page.current_library().name == "Một" and page.geoDataTbv.model().rowCount() == 2
    assert not page.showRecInExplorerBtn.isEnabled()
    page.geoDataTbv.setCurrentIndex(page.geoDataTbv.model().index(0, 0))
    assert page.pathLbl.text().endswith("/a.tif")
    page.copyRecContentBtn.click()
    assert "/a.tif" in QApplication.clipboard().text() and "32648" in QApplication.clipboard().text()
    opened = []
    monkeypatch.setattr("vgeoint.catalog.library_widget.show_in_explorer", opened.append)
    page.showRecInExplorerBtn.click()
    assert opened == [page.pathLbl.text()]

    page.removeRecNotExistsBtn.click()
    assert page.geoDataTbv.model().rowCount() == 2
    (data_dir / "a.tif").unlink()
    page.removeRecNotExistsBtn.click()
    assert page.geoDataTbv.model().rowCount() == 1 and "1 ảnh" in page.librariesLwg.currentItem().text()

    page.removeLibBtn.click()
    assert [lib.name for lib in page.libraries] == ["Hai"] and page.geoDataTableLbl.text().endswith(": 1")
    page.removeLibBtn.click()
    assert not page.libraries and page.geoDataTbv.model().rowCount() == 0  # nothing of the old one stays
    assert page.dirLwg.count() == 0 and page.satelliteChk.checkState() == Qt.CheckState.Unchecked


def test_stop_a_scan(qtbot, page, tmp_path):
    folder = tmp_path / "nhiều"
    folder.mkdir()
    for i in range(300):
        make_raster(folder / f"{i}.tif", bands=1, width=4, height=4)
    page.create_library("Nhiều", [str(folder), str(tmp_path / "không có")], ["TIF"])
    qtbot.waitUntil(lambda: page.report_dlg.total_count > 5, timeout=30000)
    page.reportBtn.click()
    page.report_dlg.close()  # it used to stop the scan
    assert page.scanner_thread.isRunning() and not page._stopped
    page.stopScanBtn.click()
    qtbot.waitUntil(lambda: page.scanLibBtn.isEnabled(), timeout=30000)
    assert "Đã dừng" in page.scanLbl.text() and "Không thấy thư mục" in page.scanLbl.text()
    assert 5 < page.report_dlg.total_count < 300
    assert page.geoDataTbv.model().rowCount() == page.report_dlg.geo_data_count


def test_vector_files_with_a_raster_suffix(qgis_app, tmp_path):
    from vgeoint.catalog.geo_info_reader import GeoInfoReader

    gdal.UseExceptions()
    try:
        (tmp_path / "v.geojson").write_text('{"type": "Feature", "properties": {}, "geometry": '
                                            '{"type": "LineString", "coordinates": [[105, 21], [106, 22]]}}')
        for name, driver in (("v.gpkg", "GPKG"), ("v.kml", "KML")):
            gdal.VectorTranslate(str(tmp_path / name), str(tmp_path / "v.geojson"), format=driver)
    finally:
        gdal.DontUseExceptions()
    for name in ("v.geojson", "v.gpkg", "v.kml"):
        r = GeoInfoReader(str(tmp_path / name))
        r.exec()
        assert r.is_geo_data() and r.extent_str == "(105, 21) (106, 22)", name


def test_main_window(qtbot, catalog, no_modal):
    from vgeoint.catalog.main_window import MainWindow

    win = MainWindow()
    qtbot.addWidget(win)
    win.libraryPageBtn.click()
    assert win.stackedWidget.currentWidget() is win.libraryWidget and win.libraryPageBtn.isChecked()
    win.mainPageBtn.click()
    assert win.stackedWidget.currentWidget() is win.mainWidget and win.mainPageBtn.isChecked()


def test_main_widget_record_actions(qtbot, catalog, data_dir, monkeypatch):
    from qgis.core import QgsRectangle
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtWidgets import QApplication

    from vgeoint.catalog.main_widget import MainWidget

    _scan(qtbot, catalog, data_dir)
    w = MainWidget()
    qtbot.addWidget(w)
    w.set_area_searching(QgsRectangle(104, 20, 106, 22))
    w.search_by_area()

    table = w.geoDataRecTbv
    titles = [table.model().headerData(i, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole) for i in range(w.result_layer.fields().count())
              if not table.isColumnHidden(i)]
    assert titles == ["Số", "Tên ảnh", "Ngày tạo", "Hệ tọa độ", "Thư viện"]
    buttons = (w.gotoRecInMapViewBtn, w.showRecInExplorerBtn, w.copyRecAsTextBtn, w.clearRecSelectionBtn)
    assert not any(b.isEnabled() for b in buttons)
    table.setCurrentIndex(table.model().index(0, 1))
    assert all(b.isEnabled() for b in buttons)
    assert table.model().data(table.model().index(0, 1), Qt.ItemDataRole.DisplayRole) == "a.tif"
    assert w.pathLbl.text().endswith("/a.tif")
    assert len(w.result_layer.selectedFeatureIds()) == 1  # also shown on the map
    table.doubleClicked.emit(table.currentIndex())
    assert len(w.result_layer.selectedFeatureIds()) == 1
    assert w.map_canvas.extent().width() < 1  # zoomed to one footprint
    w.copyRecAsTextBtn.click()
    assert QApplication.clipboard().text() == w.pathLbl.text()

    opened = []
    monkeypatch.setattr("vgeoint.catalog.main_widget.show_in_explorer", opened.append)
    w.showRecInExplorerBtn.click()
    assert opened == [w.pathLbl.text()]
    (data_dir / "a.tif").unlink()
    w.showRecInExplorerBtn.click()
    assert len(opened) == 1 and "không còn" in w.messageLbl.text()

    w.clearRecSelectionBtn.click()
    assert not w.result_layer.selectedFeatureIds() and not any(b.isEnabled() for b in buttons)


def test_repeated_searches(qtbot, catalog, data_dir):
    """The table stays on the shown layer: it used to keep the first one, deleted by the next search."""
    from qgis.core import QgsRectangle

    from vgeoint.catalog.main_widget import MainWidget

    _scan(qtbot, catalog, data_dir)
    w = MainWidget()
    qtbot.addWidget(w)
    w.show()
    table = w.geoDataRecTbv
    for _ in range(15):
        w.set_area_searching(QgsRectangle(10, 10, 11, 11))
        w.searchBtn.click()
        assert table.model().rowCount() == w.result_layer.featureCount() == 0
        w.set_area_searching(QgsRectangle(104, 20, 106, 22))
        w.searchBtn.click()
        assert table.model().rowCount() == w.result_layer.featureCount() == 2
        assert not w.result_layer.selectedFeatureIds()
        w.map_canvas.zoomToFullExtent()
        table.setCurrentIndex(table.model().index(1, 1))
        w.gotoRecInMapViewBtn.click()
        assert len(w.result_layer.selectedFeatureIds()) == 1
        assert w.map_canvas.extent().width() < 1
        qtbot.wait(10)
    assert len(w.map_canvas.layers()) == 2
