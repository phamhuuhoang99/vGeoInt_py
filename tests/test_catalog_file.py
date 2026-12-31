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


# ------------------------------------------------------------------- what was not finished
@pytest.mark.parametrize("app", ["catalog", "engine"])
def test_a_change_cut_short_is_undone_at_the_next_start(qgis_app, monkeypatch, tmp_path, app):
    """The power goes off while the program writes: a file with a journal."""
    import importlib
    import shutil
    import subprocess
    import sys

    from vgeoint.common.storage import GIVEN_DIR

    context = importlib.import_module(f"vgeoint.{app}.context")
    path = tmp_path / context.STORAGE.file_name
    shutil.copyfile(GIVEN_DIR / path.name, path)
    subprocess.run([sys.executable, "-c", (
        "import os, sqlite3, sys\n"
        "db = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
        "db.execute('create table thu(a)')\n"
        "db.execute('pragma cache_size = 1')\n"
        "db.execute('begin')\n"
        "db.executemany('insert into thu values(?)', [('x' * 3000,)] * 200)\n"
        "os._exit(0)\n"), str(path)], check=True)
    journal = tmp_path / f"{path.name}-journal"
    assert journal.exists()
    monkeypatch.setenv("VGEOINT_DB_PATH", str(path))
    context.reset()
    try:
        db = context.database()
        assert db.isOpen() and not journal.exists()
        query = db.exec("select count(*) from thu")
        assert query.next() and query.value(0) == 0
        del query, db
    finally:
        context.reset()


# --------------------------------------------------------------------- where an image is
def raster(path, transform, crs=None):
    from osgeo import gdal, osr

    ds = gdal.GetDriverByName("GTiff").Create(str(path), 60, 50, 1)
    if transform:
        ds.SetGeoTransform(transform)
    if crs:
        srs = osr.SpatialReference()
        srs.SetFromUserInput(crs)
        ds.SetProjection(srs.ExportToWkt())
    del ds
    return str(path)


def read(path):
    from vgeoint.catalog.geo_info_reader import GeoInfoReader

    reader = GeoInfoReader(str(path))
    reader.exec()
    return reader


@pytest.mark.parametrize("x, y", [(-60, -10), (-0.03, 0.025), (-120, 37), (105, 21)])
def test_images_of_every_quarter_of_the_earth(qgis_app, tmp_path, x, y):
    assert read(raster(tmp_path / "a.tif", (x, 0.001, 0, y, 0, -0.001), "EPSG:4326")).srid == 4326


def test_files_without_a_place(qgis_app, tmp_path):
    assert not read(raster(tmp_path / "a.tif", None)).is_geo_data()
    assert not read(raster(tmp_path / "b.tif", None, "EPSG:4326")).is_geo_data()
    empty, point = tmp_path / "c.geojson", tmp_path / "d.geojson"
    empty.write_text('{"type": "FeatureCollection", "features": []}')
    point.write_text('{"type": "Feature", "properties": {}, "geometry": {"type": "Point", "coordinates": [105, 21]}}')
    assert not read(empty).is_geo_data() and read(point).is_geo_data()


@pytest.mark.parametrize("srid", [3405, 5897, 9210, 9217, 32648])
def test_vietnamese_coordinate_systems(qgis_app, tmp_path, srid):
    from vgeoint.catalog.file_store import to_wgs84

    r = read(raster(tmp_path / "a.tif", (585000, 100, 0, 2326000, 0, -100), f"EPSG:{srid}"))
    assert r.srid == srid and r.geom_srid is None
    box = to_wgs84(r.geom_wkt, r.srid).boundingBox()
    assert 103 < box.xMinimum() < box.xMaximum() < 110 and 20.9 < box.yMinimum() < box.yMaximum() < 21.1


def test_metres_are_not_taken_for_degrees(store, tmp_path):
    from qgis.core import QgsGeometry, QgsRectangle

    from vgeoint.catalog import file_store
    from vgeoint.catalog.models import GeoData, GeoDataModel

    metres = (585000, 100, 0, 2326000, 0, -100)
    # a made-up scale: with the usual one QGIS finds EPSG:9210
    own = "+proj=tmerc +lat_0=0 +lon_0=105.75 +k=0.99987 +x_0=500000 +y_0=0 +ellps=WGS84 +units=m +no_defs"
    vn2000 = "+proj=tmerc +lat_0=0 +lon_0=105.75 +k=0.9999 +x_0=500000 +y_0=0 +ellps=WGS84 +units=m +no_defs"
    db = store.database()
    model, lib = GeoDataModel(db), library(db)
    for path in (raster(tmp_path / "không hệ.tif", metres), raster(tmp_path / "vn2000.tif", metres, vn2000),
                 raster(tmp_path / "riêng.tif", metres, own),
                 raster(tmp_path / "độ.tif", (105.5, 0.001, 0, 21.5, 0, -0.001))):
        r = read(path)
        assert r.is_geo_data()
        model.add_or_update(GeoData(0, path, r.date_time, r.extent_str, r.coordinate_system, r.srid, r.geom_wkt, lib.id,
                                    r.geom_srid))
    model.add_or_update(image("bản cũ.tif", (585000, 2321000, 591000, 2326000), lib.id))  # as earlier versions did

    def found(place, name=""):
        layer = file_store.search(db, place, True, name=name)
        return {f["ten"]: f.geometry() for f in layer.getFeatures()}

    vietnam = found(QgsGeometry.fromRect(QgsRectangle(100, 5, 112, 24)))
    assert set(vietnam) == {"vn2000.tif", "riêng.tif", "độ.tif"}
    for name in ("vn2000.tif", "riêng.tif"):
        centre = vietnam[name].boundingBox().center()
        assert abs(centre.x() - 106.6) < 0.05 and abs(centre.y() - 21.0) < 0.05
    everywhere = found(None)
    assert len(everywhere) == 5 and everywhere["không hệ.tif"].isNull() and everywhere["bản cũ.tif"].isNull()
    query = db.exec("select coordinatesystem, srid from geodata where filename like '%không hệ%'")
    assert query.next() and (query.value(0), query.value(1)) == ("Không rõ hệ tọa độ", 0)
