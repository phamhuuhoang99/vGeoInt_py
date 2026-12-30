"""Where vGeoCatalog and vGeoEngine keep their data: one SQLite file, which needs no server and no installation, or the
PostgreSQL server of the C++ apps."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Error as SqliteError
from sqlite3 import connect

from qgis.PyQt.QtCore import QStandardPaths
from qgis.PyQt.QtSql import QSqlDatabase, QSqlQuery
from qgis.PyQt.QtWidgets import QMessageBox, QWidget

from vgeoint.common.database import (
    FILE,
    DbConfig,
    db_config,
    open_database,
    open_database_interactive,
    save_config,
)

log = logging.getLogger(__name__)
DRIVER = "QSQLITE"


class CopyError(Exception):
    pass


def is_file(db: QSqlDatabase) -> bool:
    return db.driverName() == DRIVER


def default_path(name: str) -> str:
    documents = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    return str(Path(documents) / "vGeoInt" / name)


def run(db: QSqlDatabase, sql: str, *values) -> QSqlQuery:
    query = QSqlQuery(db)
    query.prepare(sql)
    for v in values:
        query.addBindValue(v)
    if not query.exec():
        raise CopyError(query.lastError().text())
    return query


@dataclass
class Storage:
    app_name: str
    server_db: str  # name of the database on a server
    connection: str  # of the GUI thread
    file_name: str
    tables: set[str]  # by which a file is known
    make: Callable[[object], None]  # writes the tables into a new file, given a sqlite3 connection
    what: str  # in messages
    copy_from: Callable[[QSqlDatabase, QSqlDatabase], str]  # server, file; returns what was copied, raises CopyError
    copy_note: str
    copy_replaces: bool = False  # what the file holds
    _config: DbConfig | None = None

    # ------------------------------------------------------------------ choice
    def config(self) -> DbConfig:
        if self._config is None:
            self._config = db_config(self.app_name, self.server_db, FILE, default_path(self.file_name))
        return self._config

    def use(self, config: DbConfig):
        """Another place, from now on."""
        self.reset()
        save_config(self.app_name, config)

    def reset(self):
        """Forget the cached configuration and close the connection."""
        self._config = None
        for name in (self.connection, self.connection + "_file"):
            if QSqlDatabase.contains(name):
                QSqlDatabase.database(name, False).close()

    # -------------------------------------------------------------- connection
    def database(self, parent: QWidget | None = None) -> QSqlDatabase:
        """The shared connection of the GUI thread. With a parent, a failure is told and a password asked for."""
        # A connection keeps its driver: another name for the file
        name = self.connection + ("_file" if self.config().kind == FILE else "")
        if QSqlDatabase.contains(name):
            db = QSqlDatabase.database(name, False)
            if db.isOpen():
                return db
        if self.config().kind != FILE:
            db, self._config = open_database_interactive(parent, self.app_name, self.config(), name)
            return db
        path = self.config().path
        db = self.open_file(path, name)
        if not db.isOpen() and parent is not None:
            why = self.problem_of(path) or "Không ghi được vào tệp hoặc thư mục này."
            QMessageBox.warning(parent, self.app_name, f"Không mở được {self.what}:\n{path}\n\n{why}\n\n"
                                                       "Bấm “Nơi lưu” để chọn tệp khác.")
        return db

    def open_connection(self, config: DbConfig, name: str) -> QSqlDatabase:
        """For another thread, which needs a connection and a name of its own."""
        return self.open_file(config.path, name) if config.kind == FILE else open_database(config, name)

    # -------------------------------------------------------------------- file
    def problem_of(self, path: str) -> str:
        """Why `path` cannot be used; "" when it can, also when it is still to be made."""
        file = Path(path)
        try:
            if not file.exists() or file.stat().st_size == 0:
                file.parent.mkdir(parents=True, exist_ok=True)
                return ""
            with open(file, "rb") as f:
                if f.read(16) != b"SQLite format 3\0":
                    return "Tệp này không phải kho dữ liệu SQLite."
            db = connect(f"{file.resolve().as_uri()}?mode=ro", uri=True)
            try:
                found = {name for (name,) in db.execute("select name from sqlite_master where type = 'table'")}
            finally:
                db.close()
        except (OSError, SqliteError) as e:
            return f"Không mở được tệp: {e}"
        # Nothing is written into the file of another program
        return "" if self.tables <= found else f"Tệp này là của phần mềm khác, không phải {self.what} {self.app_name}."

    def _make_file(self, path: str) -> bool:
        db = None
        try:
            db = connect(path, isolation_level=None)
            db.execute("begin")
            self.make(db)
            db.execute("commit")
            return True
        except (OSError, SqliteError, ValueError) as e:  # a read-only folder, a full disk; nothing half made stays
            log.error("%s: %s", path, e)
            return False
        finally:
            if db is not None:
                db.close()

    def open_file(self, path: str, name: str) -> QSqlDatabase:
        if QSqlDatabase.contains(name):
            db = QSqlDatabase.database(name, False)
        else:
            db = QSqlDatabase.addDatabase(DRIVER, name)
        db.close()
        db.setDatabaseName(path)
        # The scanner of vGeoCatalog writes while the window reads; regexp as `lower` and `like` know only ASCII
        db.setConnectOptions("QSQLITE_BUSY_TIMEOUT=10000;QSQLITE_ENABLE_REGEXP")
        if self.problem_of(path):
            return db
        file = Path(path)
        if (not file.exists() or file.stat().st_size == 0) and not self._make_file(path):
            return db
        if db.open():
            QSqlQuery(db).exec("pragma foreign_keys = on")
        return db
