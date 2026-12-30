"""The GUI-thread database connection shared by MainWidget and LibraryWidget (like the C++ default
QSqlDatabase connection)."""

from vgeoint.common.defines import CATALOG_NAME
from vgeoint.common.storage import Storage

STORAGE = Storage(
    CATALOG_NAME, connection="vgeocatalog", file_name="kho_anh.sqlite", tables={"library", "directory", "geodata"},
    what="kho ảnh")
path, database, open_connection, reset = STORAGE.path, STORAGE.database, STORAGE.open_file, STORAGE.reset
