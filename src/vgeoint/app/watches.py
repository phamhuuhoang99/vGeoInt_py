"""Giám sát định kỳ: the regions that are watched, and the checks done while the app is open. Not in the C++ app.

A watch keeps the inputs of one of the monitoring dialogs with a length of period in place of dates: each check looks at
the last `days` days. The work is done by vgeoint.ai.scripts.scheduled_monitor, one watch at a time, when no other
script of the app is running. The list is in the settings; the results are in `folder`, one sub-folder per check.
"""

import json
import shutil
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from qgis.PyQt.QtCore import QDate, QDateTime, QObject, Qt, QTimer, pyqtSignal

from vgeoint.ai.runner import GUI_ENV, ScriptRunner, env_available, model_path, python_for, task_monitor
from vgeoint.common.utils import settings

SCRIPT = "scheduled_monitor.py"
SETTINGS_KEY = "ScheduledMonitor/Watches"
AI_MODEL = "models/ship_sentinel1_ai2.pth"  # sea_monitor.AI_MODEL
TICK = 60_000  # ms
RETRY_HOURS = 1  # after a failed check (no Internet, server down)
MIN_PERIOD = 14  # days: a shorter period often has no image, or none to compare with
KEPT = 3  # results without change that are kept; those with a change are never deleted


@dataclass(frozen=True)
class Kind:
    name: str
    module: str
    dialog: str
    every: int  # days
    threshold: float
    unit: str
    question: str


KINDS = {
    "sea": Kind("Biển", "sea_monitor", "SeaMonitorDialog", 2, 1, " tàu", "Báo khi số tàu xuất hiện, rời đi từ:"),
    "flood": Kind("Ngập lụt", "flood_monitor", "FloodMonitorDialog", 1, 10, " ha", "Báo khi ngập tăng thêm từ:"),
    "fire": Kind("Cháy", "fire_monitor", "FireMonitorDialog", 1, 1, " điểm", "Báo khi có thêm điểm cháy từ:"),
    "construction": Kind("Công trình mới", "construction_monitor", "ConstructionMonitorDialog", 14, 1, " ha",
                         "Báo khi có thêm công trình mới từ:"),
}


@dataclass
class Watch:
    id: str
    kind: str
    name: str
    region: str
    days: int  # length of the period that is looked at
    max_passes: int
    options: list
    folder: str
    every: int
    threshold: float
    ai: bool = False  # sea: search with the model too, if it is installed when the check runs
    dry: list | None = None  # flood: [from, to] days before the period; None: dates chosen by the user, in `options`
    active: bool = True
    checked: str = ""  # ISO date and time of the last check that ended well
    failed: str = ""  # the same for a check that failed after it
    error: str = ""
    text: str = ""  # what the last new images show
    alert: bool = False  # a change that has not been looked at
    summary: str = ""
    index: int | None = None  # row of the summary to look at
    state: dict = field(default_factory=dict)
    history: list = field(default_factory=list)  # [[summary.json, change or not]], oldest first

    def due(self, now: QDateTime) -> bool:
        if not self.active:
            return False
        if self.failed and QDateTime.fromString(self.failed, Qt.DateFormat.ISODate).addSecs(RETRY_HOURS * 3600) > now:
            return False
        return not self.checked or self.next_date() <= now.date()

    def next_date(self) -> QDate:
        """By dates, not hours: an app opened each morning checks each morning."""
        if not self.checked:
            return QDate.currentDate()
        return QDateTime.fromString(self.checked, Qt.DateFormat.ISODate).date().addDays(self.every)

    def arguments(self, today: QDate, output: Path) -> list[str]:
        start = today.addDays(-self.days)
        args = [f"--region={self.region}", "--start", start.toString("yyyy-MM-dd"), "--end", today.toString("yyyy-MM-dd"),
                "--max_passes", str(self.max_passes), "--output", str(output), *self.options]
        if self.dry:
            args += ["--dry_start", start.addDays(-self.dry[0]).toString("yyyy-MM-dd"),
                     "--dry_end", start.addDays(-self.dry[1]).toString("yyyy-MM-dd")]
        if self.ai and env_available("ai") and model_path(AI_MODEL).exists():
            args += ["--ai_model", str(model_path(AI_MODEL)), "--ai_python", python_for("ai")]
        return args


