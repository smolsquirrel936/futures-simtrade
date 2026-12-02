"""Side panels of the replay window.

TradePanel  練習: 閃電下單 ladder on a ReplayEngine; the current bar's high-low range is marked.
ReviewPanel 檢討: positions, account and closed trades as of the replay time.
"""
from __future__ import annotations

import re
from typing import Mapping

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QHBoxLayout,
                             QHeaderView, QLabel, QPushButton, QSpinBox, QTableWidget,
                             QTableWidgetItem, QVBoxLayout, QWidget)

from ..core.contracts import PRODUCTS, ContractSpec
from ..core.models import Order, OrderStatus, OrderType, Side
from ..trading.engine import Event, EventKind
from ..trading.replay_engine import ReplayEngine
from ..trading.review import ReviewState
from . import theme
from .common import (CELL_ACTIONS, chip_grid, pnl_color, set_order_total, set_text, seven_columns,
                     value_label)
from .ladder import (COL_BUY_MIT, COL_BUY_ORD, COL_SELL_MIT, COL_SELL_ORD, LadderModel,
                     LadderView)

_CONTRACT = re.compile(r"\b([A-Z]{3})[A-L]\d\b")
TABLE_QSS = f"""
QTableWidget {{ background: {theme.LADDER_BG}; color: {theme.TEXT}; gridline-color: {theme.GRID};
               border: 1px solid {theme.GRID}; }}
QHeaderView::section {{ background: #1c1c1c; color: {theme.TEXT}; border: 1px solid {theme.GRID};
                        padding: 2px; }}
"""


def mask_contracts(text: str) -> str:
    """TXFD4 → TXF: the month and year digit would give away a hidden date."""
    return _CONTRACT.sub(r"\1", text)


def event_color(e: Event) -> str:
    if e.kind is EventKind.ORDER and isinstance(e.payload, Order) \
            and e.payload.status in (OrderStatus.REJECTED, OrderStatus.TRIGGER_FAILED):
        return "#ffb000"
    if e.kind is EventKind.FILL:
        return "#ffff66"
    if e.kind in (EventKind.MARGIN_CALL, EventKind.FORCED_LIQUIDATION):
        return theme.UP
    return theme.TEXT


