from datetime import datetime

from simtrade.core.models import FillTag, OrderStatus, OrderType, Side
from simtrade.trading.engine import EventKind

from .conftest import make_engine, make_quote


# ---- session gating -------------------------------------------------------------

def test_orders_rejected_outside_session(engine):
    engine.update_quote(make_quote())
    engine.clock.now = datetime(2026, 11, 26, 14, 0)
    o = engine.place_market("TMF", Side.BUY, 1)
    assert o.status is OrderStatus.REJECTED and o.reason == "非交易時段"


def test_ignore_session_hours_option(engine):
    engine.update_quote(make_quote())
    engine.clock.now = datetime(2026, 11, 26, 14, 0)
    engine.ignore_session_hours = True
    assert engine.place_market("TMF", Side.BUY, 1).status is OrderStatus.FILLED


def test_rejects_without_quote_and_outside_limits(engine):
    assert engine.place_market("TMF", Side.BUY, 1).reason == "無報價"
    engine.update_quote(make_quote())
    assert engine.place_limit("TMF", Side.BUY, 34_000, 1).reason == "超出漲跌停"  # limit down 34,200


# ---- market & limit -----------------------------------------------------------------

def test_market_orders_fill_at_opposite_best(engine):
    engine.update_quote(make_quote(last=38_000, bid=38_000, ask=38_001))
    buy = engine.place_market("TMF", Side.BUY, 1)
    sell = engine.place_market("TMF", Side.SELL, 1)
    assert [f.price for f in engine.account.fills] == [38_001, 38_000]
    assert buy.status is sell.status is OrderStatus.FILLED
    assert engine.account.position("TMF") == 0


def test_limit_rests_then_fills_at_own_price(engine):
    engine.update_quote(make_quote(last=38_000))
    o = engine.place_limit("TMF", Side.BUY, 37_990, 1)
    assert o.status is OrderStatus.WORKING
    assert engine.qty_by_price("TMF", Side.BUY, OrderType.LIMIT) == {37_990: 1}
    engine.update_quote(make_quote(last=37_991, bid=37_991, ask=37_992))
    assert o.status is OrderStatus.WORKING
    engine.update_quote(make_quote(last=37_989, bid=37_989, ask=37_990))
    assert o.status is OrderStatus.FILLED
    assert engine.account.fills[-1].price == 37_990


def test_marketable_limit_fills_at_best(engine):
    engine.update_quote(make_quote(last=38_000, ask=38_001))
    o = engine.place_limit("TMF", Side.BUY, 38_010, 1)
    assert o.status is OrderStatus.FILLED
    assert engine.account.fills[-1].price == 38_001


def test_cancel_at_price_and_all():
    engine = make_engine(balance=200_000)  # room for 3 TMF working orders
    engine.update_quote(make_quote())
    engine.place_limit("TMF", Side.BUY, 37_990, 1)
    engine.place_limit("TMF", Side.BUY, 37_990, 1)
    engine.place_limit("TMF", Side.BUY, 37_980, 1)
    assert engine.cancel("TMF", Side.BUY, OrderType.LIMIT, price=37_990) == 2
    assert engine.qty_by_price("TMF", Side.BUY, OrderType.LIMIT) == {37_980: 1}
    assert engine.cancel("TMF", Side.BUY, OrderType.LIMIT) == 1
    assert engine.active_orders() == []


# ---- MIT -------------------------------------------------------------------------------

def test_mit_may_be_on_either_side_of_last_but_not_at_it(engine):
    engine.update_quote(make_quote(last=38_000))
    assert engine.place_mit("TMF", Side.BUY, 38_000, 1).reason == "觸價不可等於成交價"
    assert engine.place_mit("TMF", Side.SELL, 38_000, 1).reason == "觸價不可等於成交價"
    for side in Side:
        for trigger in (37_995, 38_005):
            assert engine.place_mit("TMF", side, trigger, 1).status is OrderStatus.PENDING


