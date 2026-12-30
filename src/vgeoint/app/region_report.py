"""Báo cáo tổng hợp nhiều khu vực: what the checks of Giám sát định kỳ found in a period, region by region, as parts of
one Báo cáo tin. Not in the C++ app.

Nothing is computed again: the results kept by the checks are read. The checks of a region overlap, so an image is
often in several results: the newest counts, except that the first image of a result has nothing to be compared with.
"""

import importlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from qgis.core import QgsCoordinateReferenceSystem, QgsRectangle

from vgeoint.app import intel_report as rep
from vgeoint.app.report_sections import MOST_ROWS, Section
from vgeoint.app.watches import KINDS, Watch

CHANGE = {"sea": "new", "flood": "change_ha", "fire": "new_ha", "construction": "added_ha"}  # None: not compared
LEGEND = {"sea": ["#ff0000", "square", "Tàu phát hiện"], "flood": ["#0078ff", "area", "Vùng ngập"],
          "fire": ["#ff7800", "area", "Điểm cháy, vùng đã cháy"],
          "construction": ["#ff00a0", "area", "Vùng nghi công trình mới"]}
HEADERS = ["STT", "Khu vực", "Loại giám sát", "Lượt dùng được", "Lượt gần nhất", "Kết quả gần nhất", "Biến động trong kỳ"]
WELL_SEEN = 95  # percent of the region
SAME_PASS = timedelta(minutes=15)  # the hour of a pass moves a little when a scene of it is published late


@dataclass
class Row:
    p: dict
    summary: dict
    folder: Path
    when: datetime


@dataclass
class Entry:
    """One region in the period."""

    watch: Watch
    rows: list[Row] = field(default_factory=list)  # oldest first, the images that could not be used too
    latest: str = "–"
    result: str = ""  # the last usable image
    change: str = ""
    changed: bool = False  # from the threshold of the watch
    best: Row | None = None  # to show
    notes: list[str] = field(default_factory=list)  # what the period lacks

    @property
    def usable(self) -> list[Row]:
        return [r for r in self.rows if not r.p["reason"]]


def dialog_class(kind: str):
    return getattr(importlib.import_module(f"vgeoint.app.dialogs.{KINDS[kind].module}"), KINDS[kind].dialog)


def day_text(day: date) -> str:
    return f"{day:%d/%m/%Y}"


def _when(text: str) -> datetime:
    return datetime.strptime(text, "%d/%m/%Y %H:%M" if ":" in text else "%d/%m/%Y")


def _results(watch: Watch) -> list[tuple[Path, dict]]:
    """The results that are still on the disk, oldest first."""
    found = []
    for path in dict.fromkeys([path for path, _ in watch.history] + [watch.summary]):
        try:
            summary = json.loads(Path(path).read_text(encoding="utf-8")) if path else None
            if summary is not None:
                found.append((Path(path).parent, {**summary, "passes": list(summary["passes"]), "start": summary["start"]}))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(found, key=lambda item: item[0].name)  # the folder has the time of the check


def _rows(watch: Watch, results: list, start: date, end: date) -> list[Row]:
    key, rows = CHANGE[watch.kind], []
    for folder, summary in results:
        for p in summary["passes"]:
            when = _when(p["time"])
            if p.get("before") or not start <= when.date() <= end:
                continue
            row = Row(p, summary, folder, when)
            known = next((r for r in rows if r.p["sensor"] == p["sensor"] and abs(r.when - when) <= SAME_PASS), None)
            if known is None:
                rows.append(row)
                continue
            worse = p["reason"] and not known.p["reason"]
            uncompared = p.get("fires") is None and p[key] is None and known.p[key] is not None
            if not worse and not uncompared:
                rows[rows.index(known)] = row
    return sorted(rows, key=lambda r: (r.when, r.p["sensor"]))


def summarize(watch: Watch, start: date, end: date) -> Entry:
    entry, results = Entry(watch), _results(watch)
    if not results:
        entry.result = "Chưa có kết quả kiểm tra"
        entry.change = "–"
        return entry
    entry.rows = _rows(watch, results, start, end)
    first = min(date.fromisoformat(summary["start"]) for _, summary in results)
    if first > start:
        entry.notes.append(f"chỉ có số liệu từ ngày {day_text(first)}")
    checked = datetime.fromisoformat(watch.checked).date() if watch.checked else None
    if checked is not None and checked < min(end, date.today()):
        entry.notes.append(f"kiểm tra gần nhất ngày {day_text(checked)}")
    if watch.kind == "fire" and results[-1][1].get("days_missing"):
        entry.notes.append(f"{results[-1][1]['days_missing']} ngày chưa có số liệu điểm cháy trong lần kiểm tra gần nhất")
    usable = entry.usable
    if usable:
        entry.latest = usable[-1].p["time"]
        {"sea": _sea, "flood": _flood, "fire": _fire, "construction": _construction}[watch.kind](entry, usable)
        visible = usable[-1].p["visible"]
        if visible is not None and visible < WELL_SEEN:
            entry.result += f" (chỉ quan sát được {visible}% khu vực)"
    elif watch.kind == "fire" and "spots" in results[-1][1]["sources"]:
        entry.result = entry.change = "Không phát hiện điểm cháy"
    else:
        entry.result = "Không có ảnh dùng được" if entry.rows else "Không có ảnh trong kỳ"
        entry.change = "–"
    return entry


