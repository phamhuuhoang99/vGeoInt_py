"""PostgreSQL connection settings shared by vGeoCatalog and vGeoEngine.

The C++ apps hardcoded host/port/database/user/password in BDefines.h. Here they come from, in order:
environment variables VGEOINT_DB_HOST / _PORT / _NAME / _USER / _PASSWORD, then the app's settings
under "Database/...", then the same VGEOINT_DB_* keys in the .env file next to the code (written by
`pixi run db-up` for the Docker server), then the old defaults, password included (the one the C++ apps
and their PostgreSQL installation used), so an installed copy connects without asking. The user is asked
for a password only when the server rejects it; the typed one is stored in the app settings.

vGeoCatalog and vGeoEngine are kept in files unless told otherwise (VGEOINT_DB_KIND=postgres or the window "Nơi lưu").
"""

import os
from dataclasses import dataclass, replace

from qgis.core import QgsDataSourceUri
from qgis.PyQt.QtSql import QSqlDatabase
from qgis.PyQt.QtWidgets import QInputDialog, QLineEdit, QMessageBox, QWidget

from vgeoint.common.paths import ROOT
from vgeoint.common.utils import app_settings

# Password hardcoded in the C++ apps (vGeoCatalog BDefines.h, vGeoEngine MainWindow.cpp).
DEFAULT_PASSWORD = "vgeoint2018@CBD"


SERVER, FILE = "postgres", "sqlite"  # DbConfig.kind


@dataclass(frozen=True)
class DbConfig:
    host: str = "localhost"
    port: int = 5432
    name: str = ""
    user: str = "postgres"
    password: str = ""
    kind: str = SERVER
    path: str = ""  # of the FILE


def read_env_file(path=None) -> dict[str, str]:
    """KEY=VALUE lines of .env (blank lines and # comments ignored); {} when there is no file."""
    path = path or ROOT / ".env"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    pairs = (line.split("=", 1) for line in lines if "=" in line and not line.lstrip().startswith("#"))
    return {k.strip(): v.strip().strip('"').strip("'") for k, v in pairs}


def db_config(app_name: str, default_db: str, default_kind: str = SERVER, default_path: str = "") -> DbConfig:
    s = app_settings(app_name)
    env_file = read_env_file()

    def value(key: str, default):
        name = f"VGEOINT_DB_{key.upper()}"
        env = os.environ.get(name)
        if env is not None:
            return env
        return s.value(f"Database/{key}", env_file.get(name, default))

    return DbConfig(
        host=str(value("Host", "localhost")),
        port=int(value("Port", 5432)),
        name=str(value("Name", default_db)),
        user=str(value("User", "postgres")),
        password=str(value("Password", DEFAULT_PASSWORD)),
        kind=str(value("Kind", default_kind)),
        path=str(value("Path", default_path)),
    )


def save_config(app_name: str, config: DbConfig):
    s = app_settings(app_name)
    if config.kind == FILE:
        values = {"Path": config.path}
    else:
        values = {"Host": config.host, "Port": config.port, "Name": config.name, "User": config.user,
                  "Password": config.password}
    for key, value in {"Kind": config.kind, **values}.items():
        s.setValue(f"Database/{key}", value)


def save_password(app_name: str, password: str):
    app_settings(app_name).setValue("Database/Password", password)


def open_database(config: DbConfig, connection_name: str) -> QSqlDatabase:
    """Open (or reuse) a named QPSQL connection. Each thread needs its own connection name."""
    if QSqlDatabase.contains(connection_name):
        db = QSqlDatabase.database(connection_name, False)
    else:
        db = QSqlDatabase.addDatabase("QPSQL", connection_name)
    db.setHostName(config.host)
    db.setPort(config.port)
    db.setDatabaseName(config.name)
    db.setUserName(config.user)
    db.setPassword(config.password)
    db.open()
    return db


def open_database_interactive(
    parent: QWidget | None, app_name: str, config: DbConfig, connection_name: str
) -> tuple[QSqlDatabase, DbConfig]:
    """Open the database. Only when the server rejects the password, ask for it (again after each wrong
    one, until it works or the user cancels); any other failure (server not running...) is reported."""
    db = open_database(config, connection_name)
    if db.isOpen() or parent is None:
        return db, config
    while is_auth_error(db.lastError().text()):
        password, ok = QInputDialog.getText(
            parent,
            app_name,
            f"Mật khẩu cơ sở dữ liệu không đúng.\n"
            f"Nhập mật khẩu ({config.user}@{config.host}:{config.port}/{config.name}):",
            QLineEdit.EchoMode.Password,
        )
        if not ok or not password:
            break
        config = replace(config, password=password)
        db = open_database(config, connection_name)
        if db.isOpen():
            save_password(app_name, password)
            return db, config
    if not is_auth_error(db.lastError().text()):
        QMessageBox.warning(
            parent,
            app_name,
            f"Không kết nối được máy chủ cơ sở dữ liệu {config.host}:{config.port} ({config.name}).\n"
            "Kiểm tra PostgreSQL đã được cài và đang chạy.\n\n" + db.lastError().text(),
        )
    return db, config


def is_auth_error(message: str) -> bool:
    """libpq: "password authentication failed for user ...", "fe_sendauth: no password supplied"."""
    return "password" in message.lower()


def postgis_uri(config: DbConfig) -> QgsDataSourceUri:
    uri = QgsDataSourceUri()
    uri.setConnection(
        config.host, str(config.port), config.name, config.user, config.password, QgsDataSourceUri.SslMode.SslDisable
    )
    return uri
