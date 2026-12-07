"""Công thức chỉ số / tỷ số ảnh có sẵn trong "Tính toán trên ảnh": band roles guessed, real values computed."""

import numpy as np
import pytest
from osgeo import gdal, osr
from qgis.core import QgsProject

from vgeoint.app.dialogs import band_ratio_presets as brp
from vgeoint.app.dialogs.band_math import BandMathDialog


@pytest.mark.parametrize("descriptions, expected", [
    (["B04", "B03", "B02"], {"red": 1, "green": 2, "blue": 3}),  # Sentinel-2 true colour stack
    (["B02", "B03", "B04", "B08", "B11", "B12"],
     {"blue": 1, "green": 2, "red": 3, "nir": 4, "swir1": 5, "swir2": 6}),
    (["B2", "B3", "B4", "B8", "B8A", "B11", "B12"], {"blue": 1, "green": 2, "red": 3, "nir": 4, "swir1": 6, "swir2": 7}),
    (["SR_B2", "SR_B3", "SR_B4", "SR_B5", "SR_B6", "SR_B7"],
     {"blue": 1, "green": 2, "red": 3, "nir": 4, "swir1": 5, "swir2": 6}),  # Landsat 8/9
    (["", "", "", ""], {"blue": 1, "green": 2, "red": 3, "nir": 4}),  # 4-band B-G-R-NIR
    (["Red", "Red edge", "NIR"], {"red": 1, "nir": 3}),
    (["", "", ""], {}),
])
def test_guess_roles(descriptions, expected):
    assert brp.guess_roles(descriptions) == expected


def test_build_expression():
    ndvi = brp.PRESET_BY_KEY["ndvi"]
    assert ndvi.roles == ["nir", "red"] and ndvi.formula() == "(NIR - RED) / (NIR + RED)"
    assert brp.build_expression(ndvi, {"nir": "s2@k4", "red": "s2@k3"}) == \
        '("s2@k4" - "s2@k3") / ("s2@k4" + "s2@k3")'
    with pytest.raises(KeyError, match="NIR"):
        brp.build_expression(ndvi, {"red": "s2@k3"})


def _s2(path):
    """4 bands B02 B03 B04 B08, UInt16, with known values (red = 1000, nir = 3000; one pixel 0/0)."""
    ds = gdal.GetDriverByName("GTiff").Create(str(path), 20, 10, 4, gdal.GDT_UInt16)
    ds.SetGeoTransform((500000, 10, 0, 2300000, 0, -10))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32648)
    ds.SetProjection(srs.ExportToWkt())
    for band, (name, value) in enumerate([("B02", 500), ("B03", 800), ("B04", 1000), ("B08", 3000)], start=1):
        arr = np.full((10, 20), value, np.uint16)
        if name in ("B04", "B08"):
            arr[0, 0] = 0
        ds.GetRasterBand(band).WriteArray(arr)
        ds.GetRasterBand(band).SetDescription(name)
    ds = None
    return str(path)


def test_dialog_ndvi_end_to_end(window, tmp_path):
    w = window
    w.main_controller.add_raster(_s2(tmp_path / "s2.tif"))
    dlg = BandMathDialog(w, w.map_canvas, w.layer_tree_view)
    assert dlg.presetLayerCbx.currentText() == "s2"
    dlg.presetCbx.setCurrentIndex(dlg.presetCbx.findData("ndvi"))
    assert dlg.role_boxes["nir"].currentData() == 4 and dlg.role_boxes["red"].currentData() == 3
    assert not dlg._role_widgets["swir1"].isVisibleTo(dlg) and dlg._role_widgets["nir"].isVisibleTo(dlg)
    assert dlg.insert_preset()
    assert dlg.expressionTder.toPlainText() == '("s2@k4" - "s2@k3") / ("s2@k4" + "s2@k3")'
    assert dlg.outputLedr.text().endswith("s2_NDVI.tif")
    dlg.apply()
    ds = gdal.Open(dlg.output_files[0])
    arr = ds.GetRasterBand(1).ReadAsArray()
    assert arr[5, 5] == pytest.approx(0.5)  # (3000 - 1000) / (3000 + 1000): not integer division
    assert arr[0, 0] == ds.GetRasterBand(1).GetNoDataValue()  # 0 / 0 -> no data, not a crash


def test_dialog_unknown_band_warns(window, tmp_path):
    from tests.conftest import make_raster
    w = window
    w.main_controller.add_raster(make_raster(tmp_path / "rgb.tif"))  # 3 bands without names
    dlg = BandMathDialog(w, w.map_canvas, w.layer_tree_view)
    dlg.presetCbx.setCurrentIndex(dlg.presetCbx.findData("ndvi"))
    assert "Chưa nhận ra kênh" in dlg.presetFormulaLbl.text()
    dlg.presetCbx.setCurrentIndex(dlg.presetCbx.findData("ratio"))  # free bands A / B: no warning
    assert "Chưa nhận ra" not in dlg.presetFormulaLbl.text()
    dlg.role_boxes["a"].setCurrentIndex(2)
    assert dlg.insert_preset() and dlg.expressionTder.toPlainText() == '"rgb@k3" / "rgb@k2"'


def test_no_raster(window):
    QgsProject.instance().removeAllMapLayers()
    dlg = BandMathDialog(window, window.map_canvas, window.layer_tree_view)
    assert not dlg.insert_preset() and "Chưa có ảnh" in dlg.noticeLbl.text()
