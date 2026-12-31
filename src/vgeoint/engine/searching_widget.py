"""The search box and the filters above the list of objects (SearchingWidget.cpp in the C++ app)."""

import logging

from qgis.PyQt.QtCore import QEvent, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtSql import QSqlQuery
from qgis.PyQt.QtWidgets import QLineEdit, QWidget

from vgeoint.common.ui import icon, load_ui_class
from vgeoint.engine import context
from vgeoint.engine.defines import ido2id, make_ido
from vgeoint.engine.entities import BClass, BType, exec_query

log = logging.getLogger(__name__)
Ui_SearchingWidget = load_ui_class("engine", "SearchingWidget")

# {group}: the number of the group. Objects whose attributes have not been filled in are found too.
_WITH_TYPE_SQL = (
    " select tbl_doituong.id, tbl_doituong.ten, tbl_kieudoituong.ten, tbl_loaidoituong.ten"
    " from tbl_doituong"
    " join tbl_kieudoituong on tbl_kieudoituong.id = cast(substr(tbl_doituong.ido_phanloai, 4) as integer)"
    " join tbl_loaidoituong on tbl_loaidoituong.id = tbl_kieudoituong.id_loai"
    " left join {table} on cast(substr({table}.ido, 4) as integer) = tbl_doituong.id"
    " where ({table}.ido is not null or"
    " (substr(tbl_doituong.ido_phanloai, 1, 3) = 'TYP' and tbl_loaidoituong.id_nhom = {group}))"
)
_IN_GROUP_SQL = (
    " select tbl_doituong.id, tbl_doituong.ten, {table}.nuoc_sohuu"
    " from tbl_doituong"
    " left join {table} on cast(substr({table}.ido, 4) as integer) = tbl_doituong.id"
    " where ({table}.ido is not null or tbl_doituong.ido_phanloai = printf('GRP%05d', {group}))"
)


ALL = "Tất cả"


