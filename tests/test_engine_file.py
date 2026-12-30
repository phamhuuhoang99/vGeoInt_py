"""vGeoEngine in a file: the functions of the server in SQLite, the copy from PostgreSQL, the choice of the place."""

import re
from pathlib import Path

import pytest

from vgeoint.common.database import FILE


@pytest.fixture
def store(qgis_app, monkeypatch, tmp_path):
    from vgeoint.common.utils import app_settings
    from vgeoint.engine import context

    for key in ("KIND", "PATH", "HOST", "PORT", "NAME", "USER", "PASSWORD"):
        monkeypatch.delenv(f"VGEOINT_DB_{key}", raising=False)
    monkeypatch.setattr("vgeoint.common.storage.default_path", lambda name: str(tmp_path / "mặc định" / name))
    app_settings("vGeoEngine").remove("Database")
    context.reset()
    yield context
    context.reset()
    app_settings("vGeoEngine").remove("Database")


def one(db, sql, *values):
    from vgeoint.engine.entities import _scalar

    return _scalar(db, sql, *values)


def rows(db, sql):
    from vgeoint.common.storage import run

    query, found = run(db, sql), []
    while query.next():
        found.append(tuple(query.value(i) for i in range(query.record().count())))
    return found


def test_new_file_has_what_the_installer_brought(store):
    from vgeoint.engine.entities import BGroup, BObjectAbstract

    db = store.database()
    assert store.config().kind == FILE and db.isOpen()
    assert len(BGroup.get_all(db)) == 9
    for table, count in (("tbl_hinhanh", 438), ("tbl_video", 28), ("tbl_tailieu", 164), ("tbl_taikhoan", 2)):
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
    assert called - file_store.FUNCTIONS.keys() - {"func_"} == set()
    db = store.database()
    for name in file_store.FUNCTIONS:  # valid SQL, whatever the values
        query = file_store.call(db, f"select {name}(?)", (1,) * 12)
        text = query.lastError().text()
        assert query.isActive() or "constraint failed" in text, (name, text)


def test_vietnamese_names_in_any_case(store):
    from vgeoint.engine.entities import exec_query

    db = store.database()
    assert one(db, "select func_layid_nhomdoituong(?::varchar)", "MÁY BAY") == one(
        db, "select func_layid_nhomdoituong(?::varchar)", "Máy bay") > 0
    assert one(db, "select func_layid_nhomdoituong(?::varchar)", "Máy") == -1
    add = "select func_them_taikhoan(?::varchar, ?::varchar, ?::int)"
    assert one(db, add, "Đức.01", "x", 2) and not one(db, add, "ĐỨC.01", "x", 1)
    assert one(db, add, "Đức001", "x", 2)  # the point is a point
    assert one(db, "select func_kiemtra_dangnhap(?::varchar, ?::varchar)", "Đức.01", "x") == 2
    path = "Ảnh/Tàu (1)/a+b.jpg"
    exec_query(db, "select func_them_hinhanh(?::text, ?::text)", path, "")
    first = one(db, "select func_layid_hinhanh(?::text)", path)
    exec_query(db, "select func_them_hinhanh(?::text, ?::text)", path.upper(), "")
    assert first > 0 and one(db, "select func_layid_hinhanh(?::text)", path.upper()) == first


def test_search_text(store):
    from vgeoint.common.storage import run
    from vgeoint.engine.file_store import translate

    db = store.database()
    for i, name in enumerate(("Tiêm kích ĐA NĂNG", "O'Neil 50%", "a.b")):
        run(db, "insert into tbl_doituong(ten, ido_phanloai) values(?, ?)", name, f"TYP9{i:04}")

    def found(text):
        sql = f"select ten from tbl_doituong where substring(ido_phanloai, 4)::int >= 90000 and ten ilike '%{text}%'"
        return [r[0] for r in rows(db, translate(sql))]

    assert found("đa năng") == ["Tiêm kích ĐA NĂNG"]
    assert found("o''neil") == ["O'Neil 50%"]
    assert found("a.b") == ["a.b"] and found(".") == ["a.b"]
    assert len(found("")) == 3


