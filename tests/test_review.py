"""Review timeline, Order.end_time migration, account bars as a replay source, feed helpers."""
import sqlite3
from datetime import datetime, timedelta

from simtrade.core.models import Bar, OrderStatus, OrderType, Session, Side
from simtrade.market.replay import ReplayFeed, session_close
from simtrade.storage.db import Storage
from simtrade.storage.history import ACCOUNT, AccountBars
from simtrade.trading.review import Records, replay_account, review_at

from .conftest import OPEN_TIME, make_engine, make_quote
from .test_replay import store  # noqa: F401  (fixture)

MIN = timedelta(minutes=1)


def traded_engine():
    """Engine with: a filled buy, a resting sell limit, a cancelled MIT, a rejected order."""
    e = make_engine()
    clock = e.clock
    e.update_quote(make_quote("TMF", 38_000))
    e.place_market("TMF", Side.BUY, 2)                       # 10:00 fill @38,001
    clock.now = OPEN_TIME + 5 * MIN
    e.place_limit("TMF", Side.SELL, 38_050, 1)               # 10:05 resting
    mit = e.place_mit("TMF", Side.BUY, 37_900, 1)            # 10:05 waiting
    e.place_limit("TMF", Side.BUY, 99_999, 1)                # rejected
    clock.now = OPEN_TIME + 10 * MIN
    e.cancel("TMF", Side.BUY, OrderType.MIT)                 # 10:10 cancelled
    clock.now = OPEN_TIME + 20 * MIN
    e.update_quote(make_quote("TMF", 38_050, bid=38_050))    # 10:20 sell limit fills
    return e, mit


def records_of(e, products=None):
    return Records(list(e.orders.values()), list(e.account.fills), list(e.account.cash_flows), products)


def test_review_shows_only_what_happened_before_the_time():
    e, mit = traded_engine()
    rec = records_of(e)
    s = review_at(rec, e.specs, OPEN_TIME + 7 * MIN)
    assert s.account.position("TMF") == 2 and len(s.fills) == 1 and not s.trades
    assert {(ln.order.type, ln.end) for ln in s.lines} == {(OrderType.LIMIT, None), (OrderType.MIT, None)}
    s = review_at(rec, e.specs, OPEN_TIME + 15 * MIN)
    assert [ln.end for ln in s.lines if ln.mit] == [OPEN_TIME + 10 * MIN]
    s = review_at(rec, e.specs, OPEN_TIME + 21 * MIN)
    assert s.account.position("TMF") == 1 and len(s.trades) == 1 and s.trades[0].close_price == 38_050
    assert all(ln.end is not None for ln in s.lines)
    assert s.account.cash == e.account.cash


def test_rejected_and_market_orders_draw_no_line():
    e, _ = traded_engine()
    s = review_at(records_of(e), e.specs, OPEN_TIME + 60 * MIN)
    assert len(s.lines) == 2


def test_event_times_and_product_filter():
    e, _ = traded_engine()
    times = records_of(e).event_times()
    assert times[0] == OPEN_TIME and OPEN_TIME + 10 * MIN in times and OPEN_TIME + 20 * MIN in times
    assert records_of(e, {"TX"}).event_times() == []
    s = review_at(records_of(e, {"TX"}), e.specs, OPEN_TIME + 60 * MIN)
    assert not s.lines and not s.fills and s.account.position("TMF") == 1  # account still complete


def test_reset_flow_drops_positions():
    e, _ = traded_engine()
    e.clock.now = OPEN_TIME + 30 * MIN
    e.reset(500_000)
    acct = replay_account(e.specs, e.account.fills, e.account.cash_flows)
    assert acct.position("TMF") == 0 and acct.cash == 500_000


# ---- Order.end_time migration --------------------------------------------------------------

def test_old_database_gets_end_time_backfilled(tmp_path):
    e, mit = traded_engine()
    path = tmp_path / "simtrade.db"
    st = Storage(path)
    st.attach(e)
    st.close()
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE orders DROP COLUMN end_time")  # as saved by the previous version
    conn.commit()
    conn.close()
    st = Storage(path)
    by_id = {o.id: o for o in st.load(type(mit))}
    st.conn.close()
    filled = [o for o in by_id.values() if o.status is OrderStatus.FILLED]
    assert [o.end_time for o in filled] == [OPEN_TIME, OPEN_TIME + 20 * MIN]
    rejected = next(o for o in by_id.values() if o.status is OrderStatus.REJECTED)
    assert rejected.end_time == rejected.time
    # the real cancel time was not recorded: estimated as the session close
    assert by_id[mit.id].end_time == session_close(mit.time) == datetime(2026, 11, 26, 13, 45)


# ---- account bars as a replay source --------------------------------------------------------

def test_account_bars_source(tmp_path):
    st = Storage(tmp_path / "a.db")
    t = datetime(2026, 11, 26, 10, 0)
    st.save_bars([Bar("TMF", t + k * MIN, t.date(), Session.DAY, 100 + k, 101 + k, 99 + k, 100 + k, 3)
                  for k in range(5)] +
                 [Bar("TMF", datetime(2026, 11, 26, 14, 0), t.date(), Session.DAY, 1, 1, 1, 1, 1)])  # closed hours
    src = AccountBars(st.conn)
    assert src.products() == ["TMF"]
    (s,) = src.sessions("TMF")
    assert (s.open, s.bars, s.last) == (datetime(2026, 11, 26, 8, 45), 5, t + 4 * MIN)
    assert (s.o, s.h, s.l, s.c, s.v) == (100, 105, 99, 104, 15)
    ms = src.minutes("TMF", s.first, s.last)
    assert len(ms) == 5 and ms[0].source == ACCOUNT and ms[-1].close == 104
    feed = ReplayFeed(src, "TMF")
    feed.start(0)
    assert feed.step() and feed.current.start == t
    st.conn.close()


# ---- feed helpers --------------------------------------------------------------------------------

def test_day_context_reference_and_volume(store):  # noqa: F811
    feed = ReplayFeed(store, "TX")
    i = feed.find_session(datetime(2024, 3, 13, 8, 45))
    feed.start(i)
    for _ in range(3):
        feed.step()
    reference, volume = feed.day_context(feed.cursor)
    night_first = feed.minutes.index(next(m for m in feed.minutes if m.start == datetime(2024, 3, 12, 15, 0)))
    assert reference == feed.minutes[night_first - 1].close  # last close before the 夜盤 that opens the day
    assert volume == 10 * (30 + 3)                           # whole 夜盤 + 3 minutes


def test_seek_moves_both_ways_but_not_in_practice(store):  # noqa: F811
    feed = ReplayFeed(store, "TX")
    feed.start(5)
    assert feed.seek(datetime(2024, 3, 14, 9, 0, 30))
    assert feed.current.start == datetime(2024, 3, 14, 9, 0)
    assert feed.seek(datetime(2024, 3, 11, 8, 50))
    assert feed.current.start == datetime(2024, 3, 11, 8, 50)
    practice = ReplayFeed(store, "TX", practice=True)
    practice.start(5)
    assert not practice.seek(datetime(2024, 3, 14, 9, 0))
