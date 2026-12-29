"""Environment variables to start the Python of a pixi environment. No Qt: also used by the scripts."""

import os
import sys
from pathlib import Path


def _has_foreign_gdal(directory: str, env_prefix: Path) -> bool:
    try:
        p = Path(directory)
        return not p.is_relative_to(env_prefix) and any(p.glob("gdal*.dll"))
    except OSError:
        return False


def activated_environment(python: str) -> dict[str, str]:
    """Environment variables equivalent to activating the conda/pixi env that owns `python`.

    QProcess starts python.exe directly (no `pixi run`), so the env's DLL folders must be put on PATH
    and GDAL/PROJ data paths set by hand. Folders holding another GDAL build (OSGeo4W, OTB,
    PostgreSQL...) are dropped from PATH: rasterio adds every PATH folder containing gdal*.dll to the
    DLL search path and would otherwise load the wrong gdal.dll.
    """
    env = dict(os.environ)
    prefix = Path(python).resolve().parent
    if sys.platform == "win32":
        lib = prefix / "Library"
        own = [prefix, lib / "mingw-w64" / "bin", lib / "usr" / "bin", lib / "bin", prefix / "Scripts", prefix / "bin"]
        data = lib / "share"
    else:
        prefix = prefix.parent
        own = [prefix / "bin"]
        data = prefix / "share"
    inherited = [d for d in env.get("PATH", "").split(os.pathsep) if d and not _has_foreign_gdal(d, prefix)]
    env["PATH"] = os.pathsep.join([*map(str, own), *inherited])
    env["CONDA_PREFIX"] = str(prefix)
    for key in ("GDAL_DATA", "GDAL_DRIVER_PATH", "PROJ_LIB", "PROJ_DATA"):
        env.pop(key, None)
    if (data / "gdal").exists():
        env["GDAL_DATA"] = str(data / "gdal")
    if (data / "proj").exists():
        env["PROJ_DATA"] = env["PROJ_LIB"] = str(data / "proj")
    return env