def test_buy_mit_above_last_waits_for_a_rise(engine):
    engine.update_quote(make_quote(last=38_000))
    mit = engine.place_mit("TMF", Side.BUY, 38_005, 1)
    engine.update_quote(make_quote(last=37_990))   # falling away: no trigger
    assert mit.status is OrderStatus.PENDING
    engine.update_quote(make_quote(last=38_006, bid=38_006, ask=38_007))
    assert mit.status is OrderStatus.TRIGGERED
    assert engine.account.fills[-1].price == 38_007 and engine.account.position("TMF") == 1


def test_sell_mit_below_last_waits_for_a_fall(engine):
    engine.update_quote(make_quote(last=38_000))
    mit = engine.place_mit("TMF", Side.SELL, 37_995, 1)
    engine.update_quote(make_quote(last=38_010))
    assert mit.status is OrderStatus.PENDING
    engine.update_quote(make_quote(last=37_995, bid=37_994, ask=37_995))
    assert mit.status is OrderStatus.TRIGGERED
    assert engine.account.fills[-1].price == 37_994 and engine.account.position("TMF") == -1


def test_mit_saved_before_both_directions_keeps_the_old_direction(engine):
    engine.update_quote(make_quote(last=38_000))
    mit = engine.place_mit("TMF", Side.SELL, 38_005, 1)
    mit.trigger_rising = None  # as loaded from an older database
    engine.update_quote(make_quote(last=38_005))
    assert mit.status is OrderStatus.TRIGGERED


def test_mit_sends_limit_at_last_plus_ticks(engine):
    engine.mit_limit_ticks = 2
    engine.update_quote(make_quote(last=38_000))
    mit = engine.place_mit("TMF", Side.BUY, 38_005, 1)
    engine.update_quote(make_quote(last=38_006, bid=38_006, ask=38_007))
    child = next(o for o in engine.orders.values() if o.parent_id == mit.id)
    assert (child.type, child.price) == (OrderType.LIMIT, 38_008)  # 38,006 + 2 ticks
    assert child.status is OrderStatus.FILLED and engine.account.fills[-1].price == 38_007


def test_mit_limit_with_zero_ticks_rests_when_not_marketable(engine):
    engine.mit_limit_ticks = 0
    engine.update_quote(make_quote(last=38_000))
    mit = engine.place_mit("TMF", Side.SELL, 37_995, 1)
    engine.update_quote(make_quote(last=37_995, bid=37_994, ask=37_995))  # sell limit 37,995 > bid
    child = next(o for o in engine.orders.values() if o.parent_id == mit.id)
    assert child.status is OrderStatus.WORKING
    assert engine.qty_by_price("TMF", Side.SELL, OrderType.LIMIT) == {37_995: 1}
    engine.update_quote(make_quote(last=37_995, bid=37_995, ask=37_996))
    assert child.status is OrderStatus.FILLED and engine.account.fills[-1].price == 37_995


def test_mit_limit_price_is_clamped_to_price_limits(engine):
    engine.mit_limit_ticks = 50
    engine.update_quote(make_quote(last=41_790))  # limit up 41,800
    mit = engine.place_mit("TMF", Side.BUY, 41_795, 1)
    engine.update_quote(make_quote(last=41_795))
    child = next(o for o in engine.orders.values() if o.parent_id == mit.id)
    assert child.price == 41_800


def test_buy_mit_triggers_on_touch_and_fills_at_best_ask(engine):
    engine.update_quote(make_quote(last=38_000))
    mit = engine.place_mit("TMF", Side.BUY, 37_995, 1)
    assert engine.qty_by_price("TMF", Side.BUY, OrderType.MIT) == {37_995: 1}
    engine.update_quote(make_quote(last=37_996, bid=37_996, ask=37_997))
    assert mit.status is OrderStatus.PENDING
    engine.update_quote(make_quote(last=37_995, bid=37_995, ask=37_996))
    assert mit.status is OrderStatus.TRIGGERED
    child = next(o for o in engine.orders.values() if o.parent_id == mit.id)
    assert child.type is OrderType.MARKET and child.status is OrderStatus.FILLED
    assert engine.account.fills[-1].price == 37_996  # best ask at trigger time
    assert engine.account.position("TMF") == 1


