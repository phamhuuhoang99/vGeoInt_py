"""Diễn biến khu vực qua nhiều năm: the choice and filling of the images, the dialog, the video, the report."""

import json
from argparse import Namespace
from datetime import datetime, timezone

import numpy as np
import pytest

from vgeoint.ai.scripts import sea_monitor as sea
from vgeoint.ai.scripts import yearly_images as yearly

BOX = (107.0, 10.75, 107.02, 10.77)


def square(x0, y0, x1, y1):
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def scene(name, cloud, outline=(106, 10, 108, 12)):
    return {"id": name, "properties": {"eo:cloud_cover": cloud}, "geometry": square(*outline)}


def when(year, month, day=1):
    return datetime(year, month, day, 3, tzinfo=timezone.utc)


def test_overlapping_scenes_are_read_once():
    whole, copy, corner = scene("a", 1), scene("b", 1), scene("c", 1, (107.0, 10.75, 107.01, 10.77))
    assert yearly.needed([corner, whole, copy], BOX) == [whole]
    other = scene("d", 1, (107.01, 10.75, 107.02, 10.77))
    assert len(yearly.needed([corner, other], BOX)) == 2


def test_candidates_are_the_clearest_of_the_months(monkeypatch):
    passes = [(when(2020, 1), [scene("a", 40)]), (when(2020, 2), [scene("b", 5)]), (when(2020, 8), [scene("c", 0)]),
              (when(2020, 3), [scene("far", 0, (100, 1, 101, 2))])]
    monkeypatch.setattr(sea, "find_passes", lambda *a: passes)
    assert [i[0]["id"] for _, i in yearly.candidates(BOX, 2020, range(1, 4))] == ["b", "a"]


def test_fill_takes_hidden_pixels_at_the_same_brightness():
    bands = [np.full((60, 60), 1000, np.float32) for _ in range(3)]
    other = [np.full((60, 60), 1250, np.float32) for _ in range(3)]
    clear = np.ones((60, 60), bool)
    clear[:10] = False
    bands[0][:10] = 6000  # a cloud
    other_clear = np.ones((60, 60), bool)
    other_clear[:5] = False
    taken = yearly.fill(bands, clear, other, other_clear)
    assert taken.sum() == 5 * 60
    assert np.allclose(bands[0][5:10], 1000) and np.allclose(bands[0][:5], 6000) and np.allclose(bands[0][10:], 1000)


@pytest.fixture
def sky(monkeypatch):
    """Two passes in 2020 (a cloud on each), none in 2021, an unreadable one in 2022, a clear one in 2023."""
    passes = {2020: [(when(2020, 1), [scene("a", 5)]), (when(2020, 2), [scene("b", 9)])],
              2021: [], 2022: [(when(2022, 1), [scene("broken", 1)])], 2023: [(when(2023, 1), [scene("c", 0)])],
              2024: [(when(2024, 1), [scene("cloudy", 60)])]}
    hidden = {"a": slice(0, 40), "b": slice(150, 200), "c": slice(0, 0), "cloudy": slice(0, None)}
    monkeypatch.setattr(sea, "find_passes", lambda sensor, bbox, start, end, cloud: passes[int(start[:4])])

    def read_clear(items, grid):
        if items[0]["id"] == "broken":
            raise RuntimeError("mất mạng")
        clear = np.ones((grid.height, grid.width), bool)
        clear[hidden[items[0]["id"]]] = False
        return clear

    monkeypatch.setattr(yearly, "read_clear", read_clear)
    monkeypatch.setattr(yearly, "read_colours", lambda items, grid, metres=10: [
        np.full((grid.height, grid.width), v, np.float32) for v in (900, 800, 700)])


def run(tmp_path, start=2020, end=2024, region=BOX):
    yearly.run(Namespace(region=",".join(map(str, region)), start=f"{start}-01-01", end=f"{end}-12-31", months="1-12",
                         max_passes=4, area="Khu vực thử", output=str(tmp_path / "kq")))
    return tmp_path / "kq" / "summary.json"


