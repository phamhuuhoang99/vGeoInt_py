"""The data of vGeoEngine in one SQLite file: the tables of sql/engine, and what its PostgreSQL functions do, which
SQLite does not have. Not in the C++ app."""

import re

from qgis.PyQt.QtSql import QSqlDatabase, QSqlQuery

from vgeoint.common.paths import SQL_DIR
from vgeoint.common.storage import CopyError, run

DUMP = SQL_DIR / "engine" / "init_vgeoengine.sql"  # with what the old installer brought: objects, small pictures, accounts
MEDIA = {"hinhanh": True, "video": True, "tailieu": False}  # name in the tables: whether it has a small picture

# Table: its columns, in an order in which the parents come first
TABLES = {
    "tbl_nhomdoituong": "id integer primary key autoincrement, ten text unique not null",
    "tbl_loaidoituong": "id integer primary key autoincrement, ten text not null, id_nhom integer references "
                        "tbl_nhomdoituong(id) on delete cascade on update cascade, unique (ten, id_nhom)",
    "tbl_kieudoituong": "id integer primary key autoincrement, ten text not null, id_loai integer references "
                        "tbl_loaidoituong(id) on delete cascade on update cascade, unique (ten, id_loai)",
    "tbl_doituong": "id integer primary key autoincrement, ten text not null, ido_phanloai text, unique (ten, ido_phanloai)",
    "tbl_ghichu": "ido text primary key, ghi_chu text",
    "tbl_hinhanh": "id integer primary key autoincrement, duong_dan text unique not null, hinhanh_thunho text",
    "tbl_video": "id integer primary key autoincrement, duong_dan text unique not null, hinhanh_thunho text",
    "tbl_tailieu": "id integer primary key autoincrement, duong_dan text unique not null",
    **{f"tbl_chitiet_{m}": f"ido text, id_{m} integer references tbl_{m}(id) on delete cascade on update cascade, "
                           f"primary key (ido, id_{m})" for m in MEDIA},
    "tbl_taikhoan": "id integer primary key autoincrement, tendangnhap text unique not null, matkhau text not null, "
                    "quyen integer not null",
    "tbl_maybay": "ido text primary key, chieudaithan real, saicanh real, chieucao real, dongco text, vmax real, "
                  "hmax real, tambay_max real, bankinh_hoatdong real, nuoc_sanxuat text",
    "tbl_tauthuyen": "ido text primary key, chieudai real, chieurong real, momnuoc real, taitrong real, dongco text, "
                     "chanvit integer, congsuat integer, tocdo real, tamhoatdong real, thuythudoan integer, nuocsohuu text",
    "tbl_xetang": "ido text primary key, chieudai real, chieurong real, taitrong real, nuoc_sohuu text",
    "tbl_trandiatenlua": "ido text primary key, so_be integer, so_xerada integer, so_xechihuy integer, duongkinh real, "
                         "nuoc_sohuu text",
}


def columns_of(table: str) -> list[str]:
    parts = re.split(r",\s*(?![^()]*\))", TABLES[table])
    return [p.split()[0] for p in parts if not p.startswith(("unique", "primary key ("))]


