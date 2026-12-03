"""Utility dialogs: colour composite, brightness/contrast, split/concatenate, labeling, metadata, settings."""

import numpy as np
import pytest
from osgeo import gdal
from qgis.core import Qgis, QgsContrastEnhancement, QgsFeature, QgsProject, QgsRasterLayer, QgsVectorLayer
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QColorDialog, QFileDialog

from tests.conftest import make_raster
from vgeoint.common.utils import settings


def _raster_layers(window):
    return [lyr for lyr in QgsProject.instance().mapLayers().values() if isinstance(lyr, QgsRasterLayer)]


def _add_raster(window, qtbot, path):
    """Add a raster and push it to the canvas now (the layer tree bridge update is deferred)."""
    n = len(window.map_canvas.layers())
    window.main_controller.add_raster(path)
    window.layer_tree_map_canvas_bridge.setCanvasLayers()
    assert len(window.map_canvas.layers()) == n + 1


@pytest.fixture
def raster_window(window, qtbot, sample_raster):
    _add_raster(window, qtbot, sample_raster)
    return window


def _std(dialog_cls, w):
    return dialog_cls(w, w.map_canvas, w.layer_tree_view)


def test_color_composite_apply(raster_window):
    from vgeoint.app.dialogs.color_composite import ColorCompositeDialog

    w = raster_window
    dlg = _std(ColorCompositeDialog, w)
    assert dlg.rasterLayerCbx.count() == 1
    assert dlg.redBandCbx.count() == 4  # "Không" + 3 kênh
    assert dlg.redBandCbx.itemText(0) == "Không"
    assert dlg.redBandCbx.itemText(1) == "Kênh 1"

    dlg.redBandCbx.setCurrentIndex(3)
    dlg.greenBandCbx.setCurrentIndex(1)
    dlg.blueBandCbx.setCurrentIndex(2)
    dlg.minMaxRbtn.setChecked(True)
    dlg.saveBandIndexesChbx.setChecked(True)
    done = []
    dlg.complete.connect(lambda: done.append(1))
    dlg.apply()

    renderer = _raster_layers(w)[0].renderer()
    assert (renderer.redBand(), renderer.greenBand(), renderer.blueBand()) == (3, 1, 2)
    assert renderer.minMaxOrigin().limits() == Qgis.RasterRangeLimit.MinimumMaximum
    assert done == [1]
    s = settings()
    assert int(s.value("ColorComposite/BandRed")) == 3
    assert int(s.value("ColorComposite/Limit")) == Qgis.RasterRangeLimit.MinimumMaximum.value

    # Reopening reflects the renderer; "default" reloads the saved band numbers
    dlg2 = _std(ColorCompositeDialog, w)
    assert dlg2.redBandCbx.currentData() == 3
    assert dlg2.minMaxRbtn.isChecked()
    dlg2.redBandCbx.setCurrentIndex(1)
    dlg2.defaultBtn.click()
    assert (dlg2.redBandCbx.currentData(), dlg2.greenBandCbx.currentData(), dlg2.blueBandCbx.currentData()) == (3, 1, 2)


def test_color_composite_single_band(window, qtbot, tmp_path):
    from vgeoint.app.dialogs.color_composite import ColorCompositeDialog

    _add_raster(window, qtbot, make_raster(tmp_path / "one.tif", bands=1))
    dlg = _std(ColorCompositeDialog, window)
    assert dlg.redBandCbx.currentIndex() == 0
    assert not dlg.saveBandIndexesChbx.isEnabled()
    dlg.apply()  # must not crash on a gray renderer


def test_color_composite_default_bands_by_number(raster_window):
    from vgeoint.app.dialogs.color_composite import ColorCompositeDialog

    s = settings()
    for key, value in (("BandRed", 3), ("BandGreen", 2), ("BandBlue", -1)):
        s.setValue(f"ColorComposite/{key}", value)
    dlg = _std(ColorCompositeDialog, raster_window)
    dlg.defaultBtn.click()
    assert (dlg.redBandCbx.currentText(), dlg.greenBandCbx.currentText(), dlg.blueBandCbx.currentText()) == (
        "Kênh 3", "Kênh 2", "Không")
    s.setValue("ColorComposite/BandRed", 9)  # band missing in this image: keep the current choice
    dlg.defaultBtn.click()
    assert dlg.redBandCbx.currentData() == 3


