"""Tests for ImageFilterDialog (+ filter widgets) and ColorSpaceConvertionDialog."""

import cv2
import numpy as np
import pytest
from osgeo import gdal

from tests.conftest import make_raster


def _read(path):
    ds = gdal.Open(str(path))
    arr = ds.ReadAsArray()
    gt, proj = ds.GetGeoTransform(), ds.GetProjection()
    dtype = ds.GetRasterBand(1).DataType
    ds = None
    return arr, gt, proj, dtype


def _band(path, b):
    ds = gdal.Open(str(path))
    arr = ds.GetRasterBand(b).ReadAsArray()
    ds = None
    return arr


def _sync_canvas(window):
    # the layer tree -> canvas bridge updates canvas layers deferred; force it without spinning the event loop
    window.layer_tree_map_canvas_bridge.setCanvasLayers()


@pytest.fixture
def loaded(window, sample_raster, qtbot):
    window.main_controller.add_raster(sample_raster)
    _sync_canvas(window)
    return window


@pytest.fixture
def filter_dialog(loaded, qtbot):
    from vgeoint.app.dialogs.image_filter import ImageFilterDialog

    w = loaded
    dlg = ImageFilterDialog(w, w.map_canvas, w.layer_tree_view)
    qtbot.addWidget(dlg)
    return dlg


def _select_filter(dlg, code):
    dlg.filterTypeCbx.setCurrentIndex(dlg.filterTypeCbx.findData(code))


# ------------------------------------------------------------------ widgets
def test_widgets_keep_odd_and_canny_link(qgis_app, qtbot):
    from vgeoint.app.widgets import CannyWidget, SobelWidget

    s = SobelWidget()
    qtbot.addWidget(s)
    s.kernelSbx.setValue(6)
    assert s.kernelSbx.value() == 5
    assert not s.rowSbx.isEnabled()
    s.gaussFilterChbx.setChecked(True)
    assert s.rowSbx.isEnabled() and s.colSbx.isEnabled()

    c = CannyWidget()
    qtbot.addWidget(c)
    c.lowThresholdSbx.setValue(40)
    assert c.highThresholdSbx.value() == 120
    assert c.highThresholdSlr.value() == 120


def test_filter_dialog_init(filter_dialog, sample_raster):
    dlg = filter_dialog
    assert dlg.windowTitle() == "Lọc ảnh"
    assert dlg.filterTypeCbx.count() == 8  # + Prewitt, Laplacian (not in the C++ app)
    assert dlg.rasterLayerCbx.count() == 1
    assert [dlg.bandCbx.itemText(i) for i in range(dlg.bandCbx.count())] == ["Kênh 1", "Kênh 2", "Kênh 3"]
    np.testing.assert_array_equal(dlg._src_image, _band(sample_raster, 1))
    assert not dlg.srcImageLbl.pixmap().isNull()

    from vgeoint.app.dialogs.image_filter import LOC_CANNY

    _select_filter(dlg, LOC_CANNY)
    assert dlg.stackedWidget.currentWidget() is dlg.cannyWidget

    dlg.bandCbx.setCurrentIndex(2)
    np.testing.assert_array_equal(dlg._src_image, _band(sample_raster, 3))
    dlg.view()
    assert not dlg.dstImageLbl.pixmap().isNull()


def _expected(code, src, dlg):
    from vgeoint.app.dialogs import image_filter as m

    if code == m.LOC_TB:
        return cv2.blur(src, (7, 5))
    if code == m.LOC_TV:
        return cv2.medianBlur(src, 5)
    if code == m.LOC_GAUSS:
        return cv2.GaussianBlur(src, (7, 5), 1.5, sigmaY=0.5)
    if code == m.LOC_SOBEL:
        img = cv2.GaussianBlur(src, (5, 3), 0)
        return cv2.convertScaleAbs(cv2.Sobel(img, cv2.CV_16S, 0, 1, ksize=5))
    if code == m.LOC_SCHARR:
        return cv2.convertScaleAbs(cv2.Scharr(src, cv2.CV_16S, 1, 0))
    if code == m.LOC_CANNY:
        return cv2.Canny(cv2.blur(src, (3, 5)), 30.0, 90.0, apertureSize=3)
    if code == m.LOC_LAPLACIAN:  # LoG: Gaussian 5x5 then 5x5 Laplacian
        return cv2.convertScaleAbs(cv2.Laplacian(cv2.GaussianBlur(src, (5, 5), 0), cv2.CV_16S, ksize=5))
    if code == m.LOC_PREWITT:  # both directions: |(gx, gy)| with the textbook 3x3 kernels, no pre-filter
        f = src.astype(np.float64)
        p = np.pad(f, 1, mode="reflect")
        gx = (p[:-2, 2:] + p[1:-1, 2:] + p[2:, 2:]) - (p[:-2, :-2] + p[1:-1, :-2] + p[2:, :-2])
        gy = (p[2:, :-2] + p[2:, 1:-1] + p[2:, 2:]) - (p[:-2, :-2] + p[:-2, 1:-1] + p[:-2, 2:])
        return np.clip(np.round(np.hypot(gx, gy)), 0, 255).astype(np.uint8)


