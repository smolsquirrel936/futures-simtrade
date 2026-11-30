"""Smoke tests for the Qt window, run offscreen."""
import os
import random
from datetime import datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from simtrade.app import build_context
from simtrade.core.models import OrderStatus, OrderType, Side
from simtrade.ui.ladder import COL_BUY_MIT, COL_BUY_ORD, COL_PRICE, COL_SELL_MIT, COL_SELL_ORD

from .conftest import FakeClock

LEFT, RIGHT = Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(qapp, tmp_path):
    from simtrade.ui.main_window import MainWindow
    clock = FakeClock(datetime(2026, 11, 26, 10, 0))
    ctx = build_context(tmp_path, clock=clock, rng=random.Random(1))
    ctx.source.mode = "manual"  # deterministic prices
    w = MainWindow(ctx)
    w.symbol.setCurrentIndex(w.symbol.findData("TMF"))
    yield w
    w.close()


def last(w) -> int:
    return w.engine.quotes["TMF"].last


def test_limit_rows_pinned_and_last_centered(window):
    m = window.model
    q = window.engine.quotes["TMF"]
    assert m.rowCount() == m.rows
    assert m.price_at(0) == m.up and m.data(m.index(0, 4)) == "漲停"
    assert m.price_at(m.rows - 1) == m.down and m.data(m.index(m.rows - 1, 2)) == "跌停"
    assert m.row_of(q.last) == m.center_row
    assert m.data(m.index(m.center_row, COL_PRICE)) == f"{q.last:,}"
    # the window is contiguous between the pinned rows
    prices = [m.price_at(r) for r in range(1, m.rows - 1)]
    assert prices == list(range(prices[0], prices[0] - len(prices), -1))


def test_auto_center_keeps_last_on_center_row(window):
    m = window.model
    for ticks in (1, 1, -3, 5, -1, 8, -8, 2):
        window.move_price(ticks)
        window._refresh()
        assert m.row_of(last(window)) == m.center_row


def test_auto_center_off_holds_window_then_space_recenters(window):
    m = window.model
    window.auto_center.setChecked(False)
    center = m.center
    window.move_price(4)
    window._refresh()
    assert m.center == center and m.row_of(last(window)) == m.center_row - 4
    window.recenter()
    assert m.row_of(last(window)) == m.center_row


def test_wheel_and_page_move_window(window):
    m = window.model
    window.auto_center.setChecked(False)
    center = m.center
    m.shift(3)
    assert m.center == center + 3
    window.ladder.page(1)  # ▼
    assert m.center == center + 3 - (m.rows - 3)


def test_hover_spans():
    from simtrade.ui.ladder import (
        COL_ASK, COL_BID, COL_BUY_MIT, COL_BUY_ORD, COL_PRICE, COL_SELL_MIT, COL_SELL_ORD, hover_spans,
    )
    assert hover_spans(COL_BUY_ORD) == [(COL_BID, COL_PRICE), (COL_BUY_ORD, COL_BUY_ORD)]
    assert hover_spans(COL_SELL_ORD) == [(COL_PRICE, COL_ASK), (COL_SELL_ORD, COL_SELL_ORD)]
    assert hover_spans(COL_BUY_MIT) == [(COL_BID, COL_PRICE), (COL_BUY_MIT, COL_BUY_MIT)]
    assert hover_spans(COL_SELL_MIT) == [(COL_PRICE, COL_ASK), (COL_SELL_MIT, COL_SELL_MIT)]
    assert hover_spans(COL_BID) == hover_spans(COL_PRICE) == hover_spans(COL_ASK) == []


def test_hover_only_on_placeable_cells(window):
    from PyQt6.QtCore import QEvent
    view = window.ladder
    view.set_hover(5, COL_BUY_MIT)
    assert view.hover == (5, COL_BUY_MIT)
    view.set_hover(5, COL_PRICE)          # not placeable: no outline
    assert view.hover is None
    view.set_hover(7, COL_SELL_ORD)
    assert view.hover == (7, COL_SELL_ORD)
    view.leaveEvent(QEvent(QEvent.Type.Leave))
    assert view.hover is None


