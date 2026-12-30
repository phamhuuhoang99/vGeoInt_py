"""Copies of the data of vGeoEngine, in the folder SaoLuu beside its file: one a day, and one before anything that removes or
replaces much. Each is a whole file that vGeoEngine can open."""

import logging
import os
import re
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from sqlite3 import DatabaseError, connect

log = logging.getLogger(__name__)
FOLDER = "SaoLuu"
DAILY, MANUAL, REMOVING, MERGING, RESTORING = "", "tu-sao-luu", "truoc-xoa", "truoc-gop", "truoc-khoi-phuc"
REASONS = {
    DAILY: "Hằng ngày", MANUAL: "Tự sao lưu", REMOVING: "Trước khi xóa", MERGING: "Trước khi gộp",
    RESTORING: "Trước khi khôi phục",
}
# The newest that are kept; those the user made himself stay
KEEP = {DAILY: 30, REMOVING: 20, MERGING: 20, RESTORING: 20}
_NAME = re.compile(r"(?P<date>\d{4}-\d\d-\d\d)(?:_(?P<time>\d{6})_(?P<reason>[a-z-]+))?")


@dataclass(frozen=True)
class Backup:
    path: Path
    when: datetime
    reason: str

    def text(self) -> str:
        return self.when.strftime("%d/%m/%Y %H:%M") if self.reason else self.when.strftime("%d/%m/%Y")


def read_only(path):
    return connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=5)


def copy(source, target):
    """`source` as it is now, whole or not at all. OSError or sqlite3.Error when it cannot be done."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(f"{target.name}.{os.getpid()}.part")
    try:
        with closing(read_only(source)) as old, closing(connect(part)) as new:
            old.backup(new)
            answer = new.execute("pragma quick_check").fetchone()[0]
            if answer != "ok":  # a damaged file must not push the good copies out
                raise DatabaseError(f"tệp dữ liệu bị hỏng: {answer}")
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


def folder(path) -> Path:
    return Path(path).parent / FOLDER


def backups(path) -> list[Backup]:
    """The copies of the file `path`, the newest first."""
    stem, found = Path(path).stem, []
    for file in folder(path).glob("*.sqlite"):
        if not file.stem.startswith(f"{stem}_"):
            continue
        name = _NAME.fullmatch(file.stem[len(stem) + 1:])
        reason = name and (name["reason"] or DAILY)
        if name and reason in REASONS:
            try:
                when = datetime.strptime(name["date"] + (name["time"] or "000000"), "%Y-%m-%d%H%M%S")
            except ValueError:
                continue
            found.append(Backup(file, when, reason))
    return sorted(found, key=lambda b: (b.when, b.reason), reverse=True)


def make(path, reason: str = MANUAL, now: datetime | None = None) -> Path:
    """A copy of the file as it is now; the oldest of its kind go."""
    now = now or datetime.now()
    name = f"{Path(path).stem}_{now:%Y-%m-%d}" + (f"_{now:%H%M%S}_{reason}" if reason else "")
    target = folder(path) / f"{name}.sqlite"
    if not target.exists():  # of this very second or, for the daily one, of this day
        copy(path, target)
        if reason in KEEP:
            for old in [b for b in backups(path) if b.reason == reason][KEEP[reason]:]:
                try:
                    old.path.unlink()
                except OSError as e:  # open in another program
                    log.warning("%s: %s", old.path, e)
    return target


def daily(path, now: datetime | None = None) -> Path:
    """The copy of today, made by the first call of the day: the data as the days before left them."""
    return make(path, DAILY, now)


def restore(path, source):
    """The data of `source` in place of those of `path`, which are copied first. No connection may be open here."""
    make(path, RESTORING)
    with closing(read_only(source)) as old, closing(connect(path, timeout=5, isolation_level=None)) as new:
        new.execute("begin exclusive")  # Connection.backup would wait for ever for another program
        new.execute("rollback")
        old.backup(new)
