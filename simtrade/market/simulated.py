"""Simulated market: one shared 台指 price drives TX / MTX / TMF.

Pure Python. A Qt driver (milestone 2) calls `step()` on a timer while the market
is open, or `move()` / `set_price()` from the manual control window.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime

from ..core.calendar import TradingCalendar
from ..core.contracts import PRODUCTS, price_limits
from ..core.models import Quote, Session

DEPTH_LEVELS = 5
_DELTAS = (-2, -1, 0, 1, 2)
_WEIGHTS = (5, 20, 50, 20, 5)
_BURST_PROB = 0.02


@dataclass
class MarketState:
    """Everything needed to resume the feed after a restart."""
    last: int
    reference: int     # 參考價 of the current trading day
    trading_day: date
    day_close: int     # last price seen in a day session (next trading day's reference)
    direction: int = 1  # +1: last trade lifted the ask, -1: hit the bid


class SimulatedMarket:
    def __init__(self, calendar: TradingCalendar, now: datetime, seed_price: int = 38_000,
                 rng: random.Random | None = None, state: MarketState | None = None):
        self.calendar = calendar
        self.rng = rng or random.Random()
        self.state = state or MarketState(
            last=seed_price, reference=seed_price,
            trading_day=calendar.classify(now).trading_day, day_close=seed_price,
        )
        self.volumes = {p: 0 for p in PRODUCTS}

    def limits(self) -> tuple[int, int]:
        return price_limits(self.state.reference)

    def step(self, now: datetime) -> list[Quote]:
        """Auto mode: one random-walk step."""
        if self.rng.random() < _BURST_PROB:
            delta = self.rng.choice((-1, 1)) * self.rng.randint(3, 8)
        else:
            delta = self.rng.choices(_DELTAS, _WEIGHTS)[0]
        return self.set_price(self.state.last + delta, now)

    def move(self, ticks: int, now: datetime) -> list[Quote]:
        """Manual mode: move the price by `ticks`."""
        return self.set_price(self.state.last + ticks, now)

    def reset(self, price: int, now: datetime) -> list[Quote]:
        """重設行情: restart from `price` as last, reference and day close."""
        self.state = MarketState(price, price, self.calendar.classify(now).trading_day, price)
        self.volumes = {p: 0 for p in PRODUCTS}
        return self.quotes(now)

    def set_price(self, price: int, now: datetime) -> list[Quote]:
        self.roll(now)
        up, down = self.limits()
        price = max(down, min(up, price))
        s = self.state
        if price != s.last:
            s.direction = 1 if price > s.last else -1
            s.last = price
        for p in PRODUCTS:
            self.volumes[p] += self.rng.randint(1, 20)
        if self.calendar.classify(now).session is Session.DAY:
            s.day_close = price
        return self.quotes(now)

    def quotes(self, now: datetime) -> list[Quote]:
        return [self._quote(p, now) for p in PRODUCTS]

    def _quote(self, product: str, now: datetime) -> Quote:
        s = self.state
        up, down = self.limits()
        ask1, bid1 = (s.last, s.last - 1) if s.direction > 0 else (s.last + 1, s.last)
        qty = lambda: self.rng.randint(1, 15)  # noqa: E731
        asks = tuple((ask1 + i, qty()) for i in range(DEPTH_LEVELS) if ask1 + i <= up)
        bids = tuple((bid1 - i, qty()) for i in range(DEPTH_LEVELS) if bid1 - i >= down)
        return Quote(product, s.last, s.reference, self.volumes[product], bids, asks, now)

    def roll(self, now: datetime) -> bool:
        """Start a new trading day if `now` belongs to one. True if it rolled."""
        day = self.calendar.classify(now).trading_day
        if day == self.state.trading_day:
            return False
        self.state.trading_day = day
        self.state.reference = self.state.day_close
        self.volumes = {p: 0 for p in PRODUCTS}
        return True
