"""Records 1-minute OHLC bars from quotes, for the report's candlestick chart."""
from __future__ import annotations

from datetime import datetime

from ..core.calendar import TradingCalendar
from ..core.models import Bar, Quote


class BarRecorder:
    """Pure Python. Feed it quotes; `take()` returns bars to persist.

    Bar volume is the change in the quote's cumulative volume during the minute.
    A drop in cumulative volume (new trading day, or a different feed) counts as 0.
    """

    def __init__(self, calendar: TradingCalendar):
        self.calendar = calendar
        self.current: dict[str, Bar] = {}
        self.finished: list[Bar] = []
        self._last_volume: dict[str, int] = {}
        # (product, start) of bars that don't cover their whole minute: the first bar after
        # starting / reset(), and the bars still forming when reset() is called
        self._partial: set[tuple[str, datetime]] = set()

    def on_quote(self, q: Quote) -> None:
        start = q.time.replace(second=0, microsecond=0)
        prev = self._last_volume.get(q.product)
        traded = max(0, q.volume - prev) if prev is not None else 0
        self._last_volume[q.product] = q.volume

        bar = self.current.get(q.product)
        if bar is None or bar.start != start:
            if bar is not None:
                self.finished.append(bar)
            if prev is None:
                self._partial.add((q.product, start))
            key = self.calendar.classify(start)
            self.current[q.product] = Bar(q.product, start, key.trading_day, key.session,
                                          q.last, q.last, q.last, q.last, traded)
            return
        bar.high = max(bar.high, q.last)
        bar.low = min(bar.low, q.last)
        bar.close = q.last
        bar.volume += traded

    def take(self) -> list[Bar]:
        """Finished bars plus the bars still forming (saved again later as they grow)."""
        return [b for b, _ in self.take_flagged()]

    def take_flagged(self) -> list[tuple[Bar, bool]]:
        """Like take(), with whether each bar is partial (doesn't cover its whole minute)."""
        out = [(b, (b.product, b.start) in self._partial)
               for b in self.finished + list(self.current.values())]
        for b in self.finished:
            self._partial.discard((b.product, b.start))
        self.finished = []
        return out

    def reset(self) -> None:
        """Close the forming bars, e.g. when the price source changes or the app closes."""
        for b in self.current.values():
            self._partial.add((b.product, b.start))
        self.finished.extend(self.current.values())
        self.current.clear()
        self._last_volume.clear()