def _cut(options: list[str], *names: str) -> list[str]:
    """Without these options and their values."""
    kept = list(options)
    for name in names:
        if name in kept:
            at = kept.index(name)
            del kept[at:at + 2]
    return kept


def watch_of(dialog, name: str, every: int, threshold: float) -> Watch:
    """The inputs of a monitoring dialog (SeaMonitorDialog or one made from it) as a watch."""
    kind = dialog.script.removesuffix("_monitor.py")
    options = dialog._script_options()
    ai, dry = "--ai_model" in options, None
    if kind == "flood" and not dialog._dry_chosen:  # the dry period of the dialog moves with the start
        start = dialog.start_date.date()
        dry = [dialog.dry_start_date.date().daysTo(start), dialog.dry_end_date.date().daysTo(start)]
        options = _cut(options, "--dry_start", "--dry_end")
    key = QDateTime.currentDateTime().toString("yyyyMMdd_HHmmss_zzz")
    return Watch(id=key, kind=kind, name=name, region=dialog.region_text(),
                 days=max(MIN_PERIOD, dialog.start_date.date().daysTo(dialog.end_date.date())),
                 max_passes=dialog.max_spin.value(), options=_cut(options, "--ai_model", "--ai_python"),
                 folder=str(Path(dialog.folder_edit.text().strip()) / f"dinhky_{key}"), every=every, threshold=threshold,
                 ai=ai, dry=dry)


class _Runner(ScriptRunner):
    title = ""

    def task_name(self) -> str:
        return self.title


