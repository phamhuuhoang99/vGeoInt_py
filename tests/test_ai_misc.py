"""AutoClassification, MotionDetection, ImageBlending and GoogleEarthEngine dialogs.

Fast tests run fake scripts with the test interpreter; `pytest -m slow` runs the real scripts in the ai
environment (Random Forest model, Orfeo Toolbox).
"""

import json
import os
import sys
import textwrap
import time
from pathlib import Path

import numpy as np
import pytest
from osgeo import gdal

from tests.conftest import make_raster

AI_PYTHON = Path(__file__).resolve().parents[1] / ".pixi" / "envs" / "ai" / "python.exe"
OTB_LAUNCHER = Path(r"C:\OTB-9.1.0-Win64\bin\otbcli_Pansharpening.bat")

# Shared helpers available to every fake script.
FAKE_HEADER = textwrap.dedent(
    """
    import argparse, json, os, sys, time
    import numpy as np
    from osgeo import gdal
    from vgeoint.ai.scripts._events import progress, result

    def read(path, band=1):
        ds = gdal.Open(path)
        return ds.GetRasterBand(band).ReadAsArray()

    def write(path, arrays, gdal_type=gdal.GDT_Byte, colors=None):
        h, w = arrays[0].shape
        ds = gdal.GetDriverByName("GTiff").Create(path, w, h, len(arrays), gdal_type)
        ds.SetGeoTransform((500000, 10, 0, 2300000, 0, -10))
        for i, a in enumerate(arrays, 1):
            ds.GetRasterBand(i).WriteArray(a)
        if colors:
            ct = gdal.ColorTable()
            for value, rgba in colors.items():
                ct.SetColorEntry(value, rgba)
            ds.GetRasterBand(1).SetRasterColorTable(ct)
        ds = None
    """
)


@pytest.fixture
def fake_scripts(tmp_path, monkeypatch):
    """Return write(name, body): installs a fake script run by the test interpreter."""
    from vgeoint.ai import runner

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    monkeypatch.setattr(runner, "SCRIPTS_DIR", scripts)
    monkeypatch.setenv("VGEOINT_AI_PYTHON", sys.executable)

    def write(name: str, body: str):
        (scripts / name).write_text(FAKE_HEADER + textwrap.dedent(body), encoding="utf-8")

    return write


@pytest.fixture
def boxes(monkeypatch):
    """Record QMessageBox static calls and QMessageBox.exec() instead of blocking."""
    from qgis.PyQt.QtWidgets import QMessageBox

    calls = []
    Btn = QMessageBox.StandardButton
    for name in ("question", "warning", "information", "critical"):
        monkeypatch.setattr(
            QMessageBox, name, lambda *a, _n=name, **k: (calls.append((_n, a[1], a[2])), Btn.Ok)[1]
        )
    monkeypatch.setattr(QMessageBox, "exec", lambda self: calls.append(("exec", self.text(), self.detailedText())))
    return calls


def add_raster(window, path):
    """Add a raster and let the layer tree bridge update the canvas layers (deferred)."""
    from qgis.PyQt.QtWidgets import QApplication

    window.main_controller.add_raster(path)
    QApplication.processEvents()


def layer_names():
    from qgis.core import QgsProject

    return sorted(l.name() for l in QgsProject.instance().mapLayers().values())


def s2_raster(path, seed=0, width=48, height=32):
    """10-band UInt16 raster with Sentinel-2 like reflectances (the Random Forest expects 10 features)."""
    ds = gdal.GetDriverByName("GTiff").Create(str(path), width, height, 10, gdal.GDT_UInt16)
    ds.SetGeoTransform((500000, 10, 0, 2300000, 0, -10))
    from osgeo import osr

    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32648)
    ds.SetProjection(srs.ExportToWkt())
    rng = np.random.default_rng(seed)
    for b in range(1, 11):
        ds.GetRasterBand(b).WriteArray(rng.integers(100, 4000, size=(height, width)).astype(np.uint16))
    ds = None
    return str(path)


# ======================================================================= AutoClassification
FAKE_AUTO_CLASSIFICATION = """
p = argparse.ArgumentParser()
p.add_argument("--input"); p.add_argument("--model"); p.add_argument("--output")
p.add_argument("--colored", action="store_true")
a = p.parse_args()
if open(a.model).read() == "fail":
    print("Lỗi: mô hình hỏng", file=sys.stderr)
    sys.exit(1)
if open(a.model).read() == "slow":
    time.sleep(30)
print("[OK] Mô hình đã được tải thành công từ: " + a.model)
print("Kích thước ảnh: 48x64 với 3 kênh.")
print("WARNING: giả lập")
src = read(a.input)
classes = (src % 4 + 1).astype(np.float32)
write(a.output, [classes], gdal.GDT_Float32)
print("[OK] Kết quả phân loại đã được lưu tại: " + a.output)
colored = None
if a.colored:
    colored = a.output.replace(".tif", "_unique_values.tif")
    write(colored, [classes.astype(np.uint8)], colors={1: (180, 0, 0, 255), 2: (0, 180, 0, 255)})
    print("1: Dân cư (Đỏ nhạt)")
result(output=os.path.abspath(a.output), colored=os.path.abspath(colored) if colored else None)
"""


def _auto_classification(window):
    from vgeoint.app.dialogs.auto_classification import AutoClassificationDialog

    return AutoClassificationDialog(window, window.map_canvas, window.layer_tree_view)


def _log(dlg_text_edit):
    return dlg_text_edit.toPlainText()


def test_auto_classification_ui(window, tmp_path, boxes):
    dlg = _auto_classification(window)
    assert dlg.windowTitle() == "Phân loại tự động"
    assert dlg.modelComboBox.currentText() == "Random Forest"
    assert dlg.get_model_path().endswith("random_forest_model_s2.joblib")
    assert not dlg.okButton.isEnabled()
    assert "[CẢNH BÁO] Không tìm thấy layer ảnh nào trong dự án" in _log(dlg.logTextEdit)
    assert not hasattr(dlg, "complete")  # results are added by the dialog itself

    add_raster(window, make_raster(tmp_path / "scene.tif"))
    dlg = _auto_classification(window)
    log = _log(dlg.logTextEdit)
    assert "[HỆ THỐNG] Hệ thống phân loại tự động đã sẵn sàng" in log
    assert "Đã chọn layer: scene" in log and "Đã tìm thấy 1 layer ảnh" in log
    assert dlg.okButton.isEnabled()
    assert Path(dlg.outputPathLineEdit.text()) == tmp_path / "scene_classified.tif"

    dlg.model_path = str(tmp_path / "missing.joblib")
    dlg.apply()
    assert boxes[-1] == ("warning", "Cảnh báo", "Vui lòng chọn một mô hình Random Forest hợp lệ")

    dlg.clearLogButton.click()
    assert _log(dlg.logTextEdit) == "[HỆ THỐNG] Đã xóa log"


def _run_auto(dlg, qtbot, timeout=20000):
    dlg.apply()
    qtbot.waitUntil(lambda: dlg._runner is not None and not dlg._runner.is_running() and dlg.okButton.isEnabled(),
                    timeout=timeout)