def _configure(code, dlg):
    from vgeoint.app.dialogs import image_filter as m

    if code == m.LOC_TB:
        dlg.averagingWidget.colSbx.setValue(7)
        dlg.averagingWidget.rowSbx.setValue(5)
    elif code == m.LOC_TV:
        dlg.medianWidget.kernelSbx.setValue(5)
    elif code == m.LOC_GAUSS:
        g = dlg.gaussianWidget
        g.colSbx.setValue(7)
        g.rowSbx.setValue(5)
        g.sigmaXSbx.setValue(1.5)
        g.sigmaYSbx.setValue(0.5)
    elif code == m.LOC_SOBEL:
        s = dlg.sobelWidget
        s.gaussFilterChbx.setChecked(True)
        s.colSbx.setValue(5)
        s.rowSbx.setValue(3)
        s.yAxisRbtn.setChecked(True)
        s.kernelSbx.setValue(5)
    elif code == m.LOC_LAPLACIAN:
        w = dlg.laplacianWidget
        assert dlg.stackedWidget.currentWidget() is w and not w.rowSbx.isEnabled()
        w.gaussFilterChbx.setChecked(True)
        w.rowSbx.setValue(5)
        w.colSbx.setValue(5)
        w.kernelCbx.setCurrentIndex(w.kernelCbx.findData(5))
    elif code == m.LOC_PREWITT:
        assert dlg.stackedWidget.currentWidget() is dlg.prewittWidget
        dlg.prewittWidget.bothAxesRbtn.setChecked(True)
    elif code == m.LOC_CANNY:
        c = dlg.cannyWidget
        c.averagingFilterChbx.setChecked(True)
        c.colSbx.setValue(3)
        c.rowSbx.setValue(5)
        c.lowThresholdSbx.setValue(30)  # high = 90


@pytest.mark.parametrize("code", ["LOC_TB", "LOC_TV", "LOC_GAUSS", "LOC_SOBEL", "LOC_SCHARR", "LOC_CANNY",
                                  "LOC_PREWITT", "LOC_LAPLACIAN"])
def test_filter_apply(filter_dialog, sample_raster, tmp_path, code):
    from qgis.core import QgsProject

    dlg = filter_dialog
    _select_filter(dlg, code)
    _configure(code, dlg)
    dlg.bandCbx.setCurrentIndex(1)
    out = tmp_path / f"{code}.tif"
    dlg.outputFileLedr.setText(str(out))
    n_layers = len(QgsProject.instance().mapLayers())
    completed = []
    dlg.complete.connect(lambda: completed.append(True))
    dlg.apply()

    arr, gt, proj, dtype = _read(out)
    src_arr, src_gt, _, _ = _read(sample_raster)
    assert dtype == gdal.GDT_Byte and arr.shape == (48, 64)
    np.testing.assert_allclose(gt, src_gt)
    assert "32648" in proj or "UTM zone 48N" in proj
    np.testing.assert_array_equal(arr, _expected(code, src_arr[1], dlg))
    assert completed and dlg.output_files() == [str(out)]
    # The dialog itself never adds layers; MainController does it via `complete`
    assert len(QgsProject.instance().mapLayers()) == n_layers


def test_canny_invalid_threshold_fails_without_writing(filter_dialog, sample_raster, tmp_path, no_modal):
    """The C++ wrote the unfiltered band and reported success; now: an error and no file."""
    from vgeoint.app.dialogs.image_filter import LOC_CANNY

    dlg = filter_dialog
    _select_filter(dlg, LOC_CANNY)
    dlg.cannyWidget.lowThresholdSbx.setValue(100)
    dlg.cannyWidget.highThresholdSbx.setValue(50)
    out = tmp_path / "canny.tif"
    dlg.outputFileLedr.setText(str(out))
    assert dlg.apply() is False
    assert not out.exists()
    assert dlg.cannyWidget.kernelSbx.maximum() == 7
    dlg.view()
    assert dlg.dstImageLbl.pixmap().isNull()


