"""Absolute paths to bundled assets, independent of the working directory."""

import os
from pathlib import Path

# src/vgeoint/common/paths.py -> repo root
ROOT = Path(__file__).resolve().parents[3]
UI_DIR = ROOT / "ui"
RESOURCES_DIR = ROOT / "resources"
CONFIG_DIR = ROOT / "config"
SQL_DIR = ROOT / "sql"
SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "ai" / "scripts"
# Model weights are large and not in git; override with VGEOINT_MODELS_DIR.
MODELS_DIR = Path(os.environ.get("VGEOINT_MODELS_DIR", ROOT / "models"))
# Background maps of vGeoCatalog (Data.ras is ~100 MB, not in git); override with VGEOINT_CATALOG_DATA.
CATALOG_DATA_DIR = Path(os.environ.get("VGEOINT_CATALOG_DATA", ROOT / "data" / "catalog"))


def _writable_dir(preferred: Path, fallback: Path) -> Path:
    """`preferred` if this user can create files in it, else `fallback` (an installation in Program Files
    is read-only for normal users)."""
    for directory in (preferred, fallback):
        try:
            directory.mkdir(parents=True, exist_ok=True)
            probe = directory / ".write_test"
            probe.write_bytes(b"")
            probe.unlink()
            return directory
        except OSError:
            continue
    return fallback


# logs/ next to the code, or %LOCALAPPDATA%\vGeoInt\logs when the installation folder is read-only.
LOGS_DIR = _writable_dir(ROOT / "logs", Path(os.environ.get("LOCALAPPDATA", Path.home())) / "vGeoInt" / "logs")


def ui_file(app: str, name: str) -> Path:
    """Path to a Qt Designer file, e.g. ui_file("app", "BandMathDialog")."""
    return UI_DIR / app / f"{name}.ui"


def resource(qrc_path: str) -> str:
    """Map a Qt resource path from the C++ app (":/myicon/x.svg") to a file path."""
    if qrc_path.startswith(":/"):
        return str(RESOURCES_DIR / qrc_path[2:])
    return qrc_path
