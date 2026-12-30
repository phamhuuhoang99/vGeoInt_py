"""Nạp danh sách của đơn vị: places with a name and a position, read from an Excel or CSV file. Not in the C++ app. No widgets
here (dialog: vgeoint.app.dialogs.unit_list).

The columns are found from their headings, else from what is in them. A line whose position cannot be read is never dropped
in silence: it comes back with its number in the file and the reason.
"""

import csv
import io
import re
import unicodedata
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path

from vgeoint.app import coordinates as cd
from vgeoint.app import target_book as tb

SHEETS = {".xlsx": "XLSX", ".xlsm": "XLSX", ".xls": "XLS", ".ods": "ODS"}
TEXTS = (".csv", ".txt", ".tsv")
MOST = 20000  # lines of a file
SAMPLE = 200  # lines that are tried to find the columns
SAME = 100  # metres: a target of the same name this near is the same one
WINDOW = 300  # metres, the side of the pictures that the target gets later
DEFAULT_TYPE = "Đối tượng"
OUTSIDE = "Nằm ngoài Việt Nam"


class ListError(Exception):
    """Its text is for the user."""


@dataclass
class Table:
    name: str  # of the sheet
    rows: list[tuple[int, list[str]]]  # (number of the line in the file, cells); only the lines with something in them

    @property
    def width(self) -> int:
        return max((len(cells) for _, cells in self.rows), default=0)


@dataclass
class Layout:
    """Which column is what; None for a column that the file does not have."""
    first: int | None = None  # latitude or X; or both numbers, or MGRS, in one column
    second: int | None = None
    name: int | None = None
    type: int | None = None
    note: int | None = None
    day: int | None = None
    start: int = 0  # index in Table.rows of the first line of data


@dataclass
class Point:
    line: int
    name: str
    type: str
    note: str
    day: str  # yyyy-mm-dd or ""
    lon: float
    lat: float
    outside: bool  # of Viet Nam
    written: str = ""  # the position as it is in the file


@dataclass
class Wrong:
    line: int
    name: str
    written: str
    reason: str


@dataclass
class Result:
    points: list[Point] = field(default_factory=list)
    wrong: list[Wrong] = field(default_factory=list)
    kinds: set[str] = field(default_factory=set)  # "geo", "plane", "mgrs"


def plain(text: str) -> str:
    """Small letters without marks."""
    text = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    return "".join(c for c in text if not unicodedata.combining(c))


# ---------------------------------------------------------------------- file
def read_file(path: str) -> list[Table]:
    """The sheets that have something in them."""
    suffix = Path(path).suffix.lower()
    if suffix not in SHEETS and suffix not in TEXTS:
        raise ListError("Chỉ đọc được tệp Excel (.xlsx, .xls), .ods hoặc .csv.")
    try:
        tables = _read_sheets(path, SHEETS[suffix]) if suffix in SHEETS else [_read_text(path)]
    except OSError as e:
        raise ListError(f"Không mở được tệp: {e.strerror or e}") from e
    tables = [t for t in tables if t.rows]
    if not tables:
        raise ListError("Tệp không có dữ liệu.")
    if any(len(t.rows) > MOST for t in tables):
        raise ListError(f"Danh sách dài quá {MOST} dòng. Hãy chia thành nhiều tệp.")
    return tables


def _clean(text) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text or "")).strip()


def _cell(text) -> str:
    """Numbers come as they are stored: 21.028500000000001, 1.0585420000000001E2; days as 2025/02/05."""
    text = _clean(text)
    if re.fullmatch(r"-?\d+(\.\d+)?[Ee][+-]?\d+|-?\d+\.\d{6,}", text):
        number = f"{float(text):.12g}"
        return number if "e" not in number else text
    found = re.fullmatch(r"(\d{4})/(\d\d)/(\d\d)(?: 00:00:00(?:\.0+)?)?", text)
    return f"{found[3]}/{found[2]}/{found[1]}" if found else text


