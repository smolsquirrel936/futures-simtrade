"""The price ladder (閃電下單): model + view.

The ladder does not scroll a long list. It shows a fixed number of rows that fill
the view:

    row 0           漲停 price (always pinned)
    rows 1 .. n-2   a contiguous price window around `center`
    row n-1         跌停 price (always pinned)

With 自動置中 on, `center` follows the last price on every update, so the yellow
last-price row never moves; only the price labels change. Wheel / arrows / ▲▼
move `center`; Space puts it back on the last price.

Edge scrolling: resting the mouse on the pinned 漲停 / 跌停 row scrolls the window
up / down, accelerating the longer it stays. Scrolling with the mouse (edge or
wheel) sets `hold`, which pauses 自動置中 until the mouse leaves the ladder or
Space is pressed, so the scrolled prices stay put long enough to be clicked.
"""
from __future__ import annotations

import time

from PyQt6.QtCore import QAbstractTableModel, QEvent, QModelIndex, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QBrush, QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPen, QResizeEvent, QWheelEvent,
)
from PyQt6.QtWidgets import QAbstractItemView, QHeaderView, QTableView

from ..core.contracts import price_limits
from ..core.models import Quote
from . import theme

COL_BUY_MIT, COL_BUY_ORD, COL_BID, COL_PRICE, COL_ASK, COL_SELL_ORD, COL_SELL_MIT = range(7)
HEADERS = ("觸價", "委託", "委量", "價位", "委量", "委託", "觸價")
ROW_HEIGHT = 22      # target height; rows stretch to fill the view exactly
DEFAULT_ROWS = 41
MIN_ROWS = 5
WHEEL_TICKS = 3
EDGE_DELAY_MS = 250        # hover this long before edge scrolling starts
EDGE_INTERVAL_MS = 50      # one scroll step per interval
EDGE_SPEEDS = ((4000, 30), (2500, 10), (1000, 3), (0, 1))  # (scrolling for >= ms, ticks per step)
HOVER_PEN_WIDTH = 1
_CENTER = Qt.AlignmentFlag.AlignCenter
_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


