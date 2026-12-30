"""Tách mặt nước: script helpers, dialog with a fake script, and the real model on the CPU (-m slow)."""

import textwrap
import types
from pathlib import Path

import pytest

from tests.conftest import make_raster
from tests.test_ai_detection import _add_raster, _install_fake, _layers_named, _log, _real_env, _real_run, _run, boxes  # noqa: F401

S2_NAMES = ["B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12"]
MODEL = "water_s2_unetpp_b4.pth"

FAKE = textwrap.dedent(
    """
    import argparse, sys
    from osgeo import gdal
    from vgeoint.ai.scripts._events import error, progress, result
    p = argparse.ArgumentParser()
    for a in ("--input", "--model", "--output"):
        p.add_argument(a)
    p.add_argument("--accurate", action="store_true")
    p.add_argument("--region")
    args = p.parse_args()
    if "{mode}" == "bands":
        error("Ảnh không đủ 6 kênh")
        sys.exit(1)
    if "{mode}" == "fail":
        sys.exit(3)
    print("[WARN] Ảnh có độ phân giải 3.0 m")
    print(f"accurate={args.accurate} region={args.region}")
    progress(50, "1/2")
    gdal.Translate(args.output, args.input, bandList=[1])
    result(output=args.output, hectares=1234.5, percent=43.21, seconds=1.0)
    """
)


# --------------------------------------------------------------------------- script
def test_band_indexes():
    from vgeoint.ai.scripts.water_extraction import InputError, band_indexes

    assert band_indexes(S2_NAMES, 10) == [1, 2, 3, 7, 9, 10]
    assert band_indexes(["B12", "B11", "B8", "B4", "B3", "B2"], 6) == [6, 5, 4, 3, 2, 1]  # Earth Engine names, any order
    assert band_indexes([None] * 10, 10) == [1, 2, 3, 7, 9, 10]  # no names: the 10-band order of the app
    assert band_indexes([None] * 6, 6) == [1, 2, 3, 4, 5, 6]
    for names in (["B04", "B03", "B02"], [None] * 3, [None] * 4, S2_NAMES[:8]):
        with pytest.raises(InputError, match="6 kênh"):
            band_indexes(names, len(names))


@pytest.mark.parametrize("size", [1, 100, 512, 513, 768, 891, 2000])
def test_windows_cover_the_image(size):
    from vgeoint.ai.scripts.water_extraction import WINDOW, starts

    s = starts(size)
    covered = set()
    for a in s:
        covered |= set(range(a, min(a + WINDOW, size)))
    assert covered == set(range(size)) and min(s) == 0
    assert max(s) + WINDOW == max(size, WINDOW)  # nothing read past the edge


def test_pixel_metres():
    from vgeoint.ai.scripts.water_extraction import pixel_metres

    def src(a, projected, geographic, unit=1.0, top=0.0, bottom=0.0):
        return types.SimpleNamespace(
            transform=types.SimpleNamespace(a=a, b=0, d=0, e=-a), bounds=types.SimpleNamespace(top=top, bottom=bottom),
            crs=types.SimpleNamespace(is_projected=projected, is_geographic=geographic, linear_units_factor=("m", unit)))

    assert pixel_metres(src(10, True, False)) == (10, 10)
    assert pixel_metres(src(10, True, False, 0.3048)) == pytest.approx((3.048, 3.048))
    dx, dy = pixel_metres(src(0.0001, False, True, top=60, bottom=60))
    assert dx == pytest.approx(5.566, abs=0.01) and dy == pytest.approx(11.06, abs=0.01)
    assert pixel_metres(types.SimpleNamespace(crs=None)) is None


class Transform:
    """The part of affine.Affine that region_window uses: north up, origin (500000, 2300000), 10 m."""

    def __invert__(self):
        return self

    def __mul__(self, p):
        return (p[0] - 500000) / 10, (2300000 - p[1]) / 10


def test_region_window():
    from vgeoint.ai.scripts.water_extraction import InputError, region_window

    def window(*region):
        return region_window(Transform(), 100, 80, region)

    assert window(500100, 2299500, 500300, 2299900) == (10, 10, 20, 40)
    assert window(500104, 2299496, 500296, 2299904) == (10, 10, 20, 40)  # nearest pixel edges
    assert window(499000, 2290000, 510000, 2310000) == (0, 0, 100, 80)  # cut at the edges of the image
    for region in ((0, 0, 1000, 1000), (500101, 2299501, 500102, 2299502)):  # outside, smaller than a pixel
        with pytest.raises(InputError, match="nằm ngoài ảnh hoặc quá nhỏ"):
            window(*region)


def test_context_around_the_region():
    from vgeoint.ai.scripts.water_extraction import with_context

    assert with_context(0, 900, 900) == (0, 900)  # whole image: nothing else to read
    assert with_context(1000, 1000, 5000) == (872, 1256)
    assert with_context(1000, 12, 5000) == (750, 512)  # a small region still fills a window of the model
    assert with_context(10, 100, 300) == (0, 300)