def test_auto_classification_run(window, tmp_path, fake_scripts, boxes, qtbot):
    fake_scripts("auto_classification.py", FAKE_AUTO_CLASSIFICATION)
    add_raster(window, make_raster(tmp_path / "scene.tif"))
    dlg = _auto_classification(window)
    model = tmp_path / "m.joblib"
    model.write_text("ok")
    dlg.model_path = str(model)

    _run_auto(dlg, qtbot)

    log = _log(dlg.logTextEdit)
    assert "=== BẮT ĐẦU QUÁ TRÌNH PHÂN LOẠI ===" in log
    assert "[XỬ LÝ] Đã khởi động quá trình phân loại" in log
    assert "[THÀNH CÔNG] ✅ Đã tải mô hình Random Forest" not in log  # "[OK] ..." does not start with it
    assert "[THÔNG TIN] ℹ️ Kích thước ảnh: 48x64 với 3 kênh." in log
    assert "[CẢNH BÁO] WARNING: giả lập" in log
    assert "[THÀNH CÔNG] 💾 Đã lưu kết quả phân loại" in log
    assert "[KẾT QUẢ] 🏷️ 1: Dân cư (Đỏ nhạt)" in log
    assert "=== QUÁ TRÌNH PHÂN LOẠI HOÀN TẤT ===" in log
    assert dlg.statusLabel.text() == "Hoàn tất"
    assert dlg.progressBar.isHidden()
    assert boxes[-1] == ("information", "Thành công", "Quá trình phân loại đã hoàn tất thành công!")
    assert "scene_classified" in layer_names() and "scene_classified_unique_values" in layer_names()
    assert dlg.output_files == [
        str(tmp_path / "scene_classified.tif"),
        str(tmp_path / "scene_classified_unique_values.tif"),
    ]


def test_auto_classification_without_auto_add(window, tmp_path, fake_scripts, boxes, qtbot):
    fake_scripts("auto_classification.py", FAKE_AUTO_CLASSIFICATION)
    add_raster(window, make_raster(tmp_path / "scene.tif"))
    dlg = _auto_classification(window)
    (tmp_path / "m.joblib").write_text("ok")
    dlg.model_path = str(tmp_path / "m.joblib")
    dlg.autoAddOutputCheckBox.setChecked(False)
    _run_auto(dlg, qtbot)
    assert (tmp_path / "scene_classified.tif").exists()
    assert not (tmp_path / "scene_classified_unique_values.tif").exists()  # no --colored
    assert layer_names() == ["scene"]


def test_auto_classification_failure_and_cancel(window, tmp_path, fake_scripts, boxes, qtbot):
    fake_scripts("auto_classification.py", FAKE_AUTO_CLASSIFICATION)
    add_raster(window, make_raster(tmp_path / "scene.tif"))
    dlg = _auto_classification(window)
    model = tmp_path / "m.joblib"
    model.write_text("fail")
    dlg.model_path = str(model)
    _run_auto(dlg, qtbot)
    log = _log(dlg.logTextEdit)
    assert "[LỖI] Lỗi: mô hình hỏng" in log  # stderr is shown (the C++ dialog dropped it)
    assert "=== QUÁ TRÌNH PHÂN LOẠI THẤT BẠI ===" in log
    assert dlg.statusLabel.text() == "Lỗi"
    assert boxes[-1][0] == "critical"

    model.write_text("slow")
    dlg.apply()
    qtbot.waitUntil(lambda: dlg._started, timeout=20000)
    assert not dlg.okButton.isEnabled()
    dlg.apply()  # still running
    assert boxes[-1] == ("warning", "Cảnh báo", "Quá trình xử lý đang chạy. Vui lòng đợi hoặc hủy quá trình hiện tại.")
    dlg.reject()
    assert not dlg._runner.is_running()


def test_auto_classification_python_missing(window, tmp_path, fake_scripts, boxes, qtbot, monkeypatch):
    monkeypatch.setenv("VGEOINT_AI_PYTHON", str(tmp_path / "nope" / "python.exe"))
    add_raster(window, make_raster(tmp_path / "scene.tif"))
    dlg = _auto_classification(window)
    (tmp_path / "m.joblib").write_text("ok")
    dlg.model_path = str(tmp_path / "m.joblib")
    _run_auto(dlg, qtbot)
    assert "❌ Lỗi khởi động Python process" in _log(dlg.logTextEdit)
    assert dlg.statusLabel.text() == "Xử lý thất bại!"
    assert boxes[-1][0] == "critical" and boxes[-1][2].startswith("Không thể khởi động quá trình Python")


# ======================================================================= MotionDetection
FAKE_MOTION = """
p = argparse.ArgumentParser()
for k in ("--before", "--after", "--output", "--model"):
    p.add_argument(k)
for k in ("--stats", "--summary", "--visualize"):
    p.add_argument(k, action="store_true")
a = p.parse_args()
json.dump(sys.argv[1:], open(a.output + ".args.json", "w"))
if "fail" in a.output:
    print("*** LOI: hỏng")
    print("Traceback: boom", file=sys.stderr)
    sys.exit(1)
before = read(a.before) % 4 + 1
after = read(a.after) % 4 + 1
change = (before * 10 + after).astype(np.uint8)
colored = a.output.replace(".tif", "_colored_unique_values.tif")
write(colored, [change], colors={11: (128, 128, 128, 255), 12: (144, 238, 144, 255)})
combined = colored.replace(".tif", "_with_legend.tif")
write(combined, [change, change, change])
stats = a.output.replace(".tif", "_statistics.csv")
open(stats, "w", encoding="utf-8-sig").write("Mã thay đổi,Số pixel\\n11,5\\n")
print(f"COLORED_OUTPUT_PATH: {colored}")
result(output=a.output, colored=colored, combined=combined, statistics=stats)
"""


@pytest.fixture
def motion_inputs(window, tmp_path):
    a = make_raster(tmp_path / "before.tif", bands=10, seed=1)  # the model's 10 Sentinel-2 bands
    b = make_raster(tmp_path / "after.tif", bands=10, seed=2)
    add_raster(window, a)
    add_raster(window, b)
    return a, b


def _motion(window):
    from vgeoint.app.dialogs.motion_detection import MotionDetectionDialog

    return MotionDetectionDialog(window, window.map_canvas, window.layer_tree_view)


def test_motion_detection_validation(window, motion_inputs, tmp_path, boxes, monkeypatch):
    from vgeoint.app.dialogs import motion_detection

    dlg = _motion(window)
    assert dlg.windowTitle().startswith("Phát hiện thay đổi lớp phủ mặt đất AI/ML")
    assert sorted(dlg.beforeRasterLayerCbx.itemText(i) for i in range(2)) == ["after", "before"]
    assert not hasattr(dlg, "complete")

    dlg.beforeRasterLayerCbx.setCurrentIndex(0)
    dlg.afterRasterLayerCbx.setCurrentIndex(0)
    dlg.aiProcessBtn.click()
    assert "Ảnh trước và sau phải khác nhau" in dlg.noticeLbl.text()

    dlg.afterRasterLayerCbx.setCurrentIndex(1)
    dlg.aiProcessBtn.click()
    assert "Chưa chọn đường dẫn lưu kết quả" in dlg.noticeLbl.text()

    dlg.outputLedr.setText(str(tmp_path / "out.tif"))
    rgb = make_raster(tmp_path / "rgb3.tif", bands=3)  # not the model's 10 bands: stopped with a clear notice
    add_raster(window, rgb)
    dlg.populate()
    dlg.beforeRasterLayerCbx.setCurrentIndex(dlg.beforeRasterLayerCbx.findText("rgb3"))
    dlg.afterRasterLayerCbx.setCurrentIndex(dlg.afterRasterLayerCbx.findText("after"))
    dlg.aiProcessBtn.click()
    assert "rgb3 không có 10 kênh" in dlg.noticeLbl.text() and "B8A" in dlg.noticeLbl.text()
    dlg.beforeRasterLayerCbx.setCurrentIndex(dlg.beforeRasterLayerCbx.findText("before"))

    monkeypatch.setattr(motion_detection, "model_path", lambda rel: tmp_path / "missing.joblib")
    dlg.aiProcessBtn.click()
    assert "KHÔNG TÌM THẤY MÔ HÌNH! models/random_forest_model_s2.joblib" in dlg.noticeLbl.text()
    assert boxes[-1][0] == "warning" and boxes[-1][1] == "Mô hình không tồn tại"
    assert str(tmp_path / "missing.joblib") in boxes[-1][2]


