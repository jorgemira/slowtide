"""Weight history import from delimited text or an Android Health Connect export."""

import csv
import io
import re
import sqlite3
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

MAX_UNPACKED = 200 * 1024 * 1024
DATE = re.compile(r"(\d{1,4})[-/.](\d{1,2})[-/.](\d{1,4})")
NAMED = re.compile(r"\b([a-z]{3})[a-z]*\.? (\d{1,2}),? (\d{4})", re.I)
MONTH_NAMES = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTHS = {name: n for n, name in enumerate(MONTH_NAMES, 1)}
CLOCK = re.compile(r"\b(\d{1,2}):(\d{2})(?::\d{2})?\s*([ap]m)?", re.I)
NUMBER = re.compile(r"^\s*(\d{1,3}(?:[.,]\d{1,3})?)\s*(kg|kgs|kilos?)?\s*$", re.I)


class ImportProblem(Exception):
    """A message that is safe to show to the user."""


@dataclass
class Parsed:
    rows: list[tuple[date, float]]
    skipped: int = 0
    notes: list[str] = field(default_factory=list)


def parse(data: bytes, order: str = "auto") -> Parsed:
    if data[:4] == b"PK\x03\x04":
        return _health_connect(_unzip_db(data))
    if data[:15] == b"SQLite format 3":
        return _health_connect(data)
    return _delimited(data, order)


def _numeric_months(cell: str) -> str:
    """'Jan 13, 2026 07:51' becomes '2026-1-13 07:51'."""

    def swap(m: re.Match[str]) -> str:
        month = MONTHS.get(m[1].lower())
        return f"{m[3]}-{month}-{m[2]}" if month else m[0]

    return NAMED.sub(swap, cell)


def _minute(cell: str) -> int:
    """Minute of the day; entries without a time come first."""
    if not (m := CLOCK.search(cell)):
        return -1
    hour = int(m[1])
    if m[3]:
        hour = hour % 12 + (12 if m[3].lower() == "pm" else 0)
    return hour * 60 + int(m[2])


def _decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _delimited(data: bytes, order: str) -> Parsed:
    lines = [line for line in _decode(data).splitlines() if line.strip()]
    if not lines:
        raise ImportProblem("The file is empty.")
    sep = Counter({s: sum(line.count(s) for line in lines[:50]) for s in (";", "\t", ",")}).most_common(1)[0][0]
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=sep)
    table = [[_numeric_months(cell) for cell in row] for row in reader]
    head = [cell.strip().lower() for cell in table[0]]
    column = next((i for i, h in enumerate(head) if re.fullmatch(r"(weight|peso|kg).{0,8}", h)), None)
    if any(re.search(r"\b(lb|lbs|stone|pounds)\b", cell.lower()) for row in table[:3] for cell in row):
        raise ImportProblem("This file seems to be in pounds or stone. Switch the app to kilos and export again.")

    raw: list[tuple[re.Match[str], float, int]] = []
    skipped = 0
    for row in table:
        found = next(((i, m) for i, cell in enumerate(row) if (m := DATE.search(cell))), None)
        if not found:
            skipped += 1
            continue
        kg = _weight(row, found[0], column)
        if kg is None:
            skipped += 1
        else:
            raw.append((found[1], kg, _minute(row[found[0]])))
    if not raw:
        raise ImportProblem("No rows with a date and a weight were found.")
    return _finish(raw, skipped, order)


def _weight(row: list[str], date_column: int, column: int | None) -> float | None:
    if column is not None:
        candidates = row[column : column + 1]
    elif date_column:  # weight first: what follows the date is a free-text note, even if it looks like a number
        candidates = row[:date_column]
    else:
        candidates = row[1:]
    for cell in candidates:
        if (m := NUMBER.match(cell)) and 30 <= (kg := float(m[1].replace(",", "."))) <= 350:
            return kg
    return None


def _finish(raw: list[tuple[re.Match[str], float, int]], skipped: int, order: str) -> Parsed:
    parts = [(m[1], int(m[2]), m[3]) for m, _, _ in raw]
    local = [(int(a), b) for a, b, _ in parts if len(a) < 4]
    notes = []
    if order == "auto":
        day_first, month_first = any(a > 12 for a, _ in local), any(b > 12 for _, b in local)
        if day_first and month_first:
            raise ImportProblem("The dates mix day-first and month-first.")
        order = "mdy" if month_first else "dmy"
        if local and not (day_first or month_first):
            notes.append("The dates could be day-first or month-first. Day-first was assumed, so check the preview.")
    values: dict[date, tuple[int, float]] = {}
    duplicates = 0
    for (a, b, c), (_, kg, minute) in zip(parts, raw, strict=True):
        try:
            if len(a) == 4:
                d = date(int(a), b, int(c))
            else:
                year = int(c) + (2000 if len(c) <= 2 else 0)
                d = date(year, b, int(a)) if order == "dmy" else date(year, int(a), b)
        except ValueError:
            skipped += 1
            continue
        duplicates += d in values
        if d not in values or minute < values[d][0]:
            values[d] = minute, kg
    if duplicates:
        notes.append(f"{duplicates} days had several weights; the earliest of the day was kept.")
    return Parsed([(d, kg) for d, (_, kg) in sorted(values.items())], skipped, notes)


def _unzip_db(data: bytes) -> bytes:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = next((i for i in archive.infolist() if i.filename.endswith(".db")), None)
            if info is None:
                raise ImportProblem("The zip does not contain a Health Connect database.")
            with archive.open(info) as stream:
                content = stream.read(MAX_UNPACKED + 1)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise ImportProblem("The zip file cannot be read.") from exc
    if len(content) > MAX_UNPACKED:
        raise ImportProblem("The zip is too large.")
    return content


def _health_connect(data: bytes) -> Parsed:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "import.db"
        path.write_bytes(data)
        try:
            db = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
            try:
                db.execute("PRAGMA trusted_schema=OFF")
                rows = db.execute(
                    "SELECT time, zone_offset, weight FROM weight_record_table ORDER BY time LIMIT 100000"
                ).fetchall()
            finally:
                db.close()
        except sqlite3.Error as exc:
            raise ImportProblem("This is not a Health Connect export with weight data.") from exc
    values: dict[date, float] = {}
    skipped = 0
    for millis, offset, grams in rows:
        try:
            zone = timezone(timedelta(seconds=offset or 0))
            day = datetime.fromtimestamp(millis / 1000, UTC).astimezone(zone).date()
            kg = round(grams / 1000, 2)
        except (TypeError, ValueError, OverflowError):
            skipped += 1
            continue
        if 30 <= kg <= 350:
            values.setdefault(day, kg)
        else:
            skipped += 1
    if not values:
        raise ImportProblem("Health Connect has no weight records in this export.")
    return Parsed(sorted(values.items()), skipped)