class LadderModel(QAbstractTableModel):
    def __init__(self) -> None:
        super().__init__()
        self.up = self.down = self.reference = 0
        self.rows = DEFAULT_ROWS
        self.center = 0
        self.last: int | None = None
        self.bids: dict[int, int] = {}
        self.asks: dict[int, int] = {}
        self.cols: dict[int, dict[int, int]] = {
            COL_BUY_MIT: {}, COL_BUY_ORD: {}, COL_SELL_ORD: {}, COL_SELL_MIT: {}}
        self.avg_price: int | None = None
        self.bar_range: tuple[int, int] | None = None  # replay: (low, high) of the current bar
        self._font = QFont(theme.LADDER_FONT, 10, QFont.Weight.Bold)
        self._brushes: dict[str, QBrush] = {}

    # ---- window geometry ---------------------------------------------------------

    @property
    def center_row(self) -> int:
        return self.rows // 2

    def price_at(self, row: int) -> int:
        if row == 0:
            return self.up
        if row == self.rows - 1:
            return self.down
        return self.center - (row - self.center_row)

    def row_of(self, price: int) -> int | None:
        """The row showing `price`, or None if it is outside the window."""
        if price == self.up:
            return 0
        if price == self.down:
            return self.rows - 1
        row = self.center_row + (self.center - price)
        return row if 1 <= row <= self.rows - 2 else None

    def _clamp(self, center: int) -> int:
        """Keep the window strictly between the pinned 漲停 / 跌停 rows."""
        if not self.reference:
            return center
        lo = self.down + 1 + (self.rows - 2 - self.center_row)
        hi = self.up - 1 - (self.center_row - 1)
        return (lo + hi) // 2 if lo > hi else max(lo, min(hi, center))

    def set_rows(self, n: int) -> None:
        n = max(MIN_ROWS, n)
        if n != self.rows:
            self.beginResetModel()
            self.rows = n
            self.center = self._clamp(self.center)
            self.endResetModel()

    def center_on(self, price: int) -> None:
        new = self._clamp(price)
        if new != self.center:
            self.center = new
            self._repaint()

    def shift(self, ticks: int) -> None:
        self.center_on(self.center + ticks)

    # ---- updates ---------------------------------------------------------------

    def update(self, quote: Quote | None, buy_lmt: dict[int, int], sell_lmt: dict[int, int],
               buy_mit: dict[int, int], sell_mit: dict[int, int], avg_price: int | None,
               bar_range: tuple[int, int] | None = None) -> None:
        if quote is not None and quote.reference != self.reference:
            self.beginResetModel()
            self.reference = quote.reference
            self.up, self.down = price_limits(quote.reference)
            self.center = self._clamp(self.center or quote.last)
            self.endResetModel()
        self.last = quote.last if quote else None
        self.bids = dict(quote.bids) if quote else {}
        self.asks = dict(quote.asks) if quote else {}
        self.cols = {COL_BUY_MIT: buy_mit, COL_BUY_ORD: buy_lmt,
                     COL_SELL_ORD: sell_lmt, COL_SELL_MIT: sell_mit}
        self.avg_price = avg_price
        self.bar_range = bar_range
        self._repaint()

    def _repaint(self) -> None:
        if self.rowCount():
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, 6))

    # ---- Qt model API ------------------------------------------------------------

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return self.rows if self.reference else 0

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 7

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation is Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        price, col = self.price_at(index.row()), index.column()
        R = Qt.ItemDataRole
        if role == R.DisplayRole:
            return self._text(price, col)
        if role == R.BackgroundRole:
            return self._brush(self._bg(price, col))
        if role == R.ForegroundRole:
            return self._brush(self._fg(price, col))
        if role == R.TextAlignmentRole:
            return _CENTER if col == COL_PRICE else _RIGHT
        if role == R.FontRole:
            return self._font
        return None

    def _text(self, price: int, col: int) -> str:
        if col == COL_PRICE:
            return f"{price:,}"
        if col == COL_BID:
            if price == self.down:
                return "跌停"
            return "低" if self.bar_range and price == self.bar_range[0] else _qty(self.bids.get(price))
        if col == COL_ASK:
            if price == self.up:
                return "漲停"
            return "高" if self.bar_range and price == self.bar_range[1] else _qty(self.asks.get(price))
        return _qty(self.cols[col].get(price))

    def _bg(self, price: int, col: int) -> str:
        if col == COL_PRICE:
            if price == self.last:
                return theme.LAST_BG
            if price == self.up:
                return theme.LIMIT_UP_BG
            if price == self.down:
                return theme.LIMIT_DOWN_BG
            if price == self.avg_price:
                return theme.AVG_BG
            return theme.LADDER_BG
        if col in (COL_BUY_MIT, COL_SELL_MIT):
            return theme.MIT_ACTIVE_BG if price in self.cols[col] else theme.MIT_BG
        if col in (COL_BUY_ORD, COL_SELL_ORD):
            return theme.ORDER_ACTIVE_BG if price in self.cols[col] else theme.LADDER_BG
        if self.bar_range and self.bar_range[0] <= price <= self.bar_range[1]:
            return theme.RANGE_BG  # 委量 columns inside the current bar's range
        return theme.LADDER_BG

    def _fg(self, price: int, col: int) -> str:
        if col == COL_PRICE:
            if price in (self.up, self.down) and price != self.last:
                return theme.TEXT  # white on the red/green limit cell
            if price > self.reference:
                return theme.UP
            if price < self.reference:
                return theme.DOWN
            return theme.FLAT_ON_LAST if price == self.last else theme.TEXT
        if col in (COL_BUY_MIT, COL_SELL_MIT):
            return theme.MIT_TEXT
        return theme.TEXT

    def _brush(self, color: str) -> QBrush:
        b = self._brushes.get(color)
        if b is None:
            b = self._brushes[color] = QBrush(QColor(color))
        return b


def _qty(v: int | None) -> str:
    return str(v) if v else ""


def hover_spans(col: int) -> list[tuple[int, int]]:
    """Column spans (first, last) to outline when hovering a placeable column.

    觸價 or 委託 → that side's 委量 + 價位, plus the hovered cell itself.
    Other columns cannot place orders and get no outline.
    """
    if col in (COL_BUY_MIT, COL_BUY_ORD):
        return [(COL_BID, COL_PRICE), (col, col)]
    if col in (COL_SELL_ORD, COL_SELL_MIT):
        return [(COL_PRICE, COL_ASK), (col, col)]
    return []


def edge_ticks(scrolling_ms: float) -> int:
    """Ticks per edge-scroll step after scrolling for `scrolling_ms`."""
    return next(ticks for after, ticks in EDGE_SPEEDS if scrolling_ms >= after)