def _run_motion(dlg, qtbot, output, timeout=20000):
    dlg.beforeRasterLayerCbx.setCurrentIndex(dlg.beforeRasterLayerCbx.findText("before"))
    dlg.afterRasterLayerCbx.setCurrentIndex(dlg.afterRasterLayerCbx.findText("after"))
    dlg.outputLedr.setText(str(output))
    dlg.aiProcessBtn.click()  # a missing interpreter fails synchronously, otherwise the notice says "running"
    qtbot.waitUntil(lambda: dlg.noticeLbl.text() != "Đang chạy ML phát hiện thay đổi lớp phủ...", timeout=timeout)


def test_motion_detection_run(window, motion_inputs, tmp_path, fake_scripts, boxes, qtbot, monkeypatch):
    from vgeoint.app.dialogs import motion_detection

    fake_scripts("ai_motion_detection.py", FAKE_MOTION)
    model = tmp_path / "rf.joblib"
    model.write_text("x")
    monkeypatch.setattr(motion_detection, "model_path", lambda rel: model)
    dlg = _motion(window)
    out = tmp_path / "out.tif"
    noticed = []
    orig = dlg.noticeLbl.setText
    monkeypatch.setattr(dlg.noticeLbl, "setText", lambda t: (noticed.append(t), orig(t)))
    _run_motion(dlg, qtbot, out)
    assert noticed[0] == "Đang chạy ML phát hiện thay đổi lớp phủ..."

    assert "AI phát hiện thay đổi hoàn tất thành công!" in dlg.noticeLbl.text()
    args = json.loads(Path(str(out) + ".args.json").read_text())
    assert args == [
        "--before", motion_inputs[0], "--after", motion_inputs[1], "--output", str(out), "--model", str(model),
        "--stats", "--summary", "--visualize",
    ]
    assert dlg.colored_output_path == str(tmp_path / "out_colored_unique_values.tif")
    assert dlg.output_files == [
        str(out), str(tmp_path / "out_statistics.csv"), str(tmp_path / "out_colored_unique_values.tif")
    ]
    assert ("exec", "Thống kê thay đổi lớp phủ mặt đất (AI):", "Mã thay đổi,Số pixel\n11,5\n") in boxes
    names = layer_names()
    assert "Change Detection (Colored) - out_colored_unique_values" in names
    assert "out_colored_unique_values_with_legend (With Legend)" in names
    assert not any(n.startswith("Change Detection - ") for n in names)  # main output is never written


def test_motion_detection_failure(window, motion_inputs, tmp_path, fake_scripts, boxes, qtbot, monkeypatch):
    from vgeoint.app.dialogs import motion_detection

    fake_scripts("ai_motion_detection.py", FAKE_MOTION)
    (tmp_path / "rf.joblib").write_text("x")
    monkeypatch.setattr(motion_detection, "model_path", lambda rel: tmp_path / "rf.joblib")
    dlg = _motion(window)
    _run_motion(dlg, qtbot, tmp_path / "fail.tif")
    assert dlg.noticeLbl.text() == "<font color='red'>Lỗi Python: Traceback: boom</font>"
    assert layer_names() == ["after", "before"]

    monkeypatch.setenv("VGEOINT_AI_PYTHON", str(tmp_path / "nope.exe"))
    _run_motion(dlg, qtbot, tmp_path / "out.tif")
    assert "Không thể khởi động Python" in dlg.noticeLbl.text()


# ======================================================================= ImageBlending
FAKE_PANSHARPENING = """
pan, ms, out, method = sys.argv[1:5]
print("=== Starting Pansharpening ===")
print(f"Method: {method}")
json.dump(sys.argv[1:], open(out + ".args.json", "w"))
if "fail" in out:
    print("OTB error", file=sys.stderr)
    sys.exit(1)
src = gdal.Open(ms)
write(out, [src.GetRasterBand(i).ReadAsArray() for i in range(1, src.RasterCount + 1)])
print("✓ Pansharpening completed successfully!")
result(output=os.path.abspath(out))
"""


def _blending(window):
    from vgeoint.app.dialogs.image_blending import ImageBlendingDialog

    return ImageBlendingDialog(window)


def test_image_blending_ui(window, tmp_path, boxes):
    add_raster(window, make_raster(tmp_path / "pan.tif", bands=1))
    add_raster(window, make_raster(tmp_path / "ms.tif", bands=4))
    dlg = _blending(window)
    assert dlg.windowTitle() == "Trộn ảnh - Pansharpening"
    assert dlg.minimumSize().width() == 800
    assert sorted(dlg.pan_layer_combo.itemText(i) for i in range(dlg.pan_layer_combo.count())) == ["ms", "pan"]
    # 1-band layer -> PAN, multi-band -> MS; output next to the PAN image
    assert dlg.pan_layer_combo.currentText() == "pan" and dlg.multispectral_layer_combo.currentText() == "ms"
    assert dlg.output_path_edit.text() == str(tmp_path / "pan_tron.tif")
    assert dlg.pan_image_edit.isHidden() and not dlg.pan_layer_combo.isHidden()
    assert not dlg.radius_x_spin.isHidden() and dlg.lambda_spin.isHidden()
    assert dlg.radius_x_spin.value() == 9

    dlg.lmvm_radio.click()
    assert dlg.radius_x_spin.value() == 3 and dlg.radius_y_spin.value() == 3
    dlg.bayes_radio.click()
    assert dlg.radius_x_spin.isHidden() and not dlg.lambda_spin.isHidden() and not dlg.s_spin.isHidden()
    dlg.output_path_edit.setText(str(tmp_path / "o.tif"))
    args = dlg.build_command_arguments()
    assert args[2:] == [str(tmp_path / "o.tif"), "bayes", "lambda_weight", "0.9999", "s", "1.00"]

    dlg.reset_btn.click()
    assert dlg.rcs_radio.isChecked() and dlg.radius_x_spin.value() == 9
    assert dlg.output_path_edit.text() == str(tmp_path / "pan_tron.tif")
    assert dlg.log_output.toPlainText().endswith("Đã đặt lại tham số về giá trị mặc định.")

    dlg.use_layer_input.setChecked(False)
    assert not dlg.pan_image_edit.isHidden() and dlg.pan_layer_combo.isHidden()
    assert dlg.output_path_edit.text().endswith("/pansharpening_output.tif")  # no PAN file yet
    dlg.process_btn.click()
    assert boxes[-1] == ("warning", "Lỗi", "Vui lòng chọn ảnh toàn sắc và ảnh đa phổ.")
    dlg.pan_image_edit.setText(str(tmp_path / "x.tif"))
    dlg.multispectral_image_edit.setText(str(tmp_path / "y.tif"))
    dlg.process_btn.click()
    assert boxes[-1] == ("warning", "Lỗi", "Tệp đầu vào không tồn tại.")