def test_edge_speed_accelerates():
    from simtrade.ui.ladder import edge_ticks
    assert [edge_ticks(ms) for ms in (0, 999, 1000, 2500, 4000, 60_000)] == [1, 1, 3, 10, 30, 30]


def test_edge_hover_scrolls_holds_and_releases(window):
    from PyQt6.QtCore import QEvent
    m, view = window.model, window.ladder
    center = m.center
    view.set_edge(1)                          # mouse on the 漲停 row
    view.edge_step(hovered_ms=100)            # inside the start delay: nothing yet
    assert m.center == center and not view.hold
    view.edge_step(hovered_ms=300)
    assert m.center == center + 1 and view.hold
    view.edge_step(hovered_ms=250 + 1500)     # faster after hovering a while
    assert m.center == center + 4
    window.move_price(2)                      # price updates do not snap back while held
    window._refresh()
    assert m.center == center + 4
    view.set_edge(-1)                         # mouse on the 跌停 row
    view.edge_step(hovered_ms=300)
    assert m.center == center + 3
    view.leaveEvent(QEvent(QEvent.Type.Leave))
    assert not view.hold and m.row_of(last(window)) == m.center_row


def test_wheel_holds_until_space(window):
    from PyQt6.QtCore import QPoint, QPointF
    from PyQt6.QtGui import QWheelEvent
    m, view = window.model, window.ladder
    center = m.center
    wheel = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                        Qt.ScrollPhase.NoScrollPhase, False)
    view.wheelEvent(wheel)
    assert m.center == center + 3 and view.hold
    window.move_price(1)
    window._refresh()
    assert m.center == center + 3
    window.recenter()                         # what Space does
    assert not view.hold and m.row_of(last(window)) == m.center_row


def test_default_window_height(window):
    import math
    screen = window.screen()
    expected = min(math.ceil(1700 / screen.devicePixelRatio()), screen.availableGeometry().height() - 40)
    assert window.height() == expected and window.width() == 560


def test_window_clamped_near_limits(window):
    m = window.model
    m.center_on(m.up)  # cannot center on the pinned row itself
    assert m.price_at(1) == m.up - 1 and m.row_of(m.up) == 0
    m.center_on(m.down)
    assert m.price_at(m.rows - 2) == m.down + 1
    m.set_rows(11)
    assert m.rowCount() == 11 and m.price_at(10) == m.down


def test_click_places_and_right_click_cancels(window):
    px = last(window)
    window._on_cell(px - 5, COL_BUY_MIT, LEFT)
    window._on_cell(px + 5, COL_SELL_MIT, LEFT)
    window._on_cell(px - 3, COL_BUY_ORD, LEFT)
    window._on_cell(px + 3, COL_SELL_ORD, LEFT)
    eng = window.engine
    assert eng.qty_by_price("TMF", Side.BUY, OrderType.MIT) == {px - 5: 1}
    assert eng.qty_by_price("TMF", Side.SELL, OrderType.LIMIT) == {px + 3: 1}
    m = window.model
    assert m.data(m.index(m.row_of(px - 5), COL_BUY_MIT)) == "1"

    window._on_cell(px - 5, COL_BUY_MIT, RIGHT)
    assert eng.qty_by_price("TMF", Side.BUY, OrderType.MIT) == {}
    window._cancel(Side.SELL, OrderType.MIT)
    window._cancel(Side.BUY, OrderType.LIMIT)
    window._cancel(Side.SELL, OrderType.LIMIT)
    assert eng.active_orders() == []


def test_qty_spin_and_market_buttons(window):
    window.qty.setValue(2)
    window._market(Side.BUY)
    assert window.engine.account.position("TMF") == 2
    window._market(Side.SELL)
    assert window.engine.account.position("TMF") == 0


def test_manual_feed_triggers_mit(window):
    px = last(window)
    window._on_cell(px - 3, COL_BUY_MIT, LEFT)
    window.move_price(-3)
    assert window.engine.account.position("TMF") == 1
    mit = next(o for o in window.engine.orders.values() if o.type is OrderType.MIT)
    assert mit.status is OrderStatus.TRIGGERED


def test_rejection_shows_message(window):
    window._on_cell(last(window), COL_BUY_MIT, LEFT)
    assert "觸價不可等於成交價" in window.msg.text()