class TradePanel(QWidget):
    acted = pyqtSignal()  # an order was placed or cancelled

    def __init__(self, specs: Mapping[str, ContractSpec], parent: QWidget | None = None):
        super().__init__(parent)
        self.specs = specs
        self.engine: ReplayEngine | None = None
        self.hide_codes = False
        self._shown_reference: tuple[str, int] | None = None
        self.model = LadderModel()
        self.ladder = LadderView(self.model)

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(3)
        top = QHBoxLayout()
        self.product = QComboBox()
        for p in PRODUCTS:
            self.product.addItem(f"{p}　{specs[p].name}", p)
        self.product.setCurrentIndex(self.product.findData("TMF"))
        self.product.currentIndexChanged.connect(self._on_product)
        self.qty = QSpinBox(minimum=1, maximum=99, value=1, prefix="口數 ")
        self.auto_center = QCheckBox("自動置中")
        self.auto_center.setChecked(True)
        self.auto_center.toggled.connect(lambda on: on and self.recenter())
        top.addWidget(self.product, 3)
        top.addWidget(self.qty, 2)
        top.addWidget(self.auto_center, 2)
        v.addLayout(top)

        self.lbl_last, self.lbl_change, self.lbl_volume = value_label(), value_label(), value_label()
        self.lbl_pos, self.lbl_avg, self.lbl_range = value_label(), value_label(), value_label()
        v.addLayout(chip_grid((
            (("成交", self.lbl_last), ("漲跌", self.lbl_change), ("總量", self.lbl_volume)),
            (("淨部位", self.lbl_pos), ("均價", self.lbl_avg), ("本根高低", self.lbl_range)),
        )))

        title = seven_columns()
        for text, color, col in (("買　進", theme.UP, 0), ("賣　出", theme.DOWN, 4)):
            label = QLabel(text)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setStyleSheet(f"color: {color}; font-weight: bold; font-size: 11pt;")
            title.addWidget(label, 0, col, 1, 3)
        up = QPushButton("▲")
        up.setToolTip("往上捲動一頁")
        up.clicked.connect(lambda: self.ladder.page(-1))
        title.addWidget(up, 0, 3)
        v.addLayout(title)
        v.addWidget(self.ladder, 1)

        totals = seven_columns()  # unfilled lots above each 刪 button
        self.lbl_order_totals = {col: value_label() for col in CELL_ACTIONS}
        for col, label in self.lbl_order_totals.items():
            totals.addWidget(label, 0, col)
        v.addLayout(totals)

        buttons = seven_columns()
        for col, (text, tip, fn, name) in enumerate((
            ("觸買刪", "刪除全部買進觸價單", lambda: self._cancel(Side.BUY, OrderType.MIT), None),
            ("買全刪", "刪除全部買進委託", lambda: self._cancel(Side.BUY, OrderType.LIMIT), None),
            ("市價買", "以這根 K 棒的收盤價買進", lambda: self._market(Side.BUY), "buyMarket"),
            ("▼", "往下捲動一頁（空白鍵：回到成交價）", lambda: self.ladder.page(1), None),
            ("市價賣", "以這根 K 棒的收盤價賣出", lambda: self._market(Side.SELL), "sellMarket"),
            ("賣全刪", "刪除全部賣出委託", lambda: self._cancel(Side.SELL, OrderType.LIMIT), None),
            ("觸賣刪", "刪除全部賣出觸價單", lambda: self._cancel(Side.SELL, OrderType.MIT), None),
        )):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            if name:
                b.setObjectName(name)
            buttons.addWidget(b, 0, col)
        v.addLayout(buttons)

        self.lbl_equity, self.lbl_available, self.lbl_risk = value_label(), value_label(), value_label()
        self.lbl_unrealized, self.lbl_realized, self.lbl_cash = value_label(), value_label(), value_label()
        v.addLayout(chip_grid((
            (("權益數", self.lbl_equity), ("可用保證金", self.lbl_available), ("風險指標", self.lbl_risk)),
            (("未平倉損益", self.lbl_unrealized), ("已實現損益", self.lbl_realized), ("帳戶餘額", self.lbl_cash)),
        )))
        self.msg = QLabel("")
        self.msg.setWordWrap(True)
        v.addWidget(self.msg)

        self.ladder.cell_pressed.connect(self._on_cell)
        self.ladder.recenter_requested.connect(self.recenter)
        self.set_engine(None)

    # ---- state ------------------------------------------------------------------------

    @property
    def current_product(self) -> str:
        return self.product.currentData()

    def set_engine(self, engine: ReplayEngine | None, trading: bool = True) -> None:
        """`trading=False` keeps showing a finished run without accepting orders."""
        self.engine = engine
        self._shown_reference = None
        self.ladder.setEnabled(engine is not None and trading)
        for b in self.findChildren(QPushButton):
            b.setEnabled(engine is not None and trading)
        if engine is not None:
            engine.listeners.append(self._on_event)
        self.refresh()

    def show_message(self, text: str, color: str = theme.TEXT) -> None:
        self.msg.setText(mask_contracts(text) if self.hide_codes else text)
        self.msg.setStyleSheet(f"color: {color};")

    def _on_event(self, e: Event) -> None:
        if e.kind is EventKind.ORDER and isinstance(e.payload, Order) \
                and e.payload.status is OrderStatus.REJECTED:
            QApplication.beep()
        self.show_message(f"{e.time:%H:%M}　{e.message}", event_color(e))

    # ---- display ---------------------------------------------------------------------

    def refresh(self) -> None:
        eng = self.engine
        if eng is None:
            self.model.update(None, {}, {}, {}, {}, None)
            for label in (self.lbl_last, self.lbl_change, self.lbl_volume, self.lbl_pos, self.lbl_avg,
                          self.lbl_range, self.lbl_equity, self.lbl_available, self.lbl_risk,
                          self.lbl_unrealized, self.lbl_realized, self.lbl_cash):
                set_text(label, "—")
            for label in self.lbl_order_totals.values():
                set_text(label, "")
            return
        p, acct = self.current_product, eng.account
        q, bar = eng.quotes.get(p), eng.bar
        avg = acct.avg_price(p)
        cols = {col: eng.qty_by_price(p, side, type_) for col, (side, type_) in CELL_ACTIONS.items()}
        self.model.update(
            q, cols[COL_BUY_ORD], cols[COL_SELL_ORD], cols[COL_BUY_MIT], cols[COL_SELL_MIT],
            round(avg) if avg is not None else None,
            (bar.low, bar.high) if bar is not None and q is not None else None,
        )
        for col, label in self.lbl_order_totals.items():
            set_order_total(label, cols[col])
        if q is not None:
            chg = q.last - q.reference
            arrow = "▲" if chg > 0 else "▼" if chg < 0 else ""
            set_text(self.lbl_last, f"{q.last:,}", pnl_color(chg))
            set_text(self.lbl_change, f"{arrow}{abs(chg):,}", pnl_color(chg))
            set_text(self.lbl_volume, f"{q.volume:,}")
        if bar is not None and q is not None:
            set_text(self.lbl_range, f"{bar.high:,}／{bar.low:,}")
        pos = acct.position(p)
        set_text(self.lbl_pos, f"{pos:+d}" if pos else "0", pnl_color(pos))
        set_text(self.lbl_avg, f"{avg:,.1f}" if avg is not None else "—")

        lasts = eng.lasts()
        unrealized = sum(acct.unrealized(x, lasts.get(x)) for x in self.specs)
        realized = sum(t.net for t in acct.closed_trades)
        available, ratio = eng.available_margin(), eng.risk_ratio()
        set_text(self.lbl_equity, f"{eng.equity():,}")
        set_text(self.lbl_available, f"{available:,}", theme.DOWN if available < 0 else theme.TEXT)
        set_text(self.lbl_risk, f"{ratio:.0%}" if ratio is not None else "—",
                 theme.UP if eng.margin_call else theme.TEXT)
        set_text(self.lbl_unrealized, f"{unrealized:+,}" if unrealized else "0", pnl_color(unrealized))
        set_text(self.lbl_realized, f"{realized:+,}" if realized else "0", pnl_color(realized))
        set_text(self.lbl_cash, f"{acct.cash:,}")

        if q is not None:
            following = self.auto_center.isChecked() and not self.ladder.hold
            if following or self._shown_reference != (p, q.reference):
                self._shown_reference = (p, q.reference)
                self.ladder.center_on(q.last)

    def recenter(self) -> None:
        self.ladder.set_hold(False)
        if self.engine is not None and (q := self.engine.quotes.get(self.current_product)):
            self.ladder.center_on(q.last)

    # ---- actions ------------------------------------------------------------------------

    def _on_product(self) -> None:
        self.refresh()
        self.recenter()

    def _on_cell(self, price: int, col: int, button) -> None:
        if self.engine is None or col not in CELL_ACTIONS:
            return
        side, type_ = CELL_ACTIONS[col]
        p, qty = self.current_product, self.qty.value()
        if button == Qt.MouseButton.LeftButton:
            if type_ is OrderType.MIT:
                self.engine.place_mit(p, side, price, qty)
            else:
                self.engine.place_limit(p, side, price, qty)
        elif button == Qt.MouseButton.RightButton:
            if self.engine.cancel(p, side, type_, price) == 0:
                label = "買進" if side is Side.BUY else "賣出"
                self.show_message(f"{price:,} 無{label}{type_.value}委託", theme.MUTED)
        self.refresh()
        self.acted.emit()

    def _market(self, side: Side) -> None:
        if self.engine is not None:
            self.engine.place_market(self.current_product, side, self.qty.value())
            self.refresh()
            self.acted.emit()

    def _cancel(self, side: Side, type_: OrderType) -> None:
        if self.engine is None:
            return
        if self.engine.cancel(self.current_product, side, type_) == 0:
            self.show_message(f"無可刪除的{type_.value}委託", theme.MUTED)
        self.refresh()
        self.acted.emit()


