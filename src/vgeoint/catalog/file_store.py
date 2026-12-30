"""The catalog in one SQLite file, which needs no server and no installation. Not in the C++ app, where the catalog is
always a PostgreSQL + PostGIS database.

SQLite has no geometry functions here: footprints are kept as WKB in WGS 84 with their box, the box picks the
candidates and QGIS decides.
"""

import logging

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsCsException,
    QgsFeature,
    QgsGeometry,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QByteArray
from qgis.PyQt.QtSql import QSqlDatabase, QSqlQuery

from vgeoint.common.storage import CopyError, run

log = logging.getLogger(__name__)

SCHEMA = (
    "create table library(id integer primary key autoincrement, name text unique not null, filters text)",
    "create table directory(id integer primary key autoincrement, path text not null, enabled boolean, "
    "idlib integer references library(id) on delete cascade, unique (path, idlib))",
    "create table geodata(id integer primary key autoincrement, filename text not null, datetime text, "
    "extent text, coordinatesystem text, srid integer, geom blob, xmin real, ymin real, xmax real, ymax real, "
    "idlib integer references library(id) on delete cascade, unique (filename, idlib))",
    "create index geodata_lib on geodata(idlib)",
    "create index geodata_box on geodata(xmin, xmax, ymin, ymax)",
)
FIELDS = ("field=id:integer&field=filename:string&field=datetime:string&field=extent:string"
          "&field=coordinatesystem:string&field=name:string")
EWKB_SRID = 0x20000000


def make(db):
    """The tables of a new file. `db`: a connection of sqlite3."""
    for sql in SCHEMA:
        db.execute(sql)


# ------------------------------------------------------------------- footprints
def to_wgs84(wkt: str, srid: int) -> QgsGeometry:
    """Null when the coordinate system is not known or the place is outside of it."""
    geometry = QgsGeometry.fromWkt(wkt)
    if srid == 4326 or geometry.isNull():
        return geometry
    crs = QgsCoordinateReferenceSystem.fromEpsgId(srid)
    if not crs.isValid():  # one of the user's own
        crs = QgsCoordinateReferenceSystem.fromSrsId(srid)
    try:
        if not crs.isValid():
            raise QgsCsException("unknown")
        geometry.transform(QgsCoordinateTransform(crs, QgsCoordinateReferenceSystem("EPSG:4326"),
                                                  QgsCoordinateTransformContext()))
    except QgsCsException as e:
        log.warning("EPSG:%s: %s", srid, e)
        return QgsGeometry()
    return geometry


def footprint_values(geometry: QgsGeometry) -> list:
    """geom, xmin, ymin, xmax, ymax."""
    if geometry.isNull():
        return [None] * 5
    box = geometry.boundingBox()
    return [geometry.asWkb(), box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()]


def search(db: QSqlDatabase, place: QgsGeometry, inside: bool, id_lib: int | None = None) -> QgsVectorLayer:
    """The records whose footprint is inside `place` (WGS 84) or meets it, as the layer "result"."""
    layer = QgsVectorLayer(f"Polygon?crs=EPSG:4326&{FIELDS}", "result", "memory")
    if place.isNull():
        return layer
    box = place.boundingBox()
    sql = ("select g.id, filename, datetime, extent, coordinatesystem, l.name, geom from geodata g "
           "join library l on l.id = g.idlib where xmin <= ? and xmax >= ? and ymin <= ? and ymax >= ?")
    values = [box.xMaximum(), box.xMinimum(), box.yMaximum(), box.yMinimum()]
    if id_lib is not None:
        sql += " and g.idlib = ?"
        values.append(id_lib)
    query = QSqlQuery(db)
    query.setForwardOnly(True)
    query.prepare(sql + " order by g.id")
    for v in values:
        query.addBindValue(v)
    if not query.exec():
        log.error("%s: %s", sql, query.lastError().text())
        return layer
    engine = QgsGeometry.createGeometryEngine(place.constGet())
    engine.prepareGeometry()
    test, features = engine.contains if inside else engine.intersects, []
    while query.next():
        geometry = QgsGeometry()
        geometry.fromWkb(query.value(6))
        if geometry.isNull() or not test(geometry.constGet()):
            continue
        feature = QgsFeature(layer.fields())
        feature.setAttributes([query.value(i) for i in range(6)])
        feature.setGeometry(geometry)
        features.append(feature)
    layer.dataProvider().addFeatures(features)
    layer.updateExtents()
    return layer


# --------------------------------------------------------------- from PostgreSQL
def from_ewkb(text: str) -> QgsGeometry:
    """The text of a PostGIS geometry: WKB in hexadecimal, with the SRID after the type."""
    geometry = QgsGeometry()
    try:
        raw = bytes.fromhex(text or "")
    except ValueError:
        return geometry
    if len(raw) < 9:
        return geometry
    order = "little" if raw[0] == 1 else "big"
    kind = int.from_bytes(raw[1:5], order)
    if kind & EWKB_SRID:
        raw = raw[:1] + (kind & ~EWKB_SRID).to_bytes(4, order) + raw[9:]
    geometry.fromWkb(QByteArray(raw))
    return geometry


def copy_from(source: QSqlDatabase, target: QSqlDatabase) -> tuple[int, int]:
    """Libraries, folders and records of a PostgreSQL catalog into the file: all or nothing. Only reads `source`; what
    the file already holds stays. Returns the number of libraries and of records."""
    if not target.transaction():
        raise CopyError(target.lastError().text())
    try:
        libraries, records = {}, 0
        query = run(source, "select id, name, filters from library order by id")
        while query.next():
            name = query.value(1)
            run(target, "insert into library(name, filters) values(?, ?) on conflict(name) do update set "
                         "filters = case when coalesce(filters, '') = '' then excluded.filters else filters end",
                 name, query.value(2) or "")
            found = run(target, "select id from library where name = ?", name)
            found.next()
            libraries[int(query.value(0))] = int(found.value(0))
            found.finish()
        query = run(source, "select path, enabled, idlib from directory order by id")
        while query.next():
            run(target, "insert into directory(path, enabled, idlib) values(?, ?, ?) on conflict(path, idlib) do nothing",
                 query.value(0), bool(query.value(1)), libraries[int(query.value(2))])
        query = run(source, "select filename, datetime, extent, coordinatesystem, srid, cast(geom as text), idlib "
                             "from geodata order by id")
        while query.next():
            when = query.value(1)
            when = when.toString("yyyy-MM-dd hh:mm:ss") if hasattr(when, "toString") else str(when or "")
            run(target, "insert into geodata(filename, datetime, extent, coordinatesystem, srid, geom, xmin, ymin, xmax, "
                         "ymax, idlib) values(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) on conflict(filename, idlib) do nothing",
                 query.value(0), when, query.value(2), query.value(3), int(query.value(4) or 0),
                 *footprint_values(from_ewkb(query.value(5))), libraries[int(query.value(6))])
            records += 1
    except Exception:
        target.rollback()
        raise
    if not target.commit():
        message = target.lastError().text()
        target.rollback()
        raise CopyError(message)
    return len(libraries), records
