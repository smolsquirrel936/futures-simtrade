"""ReplayEngine: the current bar decides new orders; resting orders match later bars."""
from datetime import datetime, timedelta

import pytest

from simtrade.core.contracts import DEFAULT_SPECS
from simtrade.core.models import FillTag, OrderStatus, OrderType, Side
from simtrade.market.replay import Minute
from simtrade.trading.account import Account
from simtrade.trading.replay_engine import ReplayEngine

T0 = datetime(2024, 3, 15, 9, 0)


def bar(k=0, o=20_000, h=20_010, l=19_990, c=20_005, contract="202403", t0=T0):
    return Minute(t0 + timedelta(minutes=k), o, h, l, c, 100, contract)


@pytest.fixture
def eng():
    specs = dict(DEFAULT_SPECS)
    e = ReplayEngine(specs, Account(specs, 10_000_000, T0), T0)
    e.advance(bar(), 20_000, 100)
    return e


def fills(e):
    return [(f.product, f.side, f.price, f.qty) for f in e.account.fills]


def test_no_orders_before_the_first_bar():
    specs = dict(DEFAULT_SPECS)
    e = ReplayEngine(specs, Account(specs, 1_000_000, T0), T0)
    assert e.place_limit("TMF", Side.BUY, 20_000, 1).reason == "無報價"


def test_limit_inside_current_range_fills_at_its_price(eng):
    eng.place_limit("TMF", Side.BUY, 19_990, 1)   # the bar's low: you can buy the exact low
    eng.place_limit("TMF", Side.SELL, 20_010, 1)
    assert fills(eng) == [("TMF", Side.BUY, 19_990, 1), ("TMF", Side.SELL, 20_010, 1)]


def test_limit_beyond_the_bar_fills_at_close(eng):
    eng.place_limit("TMF", Side.BUY, 20_050, 1)
    eng.place_limit("TMF", Side.SELL, 19_900, 1)
    assert [f[2] for f in fills(eng)] == [20_005, 20_005]


def test_resting_limit_fills_on_a_later_bar(eng):
    o = eng.place_limit("TMF", Side.BUY, 19_980, 1)
    assert o.status is OrderStatus.WORKING
    eng.advance(bar(1, 20_000, 20_020, 19_985, 20_010), 20_000, 200)
    assert o.status is OrderStatus.WORKING
    eng.advance(bar(2, 19_995, 20_000, 19_975, 19_990), 20_000, 300)
    assert o.status is OrderStatus.FILLED and fills(eng)[0][2] == 19_980
    assert o.end_time == T0 + timedelta(minutes=2)


def test_resting_limit_gapped_through_fills_at_open(eng):
    buy = eng.place_limit("TMF", Side.BUY, 19_980, 1)
    sell = eng.place_limit("TMF", Side.SELL, 20_030, 1)
    eng.advance(bar(1, 19_950, 19_960, 19_940, 19_955), 20_000, 200)
    eng.advance(bar(2, 20_060, 20_070, 20_050, 20_065), 20_000, 300)
    assert (buy.status, sell.status) == (OrderStatus.FILLED, OrderStatus.FILLED)
    assert [f[2] for f in fills(eng)] == [19_950, 20_060]


def test_market_fills_at_bar_close_and_all_products_share_the_price(eng):
    eng.place_market("TX", Side.BUY, 1)
    eng.place_market("TMF", Side.SELL, 2)
    assert fills(eng) == [("TX", Side.BUY, 20_005, 1), ("TMF", Side.SELL, 20_005, 2)]


def test_mit_inside_range_triggers_now_at_close(eng):
    mit = eng.place_mit("TMF", Side.BUY, 19_995, 1)  # below close 20,005, inside the range
    assert mit.status is OrderStatus.TRIGGERED
    assert fills(eng) == [("TMF", Side.BUY, 20_005, 1)]


