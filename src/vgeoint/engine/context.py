"""The database connection of vGeoEngine (the C++ MainWindow::database() static QSqlDatabase)."""

from vgeoint.common.defines import ENGINE_NAME
from vgeoint.common.storage import Storage
from vgeoint.engine import file_store

STORAGE = Storage(
    ENGINE_NAME, connection="vgeoengine", file_name="doi_tuong.sqlite", tables=set(file_store.TABLES),
    what="kho đối tượng")
path, database, open_connection, reset = STORAGE.path, STORAGE.database, STORAGE.open_file, STORAGE.reset
