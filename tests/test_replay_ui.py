"""Replay window and candle chart, run offscreen."""
import csv
import os
import random
from datetime import datetime, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QDate, QPointF, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QApplication

from simtrade.market.replay import DAILY, INTERVALS
from simtrade.storage.history import HistoryStore
from simtrade.ui.replay_window import BROWSE, PRACTICE, ReplayWindow

from .test_replay import SESSIONS, minutes


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def store(tmp_path):
    st = HistoryStore(tmp_path / "history.db")
    rows = []
    for k, open_ in enumerate(SESSIONS):
        rows += [(m.start, m.open, m.high, m.low, m.close, m.volume, "202403" if k < 6 else "202404")
                 for m in minutes(open_, 30, price=1000 + 10 * k)]
    st.write_csv_rows("TX", rows)
    st.rebuild_sessions("TX")
    yield st
    st.close()


@pytest.fixture
def win(qapp, store):
    w = ReplayWindow(store, random.Random(3))
    w.resize(1200, 700)
    w.show()
    yield w
    w.close()


def start_at(w, day: int, mode=BROWSE, night=False):
    w.mode.setCurrentIndex(w.mode.findData(mode))
    w.date.setDate(QDate(2024, 3, day))
    w.session.setCurrentIndex(1 if night else 0)
    w.start_selected()


def test_empty_history_asks_for_import(qapp, tmp_path):
    st = HistoryStore(tmp_path / "empty.db")
    w = ReplayWindow(st)
    assert w.product.count() == 0 and "匯入" in w.statusBar().currentMessage()
    w.start_random()
    assert w.feed is None and not w.btn_play.isEnabled()
    w.close()
    st.close()


def test_start_shows_history_up_to_the_start(win):
    start_at(win, 13)
    assert win.feed.current.start == datetime(2024, 3, 12, 15, 29)
    assert "2024-03-12 15:29" in win.lbl_time.text()
    assert win.chart.candles[-1].last == datetime(2024, 3, 12, 15, 29)
    win.btn_minute.click()
    assert win.feed.current.start == datetime(2024, 3, 13, 8, 45)


def test_missing_session_moves_to_next_of_the_same_kind(win):
    start_at(win, 9)  # Saturday 日盤: the Sunday-night 夜盤 is skipped, Monday's 日盤 is used
    assert win.run_session.open == datetime(2024, 3, 11, 8, 45)
    assert "改從" in win.statusBar().currentMessage()
    assert "日盤" in win.last_notice and "2024-03-11" in win.last_notice  # a box, not only the status bar


def test_night_request_gets_a_night_session(win):
    start_at(win, 9, night=True)
    assert win.run_session.open == datetime(2024, 3, 10, 15, 0)
    start_at(win, 20, night=True)  # after the data: the last 夜盤 before it
    assert win.run_session.open == datetime(2024, 3, 14, 15, 0)
    assert "2024-03-14 夜盤" in win.last_notice


def test_random_start_respects_the_chosen_session(win):
    for night, kind in ((False, "08:45"), (True, "15:00")):
        win.session.setCurrentIndex(1 if night else 0)
        for _ in range(8):
            win.btn_random.click()
            assert f"{win.run_session.open:%H:%M}" == kind


def test_setup_boxes_fit_their_text(win):
    from PyQt6.QtWidgets import QComboBox
    assert win.product.sizeAdjustPolicy() is QComboBox.SizeAdjustPolicy.AdjustToContents
    assert win.product.sizeHint().width() >= win.product.fontMetrics().horizontalAdvance("TX　臺股期貨")
    assert win.date.minimumWidth() > win.date.fontMetrics().horizontalAdvance("2024-03-15")


def test_interval_buttons_rebuild_candles(win):
    start_at(win, 13)
    win.btn_session.click()
    for iv in INTERVALS:
        win.select_interval(iv)
        assert win.feed.interval == iv and win.chart.interval == iv
        assert win.chart.grab().width() > 0  # paints without error
    assert win.feed.current.start == datetime(2024, 3, 13, 9, 14)
    assert win.chart.candles[-1].day is not None  # daily


def test_practice_blocks_back_and_mode_switch(win):
    start_at(win, 13, PRACTICE)
    win.btn_candle.click()
    assert not win.btn_back.isEnabled() and not win.mode.isEnabled() and win.btn_end.isEnabled()
    cursor = win.feed.cursor
    win.back_candle()
    assert win.feed.cursor == cursor
    win.btn_end.click()
    assert not win.feed.practice and win.btn_back.isEnabled() and win.mode.isEnabled()
    win.btn_back.click()
    assert win.feed.cursor < cursor


def test_random_practice_hides_dates_until_end(win):
    win.mode.setCurrentIndex(win.mode.findData(PRACTICE))
    win.btn_random.click()
    assert win.hide_dates and win.chart.hide_dates
    assert "2024" not in win.lbl_time.text()
    assert "日期隱藏" in win.lbl_mode.text()
    win.btn_end.click()
    assert not win.hide_dates and "2024" in win.lbl_time.text()
    assert win.run_session.label in win.statusBar().currentMessage()


def test_random_browse_shows_dates(win):
    win.mode.setCurrentIndex(win.mode.findData(BROWSE))
    win.btn_random.click()
    assert not win.hide_dates and "隨機起點" in win.statusBar().currentMessage()


def test_play_ticks_and_speed(win):
    start_at(win, 13)
    win.speed.setCurrentIndex(0)  # 0.5 s
    win.btn_play.click()
    assert win.timer.isActive() and win.timer.interval() == 500 and "暫停" in win.btn_play.text()
    win.speed.setCurrentIndex(win.speed.count() - 1)
    assert win.timer.interval() == 30_000
    win._tick()
    assert win.feed.current.start == datetime(2024, 3, 13, 8, 45)
    win.btn_play.click()
    assert not win.timer.isActive()


