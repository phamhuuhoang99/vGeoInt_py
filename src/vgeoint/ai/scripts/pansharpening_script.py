"""Pansharpening with Orfeo Toolbox (Trộn ảnh).

    python pansharpening_script.py <pan_image> <ms_image> <output> <rcs|lmvm|bayes> [key value ...]

Runs in the app's own environment (needs GDAL, not the AI add-on):
  * the MS image is resampled onto the PAN grid with otbcli_Superimpose when the grids differ
    (otbcli_Pansharpening refuses inputs that "do not occupy the same physical space");
  * OTB's .bat launchers cannot take non-ASCII paths (Windows code page), so OTB only sees ASCII paths:
    VRTs pointing at the real inputs and an output written in an ASCII temp folder, moved afterwards;
  * the output keeps the MS data type (OTB writes float32 by default);
  * an earlier output is deleted first and success requires OTB without (FATAL) and a new, non-empty file,
    so a stale result is never reported as success.
"""

import io
import os
import shutil
import subprocess
import sys
import tempfile

# Fix Windows console encoding issue with Vietnamese characters
if sys.platform == 'win32':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace', line_buffering=True)
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace', line_buffering=True)

try:
    from vgeoint.ai.scripts._events import result as emit_result
except ImportError:  # stand-alone run outside the app
    def emit_result(*a, **k):
        pass

DEFAULT_OTB_EXE = r"C:\OTB-9.1.0-Win64\bin\otbcli_Pansharpening.bat"
OTB_LAUNCHER = "otbcli_Pansharpening.bat" if sys.platform == "win32" else "otbcli_Pansharpening"
OTB_TIMEOUT = 300  # seconds, per OTB step


class BlendError(Exception):
    """A failure with a message for the user (Vietnamese)."""


def _config_file():
    try:
        from vgeoint.common.paths import CONFIG_DIR
    except ImportError:
        from pathlib import Path
        CONFIG_DIR = Path(__file__).resolve().parents[4] / "config"
    return os.path.join(str(CONFIG_DIR), "image_blending_config.json")


def find_otb_executable():
    """OTB launcher: $VGEOINT_OTB_DIR (OTB install root), config/image_blending_config.json "otb_path",
    the historical default install, then PATH. Returns the first that exists (else the first candidate)."""
    import json

    candidates = []
    otb_dir = os.environ.get("VGEOINT_OTB_DIR")
    if otb_dir:
        candidates.append(os.path.join(otb_dir, "bin", OTB_LAUNCHER))
    try:
        with open(_config_file(), encoding="utf-8") as f:
            configured = json.load(f).get("otb_path")
        if configured:
            candidates.append(configured)
    except (OSError, ValueError):
        pass
    candidates.append(DEFAULT_OTB_EXE)
    found = shutil.which(OTB_LAUNCHER)
    if found:
        candidates.append(found)
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return candidates[0]


def otb_tool(pansharpening_exe: str, app: str) -> str:
    """Launcher of another OTB application next to otbcli_Pansharpening."""
    folder, name = os.path.split(pansharpening_exe)
    return os.path.join(folder, name.replace("Pansharpening", app))


def otb_environment():
    """Environment for OTB without this Python env's GDAL/PROJ settings: otbenv.bat sets GDAL_DATA and
    PROJ_LIB but not PROJ_DATA, which PROJ prefers and would point OTB at an incompatible proj.db."""
    env = dict(os.environ)
    for key in ("GDAL_DATA", "GDAL_DRIVER_PATH", "PROJ_LIB", "PROJ_DATA", "PYTHONPATH", "PYTHONHOME"):
        env.pop(key, None)
    return env


# ----------------------------------------------------------------- GDAL helpers
def _gdal():
    from osgeo import gdal, osr
    gdal.UseExceptions()
    return gdal, osr


OTB_PIXEL_TYPES = {"Byte": "uint8", "UInt16": "uint16", "Int16": "int16", "UInt32": "uint32", "Int32": "int32",
                   "Float32": "float", "Float64": "double"}


def otb_pixel_type(ds) -> str:
    gdal, _ = _gdal()
    return OTB_PIXEL_TYPES.get(gdal.GetDataTypeName(ds.GetRasterBand(1).DataType), "float")


def same_grid(a, b, tol=1e-6) -> bool:
    if (a.RasterXSize, a.RasterYSize) != (b.RasterXSize, b.RasterYSize):
        return False
    ga, gb = a.GetGeoTransform(), b.GetGeoTransform()
    if any(abs(x - y) > tol * max(abs(x), abs(y), 1) for x, y in zip(ga, gb)):
        return False
    sa, sb = a.GetSpatialRef(), b.GetSpatialRef()
    return (sa is None and sb is None) or (sa is not None and sb is not None and bool(sa.IsSame(sb)))


