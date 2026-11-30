from datetime import date, datetime

from simtrade.core.contracts import DEFAULT_SPECS
from simtrade.core.models import Session, Side
from simtrade.trading.account import Account

NOW = datetime(2026, 11, 26, 10, 0)


def fill(acct, side, price, qty, product="TMF"):
    return acct.apply_fill(order_id=0, product=product, contract_code="TMFL6", side=side,
                           price=price, qty=qty, time=NOW, trading_day=date(2026, 11, 26),
                           session=Session.DAY)


def test_round_trip_pnl_and_fees():
    acct = Account(dict(DEFAULT_SPECS), 100_000, NOW)
    fill(acct, Side.BUY, 38_001, 1)          # fee 52 + 8
    f, trades = fill(acct, Side.SELL, 38_101, 1)  # fee 52 + 8 (7.62)
    assert f.close_qty == 1 and f.open_qty == 0
    (t,) = trades
    assert t.points == 100 and t.gross == 1_000
    assert t.commission == 104 and t.tax == 16 and t.net == 880
    assert acct.cash == 100_880
    assert acct.position("TMF") == 0


def test_fifo_and_reversal():
    acct = Account(dict(DEFAULT_SPECS), 100_000, NOW)
    fill(acct, Side.BUY, 38_000, 1)
    fill(acct, Side.BUY, 38_010, 1)
    f, trades = fill(acct, Side.SELL, 38_020, 3)   # close 2 FIFO, open 1 short
    assert [t.open_price for t in trades] == [38_000, 38_010]
    assert [t.points for t in trades] == [20, 10]
    assert f.close_qty == 2 and f.open_qty == 1
    assert acct.position("TMF") == -1
    assert acct.avg_price("TMF") == 38_020


def test_short_pnl_and_equity():
    acct = Account(dict(DEFAULT_SPECS), 100_000, NOW)
    fill(acct, Side.SELL, 38_000, 2)
    assert acct.unrealized("TMF", 37_950) == 50 * 10 * 2
    assert acct.equity({"TMF": 37_950}) == 100_000 - 2 * 60 + 1_000
    assert acct.position_margin() == 2 * 35_050
    assert acct.position_margin(maintenance=True) == 2 * 26_900


def test_reset_clears_positions_and_history():
    acct = Account(dict(DEFAULT_SPECS), 100_000, NOW)
    fill(acct, Side.BUY, 38_000, 1)
    fill(acct, Side.SELL, 38_100, 1)
    fill(acct, Side.BUY, 38_000, 1)
    acct.reset(200_000, NOW)
    assert acct.position("TMF") == 0
    assert acct.cash == 200_000
    assert acct.fills == [] and acct.closed_trades == []
    assert acct.realized(date(2026, 11, 26)) == 0
    assert [(f.kind, f.amount, f.balance_after) for f in acct.cash_flows] == [("重置", 200_000, 200_000)]
    f, _ = fill(acct, Side.BUY, 38_000, 1)
    assert f.id == 4  # ids keep counting: no clash with the deleted records