# ------------------------------------------------------------------ functions
# {n}: the n-th argument; {~n}: the same as a pattern for `regexp`, which takes no notice of the case.
# The last statement gives the answer of the function.
_CHANGED = "select changes() > 0"
_ID = "cast(substr({1}, 4) as integer)"
FUNCTIONS: dict[str, tuple[str, ...]] = {
    # groups, classes, types
    "func_layid_nhomdoituong": ("select coalesce((select id from tbl_nhomdoituong where ten regexp {~1}), -1)",),
    "func_laytatca_nhomdoituong": ("select id, ten from tbl_nhomdoituong order by id",),
    "func_them_nhomdoituong": ("insert into tbl_nhomdoituong(ten) values({1}) on conflict(ten) do nothing",),
    "func_laytatca_loaidoituong": ("select id, ten from tbl_loaidoituong where id_nhom = {1} order by id",),
    "func_them_loaidoituong": ("insert into tbl_loaidoituong(ten, id_nhom) values({1}, {2}) "
                               "on conflict(ten, id_nhom) do nothing",),
    "func_laytatca_kieudoituong": ("select id, ten from tbl_kieudoituong where id_loai = {1} order by id",),
    "func_them_kieudoituong": ("insert into tbl_kieudoituong(ten, id_loai) values({1}, {2}) "
                               "on conflict(ten, id_loai) do nothing",),
    "func_layid_loainhom": ("select l.id, l.id_nhom from tbl_kieudoituong k join tbl_loaidoituong l on l.id = k.id_loai "
                            "join tbl_nhomdoituong n on n.id = l.id_nhom where k.id = {1}",),
    "func_lay_tennhom_idt": (
        "select case when substr({1}, 1, 3) = 'TYP' then (select n.ten from tbl_kieudoituong k "
        "join tbl_loaidoituong l on l.id = k.id_loai join tbl_nhomdoituong n on n.id = l.id_nhom "
        f"where k.id = {_ID}) else (select ten from tbl_nhomdoituong where id = {_ID}) end",),
    # objects
    "func_layid_doituong": ("select coalesce((select id from tbl_doituong where ten regexp {~1} "
                            "and ido_phanloai = {2}), -1)",),
    "func_laytatca_doituong": ("select id, ten from tbl_doituong where ido_phanloai = {1} order by id",),
    "func_them_doituong": ("insert into tbl_doituong(ten, ido_phanloai) values({1}, {2}) "
                           "on conflict(ten, ido_phanloai) do nothing",),
    **{f"func_sua_{t}": (f"update tbl_{t} set ten = {{2}} where id = {{1}}",)
       for t in ("nhomdoituong", "loaidoituong", "kieudoituong", "doituong")},
    **{f"func_xoa_{t}": (f"delete from tbl_{t} where id = {{1}}",)
       for t in ("nhomdoituong", "loaidoituong", "kieudoituong", "doituong")},
    "func_lay_ten": ("select case substr({1}, 1, 3) " + " ".join(
        f"when '{code}' then (select ten from tbl_{t} where id = {_ID})"
        for code, t in (("GRP", "nhomdoituong"), ("CLS", "loaidoituong"), ("TYP", "kieudoituong"))
    ) + f" else (select ten from tbl_doituong where id = {_ID}) end",),
    "func_lay_ghichu": ("select ghi_chu from tbl_ghichu where ido = {1}",),
    "func_sua_ghichu": ("insert into tbl_ghichu(ido, ghi_chu) values({1}, {2}) "
                        "on conflict(ido) do update set ghi_chu = excluded.ghi_chu",),
    # accounts
    "func_laytatca_taikhoan": ("select tendangnhap, quyen from tbl_taikhoan order by id",),
    "func_kiemtra_dangnhap": ("select coalesce((select quyen from tbl_taikhoan where tendangnhap = {1} "
                              "and matkhau = {2}), -1)",),
    "func_them_taikhoan": ("insert into tbl_taikhoan(tendangnhap, matkhau, quyen) select {1}, {2}, {3} "
                           "where not exists (select 1 from tbl_taikhoan where tendangnhap regexp {~1})", _CHANGED),
    "func_doimatkhau_taikhoan": ("update tbl_taikhoan set matkhau = {2} where tendangnhap regexp {~1}", _CHANGED),
    "func_doiquyen_taikhoan": ("update tbl_taikhoan set quyen = {2} where tendangnhap regexp {~1}", _CHANGED),
    "func_xoa_taikhoan": ("delete from tbl_taikhoan where tendangnhap = {1}",),
}
for _m, _small in MEDIA.items():
    FUNCTIONS |= {
        f"func_layid_{_m}": (f"select coalesce((select id from tbl_{_m} where duong_dan regexp {{~1}}), -1)",),
        f"func_them_{_m}": (
            f"insert into tbl_{_m}(duong_dan{', hinhanh_thunho' if _small else ''}) select {{1}}{', {2}' if _small else ''} "
            f"where not exists (select 1 from tbl_{_m} where duong_dan regexp {{~1}})", _CHANGED),
        f"func_lay_ds{_m}": (f"select m.id, m.duong_dan{', m.hinhanh_thunho' if _small else ''} from tbl_chitiet_{_m} c "
                             f"join tbl_{_m} m on m.id = c.id_{_m} where c.ido = {{1}} order by m.id",),
        f"func_them_chitiet_{_m}": (f"insert into tbl_chitiet_{_m}(ido, id_{_m}) values({{1}}, {{2}}) "
                                    f"on conflict(ido, id_{_m}) do nothing",),
        f"func_xoa_chitiet_{_m}": (f"delete from tbl_chitiet_{_m} where ido = {{1}} and id_{_m} in "
                                   f"(select id from tbl_{_m} where duong_dan regexp {{~2}})",),
    }