def test_sell_mit_triggers_through_gap(engine):
    engine.update_quote(make_quote(last=38_000))
    mit = engine.place_mit("TMF", Side.SELL, 38_005, 1)
    engine.update_quote(make_quote(last=38_008, bid=38_007, ask=38_008))  # jumped past trigger
    assert mit.status is OrderStatus.TRIGGERED
    assert engine.account.fills[-1].price == 38_007
    assert engine.account.position("TMF") == -1


def test_mit_placement_needs_no_margin(engine):
    """Reproduces the reported bug: short 1 + a working sell limit, then a sell MIT."""
    engine.update_quote(make_quote(last=37_920, bid=37_920, ask=37_921))
    engine.place_market("TMF", Side.SELL, 1)
    engine.place_limit("TMF", Side.SELL, 37_965, 1)
    mit = engine.place_mit("TMF", Side.SELL, 37_930, 1)
    assert mit.status is OrderStatus.PENDING
    # MTX with only NT$100k: placing is fine, triggering is not
    engine.update_quote(make_quote(product="MTX", last=38_000))
    mtx = engine.place_mit("MTX", Side.BUY, 37_990, 1)
    assert mtx.status is OrderStatus.PENDING
    engine.update_quote(make_quote(product="MTX", last=37_990))
    assert mtx.status is OrderStatus.TRIGGER_FAILED and mtx.reason == "保證金不足"
    assert "觸價單觸發失敗" in engine.events[-1].message


def test_mit_trigger_fails_when_margin_short():
    eng = make_engine(balance=40_000)
    eng.update_quote(make_quote(last=38_000))
    mit = eng.place_mit("TMF", Side.BUY, 37_990, 1)
    eng.place_market("TMF", Side.BUY, 1)  # uses the margin first
    eng.update_quote(make_quote(last=37_990))
    assert mit.status is OrderStatus.TRIGGER_FAILED and mit.reason == "保證金不足"


def test_orders_expire_at_session_end(engine):
    engine.update_quote(make_quote(last=38_000))
    mit = engine.place_mit("TMF", Side.BUY, 37_990, 1)
    lmt = engine.place_limit("TMF", Side.BUY, 37_980, 1)
    engine.clock.now = datetime(2026, 11, 26, 13, 45)
    engine.sync()
    assert mit.status is OrderStatus.EXPIRED
    assert lmt.status is OrderStatus.SESSION_CANCELLED
    assert engine.qty_by_price("TMF", Side.BUY, OrderType.MIT) == {}


def test_day_orders_expire_when_night_session_starts(engine):
    """Even if no sync happened during the 13:45-15:00 break."""
    engine.update_quote(make_quote())
    mit = engine.place_mit("TMF", Side.BUY, 37_990, 1)
    engine.clock.now = datetime(2026, 11, 26, 15, 0)
    engine.sync()
    assert mit.status is OrderStatus.EXPIRED


# ---- margin ------------------------------------------------------------------------------

def test_tmf_margin_allows_two_contracts_only(engine):
    engine.update_quote(make_quote())
    assert engine.place_market("TMF", Side.BUY, 2).status is OrderStatus.FILLED
    assert engine.place_market("TMF", Side.BUY, 1).reason == "保證金不足"
    # closing never needs margin
    assert engine.place_market("TMF", Side.SELL, 2).status is OrderStatus.FILLED


def test_mtx_and_tx_rejected_with_100k(engine):
    for p in ("MTX", "TX"):
        engine.update_quote(make_quote(product=p))
        assert engine.place_market(p, Side.BUY, 1).reason == "保證金不足"


def test_working_limits_reserve_margin(engine):
    engine.update_quote(make_quote())
    engine.place_limit("TMF", Side.BUY, 37_990, 2)
    assert engine.place_limit("TMF", Side.BUY, 37_980, 1).reason == "保證金不足"
    # a sell while flat is the other side of the worst case, so it fits
    assert engine.place_limit("TMF", Side.SELL, 38_010, 2).status is OrderStatus.WORKING
    assert engine.available_margin() == engine.equity() - 2 * 35_050


