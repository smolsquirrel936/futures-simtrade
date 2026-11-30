"""Cash, FIFO position lots and P&L. Knows nothing about orders or sessions."""
from __future__ import annotations

from datetime import date, datetime
from itertools import count
from typing import Mapping

from ..core.contracts import ContractSpec
from ..core.models import CashFlow, ClosedTrade, Fill, FillTag, Lot, Session, Side


class Account:
    def __init__(self, specs: Mapping[str, ContractSpec], initial_balance: int | None = None,
                 now: datetime | None = None):
        # `specs` is shared with the engine, so edits in 設定 apply immediately.
        self.specs = specs
        self.cash = 0  # 帳戶餘額: deposits - withdrawals + realized gross P&L - fees
        self.lots: dict[str, list[Lot]] = {p: [] for p in specs}
        self.fills: list[Fill] = []
        self.closed_trades: list[ClosedTrade] = []
        self.cash_flows: list[CashFlow] = []
        self._fill_ids = count(1)
        self._lot_ids = count(1)
        self._trade_ids = count(1)
        self._flow_ids = count(1)
        if initial_balance is not None:
            self._record_flow("初始", initial_balance, now or datetime.now())

    def restore(self, fills: list[Fill], trades: list[ClosedTrade], flows: list[CashFlow],
                lots: list[Lot]) -> None:
        """Load persisted history. Cash is derived, so it can never drift from the records."""
        self.fills, self.closed_trades, self.cash_flows = list(fills), list(trades), list(flows)
        self.lots = {p: [] for p in self.specs}
        for lot in sorted(lots, key=lambda l: l.id):
            self.lots.setdefault(lot.product, []).append(lot)
        self.cash = (sum(f.amount for f in flows) + sum(t.gross for t in trades)
                     - sum(f.commission + f.tax for f in fills))
        next_id = lambda items: count(max((i.id for i in items), default=0) + 1)  # noqa: E731
        self._fill_ids, self._lot_ids = next_id(fills), next_id(lots)
        self._trade_ids, self._flow_ids = next_id(trades), next_id(flows)

    # ---- queries -------------------------------------------------------------

    def position(self, product: str) -> int:
        """Signed net position (+ long, - short)."""
        return sum(lot.side.sign * lot.qty for lot in self.lots[product])

    def avg_price(self, product: str) -> float | None:
        lots = self.lots[product]
        qty = sum(lot.qty for lot in lots)
        return sum(lot.price * lot.qty for lot in lots) / qty if qty else None

    def unrealized(self, product: str, last: int | None) -> int:
        if last is None:
            return 0
        mult = self.specs[product].multiplier
        return sum((last - lot.price) * lot.side.sign * mult * lot.qty for lot in self.lots[product])

    def equity(self, lasts: Mapping[str, int]) -> int:
        """權益數 = 帳戶餘額 + 未平倉損益."""
        return self.cash + sum(self.unrealized(p, lasts.get(p)) for p in self.lots)

    def position_margin(self, maintenance: bool = False) -> int:
        total = 0
        for p, spec in self.specs.items():
            per = spec.maintenance_margin if maintenance else spec.original_margin
            total += per * abs(self.position(p))
        return total

    def realized(self, trading_day: date) -> int:
        return sum(t.net for t in self.closed_trades if t.trading_day == trading_day)

    # ---- mutations -----------------------------------------------------------

    def apply_fill(self, *, order_id: int, product: str, contract_code: str, side: Side,
                   price: int, qty: int, time: datetime, trading_day: date, session: Session,
                   tag: FillTag = FillTag.NORMAL) -> tuple[Fill, list[ClosedTrade]]:
        """自動開平: offset the opposite position FIFO, open the remainder."""
        spec = self.specs[product]
        commission, tax = spec.commission, spec.tax(price)
        fill_id = next(self._fill_ids)
        lots = self.lots[product]
        trades: list[ClosedTrade] = []

        to_close = qty
        while to_close and lots and lots[0].side is not side:
            lot = lots[0]
            q = min(to_close, lot.qty)
            points = (price - lot.price) * lot.side.sign
            gross = points * spec.multiplier * q
            trade_comm = q * (lot.open_commission + commission)
            trade_tax = q * (lot.open_tax + tax)
            trades.append(ClosedTrade(
                id=next(self._trade_ids), product=product, contract_code=lot.contract_code,
                side=lot.side, qty=q, open_fill_id=lot.open_fill_id, close_fill_id=fill_id,
                open_time=lot.open_time, close_time=time, open_price=lot.price, close_price=price,
                points=points, gross=gross, commission=trade_comm, tax=trade_tax,
                net=gross - trade_comm - trade_tax, trading_day=trading_day, session=session, tag=tag,
            ))
            self.cash += gross
            lot.qty -= q
            to_close -= q
            if lot.qty == 0:
                lots.pop(0)

        close_qty = qty - to_close
        if to_close:
            lots.append(Lot(
                id=next(self._lot_ids), product=product, contract_code=contract_code, side=side,
                qty=to_close, price=price, open_fill_id=fill_id, open_time=time,
                open_commission=commission, open_tax=tax,
            ))

        self.cash -= qty * (commission + tax)
        fill = Fill(
            id=fill_id, order_id=order_id, time=time, trading_day=trading_day, session=session,
            product=product, contract_code=contract_code, side=side, price=price, qty=qty,
            open_qty=to_close, close_qty=close_qty, commission=qty * commission, tax=qty * tax, tag=tag,
        )
        self.fills.append(fill)
        self.closed_trades.extend(trades)
        return fill, trades

    def deposit(self, amount: int, now: datetime) -> None:
        self._record_flow("入金", amount, now)

    def withdraw(self, amount: int, now: datetime) -> None:
        self._record_flow("出金", -amount, now)

    def reset(self, balance: int, now: datetime) -> None:
        """Start over: drop all positions and history (fills, trades, flows), set a new balance.

        Ids keep counting up, so nothing reuses the id of a deleted record.
        """
        for lots in self.lots.values():
            lots.clear()
        self.fills.clear()
        self.closed_trades.clear()
        self.cash_flows.clear()
        self.cash = 0
        self._record_flow("重置", balance, now)

    # ---- helpers -------------------------------------------------------------

    def _record_flow(self, kind: str, amount: int, now: datetime) -> None:
        self.cash += amount
        self.cash_flows.append(CashFlow(next(self._flow_ids), now, kind, amount, self.cash))