for _t in ("maybay", "tauthuyen", "xetang", "trandiatenlua"):  # the attributes of an object
    _names = columns_of(f"tbl_{_t}")
    FUNCTIONS[f"func_lay_{_t}"] = (f"select {', '.join(_names[1:])} from tbl_{_t} where ido = {{1}}",)
    FUNCTIONS[f"func_them_{_t}"] = (
        f"insert into tbl_{_t}({', '.join(_names)}) values({', '.join(f'{{{i + 1}}}' for i in range(len(_names)))}) "
        f"on conflict(ido) do update set {', '.join(f'{n} = excluded.{n}' for n in _names[1:])}",)

_CALL = re.compile(r"\s*select (?:\* from )?(func_\w+)\((.*)\)\s*", re.S)
_PLACE = re.compile(r"\{(~?)(\d+)\}")


def escape(text: str) -> str:
    return re.sub(r"([^\w\s'])", r"\\\1", text)


def pattern(text: str) -> str:
    """For `regexp`: the whole of `text` in any case, Vietnamese letters too."""
    return f"(?i)^{escape(text)}\\z"


def call(db: QSqlDatabase, sql: str, values: tuple) -> QSqlQuery | None:
    """What `select func_...(?, ...)` gives on the server; None when `sql` is no such call. The query returned has been
    run, well or not."""
    found = _CALL.fullmatch(sql)
    if found is None:
        return None
    query = None
    for statement in FUNCTIONS[found.group(1)]:
        bound = []

        def take(place, bound=bound):
            value = values[int(place.group(2)) - 1]
            bound.append(pattern(str(value)) if place.group(1) else value)
            return "?"

        query = QSqlQuery(db)
        query.prepare(_PLACE.sub(take, statement))
        for value in bound:
            query.addBindValue(value)
        if not query.exec():
            break
    return query


def translate(sql: str) -> str:
    """A search as written for the server."""
    def like(m):
        parts = re.split(r"([%_])", m.group(2))  # quotes stay doubled
        return f"{m.group(1)} regexp '(?is){''.join({'%': '.*', '_': '.'}.get(p) or escape(p) for p in parts)}'"

    sql = re.sub(r"substring\(([\w.]+), ?4\)::int", r"cast(substr(\1, 4) as integer)", sql)
    return re.sub(r"([\w.]+) ilike '%((?:[^']|'')*)%'", like, sql)


# ------------------------------------------------------------------- new file
def _value(text: str):
    """A value as `copy ... from stdin` has it."""
    if text == r"\N":
        return None
    return re.sub(r"\\(.)", lambda m: {"t": "\t", "n": "\n", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}.get(
        m.group(1), m.group(1)), text, flags=re.S)


def read_dump(text: str) -> dict[str, tuple[list[str], list[list]]]:
    """Table: its columns and rows, of a plain pg_dump."""
    tables, rows = {}, None
    for line in text.split("\n"):
        if rows is not None:
            if line == r"\.":
                rows = None
            else:
                rows.append([_value(v) for v in line.split("\t")])
            continue
        start = re.match(r"COPY public\.(tbl_\w+) \((.*)\) FROM stdin;", line)
        if start:
            rows = []
            tables[start.group(1)] = (start.group(2).split(", "), rows)
    return tables


def make(db):
    """The tables of a new file, with the data that the old installer brought. `db`: a connection of sqlite3."""
    given = read_dump(DUMP.read_text(encoding="utf-8"))
    for table, columns in TABLES.items():
        db.execute(f"create table {table}({columns})")
        names, rows = given.get(table, ([], []))
        if rows:
            db.executemany(f"insert into {table}({', '.join(names)}) values({', '.join('?' * len(names))})", rows)


# --------------------------------------------------------------- from PostgreSQL
def copy_from(source: QSqlDatabase, target: QSqlDatabase) -> str:
    """The data of a server in place of that of the file: all or nothing. Only reads `source`. The numbers of the objects
    are part of their codes (MBA00012), so the two cannot be mixed."""
    if not target.transaction():
        raise CopyError(target.lastError().text())
    counts = {}
    try:
        for table in reversed(TABLES):
            run(target, f"delete from {table}")
        for table in TABLES:
            names = columns_of(table)
            query = run(source, f"select {', '.join(names)} from {table}")
            counts[table] = 0
            while query.next():
                run(target, f"insert into {table}({', '.join(names)}) values({', '.join('?' * len(names))})",
                    *(None if query.isNull(i) else query.value(i) for i in range(len(names))))
                counts[table] += 1
    except Exception:
        target.rollback()
        raise
    if not target.commit():
        message = target.lastError().text()
        target.rollback()
        raise CopyError(message)
    return (f"{counts['tbl_doituong']} đối tượng, {counts['tbl_hinhanh']} ảnh, {counts['tbl_video']} video, "
            f"{counts['tbl_tailieu']} tài liệu, {counts['tbl_taikhoan']} tài khoản")
