"""Chụp toàn bộ giao diện vGeoInt để so sánh trước/sau khi đổi chủ đề.

Mở cửa sổ chính (có nạp một ảnh mẫu), chụp từng thực đơn, rồi lần lượt kích hoạt mọi mục trong thực đơn
và chụp mọi cửa sổ/hộp thoại mới hiện ra. Hộp chọn tệp và hộp thông báo dạng tĩnh bị thay bằng hàm trả về
"hủy", nên không có thao tác nào ghi tệp. Kết quả: các ảnh PNG và inventory.json (kích thước, phông chữ,
nút bấm, số widget theo loại của từng cửa sổ).

Usage:
    PYTHONPATH=src pixi run python tools/ui_snapshot.py <thư mục kết quả> [ảnh mẫu.tif] [classic|modern|modern_dark]
"""

import json
import re
import sys
import time
import unicodedata
from collections import Counter
from pathlib import Path

OUT = Path(sys.argv[1])
SAMPLE = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] else None
THEME = sys.argv[3] if len(sys.argv) > 3 else "classic"
OUT.mkdir(parents=True, exist_ok=True)

from vgeoint.common import utils  # noqa: E402
from vgeoint.common.bootstrap import create_app  # noqa: E402

utils.SETTINGS_SCOPE = ("DMA_ui_snapshot", "vGeoInt_ui_snapshot")  # do not touch the user's settings
app = create_app("vGeoInt_ui_snapshot")

from vgeoint.common import theme  # noqa: E402

theme.apply(THEME, app)

from qgis.PyQt.QtCore import QPoint  # noqa: E402
from qgis.PyQt.QtWidgets import (  # noqa: E402
    QAbstractButton,
    QApplication,
    QDialog,
    QFileDialog,
    QInputDialog,
    QMenu,
    QMessageBox,
    QWidget,
)

SKIP = re.compile(r"Thoát|Lưu|Xóa|Đóng project|In bản đồ|vGeoCatalog|vGeoEngine|Trợ giúp > Trợ giúp", re.I)
inventory = {}
counter = [0]


def pump(n=8, dt=0.03):
    for _ in range(n):
        QApplication.processEvents()
        time.sleep(dt)


def slug(text):
    s = unicodedata.normalize("NFKD", text.replace("đ", "d").replace("Đ", "D"))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")[:60] or "x"


def describe(w: QWidget, origin: str) -> dict:
    kids = w.findChildren(QWidget)
    fonts = Counter(f"{k.font().family()} {k.font().pointSizeF():g}pt" for k in kids + [w])
    return {
        "origin": origin,
        "class": type(w).__name__,
        "title": w.windowTitle(),
        "size": [w.width(), w.height()],
        "widgets": dict(Counter(type(k).__name__ for k in kids).most_common(12)),
        "buttons": [b.text() for b in w.findChildren(QAbstractButton) if b.text() and b.isVisible()][:30],
        "fonts": dict(fonts.most_common(5)),
        "own_stylesheets": sum(1 for k in kids + [w] if k.styleSheet()),
    }


def save(w: QWidget, origin: str, kind: str):
    counter[0] += 1
    name = f"{counter[0]:03d}_{kind}_{slug(origin)}.png"
    w.grab().save(str(OUT / name))
    inventory[name] = describe(w, origin)
    print("saved", name, flush=True)


# ------------------------------------------------------- static dialogs: answer "cancel" without blocking
QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: ("", ""))
QFileDialog.getOpenFileNames = staticmethod(lambda *a, **k: ([], ""))
QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: ("", ""))
QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: "")
QInputDialog.getText = staticmethod(lambda *a, **k: ("", False))
QInputDialog.getItem = staticmethod(lambda *a, **k: ("", False))
for _n in ("information", "warning", "critical", "question"):
    setattr(QMessageBox, _n, staticmethod(lambda *a, **k: QMessageBox.StandardButton.Cancel))

_current_origin = ["?"]


def _exec(self, *a, **k):  # modal dialogs: show, grab, cancel
    self.show()
    pump()
    save(self, _current_origin[0], "modal")
    self.hide()
    return 0


QDialog.exec = _exec

# ------------------------------------------------------- main window
from vgeoint.app.main_window import MainWindow  # noqa: E402

w = MainWindow()
w.resize(1600, 980)
w.show()
pump(30)
save(w, "Cửa sổ chính (trống)", "main")
if SAMPLE:
    w.main_controller.add_raster(SAMPLE)
    pump(60, 0.05)
    save(w, "Cửa sổ chính (có ảnh)", "main")

menus = [a.menu() for a in w.menuBar().actions() if a.menu()]


def walk(menu: QMenu, path: str):
    for a in menu.actions():
        if a.isSeparator() or not a.text():
            continue
        p = f"{path} > {a.text().replace('&', '')}"
        if a.menu():
            yield from walk(a.menu(), p)
        else:
            yield p, a


for m in menus:
    m.popup(w.mapToGlobal(QPoint(10, 30)))
    pump()
    save(m, f"Thực đơn {m.title().replace('&', '')}", "menu")
    m.hide()

before = set()
for m in menus:
    for path, action in list(walk(m, m.title().replace("&", ""))):
        if SKIP.search(path) or action.isCheckable() or not action.isEnabled():
            continue
        _current_origin[0] = path
        before = {id(t) for t in QApplication.topLevelWidgets() if t.isVisible()}
        try:
            action.trigger()
        except Exception as e:  # noqa: BLE001
            inventory[f"error {path}"] = repr(e)
        pump(15)
        for t in QApplication.topLevelWidgets():
            if t.isVisible() and id(t) not in before and t is not w and not isinstance(t, QMenu):
                save(t, path, "dialog")
                t.hide()
        pump(3)

(OUT / "inventory.json").write_text(json.dumps(inventory, ensure_ascii=False, indent=1), encoding="utf-8")
print("done", counter[0], "images")
w.close()
