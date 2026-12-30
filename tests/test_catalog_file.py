"""vGeoCatalog in a file: what the file refuses, the search, the choice of the place, the copy from PostgreSQL."""

import sqlite3

import pytest

from vgeoint.common.database import FILE, SERVER, DbConfig


@pytest.fixture
def store(qgis_app, monkeypatch, tmp_path):
    from vgeoint.catalog import context
    from vgeoint.common.utils import app_settings

    for key in ("KIND", "PATH", "HOST", "PORT", "NAME", "USER", "PASSWORD"):
        monkeypatch.delenv(f"VGEOINT_DB_{key}", raising=False)
    monkeypatch.setattr("vgeoint.common.storage.default_path", lambda name: str(tmp_path / "mặc định" / name))
    app_settings("vGeoCatalog").remove("Database")
    context.reset()
    yield context
    context.reset()
    app_settings("vGeoCatalog").remove("Database")


def image(name, box, id_lib, srid=4326):
    from qgis.PyQt.QtCore import QDateTime

    from vgeoint.catalog.models import GeoData

    x1, y1, x2, y2 = box
    return GeoData(0, name, QDateTime.fromString("2026-01-02 03:04:05", "yyyy-MM-dd hh:mm:ss"), "khung", "hệ", srid,
                   f"POLYGON(({x1} {y1}, {x1} {y2}, {x2} {y2}, {x2} {y1}, {x1} {y1}))", id_lib)


def library(db, name="Kho"):
    from vgeoint.catalog.models import Library, LibraryModel

    LibraryModel(db).add_or_update(Library(0, name, ["TIF"]))
    return next(lib for lib in LibraryModel(db).get_all() if lib.name == name)


def test_a_file_without_asking(store, tmp_path):
    assert store.config().kind == FILE
    assert store.database().isOpen() and (tmp_path / "mặc định" / "kho_anh.sqlite").exists()


def test_files_of_others_are_left_alone(store, tmp_path):
    text, other = tmp_path / "a.sqlite", tmp_path / "b.sqlite"
    text.write_text("không phải kho dữ liệu", encoding="utf-8")
    db = sqlite3.connect(other)
    db.execute("create table khac(id integer)")
    db.commit()
    db.close()
    before = other.read_bytes()
    assert "không phải kho" in store.STORAGE.problem_of(str(text))
    assert "phần mềm khác" in store.STORAGE.problem_of(str(other))
    assert not store.STORAGE.open_file(str(other), "thu").isOpen()
    assert other.read_bytes() == before
    assert store.STORAGE.problem_of(str(tmp_path / "chưa có.sqlite")) == ""


def test_search_inside_or_meeting(store):
    from qgis.core import QgsGeometry, QgsRectangle

    from vgeoint.catalog import file_store
    from vgeoint.catalog.models import GeoDataModel

    db = store.database()
    one, two = library(db, "Một"), library(db, "Hai")
    model = GeoDataModel(db)
    model.add_or_update(image("trong.tif", (105, 20, 106, 21), one.id))
    model.add_or_update(image("giao.tif", (106.5, 20, 108, 21), one.id))
    model.add_or_update(image("xa.tif", (10, 20, 11, 21), one.id))
    model.add_or_update(image("kho hai.tif", (105, 20, 106, 21), two.id))
    model.add_or_update(image("utm.tif", (500000, 2299520, 500640, 2300000), one.id, 32648))
    model.add_or_update(image("lạ.tif", (1, 1, 2, 2), one.id, 987654))  # kept, but no search finds it
    place = QgsGeometry.fromRect(QgsRectangle(104, 19, 107, 22))

    def names(*args):
        return sorted(f["filename"] for f in file_store.search(db, place, *args).getFeatures())

    assert names(True, one.id) == ["trong.tif", "utm.tif"]
    assert names(False, one.id) == ["giao.tif", "trong.tif", "utm.tif"]
    assert names(True) == ["kho hai.tif", "trong.tif", "utm.tif"]
    # A corner of the box is not a corner of the place
    triangle = QgsGeometry.fromWkt("POLYGON((104 19, 108 19, 104 19.5, 104 19))")
    assert file_store.search(db, triangle, False).featureCount() == 0
    assert GeoDataModel(db).get_geo_data_from_lib(one).rowCount() == 5