def test_end_of_data_stops_and_ends_practice(win):
    start_at(win, 15, PRACTICE)
    win.btn_play.click()
    for _ in range(40):
        win._tick()
    assert not win.timer.isActive() and not win.feed.practice
    assert "資料結束" in win.statusBar().currentMessage()


def test_chart_scroll_zoom_crosshair_and_roll_marker(win):
    start_at(win, 14)
    win.btn_session.click()
    chart = win.chart
    assert any(c.roll for c in chart.candles)
    slot = chart.slot
    pos = QPointF(400, 200)
    chart.mouseMoveEvent(QMouseEvent(QMouseEvent.Type.MouseMove, pos, Qt.MouseButton.NoButton,
                                     Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
    chart.grab()
    chart.mousePressEvent(QMouseEvent(QMouseEvent.Type.MouseButtonPress, pos, Qt.MouseButton.LeftButton,
                                      Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
    to = QPointF(400 + slot * 10, 200)
    chart.mouseMoveEvent(QMouseEvent(QMouseEvent.Type.MouseMove, to, Qt.MouseButton.NoButton,
                                     Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
    chart.mouseReleaseEvent(QMouseEvent(QMouseEvent.Type.MouseButtonRelease, to, Qt.MouseButton.LeftButton,
                                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
    assert chart.offset == 10
    win.btn_minute.click()      # a new candle arrives: the scrolled view stays put
    assert chart.offset == 11
    win.btn_latest.click()
    assert chart.offset == 0


def test_scrolling_to_oldest_loads_more(win, monkeypatch):
    from simtrade.market import replay
    monkeypatch.setattr(replay, "HISTORY_SESSIONS", 2)
    start_at(win, 15)
    before = len(win.feed.minutes)
    win.chart.offset = len(win.chart.candles) - 1
    win.chart.grab()
    QApplication.processEvents()
    assert len(win.feed.minutes) > before


def test_import_through_worker(qapp, tmp_path):
    st = HistoryStore(tmp_path / "h.db")
    w = ReplayWindow(st)
    path = tmp_path / "TXF_test.csv"
    t0 = datetime(2024, 3, 15, 8, 45)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        wr = csv.writer(fh)
        wr.writerow(["datetime", "contract", "open", "high", "low", "close", "volume"])
        for k in range(20):
            wr.writerow([f"{t0 + timedelta(minutes=k):%Y-%m-%d %H:%M:%S}", "202403", 1, 2, 0, 1, 1])
    results = []
    worker = w.start_import(str(path), "TX")
    worker.done.connect(results.append)
    worker.wait(10_000)
    for _ in range(20):
        QApplication.processEvents()
    assert results and results[0].imported == 20
    assert w.product.currentData() == "TX" and w._worker is None
    w.close()
    st.close()


def test_main_window_opens_replay(qapp, tmp_path):
    from simtrade.app import build_context
    from simtrade.ui.main_window import MainWindow
    from .conftest import FakeClock
    ctx = build_context(tmp_path, clock=FakeClock(datetime(2026, 11, 26, 10, 0)), rng=random.Random(1))
    mw = MainWindow(ctx)
    mw.open_replay()
    assert mw._replay is not None and mw._replay.isVisible()
    mw.close()
    assert not mw._replay.isVisible()


def test_default_zoom_is_large(win):
    from simtrade.ui.candle_chart import DEFAULT_SLOT
    start_at(win, 15)
    win.chart.slot = 3.0
    start_at(win, 14)  # every new run starts at the default zoom, following the latest candle
    assert win.chart.slot == DEFAULT_SLOT == 12.0 and win.chart.offset == 0


def test_scrollbar_follows_and_scrolls_the_chart(win):
    start_at(win, 14)
    win.btn_session.click()
    chart, sb = win.chart, win.chart.scrollbar
    assert sb.isVisible() and sb.maximum() == chart.max_offset() > 0
    assert sb.value() == sb.maximum() and sb.pageStep() == chart.visible_count()
    sb.setValue(sb.maximum() - 20)                     # drag the bar back 20 candles
    assert chart.offset == 20
    win.btn_minute.click()                             # a new candle: the view stays, the bar follows
    assert chart.offset == 21 and sb.value() == sb.maximum() - 21
    win.btn_latest.click()
    assert chart.offset == 0 and sb.value() == sb.maximum()
    from PyQt6.QtCore import QPoint, QPointF
    from PyQt6.QtGui import QWheelEvent
    sb.setValue(sb.maximum() - 5)
    chart.wheelEvent(QWheelEvent(QPointF(200, 200), QPointF(200, 200), QPoint(0, 0), QPoint(0, -120),
                                 Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                 Qt.ScrollPhase.NoScrollPhase, False))  # zoom out: still in sync
    assert sb.maximum() == chart.max_offset() and sb.value() == sb.maximum() - chart.offset


def test_scrollbar_left_end_loads_older_data(win, monkeypatch):
    from simtrade.market import replay
    monkeypatch.setattr(replay, "HISTORY_SESSIONS", 2)
    start_at(win, 15)
    sb = win.chart.scrollbar
    before_max, before_minutes = sb.maximum(), len(win.feed.minutes)
    sb.setValue(0)
    win.chart.grab()
    QApplication.processEvents()
    assert len(win.feed.minutes) > before_minutes and sb.maximum() > before_max
    assert sb.value() > 0  # more history now lies to the left of the same view
