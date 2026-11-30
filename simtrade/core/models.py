"""Core data types shared by the engine, account, feed and (later) UI/storage.

All datetimes are naive local time (Asia/Taipei).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum


class Side(Enum):
    BUY = "買"
    SELL = "賣"

    @property
    def sign(self) -> int:
        return 1 if self is Side.BUY else -1

    @property
    def opposite(self) -> "Side":
        return Side.SELL if self is Side.BUY else Side.BUY


class OrderType(Enum):
    MARKET = "市價"
    LIMIT = "限價"
    MIT = "觸價"


class OrderStatus(Enum):
    WORKING = "委託中"
    FILLED = "全部成交"
    CANCELLED = "已刪單"
    SESSION_CANCELLED = "收盤取消"
    REJECTED = "已拒絕"
    PENDING = "等待觸價"
    TRIGGERED = "已觸發"
    EXPIRED = "到期"
    TRIGGER_FAILED = "觸發失敗"


ACTIVE_STATUSES = frozenset({OrderStatus.WORKING, OrderStatus.PENDING})


class Session(Enum):
    DAY = "日盤"
    NIGHT = "夜盤"


class FillTag(Enum):
    NORMAL = "一般"
    SETTLEMENT = "結算"
    FORCED = "強平"


@dataclass
class Order:
    id: int
    product: str
    contract_code: str
    side: Side
    type: OrderType
    qty: int
    time: datetime
    trading_day: date
    session: Session
    price: int | None = None          # limit price
    trigger_price: int | None = None  # MIT trigger
    trigger_rising: bool | None = None  # MIT: True fires when last >= trigger, False when <=
                                       # (None: saved before both directions existed)
    status: OrderStatus = OrderStatus.WORKING
    filled_qty: int = 0
    parent_id: int | None = None      # order sent by a triggered MIT
    reason: str = ""                  # rejection / cancel reason
    end_time: datetime | None = None  # when it stopped being active (filled, cancelled, expired, ...)

    @property
    def remaining(self) -> int:
        return self.qty - self.filled_qty

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES


@dataclass
class Fill:
    id: int
    order_id: int
    time: datetime
    trading_day: date
    session: Session
    product: str
    contract_code: str
    side: Side
    price: int
    qty: int
    open_qty: int
    close_qty: int
    commission: int
    tax: int
    tag: FillTag = FillTag.NORMAL


@dataclass
class Lot:
    """An open position lot, matched FIFO when closing."""
    id: int
    product: str
    contract_code: str
    side: Side
    qty: int
    price: int
    open_fill_id: int
    open_time: datetime
    open_commission: int  # per contract, paid on opening
    open_tax: int         # per contract, paid on opening


@dataclass
class ClosedTrade:
    id: int
    product: str
    contract_code: str
    side: Side            # direction of the original position
    qty: int
    open_fill_id: int
    close_fill_id: int
    open_time: datetime
    close_time: datetime
    open_price: int
    close_price: int
    points: int           # signed in the position's favour
    gross: int
    commission: int       # open + close
    tax: int              # open + close
    net: int
    trading_day: date     # of the closing fill
    session: Session      # of the closing fill
    tag: FillTag          # tag of the closing fill


@dataclass
class CashFlow:
    id: int
    time: datetime
    kind: str             # 初始 / 入金 / 出金 / 重置
    amount: int
    balance_after: int


@dataclass
class Bar:
    """One 1-minute OHLC bar recorded from the live feed."""
    product: str
    start: datetime       # minute the bar covers, seconds = 0
    trading_day: date
    session: Session
    open: int
    high: int
    low: int
    close: int
    volume: int           # contracts traded during the minute


@dataclass(frozen=True)
class Quote:
    product: str
    last: int
    reference: int
    volume: int
    bids: tuple[tuple[int, int], ...]  # (price, qty), best first
    asks: tuple[tuple[int, int], ...]
    time: datetime

    @property
    def best_bid(self) -> int | None:
        return self.bids[0][0] if self.bids else None

    @property
    def best_ask(self) -> int | None:
        return self.asks[0][0] if self.asks else None