def test_many_records_are_all_listed_and_do_not_lock(store):
    from vgeoint.catalog.models import GeoDataModel

    db = store.database()
    lib = library(db)
    db.transaction()
    for i in range(600):
        GeoDataModel(db).add_or_update(image(f"{i}.tif", (105, 20, 106, 21), lib.id))
    db.commit()
    shown = GeoDataModel(db).get_geo_data_from_lib(lib)
    assert shown.rowCount() == 600  # SQLite hands out 256 at a time
    other = store.open_connection(store.config(), "khac")
    GeoDataModel(other).add_or_update(image("0.tif", (1, 1, 2, 2), lib.id))
    GeoDataModel(other).add_or_update(image("mới.tif", (1, 1, 2, 2), lib.id))
    other.close()
    assert GeoDataModel(db).get_geo_data_from_lib(lib).rowCount() == 601


# ------------------------------------------------------------- from PostgreSQL
def old_server(path):
    """The tables of the server, with geometries as PostGIS writes them as text."""
    from qgis.core import QgsGeometry, QgsRectangle

    def ewkb(*box):
        wkb = bytes(QgsGeometry.fromRect(QgsRectangle(*box)).asWkb())
        return (wkb[:1] + (3 | 0x20000000).to_bytes(4, "little") + (4326).to_bytes(4, "little") + wkb[5:]).hex().upper()

    db = sqlite3.connect(path)
    db.executescript("create table library(id, name, filters); create table directory(id, path, enabled, idlib);"
                     "create table geodata(id, filename, datetime, extent, coordinatesystem, srid, geom, idlib);")
    db.executemany("insert into library values(?, ?, ?)", [(4, "Kho", "TIF TIFF"), (6, "Thư viện 2", "SHP")])
    db.executemany("insert into directory values(?, ?, ?, ?)", [(1, "D:/a", 1, 4), (2, "D:/b'c", 0, 6)])
    db.executemany("insert into geodata values(?, ?, ?, ?, ?, ?, ?, ?)", [
        (1, "D:/a/1.tif", "2024-10-11 01:07:04", "e", "c", 4326, ewkb(105, 20, 106, 21), 4),
        (2, "D:/b'c/2.shp", None, "e", "c", 32648, None, 6)])
    db.commit()
    return db


@pytest.fixture
def server(store, tmp_path):
    from qgis.PyQt.QtSql import QSqlDatabase

    raw = old_server(tmp_path / "server.sqlite")
    db = QSqlDatabase.addDatabase("QSQLITE", "server cũ")
    db.setDatabaseName(str(tmp_path / "server.sqlite"))
    assert db.open()
    yield db, raw
    db.close()
    raw.close()


def test_copy_from_the_server(store, server):
    from qgis.core import QgsGeometry, QgsRectangle

    from vgeoint.catalog import file_store
    from vgeoint.catalog.models import DirectoryModel, GeoDataModel, LibraryModel

    db = store.database()
    mine = library(db)  # of the same name; the ids of the two places differ
    GeoDataModel(db).add_or_update(image("D:/mine.tif", (105, 20, 106, 21), mine.id))
    for _ in range(2):  # again: nothing twice
        assert file_store.copy_from(server[0], db) == (2, 2)
    libs = {lib.name: lib for lib in LibraryModel(db).get_all()}
    assert set(libs) == {"Kho", "Thư viện 2"} and libs["Kho"].filters == ["TIF"]
    assert [(d.path, d.enabled) for d in DirectoryModel(db).get_dirs_from_lib(libs["Thư viện 2"])] == [("D:/b'c", False)]
    place = QgsGeometry.fromRect(QgsRectangle(104, 19, 107, 22))
    found = {f["filename"]: f["datetime"] for f in file_store.search(db, place, True).getFeatures()}
    assert found == {"D:/a/1.tif": "2024-10-11 01:07:04", "D:/mine.tif": "2026-01-02 03:04:05"}
    assert GeoDataModel(db).get_geo_data_from_lib(libs["Thư viện 2"]).rowCount() == 1