def _number(value: float) -> str:
    from vgeoint.app.dialogs.construction_monitor import area_text

    return area_text(value) if value % 1 else f"{value:,.0f}".replace(",", ".")


NOT_COMPARED = "Chưa có lượt trước để so sánh"


def _sea(entry: Entry, rows: list[Row]):
    entry.result = f"{rows[-1].p['ships']} tàu"
    compared = [r for r in rows if r.p["new"] is not None]
    entry.best = max(compared or rows, key=lambda r: ((r.p["new"] or 0) + (r.p["gone"] or 0), r.when))
    if not compared:
        entry.change = NOT_COMPARED
        return
    new, gone = sum(r.p["new"] for r in compared), sum(r.p["gone"] or 0 for r in compared)
    entry.change = f"{new} lượt tàu xuất hiện, {gone} lượt rời đi" if new or gone else "Không thay đổi"
    # As the checks do: the change between two images, not what adds up over the period
    entry.changed = max(r.p["new"] + (r.p["gone"] or 0) for r in compared) >= entry.watch.threshold


def _flood(entry: Entry, rows: list[Row]):
    entry.result = f"Ngập {_number(rows[-1].p['flood_ha'])} ha"
    compared = [r for r in rows if r.p["change_ha"] is not None]
    entry.best = max(rows, key=lambda r: (r.p["flood_ha"], r.when))
    if not compared:
        entry.change = NOT_COMPARED
        return
    level = peak = 0
    for r in compared:
        level = max(0, level + r.p["change_ha"])
        peak = max(peak, level)
    total = sum(r.p["change_ha"] for r in compared)
    entry.change = f"{'Tăng' if peak == total else 'Có lúc tăng'} {_number(peak)} ha" if peak else f"Giảm {_number(-total)} ha" if total < 0 else "Không tăng"
    entry.changed = peak >= entry.watch.threshold


def _fire(entry: Entry, rows: list[Row]):
    spots = [r for r in rows if r.p["fires"] is not None]
    images = [r for r in rows if r.p["fires"] is None]
    fires, burnt = sum(r.p["fires"] for r in spots), sum(max(0, r.p["new_ha"] or 0) for r in images)
    last = rows[-1].p
    entry.result = f"{last['fires']} điểm cháy" if last["fires"] is not None else f"Đã cháy {_number(last['burnt_ha'])} ha"
    parts = [f"{_number(fires)} điểm cháy"] if fires else []
    if burnt:
        parts.append(f"cháy thêm {_number(burnt)} ha")
    entry.change = ", ".join(parts) or "Không có điểm cháy, vùng cháy mới"
    entry.changed = burnt > 0 or fires >= entry.watch.threshold
    entry.best = max(spots, key=lambda r: (r.p["fires"], r.when)) if fires else \
        max(images or spots, key=lambda r: (r.p["new_ha"] or 0, r.when))


def _construction(entry: Entry, rows: list[Row]):
    last = rows[-1].p
    entry.result = f"{last['zones']} vùng, {_number(last['new_ha'])} ha" if last["zones"] else "Chưa thấy công trình mới"
    added = round(sum(max(0, r.p["added_ha"] or 0) for r in rows), 1)
    entry.change = f"Thêm {_number(added)} ha" if added else "Không thêm"
    entry.changed = added >= entry.watch.threshold
    entry.best = rows[-1]  # the zones of the earlier images are in the last one


# -------------------------------------------------------------------- report
def _sources(entry: Entry) -> list[str]:
    words = dialog_class(entry.watch.kind).sources
    return list(dict.fromkeys(words[r.p["sensor"]] for r in entry.usable))


def _region(watch: Watch) -> QgsRectangle:
    return QgsRectangle(*(float(v) for v in watch.region.split(",")))


def title(entry: Entry) -> str:
    return f"{entry.watch.name} ({KINDS[entry.watch.kind].name.lower()})"


