"""Simulated exchange: order entry, matching, MIT triggers, session expiry,
settlement roll, margin checks and forced liquidation.

Every public method first calls `sync()`, which applies time-based rules
(session end, contract expiry). The UI should also call `sync()` on a timer.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from itertools import count
from typing import Any, Callable, Mapping

from ..core.calendar import SessionKey, TradingCalendar
from ..core.contracts import ContractSpec, near_contract_code, price_limits
from ..core.models import FillTag, Order, OrderStatus, OrderType, Quote, Side
from .account import Account

FORCED_LIQUIDATION_RATIO = 0.25


class EventKind(Enum):
    ORDER = "委託"
    FILL = "成交"
    TRADE = "平倉"
    MESSAGE = "訊息"
    MARGIN_CALL = "追繳"
    FORCED_LIQUIDATION = "強制平倉"
    ACCOUNT = "帳戶"


@dataclass
class Event:
    kind: EventKind
    message: str
    time: datetime
    payload: Any = None


class TradingEngine:
    def __init__(self, specs: Mapping[str, ContractSpec], calendar: TradingCalendar,
                 account: Account, clock: Callable[[], datetime] = datetime.now,
                 ignore_session_hours: bool = False):
        self.specs = specs
        self.calendar = calendar
        self.account = account
        self.clock = clock
        self.ignore_session_hours = ignore_session_hours
        self.orders: dict[int, Order] = {}
        self.quotes: dict[str, Quote] = {}
        self.events: list[Event] = []
        self.listeners: list[Callable[[Event], None]] = []
        self.margin_call = False
        # 觸價下單設定: None sends a market order on trigger; N sends a limit order at the
        # price then ± N ticks (buy higher, sell lower). Set from AppSettings.mit_limit_ticks.
        self.mit_limit_ticks: int | None = None
        self._order_ids = count(1)

    def restore(self, orders: list[Order]) -> None:
        """Load persisted orders; stale ones expire on the next sync()."""
        self.orders = {o.id: o for o in orders}
        self._order_ids = count(max(self.orders, default=0) + 1)

    # ==== queries ==============================================================

    def contract_code(self, product: str) -> str:
        return near_contract_code(self.specs[product], self.clock(), self.calendar)

    def is_open(self) -> bool:
        return self.ignore_session_hours or self.calendar.is_open(self.clock())

    def active_orders(self, product: str | None = None, side: Side | None = None,
                      type: OrderType | None = None) -> list[Order]:
        return [o for o in self.orders.values() if o.is_active
                and (product is None or o.product == product)
                and (side is None or o.side is side)
                and (type is None or o.type is type)]

    def qty_by_price(self, product: str, side: Side, type: OrderType) -> dict[int, int]:
        """Ladder column data: total remaining qty per price (limit) or trigger (MIT)."""
        out: dict[int, int] = {}
        for o in self.active_orders(product, side, type):
            px = _order_price(o)
            out[px] = out.get(px, 0) + o.remaining
        return out

    def lasts(self) -> dict[str, int]:
        return {p: q.last for p, q in self.quotes.items()}

    def equity(self) -> int:
        return self.account.equity(self.lasts())

    def required_margin(self, extra: tuple[str, Side, int] | None = None) -> int:
        """Original margin for the worst case of positions plus working limit orders.

        Per product: max(|pos + working buys|, |pos - working sells|) contracts.
        Closing orders therefore never increase the requirement.
        """
        total = 0
        for p, spec in self.specs.items():
            pos = self.account.position(p)
            wb = sum(o.remaining for o in self.active_orders(p, Side.BUY, OrderType.LIMIT))
            ws = sum(o.remaining for o in self.active_orders(p, Side.SELL, OrderType.LIMIT))
            if extra and extra[0] == p:
                if extra[1] is Side.BUY:
                    wb += extra[2]
                else:
                    ws += extra[2]
            total += spec.original_margin * max(abs(pos + wb), abs(pos - ws))
        return total

    def available_margin(self) -> int:
        return self.equity() - self.required_margin()

    def risk_ratio(self) -> float | None:
        """風險指標 = 權益數 / 未平倉原始保證金. None when flat."""
        pm = self.account.position_margin()
        return self.equity() / pm if pm else None

    # ==== time ================================================================

    def sync(self) -> None:
        now = self.clock()
        self._expire_orders(now)
        self._settle_expired_contracts()

    # ==== order entry =========================================================

    def place_market(self, product: str, side: Side, qty: int) -> Order:
        self.sync()
        order = self._new_order(product, side, OrderType.MARKET, qty)
        reason = self._validate(order)
        price = self._opposite_best(product, side)
        if reason:
            return self._reject(order, reason)
        if price is None:
            return self._reject(order, "無對手報價")
        if not self._margin_ok(product, side, qty):
            return self._reject(order, "保證金不足")
        self._fill(order, price)
        self._check_risk()
        return order

    def place_limit(self, product: str, side: Side, price: int, qty: int) -> Order:
        self.sync()
        order = self._new_order(product, side, OrderType.LIMIT, qty, price=price)
        reason = self._validate(order, price)
        if not reason and not self._margin_ok(product, side, qty):
            reason = "保證金不足"
        if reason:
            return self._reject(order, reason)
        self._accept(order, f"委託 {self._describe(order)} 限價 {price:,} {qty}口")
        self._work_limit(order)
        return order

    def place_mit(self, product: str, side: Side, trigger: int, qty: int) -> Order:
        """A touch order: waits until the price reaches `trigger`, from either side.

        Above the last price it fires when the price rises to it, below when it falls to it,
        for buys and sells alike (like the broker's 觸價單). On trigger it sends a market
        order, or a limit order when `mit_limit_ticks` is set.
        """
        self.sync()
        order = self._new_order(product, side, OrderType.MIT, qty, trigger=trigger)
        order.status = OrderStatus.PENDING
        reason = self._validate(order, trigger)
        if not reason:
            last = self.quotes[product].last
            if trigger == last:
                reason = "觸價不可等於成交價"
            order.trigger_rising = trigger > last
        # No margin check here: a waiting MIT uses no margin. It is checked when it triggers.
        if reason:
            return self._reject(order, reason)
        self._accept(order, f"觸價單 {self._describe(order)} 觸價 {trigger:,} {qty}口")
        return order

    def cancel(self, product: str, side: Side, type: OrderType, price: int | None = None,
               reason: str = "") -> int:
        """Cancel active orders of one product/side/type, optionally only at one price."""
        self.sync()
        targets = [o for o in self.active_orders(product, side, type)
                   if price is None or price == _order_price(o)]
        for o in targets:
            self._end(o, OrderStatus.CANCELLED, reason)
            self._emit(EventKind.ORDER, f"刪單 {self._describe(o)}", o)
        if targets:
            self._emit(EventKind.MESSAGE, f"已刪除 {len(targets)} 筆{type.value}委託")
        return len(targets)

    def cancel_all(self, reason: str) -> int:
        """Cancel every active order and MIT on every product."""
        targets = self.active_orders()
        for o in targets:
            self._end(o, OrderStatus.CANCELLED, reason)
            self._emit(EventKind.ORDER, f"刪單 {self._describe(o)}", o)
        return len(targets)

    # ==== market data =========================================================

    def update_quote(self, quote: Quote) -> None:
        self.sync()
        self.quotes[quote.product] = quote
        self._match(quote)
        self._check_risk()

    # ==== account =============================================================

    def deposit(self, amount: int) -> bool:
        if amount <= 0:
            self._emit(EventKind.MESSAGE, "金額錯誤")
            return False
        self.account.deposit(amount, self.clock())
        self._emit(EventKind.ACCOUNT, f"入金 {amount:,}")
        self._check_risk()
        return True

    def withdraw(self, amount: int) -> bool:
        if amount <= 0 or amount > self.available_margin():
            self._emit(EventKind.MESSAGE, "出金失敗：可用保證金不足" if amount > 0 else "金額錯誤")
            return False
        self.account.withdraw(amount, self.clock())
        self._emit(EventKind.ACCOUNT, f"出金 {amount:,}")
        return True

    def reset(self, balance: int) -> None:
        self.cancel_all("帳戶重置")
        self.orders.clear()  # start over: the old orders go with the rest of the history
        self.account.reset(balance, self.clock())
        self.margin_call = False
        self._emit(EventKind.ACCOUNT, f"帳戶重置，餘額 {balance:,}")

    # ==== internals ===========================================================

    def _new_order(self, product: str, side: Side, type: OrderType, qty: int, *,
                   price: int | None = None, trigger: int | None = None,
                   parent_id: int | None = None, contract_code: str | None = None) -> Order:
        now = self.clock()
        key = self.calendar.classify(now)
        order = Order(
            id=next(self._order_ids), product=product,
            contract_code=contract_code or self.contract_code(product),
            side=side, type=type, qty=qty, time=now,
            trading_day=key.trading_day, session=key.session,
            price=price, trigger_price=trigger, parent_id=parent_id,
        )
        # Not registered in self.orders yet: margin checks must not count it twice.
        # It is registered when accepted (_accept), filled (_fill) or rejected (_reject).
        return order

    def _accept(self, order: Order, message: str) -> None:
        self.orders[order.id] = order
        self._emit(EventKind.ORDER, message, order)

    def _validate(self, order: Order, price: int | None = None) -> str | None:
        if order.qty <= 0:
            return "數量錯誤"
        if not self.is_open():
            return "非交易時段"
        quote = self.quotes.get(order.product)
        if quote is None:
            return "無報價"
        if price is not None:
            up, down = price_limits(quote.reference)
            if not down <= price <= up:
                return "超出漲跌停"
        return None

    def _reject(self, order: Order, reason: str) -> Order:
        self.orders[order.id] = order
        self._end(order, OrderStatus.REJECTED, reason)
        self._emit(EventKind.ORDER, f"拒絕：{reason}", order)
        return order

    def _opposite_best(self, product: str, side: Side) -> int | None:
        q = self.quotes.get(product)
        if q is None:
            return None
        return q.best_ask if side is Side.BUY else q.best_bid

    def _margin_ok(self, product: str, side: Side, qty: int) -> bool:
        before = self.required_margin()
        after = self.required_margin((product, side, qty))
        return after <= before or after <= self.equity()

    def _fill(self, order: Order, price: int, tag: FillTag = FillTag.NORMAL) -> None:
        self.orders[order.id] = order
        now = self.clock()
        key = self.calendar.classify(now)
        qty = order.remaining
        fill, trades = self.account.apply_fill(
            order_id=order.id, product=order.product, contract_code=order.contract_code,
            side=order.side, price=price, qty=qty, time=now,
            trading_day=key.trading_day, session=key.session, tag=tag,
        )
        order.filled_qty += qty
        self._end(order, OrderStatus.FILLED)
        self._emit(EventKind.FILL, f"成交 {self._describe(order)} {qty}口 @{price:,}", fill)
        for t in trades:
            self._emit(EventKind.TRADE, f"平倉 {t.contract_code} {t.qty}口 損益 {t.net:+,}", t)

    def _match(self, quote: Quote) -> None:
        for o in sorted(self.active_orders(quote.product), key=lambda o: o.id):
            if not o.is_active:  # may have changed earlier in this loop
                continue
            px = _order_price(o)
            if o.type is OrderType.MIT:
                if quote.last >= px if _rises_to_trigger(o) else quote.last <= px:
                    self._trigger(o, quote.last)
            elif o.type is OrderType.LIMIT:
                best = self._opposite_best(o.product, o.side)
                if best is not None and (best - px) * o.side.sign <= 0:
                    self._fill(o, px)

    def _work_limit(self, order: Order) -> None:
        """A newly accepted limit order: fill it now if marketable, otherwise it rests."""
        best = self._opposite_best(order.product, order.side)
        if best is not None and (best - _order_price(order)) * order.side.sign <= 0:
            self._fill(order, best)
            self._check_risk()

    def _trigger(self, mit: Order, now_price: int) -> None:
        """Send the MIT's order. `now_price` is the 現價 a limit order is priced from."""
        self._end(mit, OrderStatus.TRIGGERED)
        self._emit(EventKind.ORDER, f"觸價觸發 {self._describe(mit)} 觸價 {_order_price(mit):,}", mit)
        ok = self._margin_ok(mit.product, mit.side, mit.qty)
        ticks = self.mit_limit_ticks
        if ticks is None:
            child = self._new_order(mit.product, mit.side, OrderType.MARKET, mit.qty,
                                    parent_id=mit.id, contract_code=mit.contract_code)
            price = self._opposite_best(mit.product, mit.side)
            if price is not None and ok:
                self._fill(child, price)
                return
            reason = "無對手報價" if price is None else "保證金不足"
        else:
            spec, quote = self.specs[mit.product], self.quotes[mit.product]
            up, down = price_limits(quote.reference)
            price = min(max(now_price + ticks * spec.tick * mit.side.sign, down), up)
            child = self._new_order(mit.product, mit.side, OrderType.LIMIT, mit.qty, price=price,
                                    parent_id=mit.id, contract_code=mit.contract_code)
            if ok:
                self._accept(child, f"觸價送出 {self._describe(child)} 限價 {price:,} {mit.qty}口")
                self._work_limit(child)
                return
            reason = "保證金不足"
        self._end(mit, OrderStatus.TRIGGER_FAILED, reason)
        self._reject(child, reason)
        self._emit(EventKind.ORDER, f"觸價單觸發失敗 {self._describe(mit)} 觸價 {_order_price(mit):,}：{mit.reason}", mit)

    def _expire_orders(self, now: datetime) -> None:
        """ROD limits and MITs live for one session; also drop orders on an expired contract."""
        open_ = self.ignore_session_hours or self.calendar.is_open(now)
        key = self.calendar.classify(now)
        expired = 0
        for o in self.active_orders():
            stale_contract = o.contract_code != self.contract_code(o.product)
            if open_ and SessionKey(o.trading_day, o.session) == key and not stale_contract:
                continue
            self._end(o, OrderStatus.EXPIRED if o.type is OrderType.MIT else OrderStatus.SESSION_CANCELLED,
                      "合約到期" if stale_contract else "收盤")
            self._emit(EventKind.ORDER, f"{o.status.value} {self._describe(o)}", o)
            expired += 1
        if expired:
            self._emit(EventKind.MESSAGE, f"收盤：{expired} 筆委託已失效")

    def _settle_expired_contracts(self) -> None:
        for product in self.specs:
            code = self.contract_code(product)
            lots = [l for l in self.account.lots[product] if l.contract_code != code]
            if not lots:
                continue
            q = self.quotes.get(product)
            price = q.last if q else lots[0].price
            qty = sum(l.qty for l in lots)
            order = self._new_order(product, lots[0].side.opposite, OrderType.MARKET, qty,
                                    contract_code=lots[0].contract_code)
            order.reason = "到期結算"
            self._fill(order, price, FillTag.SETTLEMENT)
            self._emit(EventKind.MESSAGE, f"{order.contract_code} 到期結算 {qty}口 @{price:,}")

    def _check_risk(self) -> None:
        pm = self.account.position_margin()
        if pm == 0:
            self._set_margin_call(False)
            return
        equity = self.equity()
        if equity / pm < FORCED_LIQUIDATION_RATIO:
            self._force_liquidate(equity / pm)
            return
        self._set_margin_call(equity < self.account.position_margin(maintenance=True))

    def _set_margin_call(self, value: bool) -> None:
        if value != self.margin_call:
            self.margin_call = value
            self._emit(EventKind.MARGIN_CALL, "追繳警示：權益數低於維持保證金" if value else "追繳解除", value)

    def _force_liquidate(self, ratio: float) -> None:
        self._emit(EventKind.FORCED_LIQUIDATION, f"風險指標 {ratio:.1%} 低於 25%，強制平倉", ratio)
        self.cancel_all("強制平倉")
        for product in self.specs:
            pos = self.account.position(product)
            if pos == 0:
                continue
            side = Side.SELL if pos > 0 else Side.BUY
            order = self._new_order(product, side, OrderType.MARKET, abs(pos),
                                    contract_code=self.account.lots[product][0].contract_code)
            order.reason = "強制平倉"
            price = self._opposite_best(product, side) or self.quotes[product].last
            self._fill(order, price, FillTag.FORCED)
        self._set_margin_call(False)

    def _end(self, o: Order, status: OrderStatus, reason: str | None = None) -> None:
        """Move an order to a final status and record when it happened."""
        o.status = status
        o.end_time = self.clock()
        if reason is not None:
            o.reason = reason

    def _describe(self, o: Order) -> str:
        return f"{o.side.value} {o.contract_code}"

    def _emit(self, kind: EventKind, message: str, payload: Any = None) -> None:
        event = Event(kind, message, self.clock(), payload)
        self.events.append(event)
        for listener in self.listeners:
            listener(event)


def _rises_to_trigger(o: Order) -> bool:
    """True when an MIT waits for the price to rise to its trigger, False when to fall."""
    if o.trigger_rising is not None:
        return bool(o.trigger_rising)  # stored as 0/1 in the database
    return o.side is Side.SELL  # saved before both directions: buy below, sell above


def _order_price(o: Order) -> int:
    """The ladder price of an active limit/MIT order."""
    px = o.trigger_price if o.type is OrderType.MIT else o.price
    assert px is not None, f"order {o.id} has no price"
    return px