def test_a_failed_copy_changes_nothing(store, server):
    from vgeoint.catalog import file_store
    from vgeoint.catalog.models import LibraryModel
    from vgeoint.common.storage import CopyError

    server[1].execute("drop table geodata")
    server[1].commit()
    with pytest.raises(CopyError):
        file_store.copy_from(server[0], store.database())
    assert LibraryModel(store.database()).get_all() == []


def test_geometry_of_the_old_dump(qgis_app):
    """A record as pg_dump wrote it."""
    from vgeoint.catalog.file_store import from_ewkb
    from vgeoint.common.paths import SQL_DIR

    lines = (SQL_DIR / "catalog" / "init_vgeocatalog.sql").read_text(encoding="utf-8").splitlines()
    line = next(text for text in lines if "D:/DATAGIS/Hue.shp" in text)
    box = from_ewkb(line.split("\t")[6]).boundingBox()
    assert abs(box.xMinimum() - 107.016) < 0.001 and abs(box.yMaximum() - 16.743) < 0.001
    assert from_ewkb("").isNull() and from_ewkb("không").isNull()


# ----------------------------------------------------------------------- window
@pytest.fixture
def main(store, qtbot, no_modal):
    from vgeoint.catalog.main_window import MainWindow

    library(store.database(), "Thư viện cũ")
    window = MainWindow()
    qtbot.addWidget(window)
    return window


def test_another_file_is_chosen(main, store, tmp_path, monkeypatch):
    from vgeoint.common.storage_dialog import StorageDialog

    other = str(tmp_path / "khác" / "kho 2.sqlite")
    assert main.mainWidget.librariesCbx.count() == 1 and main.libraryWidget.librariesLwg.count() == 1

    def choose(dialog):
        assert dialog.file_radio.isChecked() and not dialog.server_form.isEnabled()
        dialog.path_edit.setText("kho.sqlite")  # where would that be?
        dialog._use()
        assert not dialog.changed
        dialog.path_edit.setText(other)
        dialog._use()
        assert dialog.changed

    monkeypatch.setattr(StorageDialog, "exec", choose)
    main.choose_storage()
    assert main.mainWidget.librariesCbx.count() == 0 and main.libraryWidget.librariesLwg.count() == 0
    assert "kho 2.sqlite" in main.storageBtn.toolTip()
    assert main.libraryWidget.scanner_thread.config.path == other
    store.reset()  # the next start
    assert store.config().path == other and store.config().kind == FILE


def test_server_that_does_not_answer_is_not_taken(main, store, monkeypatch):
    from qgis.PyQt.QtSql import QSqlDatabase

    from vgeoint.common import storage_dialog

    asked = []
    monkeypatch.setattr(storage_dialog, "open_database", lambda config, name: asked.append(config) or QSqlDatabase())
    dialog = storage_dialog.StorageDialog(store.STORAGE, main)
    dialog.server_radio.setChecked(True)
    dialog.server_form.host_edit.setText("10.0.0.5")
    dialog._use()
    assert (asked[0].kind, asked[0].host) == (SERVER, "10.0.0.5")
    assert not dialog.changed and store.config().kind == FILE and not dialog.file_box.isEnabled()


def test_copy_button(main, store, server, monkeypatch):
    from vgeoint.common import storage_dialog

    monkeypatch.setattr(storage_dialog, "open_database", lambda config, name: server[0])
    copy = storage_dialog.CopyDialog(store.STORAGE, DbConfig(), main)
    copy.copy()
    assert copy.result() == 1
    main.mainWidget.set_database(store.database())
    assert main.mainWidget.librariesCbx.count() == 3