def test_filter_browse(filter_dialog, tmp_path, monkeypatch):
    from qgis.PyQt.QtWidgets import QFileDialog

    from vgeoint.common.utils import settings

    target = (tmp_path / "x.tif").as_posix()
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (target, ""))
    filter_dialog.browseBtn.click()
    assert filter_dialog.outputFileLedr.text() == target
    assert settings().value("AddRasterLayer/Dir") == tmp_path.as_posix()


# ------------------------------------------------------------------ color space
@pytest.fixture
def color_dialog(loaded, qtbot):
    from vgeoint.app.dialogs.color_space_convertion import ColorSpaceConvertionDialog

    w = loaded
    dlg = ColorSpaceConvertionDialog(w, w.map_canvas, w.layer_tree_view)
    qtbot.addWidget(dlg)
    return dlg


@pytest.mark.parametrize(
    "src_cs,dst_cs,code",
    [("RGB", "HSV", cv2.COLOR_BGR2HSV), ("RGB", "HLS", cv2.COLOR_BGR2HLS), ("HSV", "RGB", cv2.COLOR_HSV2BGR),
     ("HLS", "RGB", cv2.COLOR_HLS2BGR), ("RGB", "Lab", cv2.COLOR_BGR2Lab), ("Lab", "RGB", cv2.COLOR_Lab2BGR),
     ("RGB", "IHS", "bgr_to_ihs"), ("IHS", "RGB", "ihs_to_bgr")],
)
def test_color_space_convert(color_dialog, sample_raster, tmp_path, src_cs, dst_cs, code):
    dlg = color_dialog
    assert dlg.windowTitle() == "Chuyển đổi không gian màu"
    assert dlg.rasterLayerCbx.count() == 1
    dlg.fromColorCbx.setCurrentText(src_cs)
    dlg.toColorCbx.setCurrentText(dst_cs)
    out = tmp_path / "cs.tif"
    dlg.outputLedr.setText(str(out))
    completed = []
    dlg.complete.connect(lambda: completed.append(True))
    dlg.apply()

    arr, gt, _, dtype = _read(out)
    src, src_gt, _, _ = _read(sample_raster)
    assert dtype == gdal.GDT_Byte and arr.shape == (3, 48, 64)
    np.testing.assert_allclose(gt, src_gt)
    from vgeoint.app.dialogs import color_space_convertion as m

    convert = (lambda img: getattr(m, code)(img)) if isinstance(code, str) else (lambda img: cv2.cvtColor(img, code))
    if src_cs == "RGB":  # bands 1-2-3 = R, G, B -> OpenCV BGR
        dst = convert(np.dstack((src[2], src[1], src[0])))
        # result in the order of the name: H,S,V / H,L,S / L,a,b; IHS -> I,H,S (bgr_to_ihs gives H,S,I)
        expected = (dst[..., 2], dst[..., 0], dst[..., 1]) if dst_cs == "IHS" else (dst[..., 0], dst[..., 1], dst[..., 2])
    else:  # bands 1-2-3 = the channels in the order of the name
        cv_in = np.dstack((src[1], src[2], src[0])) if src_cs == "IHS" else np.dstack((src[0], src[1], src[2]))
        dst = convert(cv_in)
        expected = (dst[..., 2], dst[..., 1], dst[..., 0])  # BGR -> R, G, B
    np.testing.assert_array_equal(arr, np.stack(expected))
    ds = gdal.Open(str(out))
    assert [ds.GetRasterBand(i).GetDescription() for i in (1, 2, 3)] == list(m.CHANNELS[dst_cs])
    assert ds.GetMetadataItem("VGEOINT_COLOR_SPACE") == dst_cs
    ds = None
    assert completed and dlg.output_files() == [str(out)]
    assert "thành công" in dlg.noticeLbl.text()