def test_run_reports_each_year(sky, tmp_path):
    summary = json.loads(run(tmp_path).read_text(encoding="utf-8"))
    rows = {p["year"]: p for p in summary["passes"]}
    assert rows[2020]["visible"] == 100 and rows[2020]["filled"][0]["date"] == "01/02/2020"
    assert rows[2021]["reason"] == "không có ảnh ít mây"
    assert rows[2022]["reason"] == yearly.UNREADABLE
    assert rows[2024]["reason"] == "nhiều mây"
    assert [y for y, r in rows.items() if r["picture"]] == [2020, 2023]
    assert not list((tmp_path / "kq").glob("2021*"))


def test_progress_goes_on_within_a_year(sky, tmp_path, monkeypatch):
    told = []
    monkeypatch.setattr(yearly, "progress", lambda value, message="": told.append((value, message)))
    run(tmp_path)
    values = [v for v, _ in told]
    assert values == sorted(values) and values[-1] == 100
    assert len([m for _, m in told if m == "năm 2020"]) > 3


def test_run_needs_two_years_and_a_small_region(sky, tmp_path):
    with pytest.raises(RuntimeError, match="ít nhất 2 năm"):
        run(tmp_path, 2020, 2022)
    with pytest.raises(RuntimeError, match="2016"):
        run(tmp_path, 2014, 2016)
    with pytest.raises(RuntimeError, match="quá lớn"):
        run(tmp_path, region=(106.0, 10.0, 107.0, 11.0))


# ----------------------------------------------------------------------- dialog
@pytest.fixture
def dialog(window, sky, tmp_path):
    from vgeoint.app.dialogs.yearly_images import YearlyImagesDialog

    d = YearlyImagesDialog(window, window.map_canvas, window.layer_tree_view)
    d.show()
    assert d.load_summary(str(run(tmp_path)))
    return d


def test_years_are_options_of_the_script(dialog):
    dialog.first_spin.setValue(2018)
    dialog.last_spin.setValue(2020)
    assert dialog.start_date.date().year() == 2018 and dialog.end_date.date().year() == 2020
    assert not dialog._option_problem()
    dialog.last_spin.setValue(2018)
    assert "2 năm" in dialog._option_problem()
    assert dialog._script_options()[:2] == ["--months", "1-12"]
    assert dialog.watch_btn.isHidden() and dialog.alert_btn.isHidden()


def test_table_and_map(dialog):
    from qgis.core import QgsProject

    assert [dialog.table.item(r, 0).text() for r in range(5)] == ["2020", "2021", "2022", "2023", "2024"]
    assert "Không có ảnh" in dialog.table.item(1, 3).text() and "Lấp mây" in dialog.table.item(0, 3).text()
    assert "2/5" in dialog.status_label.text()
    dialog.table.selectRow(0)
    dialog._show_clicked()
    assert not dialog.isVisible() and "2020" in dialog.panel.label.text()
    groups = QgsProject.instance().layerTreeRoot().findGroups()
    assert len(groups) == 1 and len(groups[0].findLayers()) == 2 and "2020–2023" in groups[0].name()

    # A place zoomed in stays in view, and the years without an image are passed over
    dialog.map_canvas.zoomByFactor(0.5)
    extent = dialog.map_canvas.extent()
    dialog.step_pass(1)
    assert "2023" in dialog.panel.label.text() and dialog.map_canvas.extent() == extent
    assert len(groups[0].findLayers()) == 2


