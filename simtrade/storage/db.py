"""SQLite persistence.

Records (orders, fills, lots, closed trades, cash flows) are stored one table per
dataclass. `flush()` writes whatever changed since the last flush; it is attached
as an engine listener, so every engine event is written through immediately.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, fields, replace
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from types import UnionType
from typing import Any, Mapping, TypeVar, Union, get_args, get_origin, get_type_hints

from ..core.contracts import ContractSpec
from ..core.models import Bar, CashFlow, ClosedTrade, Fill, Lot, Order, OrderStatus
from ..market.replay import session_close
from ..market.simulated import MarketState
from ..settings import AppSettings
from ..trading.engine import TradingEngine

T = TypeVar("T")

TABLES: dict[str, type] = {
    "orders": Order,
    "fills": Fill,
    "lots": Lot,
    "closed_trades": ClosedTrade,
    "cash_flows": CashFlow,
}
EDITABLE_SPEC_FIELDS = ("commission", "original_margin", "maintenance_margin", "tax_rate")


def _to_db(v: Any) -> Any:
    if isinstance(v, Enum):
        return v.name
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    return v


def _from_db(v: Any, hint: Any) -> Any:
    if v is None:
        return None
    if isinstance(hint, UnionType) or get_origin(hint) is Union:
        hint = next(a for a in get_args(hint) if a is not type(None))
    if isinstance(hint, type) and issubclass(hint, Enum):
        return hint[v]
    if hint is datetime:
        return datetime.fromisoformat(v)
    if hint is date:
        return date.fromisoformat(v)
    if hint is Decimal:
        return Decimal(v)
    return v


class Storage:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self._hints = {cls: get_type_hints(cls) for cls in TABLES.values()}
        self._create_schema()
        self.engine: TradingEngine | None = None
        self._saved_orders: dict[int, tuple] = {}
        self._saved_counts = {"fills": 0, "closed_trades": 0, "cash_flows": 0}
        self._saved_lots: tuple = ()

    def _create_schema(self) -> None:
        added: dict[str, list[str]] = {}
        for table, cls in TABLES.items():
            cols = ", ".join(
                "id INTEGER PRIMARY KEY" if f.name == "id" else f.name for f in fields(cls))
            self.conn.execute(f"CREATE TABLE IF NOT EXISTS {table} ({cols})")
            # migration: dataclass fields added after the table was created
            existing = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for f in fields(cls):
                if f.name not in existing:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {f.name}")
                    added.setdefault(table, []).append(f.name)
        self.conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS bars (product TEXT, start TEXT, trading_day TEXT, session TEXT,"
            " open INTEGER, high INTEGER, low INTEGER, close INTEGER, volume INTEGER,"
            " PRIMARY KEY (product, start))")
        self.conn.execute("CREATE INDEX IF NOT EXISTS bars_day ON bars (trading_day)")
        self.conn.commit()
        if "end_time" in added.get("orders", []):
            self._backfill_order_end_times()

    def _backfill_order_end_times(self) -> None:
        """Orders saved before `end_time` existed: estimate when each one ended.

        Filled: the last fill. Rejected: when placed. Triggered MIT: when its market order was
        placed. Cancelled / expired: the close of the session it was placed in (the real time
        was not recorded).
        """
        orders = self.load(Order)
        last_fill: dict[int, datetime] = {}
        for f in self.load(Fill):
            last_fill[f.order_id] = max(f.time, last_fill.get(f.order_id, f.time))
        child_time = {o.parent_id: o.time for o in orders if o.parent_id is not None}
        for o in orders:
            if o.is_active or o.end_time is not None:
                continue
            if o.status is OrderStatus.FILLED:
                t = last_fill.get(o.id, o.time)
            elif o.status is OrderStatus.REJECTED:
                t = o.time
            elif o.status in (OrderStatus.TRIGGERED, OrderStatus.TRIGGER_FAILED):
                t = child_time.get(o.id, o.time)
            else:
                t = session_close(o.time) or o.time
            self.conn.execute("UPDATE orders SET end_time = ? WHERE id = ?", (t.isoformat(), o.id))
        self.conn.commit()

    # ---- K bars ----------------------------------------------------------------

    _BAR_FIELDS = ("product", "start", "trading_day", "session", "open", "high", "low", "close", "volume")

    def save_bars(self, bars: list[Bar]) -> None:
        """Upsert by (product, start): a bar still forming is saved again as it grows."""
        if not bars:
            return
        self.conn.executemany(
            f"INSERT OR REPLACE INTO bars ({', '.join(self._BAR_FIELDS)}) VALUES ({', '.join('?' * 9)})",
            [[_to_db(getattr(b, f)) for f in self._BAR_FIELDS] for b in bars])
        self.conn.commit()

    def load_bars(self, start: date, end: date, product: str | None = None) -> list[Bar]:
        """Bars whose trading day is in [start, end], ordered by product then time."""
        sql = f"SELECT {', '.join(self._BAR_FIELDS)} FROM bars WHERE trading_day BETWEEN ? AND ?"
        args: list[Any] = [start.isoformat(), end.isoformat()]
        if product is not None:
            sql += " AND product = ?"
            args.append(product)
        rows = self.conn.execute(sql + " ORDER BY product, start", args).fetchall()
        hints = get_type_hints(Bar)
        return [Bar(**{f: _from_db(v, hints[f]) for f, v in zip(self._BAR_FIELDS, row)}) for row in rows]

    # ---- settings ------------------------------------------------------------

    def get(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key: str, value: Any) -> None:
        self.conn.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)",
                          (key, json.dumps(value, ensure_ascii=False)))
        self.conn.commit()

    def load_app_settings(self) -> AppSettings:
        saved = self.get("app", {})
        known = {f.name for f in fields(AppSettings)}
        return AppSettings(**{k: v for k, v in saved.items() if k in known})

    def save_app_settings(self, s: AppSettings) -> None:
        self.set("app", asdict(s))

    def load_specs(self, defaults: Mapping[str, ContractSpec]) -> dict[str, ContractSpec]:
        saved = self.get("contract_specs", {})
        specs = dict(defaults)
        for p, values in saved.items():
            if p in specs:
                kw = {k: (Decimal(v) if k == "tax_rate" else int(v))
                      for k, v in values.items() if k in EDITABLE_SPEC_FIELDS}
                specs[p] = replace(specs[p], **kw)
        return specs

    def save_specs(self, specs: Mapping[str, ContractSpec]) -> None:
        self.set("contract_specs", {
            p: {k: _to_db(getattr(s, k)) for k in EDITABLE_SPEC_FIELDS} for p, s in specs.items()})

    def load_market_state(self) -> MarketState | None:
        d = self.get("market_state")
        if not d:
            return None
        d["trading_day"] = date.fromisoformat(d["trading_day"])
        return MarketState(**d)

    def save_market_state(self, state: MarketState) -> None:
        d = asdict(state)
        d["trading_day"] = state.trading_day.isoformat()
        self.set("market_state", d)

    # ---- records -------------------------------------------------------------

    def load(self, cls: type[T]) -> list[T]:
        table = next(t for t, c in TABLES.items() if c is cls)
        names = [f.name for f in fields(cls)]  # type: ignore[arg-type]
        hints = self._hints[cls]
        rows = self.conn.execute(f"SELECT {', '.join(names)} FROM {table} ORDER BY id").fetchall()
        return [cls(**{n: _from_db(v, hints[n]) for n, v in zip(names, row)}) for row in rows]

    def has_history(self) -> bool:
        return self.conn.execute("SELECT COUNT(*) FROM cash_flows").fetchone()[0] > 0

    def restore(self, engine: TradingEngine) -> None:
        engine.restore(self.load(Order))
        engine.account.restore(self.load(Fill), self.load(ClosedTrade),
                                self.load(CashFlow), self.load(Lot))
        self._mark_saved(engine)

    def attach(self, engine: TradingEngine) -> None:
        """Write through on every engine event."""
        self.engine = engine
        engine.listeners.append(lambda _event: self.flush())
        self.flush()

    def flush(self) -> None:
        eng = self.engine
        if eng is None:
            return
        acct = eng.account
        if self._records_removed(eng):  # account reset: rewrite the record tables from scratch
            for table in ("orders", "fills", "closed_trades", "cash_flows"):
                self.conn.execute(f"DELETE FROM {table}")
            self._saved_orders = {}
            self._saved_counts = dict.fromkeys(self._saved_counts, 0)
        for o in eng.orders.values():
            if self._saved_orders.get(o.id) != _order_state(o):
                self._insert("orders", o)
        for table, items in (("fills", acct.fills), ("closed_trades", acct.closed_trades),
                             ("cash_flows", acct.cash_flows)):
            for item in items[self._saved_counts[table]:]:
                self._insert(table, item)
        lots = _lots_state(eng)
        if lots != self._saved_lots:
            self.conn.execute("DELETE FROM lots")
            for product_lots in acct.lots.values():
                for lot in product_lots:
                    self._insert("lots", lot)
        self.conn.commit()
        self._mark_saved(eng)

    def close(self) -> None:
        self.flush()
        self.conn.close()

    def _insert(self, table: str, obj: Any) -> None:
        names = [f.name for f in fields(obj)]
        self.conn.execute(
            f"INSERT OR REPLACE INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
            [_to_db(getattr(obj, n)) for n in names])

    def _records_removed(self, eng: TradingEngine) -> bool:
        """Records only grow, except when the account is reset."""
        acct = eng.account
        return (any(o not in eng.orders for o in self._saved_orders)
                or len(acct.fills) < self._saved_counts["fills"]
                or len(acct.closed_trades) < self._saved_counts["closed_trades"]
                or len(acct.cash_flows) < self._saved_counts["cash_flows"])

    def _mark_saved(self, eng: TradingEngine) -> None:
        acct = eng.account
        self._saved_orders = {o.id: _order_state(o) for o in eng.orders.values()}
        self._saved_counts = {"fills": len(acct.fills), "closed_trades": len(acct.closed_trades),
                              "cash_flows": len(acct.cash_flows)}
        self._saved_lots = _lots_state(eng)


def _order_state(o: Order) -> tuple:
    return (o.status, o.filled_qty, o.reason)


def _lots_state(eng: TradingEngine) -> tuple:
    return tuple((l.id, l.qty) for lots in eng.account.lots.values() for l in lots)