def test_ihs_values_and_round_trip():
    from vgeoint.app.dialogs.color_space_convertion import bgr_to_ihs, ihs_to_bgr

    # 8-bit (H, S, I): grey has no saturation; pure red: I = 85, S = |(-60.1, 180.3)| = 190, H = 108.4° -> 77
    px = np.array([[[128, 128, 128], [0, 0, 255], [255, 0, 0]]], np.uint8)  # BGR: grey, red, blue
    hsi = bgr_to_ihs(px)
    assert hsi[0, 0, 1] == 0 and hsi[0, 0, 2] == 128
    assert tuple(hsi[0, 1]) == (77, 190, 85)
    assert hsi[0, 2, 1] == 120 and hsi[0, 2, 2] == 85  # blue: v1 = 2*sqrt(2)/6*255 = 120.2, v2 = 0 -> H = 0
    assert hsi[0, 2, 0] == 0
    rng = np.random.default_rng(0)
    img = rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)
    back = ihs_to_bgr(bgr_to_ihs(img))
    err = np.abs(back.astype(int) - img.astype(int))
    assert err.mean() < 1.5 and err.max() <= 6  # only the 8-bit rounding of H and S is lost


def test_cmyk_values_and_round_trip():
    from vgeoint.app.dialogs.color_space_convertion import cmyk_to_rgb, rgb_to_cmyk

    r, g, b = (np.array([[255, 0, 255, 128, 255]], np.uint8), np.array([[0, 0, 255, 128, 255]], np.uint8),
               np.array([[0, 0, 0, 128, 255]], np.uint8))  # red, black, yellow, grey, white
    c, m, y, k = rgb_to_cmyk([r, g, b])
    assert [tuple(int(v[0, i]) for v in (c, m, y, k)) for i in range(5)] == [
        (0, 255, 255, 0), (0, 0, 0, 255), (0, 0, 255, 0), (0, 0, 0, 127), (0, 0, 0, 0)]
    rng = np.random.default_rng(1)
    rgb = [rng.integers(0, 256, (32, 32), dtype=np.uint8) for _ in range(3)]
    back = cmyk_to_rgb(rgb_to_cmyk(rgb))
    assert max(int(np.abs(x.astype(int) - y.astype(int)).max()) for x, y in zip(back, rgb)) <= 2


def test_cmyk_dialog_writes_four_bands(color_dialog, sample_raster, tmp_path, window, qtbot):
    dlg = color_dialog
    dlg.toColorCbx.setCurrentText("CMYK")
    out = tmp_path / "cmyk.tif"
    dlg.outputLedr.setText(str(out))
    dlg.apply()
    arr, gt, _, dtype = _read(out)
    assert arr.shape == (4, 48, 64) and dtype == gdal.GDT_Byte
    # back to RGB needs a 4-band image: the 3-band sample is refused with the reason
    dlg.fromColorCbx.setCurrentText("CMYK")
    dlg.toColorCbx.setCurrentText("RGB")
    dlg.apply()
    assert "cần ít nhất 4 kênh" in dlg.noticeLbl.text()


def test_color_space_errors(color_dialog, sample_raster, tmp_path, window, qtbot):
    """Every failure says why, in the dialog and on the message bar."""
    dlg = color_dialog

    def reason():
        bar = window.message_bar.currentItem().text()
        assert "Chuyển đổi thất bại: " in dlg.noticeLbl.text() and "Chuyển đổi thất bại: " in bar
        return dlg.noticeLbl.text()

    dlg.apply()
    assert "Chưa chọn file lưu kết quả" in reason()

    dlg.outputLedr.setText(str(tmp_path / "x.tif"))
    dlg.fromColorCbx.setCurrentText("HSV")
    dlg.toColorCbx.setCurrentText("HLS")
    dlg.apply()
    assert "Không hỗ trợ chuyển HSV sang HLS" in reason()

    dlg.toColorCbx.setCurrentText("HSV")
    dlg.apply()
    assert "giống nhau" in reason()

    dlg.fromColorCbx.setCurrentText("RGB")
    dlg.outputLedr.setText(str(tmp_path / "khong_co" / "x.tif"))
    dlg.apply()
    assert "Thư mục lưu kết quả không tồn tại" in reason()


def test_color_space_reports_band_count_and_pixel_type(color_dialog, tmp_path, window):
    from qgis.core import QgsRasterLayer

    dlg = color_dialog
    out = str(tmp_path / "x.tif")
    one_band = QgsRasterLayer(make_raster(tmp_path / "mot_kenh.tif", bands=1), "mot_kenh")
    assert "chỉ có 1 kênh, cần ít nhất 3 kênh" in dlg.convert_color(one_band, "RGB", "HSV", out)
    uint16 = QgsRasterLayer(make_raster(tmp_path / "u16.tif", dtype="UInt16"), "u16")
    # RGB beyond 8 bit: stretched 2-98 % to 8 bit; a 16-bit "HSV" image is not one this tool made
    assert dlg.convert_color(uint16, "RGB", "HSV", out) is None
    ds = gdal.Open(out)
    assert ds.GetRasterBand(1).DataType == gdal.GDT_Byte and ds.GetMetadataItem("VGEOINT_INPUT_STRETCH")
    ds = None
    assert "phải là 8 bit" in dlg.convert_color(uint16, "HSV", "RGB", out)

    # raster 1 kênh -> thất bại
    from qgis.core import QgsProject

    QgsProject.instance().removeAllMapLayers()
    window.main_controller.add_raster(make_raster(tmp_path / "one.tif", bands=1))
    _sync_canvas(window)
    dlg.populate_raster_layers()
    dlg.fromColorCbx.setCurrentText("RGB")
    dlg.toColorCbx.setCurrentText("HSV")
    dlg.noticeLbl.clear()
    dlg.apply()
    assert "Chuyển đổi thất bại" in dlg.noticeLbl.text()