def _run_blending(dlg, qtbot, timeout=20000):
    dlg.process_btn.click()
    assert not dlg.process_btn.isEnabled()
    qtbot.waitUntil(lambda: dlg.process_btn.isEnabled(), timeout=timeout)


def test_image_blending_run(window, tmp_path, fake_scripts, boxes, qtbot):
    fake_scripts("pansharpening_script.py", FAKE_PANSHARPENING)
    pan = make_raster(tmp_path / "pan.tif", bands=1)
    ms = make_raster(tmp_path / "ms.tif", bands=4)
    add_raster(window, pan)
    add_raster(window, ms)
    dlg = _blending(window)
    dlg.pan_layer_combo.setCurrentIndex(dlg.pan_layer_combo.findText("pan"))
    dlg.multispectral_layer_combo.setCurrentIndex(dlg.multispectral_layer_combo.findText("ms"))
    out = tmp_path / "sharp.tif"
    dlg.output_path_edit.setText(str(out))
    _run_blending(dlg, qtbot)

    assert json.loads(Path(str(out) + ".args.json").read_text()) == [pan, ms, str(out), "rcs", "radiusx", "9", "radiusy", "9"]
    log = dlg.log_output.toPlainText()
    for text in ("Bắt đầu quá trình trộn ảnh...", "Đang chạy OTB Pansharpening...", "Method: rcs",
                 "✓ Quá trình trộn ảnh hoàn thành thành công!", "✓ Đã thêm layer vào bản đồ."):
        assert text in log
    assert boxes[-1] == ("information", "Thành công", "Quá trình trộn ảnh đã hoàn thành thành công!")
    assert "Pansharpened Image" in layer_names()
    assert dlg.progress_bar.isHidden()

    dlg.output_path_edit.setText(str(tmp_path / "fail.tif"))
    _run_blending(dlg, qtbot)
    assert "✗ Quá trình thất bại: OTB error" in dlg.log_output.toPlainText()
    assert boxes[-1] == ("critical", "Lỗi", "Quá trình trộn ảnh thất bại. Xem nhật ký để biết chi tiết.")


def _georaster(path, bands, width, height, pixel, dtype=gdal.GDT_UInt16):
    from osgeo import osr

    ds = gdal.GetDriverByName("GTiff").Create(str(path), width, height, bands, dtype)
    ds.SetGeoTransform((500000, pixel, 0, 2300000, 0, -pixel))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32648)
    ds.SetProjection(srs.ExportToWkt())
    yy, xx = np.mgrid[0:height, 0:width]
    for b in range(1, bands + 1):
        ds.GetRasterBand(b).WriteArray((500 + 20 * b * (xx + yy)).astype(np.uint16))
    ds = None
    return str(path)


def test_image_blending_checks(window, tmp_path, boxes, qtbot):
    from qgis.core import QgsProject

    pan = make_raster(tmp_path / "pan.tif", bands=1)
    ms = make_raster(tmp_path / "ms.tif", bands=4)
    add_raster(window, ms)
    add_raster(window, pan)
    layer = next(l for l in QgsProject.instance().mapLayers().values() if l.name() == "pan")
    QgsProject.instance().layerTreeRoot().findLayer(layer.id()).setItemVisibilityChecked(False)
    window.layer_tree_map_canvas_bridge.setCanvasLayers()
    dlg = _blending(window)
    assert dlg.pan_layer_combo.currentText() == "pan"  # hidden layer listed and chosen as PAN (1 band)
    assert dlg.multispectral_layer_combo.currentText() == "ms"

    def refused(text):
        dlg.process_btn.click()
        assert dlg.process_btn.isEnabled() and boxes[-1][0] == "warning" and text in boxes[-1][2], boxes[-1]

    dlg.multispectral_layer_combo.setCurrentIndex(dlg.multispectral_layer_combo.findText("pan"))
    refused("phải là hai ảnh khác nhau")
    dlg.multispectral_layer_combo.setCurrentIndex(dlg.multispectral_layer_combo.findText("ms"))
    dlg.output_path_edit.setText(pan)
    refused("trùng với ảnh đầu vào")
    other = make_raster(tmp_path / "old_result.tif", bands=4)
    add_raster(window, other)
    dlg.output_path_edit.setText(other)
    refused("đang được mở trên bản đồ (lớp «old_result»)")
    dlg.output_path_edit.setText(str(tmp_path / "khong_co" / "x.tif"))
    refused("Thư mục của tệp đầu ra không tồn tại")
    # .png/.jpg would be written as 8 bit by OTB: always GeoTIFF
    dlg.output_path_edit.setText(str(tmp_path / "kq.png"))
    assert dlg.validate_inputs() and dlg.output_path_edit.text() == str(tmp_path / "kq.tif")
    assert dlg.build_command_arguments()[:3] == [pan, ms, str(tmp_path / "kq.tif")]
    # a typed output is kept when the PAN layer changes; the automatic one follows it
    dlg.pan_layer_combo.setCurrentIndex(dlg.pan_layer_combo.findText("ms"))
    assert dlg.output_path_edit.text() == str(tmp_path / "kq.tif")
    dlg.reset_btn.click()
    assert dlg.output_path_edit.text() == str(tmp_path / "ms_tron.tif")
    dlg.pan_layer_combo.setCurrentIndex(dlg.pan_layer_combo.findText("pan"))
    assert dlg.output_path_edit.text() == str(tmp_path / "pan_tron.tif")


FAKE_PANSHARPENING_CHILD = """
import subprocess
marker = sys.argv[3] + ".child"
subprocess.Popen([sys.executable, "-c", "import sys, time; time.sleep(4); open(sys.argv[1], 'w').write('x')", marker])
print("child started", flush=True)
time.sleep(60)
"""


def test_image_blending_close_stops_children(window, tmp_path, fake_scripts, boxes, qtbot):
    """Closing the dialog stops the script and what it started (Orfeo Toolbox kept running before)."""
    fake_scripts("pansharpening_script.py", FAKE_PANSHARPENING_CHILD)
    add_raster(window, make_raster(tmp_path / "pan.tif", bands=1))
    add_raster(window, make_raster(tmp_path / "ms.tif", bands=4))
    dlg = _blending(window)
    dlg.show()  # shown with exec() in the app: the "Đóng" button / title bar close end in done()
    out = tmp_path / "sharp.tif"
    dlg.output_path_edit.setText(str(out))
    dlg.process_btn.click()
    qtbot.waitUntil(lambda: "child started" in dlg.log_output.toPlainText(), timeout=20000)
    dlg.close()
    assert not dlg.runner.is_running()
    time.sleep(6)
    assert not Path(str(out) + ".child").exists()


def test_pansharpening_script_refuses_bad_inputs(tmp_path):
    """Checks done by the script before OTB runs (no OTB needed: they fail first)."""
    import subprocess

    from vgeoint.common.paths import SCRIPTS_DIR

    pan = make_raster(tmp_path / "pan.tif", bands=1)
    ms = make_raster(tmp_path / "ms.tif", bands=4)
    far = make_raster(tmp_path / "far.tif", bands=4)
    ds = gdal.Open(far, gdal.GA_Update)
    ds.SetGeoTransform((900000, 10, 0, 2300000, 0, -10))
    ds = None
    old = tmp_path / "old.tif"
    old.write_bytes(b"old result")

    def run(*args):
        r = subprocess.run([sys.executable, str(SCRIPTS_DIR / "pansharpening_script.py"), *map(str, args), "rcs"],
                           capture_output=True, text=True, encoding="utf-8", timeout=120,
                           env={**os.environ, "VGEOINT_OTB_DIR": str(OTB_LAUNCHER.parents[1])})
        return r.returncode, r.stderr.strip().splitlines()[-1] if r.stderr.strip() else ""

    if not OTB_LAUNCHER.exists():
        assert run(pan, ms, old)[1].startswith("Chưa cài Orfeo Toolbox")
        return
    assert run(pan, pan, tmp_path / "o.tif") == (1, "Ảnh toàn sắc và ảnh đa phổ phải là hai ảnh khác nhau")
    assert run(pan, ms, pan) == (1, "File kết quả trùng với ảnh đầu vào")
    assert run(ms, pan, tmp_path / "o.tif") == (1, "Ảnh toàn sắc phải có 1 kênh (ảnh đã chọn có 4 kênh)")
    assert run(pan, far, old) == (1, "Ảnh toàn sắc và ảnh đa phổ không chồng lên nhau (khác khu vực)")
    assert old.read_bytes() == b"old result"  # refused before touching anything