def _bounds(ds):
    g = ds.GetGeoTransform()
    xs = [g[0], g[0] + g[1] * ds.RasterXSize + g[2] * ds.RasterYSize]
    ys = [g[3], g[3] + g[4] * ds.RasterXSize + g[5] * ds.RasterYSize]
    return min(xs), min(ys), max(xs), max(ys)


def overlap_fraction(pan, ms) -> float:
    """Share of the PAN footprint covered by the MS footprint (MS corners reprojected into the PAN CRS)."""
    _, osr = _gdal()
    px0, py0, px1, py1 = _bounds(pan)
    mx0, my0, mx1, my1 = _bounds(ms)
    sp, sm = pan.GetSpatialRef(), ms.GetSpatialRef()
    if sp is not None and sm is not None and not sp.IsSame(sm):
        sp.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        sm.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        ct = osr.CoordinateTransformation(sm, sp)
        pts = [ct.TransformPoint(x, y)[:2] for x in (mx0, mx1) for y in (my0, my1)]
        mx0, mx1 = min(p[0] for p in pts), max(p[0] for p in pts)
        my0, my1 = min(p[1] for p in pts), max(p[1] for p in pts)
    w, h = min(px1, mx1) - max(px0, mx0), min(py1, my1) - max(py0, my0)
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / max((px1 - px0) * (py1 - py0), 1e-12)


# ----------------------------------------------------------------- ASCII paths for OTB
def ascii_base_dir() -> str:
    """A writable folder whose path is ASCII (the temp folder unless the user name has accents)."""
    candidates = [tempfile.gettempdir(),
                  os.path.join(os.environ.get("PUBLIC", r"C:\Users\Public"), "vGeoInt_tmp"),
                  os.path.join(os.environ.get("SystemDrive", "C:") + os.sep, "vGeoInt_tmp")]
    for folder in candidates:
        if not folder.isascii():
            continue
        try:
            os.makedirs(folder, exist_ok=True)
            return folder
        except OSError:
            continue
    raise BlendError("Không tìm được thư mục tạm có đường dẫn không dấu cho Orfeo Toolbox")


def otb_input(path: str, workdir: str, tag: str) -> str:
    """The path itself when ASCII, else a VRT in the ASCII work folder pointing at it."""
    path = os.path.abspath(path)
    if path.isascii():
        return path
    gdal, _ = _gdal()
    vrt = os.path.join(workdir, f"{tag}.vrt")
    gdal.Translate(vrt, path, format="VRT")
    return vrt


def remove_old_output(path: str):
    for old in (path, path + ".aux.xml"):
        if os.path.exists(old):
            try:
                os.remove(old)
            except OSError:
                raise BlendError(f"Không ghi đè được file kết quả cũ {old} (file đang được mở?)")


# ----------------------------------------------------------------- OTB
def run_otb(cmd: list[str], step: str):
    print(f"Running command: {' '.join(cmd)}", flush=True)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=OTB_TIMEOUT, encoding='utf-8',
                                errors='replace', env=otb_environment())
    except subprocess.TimeoutExpired:
        raise BlendError(f"{step}: quá thời gian {OTB_TIMEOUT} giây")
    print(f"OTB process finished with return code: {result.returncode}", flush=True)
    for title, text in (("=== OTB Output ===", result.stdout), ("=== OTB Messages ===", result.stderr)):
        if text:
            print(title, flush=True)
            print(text, flush=True)
    fatal = [l for l in (result.stdout + "\n" + result.stderr).splitlines() if "(FATAL)" in l]
    if result.returncode != 0 or fatal:
        detail = fatal[0].split("(FATAL)", 1)[1].strip() if fatal else f"mã lỗi {result.returncode}"
        raise BlendError(f"{step} thất bại: {detail}")


def pansharpening_command(otb_exe, pan, ms, out, pixel_type, method, params) -> list[str]:
    cmd = [otb_exe, "-inp", pan, "-inxs", ms]
    if method == "rcs":
        cmd += ["-method", "rcs", "-method.rcs.radiusx", str(params.get("radiusx", 9)),
                "-method.rcs.radiusy", str(params.get("radiusy", 9))]
    elif method == "lmvm":
        cmd += ["-method", "lmvm", "-method.lmvm.radiusx", str(params.get("radiusx", 3)),
                "-method.lmvm.radiusy", str(params.get("radiusy", 3))]
    elif method == "bayes":
        cmd += ["-method", "bayes", "-method.bayes.lambda", str(params.get("lambda_weight", 0.9999)),
                "-method.bayes.s", str(params.get("s", 1))]
    else:
        raise BlendError(f"Phương pháp không hợp lệ: {method}")
    return cmd + ["-out", out, pixel_type]


