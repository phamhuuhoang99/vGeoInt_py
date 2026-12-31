"""Where vGeoCatalog and vGeoEngine keep their data: one SQLite file each, which needs no server and no installation (the
C++ apps had PostgreSQL)."""

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from shutil import copyfile
from sqlite3 import Error as SqliteError
from sqlite3 import connect

from qgis.PyQt.QtCore import QStandardPaths
from qgis.PyQt.QtSql import QSqlDatabase, QSqlQuery
from qgis.PyQt.QtWidgets import QMessageBox, QWidget

from vgeoint.common.paths import RESOURCES_DIR

log = logging.getLogger(__name__)
DRIVER = "QSQLITE"
GIVEN_DIR = RESOURCES_DIR / "database"  # the files that come with the program


def default_path(name: str) -> str:
    documents = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    return str(Path(documents) / "vGeoInt" / name)


@dataclass
class Storage:
    app_name: str
    connection: str  # of the GUI thread
    file_name: str
    tables: set[str]  # by which a file is known
    what: str  # in messages
    _path: str = ""

    def path(self) -> str:
        """In Documents, for the user to write in and to copy; VGEOINT_DB_PATH for tests."""
        if not self._path:
            self._path = os.environ.get("VGEOINT_DB_PATH") or default_path(self.file_name)
        return self._path

    def reset(self):
        """Forget the path and close the connection."""
        self._path = ""
        if QSqlDatabase.contains(self.connection):
            QSqlDatabase.database(self.connection, False).close()

    # -------------------------------------------------------------- connection
    def database(self, parent: QWidget | None = None) -> QSqlDatabase:
        """The shared connection of the GUI thread. With a parent, a failure is told."""
        if QSqlDatabase.contains(self.connection):
            db = QSqlDatabase.database(self.connection, False)
            if db.isOpen():
                return db
        path = self.path()
        db = self.open_file(path, self.connection)
        if not db.isOpen() and parent is not None:
            why = self.problem_of(path) or "Không ghi được vào tệp hoặc thư mục này."
            QMessageBox.warning(parent, self.app_name, f"Không mở được {self.what}:\n{path}\n\n{why}")
        return db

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
            try:
                found = self._tables_of(file, "ro")
            except SqliteError:
                if not Path(f"{path}-journal").exists():
                    raise
                # The program or the machine ended in the middle of a change. SQLite undoes it at the next opening, but
                # not for one that may only read
                found = self._tables_of(file, "rw")
        except (OSError, SqliteError) as e:
            return f"Không mở được tệp: {e}"
        # Nothing is written into the file of another program
        return "" if self.tables <= found else f"Tệp này là của phần mềm khác, không phải {self.what} {self.app_name}."

    @staticmethod
    def _tables_of(file: Path, mode: str) -> set[str]:
        db = connect(f"{file.resolve().as_uri()}?mode={mode}", uri=True)
        try:
            return {name for (name,) in db.execute("select name from sqlite_master where type = 'table'")}
        finally:
            db.close()

    def _make_file(self, path: str) -> bool:
        """The file that came with the program, copied whole or not at all."""
        part = Path(f"{path}.{os.getpid()}.part")
        try:
            copyfile(GIVEN_DIR / self.file_name, part)
            os.replace(part, path)
            return True
        except OSError as e:  # a read-only folder, a full disk
            log.error("%s: %s", path, e)
            part.unlink(missing_ok=True)
            return False

    def open_file(self, path: str, name: str) -> QSqlDatabase:
        """Open (or reuse) a named connection, making the file if needed. Each thread needs its own name."""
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