def test_color_composite_gray_multiband_becomes_rgb(window, qtbot, tmp_path):
    from qgis.core import QgsMultiBandColorRenderer, QgsSingleBandGrayRenderer

    from vgeoint.app.dialogs.color_composite import ColorCompositeDialog

    _add_raster(window, qtbot, make_raster(tmp_path / "g.tif", bands=4, seed=3))
    layer = _raster_layers(window)[0]
    gray = QgsSingleBandGrayRenderer(layer.dataProvider(), 1)
    gray.setOpacity(0.5)
    layer.setRenderer(gray)
    dlg = _std(ColorCompositeDialog, window)
    assert (dlg.redBandCbx.currentData(), dlg.greenBandCbx.currentData(), dlg.blueBandCbx.currentData()) == (1, 2, 3)
    dlg.redBandCbx.setCurrentIndex(4)
    dlg.greenBandCbx.setCurrentIndex(3)
    dlg.blueBandCbx.setCurrentIndex(2)
    assert dlg.apply()
    r = layer.renderer()
    assert isinstance(r, QgsMultiBandColorRenderer)
    assert (r.redBand(), r.greenBand(), r.blueBand()) == (4, 3, 2) and r.opacity() == 0.5


def test_color_composite_rejects_no_band(raster_window, monkeypatch):
    from vgeoint.app.dialogs import color_composite

    failures = []
    monkeypatch.setattr(color_composite, "notify_failure", lambda title, text: failures.append(text))
    dlg = _std(color_composite.ColorCompositeDialog, raster_window)
    before = _raster_layers(raster_window)[0].renderer()
    bands = (before.redBand(), before.greenBand(), before.blueBand())
    for c in (dlg.redBandCbx, dlg.greenBandCbx, dlg.blueBandCbx):
        c.setCurrentIndex(0)
    done = []
    dlg.complete.connect(lambda: done.append(1))
    dlg.show()
    dlg.okBtn.click()
    assert failures and "ít nhất một kênh" in failures[0] and not done
    assert dlg.isVisible()  # stays open
    r = _raster_layers(raster_window)[0].renderer()
    assert (r.redBand(), r.greenBand(), r.blueBand()) == bands
    dlg.close()


def test_color_composite_lists_hidden_layers(window, qtbot, tmp_path):
    from vgeoint.app.dialogs.color_composite import ColorCompositeDialog

    _add_raster(window, qtbot, make_raster(tmp_path / "a.tif", seed=1))
    _add_raster(window, qtbot, make_raster(tmp_path / "b.tif", seed=2))
    hidden = [lyr for lyr in _raster_layers(window) if lyr.name() == "b"][0]
    QgsProject.instance().layerTreeRoot().findLayer(hidden.id()).setItemVisibilityChecked(False)
    window.layer_tree_map_canvas_bridge.setCanvasLayers()
    window.layer_tree_view.setCurrentLayer(hidden)
    dlg = _std(ColorCompositeDialog, window)
    assert dlg.rasterLayerCbx.count() == 2
    assert dlg.rasterLayerCbx.currentData() is hidden and dlg.redBandCbx.count() == 4


def test_color_composite_two_bands_can_save(window, qtbot, tmp_path):
    from vgeoint.app.dialogs.color_composite import ColorCompositeDialog

    _add_raster(window, qtbot, make_raster(tmp_path / "two.tif", bands=2))
    dlg = _std(ColorCompositeDialog, window)
    assert dlg.saveBandIndexesChbx.isEnabled()