def test_panel_waits_for_the_images(dialog, monkeypatch):
    from qgis.PyQt.QtWidgets import QApplication

    def buttons():
        return [b.isEnabled() for b in (dialog.panel.play_btn, dialog.panel.video_btn, dialog.panel.report_btn)]

    dialog.table.selectRow(0)
    dialog._show_clicked()
    assert buttons() == [True, True, True]
    dialog.play_clicked()
    assert buttons() == [True, False, False]  # stopped first
    dialog.play_clicked()
    assert buttons() == [True, True, True]

    # Put away at the corner while a new download runs
    summary, dialog.summary, dialog._shown_row = dialog.summary, None, -1
    monkeypatch.setattr(dialog, "_running", lambda: True)
    dialog._on_event({"type": "progress", "value": 10, "message": "năm 2020"})
    assert buttons() == [False, False, False]
    bar, low = dialog.panel.progress_bar, dialog.panel.frameGeometry().bottom()
    assert bar.isVisible() and (bar.maximum(), bar.value()) == (100, 10)
    dialog.summary = summary
    monkeypatch.setattr(dialog, "_running", lambda: False)
    dialog._update_buttons()
    assert buttons() == [True, True, True]
    assert bar.isHidden() and abs(dialog.panel.frameGeometry().bottom() - low) <= 1  # still in the corner
    QApplication.processEvents()


def test_play_goes_round_and_stops(dialog):
    dialog.table.selectRow(0)
    dialog._show_clicked()
    dialog.play_clicked()
    assert dialog._timer.isActive() and dialog._shown_row == 3
    dialog.map_canvas.stopRendering()
    dialog._next_year()
    assert dialog._shown_row == 0
    dialog.panel.expand_btn.click()
    assert not dialog._timer.isActive() and dialog.isVisible()


def test_video_plays_every_year(dialog, tmp_path, monkeypatch):
    import cv2
    from qgis.PyQt.QtWidgets import QFileDialog

    from vgeoint.app import yearly_video as video

    path = str(tmp_path / "diễn biến.mp4")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (path, ""))
    dialog.video_btn.click()
    copy = tmp_path / "copy.mp4"
    copy.write_bytes((tmp_path / "diễn biến.mp4").read_bytes())
    reader = cv2.VideoCapture(str(copy))
    frames = 0
    while reader.read()[0]:
        frames += 1
    reader.release()
    assert frames == 2 * video.HOLD + video.FADE + video.END


def test_report_has_the_years(dialog):
    dialog.report_btn.click()
    report = dialog.report_dialog
    section = report.extra_sections[0]
    assert [c[0][:4] for c in section.figures[0]["grid"]] == ["2020", "2023"]
    assert any("2021, 2022, 2024" in p for p in section.paragraphs)
    html, _ = report.make_report()[:2]
    assert "Diễn biến qua các năm" in str(html)
    report.close()


def test_grid_picture(dialog):
    from vgeoint.app.report_sections import FIGURE_WIDTH, grid_picture

    figure = dialog.section(None)["figures"][0]
    assert grid_picture(figure).width() == FIGURE_WIDTH
    figure["grid"] = figure["grid"] * 4  # three in a row, the last row not full; and a file that is gone
    figure["grid"][0] = ["2019", "khong_co.tif"]
    assert not grid_picture(figure).isNull()


def test_report_is_black_on_white_in_the_dark_theme(qgis_app):
    from qgis.PyQt.QtGui import QColor, QGuiApplication, QImage, QPainter, QPalette

    from vgeoint.app.intel_report import _text_block

    before = QGuiApplication.palette()
    dark = QPalette(before)
    dark.setColor(QPalette.ColorRole.Text, QColor("white"))
    QGuiApplication.setPalette(dark)
    try:
        page = QImage(800, 80, QImage.Format.Format_RGB32)
        page.fill(QColor("white"))
        painter = QPainter(page)
        _text_block("BÁO CÁO TIN", "body", 800).drawContents(painter)
        painter.end()
    finally:
        QGuiApplication.setPalette(before)
    assert min(page.pixelColor(x, y).lightness() for x in range(0, 300) for y in range(0, 80)) < 60
