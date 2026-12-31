"""The filters of each kind of object (AircraftSearchingWidget.cpp, ShipSearchingWidget.cpp, ... in the C++ app).

A field left empty does not count: there is nothing to tick. The form is made from FIELDS.
"""

import re

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import QDoubleSpinBox, QGridLayout, QLabel, QLineEdit, QSpinBox, QWidget

from vgeoint.engine.file_store import like

_INT = re.compile(r"\s*[+-]?\d+\s*")
# With a comma or a point. Not with three digits after it: "2.000" may be meant as two thousand
_DECIMAL = re.compile(r"\s*[+-]?\d+[.,]\d{1,2}\s*")

# TEXT: the text is somewhere in the column; NUM: a number, more or less the tolerance; COUNT: the same, of things
TEXT, NUM, COUNT = "text", "num", "count"

_BAD_STYLE = "border: 1px solid #c42b1c;"


def _to_int(text: str) -> int | None:
    """QString::toInt(&ok): None when not ok."""
    return int(text) if _INT.fullmatch(text) else None


def _to_number(text: str) -> int | float | None:
    if _DECIMAL.fullmatch(text):
        return float(text.replace(",", "."))
    return _to_int(text)


class _ObjectSearchingWidget(QWidget):
    changed = pyqtSignal()
    # (prefix, label, kind, column); widgets are <prefix>Led and, of a number, <prefix>Spb: its tolerance
    FIELDS: tuple = ()

    def __init__(self, parent=None):
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setColumnMinimumWidth(0, 124)
        grid.setColumnStretch(1, 1)
        for row, (prefix, label, kind, _column) in enumerate(self.FIELDS):
            edit = QLineEdit(self)
            edit.setClearButtonEnabled(True)
            edit.setAccessibleName(label)
            edit.textChanged.connect(self.changed)
            setattr(self, f"{prefix}Led", edit)
            grid.addWidget(QLabel(f"{label}:", self), row, 0)
            if kind == TEXT:
                grid.addWidget(edit, row, 1, 1, 3)
                continue
            tolerance = QSpinBox(self) if kind == COUNT else QDoubleSpinBox(self)
            if kind == NUM:
                tolerance.setDecimals(1)
            tolerance.setMaximum(100000)
            tolerance.setFixedWidth(96)
            tolerance.setToolTip("Dung sai: chấp nhận lệch bao nhiêu so với số đã nhập")
            tolerance.setAccessibleName(f"Dung sai {label.lower()}")
            tolerance.valueChanged.connect(self.changed)
            setattr(self, f"{prefix}Spb", tolerance)
            sign = QLabel("±", self)
            sign.setAlignment(Qt.AlignmentFlag.AlignCenter)
            sign.setToolTip(tolerance.toolTip())
            grid.addWidget(edit, row, 1)
            grid.addWidget(sign, row, 2)
            grid.addWidget(tolerance, row, 3)

    def clear(self):
        """Emits changed at most once."""
        before = [w.text() for w in self._inputs()]
        self.blockSignals(True)
        for w in self._inputs():
            if isinstance(w, QLineEdit):
                w.clear()
            else:
                w.setValue(0)
        self.blockSignals(False)
        if before != [w.text() for w in self._inputs()]:
            self.changed.emit()

    def _inputs(self):
        for prefix, _label, kind, _column in self.FIELDS:
            yield getattr(self, f"{prefix}Led")
            if kind != TEXT:
                yield getattr(self, f"{prefix}Spb")

    def count(self) -> int:
        """How many fields are filled in."""
        return sum(bool(getattr(self, f"{field[0]}Led").text().strip()) for field in self.FIELDS)

    def get_where_str(self) -> tuple[list[str], str]:
        """(labels of the fields that are not a number and should be, the condition of the others)."""
        bad, conditions = [], []
        for prefix, label, kind, column in self.FIELDS:
            edit = getattr(self, f"{prefix}Led")
            text = edit.text().strip()
            value = None
            if text and kind == TEXT:
                conditions.append(f"({like(column, text)})")
            elif text:
                value = (_to_int if kind == COUNT else _to_number)(text)
                if value is None:
                    bad.append(label)
                else:
                    tol = getattr(self, f"{prefix}Spb").value()
                    conditions.append(f"({value - tol:.15g} <= {column} and {column} <= {value + tol:.15g})")
            edit.setStyleSheet(_BAD_STYLE if label in bad else "")
        return bad, " and ".join(conditions)