class SearchingWidget(QWidget, Ui_SearchingWidget):
    view_ido = pyqtSignal(str)
    searching_complete = pyqtSignal(object)  # QSqlQuery positioned before the first row
    text_changed = pyqtSignal(str)  # what is typed in the box: narrows the list down, without a new query
    go_to_list = pyqtSignal()  # Enter or the down key in the box

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)
        self.m_ido_group = ""
        # page, SQL, table, has classes and types
        self._groups = {
            "Máy bay": (self.aircraftSearchingPage, _WITH_TYPE_SQL, "tbl_maybay", True),
            "Xe tăng": (self.tankSearchingPage, _IN_GROUP_SQL, "tbl_xetang", False),
            "Trận địa tên lửa": (self.rocketSearchingPage, _IN_GROUP_SQL, "tbl_trandiatenlua", False),
            "Tàu thuyền": (self.shipSearchingPage, _WITH_TYPE_SQL, "tbl_tauthuyen", True),
        }
        self._group = "Máy bay"
        self.searchLed.addAction(icon(":/myicon/Search.svg"), QLineEdit.ActionPosition.LeadingPosition)
        self.filterBtn.setIcon(icon(":/myicon/Filter.svg"))
        for w in (self.filterScroll.viewport(), self.filterContents):
            w.setAutoFillBackground(False)
        self.filterPanel.hide()
        self._timer = QTimer(self)  # while a number is being typed
        self._timer.setSingleShot(True)
        self._timer.setInterval(300)
        self._timer.timeout.connect(self.search)
        self.create_connections()

    def page(self):
        return self._groups[self._group][0]

    def set_group_name(self, name: str):
        """The page of this group. Its filters are empty, unless it is the page that is open already."""
        same = name == self._group and bool(self.m_ido_group)
        self._group = name
        self.titleLbl.setText(name)
        with_classes = self._groups[name][3]
        self.classPanel.setVisible(with_classes)
        for page, *_ in self._groups.values():
            page.setVisible(page is self.page())
        self.searchLed.setPlaceholderText("Gõ tên, kiểu hoặc loại để tìm..." if with_classes else
                                          "Gõ tên hoặc nước sở hữu để tìm...")
        if not same:
            self.searchLed.clear()
            self.page().clear()

        query = exec_query(context.database(), "func_layid_nhomdoituong", name)
        if query is not None and query.next():
            id_group = int(query.value(0))
            self.m_ido_group = make_ido("GRP", id_group)
            if with_classes:
                self._fill(self.classCbx, BClass.get_all(context.database(), id_group), keep=same)
                self._fill_types(keep=same)
        self._timer.stop()
        self.filterContents.layout().activate()
        self.filterScroll.setMaximumHeight(self.filterContents.sizeHint().height())  # no taller than its fields

    @staticmethod
    def _fill(combo, items, keep: bool):
        selected = combo.currentData() if keep else None
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(ALL, "")
        for item in items:
            combo.addItem(QIcon(":/myicon/Attachment.svg"), item.name(), item.ido())
        combo.setCurrentIndex(max(0, combo.findData(selected)) if selected else 0)
        combo.blockSignals(False)

    def _fill_types(self, keep: bool = False):
        ido = self.classCbx.currentData() or ""
        self._fill(self.typeCbx, BType.get_all(context.database(), ido2id(ido)) if ido else [], keep)
        self.typeCbx.setEnabled(bool(ido))
        self._update_buttons()

    def _update_buttons(self):
        self.viewClassBtn.setEnabled(bool(self.classCbx.currentData()))
        self.viewTypeBtn.setEnabled(bool(self.typeCbx.currentData()))

    def _class_changed(self, *_):
        self._fill_types()
        self.search()

    def _type_changed(self, *_):
        self._update_buttons()
        self.search()

    def filter_count(self) -> int:
        count = self.page().count()
        if self._groups[self._group][3]:
            count += bool(self.classCbx.currentData()) + bool(self.typeCbx.currentData())
        return count

    def clear_filters(self, *_):
        if self.classCbx.count():
            self.classCbx.blockSignals(True)
            self.classCbx.setCurrentIndex(0)
            self.classCbx.blockSignals(False)
            self._fill_types()
        self.page().clear()
        self.search()

    def search(self, *_):
        """The objects that the filters let through: all of them when none is set."""
        self._timer.stop()
        count = self.filter_count()
        self.filterBtn.setText(f"Bộ lọc ({count})" if count else "Bộ lọc")
        self.clearBtn.setEnabled(count > 0)
        page, sql, table, with_classes = self._groups[self._group]
        bad, where_str = page.get_where_str()
        self.noticeLbl.setText(f"Cần nhập số: {', '.join(bad)}" if bad else "")
        if bad:
            return  # the list stays until it is a number
        cmd = sql.format(table=table, group=ido2id(self.m_ido_group))
        if where_str:
            cmd += " and " + where_str
        if with_classes:
            for combo, column in ((self.classCbx, "tbl_loaidoituong.id"), (self.typeCbx, "tbl_kieudoituong.id")):
                if combo.currentData():
                    cmd += f" and {column} = {ido2id(combo.currentData())}"
        query = QSqlQuery(context.database())
        if query.exec(cmd):
            self.searching_complete.emit(query)
        else:
            log.error("%s: %s", query.lastError().text(), cmd)

    def _view(self, ido: str):
        if ido:
            self.view_ido.emit(ido)

    def eventFilter(self, obj, event):
        if (obj is self.searchLed and event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            self.go_to_list.emit()
            return True
        return super().eventFilter(obj, event)

    def create_connections(self):
        self.searchLed.installEventFilter(self)
        self.searchLed.textChanged.connect(self.text_changed)
        self.filterBtn.toggled.connect(self.filterPanel.setVisible)
        self.clearBtn.clicked.connect(self.clear_filters)
        self.classCbx.currentIndexChanged.connect(self._class_changed)
        self.typeCbx.currentIndexChanged.connect(self._type_changed)
        for page, *_ in self._groups.values():
            page.changed.connect(self._timer.start)
        self.viewGroupBtn.clicked.connect(lambda *_: self._view(self.m_ido_group))
        self.viewClassBtn.clicked.connect(lambda *_: self._view(self.classCbx.currentData() or ""))
        self.viewTypeBtn.clicked.connect(lambda *_: self._view(self.typeCbx.currentData() or ""))
