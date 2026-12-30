"""Tách mặt nước: water mask of a Sentinel-2 L2A image. Not in the C++ app.

    python water_extraction.py --input s2.tif --model water_s2_unetpp_b4.pth --output s2_nuoc.tif [--accurate] \
        [--region x0,y0,x1,y1]

Model: giswqs/s2-water-unetplusplus-efficientnet-b4 (CC BY 4.0), 6 bands, reflectance x 10000 divided by 255 as in
its training, 512 x 512 windows overlapping by half. Always on the CPU: a 7 x 9 km image takes a few seconds.
Output: byte GeoTIFF, 0 = no data, 1 = land, 2 = water.
"""

import argparse
import math
import re
import sys
import time

import numpy as np

from vgeoint.ai.scripts._events import error, progress, result

BANDS = ("B2", "B3", "B4", "B8", "B11", "B12")
S2_10_BANDS = ("B2", "B3", "B4", "B5", "B6", "B7", "B8", "B8A", "B11", "B12")  # 10-band images of the app
WINDOW, STEP = 512, 256
NO_DATA, LAND, WATER = 0, 1, 2
CONTEXT = 128  # pixels read around a chosen region, so that its edges are as good as in the whole image
PIXEL_RANGE = (8, 25)  # metres; the model was trained on 10 m images


class InputError(Exception):
    """Image that the model cannot use (message for the user)."""


def band_indexes(descriptions, count: int) -> list[int]:
    """1-based numbers of BANDS in the image: by band name ("B02", "B2"), else by the band order of the app."""
    names = [re.sub(r"^B0", "B", (d or "").strip().upper()) for d in descriptions]
    if all(b in names for b in BANDS):
        return [names.index(b) + 1 for b in BANDS]
    if not any(re.fullmatch(r"B\d+A?", n) for n in names):  # no band names
        if count == len(S2_10_BANDS):
            return [S2_10_BANDS.index(b) + 1 for b in BANDS]
        if count == len(BANDS):
            return list(range(1, count + 1))
    missing = [b for b in BANDS if b not in names]
    raise InputError(
        f"Ảnh không đủ 6 kênh Sentinel-2 cần thiết (B2, B3, B4, B8, B11, B12). Ảnh có {count} kênh, "
        f"không tìm thấy: {', '.join(missing)}. Hãy tải lại ảnh với tổ hợp 10 kênh.")


def starts(size: int) -> list[int]:
    """Window positions covering `size` pixels; the last window ends at the edge."""
    s = list(range(0, max(size - WINDOW, 0) + 1, STEP))
    return s if s[-1] + WINDOW >= size else [*s, size - WINDOW]


def region_window(transform, width: int, height: int, region) -> tuple[int, int, int, int]:
    """Column, row, width, height of the part of the image inside `region` (x0, y0, x1, y1 in its coordinates)."""
    x0, y0, x1, y1 = region
    inverse = ~transform
    corners = [inverse * p for p in ((x0, y0), (x0, y1), (x1, y0), (x1, y1))]
    cols, rows = zip(*corners)
    c0, c1 = max(0, round(min(cols))), min(width, round(max(cols)))
    r0, r1 = max(0, round(min(rows))), min(height, round(max(rows)))
    if c1 <= c0 or r1 <= r0:
        raise InputError("Khu vực đã chọn nằm ngoài ảnh hoặc quá nhỏ. Hãy chọn lại khu vực.")
    return c0, r0, c1 - c0, r1 - r0


def with_context(start: int, size: int, full: int) -> tuple[int, int]:
    """Start and size of the pixels to read along one side: CONTEXT around the region, at least one model window."""
    margin = max(CONTEXT, math.ceil((WINDOW - size) / 2))
    first, last = max(0, start - margin), min(full, start + size + margin)
    return first, last - first


def reflectance_scale(src, indexes) -> float:
    """10000 for an image stored as reflectance 0-1 (floating point), else 1."""
    if not src.dtypes[indexes[0] - 1].startswith("float"):
        return 1.0
    shape = (len(indexes), min(src.height, 512), min(src.width, 512))
    sample = src.read(indexes, out_shape=shape)
    top = np.nanpercentile(np.where(np.isfinite(sample), sample, np.nan), 99) if np.isfinite(sample).any() else 0
    return 10000.0 if top <= 2 else 1.0


def pixel_metres(src) -> tuple[float, float] | None:
    """Pixel width and height in metres, None without coordinates."""
    if not src.crs:
        return None
    t = src.transform
    dx, dy = math.hypot(t.a, t.d), math.hypot(t.b, t.e)
    if src.crs.is_geographic:
        lat = math.radians((src.bounds.top + src.bounds.bottom) / 2)
        return dx * 111320 * math.cos(lat), dy * 110574
    if not src.crs.is_projected:
        return None
    factor = src.crs.linear_units_factor[1]
    return dx * factor, dy * factor


def load_model(path: str):
    import segmentation_models_pytorch as smp
    import torch

    model = smp.create_model("unetplusplus", encoder_name="efficientnet-b4", encoder_weights=None, in_channels=len(BANDS),
                             classes=2)
    model.load_state_dict(torch.load(path, map_location="cpu", weights_only=True))
    return model.eval()


