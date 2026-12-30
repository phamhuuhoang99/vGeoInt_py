"""The vGeoEngine database connection (the C++ MainWindow::database() static QSqlDatabase)."""

from vgeoint.common.defines import ENGINE_NAME
from vgeoint.common.storage import Storage
from vgeoint.engine import file_store

STORAGE = Storage(
    ENGINE_NAME, server_db="vGeoEngine", connection="vgeoengine", file_name="doi_tuong.sqlite",
    tables=set(file_store.TABLES), make=file_store.make, what="kho đối tượng", copy_from=file_store.copy_from,
    copy_note="Chép đối tượng, ảnh nhỏ, ghi chú và tài khoản từ máy chủ, THAY cho dữ liệu đang có trong tệp. "
              "Dữ liệu trên máy chủ giữ nguyên.", copy_replaces=True)
config, database, open_connection = STORAGE.config, STORAGE.database, STORAGE.open_connection
use, reset = STORAGE.use, STORAGE.reset
