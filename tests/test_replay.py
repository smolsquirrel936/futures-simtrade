"""Replay model: sessions from data, candle grouping, moving averages, cursor rules."""
import random
from datetime import date, datetime, timedelta

import pytest

from simtrade.core.models import Session
from simtrade.market import replay
from simtrade.market.replay import (DAILY, CandleSeries, Minute, ReplayFeed, bucket_start,
                                    session_kind, session_open)
from simtrade.storage.history import HistoryStore


def dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def minutes(open_: str, n: int, price: int = 100, contract: str | None = None, step: int = 1):
    """n consecutive minutes from `open_`; close rises by `step` each minute."""
    t0 = dt(open_)
    out = []
    for k in range(n):
        c = price + k * step
        out.append(Minute(t0 + timedelta(minutes=k), c - step, c + 1, c - step - 1, c, 10, contract))
    return out


# ---- sessions and buckets ---------------------------------------------------------------

@pytest.mark.parametrize("t, expected", [
    ("2024-03-15 08:45", "2024-03-15 08:45"),
    ("2024-03-15 13:44", "2024-03-15 08:45"),
    ("2024-03-15 13:45", None),
    ("2024-03-15 08:44", None),
    ("2024-03-15 15:00", "2024-03-15 15:00"),
    ("2024-03-16 04:59", "2024-03-15 15:00"),
    ("2024-03-16 05:00", None),
])
def test_session_open(t, expected):
    assert session_open(dt(t)) == (dt(expected) if expected else None)


def test_session_kind():
    assert session_kind(dt("2024-03-15 08:45")) is Session.DAY
    assert session_kind(dt("2024-03-15 15:00")) is Session.NIGHT


@pytest.mark.parametrize("t, interval, expected", [
    ("2024-03-15 08:54", 10, "2024-03-15 08:45"),
    ("2024-03-15 08:55", 10, "2024-03-15 08:55"),
    ("2024-03-15 09:14", 30, "2024-03-15 08:45"),
    ("2024-03-15 13:44", 30, "2024-03-15 13:15"),
    ("2024-03-15 13:44", 60, "2024-03-15 12:45"),
    ("2024-03-16 04:59", 60, "2024-03-16 04:00"),
    ("2024-03-15 15:07", 5, "2024-03-15 15:05"),
])
def test_buckets_count_from_session_open(t, interval, expected):
    assert bucket_start(dt(t), session_open(dt(t)), interval) == dt(expected)


# ---- candles ------------------------------------------------------------------------------

def build(interval, ms):
    s = CandleSeries(interval)
    for m in ms:
        s.add(m)
    return s


def test_five_minute_candles_ohlcv():
    s = build(5, minutes("2024-03-15 08:45", 12))
    assert [c.start for c in s.candles] == [dt("2024-03-15 08:45"), dt("2024-03-15 08:50"),
                                           dt("2024-03-15 08:55")]
    c = s.candles[0]
    assert (c.open, c.high, c.low, c.close, c.volume) == (99, 105, 98, 104, 50)
    assert s.candles[-1].volume == 20  # still forming: 2 of 5 minutes


def test_session_change_starts_new_candle_and_marks_separator():
    ms = minutes("2024-03-15 13:40", 5) + minutes("2024-03-15 15:00", 3)
    s = build(60, ms)
    assert len(s.candles) == 2
    assert s.candles[0].new_session and s.candles[1].new_session
    assert s.candles[1].start == dt("2024-03-15 15:00")


def test_daily_night_joins_following_day_session():
    # Friday night, then Monday day session: one trading day labelled Monday
    ms = minutes("2024-03-15 15:00", 3) + minutes("2024-03-18 08:45", 3) \
        + minutes("2024-03-18 15:00", 2)
    s = build(DAILY, ms)
    assert len(s.candles) == 2
    assert s.candles[0].day == date(2024, 3, 18)
    assert s.candles[0].volume == 60
    assert s.candles[1].day is None  # Monday night: its day session hasn't happened yet


def test_daily_day_sessions_without_night_are_separate_days():
    ms = minutes("2012-03-15 08:45", 3) + minutes("2012-03-16 08:45", 3)
    s = build(DAILY, ms)
    assert [c.day for c in s.candles] == [date(2012, 3, 15), date(2012, 3, 16)]


