"""Qt market data sources. The rest of the app only depends on MarketDataSource."""
from __future__ import annotations

import random
from datetime import datetime
from typing import Callable

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from ..core.models import Quote
from .simulated import SimulatedMarket


class MarketDataSource(QObject):
    """Emits lists of Quote objects. A real broker feed subclasses this."""
    quotes_updated = pyqtSignal(list)
    status_changed = pyqtSignal(str, bool)  # text, healthy

    name = ""
    status = ""
    healthy = True

    def start(self) -> None:
        raise NotImplementedError

    def stop(self, wait: bool = False) -> None:
        raise NotImplementedError

    def current(self) -> list[Quote]:
        """Latest quotes for all products (used at startup and after a day roll)."""
        raise NotImplementedError

    def check_roll(self) -> None:
        """Called every second; a source that manages trading days overrides it."""

    def _set_status(self, text: str, healthy: bool) -> None:
        self.status, self.healthy = text, healthy
        self.status_changed.emit(text, healthy)


class SimulatedSource(MarketDataSource):
    AUTO, MANUAL = "auto", "manual"
    name = "模擬行情"
    status = "模擬行情"

    def __init__(self, market: SimulatedMarket, is_open: Callable[[], bool],
                 clock: Callable[[], datetime] = datetime.now, mode: str = AUTO):
        super().__init__()
        self.market = market
        self.is_open = is_open
        self.clock = clock
        self.mode = mode
        self._rng = random.Random()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        self._schedule()

    def stop(self, wait: bool = False) -> None:
        self._timer.stop()

    def current(self) -> list[Quote]:
        self.market.roll(self.clock())
        return self.market.quotes(self.clock())

    def check_roll(self) -> None:
        """Called periodically: publish new reference/limits when a trading day starts."""
        if self.market.roll(self.clock()):
            self.quotes_updated.emit(self.market.quotes(self.clock()))

    def move(self, ticks: int) -> bool:
        if not self.is_open():
            return False
        self.quotes_updated.emit(self.market.move(ticks, self.clock()))
        return True

    def set_price(self, price: int) -> bool:
        if not self.is_open():
            return False
        self.quotes_updated.emit(self.market.set_price(price, self.clock()))
        return True

    def reset(self, price: int) -> None:
        self.quotes_updated.emit(self.market.reset(price, self.clock()))

    def _tick(self) -> None:
        if self.mode == self.AUTO and self.is_open():
            self.quotes_updated.emit(self.market.step(self.clock()))
        self._schedule()

    def _schedule(self) -> None:
        self._timer.start(self._rng.randint(100, 500))
