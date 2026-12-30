"""The catalog in one SQLite file, which needs no server and no installation (the C++ app had PostgreSQL + PostGIS).

SQLite has no geometry functions here: footprints are kept as WKB in WGS 84 with their box, the box picks the
candidates and QGIS decides. The tables are those of resources/database/kho_anh.sqlite.
"""

import logging
from pathlib import PurePath

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsCsException,
    QgsFeature,
    QgsGeometry,
    QgsVectorLayer,
)
from qgis.PyQt.QtSql import QSqlDatabase, QSqlQuery

log = logging.getLogger(__name__)

FIELDS = ("field=id:integer&field=ten:string&field=filename:string&field=datetime:string&field=extent:string"
          "&field=coordinatesystem:string&field=name:string")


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
        path = query.value(1)
        feature.setAttributes([query.value(0), PurePath(path).name, path, *(query.value(i) for i in range(2, 6))])
        feature.setGeometry(geometry)
        features.append(feature)
    layer.dataProvider().addFeatures(features)
    layer.updateExtents()
    return layer
