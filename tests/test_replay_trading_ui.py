"""Replay window: practice trading (phase 2) and 檢討 (phase 1.5), run offscreen."""
import os
import random
from datetime import datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import QApplication, QLabel

from simtrade.app import build_context
from simtrade.core.models import OrderStatus, Side
from simtrade.ui.ladder import COL_BID, COL_ASK, COL_BUY_ORD, COL_SELL_ORD
from simtrade.ui.replay_panels import mask_contracts
from simtrade.ui.replay_window import (BROWSE, MAIN_RECORD, PRACTICE, REVIEW, MainAccount, ReplayWindow,
                                       RunInfo, list_runs)

from .conftest import FakeClock
from .test_replay_ui import store  # noqa: F401  (fixture: TX bars, 2024-03-10 .. 03-15)

LEFT, RIGHT = Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(qapp, store, tmp_path):  # noqa: F811
    w = ReplayWindow(store, random.Random(3), starting_balance=1_000_000, runs_dir=tmp_path / "runs",
                     now=lambda: datetime(2026, 11, 26, 14, 30))
    w.resize(1500, 800)
    w.show()
    yield w
    w.close()


def start(w, day=13, mode=PRACTICE):
    w.mode.setCurrentIndex(w.mode.findData(mode))
    w.date.setDate(QDate(2024, 3, day))
    w.session.setCurrentIndex(0)
    w.start_selected()


def click(w, price, col, button=LEFT):
    w.trade_panel._on_cell(price, col, button)


# ---- practice ---------------------------------------------------------------------------------

def test_practice_shows_trade_panel_and_marks_bar_range(win):
    start(win)
    assert win.side.isVisible() and win.side.currentWidget() is win.trade_panel
    win.btn_minute.click()
    bar = win.feed.current
    m = win.trade_panel.model
    assert m.bar_range == (bar.low, bar.high)
    assert m.data(m.index(m.row_of(bar.high), COL_ASK)) == "高"
    assert m.data(m.index(m.row_of(bar.low), COL_BID)) == "低"


def test_practice_order_in_range_fills_and_shows_on_chart(win):
    start(win)
    win.btn_minute.click()
    bar = win.feed.current
    click(win, bar.low, COL_BUY_ORD)
    eng = win.run.engine
    assert [(f.side, f.price) for f in eng.account.fills] == [(Side.BUY, bar.low)]
    assert len(win.chart.marks) == 1 and win.chart.marks[0].opening
    assert win.trade_panel.lbl_pos.text() == "+1"
    click(win, bar.low - 50, COL_BUY_ORD)              # rests: drawn as a line
    assert [ln.end for ln in win.chart.lines] == [None]
    click(win, bar.low - 50, COL_BUY_ORD, RIGHT)        # right click cancels; same minute: no line left
    assert win.chart.lines == []
    win.chart.grab()


def test_resting_order_fills_as_minutes_are_revealed(win):
    start(win)
    win.btn_minute.click()
    first = win.feed.current
    click(win, first.high + 3, COL_SELL_ORD)  # the test data rises every minute
    order = next(iter(win.run.engine.orders.values()))
    assert order.status is OrderStatus.WORKING
    win.btn_candle.click()
    for _ in range(4):
        win._tick()
    assert order.status is OrderStatus.FILLED


def test_no_orders_before_first_bar_of_run(win):
    start(win)
    click(win, 1000, COL_BUY_ORD)
    assert not win.run.engine.account.fills


def test_end_practice_saves_run_and_disables_trading(win, tmp_path):
    start(win)
    win.btn_minute.click()
    click(win, win.feed.current.low, COL_BUY_ORD)
    win.btn_end.click()
    assert win.run.finished and not win.trade_panel.ladder.isEnabled()
    assert "紀錄已儲存" in win.statusBar().currentMessage()
    (run,) = list_runs(tmp_path / "runs")
    assert run.product == "TX" and run.start == datetime(2024, 3, 13, 8, 45)
    # the chart can now go back; the overlay follows the replay time
    win.btn_back.click()
    win.feed.seek(datetime(2024, 3, 12, 15, 0))
    win._refresh()
    assert win.chart.marks == []


def test_run_without_orders_is_not_kept(win, tmp_path):
    start(win)
    win.btn_minute.click()
    win.btn_end.click()
    assert list_runs(tmp_path / "runs") == []
    assert "未儲存" in win.statusBar().currentMessage()


def test_starting_another_run_finishes_the_previous(win, tmp_path):
    start(win)
    win.btn_minute.click()
    click(win, win.feed.current.low, COL_BUY_ORD)
    first = win.run
    start(win, 14, BROWSE)
    assert first.finished and win.run is None and not win.side.isVisible()
    assert len(list_runs(tmp_path / "runs")) == 1


def test_hidden_dates_mask_contract_codes(win):
    win.mode.setCurrentIndex(win.mode.findData(PRACTICE))
    win.btn_random.click()
    win.btn_minute.click()
    click(win, win.feed.current.low, COL_BUY_ORD)
    assert "TXFC4" not in win.trade_panel.msg.text() and "TMF" in win.trade_panel.msg.text()
    assert mask_contracts("成交 買 TMFC4 1口") == "成交 買 TMF 1口"


# ---- review: saved practice runs -------------------------------------------------------------------