def _read_sheets(path: str, driver: str) -> list[Table]:
    from osgeo import gdal

    with open(path, "rb"):  # what the system says of a file that cannot be opened is clearer
        pass
    broken = ListError("Không đọc được tệp này. Có thể tệp bị hỏng hoặc đặt mật khẩu; hãy mở bằng Excel rồi lưu lại thành .xlsx.")
    try:
        with gdal.quiet_errors(), gdal.config_options({f"OGR_{driver}_HEADERS": "DISABLE", f"OGR_{driver}_FIELD_TYPES": "STRING"}):
            ds = gdal.OpenEx(path, gdal.OF_VECTOR, allowed_drivers=[driver])
            if ds is None:
                raise broken
            tables = []
            for i in range(ds.GetLayerCount()):
                layer = ds.GetLayer(i)
                rows = []
                for n, f in enumerate(layer, 1):
                    cells = [_cell(f.GetFieldAsString(k)) if f.IsFieldSetAndNotNull(k) else "" for k in range(f.GetFieldCount())]
                    if any(cells):
                        rows.append((n, cells))
                tables.append(Table(layer.GetName(), rows))
            return tables
    except RuntimeError as e:
        raise broken from e


def _read_text(path: str) -> Table:
    data = Path(path).read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16", errors="replace")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1258", errors="replace")  # Vietnamese Windows
    said = re.match(r"sep=(.)\r?\n", text)  # written by Excel
    if said:
        rows = _split(text[said.end():], said[1], 1)
    else:
        rows = max((_split(text, d) for d in ";\t|,"), key=_evenness)  # the first one of equals
    return Table("", rows)


def _split(text: str, delimiter: str, before: int = 0) -> list[tuple[int, list[str]]]:
    reader, rows, line = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter), [], 0
    try:
        for cells in reader:
            cells = [_clean(c) for c in cells]
            if any(cells):
                rows.append((before + line + 1, cells))
            line = reader.line_num
    except csv.Error:
        return []
    return rows


def _evenness(rows) -> float:
    """The part of the lines that have the usual number of columns, when that is more than one."""
    counts = [len(cells) for _, cells in rows]
    usual = max(set(counts), key=counts.count, default=0)
    return counts.count(usual) / len(counts) if usual > 1 else 0


# ------------------------------------------------------------------- columns
ROLES = [
    ("skip", r"^(stt|tt|so tt|so thu tu|no|id)$"),
    ("day", r"^ngay|^thoi gian|^date"),
    ("note", r"ghi chu|mo ta|dac diem|^note|^remark"),
    ("type", r"^(phan |chung )?loai|^kieu|^type|^category"),
    ("both", r"(vi do|\blat).*(kinh do|\blon)|(kinh do|\blon).*(vi do|\blat)|\bx\W{1,3}y\b"),
    ("lat", r"\bvi do\b|\blat(itude)?\b"),
    ("lon", r"\bkinh do\b|\blon(g|gitude)?\b|\blng\b"),
    ("x", r"^(toa do )?x\b|^northing|^n$|^bac$"),
    ("y", r"^(toa do )?y\b|^easting|^e$|^dong$"),
    ("both", r"toa do|mgrs|coordinate|^vi tri"),
    ("name", r"^ten|^name|muc tieu|doi tuong|dia danh|don vi|so hieu|ky hieu"),
]
PLACES = ("lat", "lon", "x", "y")


def role_of(text: str) -> str:
    text = plain(text)
    if not text or len(text) > 60:
        return ""
    return next((role for role, words in ROLES if re.search(words, text)), "")


def _headings(table: Table) -> tuple[int, int, list[list[str]]]:
    """(first line of the headings, the line after them, the roles of every column); headings may take two lines, with X and Y
    under "Tọa độ"."""
    roles = [[role_of(c) for c in cells] for _, cells in table.rows[:30]]
    scores = [len({r for r in line if r}) for line in roles]
    best = max(range(len(scores)), key=lambda i: scores[i], default=0)
    if not scores or not (scores[best] >= 2 or set(roles[best]) & {*PLACES, "both"}):
        return 0, 0, [[] for _ in range(table.width)]
    first, end = best, best + 1
    if end < len(roles) and set(roles[end]) & set(PLACES) and not set(roles[best]) & set(PLACES):
        end += 1
    elif best and set(roles[best]) & set(PLACES) and not set(roles[best - 1]) & set(PLACES) and scores[best - 1]:
        first -= 1
    columns = []
    for c in range(table.width):
        found = [line[c] for line in roles[first:end] if c < len(line) and line[c]]
        columns.append(found[::-1])  # what is lower says more
    return first, end, columns