def test_mit_does_not_reserve_margin(engine):
    engine.update_quote(make_quote())
    engine.place_mit("TMF", Side.BUY, 37_990, 2)
    assert engine.required_margin() == 0


def test_withdraw_limited_to_available(engine):
    engine.update_quote(make_quote())
    engine.place_market("TMF", Side.BUY, 2)
    assert not engine.withdraw(50_000)
    assert engine.withdraw(10_000)


# ---- risk ----------------------------------------------------------------------------------

def test_margin_call_warning_then_cleared():
    eng = make_engine(balance=40_000)
    eng.update_quote(make_quote(last=38_000))
    eng.place_market("TMF", Side.BUY, 1)                      # @38,001
    eng.update_quote(make_quote(last=36_500))                 # equity 24,930 < 26,900
    assert eng.margin_call
    eng.update_quote(make_quote(last=37_500))
    assert not eng.margin_call
    kinds = [e.kind for e in eng.events if e.kind is EventKind.MARGIN_CALL]
    assert len(kinds) == 2


def test_forced_liquidation_below_25_percent():
    eng = make_engine(balance=40_000)
    eng.update_quote(make_quote(last=38_000))
    eng.place_market("TMF", Side.BUY, 1)                      # @38,001
    mit = eng.place_mit("TMF", Side.SELL, 38_100, 1)
    eng.update_quote(make_quote(last=34_800))                 # equity 7,930 / 35,050 = 22.6%
    assert eng.account.position("TMF") == 0
    assert mit.status is OrderStatus.CANCELLED
    f = eng.account.fills[-1]
    assert f.tag is FillTag.FORCED and f.price == 34_800 and f.side is Side.SELL
    assert any(e.kind is EventKind.FORCED_LIQUIDATION for e in eng.events)
    assert not eng.margin_call


# ---- settlement -----------------------------------------------------------------------------

def test_settlement_at_1330_and_roll():
    eng = make_engine(now=datetime(2026, 12, 16, 13, 0))
    eng.update_quote(make_quote(last=38_000))
    eng.place_market("TMF", Side.BUY, 1)
    lmt = eng.place_limit("TMF", Side.BUY, 37_900, 1)
    assert eng.contract_code("TMF") == "TMFL6"

    eng.update_quote(make_quote(last=38_050))
    eng.clock.now = datetime(2026, 12, 16, 13, 30)
    eng.sync()

    assert eng.contract_code("TMF") == "TMFA7"
    assert eng.account.position("TMF") == 0
    f = eng.account.fills[-1]
    assert f.tag is FillTag.SETTLEMENT and f.contract_code == "TMFL6" and f.price == 38_050
    assert lmt.status is OrderStatus.SESSION_CANCELLED and lmt.reason == "合約到期"
    # trading continues in the new month until 13:45
    o = eng.place_market("TMF", Side.BUY, 1)
    assert o.contract_code == "TMFA7" and o.status is OrderStatus.FILLED


def test_reset_cancels_orders(engine):
    engine.update_quote(make_quote())
    engine.place_market("TMF", Side.BUY, 1)
    mit = engine.place_mit("TMF", Side.BUY, 37_990, 1)
    engine.reset(100_000)
    assert mit.status is OrderStatus.CANCELLED
    assert engine.account.position("TMF") == 0
    assert engine.equity() == 100_000
    assert engine.orders == {}  # the report starts over


def test_reset_clears_todays_pnl(engine):
    engine.update_quote(make_quote())
    engine.place_market("TMF", Side.BUY, 1)
    engine.place_market("TMF", Side.SELL, 1)
    day = engine.calendar.classify(engine.clock()).trading_day
    assert engine.account.realized(day) != 0
    engine.reset(100_000)
    assert engine.account.realized(day) == 0
    assert engine.account.fills == [] and engine.account.closed_trades == []