def pansharpen(pan_path, ms_path, output_path, method, **params):
    """Run the whole chain; raise BlendError with the reason on failure."""
    otb_exe = find_otb_executable()
    pan_path, ms_path, output_path = (os.path.abspath(p) for p in (pan_path, ms_path, output_path))
    print("=== Starting Pansharpening ===", flush=True)
    print(f"PAN input: {pan_path}", flush=True)
    print(f"MS input: {ms_path}", flush=True)
    print(f"Output path: {output_path}", flush=True)
    print(f"Method: {method}", flush=True)
    print(f"Parameters: {params}", flush=True)
    if not os.path.exists(otb_exe):
        raise BlendError(f"Chưa cài Orfeo Toolbox (không thấy {otb_exe})")
    for label, path in (("ảnh toàn sắc", pan_path), ("ảnh đa phổ", ms_path)):
        if not os.path.exists(path):
            raise BlendError(f"Không tìm thấy {label}: {path}")
    norm = os.path.normcase
    if norm(pan_path) == norm(ms_path):
        raise BlendError("Ảnh toàn sắc và ảnh đa phổ phải là hai ảnh khác nhau")
    if norm(output_path) in (norm(pan_path), norm(ms_path)):
        raise BlendError("File kết quả trùng với ảnh đầu vào")

    gdal, _ = _gdal()
    try:
        pan, ms = gdal.Open(pan_path), gdal.Open(ms_path)
    except RuntimeError as e:
        raise BlendError(f"Không mở được ảnh: {e}")
    if pan.RasterCount != 1:
        raise BlendError(f"Ảnh toàn sắc phải có 1 kênh (ảnh đã chọn có {pan.RasterCount} kênh)")
    pixel_type = otb_pixel_type(ms)
    print(f"Output pixel type: {pixel_type} (theo ảnh đa phổ)", flush=True)
    needs_superimpose = not same_grid(pan, ms)
    if needs_superimpose:
        share = overlap_fraction(pan, ms)
        if share <= 0:
            raise BlendError("Ảnh toàn sắc và ảnh đa phổ không chồng lên nhau (khác khu vực)")
        print(f"Ảnh đa phổ khác lưới ảnh toàn sắc (phủ {share * 100:.0f}% ảnh toàn sắc): "
              "nắn ảnh đa phổ về lưới ảnh toàn sắc (OTB Superimpose)", flush=True)
    pan = ms = None

    remove_old_output(output_path)
    workdir = tempfile.mkdtemp(prefix="pansharp_", dir=ascii_base_dir())
    try:
        pan_in = otb_input(pan_path, workdir, "pan")
        ms_in = otb_input(ms_path, workdir, "ms")
        if needs_superimpose:
            superimposed = os.path.join(workdir, "ms_on_pan.tif")
            run_otb([otb_tool(otb_exe, "Superimpose"), "-inr", pan_in, "-inm", ms_in,
                     "-out", superimposed, pixel_type], "Nắn ảnh đa phổ (Superimpose)")
            ms_in = superimposed
        out_tmp = os.path.join(workdir, "pansharpened.tif")
        run_otb(pansharpening_command(otb_exe, pan_in, ms_in, out_tmp, pixel_type, method, params),
                "Trộn ảnh (Pansharpening)")
        if not os.path.exists(out_tmp) or os.path.getsize(out_tmp) == 0:
            raise BlendError("Orfeo Toolbox không tạo ra ảnh kết quả")
        shutil.move(out_tmp, output_path)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    print(f"✓ Output file created: {output_path}", flush=True)
    print(f"✓ File size: {os.path.getsize(output_path) / (1024 * 1024):.2f} MB", flush=True)
    print("✓ Pansharpening completed successfully!", flush=True)


def run_otb_pansharpening(pan_path, ms_path, output_path, method, **params) -> bool:
    try:
        pansharpen(pan_path, ms_path, output_path, method, **params)
        return True
    except BlendError as e:
        print(f"✗ {e}", flush=True)
        print(str(e), file=sys.stderr, flush=True)
        return False


def parse_params(argv: list[str]) -> dict:
    params = {}
    for i in range(0, len(argv) - 1, 2):
        key, value = argv[i], argv[i + 1]
        try:
            params[key] = float(value) if '.' in value else int(value)
        except ValueError:
            params[key] = value
    return params


if __name__ == "__main__":
    print("=== Pansharpening Script Started ===", flush=True)
    print(f"Arguments received: {sys.argv}", flush=True)
    if len(sys.argv) < 5:
        print("Usage: script.py <pan_image> <ms_image> <output> <method> [params...]", flush=True)
        sys.exit(1)
    pan_path, ms_path, output_path, method = sys.argv[1:5]
    success = run_otb_pansharpening(pan_path, ms_path, output_path, method, **parse_params(sys.argv[5:]))
    print(f"=== Script finished with success={success} ===", flush=True)
    if success:
        emit_result(output=os.path.abspath(output_path))
    sys.exit(0 if success else 1)