def test_moving_averages_include_forming_candle():
    s = build(1, minutes("2024-03-15 08:45", 6))  # closes 100..105
    assert s.ma[5][:4] == [None] * 4
    assert s.ma[5][4] == pytest.approx(102)
    assert s.ma[5][5] == pytest.approx(103)
    assert s.ma[20][5] is None
    s5 = build(5, minutes("2024-03-15 08:45", 25))
    assert s5.ma[5][4] == pytest.approx(sum(c.close for c in s5.candles) / 5)


def test_contract_change_marks_roll():
    ms = minutes("2024-03-19 12:40", 5, contract="202403") + \
        [m._replace(contract="202404") for m in minutes("2024-03-19 12:45", 2, price=200)]
    s = build(1, ms)
    assert [c.roll for c in s.candles] == [False] * 5 + [True, False]
    assert build(5, ms).candles[-1].roll


def test_minute_outside_hours_rejected():
    with pytest.raises(ValueError):
        build(1, minutes("2024-03-15 14:00", 1))


# ---- feed ------------------------------------------------------------------------------------

SESSIONS = [  # 2024-03-11 (Mon) .. 03-15 (Fri): night + day each day, 30 minutes per session
    s for d in range(11, 16)
    for s in (f"2024-03-{d - 1:02d} 15:00", f"2024-03-{d:02d} 08:45")
]


@pytest.fixture
def store(tmp_path):
    st = HistoryStore(tmp_path / "history.db")
    rows = []
    for k, open_ in enumerate(SESSIONS):
        rows += [(m.start, m.open, m.high, m.low, m.close, m.volume, "202403")
                 for m in minutes(open_, 30, price=1000 + 100 * k)]
    st.write_csv_rows("TX", rows)
    st.rebuild_sessions("TX")
    yield st
    st.close()


def test_feed_start_reveals_only_history(store):
    feed = ReplayFeed(store, "TX")
    i = feed.find_session(dt("2024-03-13 08:45"))
    feed.start(i)
    assert feed.current.start == dt("2024-03-12 15:29")  # end of the previous session
    assert all(c.last < dt("2024-03-13 08:45") for c in feed.candles)
    assert feed.step() and feed.current.start == dt("2024-03-13 08:45")


def test_find_session_skips_to_next_with_data(store):
    feed = ReplayFeed(store, "TX")
    i = feed.find_session(dt("2024-03-09 08:45"))  # Saturday: no data
    assert feed.sessions[i].open == dt("2024-03-10 15:00")
    assert feed.find_session(dt("2024-03-20 08:45")) is None


def test_step_candle_and_session(store):
    feed = ReplayFeed(store, "TX", interval=5)
    feed.start(feed.find_session(dt("2024-03-13 08:45")))
    feed.step_candle()
    assert feed.current.start == dt("2024-03-13 08:49")
    feed.step()
    feed.step_candle()  # completes the forming candle
    assert feed.current.start == dt("2024-03-13 08:54")
    feed.step_session()
    assert feed.current.start == dt("2024-03-13 09:14")  # last minute of the session
    feed.step_session()  # the whole next session
    assert feed.current.start == dt("2024-03-13 15:29")


def test_steps_past_preloaded_sessions_and_stop_at_end(store, monkeypatch):
    monkeypatch.setattr(replay, "AHEAD_SESSIONS", 1)
    feed = ReplayFeed(store, "TX")
    feed.start(1)
    n = 0
    while feed.step():
        n += 1
    assert n == 30 * (len(SESSIONS) - 1)
    assert feed.current.start == dt("2024-03-15 09:14")
    assert not feed.step_candle() and not feed.step_session()


def test_practice_blocks_going_back(store):
    feed = ReplayFeed(store, "TX", practice=True)
    feed.start(4)
    feed.step()
    before = feed.cursor
    assert not feed.back_candle()
    assert feed.cursor == before


def test_browse_back_candle(store):
    feed = ReplayFeed(store, "TX", interval=5)
    feed.start(3)  # 2024-03-12 08:45
    for _ in range(7):
        feed.step()
    assert feed.candles[-1].start.minute == 50  # 08:45 candle + forming 08:50 candle
    assert feed.back_candle()
    assert feed.current.start == dt("2024-03-12 08:49")
    assert feed.candles[-1].start == dt("2024-03-12 08:45")


def test_interval_switch_keeps_cursor(store):
    feed = ReplayFeed(store, "TX")
    feed.start(3)
    for _ in range(12):
        feed.step()
    cursor = feed.cursor
    feed.set_interval(10)
    assert feed.cursor == cursor
    assert feed.candles[-1].start == dt("2024-03-12 08:55")
    assert feed.candles[-1].last == dt("2024-03-12 08:56")


