"""Main window: header, price ladder, order buttons, account strip, menus."""
from __future__ import annotations

import math

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QAction, QActionGroup, QCloseEvent, QGuiApplication
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QInputDialog, QLabel,
    QMainWindow, QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from ..app import AppContext
from ..core.contracts import PRODUCTS, display_name
from ..core.models import Order, OrderStatus, OrderType, Quote, Side
from ..market.source import MarketDataSource, SimulatedSource
from ..trading.engine import Event, EventKind
from . import theme
from .dialogs import FeedControlDialog, ReportDialog, SettingsDialog
from .replay_window import MainAccount, ReplayWindow
from .common import CELL_ACTIONS
from .common import chip as _chip
from .common import pnl_color as _pnl_color
from .common import set_order_total as _set_order_total
from .common import set_text as _set
from .common import value_label as _value
from .ladder import (
    COL_BUY_MIT, COL_BUY_ORD, COL_SELL_MIT, COL_SELL_ORD, LadderModel, LadderView,
)

WINDOW_WIDTH = 560
WINDOW_HEIGHT_PX = 1700  # physical pixels, so it means the same at 100 % and 150 % scaling
TITLE_BAR_ALLOWANCE = 40  # keep the title bar on screen when clamping to the usable height
REFRESH_MS = 100       # ladder repaint throttle (~10 Hz)
HOUSEKEEPING_MS = 1000  # engine.sync(), day roll, clock
SAVE_MS = 10_000        # market state


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.ctx = ctx
        self.engine = ctx.engine
        self._dirty = True
        self._feed_dialog: FeedControlDialog | None = None
        self._codes: dict[str, str] = {}
        self._shown_reference: tuple[str, int] | None = None
        self._replay: ReplayWindow | None = None

        self.setWindowTitle("期貨模擬交易 — 觸價下單")
        self.setStyleSheet(theme.WINDOW_QSS)
        self.model = LadderModel()
        self.ladder = LadderView(self.model)
        self._build_ui()
        self._build_menus()

        self.engine.listeners.append(self._on_event)
        self.ladder.cell_pressed.connect(self._on_cell)
        self.ladder.recenter_requested.connect(self.recenter)
        self.ladder.hold_changed.connect(self._on_hold)

        self._timers = []
        for ms, fn in ((REFRESH_MS, self._refresh), (HOUSEKEEPING_MS, self._housekeeping),
                       (SAVE_MS, self._save_market)):
            t = QTimer(self)
            t.timeout.connect(fn)
            t.start(ms)
            self._timers.append(t)

        self._install_source(ctx.source)
        self._housekeeping()
        self._refresh()
        self._place_window()
        QTimer.singleShot(0, self.recenter)
        if ctx.startup_warning:
            self.show_message(ctx.startup_warning, "#ffb000")

    @property
    def source(self) -> MarketDataSource:
        return self.ctx.source

    def _place_window(self) -> None:
        """Default size: 1700 physical px tall (like the broker's ladder), within the usable screen."""
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(WINDOW_WIDTH, 980)
            return
        avail = screen.availableGeometry()
        height = min(math.ceil(WINDOW_HEIGHT_PX / screen.devicePixelRatio()),
                     avail.height() - TITLE_BAR_ALLOWANCE)
        self.resize(WINDOW_WIDTH, height)
        self.move(avail.left() + (avail.width() - WINDOW_WIDTH) // 2, avail.top())

    # ==== layout =================================================================

    def _build_ui(self) -> None:
        s = self.ctx.settings
        central = QWidget(objectName="central")
        v = QVBoxLayout(central)
        v.setContentsMargins(4, 4, 4, 2)
        v.setSpacing(3)

        # header: symbol, qty, ROD, 自動, 自動置中
        top = QHBoxLayout()
        self.symbol = QComboBox()
        for p in PRODUCTS:
            self.symbol.addItem(p, p)
        self.symbol.setCurrentIndex(max(0, self.symbol.findData(s.product)))
        self.symbol.currentIndexChanged.connect(self._on_product_changed)
        self.qty = QSpinBox(minimum=1, maximum=99, value=s.qty, prefix="口數 ")
        self.qty.valueChanged.connect(self._on_qty_changed)
        self.auto_center = QCheckBox("自動置中")
        self.auto_center.setChecked(s.auto_center)
        self.auto_center.toggled.connect(self._on_auto_center)
        top.addWidget(self.symbol, 3)
        top.addWidget(self.qty, 2)
        top.addWidget(_chip("ROD"), 1)
        top.addWidget(_chip("自動"), 1)
        top.addWidget(self.auto_center, 2)
        v.addLayout(top)

        # quote / info rows
        info = QGridLayout()
        info.setSpacing(2)
        self.lbl_last, self.lbl_change, self.lbl_volume = _value(), _value(), _value()
        self.lbl_name = _value(Qt.AlignmentFlag.AlignCenter)
        self.lbl_pos, self.lbl_avg = _value(), _value()
        self.lbl_session = _value(Qt.AlignmentFlag.AlignCenter)
        rows = (
            (("成交", self.lbl_last), ("漲跌", self.lbl_change), ("總量", self.lbl_volume)),
            (("商品名稱", self.lbl_name), ("淨部位", self.lbl_pos), ("均價", self.lbl_avg)),
        )
        for r, row in enumerate(rows):
            for c, (chip, value) in enumerate(row):
                info.addWidget(_chip(chip), r, c * 2)
                info.addWidget(value, r, c * 2 + 1)
        info.addWidget(_chip("盤別"), 2, 0)
        info.addWidget(self.lbl_session, 2, 1, 1, 5)
        for c in range(6):
            info.setColumnStretch(c, 2 if c % 2 else 1)
        v.addLayout(info)

        # 買進 ▲ 賣出 title row, aligned with the 7 ladder columns
        title = self._seven_columns()
        buy = QLabel("買　進")
        sell = QLabel("賣　出")
        for label, color in ((buy, theme.UP), (sell, theme.DOWN)):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setStyleSheet(f"color: {color}; font-weight: bold; font-size: 11pt;")
        up = QPushButton("▲")
        up.setToolTip("往上捲動一頁")
        up.clicked.connect(lambda: self.ladder.page(-1))
        title.addWidget(buy, 0, 0, 1, 3)
        title.addWidget(up, 0, 3)
        title.addWidget(sell, 0, 4, 1, 3)
        v.addLayout(title)

        v.addWidget(self.ladder, 1)

        # totals row: unfilled lots above each 刪 button, 委量 totals in the middle
        totals = self._seven_columns()
        self.lbl_bid_total, self.lbl_diff, self.lbl_ask_total = _value(), _value(), _value()
        self.lbl_order_totals = {col: _value() for col in CELL_ACTIONS}
        for col, label in self.lbl_order_totals.items():
            totals.addWidget(label, 0, col)
        totals.addWidget(self.lbl_bid_total, 0, 2)
        totals.addWidget(self.lbl_diff, 0, 3)
        totals.addWidget(self.lbl_ask_total, 0, 4)
        v.addLayout(totals)

        # buttons row
        buttons = self._seven_columns()
        specs = (
            ("觸買刪", "刪除全部買進觸價單", lambda: self._cancel(Side.BUY, OrderType.MIT), None),
            ("買全刪", "刪除全部買進委託", lambda: self._cancel(Side.BUY, OrderType.LIMIT), None),
            ("市價買", "市價買進", lambda: self._market(Side.BUY), "buyMarket"),
            ("▼", "往下捲動一頁（空白鍵：回到成交價）", lambda: self.ladder.page(1), None),
            ("市價賣", "市價賣出", lambda: self._market(Side.SELL), "sellMarket"),
            ("賣全刪", "刪除全部賣出委託", lambda: self._cancel(Side.SELL, OrderType.LIMIT), None),
            ("觸賣刪", "刪除全部賣出觸價單", lambda: self._cancel(Side.SELL, OrderType.MIT), None),
        )
        for col, (text, tip, fn, name) in enumerate(specs):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            if name:
                b.setObjectName(name)
            buttons.addWidget(b, 0, col)
        v.addLayout(buttons)

        # margin call banner + account strip
        self.banner = QLabel("⚠ 追繳警示：權益數低於維持保證金", objectName="banner")
        self.banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.banner.setVisible(False)
        v.addWidget(self.banner)
        acct = QGridLayout()
        acct.setSpacing(2)
        self.lbl_equity, self.lbl_available, self.lbl_risk = _value(), _value(), _value()
        self.lbl_unrealized, self.lbl_today, self.lbl_cash = _value(), _value(), _value()
        rows = (
            (("權益數", self.lbl_equity), ("可用保證金", self.lbl_available), ("風險指標", self.lbl_risk)),
            (("未平倉損益", self.lbl_unrealized), ("今日損益", self.lbl_today), ("帳戶餘額", self.lbl_cash)),
        )
        for r, row in enumerate(rows):
            for c, (chip, value) in enumerate(row):
                acct.addWidget(_chip(chip), r, c * 2)
                acct.addWidget(value, r, c * 2 + 1)
        for c in range(6):
            acct.setColumnStretch(c, 2 if c % 2 else 1)
        v.addLayout(acct)

        self.setCentralWidget(central)
        self.msg = QLabel("")
        self.feed_lbl = QLabel("")
        self.clock_lbl = QLabel("")
        self.statusBar().addWidget(self.msg, 1)
        self.statusBar().addPermanentWidget(self.feed_lbl)
        self.statusBar().addPermanentWidget(self.clock_lbl)

    def _seven_columns(self) -> QGridLayout:
        g = QGridLayout()
        g.setSpacing(1)
        for c in range(7):
            g.setColumnStretch(c, 1)
        return g

    def _build_menus(self) -> None:
        bar = self.menuBar()

        def action(menu, text, fn, shortcut=None):
            a = QAction(text, self)
            a.triggered.connect(fn)
            if shortcut:
                a.setShortcut(shortcut)
            menu.addAction(a)
            return a

        m = bar.addMenu("檔案")
        action(m, "產生報表…", self.open_report, "Ctrl+R")
        m.addSeparator()
        action(m, "結束", self.close)

        m = bar.addMenu("帳戶")
        action(m, "入金…", self.deposit)
        action(m, "出金…", self.withdraw)
        m.addSeparator()
        action(m, "帳戶重置…", self.reset_account)

        m = bar.addMenu("行情")
        group = QActionGroup(self)
        self.act_auto = action(m, "自動行情", lambda: self.set_feed_mode("auto"))
        self.act_manual = action(m, "手動行情", lambda: self.set_feed_mode("manual"))
        for a in (self.act_auto, self.act_manual):
            a.setCheckable(True)
            group.addAction(a)
        self._sync_mode_actions()
        m.addSeparator()
        self.act_feed_control = action(m, "行情控制視窗…", self.open_feed_control, "Ctrl+M")
        self.act_reset_market = action(m, "重設行情…", self.reset_market)
        m.addSeparator()
        self.act_reconnect = action(m, "重新連線 Shioaji", lambda: self.switch_source(cancel_orders=False))

        m = bar.addMenu("回放")
        action(m, "回放視窗…", self.open_replay, "Ctrl+P")

        m = bar.addMenu("設定")
        action(m, "設定…", self.open_settings)

    # ==== data flow ===============================================================

    def product(self) -> str:
        return self.symbol.currentData()

    def _on_quotes(self, quotes: list[Quote]) -> None:
        recording = self.engine.is_open()  # K bars only cover trading time
        for q in quotes:
            self.engine.update_quote(q)
            if recording:
                self.ctx.bars.on_quote(q)
        self._dirty = True

    def _on_event(self, e: Event) -> None:
        self._dirty = True
        color = theme.TEXT
        if e.kind is EventKind.ORDER and isinstance(e.payload, Order) \
                and e.payload.status in (OrderStatus.REJECTED, OrderStatus.TRIGGER_FAILED):
            color = "#ffb000"
            if e.payload.status is OrderStatus.REJECTED:
                QApplication.beep()
        elif e.kind is EventKind.FILL:
            color = "#ffff66"
        elif e.kind in (EventKind.MARGIN_CALL, EventKind.FORCED_LIQUIDATION):
            color = theme.UP
        self.show_message(f"{e.time:%H:%M:%S}　{e.message}", color)

    def show_message(self, text: str, color: str = theme.TEXT) -> None:
        self.msg.setText(text)
        self.msg.setStyleSheet(f"color: {color};")

    def _refresh(self) -> None:
        if not self._dirty:
            return
        self._dirty = False
        eng, acct, p = self.engine, self.engine.account, self.product()
        q = eng.quotes.get(p)
        pos = acct.position(p)
        avg = acct.avg_price(p)
        cols = {col: eng.qty_by_price(p, side, type_) for col, (side, type_) in CELL_ACTIONS.items()}
        self.model.update(
            q, cols[COL_BUY_ORD], cols[COL_SELL_ORD], cols[COL_BUY_MIT], cols[COL_SELL_MIT],
            round(avg) if avg is not None else None,
        )
        for col, label in self.lbl_order_totals.items():
            _set_order_total(label, cols[col])
        if q is not None:
            chg = q.last - q.reference
            arrow = "▲" if chg > 0 else "▼" if chg < 0 else ""
            _set(self.lbl_last, f"{q.last:,}", _pnl_color(chg))
            _set(self.lbl_change, f"{arrow}{abs(chg):,}", _pnl_color(chg))
            _set(self.lbl_volume, f"{q.volume:,}")
            bid_total = sum(n for _, n in q.bids)
            ask_total = sum(n for _, n in q.asks)
            diff = ask_total - bid_total
            _set(self.lbl_bid_total, str(bid_total), theme.UP)
            _set(self.lbl_diff, str(abs(diff)), theme.DOWN if diff > 0 else theme.UP if diff < 0 else theme.TEXT)
            _set(self.lbl_ask_total, str(ask_total), theme.DOWN)
        spec = self.ctx.specs[p]
        _set(self.lbl_name, display_name(spec, self.ctx.clock(), self.ctx.calendar))
        _set(self.lbl_pos, f"{pos:+d}" if pos else "0", _pnl_color(pos))
        _set(self.lbl_avg, f"{avg:,.1f}" if avg is not None else "—")

        equity = eng.equity()
        ratio = eng.risk_ratio()
        lasts = eng.lasts()
        unrealized = sum(acct.unrealized(x, lasts.get(x)) for x in self.ctx.specs)
        today = acct.realized(self.ctx.calendar.classify(self.ctx.clock()).trading_day)
        available = eng.available_margin()
        _set(self.lbl_equity, f"{equity:,}")
        _set(self.lbl_available, f"{available:,}", theme.DOWN if available < 0 else theme.TEXT)
        _set(self.lbl_risk, f"{ratio:.0%}" if ratio is not None else "—",
             theme.UP if eng.margin_call else theme.TEXT)
        _set(self.lbl_unrealized, f"{unrealized:+,}" if unrealized else "0", _pnl_color(unrealized))
        _set(self.lbl_today, f"{today:+,}" if today else "0", _pnl_color(today))
        _set(self.lbl_cash, f"{acct.cash:,}")
        self.banner.setVisible(eng.margin_call)

        if q is not None:
            # 自動置中: the last price stays on the centre row; only the labels move.
            # A new reference (new trading day, product or feed) always recenters.
            following = self.auto_center.isChecked() and not self.ladder.hold
            if following or self._shown_reference != (p, q.reference):
                self._shown_reference = (p, q.reference)
                self.ladder.center_on(q.last)

    def _housekeeping(self) -> None:
        self.engine.sync()
        self.source.check_roll()
        now = self.ctx.clock()
        cal = self.ctx.calendar
        key = cal.classify(now)
        if cal.is_open(now):
            text, color = f"{key.session.value}交易中　(交易日 {key.trading_day:%m/%d})", theme.UP
        else:
            text, color = "休市", theme.MUTED
        if self.engine.ignore_session_hours:
            text += "　［忽略交易時段］"
            color = "#ffb000"
        _set(self.lbl_session, text, color)
        self.clock_lbl.setText(f"{now:%Y-%m-%d %H:%M:%S}")
        for i, p in enumerate(PRODUCTS):
            code = self.engine.contract_code(p)
            if self._codes.get(p) != code:
                self._codes[p] = code
                self.symbol.setItemText(i, f"{code}　{self.ctx.specs[p].name}")
                self._dirty = True

    def _save_market(self) -> None:
        self.ctx.storage.save_market_state(self.ctx.market.state)
        self.ctx.save_bars()

    # ==== order actions ============================================================

    def _on_cell(self, price: int, col: int, button) -> None:
        if col not in CELL_ACTIONS:
            return
        side, type_ = CELL_ACTIONS[col]
        p, qty = self.product(), self.qty.value()
        if button == Qt.MouseButton.LeftButton:
            if type_ is OrderType.MIT:
                self.engine.place_mit(p, side, price, qty)
            else:
                self.engine.place_limit(p, side, price, qty)
        elif button == Qt.MouseButton.RightButton:
            if self.engine.cancel(p, side, type_, price) == 0:
                label = "買進" if side is Side.BUY else "賣出"
                self.show_message(f"{price:,} 無{label}{type_.value}委託", theme.MUTED)
        self._dirty = True
        self._refresh()

    def _market(self, side: Side) -> None:
        self.engine.place_market(self.product(), side, self.qty.value())
        self._refresh()

    def _cancel(self, side: Side, type_: OrderType) -> None:
        if self.engine.cancel(self.product(), side, type_) == 0:
            self.show_message(f"無可刪除的{type_.value}委託", theme.MUTED)
        self._refresh()

    def recenter(self) -> None:
        self.ladder.set_hold(False)
        q = self.engine.quotes.get(self.product())
        if q is not None:
            self.ladder.center_on(q.last)

    def _on_hold(self, on: bool) -> None:
        if not self.auto_center.isChecked():
            return
        if on:
            self.show_message("自動置中暫停：滑鼠移出報價區或按空白鍵恢復", theme.MUTED)
        else:
            self._dirty = True
            self._refresh()  # snap back to the last price right away

    # ==== header controls ===========================================================

    def _on_product_changed(self) -> None:
        self.ctx.settings.product = self.product()
        self.ctx.save_settings()
        self._dirty = True
        self._refresh()
        self.recenter()

    def _on_qty_changed(self, value: int) -> None:
        self.ctx.settings.qty = value
        self.ctx.save_settings()

    def _on_auto_center(self, on: bool) -> None:
        self.ctx.settings.auto_center = on
        self.ctx.save_settings()
        if on:
            self.recenter()

    # ==== market feed ================================================================

    def _install_source(self, src: MarketDataSource) -> None:
        src.quotes_updated.connect(self._on_quotes)
        src.status_changed.connect(self._on_feed_status)
        self._on_feed_status(src.status, src.healthy, announce=False)
        self._update_feed_actions()
        src.start()
        self._on_quotes(src.current())

    def switch_source(self, cancel_orders: bool = True) -> None:
        """Replace the market data source with what the settings ask for (also: reconnect)."""
        old = self.ctx.source
        for signal, slot in ((old.quotes_updated, self._on_quotes),
                             (old.status_changed, self._on_feed_status)):
            try:
                signal.disconnect(slot)
            except TypeError:
                pass
        old.stop()
        self.ctx.bars.reset()  # don't blend two feeds' prices into one bar
        self.ctx.save_bars()
        if cancel_orders and self.engine.cancel_all("切換行情來源"):
            self.show_message("已切換行情來源，所有委託與觸價單已刪除", "#ffb000")
        self.ctx.source = self.ctx.make_source()
        self._install_source(self.ctx.source)
        if self.ctx.startup_warning:
            self.show_message(self.ctx.startup_warning, "#ffb000")
        self._dirty = True

    def _on_feed_status(self, text: str, healthy: bool, announce: bool = True) -> None:
        color = theme.TEXT if isinstance(self.source, SimulatedSource) else ("#7dff7d" if healthy else "#ffb000")
        self.feed_lbl.setText(f"行情：{text}")
        self.feed_lbl.setStyleSheet(f"color: {color};")
        if announce:
            self.show_message(text, theme.TEXT if healthy else "#ffb000")

    def _update_feed_actions(self) -> None:
        simulated = isinstance(self.source, SimulatedSource)
        for a in (self.act_auto, self.act_manual, self.act_feed_control, self.act_reset_market):
            a.setEnabled(simulated)
        self.act_reconnect.setEnabled(not simulated)
        if not simulated and self._feed_dialog is not None:
            self._feed_dialog.close()

    def _simulated(self) -> SimulatedSource | None:
        """The simulated source, or None (with a message) when a live feed is active."""
        if isinstance(self.source, SimulatedSource):
            return self.source
        self.show_message("目前使用 Shioaji 即時行情，無法手動控制價格", "#ffb000")
        return None

    def set_feed_mode(self, mode: str) -> None:
        src = self._simulated()
        if src is None:
            return
        src.mode = mode
        self.ctx.settings.feed_mode = mode
        self.ctx.save_settings()
        self._sync_mode_actions()
        if self._feed_dialog is not None:
            self._feed_dialog.sync_mode(mode)
        self.show_message("自動行情" if mode == "auto" else "手動行情：行情暫停，請用行情控制視窗調整價格")

    def _sync_mode_actions(self) -> None:
        self.act_auto.setChecked(self.ctx.settings.feed_mode == "auto")
        self.act_manual.setChecked(self.ctx.settings.feed_mode == "manual")

    def move_price(self, ticks: int) -> None:
        src = self._simulated()
        if src is not None and not src.move(ticks):
            self.show_message("非交易時段，行情未開放", "#ffb000")

    def jump_price(self, price: int) -> None:
        src = self._simulated()
        if src is not None and not src.set_price(price):
            self.show_message("非交易時段，行情未開放", "#ffb000")

    def open_feed_control(self) -> None:
        if self._simulated() is None:
            return
        dlg = self._feed_dialog or FeedControlDialog(self)
        self._feed_dialog = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def reset_market(self) -> None:
        src = self._simulated()
        if src is None:
            return
        seed = self.ctx.settings.seed_price
        if QMessageBox.question(
                self, "重設行情",
                f"將成交價與參考價重設為 {seed:,}（初始價格，可在設定中修改）。\n"
                "未平倉部位會以新價格計算損益。確定？") != QMessageBox.StandardButton.Yes:
            return
        src.reset(seed)
        self._save_market()
        self.recenter()

    # ==== account ======================================================================

    def deposit(self) -> None:
        amount, ok = QInputDialog.getInt(self, "入金", "入金金額：", 100_000, 1, 2_000_000_000, 10_000)
        if ok:
            self.engine.deposit(amount)

    def withdraw(self) -> None:
        available = max(0, self.engine.available_margin())
        if available == 0:
            QMessageBox.information(self, "出金", "目前沒有可出金的金額。")
            return
        amount, ok = QInputDialog.getInt(self, "出金", f"出金金額（可用保證金 {available:,}）：",
                                         available, 1, available, 10_000)
        if ok:
            self.engine.withdraw(amount)

    def reset_account(self) -> None:
        amount, ok = QInputDialog.getInt(
            self, "帳戶重置", "重置後帳戶餘額：", self.ctx.settings.starting_balance, 1, 2_000_000_000, 10_000)
        if not ok:
            return
        if QMessageBox.question(
                self, "帳戶重置",
                f"將移除所有部位（不計損益），帳戶餘額設為 {amount:,}。\n"
                "所有委託、成交、平倉與資金異動紀錄都會刪除，今日損益與報表從零開始"
                "（K 線資料保留）。\n此動作無法復原。確定？") == QMessageBox.StandardButton.Yes:
            self.engine.reset(amount)

    # ==== dialogs / lifecycle ===========================================================

    def open_report(self) -> None:
        dlg = ReportDialog(self.ctx, self)
        if dlg.exec() and dlg.path:
            self.show_message(f"報表已產生：{dlg.path}")

    def open_replay(self) -> None:
        if self._replay is None:
            ctx = self.ctx
            self._replay = ReplayWindow(
                ctx.history, specs=ctx.specs, starting_balance=lambda: ctx.settings.starting_balance,
                mit_limit_ticks=lambda: ctx.settings.mit_limit_ticks,
                runs_dir=ctx.base_dir / "data" / "replay_runs",
                main_account=MainAccount(ctx.storage.conn, ctx.engine, ctx.save_bars))
        self._replay.show()
        self._replay.raise_()
        self._replay.activateWindow()

    def open_settings(self) -> None:
        dlg = SettingsDialog(self.ctx, self)
        if dlg.exec():
            self.engine.sync()
            self._dirty = True
            self._housekeeping()
            self.show_message("設定已儲存")
            if self._replay is not None:
                self._replay.apply_mit_setting()
            if dlg.source_changed:
                self.switch_source()

    def closeEvent(self, e: QCloseEvent) -> None:
        for t in self._timers:
            t.stop()
        if self._replay is not None:
            self._replay.close()  # before the history database is closed
        self.ctx.shutdown()
        super().closeEvent(e)