def test_color_space_band_choice_from_band_names(window, qtbot, tmp_path):
    """Sentinel-2 B02,B03,B04,B08: R, G, B = bands 3, 2, 1 (the C++ read bands 1-2-3 as R-G-B)."""
    from vgeoint.app.dialogs.color_space_convertion import ColorSpaceConvertionDialog, guess_bands

    assert guess_bands(["B02", "B03", "B04", "B08"], "RGB") == [3, 2, 1]
    assert guess_bands(["blue", "green", "red", "nir"], "RGB") == [3, 2, 1]
    assert guess_bands(["", "", ""], "RGB") == [1, 2, 3]
    assert guess_bands(["H", "S", "V"], "HSV") == [1, 2, 3] and guess_bands(["x"] * 4, "CMYK") == [1, 2, 3, 4]

    path = make_raster(tmp_path / "s2.tif", bands=4, dtype="UInt16", seed=7)
    ds = gdal.Open(path, 1)
    for i, name in enumerate(("B02", "B03", "B04", "B08"), start=1):
        ds.GetRasterBand(i).SetDescription(name)
    ds = None
    window.main_controller.add_raster(path)
    _sync_canvas(window)
    dlg = ColorSpaceConvertionDialog(window, window.map_canvas, window.layer_tree_view)
    qtbot.addWidget(dlg)
    dlg.rasterLayerCbx.setCurrentIndex(dlg.rasterLayerCbx.findText("s2"))
    assert [lbl.text() for lbl in dlg.channel_labels[:3]] == ["R:", "G:", "B:"]
    assert dlg.selected_bands() == [3, 2, 1] and "B04" in dlg.band_combos[0].currentText()
    dlg.toColorCbx.setCurrentText("HSV")
    dlg.outputLedr.setText(str(tmp_path / "hsv.png"))  # -> .tif
    dlg.apply()
    out = tmp_path / "hsv.tif"
    assert dlg.outputLedr.text() == str(out) and not (tmp_path / "hsv.png").exists()
    from vgeoint.app.dialogs.image_filter import stretch_u8

    src = gdal.Open(path)
    r, g, b = (stretch_u8(src.GetRasterBand(i).ReadAsArray()) for i in (3, 2, 1))
    src = None
    hsv = cv2.cvtColor(np.dstack((b, g, r)), cv2.COLOR_BGR2HSV)
    np.testing.assert_array_equal(_read(out)[0], np.moveaxis(hsv, -1, 0))
    # CMYK as source: four channel combos
    dlg.fromColorCbx.setCurrentText("CMYK")
    assert [lbl.text() for lbl in dlg.channel_labels] == ["C:", "M:", "Y:", "K:"]
    assert all(lbl.isVisibleTo(dlg) for lbl in dlg.channel_labels)


# ------------------------------------------------------------------ 16-bit / float images, no-data
def _s2_like(path, nodata=None):
    """1-band UInt16 reflectance-like raster, left 8 columns no-data when `nodata` is given."""
    ds = gdal.GetDriverByName("GTiff").Create(str(path), 64, 48, 1, gdal.GDT_UInt16)
    ds.SetGeoTransform((500000, 10, 0, 2300000, 0, -10))
    from osgeo import osr

    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32648)
    ds.SetProjection(srs.ExportToWkt())
    data = np.random.default_rng(5).integers(300, 9000, size=(48, 64)).astype(np.uint16)
    if nodata is not None:
        data[:, :8] = nodata
        ds.GetRasterBand(1).SetNoDataValue(nodata)
    ds.GetRasterBand(1).WriteArray(data)
    ds = None
    return str(path), data


