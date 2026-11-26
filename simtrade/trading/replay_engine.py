"""TradingEngine for replay practice: prices come from stored 1-minute bars, not ticks.

Fill rules (decided with the user; see docs/dev/09-replay.md):
- The current 1-minute bar decides every NEW order:
  - limit inside [low, high] fills at the limit price;
  - limit beyond the bar (buy above high / sell below low) fills at the bar close;
  - limit on the far side rests;
  - MIT whose trigger is inside [low, high] triggers at once;
  - market orders and triggered MITs fill at the bar close.
- Resting orders are checked against each later bar: a limit fills at its price (or at the
  bar open when the bar opens through it); an MIT triggers when the bar reaches the trigger.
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
from .engine import EventKind, TradingEngine, _order_price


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

    def place_limit(self, product: str, side: Side, price: int, qty: int) -> Order:
        self.sync()
        order = self._new_order(product, side, OrderType.LIMIT, qty, price=price)
        reason = self._validate(order, price)
        if not reason and not self._margin_ok(product, side, qty):
            reason = "保證金不足"
        if reason:
            return self._reject(order, reason)
        self._accept(order, f"委託 {self._describe(order)} 限價 {price:,} {qty}口")
        bar = self.bar
        assert bar is not None  # _validate rejects before the first bar (無報價)
        if bar.low <= price <= bar.high:
            self._fill(order, price)
        elif (price - (bar.high if side is Side.BUY else bar.low)) * side.sign > 0:
            self._fill(order, bar.close)  # beyond the whole bar: like a market order
        self._check_risk()
        return order

    def place_mit(self, product: str, side: Side, trigger: int, qty: int) -> Order:
        order = super().place_mit(product, side, trigger, qty)
        bar = self.bar
        if order.is_active and bar is not None and bar.low <= trigger <= bar.high:
            self._trigger(order)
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

    def _match_bar(self, bar: Minute) -> None:
        for o in sorted(self.active_orders(), key=lambda o: o.id):
            if not o.is_active:
                continue
            px = _order_price(o)
            reached = bar.low <= px if o.side is Side.BUY else bar.high >= px
            if not reached:
                continue
            if o.type is OrderType.MIT:
                self._trigger(o)
            elif o.type is OrderType.LIMIT:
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