def test_closed_market_blocks_price_moves(window):
    window.ctx.clock.now = datetime(2026, 11, 26, 14, 0)
    window._housekeeping()
    before = last(window)
    window.move_price(5)
    assert last(window) == before
    assert "非交易時段" in window.msg.text()
    assert window.lbl_session.text() == "休市"


def test_switch_to_shioaji_and_back(window):
    from simtrade import credentials
    from simtrade.market.shioaji_source import ShioajiSource
    from simtrade.market.source import SimulatedSource

    from .test_shioaji import FAKE_SJ, FakeApi, tick

    FakeApi.instances.clear()
    FakeApi.fail_login, FakeApi.roots = False, ("TXF", "MXF", "TMF")
    px = last(window)
    window._on_cell(px - 5, COL_BUY_MIT, LEFT)
    assert window.engine.active_orders()

    credentials.save("key", "secret")
    window.ctx.shioaji_module = FAKE_SJ
    window.ctx.settings.data_source = "shioaji"
    window.switch_source()
    src = window.source
    assert isinstance(src, ShioajiSource)
    assert window.engine.active_orders() == []          # cancelled on switch
    assert not window.act_feed_control.isEnabled() and window.act_reconnect.isEnabled()

    src._thread.join(timeout=5)
    src.drain()
    assert "已連線" in window.feed_lbl.text()
    FakeApi.instances[-1].tick_cb(tick(close=38_123.0, chg=173.0))
    src.drain()
    window._refresh()
    assert window.engine.quotes["TMF"].last == 38_123
    assert window.lbl_last.text() == "38,123"
    assert window.model.reference == 37_950

    window.move_price(5)
    assert "無法手動控制價格" in window.msg.text()

    window.ctx.settings.data_source = "simulated"
    window.switch_source()
    assert isinstance(window.source, SimulatedSource)
    assert FakeApi.instances[-1].logged_out
    assert window.act_feed_control.isEnabled()


def test_shioaji_without_keys_falls_back(qapp, tmp_path):
    from simtrade.market.source import SimulatedSource
    from simtrade.storage.db import Storage
    from simtrade.settings import AppSettings

    s = Storage(tmp_path / "data" / "simtrade.db")
    s.save_app_settings(AppSettings(data_source="shioaji"))
    s.close()
    ctx = build_context(tmp_path, clock=FakeClock(datetime(2026, 11, 26, 10, 0)))
    assert isinstance(ctx.source, SimulatedSource)
    assert "尚未設定 Shioaji API 金鑰" in ctx.startup_warning
    ctx.storage.close()


def test_bars_recorded_only_while_open(window):
    from datetime import date
    window.move_price(1)
    window.move_price(2)
    window.ctx.save_bars()
    day = date(2026, 11, 26)
    bars = window.ctx.storage.load_bars(day, day, "TMF")
    assert bars and bars[-1].close == last(window)
    count = len(window.ctx.storage.load_bars(day, day))

    window.ctx.clock.now = datetime(2026, 11, 26, 14, 0)   # closed: quotes are not recorded
    window._on_quotes(window.source.current())
    window.ctx.save_bars()
    assert len(window.ctx.storage.load_bars(day, day)) == count
    assert window.ctx.bars.take() == [b for b in window.ctx.bars.current.values()]


def test_product_switch(window):
    window.symbol.setCurrentIndex(window.symbol.findData("MTX"))
    window._refresh()
    assert window.lbl_name.text() == "小台指12"
    assert window.ctx.settings.product == "MTX"


def test_settings_dialog_mit_send_mode(window):
    from simtrade.ui.dialogs import SettingsDialog
    dlg = SettingsDialog(window.ctx, window)
    assert dlg.mit_market.isChecked() and not dlg.mit_ticks.isEnabled()
    dlg.mit_limit.setChecked(True)
    dlg.mit_ticks.setValue(2)
    dlg.accept()
    assert window.engine.mit_limit_ticks == 2
    saved = window.ctx.storage.load_app_settings()
    assert (saved.mit_send, saved.mit_ticks, saved.mit_limit_ticks) == ("limit", 2, 2)