def water_probability(model, tile: np.ndarray, accurate: bool) -> np.ndarray:
    """Probability of water of one window; accurate: mean over the 4 flips."""
    import torch

    x = torch.from_numpy(tile[None])
    flips = [(), (2,), (3,), (2, 3)] if accurate else [()]
    with torch.inference_mode():
        return sum(torch.softmax(model(x.flip(f)), 1).flip(f)[0, 1].numpy() for f in flips) / len(flips)


def extract(src, model, accurate: bool = False, part=None) -> np.ndarray:
    """Water mask (NO_DATA, LAND, WATER) of an open image, or of its `part` (region_window)."""
    from rasterio.windows import Window

    indexes = band_indexes(src.descriptions, src.count)
    scale = reflectance_scale(src, indexes)
    c0, r0, width, height = part or (0, 0, src.width, src.height)
    (left, w), (top, h) = with_context(c0, width, src.width), with_context(r0, height, src.height)
    total, weight = np.zeros((h, w), "float32"), np.zeros((h, w), "float32")
    valid = np.zeros((h, w), bool)
    ramp = np.minimum(np.arange(WINDOW), np.arange(WINDOW)[::-1]).clip(1, STEP // 2) / (STEP / 2)
    taper = np.minimum.outer(ramp, ramp).astype("float32")  # windows fade into each other: no seams
    windows = [(y, x) for y in starts(h) for x in starts(w)]
    for n, (y, x) in enumerate(windows, 1):
        th, tw = min(WINDOW, h - y), min(WINDOW, w - x)
        data = src.read(indexes, window=Window(left + x, top + y, tw, th)).astype("float32")
        good = np.isfinite(data).all(0) & (data > 0).any(0)
        if src.nodata is not None:
            good &= ~(data == src.nodata).all(0)
        area = np.s_[y:y + th, x:x + tw]
        valid[area] = good
        if good.any():
            tile = np.zeros((len(BANDS), WINDOW, WINDOW), "float32")
            tile[:, :th, :tw] = np.where(good, data * scale, 0) / 255
            total[area] += water_probability(model, tile, accurate)[:th, :tw] * taper[:th, :tw]
        weight[area] += taper[:th, :tw]
        progress(100 * n / len(windows), f"Vùng ảnh {n}/{len(windows)}")
    mask = np.where(valid, np.where(total > 0.5 * weight, WATER, LAND), NO_DATA).astype("uint8")
    return mask[r0 - top:r0 - top + height, c0 - left:c0 - left + width]


def main():
    parser = argparse.ArgumentParser(description="Water mask of a Sentinel-2 image")
    parser.add_argument("--input", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--accurate", action="store_true", help="mean of the 4 flips, about 4 times slower")
    parser.add_argument("--region", help="x0,y0,x1,y1 in the coordinates of the image; default: the whole image")
    args = parser.parse_args()
    begin = time.time()
    import rasterio  # only in the ai environment

    try:
        with rasterio.open(args.input) as src:
            band_indexes(src.descriptions, src.count)  # before the slow loading of the model
            part = None
            if args.region:
                part = region_window(src.transform, src.width, src.height, [float(v) for v in args.region.split(",")])
            pixel = pixel_metres(src)
            if pixel and not PIXEL_RANGE[0] <= max(pixel) <= PIXEL_RANGE[1]:
                print(f"[WARN] Ảnh có độ phân giải {max(pixel):.1f} m; mô hình học trên ảnh 10 m nên kết quả có thể kém")
            print("Đang tải mô hình (chạy bằng CPU)...")
            model = load_model(args.model)
            print("Đang tách mặt nước" + (" ở 4 hướng lật..." if args.accurate else "..."))
            mask = extract(src, model, args.accurate, part)
            profile = {"driver": "GTiff", "width": mask.shape[1], "height": mask.shape[0], "count": 1, "dtype": "uint8",
                       "crs": src.crs, "transform": src.transform * src.transform.translation(*(part or (0, 0))[:2]), "nodata": NO_DATA, "compress": "deflate"}
        if not (mask != NO_DATA).any():
            raise InputError(("Khu vực đã chọn" if part else "Ảnh") + " không có dữ liệu (tất cả các ô đều trống).")
        with rasterio.open(args.output, "w", **profile) as dst:
            dst.write(mask, 1)
            dst.write_colormap(1, {NO_DATA: (0, 0, 0, 0), LAND: (225, 220, 205, 255), WATER: (40, 110, 190, 255)})
            dst.set_band_description(1, "0 trong, 1 dat, 2 nuoc")
    except InputError as e:
        error(str(e))
        sys.exit(1)
    except Exception as e:
        error(f"Không tách được mặt nước: {e}")
        raise
    water, seen = int((mask == WATER).sum()), int((mask != NO_DATA).sum())
    hectares = water * pixel[0] * pixel[1] / 1e4 if pixel else None
    result(output=args.output, hectares=hectares, percent=100 * water / seen, seconds=time.time() - begin)


if __name__ == "__main__":
    main()
