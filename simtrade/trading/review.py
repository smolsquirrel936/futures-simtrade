"""Review: the account, order lines and fill marks as they were at a given time.

Pure Python. Everything is rebuilt from the records, so stepping backward works too.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable, Mapping

from ..core.contracts import ContractSpec
from ..core.models import CashFlow, ClosedTrade, Fill, Order, OrderStatus, OrderType
from .account import Account


@dataclass
class Records:
    """One account's history. `products`: only these are drawn on the chart (None = all)."""
    orders: list[Order]
    fills: list[Fill]
    flows: list[CashFlow]
    products: set[str] | None = None

    def shows(self, product: str) -> bool:
        return self.products is None or product in self.products

    def event_times(self) -> list[datetime]:
        """Order placed / ended and fill times, sorted, for 上一筆 / 下一筆 navigation."""
        times = {f.time for f in self.fills if self.shows(f.product)}
        for o in self.orders:
            if self.shows(o.product) and o.status is not OrderStatus.REJECTED:
                times.add(o.time)
                if o.end_time is not None:
                    times.add(o.end_time)
        return sorted(times)


@dataclass
class OrderLine:
    order: Order
    price: int
    start: datetime
    end: datetime | None  # None: still active at the review time

    @property
    def buy(self) -> bool:
        return self.order.side.sign > 0

    @property
    def mit(self) -> bool:
        return self.order.type is OrderType.MIT


@dataclass
class ReviewState:
    account: Account
    lines: list[OrderLine] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)          # drawn fills
    trades: list[ClosedTrade] = field(default_factory=list)  # all closed trades so far


def replay_account(specs: Mapping[str, ContractSpec], fills: Iterable[Fill],
                   flows: Iterable[CashFlow]) -> Account:
    """An Account rebuilt from fills and cash flows, in time order (flows first on ties)."""
    account = Account(specs)
    events = sorted([(c.time, 0, c.id, c) for c in flows] + [(f.time, 1, f.id, f) for f in fills],
                    key=lambda e: e[:3])
    for *_, item in events:
        if isinstance(item, CashFlow):
            if item.kind == "重置":  # account reset drops all positions
                for lots in account.lots.values():
                    lots.clear()
            account._record_flow(item.kind, item.amount, item.time)
        else:
            account.apply_fill(order_id=item.order_id, product=item.product,
                               contract_code=item.contract_code, side=item.side, price=item.price,
                               qty=item.qty, time=item.time, trading_day=item.trading_day,
                               session=item.session, tag=item.tag)
    return account


def review_at(records: Records, specs: Mapping[str, ContractSpec], until: datetime) -> ReviewState:
    """State with every event strictly before `until` (the end of the newest revealed minute)."""
    fills = [f for f in records.fills if f.time < until]
    account = replay_account(specs, fills, [c for c in records.flows if c.time < until])
    lines = []
    for o in records.orders:
        if o.type is OrderType.MARKET or o.status is OrderStatus.REJECTED or o.time >= until:
            continue
        if not records.shows(o.product):
            continue
        price = o.trigger_price if o.type is OrderType.MIT else o.price
        if price is None:
            continue
        end = o.end_time if o.end_time is not None and o.end_time < until else None
        if end is not None and _minute(end) == _minute(o.time):
            continue  # ended in the minute it was placed (e.g. filled at once): the fill mark shows it
        lines.append(OrderLine(o, price, o.time, end))
    return ReviewState(account, lines, [f for f in fills if records.shows(f.product)],
                       list(account.closed_trades))


def _minute(t: datetime) -> datetime:
    return t.replace(second=0, microsecond=0)
