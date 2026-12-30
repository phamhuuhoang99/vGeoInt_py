"""The data of vGeoEngine in one SQLite file: its tables, and the statements behind the functions that the C++ app had in
its PostgreSQL database, by their names there."""

import re

from qgis.PyQt.QtSql import QSqlDatabase, QSqlQuery

MEDIA = {"hinhanh": True, "video": True, "tailieu": False}  # name in the tables: whether it has a small picture

# Table: its columns, in an order in which the parents come first, as in resources/database/doi_tuong.sqlite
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

_PLACE = re.compile(r"\{(~?)(\d+)\}")


def escape(text: str) -> str:
    return re.sub(r"([^\w\s'])", r"\\\1", text)


def pattern(text: str) -> str:
    """For `regexp`: the whole of `text` in any case, Vietnamese letters too."""
    return f"(?i)^{escape(text)}\\z"


def like(column: str, text: str) -> str:
    """A condition: `text` is somewhere in the column, in any case."""
    return f"{column} regexp '(?is){escape(text).replace(chr(39), chr(39) * 2)}'"


def call(db: QSqlDatabase, name: str, values: tuple) -> QSqlQuery:
    """The query of the function `name`, run, well or not."""
    query = None
    for statement in FUNCTIONS[name]:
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
