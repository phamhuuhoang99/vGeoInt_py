"""Port of GeoInfoReader.cpp — read extent, CRS and date of a raster/vector file."""

import logging
from pathlib import Path

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsCsException,
    QgsFileUtils,
    QgsGeometry,
    QgsProviderRegistry,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QDateTime, QFile, QFileInfo

from vgeoint.catalog.file_store import on_earth

log = logging.getLogger(__name__)


def _extensions(filters: str) -> list[str]:
    return sorted({e.upper() for e in QgsFileUtils.extensionsFromFilter(filters)})


def supported_raster_formats() -> list[str]:
    return _extensions(QgsProviderRegistry.instance().fileRasterFilters())


def supported_vector_formats() -> list[str]:
    return _extensions(QgsProviderRegistry.instance().fileVectorFilters())


def _g10(value: float) -> str:
    """QString::number(v, 'g', 10)."""
    return f"{value:.10g}"


def _srid_of(crs: QgsCoordinateReferenceSystem) -> int:
    """The EPSG number. postgisSrid() has a number of its own for some, VN-2000 / TM-3 among them (EPSG:9210 -> 520003269)."""
    authority, _, number = crs.authid().partition(":")
    return int(number) if authority == "EPSG" and number.isdigit() else crs.postgisSrid()


def _has_place(layer: QgsRasterLayer) -> bool:
    """QGIS puts an image without coordinates at 0, 0, one unit for each pixel."""
    e, width, height = layer.extent(), layer.width(), layer.height()
    return not (e.xMinimum() == 0 and e.xMaximum() == width and (e.yMinimum(), e.yMaximum()) in ((-height, 0), (0, height)))


class GeoInfoReader:
    def __init__(self, file_name: str = ""):
        self.file_name = file_name
        self.raster_formats = supported_raster_formats()
        self.vector_formats = supported_vector_formats()
        self.reset()

    def reset(self):
        self.srid = -1  # 0: not known, or without a number
        self.geom_srid: int | None = None  # of geom_wkt, when it is not srid
        self.date_time = QDateTime()
        self.coordinate_system = ""
        self.extent = QgsRectangle()
        self.extent_str = ""
        self.geom_wkt = ""

    def set_file_name(self, file_name: str):
        self.file_name = file_name

    def is_geo_data(self) -> bool:
        return self.srid != -1

    def exec(self):
        self.reset()
        if not self.file_name:
            log.error("ERROR: FileName is empty")
            return

        # Reading may leave an .aux.xml beside the file: remove that one, never the user's own (statistics, the
        # coordinates of a PNG / JPG). The C++ removed both.
        aux_file = self.file_name + ".aux.xml"
        had_aux = QFile.exists(aux_file)

        suffix = Path(self.file_name).suffix.lstrip(".").upper()
        if suffix in self.raster_formats:
            layer = QgsRasterLayer(self.file_name)
            is_raster = layer.isValid()
            if is_raster:
                # Ảnh không có tọa độ không được coi là dữ liệu địa lý
                if _has_place(layer):
                    self._read_layer(layer)
            del layer
            if not had_aux:
                QFile.remove(aux_file)
            if is_raster or suffix not in self.vector_formats:
                return
        if suffix in self.vector_formats:  # .gpkg, .kml... may be either
            layer = QgsVectorLayer(self.file_name)
            if layer.isValid() and not layer.extent().isNull():  # null: nothing in it has a place
                self._read_layer(layer)
            del layer
            if not had_aux:
                QFile.remove(aux_file)
        elif suffix not in self.raster_formats:
            log.error("Cannot read file: %s", self.file_name)

    def _read_layer(self, layer):
        self.extent = layer.extent()
        self.date_time = QFileInfo(self.file_name).lastModified()
        crs = layer.crs()
        self.coordinate_system = crs.description()
        raw_srid = _srid_of(crs)
        if crs.isValid() and raw_srid <= 0:  # complete, but without a number: VN-2000 with a local meridian
            self.srid = 0
            self.coordinate_system = next((n for n in (crs.description(), crs.userFriendlyIdentifier())
                                           if n and n.casefold() not in ("unknown", "unnamed")), "Hệ tọa độ không có mã EPSG")
        elif not crs.isValid() and not on_earth(self.extent):
            self.srid = 0
            self.coordinate_system = "Không rõ hệ tọa độ"
            log.warning("File %s has coordinates that are not degrees, and no CRS", self.file_name)
        elif not crs.isValid():
            # Fallback to WGS84 (EPSG:4326) for invalid or missing CRS
            self.srid = 4326
            self.coordinate_system = "WGS 84 (assumed - original CRS invalid)"
            log.warning("File %s has invalid CRS, using WGS84 (EPSG:4326) as fallback", self.file_name)
        else:
            self.srid = raw_srid
        self._update_extent_str()
        self._update_geom()
        if crs.isValid() and not crs.authid().startswith("EPSG:"):
            self._geom_to_wgs84(crs)

    def _geom_to_wgs84(self, crs: QgsCoordinateReferenceSystem):
        """Here, as the number alone does not tell the coordinate system to those who read the record."""
        geometry = QgsGeometry.fromWkt(self.geom_wkt)
        try:
            geometry.transform(QgsCoordinateTransform(crs, QgsCoordinateReferenceSystem("EPSG:4326"),
                                                      QgsCoordinateTransformContext()))
        except QgsCsException as e:
            log.warning("%s: %s", self.file_name, e)
            return
        self.geom_wkt, self.geom_srid = geometry.asWkt(9), 4326

    def _update_extent_str(self):
        e = self.extent
        self.extent_str = (
            f"({_g10(e.xMinimum())}, {_g10(e.yMinimum())}) ({_g10(e.xMaximum())}, {_g10(e.yMaximum())})"
        )

    def _update_geom(self):
        e = self.extent
        # The C++ used QString::arg(double) (6 significant digits): UTM coordinates were rounded by metres.
        x1, y1, x2, y2 = _g10(e.xMinimum()), _g10(e.yMinimum()), _g10(e.xMaximum()), _g10(e.yMaximum())
        self.geom_wkt = f"POLYGON(({x1} {y1}, {x1} {y2}, {x2} {y2}, {x2} {y1}, {x1} {y1}))"