def test_pansharpening_finds_otb(tmp_path):
    """OTB lookup of pansharpening_script.py (run in a subprocess: importing it rewraps sys.stdout)."""
    import subprocess

    from vgeoint.common.paths import CONFIG_DIR, SCRIPTS_DIR

    code = (
        "import json, os, sys; sys.path.insert(0, sys.argv[1]); import pansharpening_script as ps; "
        "print(json.dumps([ps.OTB_LAUNCHER, ps.find_otb_executable(), 'PROJ_DATA' in ps.otb_environment()]))"
    )

    def run(**env):
        out = subprocess.run([sys.executable, "-c", code, str(SCRIPTS_DIR)], capture_output=True, text=True,
                             env={**os.environ, "PROJ_DATA": "x", **env}, timeout=60)
        assert out.returncode == 0, out.stderr
        return json.loads(out.stdout.strip().splitlines()[-1])

    launcher, found, has_proj = run()
    assert not has_proj
    configured = json.loads((CONFIG_DIR / "image_blending_config.json").read_text(encoding="utf-8"))["otb_path"]
    if os.path.exists(configured):
        assert found == configured

    fake = tmp_path / "otb" / "bin"
    fake.mkdir(parents=True)
    (fake / launcher).write_text("")
    assert run(VGEOINT_OTB_DIR=str(tmp_path / "otb"))[1] == str(fake / launcher)


# ======================================================================= GoogleEarthEngine
FAKE_GEE = """
p = argparse.ArgumentParser()
for k in ("--project_id", "--region", "--output", "--data_id", "--collection", "--start", "--end",
          "--cloud_property", "--max_cloud", "--method", "--bands", "--scale", "--name"):
    p.add_argument(k)
p.add_argument("--filter", action="append")
p.add_argument("--list", action="store_true")
p.add_argument("--check", action="store_true")
a = p.parse_args()
json.dump(sys.argv[1:], open(os.environ["GEE_ARGS_FILE"], "w"))
if a.project_id == "bad-project":
    print("[12:00:00] [ERROR] Cannot connect to project bad-project: Caller does not have required permission")
    sys.exit(1)
print(f"[12:00:00] [OK] Connected to Earth Engine with project: {a.project_id}")
if a.check:
    result(project=a.project_id)
    sys.exit(0)
if a.list:
    result(total=3, images=[
        {"id": "COPERNICUS/S2_SR_HARMONIZED/20250214T032001_T48QWJ", "date": "2025-02-14 03:35", "cloud": 0.8},
        {"id": "COPERNICUS/S2_SR_HARMONIZED/20250301T031539_T48QWJ", "date": "2025-03-01 03:35", "cloud": 4.2},
    ])
    sys.exit(0)
if a.data_id == "bad":
    print("[12:00:01] [ERROR] Image not found")
    print("ee.EEException: not found", file=sys.stderr)
    sys.exit(1)
os.makedirs(a.output, exist_ok=True)
path = os.path.join(a.output, "COPERNICUS_S2_20250101.tif")
write(path, [np.full((20, 30), 7, np.uint8)] * 3)
print(f"[12:00:02] [OK] Completed! File downloaded successfully to: {path}")
result(output=path)
"""


@pytest.fixture
def gee(window, tmp_path, fake_scripts, monkeypatch):
    """The dialog, logged in, with project "my-project" and the fake script recording its arguments."""
    from vgeoint.app.dialogs import google_earth_engine

    from vgeoint.common.utils import settings

    settings().remove("GoogleEarthEngine")  # remembered project / region of earlier tests
    fake_scripts("gee_download.py", FAKE_GEE)
    args_file = tmp_path / "gee_args.json"
    monkeypatch.setenv("GEE_ARGS_FILE", str(args_file))
    (tmp_path / "credentials").write_text("{}")
    monkeypatch.setattr(google_earth_engine, "credentials_path", lambda: tmp_path / "credentials")
    dlg = google_earth_engine.GoogleEarthEngineDialog(window, window.map_canvas, window.layer_tree_view)
    dlg.project_combo.setCurrentText("my-project")
    dlg.output_path_edit.setText(str(tmp_path / "dl"))
    dlg.args = lambda: json.loads(args_file.read_text())
    return dlg


def _wait(dlg, qtbot):
    qtbot.waitUntil(lambda: dlg.download_btn.isEnabled(), timeout=20000)


def test_gee_defaults_and_choices(window, tmp_path, monkeypatch):
    from qgis.PyQt.QtWidgets import QPushButton

    from vgeoint.app.dialogs import google_earth_engine
    from vgeoint.app.dialogs.google_earth_engine import DATASETS, GoogleEarthEngineDialog

    from vgeoint.common.utils import settings

    settings().remove("GoogleEarthEngine")
    monkeypatch.setattr(google_earth_engine, "credentials_path", lambda: tmp_path / "none")
    dlg = GoogleEarthEngineDialog(window, window.map_canvas, window.layer_tree_view)
    assert dlg.windowTitle() == "Tải ảnh từ Google Earth Engine"
    assert not dlg.is_logged_in and "Chưa đăng nhập" in dlg.login_label.text()
    assert dlg.project_id() == "root-clover-471000-e0"
    assert dlg.region_text() == "105.7,20.9,106,21.1"  # empty map: the C++ default region
    assert dlg.auto_add_output_files() and not hasattr(dlg, "complete")
    assert [dlg.dataset_combo.itemText(i) for i in range(dlg.dataset_combo.count())] == [d.name for d in DATASETS]
    assert dlg.bands() == "B4,B3,B2" and dlg.scale_spin.value() == 10 and dlg.method() == "least_cloudy"
    assert "MB" in dlg.estimate_label.text()

    dlg.dataset_combo.setCurrentIndex(1)  # Landsat 9
    assert dlg.bands() == "SR_B4,SR_B3,SR_B2" and dlg.scale_spin.value() == 30
    dlg.dataset_combo.setCurrentIndex(4)  # DEM: no dates, no cloud, no search
    assert not dlg.start_date.isEnabled() and not dlg.cloud_spin.isEnabled() and not dlg.search_btn.isEnabled()
    assert dlg.method() == "mosaic"
    # Labels of the QGIS extent widget are in Vietnamese
    texts = [w.text() for w in dlg.extent_widget.findChildren(QPushButton) if w.isVisibleTo(dlg)]
    assert "Vẽ trên bản đồ" in texts and "Layout Map" not in texts


def test_gee_estimate_warns_over_download_limit(gee):
    from qgis.core import QgsRectangle

    gee.extent_widget.setOutputExtentFromUser(QgsRectangle(105, 20, 107, 22), gee.extent_widget.outputCrs())
    assert "Quá giới hạn" in gee.estimate_label.text()
    gee.scale_spin.setValue(200)
    assert "Quá giới hạn" not in gee.estimate_label.text()