def test_review_a_saved_run(win):
    start(win)
    win.btn_minute.click()
    click(win, win.feed.current.low, COL_BUY_ORD)
    win.btn_minute.click()
    win.btn_minute.click()
    click(win, win.feed.current.high, COL_SELL_ORD)
    win.btn_end.click()

    win.mode.setCurrentIndex(win.mode.findData(REVIEW))
    assert isinstance(win.record.currentData(), RunInfo)
    assert not win.date.isEnabled() and not win.btn_random.isEnabled()
    win.start_selected()
    assert win.side.currentWidget() is win.review_panel and win.feed.current.start < datetime(2024, 3, 13, 8, 45)
    assert win.chart.marks == []
    win.review_panel.btn_next.click()
    assert win.feed.current.start == datetime(2024, 3, 13, 8, 45) and len(win.chart.marks) == 1
    assert win.review_panel.positions.rowCount() == 1
    win.review_panel.btn_next.click()
    assert win.feed.current.start == datetime(2024, 3, 13, 8, 47)
    assert win.review_panel.trades.rowCount() == 1 and win.review_panel.positions.rowCount() == 0
    win.review_panel.btn_prev.click()
    assert win.feed.current.start == datetime(2024, 3, 13, 8, 45)
    assert win.review_panel.trades.rowCount() == 0
    win.chart.grab()


def test_review_without_records(win):
    win.mode.setCurrentIndex(win.mode.findData(REVIEW))
    assert win.record.count() == 0 and win.product.count() == 0
    assert not win.btn_start.isEnabled()


# ---- review: the main window's account --------------------------------------------------------------

def test_review_main_account_day(qapp, tmp_path):
    clock = FakeClock(datetime(2026, 11, 26, 10, 0, 5))
    ctx = build_context(tmp_path, clock=clock, rng=random.Random(1))
    src = ctx.source
    src.mode = "manual"
    for k in range(6):  # six recorded minutes; a trade in the 3rd
        clock.now = datetime(2026, 11, 26, 10, k, 5)
        src.move(1)
        for q in src.current():
            ctx.bars.on_quote(q)
            ctx.engine.update_quote(q)
        if k == 2:
            ctx.engine.place_market("TMF", Side.BUY, 1)
    main = MainAccount(ctx.storage.conn, ctx.engine, ctx.save_bars)
    w = ReplayWindow(ctx.history, runs_dir=tmp_path / "runs", main_account=main)
    w.mode.setCurrentIndex(w.mode.findData(REVIEW))
    assert w.record.currentData() == MAIN_RECORD
    w.product.setCurrentIndex(w.product.findData("TMF"))
    w.date.setDate(QDate(2026, 11, 26))
    w.start_selected()
    assert w.feed is not None and w.feed.current is None
    w.review_panel.btn_next.click()
    assert w.feed.current.start == datetime(2026, 11, 26, 10, 2)
    assert len(w.chart.marks) == 1 and w.review_panel.positions.rowCount() == 1
    assert "主視窗記錄的 K 線" in w.lbl_source.text()
    w.close()
    ctx.shutdown()


# ---- frequency drop-downs, default speed, 回放設定 ---------------------------------------------------

def items(combo):
    return [combo.itemText(i) for i in range(combo.count())]


def test_frequency_is_number_and_unit_drop_downs(win):
    from simtrade.market.replay import DAILY
    assert items(win.freq_num) == ["1", "5", "10", "15", "30"] and items(win.freq_unit) == ["分", "時", "日"]
    start(win, mode=BROWSE)
    win.freq_num.setCurrentIndex(win.freq_num.findData(15))
    assert win.interval == 15 and win.feed.interval == 15 and win.chart.interval == 15
    win.freq_unit.setCurrentIndex(1)                       # 15 時: the number is kept
    assert items(win.freq_num) == ["1", "5", "10", "15", "30"] and win.freq_num.isEnabled()
    assert win.feed.interval == 15 * 60
    win.freq_unit.setCurrentIndex(2)
    assert win.feed.interval == 15 * DAILY
    win.freq_num.setCurrentIndex(win.freq_num.findData(5))
    assert win.feed.interval == 5 * DAILY
    win.freq_unit.setCurrentIndex(0)
    assert win.feed.interval == 5
    win.select_interval(30)
    assert (win.freq_num.currentText(), win.freq_unit.currentText(), win.feed.interval) == ("30", "分", 30)
    win.select_interval(10 * 60)
    assert (win.freq_num.currentText(), win.freq_unit.currentText()) == ("10", "時")
    win.select_interval(30 * DAILY)
    assert (win.freq_num.currentText(), win.freq_unit.currentText()) == ("30", "日")
    win.chart.grab()


def test_default_speed_is_two_seconds_a_bar(win):
    assert win.speed.currentData() == 2 and win.speed.currentText() == "2 秒／根"
    start(win)
    win.btn_play.click()
    assert win.timer.interval() == 2000
    win.btn_play.click()


def test_practice_balance_setting(win, store, tmp_path):  # noqa: F811
    from simtrade.ui.replay_window import ReplaySettingsDialog
    assert win.starting_balance == 1_000_000      # not set yet: the value from the app
    win.set_practice_balance(250_000)
    assert win.starting_balance == 250_000 and "250,000" in win.statusBar().currentMessage()
    start(win)
    assert win.run.engine.account.cash == 250_000
    again = ReplayWindow(store, runs_dir=tmp_path / "runs", starting_balance=1_000_000)  # remembered
    assert again.starting_balance == 250_000
    again.close()
    dlg = ReplaySettingsDialog(win.starting_balance, win.specs, win)
    assert dlg.balance.value() == 250_000 and dlg.windowTitle() == "回放設定"
    assert any("微型臺指 35,050" in lb.text() for lb in dlg.findChildren(QLabel))
    menus = [a.text() for a in win.menuBar().actions()]
    assert menus == ["檔案", "設定"]
