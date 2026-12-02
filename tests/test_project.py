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
    assert window.windowTitle().endswith("du_an.qgz")

    QgsProject.instance().mapLayersByName("Điểm đổi tên")[0].setName("khác")
    assert window.windowTitle().endswith("du_an.qgz *")
    answer["q"] = QMessageBox.StandardButton.Cancel  # opening another project: keep this one
    mb.open_project_act.trigger()
    assert QgsProject.instance().mapLayersByName("khác")