def test_color_composite_band_names_and_stretch(window, qtbot, tmp_path):
    from vgeoint.app.dialogs.color_composite import ColorCompositeDialog

    path = make_raster(tmp_path / "s2.tif", bands=3, dtype="UInt16", seed=4)
    ds = gdal.Open(path, gdal.GA_Update)
    for i, name in enumerate(("B04", "B03", ""), start=1):
        ds.GetRasterBand(i).SetDescription(name)
    data = ds.GetRasterBand(2).ReadAsArray()
    ds = None
    _add_raster(window, qtbot, path)
    dlg = _std(ColorCompositeDialog, window)
    assert [dlg.redBandCbx.itemText(i) for i in range(4)] == ["Không", "Kênh 1 (B04)", "Kênh 2 (B03)", "Kênh 3"]

    dlg.minMaxRbtn.setChecked(True)
    assert dlg.apply()
    green = _raster_layers(window)[0].renderer().greenContrastEnhancement()
    assert (green.minimumValue(), green.maximumValue()) == (data.min(), data.max())  # exact, not estimated

    dlg.noneRbtn.setChecked(True)
    assert dlg.apply()
    green = _raster_layers(window)[0].renderer().greenContrastEnhancement()
    assert green.contrastEnhancementAlgorithm() == QgsContrastEnhancement.ContrastEnhancementAlgorithm.NoEnhancement


def test_brightness_contrast(raster_window):
    from vgeoint.app.dialogs.brightness_contrast import BrightnessContrastDialog

    w = raster_window
    dlg = _std(BrightnessContrastDialog, w)
    assert dlg.windowTitle() == "Độ sáng / Độ tương phản"
    dlg.brightnessSdr.setValue(40)
    dlg.contrastSdr.setValue(-25)
    assert dlg.brightnessSbx.value() == 40  # .ui connections slider <-> spinbox
    dlg.apply()
    f = _raster_layers(w)[0].brightnessFilter()
    assert (f.brightness(), f.contrast()) == (40, -25)

    dlg2 = _std(BrightnessContrastDialog, w)
    assert dlg2.brightnessSdr.value() == 40
    dlg2.brightnessDefaultBtn.click()
    dlg2.contrastDefaultBtn.click()
    assert dlg2.brightnessSdr.value() == 0 and dlg2.contrastSdr.value() == 0



def _bc(window):
    from vgeoint.app.dialogs.brightness_contrast import BrightnessContrastDialog

    return _std(BrightnessContrastDialog, window)


def _filter(window, name=None):
    layers = _raster_layers(window)
    layer = [lyr for lyr in layers if lyr.name() == name][0] if name else layers[0]
    f = layer.brightnessFilter()
    return f.brightness(), f.contrast(), f.gamma()


def test_brightness_contrast_range_matches_qgis(raster_window):
    dlg = _bc(raster_window)
    assert (dlg.contrastSdr.minimum(), dlg.contrastSdr.maximum()) == (-100, 100)
    assert (dlg.contrastSbx.minimum(), dlg.contrastSbx.maximum()) == (-100, 100)
    assert (dlg.brightnessSdr.minimum(), dlg.brightnessSdr.maximum()) == (-255, 255)


def test_brightness_contrast_preview_and_cancel(raster_window):
    w = raster_window
    dlg = _bc(w)
    dlg.brightnessSdr.setValue(30)
    dlg.contrastSdr.setValue(20)
    assert _filter(w)[:2] == (30, 20)  # live preview, no Apply needed
    dlg.cancelBtn.click()
    assert _filter(w) == (0, 0, 1.0)

    dlg = _bc(w)
    dlg.brightnessSdr.setValue(40)
    dlg.applyBtn.click()
    dlg.brightnessSdr.setValue(-60)
    dlg.reject()  # cancel goes back to the last applied values
    assert _filter(w)[0] == 40

    dlg = _bc(w)
    dlg.contrastSdr.setValue(-10)
    dlg.close()  # window X also restores
    assert _filter(w)[1] == 0


def test_brightness_contrast_ok_keeps_and_marks_project(raster_window):
    w = raster_window
    QgsProject.instance().setDirty(False)
    layer = _raster_layers(w)[0]
    styles = []
    layer.styleChanged.connect(lambda: styles.append(1))
    dlg = _bc(w)
    dlg.contrastSdr.setValue(25)
    assert not QgsProject.instance().isDirty()  # preview alone does not modify the project
    dlg.okBtn.click()
    assert _filter(w)[1] == 25 and QgsProject.instance().isDirty() and styles