class LadderView(QTableView):
    cell_pressed = pyqtSignal(int, int, object)  # price, column, Qt.MouseButton
    recenter_requested = pyqtSignal()
    hold_changed = pyqtSignal(bool)              # True: 自動置中 paused by a mouse scroll

    def __init__(self, model: LadderModel):
        super().__init__()
        self.setModel(model)
        self.setMouseTracking(True)
        self.hover: tuple[int, int] | None = None  # (row, column) of a hovered placeable cell
        self.hold = False
        self._edge_dir = 0              # +1 scrolling up, -1 down, 0 idle
        self._edge_since = 0.0          # monotonic time the mouse reached the edge row
        self._edge_timer = QTimer(self)
        self._edge_timer.setInterval(EDGE_INTERVAL_MS)
        self._edge_timer.timeout.connect(self.edge_step)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCornerButtonEnabled(False)
        vh = self.verticalHeader()
        vh.setVisible(False)
        vh.setMinimumSectionSize(1)
        vh.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)  # rows fill the view exactly
        hh = self.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        hh.setSectionsClickable(False)
        hh.setHighlightSections(False)
        self.setStyleSheet(theme.LADDER_QSS)

    def ladder(self) -> LadderModel:
        return self.model()  # type: ignore[return-value]

    # ---- geometry ---------------------------------------------------------------

    def resizeEvent(self, e: QResizeEvent) -> None:
        super().resizeEvent(e)
        self.ladder().set_rows(self.viewport().height() // ROW_HEIGHT)

    def center_on(self, price: int) -> None:
        self.ladder().center_on(price)

    def page(self, direction: int) -> None:
        """direction -1 = ▲ (higher prices), +1 = ▼ (lower prices)."""
        m = self.ladder()
        m.shift(-direction * max(1, m.rows - 3))

    # ---- input --------------------------------------------------------------------

    def mousePressEvent(self, e: QMouseEvent) -> None:
        idx = self.indexAt(e.position().toPoint())
        self.setFocus()
        if idx.isValid():
            self.cell_pressed.emit(self.ladder().price_at(idx.row()), idx.column(), e.button())

    def mouseDoubleClickEvent(self, e: QMouseEvent) -> None:
        self.mousePressEvent(e)  # a fast second click is another order, not a "double click"

    def wheelEvent(self, e: QWheelEvent) -> None:
        dy = e.angleDelta().y()
        if dy:
            self.ladder().shift(WHEEL_TICKS if dy > 0 else -WHEEL_TICKS)
            self.set_hold(True)
        e.accept()

    # ---- edge scrolling and hold ------------------------------------------------------

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        pos = e.position().toPoint()
        row, col = self.rowAt(pos.y()), self.columnAt(pos.x())
        last_row = self.ladder().rows - 1
        self.set_edge(1 if row == 0 else -1 if row == last_row else 0)
        self.set_hover(row, col)
        super().mouseMoveEvent(e)

    def leaveEvent(self, e: QEvent) -> None:
        self.set_edge(0)
        self.set_hold(False)
        self.set_hover(-1, -1)
        super().leaveEvent(e)

    # ---- hover outline --------------------------------------------------------------

    def set_hover(self, row: int, col: int) -> None:
        new = (row, col) if row >= 0 and hover_spans(col) else None
        if new != self.hover:
            self.hover = new
            self.viewport().update()

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        if self.hover is None:
            return
        row, col = self.hover
        m = self.ladder()
        if row >= m.rowCount():
            return
        painter = QPainter(self.viewport())
        pen = QPen(QColor(theme.HOVER_BOX), HOVER_PEN_WIDTH)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # The pen is centred on the path, so inset by half its width to keep the line
        # exactly inside the cells (an integer QRect would spill 1 px into the next cell).
        half = HOVER_PEN_WIDTH / 2
        for first, last in hover_spans(col):
            rect = self.visualRect(m.index(row, first)).united(self.visualRect(m.index(row, last)))
            painter.drawRect(QRectF(rect).adjusted(half, half, -half, -half))
        painter.end()

    def set_edge(self, direction: int) -> None:
        if direction == self._edge_dir:
            return
        self._edge_dir = direction
        if direction:
            self._edge_since = time.monotonic()
            self._edge_timer.start()
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self._edge_timer.stop()
            self.unsetCursor()

    def edge_step(self, hovered_ms: float | None = None) -> None:
        """One edge-scroll step; `hovered_ms` overrides the clock (tests)."""
        if not self._edge_dir:
            return
        if hovered_ms is None:
            hovered_ms = (time.monotonic() - self._edge_since) * 1000
        if hovered_ms < EDGE_DELAY_MS:
            return
        self.set_hold(True)
        self.ladder().shift(self._edge_dir * edge_ticks(hovered_ms - EDGE_DELAY_MS))

    def set_hold(self, on: bool) -> None:
        if on != self.hold:
            self.hold = on
            self.hold_changed.emit(on)

    def keyPressEvent(self, e: QKeyEvent) -> None:
        key, m = e.key(), self.ladder()
        if key == Qt.Key.Key_Space:
            self.set_hold(False)
            self.recenter_requested.emit()
        elif key == Qt.Key.Key_Up:
            m.shift(1)
        elif key == Qt.Key.Key_Down:
            m.shift(-1)
        elif key == Qt.Key.Key_PageUp:
            self.page(-1)
        elif key == Qt.Key.Key_PageDown:
            self.page(1)
        else:
            super().keyPressEvent(e)
