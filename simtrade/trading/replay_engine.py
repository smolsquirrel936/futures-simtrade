"""TradingEngine for replay practice: prices come from stored 1-minute bars, not ticks.

Fill rules (decided with the user; see docs/dev/09-replay.md):
- The current 1-minute bar decides every NEW order:
  - limit inside [low, high] fills at the limit price;
  - limit beyond the bar (buy above high / sell below low) fills at the bar close;
  - limit on the far side rests;
  - MIT whose trigger is inside [low, high] triggers at once;
  - market orders and triggered MITs fill at the bar close.
- An MIT above the close waits for a rise to it, below the close for a fall to it.
- Resting orders are checked against each later bar: a limit fills at its price (or at the
  bar open when the bar opens through it); an MIT triggers when the bar reaches the trigger.
- An MIT set to send a limit order prices it from the trigger (the bar open when the bar
  opens through it); that limit then follows the new-order rules above against the bar.
- All products trade at the series price (the CSV only has TX).
- The contract month comes from the data. When it changes, open positions settle at the
  last close of the old month (the data switches months a day before the calendar does).
"""
from __future__ import annotations

from datetime import datetime
from typing import Mapping

from ..core.calendar import TradingCalendar
from ..core.contracts import ContractSpec, contract_code
from ..core.models import FillTag, Order, OrderType, Quote, Side
from ..market.replay import Minute
from .account import Account
from .engine import EventKind, TradingEngine, _order_price, _rises_to_trigger


class ReplayEngine(TradingEngine):
    def __init__(self, specs: Mapping[str, ContractSpec], account: Account, start: datetime):
        self.bar: Minute | None = None
        self._time = start
        self._contract: str | None = None     # last contract month seen in the data (YYYYMM)
        self._settle_price: int | None = None  # close of the bar before the current one
        super().__init__(specs, TradingCalendar(), account, clock=lambda: self._time,
                         ignore_session_hours=True)  # sessions come from the data

    # ==== driving ============================================================

    def advance(self, bar: Minute, reference: int, volume: int) -> None:
        """Move to the next revealed 1-minute bar and match resting orders against it."""
        self._settle_price = self.bar.close if self.bar else None
        self.bar = bar
        self._time = bar.start
        if bar.contract:
            self._contract = bar.contract
        self.sync()  # session expiry, and settlement if the contract month changed
        for p in self.specs:
            self.quotes[p] = Quote(p, bar.close, reference, volume, (), (), bar.start)
        self._match_bar(bar)
        self._check_risk()

    # ==== order entry: the current bar decides ================================

    def place_mit(self, product: str, side: Side, trigger: int, qty: int) -> Order:
        order = super().place_mit(product, side, trigger, qty)
        bar = self.bar
        if order.is_active and bar is not None and bar.low <= trigger <= bar.high:
            self._trigger(order, trigger)
            self._check_risk()
        return order

    # ==== internals ============================================================

    def contract_code(self, product: str) -> str:
        c = self._contract
        if c and len(c) == 6 and c.isdigit():
            return contract_code(self.specs[product], int(c[:4]), int(c[4:]))
        return super().contract_code(product)  # live bars carry no month: use the calendar

    def _opposite_best(self, product: str, side: Side) -> int | None:
        return self.bar.close if self.bar is not None else None

    def _work_limit(self, order: Order) -> None:
        """A new limit order (placed, or sent by an MIT) against the current bar."""
        bar = self.bar
        assert bar is not None  # _validate rejects before the first bar (無報價)
        price, side = _order_price(order), order.side
        if bar.low <= price <= bar.high:
            self._fill(order, price)
        elif (price - (bar.high if side is Side.BUY else bar.low)) * side.sign > 0:
            self._fill(order, bar.close)  # beyond the whole bar: like a market order
        self._check_risk()

    def _match_bar(self, bar: Minute) -> None:
        for o in sorted(self.active_orders(), key=lambda o: o.id):
            if not o.is_active:
                continue
            px = _order_price(o)
            if o.type is OrderType.MIT:
                rising = _rises_to_trigger(o)
                if bar.high >= px if rising else bar.low <= px:
                    gapped = bar.open > px if rising else bar.open < px
                    self._trigger(o, bar.open if gapped else px)
                continue
            reached = bar.low <= px if o.side is Side.BUY else bar.high >= px
            if not reached:
                continue
            if o.type is OrderType.LIMIT:
                gapped = (px - bar.open) * o.side.sign > 0  # opened through the limit: better price
                self._fill(o, bar.open if gapped else px)

    def _settle_expired_contracts(self) -> None:
        for product in self.specs:
            code = self.contract_code(product)
            lots = [l for l in self.account.lots[product] if l.contract_code != code]
            if not lots:
                continue
            price = self._settle_price if self._settle_price is not None else lots[0].price
            qty = sum(l.qty for l in lots)
            order = self._new_order(product, lots[0].side.opposite, OrderType.MARKET, qty,
                                    contract_code=lots[0].contract_code)
            order.reason = "到期結算"
            self._fill(order, price, FillTag.SETTLEMENT)
            self._emit(EventKind.MESSAGE, f"{order.contract_code} 換月結算 {qty}口 @{price:,}")