def _item(text: str, color: str = theme.TEXT, right: bool = True) -> QTableWidgetItem:
    it = QTableWidgetItem(text)
    it.setForeground(QColor(color))
    it.setTextAlignment((Qt.AlignmentFlag.AlignRight if right else Qt.AlignmentFlag.AlignCenter)
                        | Qt.AlignmentFlag.AlignVCenter)
    return it


def _table(headers: tuple[str, ...]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(list(headers))
    t.verticalHeader().setVisible(False)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    t.setStyleSheet(TABLE_QSS)
    return t


class ReviewPanel(QWidget):
    prev_requested = pyqtSignal()
    next_requested = pyqtSignal()

    def __init__(self, specs: Mapping[str, ContractSpec], parent: QWidget | None = None):
        super().__init__(parent)
        self.specs = specs
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel("")
        self.title.setWordWrap(True)
        v.addWidget(self.title)
        nav = QHBoxLayout()
        self.btn_prev = QPushButton("◀ 上一筆")
        self.btn_next = QPushButton("下一筆 ▶")
        self.btn_prev.setToolTip("跳到上一個下單、成交或委託結束的時間")
        self.btn_next.setToolTip("播放到下一個下單、成交或委託結束的時間")
        self.btn_prev.clicked.connect(self.prev_requested)
        self.btn_next.clicked.connect(self.next_requested)
        nav.addWidget(self.btn_prev)
        nav.addWidget(self.btn_next)
        v.addLayout(nav)
        self.positions = _table(("商品", "淨部位", "均價", "未平倉損益"))
        self.positions.setMaximumHeight(110)
        v.addWidget(self.positions)
        self.lbl_equity, self.lbl_realized, self.lbl_cash = value_label(), value_label(), value_label()
        v.addLayout(chip_grid(((("權益數", self.lbl_equity), ("已實現損益", self.lbl_realized),
                                 ("帳戶餘額", self.lbl_cash)),)))
        v.addWidget(QLabel("平倉紀錄"))
        self.trades = _table(("平倉時間", "商品", "方向", "口數", "開倉", "平倉", "損益"))
        v.addWidget(self.trades, 1)

    def show_state(self, state: ReviewState, lasts: Mapping[str, int], since=None) -> None:
        """`since`: only trades closed at or after this time are counted as realized (a run's
        own trades; None counts all)."""
        acct = state.account
        rows = [p for p in self.specs if acct.position(p)]
        self.positions.setRowCount(len(rows))
        for r, p in enumerate(rows):
            pos, avg = acct.position(p), acct.avg_price(p)
            u = acct.unrealized(p, lasts.get(p))
            for c, it in enumerate((_item(p, right=False), _item(f"{pos:+d}", pnl_color(pos)),
                                    _item(f"{avg:,.1f}" if avg is not None else "—"),
                                    _item(f"{u:+,}" if u else "0", pnl_color(u)))):
                self.positions.setItem(r, c, it)
        equity = acct.equity(dict(lasts))
        trades = [t for t in state.trades if since is None or t.close_time >= since]
        realized = sum(t.net for t in trades)
        set_text(self.lbl_equity, f"{equity:,}")
        set_text(self.lbl_realized, f"{realized:+,}" if realized else "0", pnl_color(realized))
        set_text(self.lbl_cash, f"{acct.cash:,}")
        self.trades.setRowCount(len(trades))
        for r, t in enumerate(reversed(trades)):  # newest first
            for c, it in enumerate((
                _item(f"{t.close_time:%m-%d %H:%M}", right=False), _item(t.product, right=False),
                _item(t.side.value, theme.UP if t.side is Side.BUY else theme.DOWN, right=False),
                _item(str(t.qty)), _item(f"{t.open_price:,}"), _item(f"{t.close_price:,}"),
                _item(f"{t.net:+,}", pnl_color(t.net)),
            )):
                self.trades.setItem(r, c, it)
