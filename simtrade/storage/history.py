"""Historical 1-minute bars for replay: data/history.db, separate from the account database.

Two sources write here:
- `csv`: imported files (complete minutes from the exchange; they win over live bars).
- `shioaji_live`: bars the app builds from the Shioaji subscription. They only fill minutes
  the CSV data doesn't have, and the first / last minute of a recording is flagged partial.

A `sessions` table (one row per session with data) is kept in step with the bars, so the
replay window can list sessions without scanning millions of rows.
"""
from __future__ import annotations

import csv
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Iterator

from ..core.contracts import PRODUCTS
from ..core.models import Bar, Session
from ..market.replay import DAY_LENGTH, NIGHT_LENGTH, Minute, SessionInfo, session_kind, session_open

CSV = "csv"
LIVE = "shioaji_live"
_TIME_FMT = "%Y-%m-%d %H:%M"

# Session key of a stored minute, in SQL: the same rule as replay.session_open().
_SESSION_SQL = """CASE
    WHEN substr(start, 12, 5) >= '15:00' THEN substr(start, 1, 10) || ' 15:00'
    WHEN substr(start, 12, 5) < '05:00' THEN date(substr(start, 1, 10), '-1 day') || ' 15:00'
    ELSE substr(start, 1, 10) || ' 08:45' END"""


def _fmt(t: datetime) -> str:
    return t.strftime(_TIME_FMT)


class HistoryStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # an import runs on its own connection in a worker thread; WAL lets the window keep reading
        self.conn = sqlite3.connect(self.path, timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS minute_bars (product TEXT, start TEXT,"
            " open INTEGER, high INTEGER, low INTEGER, close INTEGER, volume INTEGER,"
            " contract TEXT, source TEXT, partial INTEGER, PRIMARY KEY (product, start)) WITHOUT ROWID")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        # migration: sessions saved before they carried OHLCV are rebuilt from the bars (once)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(sessions)")}
        if cols and "h" not in cols:
            self.conn.execute("DROP TABLE sessions")
            cols = set()
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS sessions (product TEXT, open TEXT, first TEXT, last TEXT,"
            " bars INTEGER, o INTEGER, h INTEGER, l INTEGER, c INTEGER, v INTEGER, contract TEXT,"
            " PRIMARY KEY (product, open)) WITHOUT ROWID")
        self.conn.commit()
        if not cols:
            for (product,) in self.conn.execute("SELECT DISTINCT product FROM minute_bars").fetchall():
                self.rebuild_sessions(product)

    def close(self) -> None:
        self.conn.close()

    # ---- small preferences that belong to the history (e.g. the last imported file) ------------

    def get_meta(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
        self.conn.commit()

    # ---- reading -------------------------------------------------------------------

    def products(self) -> list[str]:
        found = {r[0] for r in self.conn.execute("SELECT DISTINCT product FROM sessions")}
        return [p for p in PRODUCTS if p in found] + sorted(found - set(PRODUCTS))

    def sessions(self, product: str) -> list[SessionInfo]:
        rows = self.conn.execute(
            "SELECT open, first, last, bars, o, h, l, c, v, contract FROM sessions"
            " WHERE product = ? ORDER BY open", (product,))
        return [SessionInfo(datetime.fromisoformat(op), datetime.fromisoformat(f),
                            datetime.fromisoformat(la), n, o or 0, h or 0, lo or 0, c or 0, v or 0, k)
                for op, f, la, n, o, h, lo, c, v, k in rows]

    def minutes(self, product: str, first: datetime, last: datetime) -> list[Minute]:
        rows = self.conn.execute(
            "SELECT start, open, high, low, close, volume, contract, source, partial FROM minute_bars"
            " WHERE product = ? AND start BETWEEN ? AND ? ORDER BY start",
            (product, _fmt(first), _fmt(last)))
        return [Minute(datetime.fromisoformat(s), o, h, l, c, v, k, src, bool(p))
                for s, o, h, l, c, v, k, src, p in rows]

    def count(self, product: str | None = None) -> int:
        if product is None:
            return self.conn.execute("SELECT COUNT(*) FROM minute_bars").fetchone()[0]
        return self.conn.execute("SELECT COUNT(*) FROM minute_bars WHERE product = ?",
                                 (product,)).fetchone()[0]

    # ---- writing -------------------------------------------------------------------

    def write_csv_rows(self, product: str, rows: Iterable[tuple]) -> None:
        """rows: (start, open, high, low, close, volume, contract). Replaces any bar at that minute."""
        self.conn.executemany(
            "INSERT OR REPLACE INTO minute_bars VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
            [(product, _fmt(r[0]), *r[1:], CSV) for r in rows])
        self.conn.commit()

    def add_live(self, items: Iterable[tuple[Bar, bool]]) -> int:
        """Store (bar, partial) pairs from the live feed without replacing CSV bars.

        Bars outside trading hours are skipped. Returns the number of bars offered for storage.
        """
        rows, touched = [], {}
        for bar, partial in items:
            sess = session_open(bar.start)
            if sess is None:
                continue
            rows.append((bar.product, _fmt(bar.start), bar.open, bar.high, bar.low, bar.close,
                         bar.volume, None, LIVE, int(partial)))
            touched.setdefault(bar.product, set()).add(sess)
        if not rows:
            return 0
        self.conn.executemany(
            "INSERT INTO minute_bars VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (product, start) DO UPDATE SET open = excluded.open, high = excluded.high,"
            " low = excluded.low, close = excluded.close, volume = excluded.volume,"
            " partial = excluded.partial WHERE minute_bars.source <> 'csv'", rows)
        for product, opens in touched.items():
            for o in opens:
                self._refresh_session(product, o)
        self.conn.commit()
        return len(rows)

    def rebuild_sessions(self, product: str) -> None:
        self.conn.execute("DELETE FROM sessions WHERE product = ?", (product,))
        self.conn.execute(
            "INSERT INTO sessions (product, open, first, last, bars, h, l, v)"
            f" SELECT product, {_SESSION_SQL} AS k, MIN(start), MAX(start), COUNT(*),"
            " MAX(high), MIN(low), SUM(volume) FROM minute_bars WHERE product = ? GROUP BY k", (product,))
        # open of the first minute, close and contract of the last (primary-key lookups)
        self.conn.execute(
            "UPDATE sessions SET"
            " o = (SELECT m.open FROM minute_bars m WHERE m.product = sessions.product AND m.start = sessions.first),"
            " c = (SELECT m.close FROM minute_bars m WHERE m.product = sessions.product AND m.start = sessions.last),"
            " contract = (SELECT m.contract FROM minute_bars m"
            "             WHERE m.product = sessions.product AND m.start = sessions.last)"
            " WHERE product = ?", (product,))
        self.conn.commit()

    def _refresh_session(self, product: str, open_: datetime) -> None:
        end = open_ + (DAY_LENGTH if session_kind(open_) is Session.DAY else NIGHT_LENGTH)
        row = self.conn.execute(
            "SELECT MIN(start), MAX(start), COUNT(*), MAX(high), MIN(low), SUM(volume) FROM minute_bars"
            " WHERE product = ? AND start >= ? AND start < ?",
            (product, _fmt(open_), _fmt(end))).fetchone()
        if not row[2]:
            return
        first, last, n, h, lo, v = row
        o = self.conn.execute("SELECT open FROM minute_bars WHERE product = ? AND start = ?",
                              (product, first)).fetchone()[0]
        c, k = self.conn.execute("SELECT close, contract FROM minute_bars WHERE product = ? AND start = ?",
                                 (product, last)).fetchone()
        self.conn.execute("INSERT OR REPLACE INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                          (product, _fmt(open_), first, last, n, o, h, lo, c, v, k))


# ==== CSV import ==========================================================================

REQUIRED_COLUMNS = ("datetime", "open", "high", "low", "close", "volume")
BATCH = 50_000


class CsvImportError(Exception):
    """The file can't be imported at all (bad header, unreadable)."""


@dataclass
class ImportStats:
    rows: int = 0            # data rows read
    imported: int = 0
    dropped_roll: int = 0    # older contract month after a newer one appeared
    out_of_hours: int = 0
    invalid: int = 0         # unparsable values, non-integer prices, high/low inconsistent
    unsorted: int = 0        # not later than the previous row (duplicates included)
    first: datetime | None = None
    last: datetime | None = None
    cancelled: bool = False


def guess_product(filename: str) -> str:
    """TXF… → TX, MXF… → MTX, TMF… → TMF; anything else → TX."""
    name = Path(filename).name.upper()
    for prefix, product in (("TXF", "TX"), ("MXF", "MTX"), ("TMF", "TMF")):
        if name.startswith(prefix):
            return product
    return "TX"


def _int_price(text: str) -> int:
    v = float(text)
    if v != int(v):
        raise ValueError(text)
    return int(v)


def clean_rows(rows: Iterable[list[str]], stats: ImportStats) -> Iterator[tuple]:
    """Validate and clean CSV rows; the first row is the header.

    Yields (start, open, high, low, close, volume, contract). Month changes only move forward:
    once a newer contract appears, later rows of an older contract are dropped.
    """
    it = iter(rows)
    try:
        header = [h.strip().lower() for h in next(it)]
    except StopIteration:
        raise CsvImportError("檔案是空的") from None
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise CsvImportError(f"缺少欄位：{', '.join(missing)}（需要 {', '.join(REQUIRED_COLUMNS)}，contract 可省略）")
    col = {c: header.index(c) for c in (*REQUIRED_COLUMNS, "contract") if c in header}
    i_contract = col.get("contract")
    newest_contract: str | None = None
    prev: datetime | None = None
    for row in it:
        if not row or all(not c.strip() for c in row):
            continue
        stats.rows += 1
        try:
            t = datetime.fromisoformat(row[col["datetime"]].strip().replace("/", "-"))
            if t.second or t.microsecond:
                raise ValueError("seconds")
            o, h, l, c = (_int_price(row[col[k]]) for k in ("open", "high", "low", "close"))
            v = _int_price(row[col["volume"]])
            if v < 0 or l > min(o, c) or h < max(o, c):
                raise ValueError("ohlc")
            contract = (row[i_contract].strip() or None) if i_contract is not None else None
        except (ValueError, IndexError):
            stats.invalid += 1
            continue
        if prev is not None and t <= prev:
            stats.unsorted += 1
            continue
        prev = t
        if session_open(t) is None:
            stats.out_of_hours += 1
            continue
        if contract is not None:
            if newest_contract is not None and contract < newest_contract:
                stats.dropped_roll += 1
                continue
            newest_contract = contract
        if stats.first is None:
            stats.first = t
        stats.last = t
        stats.imported += 1
        yield (t, o, h, l, c, v, contract)


def import_csv(path: str | Path, product: str, store: HistoryStore,
               progress: Callable[[float], None] | None = None,
               cancelled: Callable[[], bool] | None = None) -> ImportStats:
    """Import a 1-minute CSV into `store`. Re-importing the same file overwrites, never duplicates."""
    path = Path(path)
    size = path.stat().st_size or 1
    stats = ImportStats()
    read = 0

    def lines() -> Iterator[str]:
        nonlocal read
        with open(path, "rb") as fh:
            for raw in fh:
                read += len(raw)
                yield raw.decode("utf-8-sig")

    batch: list[tuple] = []
    try:
        for row in clean_rows(csv.reader(lines()), stats):
            batch.append(row)
            if len(batch) >= BATCH:
                store.write_csv_rows(product, batch)
                batch = []
                if progress:
                    progress(read / size)
                if cancelled and cancelled():
                    stats.cancelled = True
                    break
        else:
            store.write_csv_rows(product, batch)
    except UnicodeDecodeError as e:
        raise CsvImportError(f"檔案不是 UTF-8 文字：{e}") from None
    finally:
        if stats.imported:
            store.rebuild_sessions(product)
    if progress:
        progress(1.0)
    return stats


# ==== the account database's bars, as a replay source ===================================

ACCOUNT = "account"


class AccountBars:
    """The `bars` table of simtrade.db (recorded from whatever feed the main window used),
    read as a replay HistorySource for reviewing main-window trading days."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def products(self) -> list[str]:
        found = {r[0] for r in self.conn.execute("SELECT DISTINCT product FROM bars")}
        return [p for p in PRODUCTS if p in found] + sorted(found - set(PRODUCTS))

    def sessions(self, product: str) -> list[SessionInfo]:
        groups: dict[datetime, list[tuple]] = {}
        for s, o, h, lo, c, v in self.conn.execute(
                "SELECT start, open, high, low, close, volume FROM bars WHERE product = ? ORDER BY start",
                (product,)):
            t = datetime.fromisoformat(s)
            key = session_open(t)
            if key is not None:
                groups.setdefault(key, []).append((t, o, h, lo, c, v))
        return [SessionInfo(k, r[0][0], r[-1][0], len(r), r[0][1], max(x[2] for x in r),
                            min(x[3] for x in r), r[-1][4], sum(x[5] for x in r))
                for k, r in sorted(groups.items())]

    def minutes(self, product: str, first: datetime, last: datetime) -> list[Minute]:
        rows = self.conn.execute(
            "SELECT start, open, high, low, close, volume FROM bars"
            " WHERE product = ? AND start BETWEEN ? AND ? ORDER BY start",
            (product, first.isoformat(), last.isoformat()))
        out = []
        for s, o, h, l, c, v in rows:
            t = datetime.fromisoformat(s)
            if session_open(t) is not None:
                out.append(Minute(t, o, h, l, c, v, None, ACCOUNT))
        return out
