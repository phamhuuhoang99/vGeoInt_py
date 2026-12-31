"""The catalog in one SQLite file, which needs no server and no installation (the C++ app had PostgreSQL + PostGIS).

SQLite has no geometry functions here: footprints are kept as WKB in WGS 84 with their box, the box picks the
candidates and QGIS decides. The tables are those of resources/database/kho_anh.sqlite.
"""

import logging
import unicodedata
from pathlib import PurePath

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsCsException,
    QgsFeature,
    QgsGeometry,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.PyQt.QtSql import QSqlDatabase, QSqlQuery

log = logging.getLogger(__name__)

FIELDS = ("field=id:integer&field=ten:string&field=filename:string&field=datetime:string&field=extent:string"
          "&field=coordinatesystem:string&field=name:string")


# ------------------------------------------------------------------- footprints
def on_earth(box: QgsRectangle) -> bool:
    """Can these be degrees? (Some data count the longitude to 360.) Metres without a coordinate system cannot."""
    return -181 <= box.xMinimum() <= box.xMaximum() <= 361 and -91 <= box.yMinimum() <= box.yMaximum() <= 91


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


def _plain(text: str) -> str:
    """The same letters however they are typed: Đ and đ, an accent apart or not."""
    return unicodedata.normalize("NFC", text).casefold()


def search(db: QSqlDatabase, place: QgsGeometry | None, inside: bool, id_lib: int | None = None, name: str = "",
           since: str = "", until: str = "") -> QgsVectorLayer:
    """The records whose footprint is inside `place` (WGS 84) or meets it, as the layer "result"; None: anywhere.

    `name`: words that are all in the name of the file. `since`, `until`: days as yyyy-MM-dd, both included.
    """
    layer = QgsVectorLayer(f"Polygon?crs=EPSG:4326&{FIELDS}", "result", "memory")
    if place is not None and place.isNull():
        return layer
    sql = ("select g.id, filename, datetime, extent, coordinatesystem, l.name, geom from geodata g "
           "join library l on l.id = g.idlib where 1")
    values = []
    if place is not None:
        box = place.boundingBox()
        sql += " and xmin <= ? and xmax >= ? and ymin <= ? and ymax >= ?"
        values += [box.xMaximum(), box.xMinimum(), box.yMaximum(), box.yMinimum()]
    if since:
        sql += " and datetime >= ?"
        values.append(since)
    if until:
        sql += " and datetime <= ?"
        values.append(f"{until} 23:59:59")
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
    if place is not None:
        engine = QgsGeometry.createGeometryEngine(place.constGet())
        engine.prepareGeometry()
        test = engine.contains if inside else engine.intersects
    words, features = _plain(name).split(), []  # SQLite knows upper and lower case only of a - z
    while query.next():
        path = query.value(1)
        file_name = PurePath(path).name
        if words and not all(word in _plain(file_name) for word in words):
            continue
        geometry = QgsGeometry()
        if query.value(6):
            geometry.fromWkb(query.value(6))
            if not on_earth(geometry.boundingBox()):  # recorded by an earlier version
                geometry = QgsGeometry()
        if place is not None and (geometry.isNull() or not test(geometry.constGet())):
            continue
        feature = QgsFeature(layer.fields())
        feature.setAttributes([query.value(0), file_name, path, *(query.value(i) for i in range(2, 6))])
        feature.setGeometry(geometry)
        features.append(feature)
    layer.dataProvider().addFeatures(features)
    layer.updateExtents()
    return layer
