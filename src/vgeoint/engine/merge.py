"""Bring the data of another vGeoEngine file into this one.

The numbers (id, ido) are given by each machine for itself, so that the same number means different things in two files.
What is the same is known by its name and its place: group, class, type, object. Pictures, videos and documents are known
by their path. Upper and lower case do not matter, as in vGeoEngine itself.
"""

import unicodedata
from contextlib import closing
from dataclasses import dataclass, field
from sqlite3 import Connection, connect

from vgeoint.engine.backup import read_only
from vgeoint.engine.defines import make_ido
from vgeoint.engine.entities import _GROUP_CODES

GROUP, CLASS, TYPE, OBJECT = range(4)
_TABLE = {GROUP: "tbl_nhomdoituong", CLASS: "tbl_loaidoituong", TYPE: "tbl_kieudoituong", OBJECT: "tbl_doituong"}
_PARENT = {CLASS: "id_nhom", TYPE: "id_loai", OBJECT: "ido_phanloai"}
_CODE = {GROUP: "GRP", CLASS: "CLS", TYPE: "TYP"}
MEDIA = {"hinhanh": "ảnh", "video": "video", "tailieu": "tài liệu"}
_SMALL = {"hinhanh": "hinhanh_thunho", "video": "hinhanh_thunho", "tailieu": "''"}
ATTRIBUTES = {
    "MBA": ("tbl_maybay", {
        "chieudaithan": "Chiều dài", "saicanh": "Sải cánh", "chieucao": "Chiều cao", "dongco": "Động cơ",
        "vmax": "Vận tốc tối đa", "hmax": "Độ cao tối đa", "tambay_max": "Tầm bay tối đa",
        "bankinh_hoatdong": "Bán kính hoạt động", "nuoc_sanxuat": "Nước sản xuất"}),
    "TAU": ("tbl_tauthuyen", {
        "chieudai": "Chiều dài", "chieurong": "Chiều rộng", "momnuoc": "Mớm nước", "taitrong": "Tải trọng",
        "dongco": "Động cơ", "chanvit": "Chân vịt", "congsuat": "Công suất", "tocdo": "Tốc độ",
        "tamhoatdong": "Tầm hoạt động", "thuythudoan": "Thủy thủ đoàn", "nuocsohuu": "Nước sở hữu"}),
    "XET": ("tbl_xetang", {
        "chieudai": "Chiều dài", "chieurong": "Chiều rộng", "taitrong": "Tải trọng", "nuoc_sohuu": "Nước sở hữu"}),
    "TTL": ("tbl_trandiatenlua", {
        "so_be": "Số bệ", "so_xerada": "Số xe rađa", "so_xechihuy": "Số xe chỉ huy", "duongkinh": "Đường kính",
        "nuoc_sohuu": "Nước sở hữu"}),
}
NOTE = "ghi_chu"
MINE, THEIRS, BOTH = range(3)


def fold(text) -> str:
    return " ".join(unicodedata.normalize("NFC", str(text or "")).casefold().split())


def path_key(path: str) -> str:
    return path.replace("\\", "/").casefold()


_CODES = {fold(name): code for name, code in _GROUP_CODES.items()}


@dataclass
class Entity:
    """A group, class, type or object, with all that belongs to it."""
    kind: int
    key: tuple[str, ...]
    names: tuple[str, ...]  # from the group down to itself
    id: int
    ido: str
    parent: tuple[str, ...] | None = None
    note: str = ""
    media: dict[str, dict[str, tuple[str, str]]] = field(default_factory=lambda: {m: {} for m in MEDIA})  # path, small one
    attributes: dict | None = None  # None: never written

    def text(self) -> str:
        return " › ".join(self.names)


@dataclass
class Item:
    """What the other file has and this one has not."""
    entity: Entity
    new: bool  # the entity itself, or only something more of it
    media: dict[str, list[str]]
    note: bool
    attributes: list[str] | None  # columns; None: no attributes at all to bring

    def text(self) -> str:
        parts = [f"{len(paths)} {MEDIA[m]}" for m, paths in self.media.items() if paths]
        if self.note:
            parts.append("ghi chú")
        if self.attributes:
            labels = ATTRIBUTES[self.entity.ido[:3]][1]
            parts.append("thuộc tính (" + ", ".join(labels[c].lower() for c in self.attributes) + ")")
        elif self.attributes is not None and not self.new:
            parts.append("bảng thuộc tính")
        return ", ".join(parts)


