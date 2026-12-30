"""vGeoEngine: the copies of its data, and the data of another machine brought in."""

import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from vgeoint.common.paths import RESOURCES_DIR
from vgeoint.engine import backup, merge

GIVEN = RESOURCES_DIR / "database" / "doi_tuong.sqlite"


def sql(path, statement, *values):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("pragma foreign_keys = on")
        cursor = db.execute(statement, values)
        return cursor.fetchall() if cursor.description else cursor.lastrowid


def add_ship(path, name, length=0.0, country="", note="", picture=""):
    """Under the first type of the ships of the given file; returns its ido."""
    type_id = sql(path, "select k.id from tbl_kieudoituong k join tbl_loaidoituong l on l.id = k.id_loai "
                        "join tbl_nhomdoituong n on n.id = l.id_nhom where n.ten = 'Tàu thuyền' order by k.id")[0][0]
    ido = f"TAU{sql(path, 'insert into tbl_doituong(ten, ido_phanloai) values(?, ?)', name, f'TYP{type_id:05d}'):05d}"
    sql(path, "insert into tbl_tauthuyen values(?, ?, 0, 0, 0, '', 0, 0, 0, 0, 0, ?)", ido, length, country)
    if note:
        sql(path, "insert into tbl_ghichu values(?, ?)", ido, note)
    if picture:
        id_ = sql(path, "insert into tbl_hinhanh(duong_dan, hinhanh_thunho) values(?, 'abc')", picture)
        sql(path, "insert into tbl_chitiet_hinhanh values(?, ?)", ido, id_)
    return ido


@pytest.fixture
def two(tmp_path):
    mine, theirs = tmp_path / "doi_tuong.sqlite", tmp_path / "kia" / "doi_tuong.sqlite"
    theirs.parent.mkdir()
    for path in (mine, theirs):
        shutil.copyfile(GIVEN, path)
    return mine, theirs


def look(mine, theirs):
    their = merge.read(theirs)
    return their, *merge.compare(merge.read(mine), their)


def contents(path):
    """All that a file says, without its numbers."""
    return {k: (e.names, e.note, {m: sorted(v) for m, v in e.media.items()}, e.attributes) for k, e in merge.read(path).items()}


# ------------------------------------------------------------------------------------------------ merge
def test_the_same_file_has_nothing_new(two):
    their, items, conflicts = look(*two)
    assert items == [] and conflicts == []
    assert len([e for e in their.values() if e.kind == merge.OBJECT]) == 17


def test_new_objects_come_with_everything_though_the_numbers_clash(two):
    mine, theirs = two
    my_ido = add_ship(mine, "Tàu của tôi", 10.0, note="của tôi")
    their_ido = add_ship(theirs, "Tàu bên kia", 20.0, "VN", "của họ", "anh/tau.jpg")
    assert my_ido == their_ido  # the same number on both machines
    before = contents(mine)
    their, items, conflicts = look(mine, theirs)
    assert [(i.new, i.entity.names[-1]) for i in items] == [(True, "Tàu bên kia")] and conflicts == []
    assert items[0].text() == "1 ảnh, ghi chú, thuộc tính (chiều dài, nước sở hữu)"
    done = merge.apply(mine, their, items, [])
    assert (done["new"], done["hinhanh"], done["note"], done["attributes"]) == (1, 1, 1, 1)
    after = contents(mine)
    assert {k: v for k, v in after.items() if k in before} == before  # nothing of mine has changed
    key = items[0].entity.key
    assert after[key] == contents(theirs)[key]
    assert look(mine, theirs)[1:] == ([], [])  # again: nothing more


def test_new_group_class_and_type(two):
    mine, theirs = two
    group = sql(theirs, "insert into tbl_nhomdoituong(ten) values('Ra đa')")
    cls = sql(theirs, "insert into tbl_loaidoituong(ten, id_nhom) values('Cảnh giới', ?)", group)
    typ = sql(theirs, "insert into tbl_kieudoituong(ten, id_loai) values('P-18', ?)", cls)
    sql(theirs, "insert into tbl_doituong(ten, ido_phanloai) values('Trạm 1', ?)", f"TYP{typ:05d}")
    for i in range(3):  # other numbers here
        sql(mine, "insert into tbl_nhomdoituong(ten) values(?)", f"Nhóm {i}")
    their, items, _ = look(mine, theirs)
    assert [i.entity.names[-1] for i in items] == ["Ra đa", "Cảnh giới", "P-18", "Trạm 1"]
    merge.apply(mine, their, items[-1:], [])  # only the object is ticked: what it hangs from comes too
    assert merge.read(mine)[items[-1].entity.key].names == ("Ra đa", "Cảnh giới", "P-18", "Trạm 1")
    assert look(mine, theirs)[1:] == ([], [])


