"""The GUI-thread database connection shared by MainWidget and LibraryWidget (like the C++ default
QSqlDatabase connection)."""

from vgeoint.catalog import file_store
from vgeoint.common.defines import CATALOG_NAME
from vgeoint.common.storage import Storage


def _copy(source, target) -> str:
    libraries, records = file_store.copy_from(source, target)
    return f"{libraries} thư viện, {records} ảnh"


STORAGE = Storage(
    CATALOG_NAME, server_db="vGeoCatalog", connection="vgeocatalog", file_name="kho_anh.sqlite",
    tables={"library", "directory", "geodata"}, make=file_store.make, what="kho ảnh", copy_from=_copy,
    copy_note="Chép thư viện, thư mục và danh sách ảnh đã quét vào tệp đang dùng. Dữ liệu trên máy chủ giữ nguyên.")
config, database, open_connection = STORAGE.config, STORAGE.database, STORAGE.open_connection
use, reset = STORAGE.use, STORAGE.reset
