"""The file formats in three kinds: QGIS knows over 160, a user means "satellite images"."""

from functools import cache

from vgeoint.catalog.geo_info_reader import supported_raster_formats, supported_vector_formats

KINDS = {
    "satellite": ("TIF", "TIFF", "IMG", "JP2", "J2K", "NTF", "HDF", "HDF5", "H5", "NC", "VRT"),
    "photo": ("JPG", "JPEG", "PNG", "BMP", "GIF", "WEBP"),
    "vector": ("SHP", "GEOJSON", "GPKG", "KML", "KMZ", "GML", "GPX", "TAB", "MIF", "DXF", "FGB"),
}


@cache
def supported() -> list[str]:
    return sorted({*supported_raster_formats(), *supported_vector_formats()})


def of_kind(kind: str) -> list[str]:
    return [f for f in KINDS[kind] if f in supported()]