def test_gee_validation(gee, boxes):
    gee.is_logged_in = False
    gee.download_btn.click()
    assert boxes[-1] == ("warning", "Cảnh báo", "Vui lòng đăng nhập trước!")
    gee.is_logged_in = True
    gee.project_combo.setCurrentText("")
    gee.download_btn.click()
    assert boxes[-1] == ("warning", "Cảnh báo", "Vui lòng nhập Project!")
    gee.project_combo.setCurrentText("p")
    gee.start_date.setDate(gee.end_date.date().addDays(1))
    gee.search_btn.click()
    assert boxes[-1] == ("warning", "Cảnh báo", "Ngày bắt đầu phải trước ngày kết thúc!")


@pytest.mark.parametrize("code, ok", [("print('ok')", True), ("import sys; sys.exit(1)", False)])
def test_gee_login(gee, boxes, qtbot, monkeypatch, code, ok):
    from vgeoint.app.dialogs import google_earth_engine

    monkeypatch.setattr(google_earth_engine, "AUTH_ARGUMENTS", ["-c", code])
    gee.is_logged_in = False
    gee.login_btn.click()
    qtbot.waitUntil(lambda: len(boxes) > 0, timeout=20000)
    if ok:
        assert boxes == [("information", "Thành công", "Đăng nhập thành công!")]
        assert gee.is_logged_in and gee.login_btn.text() == "Đăng nhập lại"
    else:
        assert boxes == [("warning", "Lỗi", "Đăng nhập thất bại!")]
        assert not gee.is_logged_in and gee.login_btn.text() == "Đăng nhập"
    assert gee.login_btn.isEnabled()


@pytest.mark.skipif(not AI_PYTHON.exists(), reason="ai environment not installed")
def test_gee_auth_command_is_the_earthengine_cli(qgis_app):
    """AUTH_ARGUMENTS reaches `earthengine authenticate` in the ai env (checked with --help, no network)."""
    import subprocess

    from vgeoint.app.dialogs.google_earth_engine import AUTH_ARGUMENTS

    assert AUTH_ARGUMENTS[-2:] == ["authenticate", "--force"]
    out = subprocess.run([str(AI_PYTHON), *AUTH_ARGUMENTS[:-1], "--help"], capture_output=True, text=True,
                         timeout=120)
    assert out.returncode == 0, out.stderr
    assert "usage: earthengine authenticate" in out.stdout and "--force" in out.stdout


def test_gee_check_project_remembers_it(gee, boxes, qtbot):
    from vgeoint.common.utils import settings

    gee.check_project_btn.click()
    _wait(gee, qtbot)
    assert gee.args()[:2] == ["--project_id", "my-project"] and "--check" in gee.args()
    assert boxes[-1][0] == "information" and "my-project" in boxes[-1][2]
    assert settings().value("GoogleEarthEngine/Projects").split("|")[0] == "my-project"

    gee.project_combo.setCurrentText("bad-project")
    gee.check_project_btn.click()
    _wait(gee, qtbot)
    assert boxes[-1][0] == "warning" and "Caller does not have required permission" in boxes[-1][2]


def test_gee_search_then_download_selected_image(gee, boxes, qtbot):
    from qgis.PyQt.QtCore import QDate

    gee.start_date.setDate(QDate(2025, 1, 1))
    gee.end_date.setDate(QDate(2025, 3, 31))
    gee.cloud_spin.setValue(30)
    gee.search_btn.click()
    _wait(gee, qtbot)
    assert gee.args() == [
        "--project_id", "my-project", "--region", "105.7,20.9,106,21.1",
        "--collection", "COPERNICUS/S2_SR_HARMONIZED", "--start", "2025-01-01", "--end", "2025-04-01",
        "--cloud_property", "CLOUDY_PIXEL_PERCENTAGE", "--max_cloud", "30", "--list",
    ]
    assert gee.images_table.rowCount() == 2 and gee.images_table.item(1, 1).text() == "4.2 %"
    assert gee.status_label.text() == "Tìm thấy 3 ảnh (hiện 2 ảnh ít mây nhất)"

    gee.images_table.selectRow(1)
    assert "20250301T031539_T48QWJ" in gee.selection_label.text()
    gee.download_btn.click()
    _wait(gee, qtbot)
    args = gee.args()
    assert args[args.index("--data_id") + 1] == "COPERNICUS/S2_SR_HARMONIZED/20250301T031539_T48QWJ"
    assert args[args.index("--bands") + 1] == "B4,B3,B2" and "--collection" not in args
    assert layer_names() == ["COPERNICUS_S2_20250101"]
    assert boxes[-1][0] == "information" and "COPERNICUS_S2_20250101.tif" in boxes[-1][2]

    # Changing the dates drops the images found for the old dates
    gee.start_date.setDate(QDate(2024, 1, 1))
    assert gee.images_table.rowCount() == 0 and gee.images_table.isHidden()


def test_gee_download_by_collection_and_advanced_id(gee, boxes, qtbot, tmp_path):
    gee.dataset_combo.setCurrentIndex(3)  # Sentinel-1: no cloud filter, instrument filter
    gee.method_combo.setCurrentIndex(1)  # median
    gee.download_btn.click()
    _wait(gee, qtbot)
    args = gee.args()
    assert args[args.index("--collection") + 1] == "COPERNICUS/S1_GRD"
    assert args[args.index("--method") + 1] == "median" and args[args.index("--filter") + 1] == "instrumentMode=IW"
    assert "--cloud_property" not in args and args[args.index("--bands") + 1] == "VV,VH"
    assert args[args.index("--output") + 1] == str(tmp_path / "dl")

    gee.data_id_edit.setText("USERS/me/my_image")
    gee.bands_edit.setText("b1")
    gee.download_btn.click()
    _wait(gee, qtbot)
    args = gee.args()
    assert args[args.index("--data_id") + 1] == "USERS/me/my_image" and args[args.index("--bands") + 1] == "b1"


def test_gee_download_failure_shows_reason(gee, boxes, qtbot):
    gee.data_id_edit.setText("bad")
    gee.download_btn.click()
    _wait(gee, qtbot)
    assert "❌ ee.EEException: not found" in gee.log_text_edit.toPlainText()
    assert gee.status_label.text() == "Tải dữ liệu thất bại!"
    assert boxes[-1][0] == "critical" and "Image not found" in boxes[-1][2]
    assert layer_names() == []


def test_gee_draw_region_on_map(gee, qtbot):
    """“Vẽ trên bản đồ” hides the dialog and puts an extent tool on the map; drawing brings it back."""
    from qgis.core import QgsRectangle

    window = gee.parent()
    previous_tool = window.map_canvas.mapTool()
    gee.show()
    gee.extent_widget.setOutputExtentFromDrawOnCanvas()
    assert gee.isHidden()
    tool = window.map_canvas.mapTool()
    assert tool is not previous_tool and type(tool).__name__ == "QgsMapToolExtent"
    window.map_canvas.setDestinationCrs(gee.extent_widget.outputCrs())
    tool.extentChanged.emit(QgsRectangle(105.80, 21.00, 105.85, 21.05))
    assert gee.isVisible()
    assert gee.region_text() == "105.8,21,105.85,21.05"
    gee.close()


