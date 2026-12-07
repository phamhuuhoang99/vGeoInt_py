"""Chuyển đổi định dạng dữ liệu: original values kept, chosen format really written, CRS / extent / bands."""

import os

import numpy as np
import pytest
from osgeo import gdal
from qgis.core import QgsCoordinateReferenceSystem, QgsFeature, QgsGeometry, QgsPointXY, QgsProject, \
    QgsRasterLayer, QgsRectangle, QgsVectorLayer

from tests.conftest import make_raster
from vgeoint.app.dialogs import format_conversion as fc


def _info(path):
    ds = gdal.Open(path)
    return (ds.GetDriver().ShortName, ds.RasterCount, gdal.GetDataTypeName(ds.GetRasterBand(1).DataType),
            ds.RasterXSize, ds.RasterYSize)


@pytest.fixture
def ms(tmp_path):
    """8-band UInt16 scene (the case the old save-as turned into 4 Byte bands)."""
    return make_raster(tmp_path / "ms.tif", bands=8, width=120, height=90, dtype="UInt16", seed=4)


def test_raw_values_kept(ms, tmp_path):
    out = str(tmp_path / "out.tif")
    fc.convert_raster(ms, out, "gtiff", compression="LZW")
    assert _info(out) == ("GTiff", 8, "UInt16", 120, 90)
    a, b = gdal.Open(ms).ReadAsArray(), gdal.Open(out).ReadAsArray()
    assert np.array_equal(a, b)


@pytest.mark.parametrize("key, driver, ext", [("cog", "COG", ".tif"), ("img", "HFA", ".img"),
                                              ("envi", "ENVI", ".dat"), ("jp2", "JP2OpenJPEG", ".jp2")])
def test_formats_really_written(ms, tmp_path, key, driver, ext):
    out = str(tmp_path / f"out{ext}")
    fc.convert_raster(ms, out, key, bands=[3, 2, 1], quality=100)
    drv, n, dtype, *_ = _info(out)
    assert (n, dtype) == (3, "UInt16")
    assert drv == ("GTiff" if driver == "COG" else driver)  # a COG is read back by the GTiff driver
    if key == "jp2":  # lossless at quality 100
        assert np.array_equal(gdal.Open(out).ReadAsArray(), gdal.Open(ms).ReadAsArray(band_list=[3, 2, 1]))


def test_png_jpeg_with_world_file_and_auto_8bit(ms, tmp_path):
    png = str(tmp_path / "x.png")
    fc.convert_raster(ms, png, "png", bands=[3, 2, 1])
    assert open(png, "rb").read(4) == b"\x89PNG" and _info(png)[1:3] == (3, "UInt16")
    assert os.path.exists(str(tmp_path / "x.wld")) or os.path.exists(str(tmp_path / "x.pgw"))
    jpg = str(tmp_path / "x.jpg")
    fc.convert_raster(ms, jpg, "jpeg", bands=[3, 2, 1])  # UInt16 → JPEG: stretched to Byte automatically
    assert open(jpg, "rb").read(2) == b"\xff\xd8" and _info(jpg)[1:3] == (3, "Byte")
    assert gdal.Open(jpg).GetGeoTransform()[1] == pytest.approx(10)  # georeferenced
    with pytest.raises(fc.ConversionError, match="1, 3 kênh"):
        fc.convert_raster(ms, jpg, "jpeg", bands=[1, 2])


def test_type_and_rescale(ms, tmp_path):
    out = str(tmp_path / "f.tif")
    fc.convert_raster(ms, out, "gtiff", bands=[1], data_type="Float32")
    assert _info(out)[1:3] == (1, "Float32")
    assert np.allclose(gdal.Open(out).ReadAsArray(), gdal.Open(ms).GetRasterBand(1).ReadAsArray())
    out8 = str(tmp_path / "b.tif")
    fc.convert_raster(ms, out8, "gtiff", bands=[1, 2], data_type="Byte", rescale=True)
    arr = gdal.Open(out8).ReadAsArray()
    assert arr.dtype == np.uint8 and arr.min() == 0 and arr.max() == 255


def test_reproject_and_window(ms, tmp_path):
    out = str(tmp_path / "wgs.tif")
    info = fc.convert_raster(ms, out, "gtiff", dst_crs="EPSG:4326")
    assert info["crs"] == "EPSG:4326"
    assert abs(gdal.Open(out).GetGeoTransform()[0] - 105.0) < 1  # 500000 E, zone 48 → ~105°E
    win = (500000 + 100, 2300000 - 500, 500000 + 600, 2300000 - 100)  # 50 × 40 pixels
    out2 = str(tmp_path / "win.tif")
    fc.convert_raster(ms, out2, "gtiff", window=win)
    assert _info(out2)[3:] == (50, 40)


def test_jpeg_compression_needs_byte(ms, tmp_path):
    with pytest.raises(fc.ConversionError, match="JPEG chỉ dùng"):
        fc.convert_raster(ms, str(tmp_path / "j.tif"), "gtiff", compression="JPEG")