# --------------------------------------------------------------------------- dialog
def _dialog(qtbot, window):
    from vgeoint.app.dialogs.water_extraction import WaterExtractionDialog

    d = WaterExtractionDialog(window, window.map_canvas, window.layer_tree_view)
    qtbot.addWidget(d)
    return d


def _fake(tmp_path, monkeypatch, mode="ok"):
    _install_fake(tmp_path, monkeypatch, "water_extraction.py", FAKE.replace("{mode}", mode), (MODEL,))


def test_opened_from_the_menu(window, monkeypatch):
    mb = window.menu_bar_
    called = []
    monkeypatch.setattr(window.main_controller, "_modeless_dialog", lambda *a: called.append(a))
    assert mb.water_extraction_act.text() == "Tách mặt nước" and not mb.water_extraction_act.icon().isNull()
    mb.water_extraction_act.trigger()
    assert called == [("water_extraction", "WaterExtractionDialog")]


def test_result_on_the_map(qgis_app, qtbot, window, boxes, tmp_path, monkeypatch):  # noqa: F811
    _fake(tmp_path, monkeypatch)
    _add_raster(make_raster(tmp_path / "s2.tif", bands=10), "s2")
    d = _dialog(qtbot, window)
    assert d.windowTitle() == "Tách mặt nước từ ảnh Sentinel-2" and "CC BY 4.0" in d.modelComboBox.currentText()
    assert d.output_path.endswith("/s2_nuoc.tif") and not d.accurateCheckBox.isChecked()

    assert _run(qtbot, d) == [0, False]

    assert d.statusLabel.text() == "Mặt nước: 1.234,5 ha (43,2% diện tích ảnh)"
    assert boxes[-1][0] == "information" and "1.234,5 ha" in boxes[-1][1]
    assert "accurate=False" in _log(d) and "⚠️ Ảnh có độ phân giải 3.0 m" in _log(d)
    layer, = _layers_named("s2_nuoc")
    assert [(c.value, c.label) for c in layer.renderer().classes()] == [(2, "Mặt nước")]  # land stays transparent
    assert d.okButton.isEnabled() and d.accurateCheckBox.isEnabled() and d.progressBar.isHidden()

    d.accurateCheckBox.setChecked(True)  # again, while the first result is on the map: another file
    d.autoAddOutputCheckBox.setChecked(False)
    assert _run(qtbot, d) == [0, False]
    assert "accurate=True" in _log(d)
    assert d.output_path.endswith("/s2_nuoc_2.tif") and Path(d.output_path).exists()
    assert _layers_named("s2_nuoc_2") == []


def test_chosen_output_open_on_the_map(qgis_app, qtbot, window, boxes, tmp_path, monkeypatch):  # noqa: F811
    from qgis.PyQt.QtWidgets import QFileDialog

    from vgeoint.common.utils import settings

    _fake(tmp_path, monkeypatch)
    source = make_raster(tmp_path / "s2.tif", bands=10)
    _add_raster(source, "s2")
    d = _dialog(qtbot, window)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(tmp_path / "s2"), ""))
    before = Path(source).read_bytes()
    d.browseOutputButton.click()  # the input image itself (extension added)
    settings().remove("WaterExtraction")
    d.okButton.click()
    assert boxes[-1][0] == "critical" and "đang mở trên bản đồ" in boxes[-1][1]
    assert not d.runner.is_running() and Path(source).read_bytes() == before


def _region_items(window):
    from qgis.gui import QgsRubberBand

    return [i for i in window.map_canvas.scene().items() if isinstance(i, QgsRubberBand) and i.width() == 2]


def test_part_of_the_image(qgis_app, qtbot, window, boxes, tmp_path, monkeypatch):  # noqa: F811
    from qgis.core import QgsCoordinateReferenceSystem, QgsRectangle

    _fake(tmp_path, monkeypatch)
    layer = _add_raster(make_raster(tmp_path / "s2.tif", bands=10), "s2")  # 64 x 48 pixels of 10 m
    d = _dialog(qtbot, window)
    assert not d.isModal() and d.region_panel.isHidden() and d.region() is None
    before = len(_region_items(window))

    d.regionComboBox.setCurrentIndex(1)
    assert not d.region_panel.isHidden() and not d.region().isEmpty()
    assert d.output_path.endswith("/s2_nuoc_khu_vuc.tif")
    d.extent_widget.setOutputExtentFromUser(QgsRectangle(500100, 2299700, 500300, 2305000), layer.crs())
    assert d.region() == QgsRectangle(500100, 2299700, 500300, 2300000)  # the part inside the image
    assert "20 × 30 điểm ảnh (20% ảnh)" in d.region_size_label.text()
    assert len(_region_items(window)) == before + 1  # one outline, moved with the region

    assert _run(qtbot, d) == [0, False]
    assert "region=500100.00000000,2299700.00000000,500300.00000000,2300000.00000000" in _log(d)
    assert "diện tích khu vực" in d.statusLabel.text() and len(_layers_named("s2_nuoc_khu_vuc")) == 1

    # drawn on a map in degrees: brought to the coordinates of the image
    d.extent_widget.setOutputExtentFromUser(QgsRectangle(105.001, 20.797, 105.003, 20.799),
                                            QgsCoordinateReferenceSystem("EPSG:4326"))
    assert 500000 < d.region().xMinimum() < 500400 and 2299500 < d.region().yMinimum() < 2300000

    d.extent_widget.setOutputExtentFromUser(QgsRectangle(0, 0, 100, 100), layer.crs())
    assert "nằm ngoài ảnh" in d.region_size_label.text() and len(_region_items(window)) == before
    d.okButton.click()
    assert boxes[-1][0] == "critical" and "nằm ngoài ảnh" in boxes[-1][1] and not d.runner.is_running()

    d.regionComboBox.setCurrentIndex(0)
    assert d.region() is None and d.region_panel.isHidden() and d.output_path.endswith("/s2_nuoc.tif")
    d.regionComboBox.setCurrentIndex(1)
    d.extent_widget.setOutputExtentFromUser(QgsRectangle(500100, 2299700, 500300, 2299900), layer.crs())
    assert len(_region_items(window)) == before + 1
    d.close()
    assert len(_region_items(window)) == before  # the outline goes with the dialog