def _figure(entry: Entry) -> list[dict]:
    best, kind = entry.best, entry.watch.kind
    picture = best.folder / Path(best.p["picture"]).name if best is not None and best.p["picture"] else None
    if picture is None or not picture.is_file():
        return []
    dialog = dialog_class(kind)
    shown, time = [best.p], best.p["time"]
    if kind == "fire" and best.p["fires"] is not None:  # the days of a result share one picture: all their fires
        same = [r for r in entry.usable if r.folder == best.folder and r.p["fires"]]
        shown = [r.p for r in same] or shown
        time = same[0].p["time"] + (f" – {same[-1].p['time']}" if same[-1].p["time"] != same[0].p["time"] else "") if same else time
    file = best.folder / Path(best.summary[dialog.result_key]).name
    box = _region(entry.watch)
    symbol = dialog.pass_symbol()  # kept: its layer goes away with it
    return [{"caption": f"{entry.watch.name}: {dialog.pass_found(best.p) if len(shown) == 1 else 'điểm cháy trong kỳ'}, "
                        f"{best.p['sensor']} {time}",
             "title": f"{entry.watch.name}, {time}", "layers": [], "background": str(picture),
             "results": [{"source": f"{file}|layername={dialog.result_layer}",
                          "filter": " OR ".join(f"({dialog.pass_filter(p)})" for p in shown),
                          "symbol": symbol.symbolLayer(0).properties()}],
             "extent": [box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()], "legend": [LEGEND[kind]]}]


def _detail(entry: Entry, start: date, end: date) -> Section:
    watch, rows = entry.watch, entry.rows
    dialog, template = dialog_class(watch.kind), rep.TEMPLATES[watch.kind]
    place = rep.extent_text(_region(watch), QgsCoordinateReferenceSystem("EPSG:4326"))
    paragraphs = [f"- Phạm vi: {place}.", f"- Biến động: {entry.change[:1].lower() + entry.change[1:]}."]
    if entry.result:
        paragraphs.append(f"- Lượt gần nhất ({entry.latest}): {entry.result[:1].lower() + entry.result[1:]}.")
    if entry.notes:
        paragraphs.append(f"- Hạn chế số liệu: {'; '.join(entry.notes)}.")
    tables = []
    if rows:
        paragraphs.append(template.timeline_text)
        shown = rows[-MOST_ROWS:]
        caption = f"{watch.name}: kết quả từng {template.timeline_unit}"
        if len(rows) > len(shown):
            caption += f" ({len(shown)} lượt gần nhất trong số {len(rows)})"
        tables.append({"caption": caption, "headers": list(template.timeline_headers),
                       "rows": [dialog.pass_row(r.p) for r in shown], "widths": [18, 14, 11, 9, 11, 12, 25], "aligns": "clccccl"})
    return Section(key=f"region|{watch.id}", name=title(entry), heading=title(entry), source="; ".join(_sources(entry)),
                   paragraphs=paragraphs, tables=tables, figures=_figure(entry))


def sections(entries: list[Entry], start: date, end: date, every_region: bool = False) -> list[Section]:
    """The table of all the regions, then a part for each region with a change (or for every one that has images)."""
    detailed = [e for e in entries if e.changed or (every_region and e.rows)]
    changed = [e for e in entries if e.changed]
    text = f"Từ ngày {day_text(start)} đến ngày {day_text(end)} theo dõi {len(entries)} khu vực bằng ảnh vệ tinh miễn phí. "
    text += (f"Có {len(changed)} khu vực biến động từ mức báo trở lên: {'; '.join(title(e) for e in changed)}." if changed else
             "Không khu vực nào có biến động từ mức báo trở lên.")
    paragraphs = [text, "Số liệu là kết quả phát hiện tự động, cần người giải đoán xem lại. Biến động là so với lượt chụp trước "
                        "của cùng loại ảnh."]
    notes = [f"{title(e)}: {'; '.join(e.notes)}" for e in entries if e.notes]
    if notes:
        paragraphs.append("Hạn chế số liệu: " + ". ".join(notes) + ".")
    rows = [[str(i), e.watch.name, KINDS[e.watch.kind].name, str(len(e.usable)), e.latest, e.result, e.change]
            for i, e in enumerate(entries, 1)]
    parts = [_detail(e, start, end) for e in detailed]
    told = {s for e in detailed for s in _sources(e)}
    others = dict.fromkeys(s for e in entries for s in _sources(e) if s not in told)
    return [Section(key="region|all", name="Bảng tổng hợp các khu vực", heading="Tổng hợp các khu vực", source="; ".join(others),
                    paragraphs=paragraphs,
                    tables=[{"caption": "Tổng hợp kết quả theo dõi các khu vực", "headers": HEADERS, "rows": rows,
                             "widths": [7, 19, 12, 9, 14, 18, 21], "aligns": "cllccll"}]), *parts]