@dataclass
class Conflict:
    """Both files say something, not the same."""
    entity: Entity
    column: str  # or NOTE
    label: str
    mine: object
    theirs: object


Store = dict[tuple[str, ...], Entity]


def _blank(value) -> bool:
    """Not filled in: vGeoEngine writes 0 or nothing."""
    return value is None or (not value.strip() if isinstance(value, str) else value <= 0)


def _same(a, b) -> bool:
    if isinstance(a, str) or isinstance(b, str):
        return fold(a) == fold(b)
    return abs(a - b) < 1e-6 * max(1.0, abs(a), abs(b))


def _read(db: Connection) -> Store:
    store: Store = {}
    by_ido: dict[str, Entity] = {}

    def add(kind, id_, name, parent: Entity | None):
        name = str(name or "")
        code = _CODE.get(kind) or _CODES.get(parent.key[1], "###")
        key = (*parent.key, str(kind), fold(name)) if parent else (str(kind), fold(name))
        if key in store:  # two names that differ only in their case
            key = (*key[:-1], f"={name}")
        entity = Entity(kind, key, (*parent.names, name) if parent else (name,), id_, make_ido(code, id_),
                        parent.key if parent else None)
        store[key] = entity
        by_ido[entity.ido] = entity

    for kind, table in _TABLE.items():
        # An object whose type has been removed is seen nowhere in vGeoEngine: it stays behind here too
        for id_, name, parent in db.execute(f"select id, ten, {_PARENT.get(kind, 'null')} from {table} order by id").fetchall():
            if kind == GROUP:
                add(kind, id_, name, None)
                continue
            ido = parent if kind == OBJECT else make_ido(_CODE[kind - 1], parent or 0)
            if ido in by_ido:
                add(kind, id_, name, by_ido[ido])

    for ido, note in db.execute("select ido, ghi_chu from tbl_ghichu"):
        if ido in by_ido:
            by_ido[ido].note = note or ""
    for media, small in _SMALL.items():
        for ido, path, picture in db.execute(
                f"select c.ido, m.duong_dan, {small} from tbl_chitiet_{media} c join tbl_{media} m on m.id = c.id_{media} "
                "order by m.id"):
            if ido in by_ido:
                by_ido[ido].media[media][path_key(path)] = (path, picture or "")
    for table, labels in ATTRIBUTES.values():
        for ido, *values in db.execute(f"select ido, {', '.join(labels)} from {table}"):
            if ido in by_ido:
                by_ido[ido].attributes = dict(zip(labels, values))
    return store


def read(path) -> Store:
    with closing(read_only(path)) as db:
        return _read(db)


def _item(theirs: Entity, mine: Entity | None) -> Item | None:
    media = {m: [p for p in found if mine is None or p not in mine.media[m]] for m, found in theirs.media.items()}
    note = not _blank(theirs.note) and (mine is None or _blank(mine.note))
    attributes = None
    if theirs.attributes is not None:
        attributes = [c for c, v in theirs.attributes.items()
                      if not _blank(v) and (mine is None or mine.attributes is None or _blank(mine.attributes[c]))]
        if not attributes and mine is not None and mine.attributes is not None:
            attributes = None
    if mine is None or note or attributes is not None or any(media.values()):
        return Item(theirs, mine is None, media, note, attributes)
    return None


def compare(mine: Store, theirs: Store) -> tuple[list[Item], list[Conflict]]:
    items, conflicts = [], []
    for key, their in theirs.items():
        my = mine.get(key)
        item = _item(their, my)
        if item:
            items.append(item)
        if my is None:
            continue
        # What was joined once (BOTH) is not asked again
        if not _blank(my.note) and not _blank(their.note) and fold(their.note) not in fold(my.note):
            conflicts.append(Conflict(their, NOTE, "Ghi chú", my.note, their.note))
        if my.attributes and their.attributes:
            for column, label in ATTRIBUTES[their.ido[:3]][1].items():
                a, b = my.attributes[column], their.attributes[column]
                if not _blank(a) and not _blank(b) and not _same(a, b):
                    conflicts.append(Conflict(their, column, label, a, b))
    return items, conflicts


