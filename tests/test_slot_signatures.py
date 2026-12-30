"""Mọi slot phải nhận được đủ số đối số mà tín hiệu gửi kèm.

Với hàm Python thường, PyQt tự bỏ bớt đối số thừa (vd. `clicked` gửi kèm `checked`). Bản cài biên dịch
mã bằng Cython thì không: hàm `def apply(self)` nối vào `clicked` sẽ báo
"apply() takes exactly 1 positional argument (2 given)". Slot không cần đối số thì thêm `*_`.

Bảng SIGNAL_ARGS lấy số đối số lớn nhất của các tín hiệu cùng tên (vd. `itemClicked` của QTreeWidget
gửi 2): thừa `*_` thì vô hại. Tín hiệu mới chưa có trong bảng thì thêm vào để test biết cách kiểm tra.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

SIGNAL_ARGS = {
    "newConnection": 0, "readyRead": 0, "disconnected": 0,
    "aboutToShow": 0, "clicked": 1, "triggered": 1, "toggled": 1, "textChanged": 1, "textEdited": 1,
    "currentIndexChanged": 1, "currentTextChanged": 1, "valueChanged": 1, "stateChanged": 1,
    "checkStateChanged": 1, "activated": 1, "highlighted": 1, "sliderMoved": 1,
    "currentRowChanged": 1, "currentChanged": 2, "itemClicked": 2, "itemDoubleClicked": 2,
    "itemChanged": 2, "itemActivated": 2, "itemPressed": 2, "itemEntered": 2,
    "currentItemChanged": 2, "doubleClicked": 1, "pressed": 1, "entered": 1,
    "finished": 2, "errorOccurred": 1, "customContextMenuRequested": 1, "linkActivated": 1,
    "linkHovered": 1, "dateChanged": 1, "timeChanged": 1, "dateTimeChanged": 1,
    "selectionChanged": 3, "layerChanged": 1, "crsChanged": 1, "sectionClicked": 1, "sectionResized": 3,
    "sectionDoubleClicked": 1, "buttonClicked": 1, "idClicked": 1, "buttonToggled": 2,
    "idToggled": 2, "scaleChanged": 1, "xyCoordinates": 1, "canvasClicked": 2, "mapToolSet": 2,
    "layersAdded": 1, "layersWillBeRemoved": 1, "layersRemoved": 1, "layerWasAdded": 1,
    "layerWillBeRemoved": 1, "rowsInserted": 3, "rowsRemoved": 3, "dataChanged": 3,
    "visibilityChanged": 1, "dockLocationChanged": 1, "topLevelChanged": 1, "destroyed": 1,
    "fileChanged": 1, "directoryChanged": 1, "focusChanged": 2, "stateChanged_": 1,
    "colorChanged": 1, "fontChanged": 1, "currentFontChanged": 1, "cellClicked": 2,
    "cellDoubleClicked": 2, "cellChanged": 2, "currentCellChanged": 4, "anchorClicked": 1,
    "urlChanged": 1, "titleChanged": 1, "loadFinished": 1, "loadProgress": 1, "error": 1,
    "windowTitleChanged": 1, "orientationChanged": 1, "rangeChanged": 2, "sliderReleased": 0,
    "fileSelected": 1, "filesSelected": 1, "currentLayerChanged": 1, "extentsChanged": 0,
    "renderComplete": 1, "progressChanged": 1, "statusChanged": 1, "taskCompleted": 0,
    "fileChanged_": 1, "nameChanged": 1, "messageReceived": 1,
    "timeout": 0, "rejected": 0, "accepted": 0, "readyReadStandardOutput": 0,
    "readyReadStandardError": 0, "itemSelectionChanged": 0, "extentChanged": 1, "lockChanged": 1,
    "renderingComplete": 0, "indexChanged": 1, "digitizingCompleted": 1, "messageEmitted": 2,
    "canvasLayersChanged": 0, "toggleDialogVisibility": 1, "destinationCrsChanged": 0,
    "writeProject": 1, "readProject": 1, "willBeDeleted": 0, "renderStarting": 0,
    "mapCanvasRefreshed": 0, "layersChanged": 0, "isDirtyChanged": 1, "geometryChanged": 2,
    "focusWindowChanged": 1, "featuresDeleted": 1, "featureAdded": 1, "editingStopped": 0,
    "editingStarted": 0, "customPropertyChanged": 1, "cursorPositionChanged": 2, "commitData": 1,
    "annotationAdded": 1, "annotationAboutToBeRemoved": 1, "addedChildren": 3, "cleared": 0,
    "modelReset": 0, "returnPressed": 0, "editingFinished": 0, "released": 0, "started": 0,
}


class Slot:
    def __init__(self, path, node, is_method):
        self.path, self.node, self.is_method = path, node, is_method

    def capacity(self):
        a = self.node.args
        if a.vararg:
            return 99
        n = len(a.posonlyargs) + len(a.args)
        return n - 1 if self.is_method else n


def load(src):
    trees = {}
    for f in sorted(Path(src).rglob("*.py")):
        trees[f] = ast.parse(f.read_text(encoding="utf-8"), str(f))
    return trees


def custom_signals(trees):
    out = {}
    for t in trees.values():
        for n in ast.walk(t):
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call):
                fn = n.value.func
                name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
                if name in ("pyqtSignal", "Signal") and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                    out[n.targets[0].id] = max(out.get(n.targets[0].id, 0), len(n.value.args))
    return out


def index(trees):
    """Function defs by name, with owning class; class bases and subclasses within the project."""
    defs, classes = {}, {}
    for f, t in trees.items():
        parents = {}
        for p in ast.walk(t):
            for c in ast.iter_child_nodes(p):
                parents[c] = p
        for n in ast.walk(t):
            if isinstance(n, ast.ClassDef):
                bases = [b.id if isinstance(b, ast.Name) else getattr(b, "attr", "") for b in n.bases]
                classes.setdefault(n.name, set()).update(bases)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                static = any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in n.decorator_list)
                owner = parents.get(n)
                is_method = isinstance(owner, ast.ClassDef) and not static
                slot = Slot(f, n, is_method)
                slot.cls = owner.name if isinstance(owner, ast.ClassDef) else None
                defs.setdefault(n.name, []).append(slot)
    return defs, classes


def related(cls, classes):
    """cls, its project ancestors and descendants."""
    out, todo = set(), [cls]
    while todo:
        c = todo.pop()
        if c in out:
            continue
        out.add(c)
        todo.extend(b for b in classes.get(c, ()) if b in classes)
    down = {cls}
    changed = True
    while changed:
        changed = False
        for c, bases in classes.items():
            if c not in down and bases & down:
                down.add(c)
                changed = True
    return out | down


def scan(src):
    trees = load(src)
    sigs = dict(SIGNAL_ARGS)
    sigs.update(custom_signals(trees))
    defs, classes = index(trees)
    bad_defs, bad_lambdas, manual = {}, {}, []

    def signal_count(sig):
        if isinstance(sig, ast.Subscript) and isinstance(sig.value, ast.Attribute):
            return len(sig.slice.elts) if isinstance(sig.slice, ast.Tuple) else 1
        name = sig.attr if isinstance(sig, ast.Attribute) else getattr(sig, "id", None)
        return sigs.get(name)

    def check(f, cls, target, count, where):
        if not count:
            return
        if isinstance(target, ast.Lambda):
            a = target.args
            cap = 99 if a.vararg else len(a.posonlyargs) + len(a.args)
            if cap < count:
                bad_lambdas[(f, target.lineno, target.col_offset)] = (target, count, where)
        elif isinstance(target, (ast.Attribute, ast.Name)):
            name = target.attr if isinstance(target, ast.Attribute) else target.id
            cands = defs.get(name, [])
            if isinstance(target, ast.Name):
                cands = [s for s in cands if s.path == f and not s.is_method]
            elif isinstance(target.value, ast.Name) and target.value.id == "self" and cls:
                rel = related(cls, classes)
                cands = [s for s in cands if s.is_method and s.cls in rel]
            else:
                cands = [s for s in cands if s.is_method]
            for s in cands:
                if s.capacity() < count:
                    key = (s.path, s.node.lineno)
                    entry = bad_defs.setdefault(key, [s, count, []])
                    entry[1] = max(entry[1], count)
                    entry[2].append(where)
        elif isinstance(target, ast.Call):
            fn = target.func
            if (fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")) == "partial":
                manual.append(where + " partial(...): kiểm tra tay")

    for f, t in trees.items():
        loop_counts, owner = {}, {}
        for n in ast.walk(t):
            if isinstance(n, ast.ClassDef):
                for c in ast.walk(n):
                    owner[c] = n.name  # innermost class wins: ast.walk visits outer classes first
            if isinstance(n, ast.For) and isinstance(n.target, ast.Name) and isinstance(n.iter, (ast.Tuple, ast.List)):
                counts = [signal_count(e) for e in n.iter.elts]
                for c in ast.walk(n):
                    loop_counts[(n.target.id, c)] = None if None in counts else max(counts)
        for n in ast.walk(t):
            if not isinstance(n, ast.Call):
                continue
            fn, cls, where = n.func, owner.get(n), f"{f}:{n.lineno}"
            if isinstance(fn, ast.Attribute) and fn.attr == "connect" and n.args:
                sig = fn.value
                if isinstance(sig, ast.Name) and (sig.id, n) in loop_counts:
                    count = loop_counts[(sig.id, n)]
                else:
                    count = signal_count(sig)
                if count is None:
                    manual.append(f"{where} unknown signal {ast.unparse(sig)}")
                    continue
                check(f, cls, n.args[0], count, f"{where} {ast.unparse(sig)}")
            elif isinstance(fn, ast.Attribute) and fn.attr == "addAction" and len(n.args) >= 2:
                check(f, cls, n.args[-1], 1, f"{where} addAction")
            for kw in n.keywords:
                if kw.arg in ("triggered", "toggled", "clicked", "activated"):
                    check(f, cls, kw.value, 1, f"{where} {kw.arg}=")
    return bad_defs, bad_lambdas, manual


def test_slots_accept_signal_arguments():
    bad_defs, bad_lambdas, unknown = scan(SRC)
    problems = [f"{s.path.relative_to(SRC)}:{s.node.lineno} def {s.node.name} <- {w[0]}"
                for s, _count, w in bad_defs.values()]
    problems += [f"{w} lambda" for _lam, _count, w in bad_lambdas.values()]
    problems += unknown
    assert not problems, "Slot thiếu `*_` (hoặc tín hiệu chưa có trong SIGNAL_ARGS):\n" + "\n".join(problems)


def test_scanner_flags_missing_varargs(tmp_path):
    (tmp_path / "m.py").write_text(
        "class A:\n"
        "    def __init__(self):\n"
        "        self.btn.clicked.connect(self.go)\n"
        "        self.btn.clicked.connect(self.ok)\n"
        "        self.btn.clicked.connect(lambda: self.go())\n"
        "        self.btn.clicked.connect(lambda *_: self.go())\n"
        "        self.btn.clicked.connect(self.close)\n"
        "    def go(self):\n"
        "        pass\n"
        "    def ok(self, *_):\n"
        "        pass\n",
        encoding="utf-8",
    )
    bad_defs, bad_lambdas, unknown = scan(tmp_path)
    assert [s.node.name for s, _c, _w in bad_defs.values()] == ["go"]
    assert len(bad_lambdas) == 1
    assert unknown == []