def test_copy_from_the_server(store, tmp_path):
    from vgeoint.common.storage import CopyError, run
    from vgeoint.engine import file_store

    server = store.STORAGE.open_file(str(tmp_path / "server.sqlite"), "server cũ")  # the same tables
    try:
        run(server, "insert into tbl_doituong(id, ten, ido_phanloai) values(500, 'Su-30', 'TYP00006')")
        run(server, "insert into tbl_maybay(ido, vmax) values('MBA00500', 2120)")
        run(server, "delete from tbl_taikhoan where tendangnhap = 'user'")
        db = store.database()
        run(db, "insert into tbl_nhomdoituong(ten) values('Của tệp')")
        text = file_store.copy_from(server, db)
        assert "438 ảnh" in text and "1 tài khoản" in text
        for table in file_store.TABLES:
            assert rows(db, f"select * from {table}") == rows(server, f"select * from {table}"), table
        assert rows(db, "select vmax, saicanh is null from tbl_maybay where ido = 'MBA00500'") == [(2120, 1)]
        # The next object does not take the number of another
        run(db, "insert into tbl_doituong(ten, ido_phanloai) values('mới', 'TYP00006')")
        assert rows(db, "select id from tbl_doituong where ten = 'mới'")[0][0] > 500

        run(server, "drop table tbl_xetang")
        before = rows(db, "select * from tbl_doituong")
        with pytest.raises(CopyError):
            file_store.copy_from(server, db)
        assert rows(db, "select * from tbl_doituong") == before
    finally:
        server.close()


@pytest.fixture
def main(store, qtbot, no_modal):
    from vgeoint.engine.main_window import MainWindow

    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    yield window
    window.login_dlg.close()


def _account(db, name, permission):
    from vgeoint.engine.defines import md5_hex

    assert one(db, "select func_them_taikhoan(?::varchar, ?::varchar, ?::int)", name, md5_hex("matkhau"), permission)


def test_another_file_needs_another_login(main, store, tmp_path, monkeypatch):
    from vgeoint.common import storage_dialog
    from vgeoint.common.storage import run

    _account(store.database(), "cũ", 2)
    main.login("cũ", "matkhau")
    assert main.permission == 2 and not main.login_dlg.isVisible() and main.databaseBtn.isHidden()
    other = str(tmp_path / "khác" / "hai.sqlite")

    def choose(dialog):
        dialog.path_edit.setText(other)
        dialog._use()

    monkeypatch.setattr(storage_dialog.StorageDialog, "exec", choose)
    main.storageBtn.click()
    assert main.permission == 0 and main.login_dlg.isVisible() and not main.databaseBtn.isHidden()
    assert "hai.sqlite" in main.storageBtn.toolTip()
    main.login("cũ", "matkhau")
    assert main.login_dlg.isVisible()  # not known there
    run(store.database(), "insert into tbl_nhomdoituong(ten) values('Nhóm riêng')")
    main.reload()
    assert main.databaseWidget.gLwg.count() == 10
    _account(store.database(), "mới", 1)
    main.login("mới", "matkhau")
    assert main.permission == 1 and main.isVisible()
    main.login_dlg.close()
    assert main.isVisible()


def test_file_that_cannot_be_opened_can_be_changed(store, qtbot, no_modal, tmp_path, monkeypatch):
    from vgeoint.common.database import DbConfig
    from vgeoint.common.storage_dialog import StorageDialog
    from vgeoint.engine.main_window import MainWindow

    bad = tmp_path / "hỏng.sqlite"
    bad.write_text("không phải", encoding="utf-8")
    store.use(DbConfig(name="vGeoEngine", kind=FILE, path=str(bad)))

    def choose(dialog):
        dialog.path_edit.setText(str(tmp_path / "tốt.sqlite"))
        dialog._use()

    monkeypatch.setattr(StorageDialog, "exec", choose)
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: store.database().isOpen(), timeout=3000)
    assert window.isVisible() and window.login_dlg.isVisible()
    assert window.databaseWidget.gLwg.count() == 9 and bad.read_text(encoding="utf-8") == "không phải"
    window.login_dlg.close()
    assert not window.isVisible()  # as before: no login, no program

    store.use(DbConfig(name="vGeoEngine", kind=FILE, path=str(bad)))
    monkeypatch.setattr(StorageDialog, "exec", lambda dialog: None)
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=3000)
