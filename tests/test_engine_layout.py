"""The layout of the vGeoEngine window: what is side by side is level, and nothing is squeezed in a small window."""

import pytest
from qgis.PyQt.QtCore import QPoint


@pytest.fixture
def shown(engine, qtbot, no_modal):
    from vgeoint.engine.main_window import MainWindow

    w = MainWindow()
    qtbot.addWidget(w)
    w.resize(1000, 700)
    w.show()
    qtbot.waitExposed(w)
    return w


def _top(window, widget) -> int:
    return widget.mapTo(window, QPoint(0, 0)).y()


def test_button_of_the_open_page_is_marked(shown):
    buttons = (shown.aircraftBtn, shown.tankBtn, shown.rocketBtn, shown.shipBtn, shown.databaseBtn)
    assert shown.aircraftBtn.isChecked()
    for button in buttons:
        button.click()
        assert [b for b in buttons if b.isChecked()] == [button]
    assert all(b.text() for b in (*buttons, shown.settingBtn, shown.infoBtn))


def test_search_fields_are_not_squeezed_and_line_up(shown, qtbot):
    search = shown.searchingWidget
    for button in (shown.aircraftBtn, shown.tankBtn, shown.rocketBtn, shown.shipBtn):
        button.click()
        page = search.stackedWidget.currentWidget()
        qtbot.waitUntil(lambda p=page: p.tenLed.isVisible() and p.tenLed.height() >= p.tenLed.minimumSizeHint().height())
        if button in (shown.aircraftBtn, shown.shipBtn):
            left = [w.mapTo(shown, QPoint(0, 0)).x() for w in (search.classCbx, page.tenLed)]
            assert abs(left[0] - left[1]) <= 2


def test_both_sides_of_the_database_page_are_level(shown, qtbot):
    shown.databaseBtn.click()
    page = shown.databaseWidget
    qtbot.waitUntil(page.gViewBtn.isVisible)
    assert abs(_top(shown, page.tabWidget) - _top(shown, page.mediaInput.tabWidget)) <= 1
    assert abs(_top(shown, page.gViewBtn) - _top(shown, page.mediaInput.gotoBtn)) <= 2


def test_ship_results_show_their_class(shown, engine):
    from vgeoint.engine.entities import BClass, BObjectAbstract, BType, Ship, exec_query

    q = exec_query(engine, "func_layid_nhomdoituong", "Tàu thuyền")
    assert q.next()
    group = int(q.value(0))
    BClass.add(engine, "Lớp thử", group)
    cls = next(c for c in BClass.get_all(engine, group) if c.name() == "Lớp thử")
    BType.add(engine, "Kiểu thử", int(cls.ido()[3:]))
    typ = next(t for t in BType.get_all(engine, int(cls.ido()[3:])) if t.name() == "Kiểu thử")
    BObjectAbstract.add(engine, "Tàu thử 01", typ.ido())
    q = exec_query(engine, "func_layid_doituong", "Tàu thử 01", typ.ido())
    assert q.next()
    ship = Ship()
    ship.update_from_ido(engine, f"TAU{int(q.value(0)):05d}")
    ship.chieu_dai = 120.0
    ship.auto_insert(engine)

    shown.shipBtn.click()
    shown.searchingWidget.shipSearchingPage.tenLed.setText("Tàu thử")
    shown.searchingWidget.search()
    table = shown.objectTable.table
    assert [table.item(0, c).text() for c in range(3)] == ["Tàu thử 01", "Kiểu thử", "Lớp thử"]

    detail = shown.mediaDetail
    table.setCurrentCell(0, 0)
    shown.objectTable.viewBtn.click()
    assert detail.titleLbl.text() == "Tàu thử 01" and detail.tauWidget.tenLed.text() == "Tàu thử 01"
    shown.shipBtn.click()  # the same page: the object stays
    assert detail.titleLbl.text() == "Tàu thử 01"
    shown.databaseBtn.click()
    shown.shipBtn.click()
    assert detail.titleLbl.text() == "Tàu thử 01"
    shown.aircraftBtn.click()
    shown.shipBtn.click()  # other objects were looked for since
    assert detail.titleLbl.text() == "Chi tiết đối tượng" and detail.tauWidget.tenLed.text() == ""


def test_attributes_are_those_of_the_page(shown):
    detail = shown.mediaDetail
    assert detail.stackedWidget.currentWidget() is detail.mbaPage
    shown.searchingWidget.viewGroupBtn.click()  # a group has no attributes
    assert detail.tabWidget.indexOf(detail.attribTab) < 0
    for button, page in ((shown.tankBtn, detail.xetPage), (shown.rocketBtn, detail.ttlPage),
                         (shown.shipBtn, detail.tauPage), (shown.aircraftBtn, detail.mbaPage)):
        button.click()
        assert detail.stackedWidget.currentWidget() is page
        assert detail.tabWidget.currentWidget() is detail.attribTab


def test_every_function_called_is_in_the_file_store():
    """A ship could not be saved: its call still had the PostgreSQL statement."""
    import re

    from vgeoint.common.paths import RESOURCES_DIR
    from vgeoint.engine import entities, file_store

    folder = RESOURCES_DIR.parent / "src/vgeoint/engine"
    assert (folder / "entities.py").samefile(entities.__file__)
    for path in folder.glob("*.py"):
        for name in re.findall(r'(?:exec_query|_scalar)\(\s*[\w.()]+,\s*"([^"]*)"', path.read_text(encoding="utf-8")):
            assert name in file_store.FUNCTIONS, f"{path.name}: {name}"