def test_unticked_stays_out_and_blanks_are_filled(two):
    mine, theirs = two
    ido = add_ship(mine, "Tàu A", 100.0)
    add_ship(theirs, "TÀU  a", 0.0, "Nga", "ghi chú mới", "anh/a.jpg")
    add_ship(theirs, "Tàu B")
    their, items, conflicts = look(mine, theirs)
    assert conflicts == [] and [i.new for i in items] == [False, True]
    merge.apply(mine, their, items[:1], [])
    assert sql(mine, "select ten from tbl_doituong where ten like 'T%u _' or ten like 'T%u  _'") == [("Tàu A",)]
    assert sql(mine, "select chieudai, nuocsohuu from tbl_tauthuyen where ido = ?", ido) == [(100.0, "Nga")]
    assert sql(mine, "select ghi_chu from tbl_ghichu where ido = ?", ido) == [("ghi chú mới",)]


@pytest.mark.parametrize("choice, length, note", [
    (merge.MINE, 100.0, "cũ"), (merge.THEIRS, 120.0, "khác"), (merge.BOTH, 120.0, "cũ\n\nkhác")])
def test_differences_are_answered(two, choice, length, note):
    mine, theirs = two
    ido = add_ship(mine, "Tàu A", 100.0, "Nga", "cũ")
    add_ship(theirs, "Tàu A", 120.0, "NGA", "khác")
    their, items, conflicts = look(mine, theirs)
    assert items == [] and [(c.label, c.mine, c.theirs) for c in conflicts] == [
        ("Ghi chú", "cũ", "khác"), ("Chiều dài", 100.0, 120.0)]
    merge.apply(mine, their, [], [(c, choice) for c in conflicts])
    assert sql(mine, "select chieudai, nuocsohuu from tbl_tauthuyen where ido = ?", ido) == [(length, "Nga")]
    assert sql(mine, "select ghi_chu from tbl_ghichu where ido = ?", ido) == [(note,)]
    assert len(look(mine, theirs)[2]) == (2 if choice == merge.MINE else 0)


def test_a_failure_changes_nothing(two, monkeypatch):
    mine, theirs = two
    add_ship(theirs, "Tàu A")
    add_ship(theirs, "Tàu B", picture="anh/b.jpg")
    their, items, _ = look(mine, theirs)
    items[1].entity.media["hinhanh"]["anh/b.jpg"] = (object(), "")  # cannot be written
    before = contents(mine)
    with pytest.raises(sqlite3.Error):
        merge.apply(mine, their, items, [])
    assert contents(mine) == before


def test_shared_picture_and_names_that_differ_in_case(two):
    mine, theirs = two
    add_ship(mine, "Tàu A", picture="Anh/Chung.jpg")
    ido = add_ship(theirs, "Tàu B")
    id_ = sql(theirs, "insert into tbl_hinhanh(duong_dan, hinhanh_thunho) values('anh/chung.JPG', '')")
    sql(theirs, "insert into tbl_chitiet_hinhanh values(?, ?)", ido, id_)
    add_ship(theirs, "tàu b")
    their, items, _ = look(mine, theirs)
    count = sql(mine, "select count(*) from tbl_hinhanh")
    merge.apply(mine, their, items, [])
    assert sql(mine, "select count(*) from tbl_hinhanh") == count
    assert look(mine, theirs)[1:] == ([], [])


# ---------------------------------------------------------------------------------------------- backup
def test_one_copy_a_day_and_only_the_newest_stay(two):
    path, day = two[0], datetime(2026, 12, 1, 8)
    manual = backup.make(path, backup.MANUAL, day)
    for i in range(backup.KEEP[backup.DAILY] + 3):
        first = backup.daily(path, day + timedelta(days=i))
        assert backup.daily(path, day + timedelta(days=i, hours=5)) == first
    found = backup.backups(path)
    assert len([b for b in found if b.reason == backup.DAILY]) == backup.KEEP[backup.DAILY]
    assert found[0].text() == "02/01/2027" and manual in [b.path for b in found]
    (backup.folder(path) / "ghi chép.sqlite").write_bytes(b"x")  # not ours
    assert len(backup.backups(path)) == len(found)


def test_damaged_data_do_not_push_good_copies_out(two):
    path = two[0]
    for i in range(backup.KEEP[backup.DAILY]):
        backup.daily(path, datetime(2026, 1, 1) + timedelta(days=i))
    before = [b.path for b in backup.backups(path)]
    data = bytearray(path.read_bytes())
    data[4096 * 5:4096 * 60] = b"\xff" * (4096 * 55)
    path.write_bytes(data)
    with pytest.raises(sqlite3.Error):
        backup.daily(path, datetime(2026, 6, 1))
    assert [b.path for b in backup.backups(path)] == before
    assert not list(backup.folder(path).glob("*.part"))