def test_brightness_contrast_gamma(raster_window):
    from vgeoint.app.dialogs.brightness_contrast import gamma_to_slider, slider_to_gamma

    w = raster_window
    dlg = _bc(w)
    assert dlg.gammaSbx.value() == 1.0 and dlg.gammaSdr.value() == 0
    dlg.gammaSdr.setValue(50)
    assert dlg.gammaSbx.value() == slider_to_gamma(50) == 3.16
    dlg.gammaSbx.setValue(0.5)
    assert dlg.gammaSdr.value() == gamma_to_slider(0.5)
    dlg.applyBtn.click()
    assert _filter(w)[2] == 0.5
    dlg2 = _bc(w)
    assert dlg2.gammaSbx.value() == 0.5
    dlg2.gammaDefaultBtn.click()
    assert dlg2.gammaSbx.value() == 1.0 and _filter(w)[2] == 1.0
    dlg2.reject()
    assert _filter(w)[2] == 0.5


def test_brightness_contrast_hidden_layer_and_switch(window, qtbot, tmp_path):
    _add_raster(window, qtbot, make_raster(tmp_path / "a.tif", seed=1))
    _add_raster(window, qtbot, make_raster(tmp_path / "b.tif", seed=2))
    hidden = [lyr for lyr in _raster_layers(window) if lyr.name() == "b"][0]
    QgsProject.instance().layerTreeRoot().findLayer(hidden.id()).setItemVisibilityChecked(False)
    window.layer_tree_map_canvas_bridge.setCanvasLayers()
    window.layer_tree_view.setCurrentLayer(hidden)
    dlg = _bc(window)
    assert dlg.rasterLayerCbx.count() == 2 and dlg.rasterLayerCbx.currentData() is hidden
    dlg.brightnessSdr.setValue(70)
    assert _filter(window, "b")[0] == 70
    dlg.rasterLayerCbx.setCurrentIndex(1 - dlg.rasterLayerCbx.currentIndex())  # switch: preview on "b" dropped
    assert _filter(window, "b")[0] == 0 and dlg.brightnessSdr.value() == 0
    assert _filter(window, "a")[0] == 0

def test_image_split(raster_window, sample_raster, tmp_path, monkeypatch):
    from vgeoint.app.dialogs.image_split import ImageSplitDialog

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(out_dir))
    dlg = _std(ImageSplitDialog, raster_window)
    assert dlg.bandCountLedr.text() == "3"
    assert dlg.pixelTypeLedr.text() == "8 bit"
    assert dlg.bandLswg.item(0).text() == "sample-band1"
    dlg.selectFolderBtn.click()
    assert dlg.outputFolderLedr.text() == str(out_dir)
    assert settings().value("SaveImage/Dir") == str(out_dir)

    dlg.bandLswg.item(2).setText("blue")
    dlg.apply()
    assert "hoàn thành" in dlg.noticeLbl.text()
    assert dlg.output_files[2] == f"{out_dir}/blue.tif"

    src = gdal.Open(sample_raster)
    for i, path in enumerate(dlg.output_files):
        ds = gdal.Open(path)
        assert ds.RasterCount == 1 and ds.RasterXSize == 64 and ds.RasterYSize == 48
        assert ds.GetRasterBand(1).DataType == gdal.GDT_Byte
        assert np.array_equal(ds.GetRasterBand(1).ReadAsArray(), src.GetRasterBand(i + 1).ReadAsArray())
        assert ds.GetGeoTransform() == pytest.approx(src.GetGeoTransform())
        ds = None

    dlg.defaultBandNameBtn.click()
    assert dlg.bandLswg.item(2).text() == "sample-band3"


def _named_raster(path):
    """3-band UInt16 raster with band descriptions B02/B03/B04 and no-data 0."""
    make_raster(path, bands=3, dtype="UInt16", seed=4)
    ds = gdal.Open(str(path), 1)
    for i, name in enumerate(("B02", "B03", "B04"), start=1):
        ds.GetRasterBand(i).SetDescription(name)
        ds.GetRasterBand(i).SetNoDataValue(0)
    ds = None
    return str(path)


