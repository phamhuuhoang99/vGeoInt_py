"""Tọa độ: one position written in WGS 84, VN-2000, UTM and MGRS, and read back from what people type. No widgets here
(dialog: vgeoint.app.dialogs.coordinates). Not in the C++ app.

Positions are (longitude, latitude) in WGS 84. X is the northing and Y the easting, as on Vietnamese maps. VN-2000
uses the 7 national parameters (EPSG:6960, about 1 m).
"""

import math
import re
from functools import lru_cache

from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsCsException, QgsPointXY, QgsProject

# Central meridians of the 3 degree zones: EPSG code
MERIDIANS = {103.0: 9205, 104.0: 9206, 104.5: 9207, 104.75: 9208, 105.0: 5897, 105.5: 9209, 105.75: 9210, 106.0: 9211,
             106.25: 9212, 106.5: 9213, 107.0: 9214, 107.25: 9215, 107.5: 9216, 107.75: 5899, 108.0: 5898, 108.25: 9217,
             108.5: 9218}
VIETNAM = (102.0, 5.0, 118.0, 24.0)  # with the sea and the islands
FARTHEST = 3.0  # degrees from a central meridian; beyond, the numbers are of no use
BANDS = "CDEFGHJKLMNPQRSTUVWX"  # of 8 degrees from 80 S; the last one has 12
COLUMNS = ("ABCDEFGH", "JKLMNPQR", "STUVWXYZ")
ROWS = "ABCDEFGHJKLMNPQRSTUV"


DEGREE_SYSTEMS = [("WGS 84 (GPS, Google Maps)", "wgs"), ("VN-2000", "vn")]


def plane_systems() -> list[tuple[str, str]]:
    """(name, "system:number" for from_plane) of the systems that a file or a map of Viet Nam may be in."""
    return [*((f"VN-2000, UTM múi {zone} (6°)", f"vn_utm:{zone}") for zone in (48, 49, 50)),
            *((f"WGS 84, UTM múi {zone}N", f"utm:{zone}") for zone in (48, 49, 50)),
            *((f"VN-2000, múi 3°, kinh tuyến trục {meridian_text(m)}", f"tm3:{m}") for m in MERIDIANS)]


class CoordinateError(ValueError):
    """Message for the user."""


# ------------------------------------------------------------------- systems
@lru_cache
def geographic(vn2000: bool = False) -> QgsCoordinateReferenceSystem:
    return QgsCoordinateReferenceSystem("EPSG:4756" if vn2000 else "EPSG:4326")


@lru_cache
def utm(zone: int, south: bool = False) -> QgsCoordinateReferenceSystem:
    return QgsCoordinateReferenceSystem(f"EPSG:{(32700 if south else 32600) + zone}")


@lru_cache
def tm3(meridian: float) -> QgsCoordinateReferenceSystem:
    return QgsCoordinateReferenceSystem(f"EPSG:{MERIDIANS[meridian]}")


def convert(x: float, y: float, source, target) -> tuple[float, float]:
    try:
        p = QgsCoordinateTransform(source, target, QgsProject.instance()).transform(QgsPointXY(x, y))
    except QgsCsException:
        raise CoordinateError("Không đổi được tọa độ này.") from None
    if not (math.isfinite(p.x()) and math.isfinite(p.y())):
        raise CoordinateError("Không đổi được tọa độ này.")
    return p.x(), p.y()


def to_vn_utm(lon: float, lat: float, zone: int) -> tuple[float, float]:
    """Easting, northing. VN-2000 is on the ellipsoid of WGS 84, so once the degrees are those of VN-2000 the projection
    is the same; EPSG has no VN-2000 system for zone 50 (Trường Sa)."""
    return convert(*convert(lon, lat, geographic(), geographic(True)), geographic(), utm(zone))


def from_plane(east: float, north: float, system: str, number: float) -> tuple[float, float]:
    """`system`: "vn_utm" or "utm" with the zone, "tm3" with the central meridian."""
    if system == "tm3":
        return convert(east, north, tm3(number), geographic())
    position = convert(east, north, utm(int(number)), geographic())
    return convert(*position, geographic(True), geographic()) if system == "vn_utm" else position