def test_restore(two):
    path = two[0]
    before = contents(path)
    copy = backup.make(path)
    sql(path, "delete from tbl_nhomdoituong")
    backup.restore(path, copy)
    assert contents(path) == before
    kept = next(b for b in backup.backups(path) if b.reason == backup.RESTORING)
    assert sql(kept.path, "select count(*) from tbl_nhomdoituong") == [(0,)]


def test_restore_does_not_wait_for_ever(two, monkeypatch):
    path = two[0]
    copy = backup.make(path)
    connect = sqlite3.connect
    monkeypatch.setattr(backup, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.1}))
    with closing(connect(path)) as other:
        other.execute("select id from tbl_hinhanh").fetchone()
        cursor = other.execute("select id from tbl_hinhanh")
        cursor.fetchone()  # still reading
        with pytest.raises(sqlite3.OperationalError):
            backup.restore(path, copy)


# ---------------------------------------------------------------------------------------------- window
@pytest.fixture
def window(engine, qtbot, no_modal):
    from vgeoint.engine.main_window import MainWindow

    w = MainWindow()
    qtbot.addWidget(w)
    return w


def test_window_copies_each_day_and_before_removing(window):
    from vgeoint.engine import context

    path = context.path()
    assert [b.reason for b in backup.backups(path)] == [backup.DAILY]
    page = window.databaseWidget
    page.gLwg.setCurrentRow(0)
    page.remove_group()
    assert backup.REMOVING in [b.reason for b in backup.backups(path)]
    assert sql(path, "select count(*) from tbl_nhomdoituong") == [(8,)]


def test_what_was_removed_is_had_back(window, monkeypatch):
    from qgis.PyQt.QtWidgets import QDialog

    from vgeoint.engine import context
    from vgeoint.engine.backup_dialog import MergeDialog

    path = context.path()
    before = contents(path)
    page, dialog = window.databaseWidget, window.backup_dlg
    page.gLwg.setCurrentRow(0)
    page.remove_group()
    page.add_group("Nhóm mới")
    dialog.load()
    dialog.table.selectRow(next(i for i, b in enumerate(dialog.backups) if b.reason == backup.REMOVING))
    asked = []

    def answer(self):
        asked.append(self)
        assert self.chosen()[0] == []  # nothing comes back unless it is ticked
        self.tick(True)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(MergeDialog, "exec", answer)
    dialog.recoverBtn.click()
    after = contents(path)
    assert {k: v for k, v in after.items() if k in before} == before
    assert "Nhóm mới" in [page.gLwg.item(i).text() for i in range(page.gLwg.count())]
    assert "Máy bay" in [page.gLwg.item(i).text() for i in range(page.gLwg.count())]
    dialog.recoverBtn.click()
    assert len(asked) == 1  # nothing is missing any more


def test_merge_and_restore_from_the_dialog(window, monkeypatch, tmp_path):
    from qgis.PyQt.QtWidgets import QDialog, QFileDialog

    from vgeoint.engine import context
    from vgeoint.engine.backup_dialog import MergeDialog

    path, other = context.path(), tmp_path / "may_kia.sqlite"
    ido = add_ship(path, "Tàu A", 100.0, note="cũ")
    dialog = window.backup_dlg
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(other), ""))
    dialog.exportBtn.click()
    sql(other, "update tbl_ghichu set ghi_chu = 'khác' where ido = ?", ido)
    add_ship(other, "Tàu B", picture="không/có.jpg")

    def answer(self):
        assert [i.entity.names[-1] for i in self.chosen()[0]] == ["Tàu B"]
        assert "1 tệp" in self.filesLbl.text()
        self.answer(merge.BOTH)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(MergeDialog, "exec", answer)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(other), ""))
    dialog.mergeBtn.click()
    assert sql(path, "select ghi_chu from tbl_ghichu where ido = ?", ido) == [("cũ\n\nkhác",)]
    assert sql(path, "select count(*) from tbl_doituong where ten = 'Tàu B'") == [(1,)]

    dialog.table.selectRow(next(i for i, b in enumerate(dialog.backups) if b.reason == backup.MERGING))
    dialog.restoreBtn.click()
    assert sql(path, "select count(*) from tbl_doituong where ten = 'Tàu B'") == [(0,)]


def test_files_that_are_not_ours_are_refused(window, monkeypatch, tmp_path):
    from qgis.PyQt.QtWidgets import QFileDialog, QMessageBox

    from vgeoint.engine import context
    from vgeoint.engine.backup_dialog import MergeDialog

    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text, *a: said.append(text))
    monkeypatch.setattr(MergeDialog, "exec", lambda self: pytest.fail("must not get here"))
    text, empty = tmp_path / "a.sqlite", tmp_path / "b.sqlite"
    text.write_text("xin chào, không phải sqlite")
    empty.touch()
    for path in (text, empty, context.path(), RESOURCES_DIR / "database" / "kho_anh.sqlite"):
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, p=path, **k: (str(p), ""))
        window.backup_dlg.mergeBtn.click()
    assert len(said) == 4