def find_layout(table: Table) -> Layout:
    _, start, columns = _headings(table)

    def having(role):
        return [c for c, roles in enumerate(columns) if roles and roles[0] == role]

    layout = Layout(start=start)
    lines = [cells for _, cells in table.rows[start:start + SAMPLE]]

    def count(first, second, strict=False) -> int:
        n = 0
        for cells in lines:
            try:
                kind, *values = read_position(_at(cells, first), _at(cells, second) if second is not None else None)
            except cd.CoordinateError:
                continue
            n += not (strict and kind == "geo" and not cd.in_vietnam(*values))
        return n

    ways = [*zip(having("lat"), having("lon")), *((c, None) for c in having("both")), *zip(having("x"), having("y"))]
    counted = [(count(*way), way) for way in ways]
    if not any(n for n, _ in counted):  # by what is in the columns; numbers that count the lines are no degrees
        some = [c for c in range(min(table.width, 16)) if any(re.search(r"\d", _at(cells, c)) for cells in lines)]
        ways = [*((c, None) for c in some), *combinations(some, 2)]
        counted += [(count(*way, strict=True), way) for way in ways]
    if counted:
        most, way = max(counted, key=lambda f: f[0])
        if most:
            layout.first, layout.second = way
        else:  # named, but nothing in them can be read: the reasons are shown
            layout.first, layout.second = counted[0][1] if having("lat") or having("both") or having("x") else (None, None)
    used = {layout.first, layout.second}
    for role in ("name", "type", "note", "day"):
        found = [c for c in having(role) if c not in used]
        if role == "name":  # "Tên" rather than "Đơn vị"
            found.sort(key=lambda c: not plain(_heading(table, c, start)).startswith("ten"))
        setattr(layout, role, found[0] if found else None)
    if layout.name is None and layout.first is not None:  # the first column of words
        taken = used | {layout.type, layout.note, layout.day}
        for c in range(table.width):
            said = [_at(cells, c) for cells in lines if _at(cells, c)]
            if c not in taken and said and sum(bool(re.search(r"[^\W\d_]", s)) for s in said) > len(said) / 2:
                layout.name = c
                break
    return layout


def _heading(table: Table, column: int, start: int) -> str:
    """What is written lowest over a column."""
    for _, cells in reversed(table.rows[:start]):
        if _at(cells, column):
            return _at(cells, column)
    return ""