def utm_zone(lon: float, lat: float) -> int:
    if 56 <= lat < 64 and 3 <= lon < 12:
        return 32  # Norway
    if 72 <= lat <= 84 and 0 <= lon < 42:  # Svalbard
        return 31 if lon < 9 else 33 if lon < 21 else 35 if lon < 33 else 37
    return min(int((lon + 180) // 6) + 1, 60)


def nearest_meridian(lon: float) -> float:
    return min(MERIDIANS, key=lambda m: abs(m - lon))


def in_vietnam(lon: float, lat: float) -> bool:
    west, south, east, north = VIETNAM
    return west <= lon <= east and south <= lat <= north


# ------------------------------------------------------------------- writing
def dms(value: float, positive: str, negative: str) -> str:
    """21°01'42.51"B; in 1/100 second (0.3 m) so that 59.996" carries to the minute."""
    total = round(abs(value) * 360000)
    degrees, rest = divmod(total, 360000)
    minutes, hundredths = divmod(rest, 6000)
    return f"{degrees}°{minutes:02d}'{hundredths / 100:05.2f}\"{positive if value >= 0 else negative}"


def dms_pair(lon: float, lat: float) -> str:
    return f"{dms(lat, 'B', 'N')} {dms(lon, 'Đ', 'T')}"


def plane(x: float, y: float) -> str:
    return f"X = {y:.2f}  Y = {x:.2f}"


def meridian_text(meridian: float) -> str:
    return f"{int(meridian)}°{round(meridian % 1 * 60):02d}'"


def mgrs(lon: float, lat: float, digits: int = 5) -> str:
    """48Q WJ 88135 25789 (WGS 84). The metres are cut, not rounded, as the rule says."""
    if not -80 <= lat <= 84:
        raise CoordinateError("MGRS không dùng cho vùng cực.")
    zone = utm_zone(lon, lat)
    x, y = convert(lon, lat, geographic(), utm(zone, south=lat < 0))
    x, y = x + 1e-6, y + 1e-6  # 12345 m that comes back from degrees as 12344.9999999
    column = COLUMNS[(zone - 1) % 3][int(x // 100000) - 1]
    row = ROWS[(int(y // 100000) + (5 if zone % 2 == 0 else 0)) % 20]
    unit = 10 ** (5 - digits)
    band = BANDS[min(int((lat + 80) // 8), 19)]
    return f"{zone:02d}{band} {column}{row} {int(x % 100000 // unit):0{digits}d} {int(y % 100000 // unit):0{digits}d}"


def describe(lon: float, lat: float, meridian: float | None = None) -> dict[str, tuple[str, str]]:
    """{key: (name of the system, coordinates)}; the coordinates are "" where the system does not apply."""
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise CoordinateError("Điểm này không có tọa độ địa lý (bản đồ đang tính theo pixel).")
    zone = utm_zone(lon, lat)
    here = in_vietnam(lon, lat)
    meridian = meridian or nearest_meridian(lon)
    rows = {
        "dms": ("WGS 84 (GPS), độ phút giây", dms_pair(lon, lat)),
        "degrees": ("WGS 84 (GPS), độ thập phân", f"{lat:.6f}, {lon:.6f}"),
        "vn_dms": ("VN-2000, độ phút giây", ""),
        "vn_utm": (f"VN-2000, UTM múi {zone} (6°)", ""),
        "vn_tm3": (f"VN-2000, múi 3°, kinh tuyến trục {meridian_text(meridian)}", ""),
        "utm": (f"WGS 84, UTM múi {zone}{'N' if lat >= 0 else 'S'}", ""),
        "mgrs": ("MGRS (WGS 84)", ""),
    }

    def fill(key, text):
        rows[key] = rows[key][0], text

    if here:
        fill("vn_dms", dms_pair(*convert(lon, lat, geographic(), geographic(True))))
        fill("vn_utm", plane(*to_vn_utm(lon, lat, zone)))
        if abs(lon - meridian) <= FARTHEST:
            fill("vn_tm3", plane(*convert(lon, lat, geographic(), tm3(meridian))))
    if -80 <= lat <= 84:
        fill("utm", plane(*convert(lon, lat, geographic(), utm(zone, south=lat < 0))))
        fill("mgrs", mgrs(lon, lat))
    return rows


# ------------------------------------------------------------------- reading
def _from_mgrs(text: str) -> tuple[float, float] | None:
    m = re.fullmatch(r"(\d{1,2})([C-HJ-NP-X])([A-HJ-NP-Z])([A-HJ-NP-V])(\d*)", re.sub(r"\s", "", text).upper())
    if not m:
        return None
    zone, digits = int(m[1]), m[5]
    if not 1 <= zone <= 60 or len(digits) % 2 or len(digits) > 10:
        raise CoordinateError("Tọa độ MGRS phải có số chữ số chẵn, ví dụ 48Q WJ 88135 25789.")
    column = COLUMNS[(zone - 1) % 3].find(m[3])
    if column < 0:
        raise CoordinateError(f"MGRS: múi {zone} không có ô {m[3]}{m[4]}.")
    half = len(digits) // 2
    unit = 10 ** (5 - half)
    middle = unit / 2 if half < 5 else 0  # the middle of the square that was named
    x = (column + 1) * 100000 + int(digits[:half] or 0) * unit + middle
    row = (ROWS.index(m[4]) - (5 if zone % 2 == 0 else 0)) % 20
    y = row * 100000 + int(digits[half:] or 0) * unit + middle
    band = BANDS.index(m[2])
    south = band < 10
    low, high = band * 8 - 80, 84 if band == 19 else band * 8 - 72
    for cycle in range(5):  # the letters come back every 2 000 km
        lon, lat = convert(x, y + cycle * 2000000, utm(zone, south=south), geographic())
        if low - 0.9 <= lat <= high + 0.9:  # a square may lie across the limit of the band
            return lon, lat
    raise CoordinateError(f"MGRS: ô {m[3]}{m[4]} không nằm trong đai {m[1]}{m[2]}.")


NUMBER = r"\d+(?:[.,]\d+)*"


def _sides(letters: str) -> list[tuple[str, int]] | None:
    """The letters after the two numbers as ("lat" / "lon", sign): B N Đ T in Vietnamese, N S E W in English. "N" is
    Nam beside B, Đ, T, and North otherwise."""
    vietnamese = bool(set(letters) & set("BĐT"))
    known = {"B": ("lat", 1), "N": ("lat", -1), "Đ": ("lon", 1), "T": ("lon", -1)} if vietnamese else {
        "N": ("lat", 1), "S": ("lat", -1), "E": ("lon", 1), "W": ("lon", -1)}
    if any(c not in known for c in letters):
        return None
    return [known[c] for c in letters]


def _value(token: str) -> float:
    """"21,03" and "21.03"; "2.325.410,5" and "2,325,410.5"."""
    for thousands, decimal in ((".", ","), (",", ".")):
        t, d = re.escape(thousands), re.escape(decimal)
        if re.fullmatch(rf"\d{{1,3}}(?:{t}\d{{3}}){{2,}}(?:{d}\d+)?|\d{{1,3}}{t}\d{{3}}{d}\d+", token):
            return float(token.replace(thousands, "").replace(decimal, "."))
    if len(re.findall(r"[.,]", token)) > 1:
        raise CoordinateError(f"Không hiểu số “{token}”.")
    return float(token.replace(",", "."))


HELP = ("Không đọc được tọa độ này. Ví dụ: 21.0285, 105.8542 hoặc 21°01'42\"B 105°51'15\"Đ hoặc 2325789 588135 hoặc "
        "48Q WJ 88135 25789.")


def read(text: str):
    """("mgrs", lon, lat) in WGS 84; ("geo", lon, lat) for degrees, whose system is not written; ("plane", y, x, zone) for metres: easting, northing, and the
    number of the UTM zone when it was written before the easting (48588135), else None."""
    text = text.strip()
    if not text:
        raise CoordinateError("Hãy gõ hoặc dán tọa độ.")
    found = _from_mgrs(text)
    if found:
        return ("mgrs", *found)
    text = text.upper()
    for word, letter in (("BẮC", "B"), ("NAM", "N"), ("ĐÔNG", "Đ"), ("TÂY", "T")):
        text = text.replace(word, letter)
    text = re.sub(r"\bM([NE])\b", r"\1", text)  # 588135 mE
    text = re.sub(r"[XYEN]\s*[=:]|VĨ ĐỘ|KINH ĐỘ|LAT(?:ITUDE)?|LONG?(?:ITUDE)?", " ", text)
    text = re.sub(r",(?=\s)|[;:|()\[\]/]", " ", text)
    letters = "".join(re.findall(r"[A-ZĐ]", text))
    plain = re.sub(r"[A-ZĐ°º˚'’′\"”″]", " ", text)
    grouped = re.fullmatch(r"\s*(\d{1,2} \d{3} \d{3}(?:[.,]\d+)?)\s+(\d{3} \d{3}(?:[.,]\d+)?)\s*", plain) if not letters else None
    if grouped:
        plain = " ".join(g.replace(" ", "") for g in grouped.groups())
    tokens = re.findall(rf"[-−]?{NUMBER}", plain)
    if re.sub(rf"[-−]?{NUMBER}|\s", "", plain):
        raise CoordinateError(HELP)
    if len(tokens) == 1 and not letters and re.fullmatch(r"-?\d+\.\d+,-?\d+\.\d+", tokens[0]):  # 21.03,105.85
        tokens = tokens[0].split(",")
    elif len(tokens) == 1 and re.fullmatch(r"\d{6,8},\d{6,8}", tokens[0]):  # 2325789,588135
        tokens = tokens[0].split(",")
    if len(tokens) not in (2, 4, 6):
        raise CoordinateError(HELP)
    negative = [t[0] in "-−" for t in tokens]
    single = [t.lstrip("-−") for t in tokens]
    values = [_value(t) for t in single]
    if len(tokens) == 2 and set(letters) <= {"N", "E"} and max(values) > 1000:
        # A lone "588.135" beside "2.325.789" is a number of metres written with a thousands point too
        for i, t in enumerate(single):
            if values[i] < 1000 and re.fullmatch(r"\d{3}[.,]\d{3}", t):
                values[i] = float(re.sub(r"[.,]", "", t))
        return _read_plane(values)
    half = len(tokens) // 2
    degrees = []
    for part, minus in ((values[:half], negative[0]), (values[half:], negative[half])):
        if any(v >= 60 for v in part[1:]):
            raise CoordinateError("Phút và giây phải nhỏ hơn 60.")
        degrees.append(sum(v / 60 ** i for i, v in enumerate(part)) * (-1 if minus else 1))
    if letters:
        sides = _sides(letters) if len(letters) == 2 else None
        if sides is None or {s[0] for s in sides} != {"lat", "lon"}:
            raise CoordinateError(HELP)
        named = {side: sign * value for (side, sign), value in zip(sides, degrees)}
        lat, lon = named["lat"], named["lon"]
    else:
        lat, lon = degrees
        if abs(lat) > 90:  # longitude first
            lat, lon = lon, lat
    if abs(lat) > 90 or abs(lon) > 180:
        raise CoordinateError("Vĩ độ phải trong ±90°, kinh độ trong ±180°.")
    return "geo", lon, lat


def _read_plane(values: list[float]):
    zone = None
    for i, v in enumerate(values):
        if 1e7 <= v < 6.1e7 and 1 <= int(v // 1e6) <= 60:  # 48588135: the zone before the easting
            zone = int(v // 1e6)
            east, north = v % 1e6, values[1 - i]
            break
    else:
        east, north = sorted(values)  # in Viet Nam the northing is always the larger one (above 550 km)
    if not (100000 <= east <= 900000 and 0 < north < 1e7):
        raise CoordinateError("Tọa độ phẳng cần đủ mét: X khoảng 7 chữ số, Y 6 chữ số. Ví dụ 2325789 588135.")
    return "plane", east, north, zone