# ======================================================================= Free imagery (Planetary Computer)
FAKE_FREE = """
p = argparse.ArgumentParser()
for k in ("--region", "--output", "--data_id", "--collection", "--start", "--end", "--max_cloud", "--platform",
          "--method", "--bands", "--scale", "--name"):
    p.add_argument(k)
p.add_argument("--list", action="store_true")
a = p.parse_args()
json.dump(sys.argv[1:], open(os.environ["FREE_ARGS_FILE"], "w"))
if a.list:
    result(total=1, images=[{"id": "S2B_MSIL2A_20250117T032959_R018_T48QWJ_20250117T073102",
                             "date": "2025-01-17 03:29", "cloud": 0.1}])
    sys.exit(0)
if a.data_id == "offline":
    print("[12:00:01] [ERROR] <urlopen error [Errno 11001] getaddrinfo failed>")
    sys.exit(1)
os.makedirs(a.output, exist_ok=True)
path = os.path.join(a.output, "sentinel_2_l2a_least_cloudy.tif")
write(path, [np.full((20, 30), 7, np.uint16)] * 3, gdal.GDT_UInt16)
result(output=path)
"""


@pytest.fixture
def free(window, tmp_path, fake_scripts, monkeypatch):
    from vgeoint.app.dialogs.free_imagery import FreeImageryDialog
    from vgeoint.common.utils import settings

    settings().remove("FreeImagery")
    fake_scripts("free_imagery_download.py", FAKE_FREE)
    monkeypatch.setenv("VGEOINT_GUI_PYTHON", sys.executable)
    args_file = tmp_path / "free_args.json"
    monkeypatch.setenv("FREE_ARGS_FILE", str(args_file))
    dlg = FreeImageryDialog(window, window.map_canvas, window.layer_tree_view)
    dlg.output_path_edit.setText(str(tmp_path / "dl"))
    dlg.args = lambda: json.loads(args_file.read_text())
    return dlg


def test_free_imagery_needs_no_account(free):
    assert free.windowTitle() == "Tải ảnh vệ tinh miễn phí (không cần tài khoản)"
    assert free.is_logged_in and not hasattr(free, "login_btn") and not hasattr(free, "project_combo")
    assert free.bands() == "B04,B03,B02" and free.scale_spin.value() == 10
    assert [free.method_combo.itemData(i) for i in range(free.method_combo.count())] == ["least_cloudy", "mosaic"]
    assert "Quá giới hạn" not in free.estimate_label.text()


def test_free_imagery_runs_with_the_app_python(free, monkeypatch):
    """The script needs only GDAL: it runs in the GUI environment, also without the AI add-on."""
    from vgeoint.ai import runner

    monkeypatch.delenv("VGEOINT_GUI_PYTHON")
    monkeypatch.setenv("VGEOINT_AI_PYTHON", "")
    assert runner.env_available(free.ENV)
    assert Path(runner.python_for(free.ENV)).name.lower() in ("python.exe", "python")


def test_free_imagery_search_and_download(free, boxes, qtbot):
    from qgis.PyQt.QtCore import QDate

    free.dataset_combo.setCurrentIndex(1)  # Landsat 9
    free.start_date.setDate(QDate(2025, 1, 1))
    free.end_date.setDate(QDate(2025, 3, 31))
    free.search_btn.click()
    _wait(free, qtbot)
    assert free.args() == [
        "--region", "105.7,20.9,106,21.1", "--collection", "landsat-c2-l2", "--start", "2025-01-01",
        "--end", "2025-04-01", "--max_cloud", "20", "--platform", "landsat-9", "--list",
    ]
    assert free.images_table.rowCount() == 1

    free.images_table.selectRow(0)
    free.download_btn.click()
    _wait(free, qtbot)
    args = free.args()
    assert args[args.index("--data_id") + 1] == "S2B_MSIL2A_20250117T032959_R018_T48QWJ_20250117T073102"
    assert args[args.index("--collection") + 1] == "landsat-c2-l2"
    assert args[args.index("--bands") + 1] == "red,green,blue" and args[args.index("--scale") + 1] == "30"
    assert layer_names() == ["sentinel_2_l2a_least_cloudy"]
    assert boxes[-1][0] == "information"


def test_free_imagery_dem_and_failure(free, boxes, qtbot):
    free.dataset_combo.setCurrentIndex(4)  # DEM: mosaic of the tiles, no dates / clouds
    free.download_btn.click()
    _wait(free, qtbot)
    args = free.args()
    assert args[args.index("--collection") + 1] == "cop-dem-glo-30" and args[args.index("--method") + 1] == "mosaic"
    assert "--start" not in args and "--max_cloud" not in args

    free.data_id_edit.setText("offline")
    free.download_btn.click()
    _wait(free, qtbot)
    assert boxes[-1][0] == "critical" and "Không kết nối được Internet" in boxes[-1][2]


@pytest.mark.slow
@pytest.mark.timeout(300)
def test_free_imagery_real_dem_download(window, tmp_path, boxes, qtbot):
    """Real download from Planetary Computer (network): a 5 km DEM around Hà Nội."""
    from qgis.core import QgsRectangle

    from vgeoint.app.dialogs.free_imagery import FreeImageryDialog

    dlg = FreeImageryDialog(window, window.map_canvas, window.layer_tree_view)
    dlg.output_path_edit.setText(str(tmp_path))
    dlg.dataset_combo.setCurrentIndex(4)
    dlg.extent_widget.setOutputExtentFromUser(QgsRectangle(105.80, 21.00, 105.85, 21.05), dlg.extent_widget.outputCrs())
    dlg.download_btn.click()
    qtbot.waitUntil(lambda: dlg.download_btn.isEnabled(), timeout=240000)
    assert boxes[-1][0] == "information", dlg.log_text_edit.toPlainText()
    assert len(layer_names()) == 1


# ======================================================================= real runs (slow)
def _real_ai(monkeypatch):
    if not AI_PYTHON.exists():
        pytest.skip("ai environment not installed")
    monkeypatch.delenv("VGEOINT_AI_PYTHON", raising=False)


@pytest.mark.slow
@pytest.mark.timeout(900)
def test_auto_classification_real(window, tmp_path, boxes, qtbot, monkeypatch):
    _real_ai(monkeypatch)
    add_raster(window, s2_raster(tmp_path / "s2.tif"))
    dlg = _auto_classification(window)
    if not Path(dlg.model_path).exists():
        pytest.skip("models/random_forest_model_s2.joblib missing")
    t0 = time.perf_counter()
    _run_auto(dlg, qtbot, timeout=600000)
    print(f"\nAutoClassification real run: {time.perf_counter() - t0:.1f}s")
    log = _log(dlg.logTextEdit)
    assert dlg.statusLabel.text() == "Hoàn tất", log
    assert "✅ Phân loại ảnh hoàn tất" in log and "🎨 Đã tạo ảnh phân loại với màu sắc" in log
    classified = gdal.Open(str(tmp_path / "s2_classified.tif")).ReadAsArray()
    assert classified.shape == (32, 48)
    assert set(np.unique(classified[~np.isnan(classified)])) <= {1.0, 2.0, 3.0, 4.0}
    colored = gdal.Open(str(tmp_path / "s2_classified_unique_values.tif"))
    assert colored.GetRasterBand(1).GetColorTable() is not None
    assert {"s2_classified", "s2_classified_unique_values"} <= set(layer_names())


