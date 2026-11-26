"""Replay of stored 1-minute bars: sessions, candle aggregation, moving averages, cursor.

Pure Python. Sessions are found from the data itself (no holiday calendar): a minute belongs
to the 日盤 opening 08:45 on its date, or to the 夜盤 opening 15:00 on its date (the day before
for minutes after midnight). Only sessions that have data exist.
"""
from __future__ import annotations

import random
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable, NamedTuple, Protocol

from ..core.calendar import DAY_CLOSE, DAY_OPEN, NIGHT_CLOSE, NIGHT_OPEN
from ..core.models import Session

# Candle intervals are minutes. N-hour candles are N * 60 minutes counted within a session
# (never spanning two sessions); N-day candles are N * DAILY and group N trading days.
# Hour intervals (60..1800) are never a multiple of DAILY, so the two cannot be confused.
DAILY = 1440
FREQ_NUMBERS = (1, 5, 10, 15, 30)
INTERVALS = FREQ_NUMBERS + tuple(60 * n for n in FREQ_NUMBERS) + tuple(DAILY * n for n in FREQ_NUMBERS)


def is_daily(interval: int) -> bool:
    return interval >= DAILY and interval % DAILY == 0


def interval_name(interval: int) -> str:
    if is_daily(interval):
        return f"{interval // DAILY}日"
    if interval % 60 == 0:
        return f"{interval // 60}時"
    return f"{interval}分"
MA_PERIODS = (5, 10, 20)
SPEEDS = (0.5, 1, 2, 5, 10, 30)  # seconds each 1-minute bar is shown

HISTORY_SESSIONS = 90  # loaded before the start: ~45 trading days, so MA20 covers the daily view
AHEAD_SESSIONS = 6     # loaded (not revealed) after the cursor; more is loaded on demand
OLDER_CHUNK = 50       # sessions added when the chart scrolls past the oldest loaded one
MIN_RANDOM_BARS = 30   # a random start skips sessions with fewer bars than this


class Minute(NamedTuple):
    start: datetime
    open: int
    high: int
    low: int
    close: int
    volume: int
    contract: str | None = None
    source: str = "csv"
    partial: bool = False


def session_open(t: datetime) -> datetime | None:
    """Opening time of the session `t` belongs to; None outside trading hours."""
    tt = t.time()
    if tt >= NIGHT_OPEN:
        return datetime.combine(t.date(), NIGHT_OPEN)
    if tt < NIGHT_CLOSE:
        return datetime.combine(t.date() - timedelta(days=1), NIGHT_OPEN)
    if DAY_OPEN <= tt < DAY_CLOSE:
        return datetime.combine(t.date(), DAY_OPEN)
    return None


def session_kind(open_: datetime) -> Session:
    return Session.NIGHT if open_.time() == NIGHT_OPEN else Session.DAY


DAY_LENGTH = timedelta(hours=5)     # 08:45-13:45
NIGHT_LENGTH = timedelta(hours=14)  # 15:00-05:00


def session_close(t: datetime) -> datetime | None:
    """Closing time of the session `t` belongs to; None outside trading hours."""
    o = session_open(t)
    if o is None:
        return None
    return o + (DAY_LENGTH if session_kind(o) is Session.DAY else NIGHT_LENGTH)