class WatchScheduler(QObject):
    """Owned by the main window. `changed`: the list or the progress; `found(watch)`: a change to tell the user."""

    changed = pyqtSignal()
    found = pyqtSignal(object)
    first_result = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.watches: list[Watch] = []
        self.current: Watch | None = None  # being checked
        self.progress = 0
        self._queue: list[str] = []  # asked for by the user
        self._runner: _Runner | None = None
        self._result: dict | None = None
        self._errors: list[str] = []
        self._load()
        self._timer = QTimer(self)
        self._timer.setInterval(TICK)
        self._timer.timeout.connect(self.tick)
        self._timer.start()

    # ------------------------------------------------------------------- list
    def _load(self):
        names = {f.name for f in fields(Watch)}
        try:
            stored = json.loads(settings().value(SETTINGS_KEY, "") or "[]")
            self.watches = [Watch(**{k: v for k, v in w.items() if k in names}) for w in stored if w["kind"] in KINDS]
        except (ValueError, TypeError, KeyError, AttributeError):
            self.watches = []

    def save(self):
        settings().setValue(SETTINGS_KEY, json.dumps([asdict(w) for w in self.watches], ensure_ascii=False))
        self.changed.emit()

    def find(self, key: str) -> Watch | None:
        return next((w for w in self.watches if w.id == key), None)

    def add(self, watch: Watch):
        self.watches.append(watch)
        self.save()
        self.check_now(watch)

    def remove(self, watch: Watch):
        """The results stay on the disk."""
        if self.current is watch:
            self.stop()
        self.watches.remove(watch)
        self._queue = [key for key in self._queue if key != watch.id]
        self.save()

    def seen(self, watch: Watch):
        if watch.alert:
            watch.alert = False
            self.save()

    # ----------------------------------------------------------------- checks
    def waiting(self, watch: Watch) -> bool:
        return watch.id in self._queue

    def check_now(self, watch: Watch):
        if watch is not self.current and watch.id not in self._queue:
            self._queue.append(watch.id)
        self.tick()
        self.changed.emit()

    def tick(self):
        """Start the next check, if there is one and the computer is not busy with another script of the app."""
        if self.current is not None or task_monitor().names():
            return
        asked = [w for w in map(self.find, self._queue) if w is not None]
        now = QDateTime.currentDateTime()
        watch = asked[0] if asked else next((w for w in self.watches if w.due(now)), None)
        if watch is not None:
            self._start(watch)

    def _start(self, watch: Watch):
        self._queue = [key for key in self._queue if key != watch.id]
        now = QDateTime.currentDateTime()
        output = Path(watch.folder) / now.toString("yyyyMMdd_HHmmss")
        state_path = Path(watch.folder) / "state.json"
        try:
            output.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps({**watch.state, "threshold": watch.threshold,
                                              "previous": [path for path, _ in watch.history if Path(path).exists()]},
                                             ensure_ascii=False), encoding="utf-8")
        except OSError as e:
            self._fail(watch, f"Không ghi được vào thư mục {watch.folder}: {e}")
            return
        self.current, self.progress, self._result, self._errors = watch, 0, None, []
        self._output = output
        self._runner = _Runner(self, env=GUI_ENV)
        self._runner.title = f"Giám sát định kỳ: {watch.name}"
        self._runner.output_line.connect(self._on_output)
        self._runner.event_received.connect(self._on_event)
        self._runner.finished.connect(self._on_finished)
        self._runner.start_script(SCRIPT, ["--kind", watch.kind, "--state", str(state_path), "--",
                                           *watch.arguments(now.date(), output)])
        self.changed.emit()

    def _on_output(self, line: str):
        if "[ERROR]" in line:
            self._errors.append(line.split("[ERROR]", 1)[1].strip())

    def _on_event(self, event: dict):
        if event.get("type") == "progress":
            self.progress = round(event.get("value", 0))
            self.changed.emit()
        elif event.get("type") == "result":
            self._result = event

    def _on_finished(self, exit_code: int, crashed: bool):
        watch, answer = self.current, self._result
        self._release()
        if watch is None:  # stopped
            return
        if crashed or exit_code != 0 or answer is None:
            self._remove_folder(self._output)
            self._fail(watch, self._errors[-1] if self._errors else "Không hoàn thành")
        else:
            self._succeed(watch, answer)
        QTimer.singleShot(0, self.tick)  # the next one

    def _release(self):
        self.current = None
        if self._runner is not None:
            self._runner.deleteLater()
            self._runner = None

    def _fail(self, watch: Watch, reason: str):
        watch.failed, watch.error = QDateTime.currentDateTime().toString(Qt.DateFormat.ISODate), reason
        self.save()

    def _succeed(self, watch: Watch, answer: dict):
        watch.checked, watch.failed, watch.error = QDateTime.currentDateTime().toString(Qt.DateFormat.ISODate), "", ""
        if not answer["new"]:
            self._remove_folder(self._output)
            self.save()
            return
        watch.state = answer["state"]
        # A change that nobody has looked at yet stays the one to show
        if answer["alert"] or not watch.alert:
            watch.text, watch.summary, watch.index = answer["text"], answer["summary"], answer["index"]
        watch.alert = watch.alert or answer["alert"]
        watch.history.append([answer["summary"], bool(answer["alert"])])
        self._forget_old(watch)
        self.save()
        if answer["alert"]:
            self.found.emit(watch)
        elif answer["first"]:
            self.first_result.emit(watch)

    def _forget_old(self, watch: Watch):
        plain = [path for path, change in watch.history if not change and path != watch.summary]
        for path in plain[:-KEPT]:
            self._remove_folder(Path(path).parent)
            if not Path(path).exists():
                watch.history = [h for h in watch.history if h[0] != path]

    def _remove_folder(self, folder: Path):
        """Only a folder made here for one check; what is open on the map stays (Windows refuses to delete it)."""
        if folder.parent.name.startswith("dinhky_"):
            shutil.rmtree(folder, ignore_errors=True)

    def stop(self, *_):
        """End the check that is running; it starts again when it is due or asked for."""
        watch, runner = self.current, self._runner
        if runner is None:
            return
        self.current = None  # _on_finished has nothing to record
        runner.kill(tree=True)
        self._remove_folder(self._output)
        self._release()
        if watch in self.watches:
            self._fail(watch, "Đã dừng")

    def shutdown(self):
        self._timer.stop()
        self._queue.clear()
        if self._runner is not None:  # not a failure: it is due again at the next start
            self.current = None
            self._runner.kill(tree=True)
            self._remove_folder(self._output)
            self._release()
