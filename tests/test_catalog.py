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


def test_library_widget_flow(qtbot, catalog, data_dir, monkeypatch, no_modal):
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtWidgets import QFileDialog

    from vgeoint.catalog.library_widget import LibraryWidget
    from vgeoint.catalog.models import Library

    w = LibraryWidget()
    qtbot.addWidget(w)
    w.lib_model.add_or_update(Library(0, "Kho", []))
    w.load_lib()
    w.librariesLwg.setCurrentRow(0)

    # formats
    for i in range(w.formatsLwg.count()):
        item = w.formatsLwg.item(i)
        if item.text() == "TIF":
            item.setCheckState(Qt.CheckState.Checked)
    w.update_filters_from_gui()
    assert w.lib_model.get_all()[0].filters == ["TIF"]

    # directories
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(data_dir))
    w.add_dir()
    w.add_dir()  # duplicate -> warning, not added twice
    assert w.dirLwg.count() == 1
    w.update_directory_from_gui()

    # scan + view
    with qtbot.waitSignal(w.scanner_thread.finished, timeout=60000):
        w.scan_lib()
    assert w.report_dlg.geoDataCountLbl.text() == "2" and w.report_dlg.totalCountLbl.text() == "2"
    w.view_lib()
    assert w.geoDataTbv.model().rowCount() == 2
    assert "Kho" in w.geoDataTableLbl.text()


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


def test_escape_drops_the_new_library(qtbot, catalog, no_modal):
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtWidgets import QLineEdit

    from vgeoint.catalog.library_widget import LibraryWidget
    from vgeoint.catalog.models import Library

    w = LibraryWidget()
    qtbot.addWidget(w)
    w.show()

    def add(key):
        w.addLibBtn.click()
        qtbot.keyClick(w.librariesLwg.findChild(QLineEdit), key)
        qtbot.wait(10)
        return w.librariesLwg.count(), len(w.libraries)

    assert add(Qt.Key.Key_Escape) == (0, 0)
    w.lib_model.add_or_update(Library(0, "Kho", []))
    w.load_lib()
    assert add(Qt.Key.Key_Escape) == (1, 1)
    assert w.librariesLwg.currentItem().text() == "Kho"
    w.viewLibBtn.click()  # these raised IndexError on the row that stayed
    w.saveFormatsBtn.click()
    w.saveDirBtn.click()
    assert w.scanLibBtn.isEnabled()
    assert add(Qt.Key.Key_Return) == (2, 2)
