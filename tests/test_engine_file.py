"""vGeoEngine in a file: its functions, the search, the first start."""

import re
from pathlib import Path

import pytest


@pytest.fixture
def store(qgis_app, monkeypatch, tmp_path):
    from vgeoint.engine import context

    monkeypatch.delenv("VGEOINT_DB_PATH", raising=False)
    monkeypatch.setattr("vgeoint.common.storage.default_path", lambda name: str(tmp_path / "mặc định" / name))
    context.reset()
    yield context
    context.reset()


def one(db, sql, *values):
    from vgeoint.engine.entities import _scalar

    return _scalar(db, sql, *values)


def run(db, sql, *values):
    from qgis.PyQt.QtSql import QSqlQuery

    query = QSqlQuery(db)
    query.prepare(sql)
    for v in values:
        query.addBindValue(v)
    assert query.exec(), query.lastError().text()
    return query


def rows(db, sql):
    query, found = run(db, sql), []
    while query.next():
        found.append(tuple(query.value(i) for i in range(query.record().count())))
    return found


def test_the_given_file_is_copied_once(store, tmp_path):
    from vgeoint.common.storage import GIVEN_DIR

    given, mine = GIVEN_DIR / "doi_tuong.sqlite", tmp_path / "mặc định" / "doi_tuong.sqlite"
    before = given.read_bytes()
    run(store.database(), "insert into tbl_nhomdoituong(ten) values('Nhóm riêng')")
    store.reset()  # the next start, or a newer version of the program
    assert rows(store.database(), "select count(*) from tbl_nhomdoituong") == [(10,)]
    assert given.read_bytes() == before and [p.name for p in mine.parent.iterdir()] == ["doi_tuong.sqlite"]


def test_tables_are_those_of_the_given_file(store):
    from vgeoint.engine.file_store import TABLES, columns_of

    for table in TABLES:
        assert [r[1] for r in rows(store.database(), f"pragma table_info({table})")] == columns_of(table), table


def test_a_folder_that_refuses_leaves_nothing(store, tmp_path, monkeypatch):
    def full(source, target):
        target.write_bytes(b"half")
        raise OSError("disk full")

    monkeypatch.setattr("vgeoint.common.storage.copyfile", full)
    assert not store.database().isOpen() and list((tmp_path / "mặc định").iterdir()) == []


def test_new_file_has_what_the_installer_brought(store):
    from vgeoint.engine.entities import BGroup, BObjectAbstract

    db = store.database()
    assert db.isOpen()
    assert len(BGroup.get_all(db)) == 9
    for table, count in (("tbl_hinhanh", 438), ("tbl_video", 28), ("tbl_tailieu", 164)):
        assert rows(db, f"select count(*) from {table}") == [(count,)]
    b52 = BObjectAbstract()
    b52.update_from_ido(db, "MBA00001")
    assert b52.name() == "B-52H"
    assert rows(db, "pragma foreign_key_check") == []


def test_every_call_of_the_program_is_known(store):
    from vgeoint.engine import file_store

    called = set()
    for file in Path(file_store.__file__).parent.glob("*.py"):
        if file.name != "file_store.py":
            called |= set(re.findall(r"func_\w+", file.read_text(encoding="utf-8")))
    assert called - file_store.FUNCTIONS.keys() == set()
    db = store.database()
    for name in file_store.FUNCTIONS:  # valid SQL, whatever the values
        query = file_store.call(db, name, (1,) * 12)
        text = query.lastError().text()
        assert query.isActive() or "constraint failed" in text, (name, text)


def test_vietnamese_names_in_any_case(store):
    from vgeoint.engine.entities import exec_query

    db = store.database()
    assert one(db, "func_layid_nhomdoituong", "MÁY BAY") == one(
        db, "func_layid_nhomdoituong", "Máy bay") > 0
    assert one(db, "func_layid_nhomdoituong", "Máy") == -1
    path = "Ảnh/Tàu (1)/a+b.jpg"
    exec_query(db, "func_them_hinhanh", path, "")
    first = one(db, "func_layid_hinhanh", path)
    exec_query(db, "func_them_hinhanh", path.upper(), "")
    assert first > 0 and one(db, "func_layid_hinhanh", path.upper()) == first
    assert one(db, "func_layid_hinhanh", path.replace(".", "x")) == -1  # the point is a point


def test_search_text(store):
    from vgeoint.engine.file_store import like

    db = store.database()
    for i, name in enumerate(("Tiêm kích ĐA NĂNG", "O'Neil 50%", "a.b")):
        run(db, "insert into tbl_doituong(ten, ido_phanloai) values(?, ?)", name, f"TYP9{i:04}")

    def found(text):
        return [r[0] for r in rows(db, "select ten from tbl_doituong where ido_phanloai >= 'TYP9' and " + like("ten", text))]

    assert found("đa năng") == ["Tiêm kích ĐA NĂNG"]
    assert found("o'neil") == ["O'Neil 50%"]
    assert found("a.b") == ["a.b"] and found(".") == ["a.b"]
    assert len(found("")) == 3


def test_file_that_cannot_be_opened(store, qtbot, tmp_path, monkeypatch):
    from qgis.PyQt.QtWidgets import QMessageBox

    from vgeoint.engine.main_window import MainWindow

    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text, *a: said.append(text))
    bad = tmp_path / "hỏng.sqlite"
    bad.write_text("không phải", encoding="utf-8")
    monkeypatch.setenv("VGEOINT_DB_PATH", str(bad))
    store.reset()
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=3000)
    assert "hỏng.sqlite" in said[0] and "không phải kho" in said[0]
    assert bad.read_text(encoding="utf-8") == "không phải"
