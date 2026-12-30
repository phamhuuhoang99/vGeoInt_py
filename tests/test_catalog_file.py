"""vGeoCatalog in a file: what the file refuses, the search."""

import sqlite3

import pytest


@pytest.fixture
def store(qgis_app, monkeypatch, tmp_path):
    from vgeoint.catalog import context

    monkeypatch.delenv("VGEOINT_DB_PATH", raising=False)
    monkeypatch.setattr("vgeoint.common.storage.default_path", lambda name: str(tmp_path / "mặc định" / name))
    context.reset()
    yield context
    context.reset()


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
    other = store.open_connection(store.path(), "khac")
    GeoDataModel(other).add_or_update(image("0.tif", (1, 1, 2, 2), lib.id))
    GeoDataModel(other).add_or_update(image("mới.tif", (1, 1, 2, 2), lib.id))
    other.close()
    assert GeoDataModel(db).get_geo_data_from_lib(lib).rowCount() == 601
