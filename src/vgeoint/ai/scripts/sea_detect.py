"""Ships on free 10 m imagery: Sentinel-1 (radar, VV + VH) and Sentinel-2 (optical). numpy + OpenCV only.

No trained model: the detectors of the app were trained on 3 m and sharper images. A ship is a small object much
brighter than the water around it, so both detectors compare each pixel with its local background (CFAR), group the
pixels, and keep the groups with the size and shape of a ship.
"""

import cv2
import numpy as np

PIXEL = 10.0  # metres; the images are resampled to it
# The blur of the sensor lengthens a ship. Measured on 14 anchored ships (224-288 m) known from a 3 m image of the
# same day: +28 m on average on Sentinel-2, +29 m on Sentinel-1.
LENGTH_BIAS = 28.0


def _box_mean(values, weights, size):
    """Mean of `values` where `weights` is 1, over a size x size window (nan when the window is almost empty)."""
    w = weights.astype(np.float32)
    total = cv2.boxFilter(np.where(weights, values, 0).astype(np.float32), cv2.CV_32F, (size, size), normalize=False,
                          borderType=cv2.BORDER_CONSTANT)
    count = cv2.boxFilter(w, cv2.CV_32F, (size, size), normalize=False, borderType=cv2.BORDER_CONSTANT)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(count > 0.05 * size * size, total / count, np.nan)


def background(values, valid, size=81):
    """Local mean of the water, without the bright objects in it (three passes)."""
    use = valid.copy()
    for _ in range(3):
        mean = _box_mean(values, use, size)
        with np.errstate(invalid="ignore"):
            use = valid & (values < 2.5 * mean)
    return mean


def _components(strong, weak):
    """Label image of the `weak` groups that hold a `strong` pixel; label numbers."""
    count, labels = cv2.connectedComponents(weak.astype(np.uint8), connectivity=8)
    return labels, np.setdiff1d(np.unique(labels[strong]), [0])


def _measure(rows, cols):
    """Centre, length, width (pixels) and corners of the smallest rectangle around the pixels."""
    points = np.column_stack([cols, rows]).astype(np.float32)
    (cx, cy), (w, h), angle = cv2.minAreaRect(points)
    corners = cv2.boxPoints(((cx + 0.5, cy + 0.5), (w + 1, h + 1), angle))  # pixel centres -> pixel edges
    return cx + 0.5, cy + 0.5, max(w, h) + 1, min(w, h) + 1, corners


def ship_length(pixels) -> float:
    return max(pixels * PIXEL - LENGTH_BIAS, 0.5 * pixels * PIXEL)


def _sar_ratio(vv, vh, sea):
    """(brightness of each pixel against the water around it, valid pixels)."""
    with np.errstate(invalid="ignore"):
        valid = sea & np.isfinite(vv) & np.isfinite(vh) & (vv > 0) & (vh > 0)
    # Speckle is independent in VV and VH, a ship is bright in both: the product separates them better
    value = np.sqrt(np.where(valid, vv, 0).astype(np.float32) * np.where(valid, vh, 0).astype(np.float32))
    mean = background(value, valid)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(valid & np.isfinite(mean) & (mean > 0), value / mean, 0).astype(np.float32), valid


def detect_sar(vv, vh, sea, strong=7.0, weak=3.5, min_pixels=6):
    """Ships on a Sentinel-1 image (linear intensity). `sea`: valid water pixels."""
    ratio, _ = _sar_ratio(vv, vh, sea)
    labels, found = _components(ratio > strong, cv2.morphologyEx(
        (ratio > weak).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)) > 0)
    ships = []
    boxes = _boxes(labels, found)
    for label in found:
        y0, y1, x0, x1 = boxes[label]
        rows, cols = np.nonzero(labels[y0:y1, x0:x1] == label)
        rows, cols = rows + y0, cols + x0
        if len(rows) < min_pixels:
            continue
        r = ratio[rows, cols]
        # The sidelobes (a cross around a strong echo) are far below the hull
        hull = r > max(weak, 0.04 * r.max())
        cx, cy, length, width, corners = _measure(rows[hull], cols[hull])
        ships.append({"x": cx, "y": cy, "length_m": ship_length(length), "box_m": length * PIXEL, "width_m": width * PIXEL, "corners": corners,
                      "contrast": float(r.max()), "pixels": int(len(rows))})
    return ships


# Fish and lobster rafts: small echoes packed over a wide area. Measured in Cam Ranh bay: 17 to 76 per km2 around the
# rafts, 0 to 10 around the ships at anchor next to them; 0 to 13 around the ships off Vung Tau and Brunei
RAFT_DENSITY = 15.0
RAFT_WINDOW = 81  # pixels, about 0.5 km2