def test_load_older_keeps_cursor_minute(store, monkeypatch):
    monkeypatch.setattr(replay, "HISTORY_SESSIONS", 2)
    monkeypatch.setattr(replay, "OLDER_CHUNK", 2)
    feed = ReplayFeed(store, "TX")
    feed.start(6)
    current = feed.current
    first = feed.minutes[0].start
    assert feed.load_older()
    assert feed.current == current
    assert feed.minutes[0].start < first


def test_loaded_history_starts_with_whole_trading_day(store, monkeypatch):
    monkeypatch.setattr(replay, "HISTORY_SESSIONS", 3)  # would start at a 日盤 without its 夜盤
    feed = ReplayFeed(store, "TX", interval=DAILY)
    feed.start(6)
    assert session_kind(session_open(feed.minutes[0].start)) is Session.NIGHT


def test_find_session_of_a_kind(store):
    feed = ReplayFeed(store, "TX")
    s = lambda i: feed.sessions[i].open  # noqa: E731
    assert s(feed.find_session(dt("2024-03-09 08:45"), Session.DAY)) == dt("2024-03-11 08:45")
    assert s(feed.find_session(dt("2024-03-09 15:00"), Session.NIGHT)) == dt("2024-03-10 15:00")
    # nothing of that kind later: the last one before
    assert s(feed.find_session(dt("2024-03-20 08:45"), Session.DAY)) == dt("2024-03-15 08:45")
    assert feed.find_session(dt("2024-03-20 08:45")) is None


def test_find_session_when_a_kind_is_missing(tmp_path):
    st = HistoryStore(tmp_path / "h.db")
    st.write_csv_rows("TX", [(m.start, m.open, m.high, m.low, m.close, m.volume, None)
                             for m in minutes("2012-03-15 08:45", 3)])  # 2012: no 夜盤 yet
    st.rebuild_sessions("TX")
    feed = ReplayFeed(st, "TX")
    assert feed.find_session(dt("2012-03-15 15:00"), Session.NIGHT) is None
    assert feed.random_session(random.Random(1), Session.NIGHT) is None
    st.close()


def test_random_session_of_a_kind(store):
    feed = ReplayFeed(store, "TX")
    for seed in range(30):
        i = feed.random_session(random.Random(seed), Session.NIGHT)
        assert feed.sessions[i].kind is Session.NIGHT and i > 0


def test_random_session_never_first_and_has_history(store):
    feed = ReplayFeed(store, "TX")
    picks = {feed.random_session(random.Random(seed)) for seed in range(50)}
    assert 0 not in picks and picks <= set(range(1, len(SESSIONS)))


# ---- multi-hour and multi-day candles ------------------------------------------------------------

from simtrade.market.replay import INTERVALS, interval_name, is_daily, trading_day_ordinals  # noqa: E402


def test_interval_names_and_kinds():
    assert [interval_name(i) for i in INTERVALS] == [
        "1分", "5分", "10分", "15分", "30分", "1時", "5時", "10時", "15時", "30時",
        "1日", "5日", "10日", "15日", "30日"]
    assert [i for i in INTERVALS if is_daily(i)] == [DAILY * n for n in (1, 5, 10, 15, 30)]


def test_hour_candles_stay_within_a_session():
    night = minutes("2024-03-14 15:00", 840)
    day = minutes("2024-03-15 08:45", 300)
    five = build(300, night + day)
    assert [c.start for c in five.candles] == [dt("2024-03-14 15:00"), dt("2024-03-14 20:00"),
                                               dt("2024-03-15 01:00"), dt("2024-03-15 08:45")]
    assert five.candles[2].last == dt("2024-03-15 04:59")
    assert [c.start for c in build(600, night + day).candles] == [
        dt("2024-03-14 15:00"), dt("2024-03-15 01:00"), dt("2024-03-15 08:45")]
    for hours in (15, 30):  # longer than any session: one candle per session
        assert len(build(hours * 60, night + day).candles) == 2