@pytest.fixture
def wide_dialog(window, qtbot, tmp_path):
    from vgeoint.app.dialogs.image_filter import ImageFilterDialog

    path, data = _s2_like(tmp_path / "s2.tif")
    nd_path, nd_data = _s2_like(tmp_path / "s2nd.tif", nodata=0)
    for p in (path, nd_path):
        window.main_controller.add_raster(p)
    _sync_canvas(window)
    dlg = ImageFilterDialog(window, window.map_canvas, window.layer_tree_view)
    qtbot.addWidget(dlg)
    dlg.data = {"s2": data, "s2nd": nd_data}
    return dlg


def _layer(dlg, name):
    dlg.rasterLayerCbx.setCurrentIndex(dlg.rasterLayerCbx.findText(name))


def test_filter_uint16_keeps_values(wide_dialog, tmp_path, no_modal):
    from vgeoint.app.dialogs import image_filter as m

    dlg = wide_dialog
    _layer(dlg, "s2")
    assert dlg._src_image.dtype == np.uint16 and not dlg.srcImageLbl.pixmap().isNull()
    src = dlg.data["s2"]

    _select_filter(dlg, m.LOC_TB)
    dlg.averagingWidget.colSbx.setValue(3)
    dlg.averagingWidget.rowSbx.setValue(3)
    out = tmp_path / "mean.png"  # -> GeoTIFF .tif
    dlg.outputFileLedr.setText(str(out))
    assert dlg.apply()
    arr, gt, proj, dtype = _read(tmp_path / "mean.tif")
    assert not out.exists() and dlg.outputFileLedr.text() == str(tmp_path / "mean.tif")
    assert dtype == gdal.GDT_UInt16 and gt == (500000, 10, 0, 2300000, 0, -10) and "32648" in proj
    expected = np.rint(cv2.blur(src.astype(np.float32), (3, 3)))
    assert np.abs(arr.astype(np.int32) - expected).max() <= 1  # reflectance values kept, not 0..255
    assert arr.max() > 255

    _select_filter(dlg, m.LOC_TV)
    dlg.medianWidget.kernelSbx.setValue(7)  # beyond cv2.medianBlur's 16-bit limit (3/5)
    dlg.outputFileLedr.setText(str(tmp_path / "median.tif"))
    assert dlg.apply()
    arr = _read(tmp_path / "median.tif")[0]
    p = np.pad(src, 3, mode="reflect")
    win = np.lib.stride_tricks.sliding_window_view(p, (7, 7))
    np.testing.assert_array_equal(arr, np.median(win.reshape(48, 64, -1), axis=2).astype(np.uint16))

    _select_filter(dlg, m.LOC_SOBEL)
    dlg.outputFileLedr.setText(str(tmp_path / "sobel.tif"))
    assert dlg.apply()
    arr, _, _, dtype = _read(tmp_path / "sobel.tif")
    assert dtype == gdal.GDT_Float32 and arr.max() > 255

    _select_filter(dlg, m.LOC_CANNY)
    dlg.outputFileLedr.setText(str(tmp_path / "canny.tif"))
    assert dlg.apply()
    arr, _, _, dtype = _read(tmp_path / "canny.tif")
    assert dtype == gdal.GDT_Byte and set(np.unique(arr)) <= {0, 255}


def test_filter_nodata_stays_nodata(wide_dialog, tmp_path, no_modal):
    from vgeoint.app.dialogs import image_filter as m

    dlg = wide_dialog
    _layer(dlg, "s2nd")
    _select_filter(dlg, m.LOC_GAUSS)
    dlg.outputFileLedr.setText(str(tmp_path / "g.tif"))
    assert dlg.apply()
    ds = gdal.Open(str(tmp_path / "g.tif"))
    arr, nodata = ds.ReadAsArray(), ds.GetRasterBand(1).GetNoDataValue()
    ds = None
    src = dlg.data["s2nd"]
    assert nodata == 0 and (arr[:, :8] == 0).all()
    # the no-data zeros do not darken the pixels next to them (normalized convolution)
    assert arr[:, 8].mean() > 0.8 * src[:, 8:12].mean()


def test_filter_preview_cleared_for_unreadable_band(wide_dialog, monkeypatch):
    from vgeoint.app.dialogs import image_filter as m

    dlg = wide_dialog
    _layer(dlg, "s2")
    assert dlg._src_image is not None
    monkeypatch.setattr(m, "read_band", lambda layer, band: None)
    _layer(dlg, "s2nd")
    assert dlg._src_image is None and dlg.srcImageLbl.pixmap().isNull()