def raft_area(vv, vh, sea, objects):
    """Water where small echoes are so dense that they are rather rafts than ships. `objects`: from detect_sar; the
    long ones are left out of the count, or a group of ships at anchor would count as rafts."""
    ratio, valid = _sar_ratio(vv, vh, sea)
    blurred = cv2.GaussianBlur(ratio, (3, 3), 0)
    points = (blurred > 3) & (blurred >= cv2.dilate(blurred, np.ones((5, 5), np.uint8))) & valid
    long = np.zeros(points.shape, np.uint8)
    for d in objects:
        if d["length_m"] >= 60:
            cv2.fillPoly(long, [np.round(d["corners"]).astype(np.int32)], 1)
    points &= cv2.dilate(long, np.ones((9, 9), np.uint8)) == 0
    window = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (RAFT_WINDOW, RAFT_WINDOW)).astype(np.float32)
    count, area = (cv2.filter2D(a.astype(np.float32), -1, window, borderType=cv2.BORDER_CONSTANT)
                   for a in (points, valid))
    km2 = np.maximum(area, window.sum() / 3) * (PIXEL / 1000) ** 2  # a sliver of water must not give a high density
    return valid & (count / km2 > RAFT_DENSITY)


def _boxes(labels, found):
    """Bounding box (row0, row1, col0, col1) of each label, in one pass."""
    boxes = {}
    if len(found):
        rows, cols = np.nonzero(labels)
        values = labels[rows, cols]
        order = np.argsort(values, kind="stable")
        rows, cols, values = rows[order], cols[order], values[order]
        first = np.searchsorted(values, found, "left")
        last = np.searchsorted(values, found, "right")
        for label, a, b in zip(found, first, last):
            boxes[label] = (rows[a:b].min(), rows[a:b].max() + 1, cols[a:b].min(), cols[a:b].max() + 1)
    return boxes


def _largest_part(rows, cols):
    y0, x0 = rows.min(), cols.min()
    mask = np.zeros((rows.max() - y0 + 1, cols.max() - x0 + 1), np.uint8)
    mask[rows - y0, cols - x0] = 1
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    r, c = np.nonzero(labels == 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA])))
    return r + y0, c + x0


def optical_candidates(b04, b08, sea):
    """Bright objects on a Sentinel-2 image (reflectance x 10000) with the measures used to tell ships from clouds."""
    valid = sea & (b08 > 0) & (b04 > 0)
    # Ships are brighter than water in the red or the near infrared, whatever their paint
    value = np.maximum(b08, b04).astype(np.float32)
    size = 61
    use = valid.copy()
    for _ in range(3):
        mean = _box_mean(value, use, size)
        var = _box_mean(value * value, use, size) - mean * mean
        std = np.sqrt(np.maximum(var, 0)) + 15
        with np.errstate(invalid="ignore"):
            use = valid & (np.abs(value - mean) < 2.5 * std)
    with np.errstate(invalid="ignore"):
        excess = np.where(valid & np.isfinite(mean), value - mean, 0)
        std = np.where(np.isfinite(std), std, np.inf)
    strong, weak = excess > np.maximum(6 * std, 400), excess > np.maximum(3 * std, 200)
    # A hull is often cut in two by dark hatches or decks
    labels, found = _components(strong, cv2.morphologyEx(weak.astype(np.uint8), cv2.MORPH_CLOSE,
                                                         np.ones((3, 3), np.uint8)) > 0)
    boxes = _boxes(labels, found)
    out = []
    gx, gy = cv2.Sobel(value, cv2.CV_32F, 1, 0) / 8, cv2.Sobel(value, cv2.CV_32F, 0, 1) / 8
    gradient = np.hypot(gx, gy)
    for label in found:
        y0, y1, x0, x1 = boxes[label]
        rows, cols = np.nonzero(labels[y0:y1, x0:x1] == label)
        rows, cols = rows + y0, cols + x0
        if len(rows) < 4:
            continue
        e = excess[rows, cols]
        # The wake and the smoke of a moving ship are joined to it: when the whole is not like a ship, its brightest
        # part is measured alone
        for level in (0.2, 0.45):
            hull = e > level * np.percentile(e, 90)
            r, c = _largest_part(rows[hull], cols[hull]) if level > 0.2 else (rows[hull], cols[hull])
            cx, cy, length, width, corners = _measure(r, c)
            d = {"x": cx, "y": cy, "length_m": ship_length(length), "box_m": length * PIXEL, "width_m": width * PIXEL,
                 "corners": corners, "contrast": float(e.max() / std[rows, cols].min()), "pixels": int(len(rows)),
                 "fill": float(len(r) / (length * width)), "sharp": float(gradient[rows, cols].max() / e.max())}
            if is_ship_optical(d):
                break
        out.append(d)
    return out


# Largest ships afloat: 400 m x 62 m; the measured box is wider by about one pixel on each side
MAX_LENGTH, MAX_WIDTH_SAR, MAX_WIDTH_OPTICAL = 460, 130, 100


def is_ship_sar(d) -> bool:
    """Contrast 20: sand banks and wave fronts stay under it, a ship of 50 m and more is far over it."""
    return d["contrast"] >= 20 and d["box_m"] <= MAX_LENGTH and d["width_m"] <= MAX_WIDTH_SAR


def is_ship_optical(d) -> bool:
    """Long, narrow and full; the small clouds are round and frayed, the crests of waves in sun glint are faint."""
    clear = (d["contrast"] >= 20 or (d["contrast"] >= 10 and d["length_m"] >= 150)
             or (d["contrast"] >= 12 and d["length_m"] >= 95 and d["fill"] >= 0.6))
    return (clear and 60 <= d["box_m"] <= MAX_LENGTH and d["width_m"] <= MAX_WIDTH_OPTICAL
            and d["box_m"] >= 1.9 * d["width_m"] and d["fill"] >= 0.5 and d["sharp"] >= 0.28)