@pytest.fixture
def week_store(tmp_path):
    """Two weeks of 夜盤 + 日盤, 5 minutes each (2024-03-04 .. 03-15)."""
    st = HistoryStore(tmp_path / "w.db")
    rows = []
    d = date(2024, 3, 4)
    while d <= date(2024, 3, 15):
        if d.weekday() < 5:
            prev = d - timedelta(days=3 if d.weekday() == 0 else 1)
            for m in minutes(f"{prev} 15:00", 5) + minutes(f"{d} 08:45", 5):
                rows.append((m.start, m.open, m.high, m.low, m.close, m.volume, None))
        d += timedelta(days=1)
    st.write_csv_rows("TX", rows)
    st.rebuild_sessions("TX")
    yield st
    st.close()


def test_trading_day_ordinals(week_store):
    ords = trading_day_ordinals(week_store.sessions("TX"))
    assert ords[dt("2024-03-01 15:00")] == ords[dt("2024-03-04 08:45")] == 0  # Friday night + Monday
    assert ords[dt("2024-03-15 08:45")] == 9


def test_n_day_candles_group_trading_days_wherever_loading_starts(week_store, monkeypatch):
    feed = ReplayFeed(week_store, "TX", interval=5 * DAILY)
    feed.start(len(feed.sessions) - 1)
    while feed.step():
        pass
    assert [c.day for c in feed.candles] == [date(2024, 3, 4), date(2024, 3, 11)]  # Monday-Friday weeks
    assert feed.candles[-1].volume == 5 * 2 * 5 * 10  # 5 days x 2 sessions x 5 minutes x 10
    # minutes loaded only from mid-week: older sessions come from their summaries, same candles
    monkeypatch.setattr(replay, "HISTORY_SESSIONS", 3)
    part = ReplayFeed(week_store, "TX", interval=5 * DAILY)
    part.start(len(part.sessions) - 1)
    while part.step():
        pass
    key = lambda c: (c.start, c.day, c.open, c.high, c.low, c.close, c.volume)  # noqa: E731
    assert [key(c) for c in part.candles] == [key(c) for c in feed.candles]
    assert not part.can_load_older and not part.load_older()  # nothing more to load for day charts


def test_n_day_candles_without_ordinals_count_from_the_first_day():
    ms = []
    for k in range(4):  # four day sessions without 夜盤 (as before 2017)
        ms += minutes(f"2012-03-{12 + k:02d} 08:45", 3)
    s = build(2 * DAILY, ms)
    assert [c.day for c in s.candles] == [date(2012, 3, 12), date(2012, 3, 14)]


def test_step_candle_completes_a_multi_day_candle(week_store):
    feed = ReplayFeed(week_store, "TX", interval=5 * DAILY)
    feed.start(1)  # Monday 2024-03-04 日盤 (its 夜盤 is history)
    feed.step_candle()
    assert feed.current.start == dt("2024-03-08 08:49")  # the rest of the first week



def test_session_summaries_are_stored_and_kept_up_to_date(week_store):
    s = week_store.sessions("TX")[0]  # 2024-03-01 夜盤: closes 100..104, opens one below
    assert (s.o, s.h, s.l, s.c, s.v) == (99, 105, 98, 104, 50)
    from simtrade.core.models import Bar
    week_store.add_live([(Bar("TX", dt("2024-03-01 15:05"), date(2024, 3, 4), Session.NIGHT,
                              104, 120, 90, 110, 7), False)])
    s = week_store.sessions("TX")[0]
    assert (s.h, s.l, s.c, s.v, s.bars) == (120, 90, 110, 57, 6)


def test_old_sessions_table_is_rebuilt_with_summaries(tmp_path):
    import sqlite3
    st = HistoryStore(tmp_path / "old.db")
    st.write_csv_rows("TX", [(m.start, m.open, m.high, m.low, m.close, m.volume, "202403")
                             for m in minutes("2024-03-15 08:45", 3)])
    st.close()
    conn = sqlite3.connect(tmp_path / "old.db")  # the sessions table as the previous version made it
    conn.execute("DROP TABLE sessions")
    conn.execute("CREATE TABLE sessions (product TEXT, open TEXT, first TEXT, last TEXT, bars INTEGER,"
                 " PRIMARY KEY (product, open)) WITHOUT ROWID")
    conn.execute("INSERT INTO sessions VALUES ('TX', '2024-03-15 08:45', '2024-03-15 08:45', '2024-03-15 08:47', 3)")
    conn.commit()
    conn.close()
    st = HistoryStore(tmp_path / "old.db")
    (s,) = st.sessions("TX")
    assert (s.bars, s.o, s.h, s.l, s.c, s.v, s.contract) == (3, 99, 103, 98, 102, 30, "202403")
    st.close()
