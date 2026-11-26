import random
from datetime import date, datetime, timedelta

from simtrade.core.calendar import TradingCalendar
from simtrade.market.simulated import SimulatedMarket

cal = TradingCalendar()
DAY = datetime(2026, 11, 26, 10, 0)


def test_random_walk_stays_within_limits_and_book_is_sane():
    m = SimulatedMarket(cal, DAY, seed_price=38_000, rng=random.Random(1))
    up, down = m.limits()
    for i in range(20_000):
        for q in m.step(DAY):
            assert down <= q.last <= up
            if q.best_bid is not None and q.best_ask is not None:
                assert q.best_bid < q.best_ask
            assert all(down <= p <= up for p, _ in q.bids + q.asks)
            assert len(q.bids) <= 5 and len(q.asks) <= 5


def test_all_products_share_price():
    m = SimulatedMarket(cal, DAY, rng=random.Random(2))
    quotes = m.step(DAY)
    assert [q.product for q in quotes] == ["TX", "MTX", "TMF"]
    assert len({q.last for q in quotes}) == 1


def test_manual_move_and_book_direction():
    m = SimulatedMarket(cal, DAY, seed_price=38_000, rng=random.Random(3))
    q = m.move(5, DAY)[0]
    assert q.last == 38_005 and q.best_ask == 38_005 and q.best_bid == 38_004
    q = m.move(-1, DAY)[0]
    assert q.last == 38_004 and q.best_bid == 38_004 and q.best_ask == 38_005


def test_clamped_at_limit_up():
    m = SimulatedMarket(cal, DAY, seed_price=38_000, rng=random.Random(4))
    q = m.set_price(99_999, DAY)[0]
    assert q.last == 41_800 and q.best_ask == 41_800


def test_reference_rolls_to_day_close_at_night_session():
    m = SimulatedMarket(cal, DAY, seed_price=38_000, rng=random.Random(5))
    m.set_price(38_200, DAY + timedelta(hours=3))          # 13:00 day session
    q = m.move(10, datetime(2026, 11, 26, 15, 0))[0]       # night -> trading day 11/27
    assert m.state.trading_day == date(2026, 11, 27)
    assert q.reference == 38_200
    assert q.volume < 21  # volume reset on new trading day
    # night trading does not change the next reference
    m.move(50, datetime(2026, 11, 27, 1, 0))
    m.move(0, datetime(2026, 11, 27, 9, 0))                 # same trading day 11/27
    assert m.state.reference == 38_200
