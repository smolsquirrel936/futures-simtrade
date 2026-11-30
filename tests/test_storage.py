from dataclasses import replace
from datetime import datetime
from decimal import Decimal

from simtrade.core.calendar import TradingCalendar
from simtrade.core.contracts import DEFAULT_SPECS
from simtrade.core.models import OrderStatus, Side
from simtrade.market.simulated import SimulatedMarket
from simtrade.settings import AppSettings
from simtrade.storage.db import Storage
from simtrade.trading.account import Account
from simtrade.trading.engine import TradingEngine

from .conftest import OPEN_TIME, FakeClock, make_quote


def new_engine(storage: Storage, clock: FakeClock) -> TradingEngine:
    specs = dict(DEFAULT_SPECS)
    has = storage.has_history()
    acct = Account(specs) if has else Account(specs, 100_000, clock())
    eng = TradingEngine(specs, TradingCalendar(), acct, clock)
    if has:
        storage.restore(eng)
    storage.attach(eng)
    return eng


def test_round_trip_restores_everything(tmp_path):
    db = tmp_path / "t.db"
    clock = FakeClock(OPEN_TIME)
    s1 = Storage(db)
    e1 = new_engine(s1, clock)
    e1.update_quote(make_quote(last=38_000))
    e1.place_market("TMF", Side.BUY, 1)
    e1.place_market("TMF", Side.SELL, 1)
    e1.place_market("TMF", Side.BUY, 1)
    mit = e1.place_mit("TMF", Side.SELL, 38_050, 1)
    e1.place_limit("TMF", Side.BUY, 37_950, 1)
    e1.deposit(5_000)
    cancelled = e1.place_limit("TMF", Side.SELL, 38_090, 1)
    assert cancelled.status is OrderStatus.WORKING
    e1.cancel("TMF", Side.SELL, cancelled.type, 38_090)
    s1.close()

    s2 = Storage(db)
    e2 = new_engine(s2, clock)
    assert e2.account.cash == e1.account.cash
    assert e2.account.position("TMF") == 1
    assert [f.price for f in e2.account.fills] == [f.price for f in e1.account.fills]
    assert len(e2.account.closed_trades) == 1
    assert e2.account.closed_trades[0].net == e1.account.closed_trades[0].net
    assert [c.kind for c in e2.account.cash_flows] == ["初始", "入金"]
    assert e2.orders[mit.id].status is OrderStatus.PENDING
    assert e2.orders[cancelled.id].status is OrderStatus.CANCELLED
    # ids continue
    e2.update_quote(make_quote(last=38_000))
    new = e2.place_market("TMF", Side.SELL, 1)
    assert new.id == max(e1.orders) + 1
    assert e2.account.fills[-1].id == len(e1.account.fills) + 1
    s2.close()


def test_restored_orders_expire_if_session_passed(tmp_path):
    db = tmp_path / "t.db"
    clock = FakeClock(OPEN_TIME)
    s1 = Storage(db)
    e1 = new_engine(s1, clock)
    e1.update_quote(make_quote())
    mit = e1.place_mit("TMF", Side.BUY, 37_990, 1)
    s1.close()

    clock.now = datetime(2026, 11, 27, 9, 0)  # next day
    s2 = Storage(db)
    e2 = new_engine(s2, clock)
    e2.sync()
    assert e2.orders[mit.id].status is OrderStatus.EXPIRED
    s2.close()
    s3 = Storage(db)
    assert {o.id: o.status for o in s3.load(type(mit))}[mit.id] is OrderStatus.EXPIRED


def test_reset_persists_lot_removal(tmp_path):
    db = tmp_path / "t.db"
    clock = FakeClock(OPEN_TIME)
    s1 = Storage(db)
    e1 = new_engine(s1, clock)
    e1.update_quote(make_quote())
    e1.place_market("TMF", Side.BUY, 1)
    e1.reset(50_000)
    s1.close()
    e2 = new_engine(Storage(db), clock)
    assert e2.account.position("TMF") == 0
    assert e2.account.cash == 50_000


def test_reset_deletes_saved_history(tmp_path):
    db = tmp_path / "t.db"
    clock = FakeClock(OPEN_TIME)
    s1 = Storage(db)
    e1 = new_engine(s1, clock)
    e1.update_quote(make_quote())
    e1.place_market("TMF", Side.BUY, 1)
    e1.place_market("TMF", Side.SELL, 1)
    e1.place_limit("TMF", Side.BUY, 37_900, 1)
    e1.reset(50_000)
    e1.place_market("TMF", Side.BUY, 1)  # trading after the reset is saved as usual
    s1.close()
    s2 = Storage(db)
    e2 = new_engine(s2, clock)
    assert [o.id for o in e2.orders.values()] == [4]
    assert len(e2.account.fills) == 1 and e2.account.closed_trades == []
    assert [f.kind for f in e2.account.cash_flows] == ["重置"]
    assert e2.account.position("TMF") == 1
    s2.close()


def test_settings_specs_and_market_state(tmp_path):
    s = Storage(tmp_path / "t.db")
    assert s.load_app_settings() == AppSettings()
    s.save_app_settings(AppSettings(qty=3, product="MTX", feed_mode="manual"))
    specs = dict(DEFAULT_SPECS)
    specs["TMF"] = replace(specs["TMF"], commission=40, tax_rate=Decimal("0.00001"))
    s.save_specs(specs)
    m = SimulatedMarket(TradingCalendar(), OPEN_TIME, 39_000)
    m.move(7, OPEN_TIME)
    s.save_market_state(m.state)
    s.close()

    s = Storage(tmp_path / "t.db")
    a = s.load_app_settings()
    assert (a.qty, a.product, a.feed_mode) == (3, "MTX", "manual")
    loaded = s.load_specs(DEFAULT_SPECS)
    assert loaded["TMF"].commission == 40 and loaded["TMF"].tax_rate == Decimal("0.00001")
    assert loaded["TX"] == DEFAULT_SPECS["TX"]
    assert s.load_market_state() == m.state