def test_image_split_band_names_and_nodata(window, qtbot, tmp_path):
    from vgeoint.app.dialogs.image_split import ImageSplitDialog

    src = _named_raster(tmp_path / "s2.tif")
    _add_raster(window, qtbot, src)
    dlg = _std(ImageSplitDialog, window)
    dlg.rasterLayerCbx.setCurrentIndex(dlg.rasterLayerCbx.findText("s2"))
    assert [dlg.bandLswg.item(i).text() for i in range(3)] == ["s2-B02", "s2-B03", "s2-B04"]
    out = tmp_path / "new" / "folder"  # created
    dlg.outputFolderLedr.setText(str(out))
    assert dlg.apply(), dlg.noticeLbl.text()
    for i, name in enumerate(("B02", "B03", "B04"), start=1):
        ds = gdal.Open(str(out / f"s2-{name}.tif"))
        band = ds.GetRasterBand(1)
        assert band.GetDescription() == name and band.GetNoDataValue() == 0
        source = gdal.Open(src)
        assert np.array_equal(band.ReadAsArray(), source.GetRasterBand(i).ReadAsArray())
        ds = source = None


@pytest.mark.parametrize("name, message", [
    ("B03:green", "ký tự không hợp lệ"), ("a/b", "ký tự không hợp lệ"), ("CON", "dành riêng"),
    ("x.", "dấu chấm"), ("  ", "tên trống"),
])
def test_image_split_rejects_bad_names(window, qtbot, tmp_path, name, message):
    from vgeoint.app.dialogs.image_split import ImageSplitDialog

    _add_raster(window, qtbot, _named_raster(tmp_path / "s2.tif"))
    dlg = _std(ImageSplitDialog, window)
    dlg.rasterLayerCbx.setCurrentIndex(dlg.rasterLayerCbx.findText("s2"))
    dlg.bandLswg.item(1).setText(name)
    out = tmp_path / "out"
    dlg.outputFolderLedr.setText(str(out))
    assert dlg.apply() is False
    assert message in dlg.noticeLbl.text()
    assert not out.exists()  # nothing written before the check


def test_image_split_duplicates_single_band_and_write_failure(window, qtbot, tmp_path, monkeypatch):
    from vgeoint.app.dialogs import image_split as m

    _add_raster(window, qtbot, _named_raster(tmp_path / "s2.tif"))
    _add_raster(window, qtbot, make_raster(tmp_path / "one.tif", bands=1))
    dlg = _std(m.ImageSplitDialog, window)
    dlg.rasterLayerCbx.setCurrentIndex(dlg.rasterLayerCbx.findText("s2"))
    dlg.outputFolderLedr.setText(str(tmp_path / "out"))
    dlg.bandLswg.item(2).setText("S2-b02")  # same file as "s2-B02" on Windows
    dlg.bandLswg.item(0).setText("s2-B02")
    assert dlg.apply() is False and "cùng tên" in dlg.noticeLbl.text()

    dlg.rasterLayerCbx.setCurrentIndex(dlg.rasterLayerCbx.findText("one"))
    assert dlg.apply() is False and "chỉ có 1 kênh" in dlg.noticeLbl.text()

    # the file cannot be opened after writing: an error, not "hoàn thành"
    dlg.rasterLayerCbx.setCurrentIndex(dlg.rasterLayerCbx.findText("s2"))
    monkeypatch.setattr(m.gdal, "OpenEx", lambda *a, **k: None)
    assert dlg.apply() is False and "Không ghi được" in dlg.noticeLbl.text()