def column_names(table: Table, layout: Layout) -> list[str]:
    """For the choice of the columns: "B: Vĩ độ"; without headings, with what is in the first line."""
    names = []
    for c in range(table.width):
        letter = (chr(64 + c // 26) if c >= 26 else "") + chr(65 + c % 26)
        text = _heading(table, c, layout.start)
        if not text:
            text = next((_at(cells, c) for _, cells in table.rows[layout.start:] if _at(cells, c)), "")
        names.append(f"{letter}: {text[:28]}" if text else letter)
    return names


def _at(cells: list[str], column: int | None) -> str:
    return cells[column] if column is not None and column < len(cells) else ""


# ------------------------------------------------------------------- system
def stated_system(table: Table, layout: Layout, more: str = "") -> tuple[str | None, str | None]:
    """What the file says of its system, in the headings, the title over them or its name (`more`): ("wgs" / "vn" or None,
    "vn_utm:48" / "utm:48" / "tm3:105.0" or None). None: not said, or not enough."""
    over = [_at(cells, c) for _, cells in table.rows[:layout.start] for c in (layout.first, layout.second)]
    for text in (" ".join(over), " ".join([*(c for _, cells in table.rows[:layout.start] for c in cells), table.name, more])):
        text = plain(text).replace("_", " ")
        vn, wgs = bool(re.search(r"vn\W?2000", text)), "wgs" in text
        datum = "vn" if vn and not wgs else "wgs" if wgs and not vn else None
        plane = None
        meridian = re.search(r"(?:kinh tuyen|ktt|truc)\D{0,12}(10[3-8])(?:[.,](\d{1,2})|\s*(?:°|º|o|do)\s*(\d{2}))?", text)
        zone = re.search(r"(?:mui|zone|utm)\D{0,6}(48|49|50)(?!\d)", text)
        if meridian:
            value = float(f"{meridian[1]}.{meridian[2]}") if meridian[2] else int(meridian[1]) + int(meridian[3] or 0) / 60
            plane = f"tm3:{value}" if value in cd.MERIDIANS else None
        elif zone and datum:
            plane = f"{'vn_utm' if datum == 'vn' else 'utm'}:{zone[1]}"
        if datum or plane:
            return datum, plane
    return None, None


# ----------------------------------------------------------------- positions
def read_position(first: str, second: str | None = None):
    """As coordinates.read, from one cell or from two."""
    if second is None:
        found = cd.read(first) if first else None
    elif first and second:
        found = cd.read(f"{first} {second}")
    elif first or second:
        try:
            found = cd.read(first or second)  # both numbers in one of the two
        except cd.CoordinateError:
            raise cd.CoordinateError("Thiếu một trong hai số tọa độ") from None
    else:
        found = None
    if found is None:
        raise cd.CoordinateError("Không có tọa độ")
    if found[0] == "geo" and abs(found[1]) < 1e-9 and abs(found[2]) < 1e-9:
        raise cd.CoordinateError("Tọa độ bằng 0")
    return found


def place_of(found, datum: str, plane: str) -> tuple[float, float]:
    """(lon, lat) in WGS 84."""
    kind, *values = found
    if kind == "plane":
        east, north, zone = values
        system, number = plane.split(":")
        if zone and system == "tm3":
            raise cd.CoordinateError(f"Số múi {zone} ở đầu là của múi 6°, khác hệ đã chọn")
        place = cd.from_plane(east, north, system, zone or float(number))
    elif kind == "geo" and datum == "vn":
        place = cd.convert(*values, cd.geographic(True), cd.geographic())
    else:
        place = tuple(values)
    cd.describe(*place)
    return place


def read_day(text: str) -> str | None:
    """As target_book.read_day, also yyyy-mm-dd."""
    found = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text.strip())
    return tb.read_day(f"{found[3]}/{found[2]}/{found[1]}" if found else text)


def read_points(table: Table, layout: Layout, datum: str = "wgs", plane: str = "vn_utm:48") -> Result:
    result, seen = Result(), {}
    known = {layout.first, layout.second, layout.name, layout.type, layout.note, layout.day}
    others = [(c, _heading(table, c, layout.start)) for c in range(table.width) if c not in known]
    others = [(c, h) for c, h in others if h and role_of(h) not in ("skip", "both", *PLACES)]
    for line, cells in table.rows[layout.start:]:
        name = _at(cells, layout.name) or f"Dòng {line}"
        both = (_at(cells, layout.first), _at(cells, layout.second)) if layout.second is not None else (_at(cells, layout.first),)
        written = "; ".join(t for t in both if t)
        try:
            found = read_position(*both)
            result.kinds.add(found[0])
            lon, lat = place_of(found, datum, plane)
        except cd.CoordinateError as e:
            reason = str(e).rstrip(".")
            result.wrong.append(Wrong(line, name, written, "Không đọc được tọa độ" if str(e) == cd.HELP else reason))
            continue
        key = (plain(name) if layout.name is not None and _at(cells, layout.name) else "", round(lon, 5), round(lat, 5))
        if key in seen:
            result.wrong.append(Wrong(line, name, written, f"Trùng với dòng {seen[key]}"))
            continue
        seen[key] = line
        notes = [_at(cells, layout.note)]
        day = read_day(_at(cells, layout.day))
        if day is None:  # what is no day of the past is kept as words
            notes.append(f"Ngày: {_at(cells, layout.day)}")
        notes += [f"{heading}: {_at(cells, c)}" for c, heading in others if _at(cells, c)]
        result.points.append(Point(line, name, _at(cells, layout.type) or DEFAULT_TYPE, ". ".join(n.rstrip(". ") for n in notes if n),
                                   day or "", lon, lat, not cd.in_vietnam(lon, lat), written))
    return result


# --------------------------------------------------------------- target book
def add_to_book(book: tb.Book, points: list[Point], source: str) -> tuple[int, int]:
    """(how many were added, how many are in the book already: the same name at the same place). Written once, at the end."""
    there: dict[str, list[tb.Target]] = {}
    for t in book.targets:
        there.setdefault(plain(t.name), []).append(t)
    new, following = [], book.next
    for p in points:
        if any(tb.distance((p.lon, p.lat), t.place) <= SAME for t in there.get(plain(p.name), [])):
            continue
        # With a day somebody saw it then; without one nothing is known of today
        sighting = tb.Sighting(p.day, tb.THERE if p.day else tb.UNSURE, p.lon, p.lat, source)
        new.append(tb.Target(following + len(new), p.name, p.type, WINDOW, p.note, [sighting]))
    if new:
        book.targets += new
        book.next = following + len(new)
        book.save()
    return len(new), len(points) - len(new)
