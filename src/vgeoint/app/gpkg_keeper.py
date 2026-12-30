"""Keeps the GeoPackages of the project open, in the mode in which QGIS reads them.

QGIS turns a .gpkg to SQLite's write-ahead log when a second layer of it is opened: beside the file there are then a -wal
and a -shm, which the last connection to be closed deletes. Two things went wrong with several layers of one file, as the
passes of a monitoring are ("unable to open database file"):

* the first layer, opened before the turn, failed at its next reading: a feature count of -1, or nothing drawn;
* the map is drawn in other threads, with connections of their own: when one of them was the last to close while a layer
  was being opened, the layer had no features (on Windows, where the two files are then still being deleted).

So the file is turned as soon as the project has a layer of it, and one more connection stays open until it has none.
"""

import logging
from sqlite3 import Connection, connect
from sqlite3 import Error as SqliteError

from qgis.core import QgsProject, QgsProviderRegistry, QgsVectorLayer
from qgis.PyQt.QtCore import QObject

log = logging.getLogger(__name__)


def gpkg_of(layer) -> str:
    """Path of the GeoPackage of a vector layer, or ""."""
    if not isinstance(layer, QgsVectorLayer) or layer.providerType() != "ogr" or not layer.isValid():
        return ""
    path = QgsProviderRegistry.instance().decodeUri("ogr", layer.source()).get("path") or ""
    return path if path.lower().endswith(".gpkg") else ""


class GpkgKeeper(QObject):
    def __init__(self, project: QgsProject, parent=None):
        super().__init__(parent)
        self.project = project
        self.held: dict[str, Connection] = {}
        project.layersAdded.connect(self.update)
        project.layersRemoved.connect(self.update)
        project.cleared.connect(self.update)

    def update(self, *_):
        used: dict[str, list[QgsVectorLayer]] = {}
        for layer in self.project.mapLayers().values():
            path = gpkg_of(layer)
            if path:
                used.setdefault(path, []).append(layer)
        for path in self.held.keys() - used.keys():
            self._release(path)
        for path in used.keys() - self.held.keys():
            if self._hold(path):
                for layer in used[path]:
                    if not layer.isEditable():
                        layer.dataProvider().reloadData()  # opened before the turn

    def _hold(self, path: str) -> bool:
        db = None
        try:
            db = connect(path, timeout=1, isolation_level=None)
            (mode,) = db.execute("pragma journal_mode = wal").fetchone()
            db.execute("select count(*) from sqlite_master").fetchone()  # the log is opened by the first reading
            if mode == "wal":
                self.held[path] = db
                return True
        except SqliteError as e:  # a read-only folder: QGIS does not turn the file either
            log.info("%s: %s", path, e)
        if db is not None:
            db.close()
        return False

    def _release(self, path: str):
        """The file can be copied, moved and deleted again."""
        db = self.held.pop(path)
        try:
            db.execute("pragma journal_mode = delete").fetchone()
        except SqliteError:
            pass  # still read by another; QGIS does the same when it closes the file
        db.close()

    def close(self):
        """The project outlives the window."""
        for signal in (self.project.layersAdded, self.project.layersRemoved, self.project.cleared):
            try:
                signal.disconnect(self.update)
            except TypeError:
                pass
        for path in list(self.held):
            self._release(path)