def bucket_start(t: datetime, sess_open: datetime, interval: int) -> datetime:
    """Candles are counted from the session open, so none is cut short at the open."""
    n = int((t - sess_open).total_seconds() // 60)
    return sess_open + timedelta(minutes=n - n % interval)


@dataclass(frozen=True)
class SessionInfo:
    open: datetime
    first: datetime  # first and last minute with data
    last: datetime
    bars: int
    # the whole session as one bar (daily / N-day charts use it for history before the loaded minutes)
    o: int = 0
    h: int = 0
    l: int = 0
    c: int = 0
    v: int = 0
    contract: str | None = None

    def as_minute(self) -> "Minute":
        return Minute(self.first, self.o, self.h, self.l, self.c, self.v, self.contract)

    @property
    def kind(self) -> Session:
        return session_kind(self.open)

    @property
    def label(self) -> str:
        return f"{self.open:%Y-%m-%d} {self.kind.value}"


@dataclass
class Candle:
    start: datetime        # bucket start; daily: open of the candle's first session
    open: int
    high: int
    low: int
    close: int
    volume: int
    first: datetime        # first and newest minute in the candle
    last: datetime
    session: datetime      # session open of the newest minute
    new_session: bool      # first candle of a session (draw a separator before it)
    roll: bool = False     # the contract month changed inside this candle
    day: date | None = None  # daily candles: date of the 日盤 part, once it has started

    @property
    def up(self) -> bool:
        return self.close >= self.open


class CandleSeries:
    """Candles of one interval, built minute by minute; the last candle may still be forming.

    `day_ordinal(session_open)`: the trading-day number of a session that starts a trading day,
    counted over all the data, so N-day candles group the same days wherever loading starts.
    Without it, trading days are counted from the first minute added.
    """

    def __init__(self, interval: int, day_ordinal: Callable[[datetime], int | None] | None = None):
        self.interval = interval
        self.candles: list[Candle] = []
        self.ma: dict[int, list[float | None]] = {p: [] for p in MA_PERIODS}
        self._prev: Minute | None = None
        self._day_ordinal = day_ordinal
        self._days = -1                 # trading days started so far (fallback ordinal)
        self._group: int | None = None  # N-day group of the newest candle

    def starts_new(self, m: Minute) -> bool:
        """Whether adding `m` would open a new candle (the current one is then complete)."""
        return self._place(m)[0]

    def _place(self, m: Minute) -> tuple[bool, datetime, datetime, bool, int | None, bool]:
        """(new candle?, candle key, session open, new session?, N-day group, starts a trading day?)"""
        sess = session_open(m.start)
        if sess is None:
            raise ValueError(f"minute outside trading hours: {m.start}")
        prev_sess = session_open(self._prev.start) if self._prev else None
        new_session = sess != prev_sess
        if is_daily(self.interval):
            # 夜盤 starts a trading day; the 日盤 after it belongs to the same day
            day_start = not self.candles or (new_session and not (
                session_kind(sess) is Session.DAY and prev_sess is not None
                and session_kind(prev_sess) is Session.NIGHT))
            group = self._group
            if day_start:
                ordinal = self._day_ordinal(sess) if self._day_ordinal else None
                group = (ordinal if ordinal is not None else self._days + 1) // (self.interval // DAILY)
            new = not self.candles or (day_start and group != self._group)
            return new, (sess if new else self.candles[-1].start), sess, new_session, group, day_start
        key = bucket_start(m.start, sess, self.interval)
        new = not self.candles or key != self.candles[-1].start
        return new, key, sess, new_session, None, False

    def add(self, m: Minute) -> None:
        new, key, sess, new_session, group, day_start = self._place(m)
        if day_start:
            self._days += 1
        self._group = group
        prev = self._prev
        roll = bool(prev and m.contract and prev.contract and m.contract != prev.contract)
        day = sess.date() if is_daily(self.interval) and session_kind(sess) is Session.DAY else None
        if new:
            self.candles.append(Candle(key, m.open, m.high, m.low, m.close, m.volume,
                                       m.start, m.start, sess, new_session, roll, day))
        else:
            c = self.candles[-1]
            c.high = max(c.high, m.high)
            c.low = min(c.low, m.low)
            c.close = m.close
            c.volume += m.volume
            c.last = m.start
            c.session = sess
            c.roll = c.roll or roll
            if day is not None and c.day is None:
                c.day = day  # the first 日盤 date in the candle
        self._prev = m
        self._update_ma()

    def _update_ma(self) -> None:
        i = len(self.candles) - 1
        for p, values in self.ma.items():
            if len(values) <= i:
                values.append(None)
            if i + 1 >= p:
                values[i] = sum(c.close for c in self.candles[i - p + 1:i + 1]) / p


def trading_day_ordinals(sessions: list[SessionInfo]) -> dict[datetime, int]:
    """Trading-day number of every session (a 日盤 after a 夜盤 shares the 夜盤's number)."""
    out: dict[datetime, int] = {}
    k, prev = -1, None
    for s in sessions:
        if not (s.kind is Session.DAY and prev is not None and prev.kind is Session.NIGHT):
            k += 1
        out[s.open] = k
        prev = s
    return out


class HistorySource(Protocol):
    def sessions(self, product: str) -> list[SessionInfo]: ...
    def minutes(self, product: str, first: datetime, last: datetime) -> list[Minute]: ...


class ReplayFeed:
    """A cursor over one product's stored minutes. Minutes after the cursor are never shown.

    `practice` blocks every backward move.
    """

    def __init__(self, store: HistorySource, product: str, interval: int = 1, practice: bool = False):
        self.store = store
        self.product = product
        self.interval = interval
        self.practice = practice
        self.sessions = store.sessions(product)
        self._opens = [s.open for s in self.sessions]
        self._day_ordinals = trading_day_ordinals(self.sessions)
        self.minutes: list[Minute] = []
        self._starts: list[datetime] = []
        self.cursor = -1               # index of the newest revealed minute
        self.start_index = -1          # session the run started at
        self._lo = self._hi = 0        # loaded sessions [lo, hi)
        self.series = CandleSeries(interval)

    # ---- choosing a start ------------------------------------------------------

    def find_session(self, when: datetime, kind: Session | None = None) -> int | None:
        """The first session opening at or after `when` that has data.

        With `kind`, only sessions of that kind count (日盤 / 夜盤): the first one at or after
        `when`, or if there is none, the last one before it (e.g. 夜盤 data only starts in 2017).
        """
        i = bisect_left(self._opens, when)
        if kind is None:
            return i if i < len(self.sessions) else None
        later = next((j for j in range(i, len(self.sessions)) if self.sessions[j].kind is kind), None)
        if later is not None:
            return later
        return next((j for j in range(min(i, len(self.sessions)) - 1, -1, -1)
                     if self.sessions[j].kind is kind), None)

    def random_session(self, rng: random.Random, kind: Session | None = None) -> int | None:
        """Any session (of `kind`, if given) with enough bars and a session before it."""
        choices = [i for i in range(1, len(self.sessions))
                   if self.sessions[i].bars >= MIN_RANDOM_BARS
                   and (kind is None or self.sessions[i].kind is kind)]
        return rng.choice(choices) if choices else None

    def start(self, index: int) -> None:
        """Reveal everything before session `index`; the next step shows its first minute."""
        self.start_index = index
        self._lo = self._align(max(0, index - HISTORY_SESSIONS))
        self._hi = min(len(self.sessions), index + AHEAD_SESSIONS)
        self.minutes = self._load(self._lo, self._hi)
        self._starts = [m.start for m in self.minutes]
        self.cursor = bisect_left(self._starts, self.sessions[index].first) - 1
        self._rebuild()

    # ---- state -------------------------------------------------------------------

    @property
    def current(self) -> Minute | None:
        return self.minutes[self.cursor] if self.cursor >= 0 else None

    @property
    def candles(self) -> list[Candle]:
        return self.series.candles

    @property
    def can_load_older(self) -> bool:
        return self._lo > 0 and not is_daily(self.interval)

    def has_next(self) -> bool:
        if self.cursor + 1 < len(self.minutes):
            return True
        self._load_ahead()
        return self.cursor + 1 < len(self.minutes)

    def session_index(self, open_: datetime) -> int | None:
        i = bisect_left(self._opens, open_)
        return i if i < len(self.sessions) and self._opens[i] == open_ else None

    # ---- moving forward ----------------------------------------------------------

    def step(self) -> bool:
        """Reveal one more 1-minute bar. False at the end of the data."""
        if not self.has_next():
            return False
        self.cursor += 1
        self.series.add(self.minutes[self.cursor])
        return True

    def step_candle(self) -> bool:
        """Reveal up to the end of the current (or next) candle of the chosen interval."""
        if not self.step():
            return False
        while self.has_next() and not self.series.starts_new(self.minutes[self.cursor + 1]):
            self.step()
        return True

    def step_session(self) -> bool:
        """Reveal up to the end of the current (or next) session."""
        if not self.step():
            return False
        sess = session_open(self.minutes[self.cursor].start)
        while self.has_next() and session_open(self.minutes[self.cursor + 1].start) == sess:
            self.step()
        return True

    def day_context(self, i: int) -> tuple[int, int]:
        """(reference, cumulative volume) for minute i: its trading day starts at the 夜盤 if the
        日盤 follows one, and the reference is the last close before that day."""
        m = self.minutes[i]
        si = self.session_index(session_open(m.start))  # type: ignore[arg-type]
        if si is None:
            return m.open, m.volume
        if self.sessions[si].kind is Session.DAY and si > 0 and self.sessions[si - 1].kind is Session.NIGHT:
            si -= 1
        j = bisect_left(self._starts, self.sessions[si].first)
        reference = self.minutes[j - 1].close if j > 0 else self.minutes[j].open
        return reference, sum(x.volume for x in self.minutes[j:i + 1])

    # ---- moving backward (not in practice) ------------------------------------------

    def seek(self, t: datetime) -> bool:
        """Show everything up to the minute at or before `t`. Not allowed in practice."""
        if self.practice or not self.minutes:
            return False
        while t < self.minutes[0].start and self.load_older():
            pass
        while t > self.minutes[-1].start and self._hi < len(self.sessions):
            self._load_ahead()
        self.cursor = max(0, bisect_right(self._starts, t) - 1)
        self._rebuild()
        return True

    def back_candle(self) -> bool:
        """Hide the newest candle. Not allowed in practice."""
        if self.practice or not self.candles:
            return False
        first = self.candles[-1].first
        if len(self.candles) == 1 and not self.load_older():
            return False
        self.cursor = bisect_left(self._starts, first) - 1
        self._rebuild()
        return True

    # ---- settings ------------------------------------------------------------------

    def set_interval(self, interval: int) -> None:
        self.interval = interval
        self._rebuild()

    def load_older(self) -> bool:
        """Prepend older sessions (for scrolling back). The cursor keeps its minute.

        Daily / N-day charts already show all history (from session summaries): nothing to load.
        """
        if not self.can_load_older:
            return False
        lo = self._align(max(0, self._lo - OLDER_CHUNK))
        older = self._load(lo, self._lo)
        self.minutes = older + self.minutes
        self._starts = [m.start for m in older] + self._starts
        self.cursor += len(older)
        self._lo = lo
        self._rebuild()
        return True

    # ---- internals -------------------------------------------------------------------

    def _align(self, lo: int) -> int:
        """Don't split a trading day: a 日盤 is loaded together with the 夜盤 before it."""
        if lo > 0 and self.sessions[lo].kind is Session.DAY and self.sessions[lo - 1].kind is Session.NIGHT:
            return lo - 1
        return lo

    def _load(self, lo: int, hi: int) -> list[Minute]:
        if lo >= hi:
            return []
        return self.store.minutes(self.product, self.sessions[lo].first, self.sessions[hi - 1].last)

    def _load_ahead(self) -> None:
        if self._hi >= len(self.sessions):
            return
        hi = min(len(self.sessions), self._hi + AHEAD_SESSIONS)
        newer = self._load(self._hi, hi)
        self.minutes.extend(newer)
        self._starts.extend(m.start for m in newer)
        self._hi = hi

    def _rebuild(self) -> None:
        self.series = CandleSeries(self.interval, self._day_ordinals.get)
        if is_daily(self.interval):
            # all sessions before the loaded minutes, one summary bar each: cheap, and enough
            # history for MA20 even on 30-day candles
            for s in self.sessions[:self._lo]:
                if s.h:
                    self.series.add(s.as_minute())
        for m in self.minutes[:self.cursor + 1]:
            self.series.add(m)
