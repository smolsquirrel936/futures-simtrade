"""Time-axis labels anchored to round times, and the remembered import path."""
import os
from datetime import datetime, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from simtrade.market.replay import DAILY, CandleSeries, Minute
from simtrade.storage.history import HistoryStore
from simtrade.ui.candle_chart import time_labels

W = lambda text: 7 * len(text)  # noqa: E731  (fake font: 7 px per character)


def minutes(start: str, n: int, skip=()):
    t0 = datetime.fromisoformat(start)
    return [Minute(t0 + timedelta(minutes=k), 100, 101, 99, 100, 1) for k in range(n) if k not in skip]


def candles(interval, ms):
    s = CandleSeries(interval)
    for m in ms:
        s.add(m)
    return s.candles


DAY = minutes("2024-03-15 08:45", 300)                       # one 日盤
NIGHT = minutes("2024-03-15 15:00", 840)                     # 夜盤 across midnight


def by_time(labels):
    return {lb.time: lb for lb in labels}


def test_one_minute_labels_every_15_minutes_from_the_open():
    cs = candles(1, DAY)
    labels = time_labels(cs, 0, len(cs), 1, 8.0, False, W)
    assert [lb.text for lb in labels[:3]] == ["03/15 08:45", "09:00", "09:15"]
    nine = by_time(labels)[datetime(2024, 3, 15, 9, 0)]
    assert nine.pos == 15  # centred on the 09:00 candle


def test_labels_keep_position_and_text_while_scrolling():
    cs = candles(1, DAY + NIGHT)
    a = by_time(time_labels(cs, 100, 400, 1, 8.0, False, W))
    b = by_time(time_labels(cs, 130, 430, 1, 8.0, False, W))
    shared = set(a) & set(b)
    assert len(shared) > 10
    assert all(a[t] == b[t] for t in shared)


def test_zooming_out_uses_a_larger_multiple_of_15_minutes():
    cs = candles(1, DAY)
    labels = time_labels(cs, 0, len(cs), 1, 2.0, False, W)  # 15 min = 30 px: too dense
    assert {lb.time.minute for lb in labels} == {0}          # hourly
    assert labels[0].text == "03/15 09:00"
    wide = time_labels(cs, 0, len(cs), 1, 0.7, False, W)  # 2 hours = 84 px
    assert all(lb.time.hour % 2 == 0 and lb.time.minute == 0 for lb in wide)


def test_round_time_inside_a_longer_candle_is_interpolated():
    cs = candles(10, DAY)  # 08:45, 08:55, 09:05, ...: 09:00 lies inside the 08:55 candle
    labels = by_time(time_labels(cs, 0, len(cs), 10, 60.0, False, W))  # 15 min = 90 px
    assert labels[datetime(2024, 3, 15, 9, 0)].pos == pytest.approx(1 - 0.5 + 5.5 / 10)
    assert labels[datetime(2024, 3, 15, 9, 15)].text == "09:15"


def test_date_shown_on_the_first_label_of_each_date():
    cs = candles(1, NIGHT)
    texts = [lb.text for lb in time_labels(cs, 0, len(cs), 1, 1.0, False, W)]
    assert texts[0].startswith("03/15 ")
    assert "03/16 00:00" in texts
    assert sum("/" in t for t in texts) == 2


def test_date_shown_at_each_session_open():
    cs = candles(1, minutes("2024-03-15 03:00", 120) + DAY)  # end of a 夜盤, then the 日盤
    texts = [lb.text for lb in time_labels(cs, 0, len(cs), 1, 8.0, False, W)]
    assert texts[0] == "03/15 03:00" and "03/15 08:45" in texts and "09:00" in texts


def test_hidden_dates_show_times_only():
    cs = candles(1, NIGHT)
    assert all("/" not in lb.text for lb in time_labels(cs, 0, len(cs), 1, 8.0, True, W))
    assert time_labels(candles(DAILY, DAY + NIGHT), 0, 2, DAILY, 8.0, True, W) == []