class AircraftSearchingWidget(_ObjectSearchingWidget):
    FIELDS = (
        ("chieuDai", "Chiều dài", NUM, "tbl_maybay.chieudaithan"),
        ("saiCanh", "Sải cánh", NUM, "tbl_maybay.saicanh"),
        ("chieuCao", "Chiều cao", NUM, "tbl_maybay.chieucao"),
        ("dongCo", "Động cơ", TEXT, "tbl_maybay.dongco"),
        ("vmax", "Vận tốc tối đa", NUM, "tbl_maybay.vmax"),
        ("hmax", "Độ cao tối đa", NUM, "tbl_maybay.hmax"),
        ("tamBayMax", "Tầm bay tối đa", NUM, "tbl_maybay.tambay_max"),
        ("banKinhHd", "Bán kính hoạt động", NUM, "tbl_maybay.bankinh_hoatdong"),
        ("nuocSanXuat", "Nước sản xuất", TEXT, "tbl_maybay.nuoc_sanxuat"),
    )


class ShipSearchingWidget(_ObjectSearchingWidget):
    FIELDS = (
        ("chieuDai", "Chiều dài", NUM, "tbl_tauthuyen.chieudai"),
        ("chieuRong", "Chiều rộng", NUM, "tbl_tauthuyen.chieurong"),
        ("momNuoc", "Mớm nước", NUM, "tbl_tauthuyen.momnuoc"),
        ("taiTrong", "Tải trọng", NUM, "tbl_tauthuyen.taitrong"),
        ("dongCo", "Động cơ", TEXT, "tbl_tauthuyen.dongco"),
        ("chanVit", "Chân vịt", COUNT, "tbl_tauthuyen.chanvit"),
        ("congSuat", "Công suất", COUNT, "tbl_tauthuyen.congsuat"),
        ("tocDo", "Tốc độ", NUM, "tbl_tauthuyen.tocdo"),
        ("tamHoatDong", "Tầm hoạt động", NUM, "tbl_tauthuyen.tamhoatdong"),
        ("thuyThuDoan", "Thủy thủ đoàn", COUNT, "tbl_tauthuyen.thuythudoan"),
        ("nuocSoHuu", "Nước sở hữu", TEXT, "tbl_tauthuyen.nuocsohuu"),
    )


class TankSearchingWidget(_ObjectSearchingWidget):
    FIELDS = (
        ("chieuDai", "Chiều dài", NUM, "tbl_xetang.chieudai"),
        ("chieuRong", "Chiều rộng", NUM, "tbl_xetang.chieurong"),
        ("taiTrong", "Tải trọng", NUM, "tbl_xetang.taitrong"),
        ("nuocSoHuu", "Nước sở hữu", TEXT, "tbl_xetang.nuoc_sohuu"),
    )


class RocketSearchingWidget(_ObjectSearchingWidget):
    FIELDS = (
        ("soBe", "Số bệ", COUNT, "tbl_trandiatenlua.so_be"),
        ("soXeRada", "Số xe rađa", COUNT, "tbl_trandiatenlua.so_xerada"),
        ("soXeChiHuy", "Số xe chỉ huy", COUNT, "tbl_trandiatenlua.so_xechihuy"),
        ("duongKinh", "Đường kính", NUM, "tbl_trandiatenlua.duongkinh"),
        ("nuocSoHuu", "Nước sở hữu", TEXT, "tbl_trandiatenlua.nuoc_sohuu"),
    )