def _points(n=5):
    layer = QgsVectorLayer("Point?crs=EPSG:32648&field=ten:string", "diem", "memory")
    feats = []
    for i in range(n):
        f = QgsFeature(layer.fields())
        f.setAttributes([f"Điểm {i}"])
        f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(500000 + i * 100, 2300000)))
        feats.append(f)
    layer.dataProvider().addFeatures(feats)
    return layer


@pytest.mark.parametrize("key", [f.key for f in fc.VECTOR_FORMATS])
def test_vector_formats(qgis_app, tmp_path, key):
    layer = _points()
    fmt = fc.VECTOR_BY_KEY[key]
    out = str(tmp_path / f"diem{fmt.ext}")
    info = fc.convert_vector(layer, out, key)
    back = QgsVectorLayer(info["file"], "b", "ogr")
    assert back.isValid() and back.featureCount() == 5
    if key == "kml":
        assert back.crs().authid() == "EPSG:4326"
    if key in ("shp", "gpkg", "geojson"):
        assert "Điểm 0" in [f["ten"] for f in back.getFeatures()]  # Vietnamese text kept


def test_vector_reproject_selected_extent(qgis_app, tmp_path):
    layer = _points()
    out = str(tmp_path / "p.geojson")
    fc.convert_vector(layer, out, "geojson", dst_crs="EPSG:4326")
    pt = next(QgsVectorLayer(out, "b", "ogr").getFeatures()).geometry().asPoint()
    assert 104 < pt.x() < 106 and 20 < pt.y() < 21.5
    layer.selectByIds([1, 2])
    assert fc.convert_vector(layer, str(tmp_path / "s.gpkg"), "gpkg", only_selected=True)["features"] == 2
    layer.removeSelection()
    with pytest.raises(fc.ConversionError, match="chưa có đối tượng"):
        fc.convert_vector(layer, str(tmp_path / "s2.gpkg"), "gpkg", only_selected=True)
    ext = QgsRectangle(500000 - 1, 2300000 - 1, 500150, 2300001)
    assert fc.convert_vector(layer, str(tmp_path / "e.shp"), "shp", extent=ext)["features"] == 2


def test_dialog_raster_end_to_end(window, ms, tmp_path):
    w = window
    w.main_controller.add_raster(ms)
    layer = QgsProject.instance().mapLayersByName("ms")[0]
    dlg = fc.FormatConversionDialog(w, w.map_canvas, w.layer_tree_view, layer)
    assert dlg.raster_box.isVisibleTo(dlg) and not dlg.vector_box.isVisibleTo(dlg)
    assert dlg.output_edit.text().endswith("ms_chuyen_doi.tif")
    dlg.set_format("img")
    assert dlg.output_edit.text().endswith(".img")  # the extension follows the format
    for i in range(3, 8):
        dlg.band_list.item(i).setCheckState(dlg.band_list.item(i).checkState().Unchecked)
    dlg.crs_widget.setCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
    assert dlg.apply(), dlg.notice.text()
    out = dlg.output_files()[0]
    assert _info(out)[:3] == ("HFA", 3, "UInt16")
    assert "3857" in gdal.Open(out).GetProjection() or "Pseudo" in gdal.Open(out).GetProjection()
    # refusing to overwrite the input
    dlg.set_format("gtiff")
    dlg.output_edit.setText(ms)
    assert not dlg.apply() and "trùng" in dlg.notice.text()


def test_dialog_rendered_and_view(window, ms, tmp_path, qtbot):
    w = window
    w.show()
    w.main_controller.add_raster(ms)
    layer = QgsProject.instance().mapLayersByName("ms")[0]
    qtbot.wait(300)  # the first layer zooms the map to it (deferred)
    w.map_canvas.setExtent(QgsRectangle(500000, 2300000 - 450, 500600, 2300000))
    qtbot.wait(100)
    dlg = fc.FormatConversionDialog(w, w.map_canvas, w.layer_tree_view, layer)
    dlg.rendered_radio.setChecked(True)
    dlg.view_radio.setChecked(True)
    dlg.set_format("jpeg")
    dlg.output_edit.setText(str(tmp_path / "anh.jpg"))
    assert dlg.apply(), dlg.notice.text()
    drv, n, dtype, width, height = _info(dlg.output_files()[0])
    assert (drv, n, dtype) == ("JPEG", 3, "Byte")
    assert width < 120 and height < 90  # clipped to the map view


def test_dialog_vector_and_menu(window, tmp_path):
    w = window
    layer = _points()
    QgsProject.instance().addMapLayer(layer)
    w.layer_tree_view.setCurrentLayer(layer)
    dlg = fc.FormatConversionDialog(w, w.map_canvas, w.layer_tree_view)
    assert dlg.vector_box.isVisibleTo(dlg) and not dlg.raster_box.isVisibleTo(dlg)
    dlg.set_format("kml")
    assert dlg.crs_widget.crs().authid() == "EPSG:4326" and not dlg.crs_widget.isEnabled()
    dlg.output_edit.setText(str(tmp_path / "diem.kml"))
    assert dlg.apply(), dlg.notice.text()
    assert dlg.output_data_type() == fc.VECTOR
    texts = [a.text() for a in w.menu_bar_.tool_menu.actions()]
    assert "Chuyển đổi định dạng dữ liệu" in texts