def test_overlapping_label_dropped_the_same_way_from_any_start():
    # 09:01-09:14 had no trades: the 09:00 and 09:15 candles are neighbours
    cs = candles(1, minutes("2024-03-15 08:45", 60, skip=range(16, 30)))
    for lo in (0, 5, 16):  # from 16 the 09:00 candle (index 15) is out of view, yet 09:15 stays dropped
        times = [lb.time for lb in time_labels(cs, lo, len(cs), 1, 8.0, False, W)]
        assert (datetime(2024, 3, 15, 9, 0) in times) == (lo <= 15)
        assert datetime(2024, 3, 15, 9, 15) not in times
        assert datetime(2024, 3, 15, 9, 30) in times


def test_forming_candle_has_no_label_for_times_not_reached_yet():
    # 60-minute candles at the widest zoom: 2-hour labels. The 09:45 candle contains 10:00.
    early = candles(60, minutes("2024-03-15 08:45", 66))   # forming 09:45 candle, last minute 09:50
    assert time_labels(early, 0, 2, 60, 40.0, False, W) == []
    later = candles(60, minutes("2024-03-15 08:45", 81))   # last minute 10:05
    assert [lb.time for lb in time_labels(later, 0, 2, 60, 40.0, False, W)] == [datetime(2024, 3, 15, 10, 0)]


def test_daily_labels_mark_months():
    ms = []
    d = datetime(2024, 1, 2, 8, 45)
    while d < datetime(2024, 5, 1):
        if d.weekday() < 5:
            ms += minutes(d.isoformat(sep=" "), 2)
        d += timedelta(days=1)
    cs = candles(DAILY, ms)
    labels = time_labels(cs, 0, len(cs), DAILY, 6.0, False, W)  # 5 days * 6 px too dense: months
    assert [lb.text for lb in labels] == ["2024/02", "2024/03", "2024/04"]
    assert cs[int(labels[0].pos)].day.day == 1  # 2024-02-01 is a Thursday
    weekly = time_labels(cs, 0, len(cs), DAILY, 20.0, False, W)
    assert all(cs[int(lb.pos)].day.weekday() == 0 for lb in weekly[1:])  # Mondays (no holidays here)


# ---- remembered import path ---------------------------------------------------------------------

def test_last_import_path_is_remembered(tmp_path):
    from PyQt6.QtWidgets import QApplication
    from simtrade.ui.replay_window import ReplayWindow
    app = QApplication.instance() or QApplication([])  # keep a reference, or Qt aborts
    csv = tmp_path / "TXF_RPT_minute.csv"
    csv.write_text("datetime,open,high,low,close,volume\n", encoding="utf-8")
    store = HistoryStore(tmp_path / "history.db")
    w = ReplayWindow(store)
    assert w.import_start_path() == ""
    w.start_import(str(csv), "TX").wait(10_000)
    app.processEvents()  # deliver the worker's result
    w.close()
    store.close()

    store = HistoryStore(tmp_path / "history.db")  # survives a restart
    w = ReplayWindow(store)
    assert w.import_start_path() == str(csv)
    csv.unlink()
    assert w.import_start_path() == str(tmp_path)  # file gone: its folder
    w.close()
    store.close()



def test_long_candles_label_calendar_days():
    ms = []
    for d in range(11, 16):
        ms += minutes(f"2024-03-{d - 1:02d} 15:00", 840) + minutes(f"2024-03-{d:02d} 08:45", 300)
    cs = candles(300, ms)  # 5-hour candles: 4 a trading day
    labels = time_labels(cs, 0, len(cs), 300, 12.0, False, W)
    assert labels and all("/" in lb.text and ":" not in lb.text for lb in labels)
    assert time_labels(cs, 0, len(cs), 300, 12.0, True, W) == []  # hidden dates: nothing to show


def test_thirty_day_candles_label_years():
    from simtrade.market.replay import DAILY as D
    ms, d = [], datetime(2020, 1, 2, 8, 45)
    while d < datetime(2024, 1, 1):
        if d.weekday() < 5:
            ms += minutes(d.isoformat(sep=" "), 1)
        d += timedelta(days=1)
    cs = candles(30 * D, ms)
    assert [lb.text for lb in time_labels(cs, 0, len(cs), 30 * D, 12.0, False, W)] == ["2021", "2022", "2023"]