def test_image_concatenating(window, qtbot, tmp_path, monkeypatch):
    from vgeoint.app.dialogs.image_concatenating import ImageConcatenatingDialog

    a = make_raster(tmp_path / "a.tif", bands=2, seed=1)
    b = make_raster(tmp_path / "b.tif", bands=1, seed=2)
    _add_raster(window, qtbot, a)
    _add_raster(window, qtbot, b)
    out = str(tmp_path / "cat.tif")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (out, ""))

    dlg = _std(ImageConcatenatingDialog, window)
    dlg.apply()
    assert "Chưa có ảnh" in dlg.noticeLbl.text()

    names = [dlg.rasterLayerCbx.itemText(i) for i in range(dlg.rasterLayerCbx.count())]
    for name in ("b", "a"):
        dlg.rasterLayerCbx.setCurrentIndex(names.index(name))
        dlg.addBtn.click()
    dlg.bandLswg.setCurrentRow(1)
    dlg.upBtn.click()  # a, b
    assert [dlg.bandLswg.item(i).text() for i in range(2)] == ["a", "b"]

    dlg.apply()
    assert "Chưa đặt" in dlg.noticeLbl.text()
    dlg.selectFileNameBtn.click()
    assert dlg.outputFileNameLedr.text() == out
    dlg.apply()
    assert "hoàn thành" in dlg.noticeLbl.text()
    assert dlg.output_files == [out]

    ds = gdal.Open(out)
    assert ds.RasterCount == 3
    da, db = gdal.Open(a), gdal.Open(b)
    expected = [da.GetRasterBand(1), da.GetRasterBand(2), db.GetRasterBand(1)]
    for i, band in enumerate(expected):
        assert np.array_equal(ds.GetRasterBand(i + 1).ReadAsArray(), band.ReadAsArray())
    ds = None

    dlg.bandLswg.setCurrentRow(0)
    dlg.removeBtn.click()
    assert dlg.bandLswg.count() == 1


def test_image_concatenating_mismatch(window, qtbot, tmp_path):
    from vgeoint.app.dialogs.image_concatenating import ImageConcatenatingDialog

    _add_raster(window, qtbot, make_raster(tmp_path / "a.tif"))
    _add_raster(window, qtbot, make_raster(tmp_path / "small.tif", width=10, height=10))
    dlg = _std(ImageConcatenatingDialog, window)
    for i in range(2):
        dlg.rasterLayerCbx.setCurrentIndex(i)
        dlg.addBtn.click()
    dlg.outputFileNameLedr.setText(str(tmp_path / "x.tif"))
    dlg.apply()
    assert "không cùng khu vực" in dlg.noticeLbl.text()


def test_image_concatenating_mixed_types(window, qtbot, tmp_path):
    """Byte + UInt16 + Float32 -> Float32 result keeping every value; .png name -> GeoTIFF .tif."""
    from vgeoint.app.dialogs.image_concatenating import ImageConcatenatingDialog, widest_type
    from qgis.core import Qgis

    assert widest_type([Qgis.DataType.Byte, Qgis.DataType.UInt16]) == Qgis.DataType.UInt16
    assert widest_type([Qgis.DataType.UInt16, Qgis.DataType.Float32]) == Qgis.DataType.Float32
    assert widest_type([Qgis.DataType.Byte]) == Qgis.DataType.Byte

    byte = make_raster(tmp_path / "byte.tif", bands=1, dtype="Byte", seed=1)
    u16 = make_raster(tmp_path / "u16.tif", bands=1, dtype="UInt16", seed=2)
    ds = gdal.Open(u16, 1)
    ds.GetRasterBand(1).WriteArray((np.arange(64 * 48).reshape(48, 64) * 3).astype(np.uint16))  # up to 9213
    ds = None
    f32 = make_raster(tmp_path / "f32.tif", bands=1, dtype="Float32", seed=3)
    ds = gdal.Open(f32, 1)
    ds.GetRasterBand(1).WriteArray(np.full((48, 64), -0.37, np.float32))
    ds = None
    for path in (byte, u16, f32):
        _add_raster(window, qtbot, path)
    dlg = _std(ImageConcatenatingDialog, window)
    names = [dlg.rasterLayerCbx.itemText(i) for i in range(dlg.rasterLayerCbx.count())]
    for name in ("byte", "u16", "f32"):
        dlg.rasterLayerCbx.setCurrentIndex(names.index(name))
        dlg.addBtn.click()
    dlg.outputFileNameLedr.setText(str(tmp_path / "mixed.png"))
    assert dlg.apply(), dlg.noticeLbl.text()
    out = str(tmp_path / "mixed.tif")
    assert dlg.outputFileNameLedr.text() == out and dlg.output_files == [out]
    assert not (tmp_path / "mixed.png").exists()
    result = gdal.Open(out)
    assert result.GetDriver().ShortName == "GTiff" and result.RasterCount == 3
    assert {gdal.GetDataTypeName(result.GetRasterBand(i + 1).DataType) for i in range(3)} == {"Float32"}
    for i, src in enumerate((byte, u16, f32)):
        expected = gdal.Open(src).ReadAsArray().astype(np.float32)
        assert np.array_equal(result.GetRasterBand(i + 1).ReadAsArray(), expected)