def test_layers_change_while_open(qgis_app, qtbot, window, boxes, tmp_path, monkeypatch):  # noqa: F811
    from qgis.core import QgsProject

    _fake(tmp_path, monkeypatch)
    a = _add_raster(make_raster(tmp_path / "a.tif", bands=10), "a")
    d = _dialog(qtbot, window)
    d.regionComboBox.setCurrentIndex(1)
    b = _add_raster(make_raster(tmp_path / "b.tif", bands=10), "b")
    assert d.inputLayerComboBox.count() == 2 and d.current_layer() is a
    d.set_output((tmp_path / "ket_qua.tif").as_posix(), False)
    QgsProject.instance().removeMapLayer(b.id())
    assert d.current_layer() is a and d.output_path.endswith("/ket_qua.tif")  # nothing of the user's lost
    QgsProject.instance().removeMapLayer(a.id())
    assert d.current_layer() is None and d.output_path == "" and d.region() is None
    d.okButton.click()
    assert boxes[-1] == ("critical", "Vui lòng chọn layer đầu vào")


@pytest.mark.parametrize("mode, text", [("bands", "Ảnh không đủ 6 kênh"), ("fail", "Mã lỗi: 3")])
def test_failure(qgis_app, qtbot, window, boxes, tmp_path, monkeypatch, mode, text):  # noqa: F811
    _fake(tmp_path, monkeypatch, mode)
    _add_raster(make_raster(tmp_path / "rgb.tif"), "rgb")
    d = _dialog(qtbot, window)
    _run(qtbot, d)
    assert boxes[-1][0] == "critical" and text in boxes[-1][1] and len(boxes) == 1
    assert d.statusLabel.text() == "Xử lý thất bại!" and d.okButton.isEnabled() and d.accurateCheckBox.isEnabled()
    assert _layers_named("rgb_nuoc") == []


# --------------------------------------------------------------------------- real model (CPU)
@pytest.mark.slow
def test_real_model(qgis_app, qtbot, window, no_modal, tmp_path, monkeypatch):
    import numpy as np
    from osgeo import gdal

    _real_env(monkeypatch)
    path = make_raster(tmp_path / "s2.tif", bands=10, width=300, height=300, dtype="UInt16")
    water = [400, 550, 350, 300, 250, 200, 150, 140, 60, 40]
    land = [500, 800, 700, 1200, 2300, 2700, 2900, 3000, 2000, 1200]
    ds = gdal.Open(path, gdal.GA_Update)
    rng = np.random.default_rng(1)
    for b in range(10):
        a = np.full((300, 300), land[b], "float32")
        a[:, :150] = water[b]
        a += rng.normal(0, 0.03 * a)
        a[:20] = 0  # no data
        ds.GetRasterBand(b + 1).WriteArray(a.astype("uint16"))
        ds.GetRasterBand(b + 1).SetDescription(S2_NAMES[b])
    ds = None
    _add_raster(path, "s2")
    d = _dialog(qtbot, window)
    d.accurateCheckBox.setChecked(True)
    events = _real_run(qtbot, d, MODEL)
    mask = gdal.Open(d.output_path).ReadAsArray()
    assert (mask[:20] == 0).all() and (mask[20:] > 0).all()
    assert (mask[30:, :140] == 2).mean() > 0.95 and (mask[30:, 160:] == 1).mean() > 0.95
    assert events[-1]["hectares"] == pytest.approx((mask == 2).sum() / 100)

    # a part of the image: in its place, the same water
    from qgis.core import QgsRectangle

    d.regionComboBox.setCurrentIndex(1)
    d.extent_widget.setOutputExtentFromUser(QgsRectangle(501000, 2298000, 502000, 2299000), d.current_layer().crs())
    _real_run(qtbot, d, MODEL)
    part = gdal.Open(d.output_path)
    assert part.GetGeoTransform() == (501000, 10, 0, 2299000, 0, -10)
    assert (part.ReadAsArray() == mask[100:200, 100:200]).mean() > 0.98