def test_mit_outside_range_waits_then_fills_at_that_bars_close(eng):
    mit = eng.place_mit("TMF", Side.SELL, 20_040, 1)
    assert mit.status is OrderStatus.PENDING
    eng.advance(bar(1, 20_010, 20_045, 20_000, 20_020), 20_000, 200)
    assert mit.status is OrderStatus.TRIGGERED
    assert fills(eng) == [("TMF", Side.SELL, 20_020, 1)]


def test_mit_at_the_close_is_rejected(eng):
    assert eng.place_mit("TMF", Side.BUY, 20_005, 1).reason == "觸價不可等於成交價"


def test_buy_mit_above_the_range_waits_for_a_rise(eng):
    mit = eng.place_mit("TMF", Side.BUY, 20_030, 1)
    eng.advance(bar(1, 20_000, 20_010, 19_950, 19_960), 20_000, 200)  # falls: no trigger
    assert mit.status is OrderStatus.PENDING
    eng.advance(bar(2, 19_970, 20_035, 19_965, 20_025), 20_000, 300)
    assert mit.status is OrderStatus.TRIGGERED
    assert fills(eng) == [("TMF", Side.BUY, 20_025, 1)]


def test_mit_limit_priced_from_trigger_then_follows_the_bar(eng):
    eng.mit_limit_ticks = 3
    mit = eng.place_mit("TMF", Side.SELL, 19_980, 1)    # below the range: waits for a fall
    eng.advance(bar(1, 19_990, 19_995, 19_970, 19_975), 20_000, 200)
    child = next(o for o in eng.orders.values() if o.parent_id == mit.id)
    assert child.price == 19_977                        # 19,980 - 3 ticks, inside the bar
    assert fills(eng) == [("TMF", Side.SELL, 19_977, 1)]


def test_mit_limit_after_a_gap_is_priced_from_the_open(eng):
    eng.mit_limit_ticks = 0
    mit = eng.place_mit("TMF", Side.BUY, 20_020, 1)
    eng.advance(bar(1, 20_050, 20_060, 20_040, 20_055), 20_000, 200)  # opens above the trigger
    child = next(o for o in eng.orders.values() if o.parent_id == mit.id)
    assert child.price == 20_050 and child.status is OrderStatus.FILLED


def test_orders_expire_when_the_session_changes(eng):
    o = eng.place_limit("TMF", Side.BUY, 19_000, 1)
    night = bar(0, t0=datetime(2024, 3, 15, 15, 0))
    eng.advance(night, 20_005, 100)
    assert o.status is OrderStatus.SESSION_CANCELLED and o.end_time == night.start


def test_contract_month_from_data_and_roll_settles_at_old_close(eng):
    assert eng.contract_code("TMF") == "TMFC4"
    eng.place_market("TMF", Side.BUY, 1)   # long at 20,005
    eng.advance(bar(1, 20_000, 20_030, 19_990, 20_020), 20_000, 200)
    # the data switches month: new contract trades 150 points higher
    eng.advance(bar(2, 20_170, 20_180, 20_160, 20_175, contract="202404"), 20_000, 300)
    settle = eng.account.fills[-1]
    assert settle.tag is FillTag.SETTLEMENT and settle.price == 20_020 and settle.contract_code == "TMFC4"
    assert eng.account.position("TMF") == 0
    assert eng.account.closed_trades[0].points == 15
    assert eng.contract_code("TMF") == "TMFD4"


def test_live_bars_without_month_keep_the_last_known_month(eng):
    eng.advance(bar(1, contract=None), 20_000, 200)
    assert eng.contract_code("TX") == "TXFC4"


def test_price_limits_use_the_reference(eng):
    assert eng.place_limit("TMF", Side.BUY, 17_999, 1).reason == "超出漲跌停"


def test_end_time_recorded_for_cancel_and_reject(eng):
    o = eng.place_limit("TMF", Side.BUY, 19_000, 1)
    eng.advance(bar(1), 20_000, 200)
    eng.cancel("TMF", Side.BUY, OrderType.LIMIT)
    assert o.end_time == T0 + timedelta(minutes=1)
    r = eng.place_market("TMF", Side.BUY, 0)
    assert r.status is OrderStatus.REJECTED and r.end_time == r.time
