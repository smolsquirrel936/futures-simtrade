"""TAIFEX session calendar.

日盤 08:45-13:45 on business days; trading day = that date.
夜盤 15:00-05:00 (next morning), opening on business days; trading day = next business day.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Iterable

from .models import Session

DAY_OPEN = time(8, 45)
DAY_CLOSE = time(13, 45)
NIGHT_OPEN = time(15, 0)
NIGHT_CLOSE = time(5, 0)

_ONE_DAY = timedelta(days=1)


@dataclass(frozen=True)
class SessionKey:
    trading_day: date
    session: Session


class TradingCalendar:
    def __init__(self, holidays: Iterable[date] = ()):
        self.holidays = frozenset(holidays)

    @classmethod
    def from_json(cls, path: str | Path) -> "TradingCalendar":
        """Load holidays from a JSON list of 'YYYY-MM-DD' strings. Missing file = no holidays."""
        p = Path(path)
        if not p.exists():
            return cls()
        return cls(date.fromisoformat(s) for s in json.loads(p.read_text(encoding="utf-8")))

    def is_business_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays

    def next_business_day(self, d: date) -> date:
        d += _ONE_DAY
        while not self.is_business_day(d):
            d += _ONE_DAY
        return d

    def classify(self, dt: datetime) -> SessionKey:
        """The session `dt` belongs to (or the one just ended / about to start)."""
        t, d = dt.time(), dt.date()
        if t >= NIGHT_OPEN:
            return SessionKey(self.next_business_day(d), Session.NIGHT)
        if t < NIGHT_CLOSE:
            return SessionKey(self.next_business_day(d - _ONE_DAY), Session.NIGHT)
        day = d if self.is_business_day(d) else self.next_business_day(d)
        return SessionKey(day, Session.DAY)

    def is_open(self, dt: datetime) -> bool:
        t, d = dt.time(), dt.date()
        if t >= NIGHT_OPEN:
            return self.is_business_day(d)
        if t < NIGHT_CLOSE:
            return self.is_business_day(d - _ONE_DAY)
        return self.is_business_day(d) and DAY_OPEN <= t < DAY_CLOSE
