"""Files handed to the running vGeoInt (vgeoint.common.open_files)."""

import subprocess
import sys

from osgeo import gdal

from tests.conftest import make_raster


def test_sent_by_another_process(qtbot, qgis_app, monkeypatch):
    from vgeoint.common import open_files, utils

    monkeypatch.setattr(utils, "SETTINGS_SCOPE", ("DMA_test", "open_files_test"))
    assert not open_files.send_files(["D:/không ai nghe.tif"])
    server, second = open_files.OpenFilesServer(), open_files.OpenFilesServer()
    got = []
    server.received.connect(got.append)
    assert server.listen() and not second.listen()  # the first one keeps the name
    files = ["D:/ảnh vệ tinh/a'b.tif", "E:/x.shp"]
    code = ("from vgeoint.common import utils; utils.SETTINGS_SCOPE = ('DMA_test', 'open_files_test')\n"
            f"from vgeoint.common.open_files import send_files; assert send_files({files!r})")
    sender = subprocess.Popen([sys.executable, "-X", "utf8", "-c", code])
    qtbot.waitUntil(lambda: bool(got), timeout=20000)
    assert got == [files] and sender.wait(20) == 0

    from qgis.PyQt.QtNetwork import QLocalSocket

    for text in (b"rubbish\n", b'{"a": 1}\n', b"[1, 2]\n"):
        socket = QLocalSocket()
        socket.connectToServer(open_files.server_name())
        assert socket.waitForConnected(1000)
        socket.write(text)
        socket.waitForBytesWritten(1000)
        qtbot.wait(50)
    assert len(got) == 1
    server.server.close()


def test_vgeoint_opens_them(window, qtbot, tmp_path):
    from qgis.PyQt.QtCore import QTimer
    from qgis.PyQt.QtWidgets import QDialog

    window.show()
    a, b = make_raster(tmp_path / "a.tif"), str(tmp_path / "v.gpkg")
    (tmp_path / "v.geojson").write_text('{"type": "Feature", "properties": {}, "geometry": '
                                        '{"type": "LineString", "coordinates": [[10, 50], [11, 51]]}}')
    gdal.VectorTranslate(b, str(tmp_path / "v.geojson"), format="GPKG")

    def layers():
        return sorted(lyr.name() for lyr in window.project.mapLayers().values())

    window.open_from_outside([a, b])
    assert layers() == ["a", "v"]  # a .gpkg may be an image too
    assert window.map_canvas.extent().contains(window.active_layer().extent().center())
    window.open_from_outside([a])  # open already: only shown
    assert layers() == ["a", "v"] and window.active_layer().name() == "a"
    assert 105 < window.map_canvas.extent().center().x() < 106

    c = make_raster(tmp_path / "c.tif")
    dialog = QDialog(window)
    qtbot.addWidget(dialog)

    def during():
        window.open_from_outside([c])
        assert "c" not in layers()
        QTimer.singleShot(100, dialog.accept)

    QTimer.singleShot(0, during)
    dialog.exec()
    qtbot.waitUntil(lambda: "c" in layers(), timeout=3000)