@pytest.mark.slow
@pytest.mark.timeout(900)
def test_motion_detection_real(window, tmp_path, boxes, qtbot, monkeypatch):
    _real_ai(monkeypatch)
    add_raster(window, s2_raster(tmp_path / "before.tif", seed=1))
    add_raster(window, s2_raster(tmp_path / "after.tif", seed=2))
    # SCL saved by Tải ảnh miễn phí next to the after image: left quarter cloudy (9) -> not considered (0)
    scl = np.full((32, 48), 4, np.uint8)
    scl[:, :12] = 9
    ds = gdal.GetDriverByName("GTiff").Create(str(tmp_path / "after_SCL.tif"), 48, 32, 1, gdal.GDT_Byte)
    ds.GetRasterBand(1).WriteArray(scl)
    ds = None
    from vgeoint.ai.runner import model_path

    if not model_path("models/random_forest_model_s2.joblib").exists():
        pytest.skip("models/random_forest_model_s2.joblib missing")
    dlg = _motion(window)
    t0 = time.perf_counter()
    _run_motion(dlg, qtbot, tmp_path / "change.tif", timeout=600000)
    print(f"\nMotionDetection real run: {time.perf_counter() - t0:.1f}s")
    assert "hoàn tất thành công" in dlg.noticeLbl.text(), dlg.noticeLbl.text()
    assert "Đã loại 25.0% diện tích có mây" in dlg.noticeLbl.text(), dlg.noticeLbl.text()
    assert (tmp_path / "change_colored_unique_values.tif").exists()
    assert (tmp_path / "change_statistics.csv").exists()
    change = gdal.Open(str(tmp_path / "change_colored_unique_values.tif")).ReadAsArray()
    assert (change[:, :12] == 0).all()
    codes = set(np.unique(change[:, 12:]))
    assert codes <= {b * 10 + a for b in range(1, 5) for a in range(1, 5)}
    assert any(b[0] == "exec" for b in boxes)
    names = layer_names()
    assert "Change Detection (Colored) - change_colored_unique_values" in names
    assert "change_colored_unique_values_with_legend (With Legend)" in names


@pytest.mark.slow
@pytest.mark.timeout(900)
def test_image_blending_real_otb(window, tmp_path, boxes, qtbot):
    if not OTB_LAUNCHER.exists():
        pytest.skip("Orfeo Toolbox not installed at C:\\OTB-9.1.0-Win64")
    # PAN 2.5 m and MS 10 m on different grids (the script runs OTB Superimpose first), in a folder with
    # Vietnamese characters (OTB's .bat launchers cannot take such paths: the script hands it ASCII ones)
    folder = tmp_path / "Ảnh trộn"
    folder.mkdir()
    pan = _georaster(folder / "toàn sắc.tif", 1, 96, 64, 2.5)
    ms = _georaster(folder / "đa phổ.tif", 4, 24, 16, 10.0)
    add_raster(window, pan)
    add_raster(window, ms)
    dlg = _blending(window)
    assert dlg.pan_layer_combo.currentText() == "toàn sắc" and dlg.multispectral_layer_combo.currentText() == "đa phổ"
    out = folder / "kết quả.tif"
    dlg.output_path_edit.setText(str(out))
    t0 = time.perf_counter()
    _run_blending(dlg, qtbot, timeout=600000)
    print(f"\nImageBlending (OTB rcs) real run: {time.perf_counter() - t0:.1f}s")
    log = dlg.log_output.toPlainText()
    assert boxes[-1][0] == "information", log
    assert "OTB Superimpose" in log
    result = gdal.Open(str(out))
    assert (result.RasterCount, result.RasterXSize, result.RasterYSize) == (4, 96, 64)
    assert result.GetRasterBand(1).DataType == gdal.GDT_UInt16  # MS data type, not float32
    assert result.GetGeoTransform()[1] == 2.5
    assert "Pansharpened Image" in layer_names()


def test_gee_explain_error_uses_the_cause_not_the_generic_hint():
    from vgeoint.app.dialogs.google_earth_engine import explain_error

    lines = [
        "Cannot connect to project root-clover-471000-e0: Caller does not have required permission to use project "
        "root-clover-471000-e0. Grant the caller the roles/serviceusage.serviceUsageConsumer role",
        "Check the Project ID (Earth Engine must be enabled for it) or log in again",
    ]
    text = explain_error(lines, "root-clover-471000-e0")
    assert text.startswith("Tài khoản đang đăng nhập không có quyền dùng project “root-clover-471000-e0”")
    assert "Chi tiết: Cannot connect to project" in text
    assert explain_error(["something odd"], "p") == "something odd"
    assert "Chi tiết tiến trình" in explain_error([], "p")


def test_free_imagery_quick_look(free, qtbot, tmp_path):
    """A "Xem" button on each scene row with a preview opens it in a window (here a local PNG)."""
    from qgis.PyQt.QtCore import QUrl
    from qgis.PyQt.QtGui import QColor, QImage

    from vgeoint.app.dialogs.image_preview import ImagePreviewDialog

    png = tmp_path / "preview.png"
    img = QImage(40, 30, QImage.Format.Format_RGB32)
    img.fill(QColor("green"))
    img.save(str(png))
    free._show_images([{"id": "LC09_L2SP_126045_20260817_02_T1", "date": "2026-08-17 03:17", "cloud": 12.8,
                        "preview": QUrl.fromLocalFile(str(png)).toString()},
                       {"id": "no_preview", "date": "2026-08-01 03:17", "cloud": 50.0, "preview": ""}], 2)
    table = free.images_table
    assert not table.isColumnHidden(3) and table.horizontalHeaderItem(3).text() == "Xem nhanh"
    assert table.cellWidget(1, 3) is None  # no preview for that scene: no button
    button = table.cellWidget(0, 3)
    assert button.text() == "Xem"

    button.click()  # without selecting the row first
    dialogs = free.findChildren(ImagePreviewDialog)
    assert len(dialogs) == 1
    qtbot.waitUntil(lambda: not dialogs[0].pixmap.isNull(), timeout=10000)
    assert dialogs[0].pixmap.width() == 40
    assert "LC09_L2SP_126045_20260817_02_T1" in dialogs[0].windowTitle() and "12.8 %" in dialogs[0].windowTitle()
    dialogs[0].close()
    assert free.show_preview(1) is None  # double-click on a row without preview: nothing

    free._show_images([{"id": "gee", "date": "2026-08-01", "cloud": 3.0}], 1)  # source without previews
    assert table.isColumnHidden(3) and table.cellWidget(0, 3) is None


def test_sentinel2_offset_and_10_band_preset(free):
    """Scenes of processing baseline >= 04.00 lose the +1000 offset (comparable with older ones); the
    Sentinel-2 presets include the 10 bands of Phát hiện biến động, in the model's order."""
    from vgeoint.ai.scripts.free_imagery_download import S2_BOA_OFFSET, s2_offset  # no GDAL side effect
    from vgeoint.app.dialogs.motion_detection import MODEL_BANDS

    item = lambda baseline: {"properties": {"s2:processing_baseline": baseline}}  # noqa: E731
    assert s2_offset(item("02.12"), "sentinel-2-l2a") == 0
    assert s2_offset(item("04.00"), "sentinel-2-l2a") == S2_BOA_OFFSET == 1000
    assert s2_offset(item("05.11"), "sentinel-2-l2a") == 1000
    assert s2_offset(item("05.11"), "landsat-c2-l2") == 0 and s2_offset({}, "sentinel-2-l2a") == 0
    free.dataset_combo.setCurrentIndex(0)  # Sentinel-2
    presets = {free.preset_combo.itemText(i): free.preset_combo.itemData(i) for i in range(free.preset_combo.count())}
    assert presets["10 kênh cho Phát hiện biến động (B2…B12)"].split(",") == MODEL_BANDS