def test_image_concatenating_tif_only_dialog(window, qtbot, tmp_path, monkeypatch):
    from vgeoint.app.dialogs.image_concatenating import ImageConcatenatingDialog

    seen = {}

    def save(parent, title, directory, filters):
        seen["filters"] = filters
        return str(tmp_path / "x.jpg"), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", save)
    dlg = _std(ImageConcatenatingDialog, window)
    dlg.selectFileNameBtn.click()
    assert "png" not in seen["filters"] and "jpg" not in seen["filters"]
    assert dlg.outputFileNameLedr.text() == str(tmp_path / "x.tif")


def _points_layer():
    layer = QgsVectorLayer("Point?crs=EPSG:4326&field=id:integer&field=ten:string", "pts", "memory")
    f = QgsFeature(layer.fields())
    f.setAttributes([1, "A"])
    layer.dataProvider().addFeatures([f])
    QgsProject.instance().addMapLayer(layer)
    return layer


def test_vector_labeling(window, monkeypatch):
    from vgeoint.app.dialogs.vector_labeling import VectorLabelingDialog

    layer = _points_layer()
    dlg = VectorLabelingDialog(layer, window.map_canvas, window)
    assert dlg.layerNameLabel.text() == "pts"
    assert dlg.enableLabelCheckBox.isChecked()
    assert dlg.fieldComboBox.count() == 2

    monkeypatch.setattr(QColorDialog, "getColor", lambda *a, **k: QColor(255, 0, 0))
    dlg.textColorButton.click()
    assert dlg.textColorButton.text() == "#FF0000"
    dlg.fieldComboBox.setCurrentIndex(1)
    dlg.fontSizeSpinBox.setValue(14)
    dlg.boldCheckBox.setChecked(True)
    dlg.bufferSizeSpinBox.setValue(2.0)
    dlg.apply()

    assert layer.labelsEnabled()
    pal = layer.labeling().settings()
    assert pal.fieldName == "ten"
    fmt = pal.format()
    assert fmt.size() == 14 and fmt.font().bold()
    assert fmt.color() == QColor(255, 0, 0)
    assert fmt.buffer().enabled() and fmt.buffer().size() == 2.0

    # Reopen: loads existing settings; disabling turns labels off
    dlg2 = VectorLabelingDialog(layer, window.map_canvas, window)
    assert dlg2.fieldComboBox.currentText() == "ten"
    assert dlg2.fontSizeSpinBox.value() == 14
    dlg2.enableLabelCheckBox.setChecked(False)
    assert not dlg2.settingsGroupBox.isEnabled()
    dlg2.apply()
    assert not layer.labelsEnabled()


def test_metadata_viewer(raster_window):
    from vgeoint.app.dialogs.metadata_viewer import MetadataViewerDialog

    dlg = _std(MetadataViewerDialog, raster_window)
    assert "sample" in dlg.textBrowser.toPlainText()


def test_settings_dialog(window, monkeypatch):
    from vgeoint.app.dialogs.settings import SettingsDialog

    dlg = SettingsDialog(window)
    assert dlg.crsCbx.count() == 6
    monkeypatch.setattr(QColorDialog, "getColor", lambda *a, **k: QColor(10, 20, 30))
    dlg.colorPickerBtn.click()
    dlg.crsCbx.setCurrentIndex(dlg.crsCbx.findData(32648))
    dlg.okBtn.click()

    assert QgsProject.instance().crs().authid() == "EPSG:32648"
    assert window.map_canvas.canvasColor() == QColor(10, 20, 30)
    s = settings()
    assert [int(s.value(f"MapCanvas/{k}")) for k in ("EPSG", "Red", "Green", "Blue")] == [32648, 10, 20, 30]

    dlg2 = SettingsDialog(window)
    assert dlg2.crsCbx.currentData() == 32648
    dlg2.defaultBtn.click()
    assert dlg2.crsCbx.currentData() == 4326 and dlg2.color == QColor(255, 255, 255)
    for k in ("EPSG", "Red", "Green", "Blue"):
        s.remove(f"MapCanvas/{k}")
