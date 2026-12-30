"""One connection stays open to every GeoPackage of the project, so that no drawing thread closes the last one."""

import time

from qgis.core import (
    QgsApplication,
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsTask,
    QgsVectorFileWriter,
    QgsVectorLayer,
)


def _gpkg(path) -> str:
    layer = QgsVectorLayer("Point?crs=EPSG:4326&field=luot:integer", "a", "memory")
    features = []
    for i in range(12):
        f = QgsFeature(layer.fields())
        f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(105 + i / 100, 12)))
        f["luot"] = i % 2 + 1
        features.append(f)
    layer.dataProvider().addFeatures(features)
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.layerName = "flood"
    QgsVectorFileWriter.writeAsVectorFormatV3(layer, str(path), QgsProject.instance().transformContext(), options)
    return f"{path}|layername=flood"


def _add(uri, number):
    layer = QgsVectorLayer(uri, f"luot {number}", "ogr")
    layer.setSubsetString(f'"luot" = {number}')
    return QgsProject.instance().addMapLayer(layer)


def test_held_while_the_project_has_the_file(window, tmp_path):
    keeper = window.gpkg_keeper
    path = tmp_path / "flood.gpkg"
    uri = _gpkg(path)
    first, second = _add(uri, 1), _add(uri, 2)
    QgsProject.instance().addMapLayer(QgsVectorLayer("Point?crs=EPSG:4326", "ve", "memory"))
    assert len(keeper.held) == 1
    # "unable to open database file", -1: the second layer had changed the mode of the file under the first
    assert (first.featureCount(), second.featureCount()) == (6, 6)
    assert [sum(1 for _ in lyr.getFeatures()) for lyr in (first, second)] == [6, 6]
    QgsProject.instance().removeMapLayer(first.id())
    assert len(keeper.held) == 1
    QgsProject.instance().removeMapLayer(second.id())
    assert not keeper.held
    path.rename(tmp_path / "moved.gpkg")  # nobody holds it
    (tmp_path / "moved.gpkg").rename(path)
    _add(uri, 1)
    QgsProject.instance().clear()
    assert not keeper.held


def test_editing_a_held_file(window, tmp_path):
    layer = _add(_gpkg(tmp_path / "flood.gpkg"), 1)
    assert layer.startEditing()
    f = QgsFeature(layer.fields())
    f["luot"] = 1
    assert layer.addFeature(f) and layer.commitChanges(), layer.commitErrors()
    assert layer.featureCount() == 7


def test_opened_while_other_threads_read(window, tmp_path):
    uri, end = _gpkg(tmp_path / "flood.gpkg"), time.time() + 4
    _add(uri, 1)
    wrong = []

    def read(number):
        layer = QgsVectorLayer(uri, "a", "ogr")
        layer.setSubsetString(f'"luot" = {number}')
        found = layer.featureCount(), sum(1 for _ in layer.getFeatures())
        if found != (6, 6):
            wrong.append(found)

    class Reader(QgsTask):
        def run(self):
            while time.time() < end:
                read(2)
            return True

    tasks = [Reader() for _ in range(3)]
    for task in tasks:
        QgsApplication.taskManager().addTask(task)
    while time.time() < end:
        read(1)
    for task in tasks:
        task.waitForFinished(5000)
    assert wrong == []


def test_file_that_cannot_be_written(window, tmp_path):
    path = tmp_path / "flood.gpkg"
    uri = _gpkg(path)
    path.chmod(0o444)
    try:
        first, second = _add(uri, 1), _add(uri, 2)
        assert (first.featureCount(), second.featureCount()) == (6, 6)
        QgsProject.instance().clear()
    finally:
        path.chmod(0o644)
