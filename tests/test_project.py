"""Lưu dự án / Mở dự án (File menu): .qgz round trip, title, default folder, unsaved changes."""

from pathlib import Path

from qgis.core import QgsProject, QgsVectorLayer
from qgis.PyQt.QtWidgets import QFileDialog, QMessageBox


def _vector(window, path, name="diem"):
    layer = QgsVectorLayer("Point?crs=EPSG:4326&field=ten:string", name, "memory")
    from qgis.core import QgsVectorFileWriter

    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    QgsVectorFileWriter.writeAsVectorFormatV3(layer, str(path), QgsProject.instance().transformContext(), options)
    window.main_controller.add_vector(str(path))
    return QgsProject.instance().mapLayersByName(Path(path).stem)[0]


def test_save_and_open_project(window, tmp_path, monkeypatch):
    from vgeoint.app.models import project_model
    from vgeoint.common.utils import settings

    settings().remove("Project")
    docs = tmp_path / "Documents"
    monkeypatch.setattr(project_model.QStandardPaths, "writableLocation", staticmethod(lambda _loc: str(docs)))
    calls = []
    target = tmp_path / "du_an"
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda p, c, d="", *a, **k: (calls.append(d), (str(target), ""))[1]))
    monkeypatch.setattr(QFileDialog, "getOpenFileName",
                        staticmethod(lambda p, c, d="", *a, **k: (calls.append(d), (str(target) + ".qgz", ""))[1]))
    answer = {"q": QMessageBox.StandardButton.Discard}
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: answer["q"]))
    mb = window.menu_bar_

    layer = _vector(window, tmp_path / "diem.gpkg")
    layer.setName("Điểm đổi tên")
    assert window.windowTitle().endswith("*")  # unsaved changes show at once

    mb.save_project_act.trigger()
    assert calls[-1] == str(docs / "vGeoInt") and (docs / "vGeoInt").is_dir()  # not the read-only app folder
    assert (tmp_path / "du_an.qgz").exists() and window.windowTitle().endswith("du_an.qgz")

    mb.new_project_act.trigger()
    assert not QgsProject.instance().mapLayers()
    mb.open_project_act.trigger()
    assert calls[-1] == str(tmp_path)  # the folder of the last saved project
    assert [lyr.name() for lyr in QgsProject.instance().mapLayers().values()] == ["Điểm đổi tên"]
    assert [lyr.name() for lyr in window.map_canvas.layers()] == ["Điểm đổi tên"]  # on the map, not only in Layers
    assert window.windowTitle().endswith("du_an.qgz")

    QgsProject.instance().mapLayersByName("Điểm đổi tên")[0].setName("khác")
    assert window.windowTitle().endswith("du_an.qgz *")
    answer["q"] = QMessageBox.StandardButton.Cancel  # opening another project: keep this one
    mb.open_project_act.trigger()
    assert QgsProject.instance().mapLayersByName("khác")


def test_notes_saved_with_the_project(window, tmp_path, monkeypatch, qtbot):
    """Text notes and counting tags come back as notes (QGIS 4 would turn them into main annotation layer
    items vGeoInt does not show); "Dự án mới" leaves no note or empty canvas item behind."""
    from qgis.core import QgsTextAnnotation
    from qgis.gui import QgsMapCanvasAnnotationItem
    from qgis.PyQt.QtCore import QPoint, Qt
    from qgis.PyQt.QtGui import QTextDocument

    target = tmp_path / "ghi_chu.qgz"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(target), "")))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(target), "")))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Discard))
    canvas, manager = window.map_canvas, QgsProject.instance().annotationManager()
    items = lambda: [i for i in canvas.items() if isinstance(i, QgsMapCanvasAnnotationItem)]  # noqa: E731

    canvas.setMapTool(window.tool_add_text_annotation)
    assert not canvas.cursor().pixmap().isNull()  # crosshair + "T", not the arrow
    qtbot.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(200, 150))
    doc = QTextDocument()
    doc.setHtml("<span style='color:#ff0000'>Tàu chở dầu</span>")
    note = manager.annotations()[0]
    note.setDocument(doc)
    canvas.setMapTool(window.tool_tag_counting)
    qtbot.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(300, 250))
    texts = sorted(a.document().toPlainText() for a in manager.annotations())
    position = (note.mapPosition().x(), note.mapPosition().y())

    window.menu_bar_.save_project_act.trigger()
    window.menu_bar_.new_project_act.trigger()
    assert not manager.annotations() and not items()

    window.menu_bar_.open_project_act.trigger()
    assert sorted(a.document().toPlainText() for a in manager.annotations()) == texts
    assert all(isinstance(a, QgsTextAnnotation) for a in manager.annotations())
    assert len(items()) == len(texts) and not QgsProject.instance().mainAnnotationLayer().items()
    reopened = next(a for a in manager.annotations() if "Tàu" in a.document().toPlainText())
    assert "#ff0000" in reopened.document().toHtml().lower()
    assert (reopened.mapPosition().x(), reopened.mapPosition().y()) == position


def test_counting_tag_stays_centred(window, tmp_path, monkeypatch, qtbot):
    """A counting tag keeps its centring through save / open; tags saved by the previous version (centring
    only in the default text option, lost in the file) are centred again when the project is opened."""
    from qgis.core import QgsTextAnnotation
    from qgis.PyQt.QtCore import QPoint, Qt
    from qgis.PyQt.QtGui import QTextDocument

    from vgeoint.app.maptools.annotation import MapToolTagAnnotation

    target = tmp_path / "tag.qgz"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(target), "")))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(target), "")))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Discard))
    manager = QgsProject.instance().annotationManager()
    MapToolTagAnnotation.reset_counter()
    window.map_canvas.setMapTool(window.tool_tag_counting)
    qtbot.mouseClick(window.map_canvas.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(300, 250))
    old = QgsTextAnnotation()  # a tag as the previous version saved it: no alignment in the HTML
    doc = QTextDocument()
    doc.setHtml("<body>7</body>")
    old.setDocument(doc)
    manager.addAnnotation(old)

    window.menu_bar_.save_project_act.trigger()
    window.menu_bar_.new_project_act.trigger()
    window.menu_bar_.open_project_act.trigger()
    by_text = {a.document().toPlainText(): a for a in manager.annotations()}
    for text in ("1", "7"):
        block = by_text[text].document().firstBlock()
        assert block.blockFormat().alignment() & Qt.AlignmentFlag.AlignHCenter, text