def apply(path, theirs: Store, items: list[Item], choices: list[tuple[Conflict, int]]) -> dict[str, int]:
    """Write the chosen items and answers into the file `path`: all of them or, with an exception, none.

    An item brings the places above it too when they are missing, by their names only unless they were chosen as well.
    Returns how many of each were added: "new", "note", "attributes", "changed" and the kinds of MEDIA.
    """
    done = dict.fromkeys(("new", *MEDIA, "note", "attributes", "changed"), 0)
    with closing(connect(path, timeout=5, isolation_level=None)) as db:
        db.execute("pragma foreign_keys = on")
        db.execute("begin immediate")
        try:
            _apply(db, theirs, items, choices, done)
            db.execute("commit")
        except BaseException:
            if db.in_transaction:
                db.execute("rollback")
            raise
    return done


def _apply(db: Connection, theirs: Store, items, choices, done):
    mine = _read(db)  # as it is now
    ids = {m: {path_key(p): i for i, p in db.execute(f"select id, duong_dan from tbl_{m} order by id desc")} for m in MEDIA}

    def ensure(key) -> Entity:
        if key in mine:
            return mine[key]
        their = theirs[key]
        parent = ensure(their.parent) if their.parent else None
        columns, values = ["ten"], [their.names[-1]]
        if parent:
            columns.append(_PARENT[their.kind])
            values.append(parent.ido if their.kind == OBJECT else parent.id)
        id_ = db.execute(f"insert into {_TABLE[their.kind]}({', '.join(columns)}) values({', '.join('?' * len(values))})",
                         values).lastrowid
        code = _CODE.get(their.kind) or their.ido[:3]
        mine[key] = Entity(their.kind, key, their.names, id_, make_ido(code, id_), their.parent)
        done["new"] += 1
        return mine[key]

    def set_note(entity, note):
        db.execute("insert into tbl_ghichu(ido, ghi_chu) values(?, ?) on conflict(ido) do update set ghi_chu = excluded.ghi_chu",
                   (entity.ido, note))
        entity.note = note

    def set_attributes(entity, values: dict):
        table = ATTRIBUTES[entity.ido[:3]][0]
        entity.attributes = {**(entity.attributes or {}), **values}
        columns = list(entity.attributes)
        db.execute(f"insert or replace into {table}(ido, {', '.join(columns)}) values(?{', ?' * len(columns)})",
                   (entity.ido, *entity.attributes.values()))

    for wanted in items:
        their, my = wanted.entity, ensure(wanted.entity.key)
        item = _item(their, my)  # again, since the file may have changed since it was compared
        if item is None:
            continue
        for media, paths in item.media.items():
            for key in paths:
                path, small = their.media[media][key]
                if key not in ids[media]:
                    columns = ("duong_dan", "hinhanh_thunho") if media != "tailieu" else ("duong_dan",)
                    ids[media][key] = db.execute(
                        f"insert into tbl_{media}({', '.join(columns)}) values({', '.join('?' * len(columns))})",
                        (path, small)[:len(columns)]).lastrowid
                db.execute(f"insert or ignore into tbl_chitiet_{media}(ido, id_{media}) values(?, ?)",
                           (my.ido, ids[media][key]))
                done[media] += 1
        if item.note:
            set_note(my, their.note)
            done["note"] += 1
        if item.attributes is not None:
            if my.attributes is None:
                set_attributes(my, their.attributes)
            else:
                set_attributes(my, {c: their.attributes[c] for c in item.attributes})
            done["attributes"] += bool(item.attributes)

    for conflict, choice in choices:
        my = mine.get(conflict.entity.key)
        if choice == MINE or my is None:
            continue
        if conflict.column == NOTE:
            set_note(my, conflict.theirs if choice == THEIRS else f"{my.note.rstrip()}\n\n{conflict.theirs}")
        else:
            set_attributes(my, {conflict.column: conflict.theirs})
        done["changed"] += 1
