"""Candlestick chart drawn with QPainter: candles, MA lines, volume, crosshair, scroll and zoom.

The X axis is candle index, not time, so closed hours take no space (like the report's chart).
The view is anchored at the right edge: `offset` is how many of the newest candles are scrolled
out of view (0 = following the latest).
"""
from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPainterPath, QPen, QPolygonF, QWheelEvent
from PyQt6.QtWidgets import QScrollBar, QWidget

from ..market.replay import DAILY, MA_PERIODS, Candle, is_daily, session_open
from . import theme

MA_COLORS = {5: "#ffd23f", 10: "#ff7bd5", 20: "#3fa9ff"}
SEPARATOR = "#5a5a5a"
ROLL_COLOR = "#ff9a3c"
CROSSHAIR = "#bdbdbd"
AXIS_TEXT = "#c8c8c8"
BUY_MARK = "#ff4fd8"   # order lines and fill marks: distinct from the red / green candles
SELL_MARK = "#4fc3ff"

AXIS_W = 76      # price axis on the right
TIME_H = 20      # time labels at the bottom
LEGEND_H = 20    # MA values at the top
VOL_RATIO = 0.2  # share of the plot height used by the volume pane
PANE_GAP = 6
RIGHT_PAD = 3    # empty slots right of the newest candle
MIN_SLOT, MAX_SLOT = 2.0, 40.0
DEFAULT_SLOT = 12.0  # px per candle when a replay starts (mouse wheel zooms)
SCROLLBAR_QSS = f"""
QScrollBar:horizontal {{ background: #1c1c1c; height: 16px; margin: 0; border-top: 1px solid {theme.GRID}; }}
QScrollBar::handle:horizontal {{ background: #6a6a6a; min-width: 40px; border-radius: 3px; margin: 3px 0; }}
QScrollBar::handle:horizontal:hover {{ background: #9a9a9a; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: none; }}
"""
LABEL_MIN_PX = 80    # time labels: the step is chosen so labels are at least this far apart
LABEL_GAP = 12       # px between neighbouring label texts
# Intraday time-label steps in minutes: 15 minutes or a multiple, aligned to the clock.
TIME_STEPS = (15, 30, 60, 120, 180, 240, 360, 720)
# Coarser than that (day candles, or long candles zoomed out): label the first candle of each
# day / week / month / quarter / year, with the typical number of trading days in each.
PERIODS = (("day", 1), ("week", 5), ("month", 21), ("quarter", 63), ("year", 250))
PERIOD_FORMATS = {"day": "%m/%d", "week": "%m/%d", "month": "%Y/%m", "quarter": "%Y/%m", "year": "%Y"}
TRADING_MINUTES_PER_DAY = 1140  # 夜盤 14 h + 日盤 5 h
_EPOCH = datetime(2000, 1, 1)


@dataclass(frozen=True)
class TimeLabel:
    pos: float   # in candle units: candle i spans [i - 0.5, i + 0.5]
    text: str
    time: datetime


def _period_key(d, period: str):
    if period == "day":
        return d
    if period == "week":
        return d.isocalendar()[:2]
    if period == "month":
        return d.year, d.month
    if period == "quarter":
        return d.year, (d.month - 1) // 3
    return d.year


def time_labels(candles: list[Candle], lo: int, hi: int, interval: int, slot: float,
                hide_dates: bool, width) -> list[TimeLabel]:
    """Time-axis labels for candles[lo:hi], anchored to fixed times.

    Each label marks a round time (intraday: a multiple of 15 minutes, chosen by zoom), so as the
    chart scrolls a label moves with its candles and never changes its text. A label is dropped
    when it would overlap the label candidate just before it; that only depends on those two
    candidates, never on where the view starts, so the result is stable while scrolling.
    `width(text)` measures text in px.
    """
    if not candles or lo >= hi:
        return []
    cands: list[TimeLabel] = []
    step = None if is_daily(interval) else \
        next((s for s in TIME_STEPS if s / interval * slot >= LABEL_MIN_PX), None)
    if step is None:  # label calendar periods instead of times of day
        if hide_dates:
            return []
        if is_daily(interval):
            per_day, choices = DAILY / interval, PERIODS[1:]
        else:
            per_day, choices = max(1.0, TRADING_MINUTES_PER_DAY / interval), PERIODS
        period, days = next(((name, n) for name, n in choices if n * per_day * slot >= LABEL_MIN_PX),
                            PERIODS[-1])
        back = int(3 * days * per_day) + 2
        for i in range(max(1, lo - back), hi):
            d0 = candles[i - 1].day or candles[i - 1].start.date()
            d = candles[i].day or candles[i].start.date()
            if _period_key(d, period) != _period_key(d0, period):
                cands.append(TimeLabel(float(i), f"{d:{PERIOD_FORMATS[period]}}", candles[i].start))
    else:
        back = int(3 * step / interval) + 2  # far enough back to find the previous candidate
        for i in range(max(0, lo - back), hi):
            c = candles[i]
            m0 = int((c.start - _EPOCH).total_seconds() // 60)
            m_last = int((c.last - _EPOCH).total_seconds() // 60)
            b = -(-m0 // step) * step  # first boundary at or after the candle's start
            while b < m0 + interval and b <= m_last:  # inside the candle and already happened
                pos = i - 0.5 + (b - m0 + 0.5) / interval
                cands.append(TimeLabel(pos, "", _EPOCH + timedelta(minutes=b)))
                b += step
        out, prev = [], None
        for cd in cands:  # a date is shown on the first label of each date and of each session
            show_date = not hide_dates and (prev is None or prev.time.date() != cd.time.date()
                                            or session_open(prev.time) != session_open(cd.time))
            text = f"{cd.time:%m/%d %H:%M}" if show_date else f"{cd.time:%H:%M}"
            prev = cd
            out.append(TimeLabel(cd.pos, text, cd.time))
        cands = out
    labels = []
    for k, cd in enumerate(cands):
        if k > 0:
            before = cands[k - 1]
            need = (width(before.text) + width(cd.text)) / 2 + LABEL_GAP
            if (cd.pos - before.pos) * slot < need:
                continue  # would overlap the previous candidate: keep the earlier one
        if lo - 0.5 <= cd.pos <= hi - 0.5:
            labels.append(cd)
    return labels


@dataclass
class ChartLine:
    """A working limit / MIT order from `start` until `end` (None: still working)."""
    price: int
    start: datetime
    end: datetime | None
    buy: bool
    mit: bool


@dataclass
class ChartMark:
    """A fill: solid when it only opened a position, hollow when it closed one."""
    time: datetime
    price: int
    buy: bool
    opening: bool


def candle_label(c: Candle, interval: int, hide_dates: bool) -> str:
    if is_daily(interval):
        if hide_dates:
            return ""
        return f"{c.day or c.start.date():%Y/%m/%d}"
    return f"{c.start:%H:%M}" if hide_dates else f"{c.start:%Y/%m/%d %H:%M}"


def _nice_step(span: float, target: int = 8) -> int:
    raw = max(span / target, 1)
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 5, 10):
        if raw <= m * mag:
            return int(m * mag)
    return int(10 * mag)


class CandleChart(QWidget):
    older_wanted = pyqtSignal()  # scrolled to the oldest loaded candle

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumSize(480, 300)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.candles: list[Candle] = []
        self.ma: dict[int, list[float | None]] = {}
        self.interval = 1
        self.hide_dates = False
        self.slot = DEFAULT_SLOT
        self.offset = 0
        self._mouse: QPointF | None = None
        self._drag: tuple[float, int] | None = None
        self._older_asked_at = -1
        # owned by the chart, so a pending request dies with it (a bare singleShot could fire
        # after the chart is deleted)
        self._older_timer = QTimer(self)
        self._older_timer.setSingleShot(True)
        self._older_timer.setInterval(0)
        self._older_timer.timeout.connect(self.older_wanted)
        self._count = 0  # candles at the last set_data (the list itself grows in place)
        self._firsts: list[datetime] = []
        self.lines: list[ChartLine] = []
        self.marks: list[ChartMark] = []
        self._font = QFont(theme.UI_FONT, 9)
        # Horizontal scroll bar (the owner places it under the chart). Right end = newest candle;
        # value = max_offset() - offset. Reaching the left end loads older data (older_wanted).
        self.scrollbar = QScrollBar(Qt.Orientation.Horizontal)
        self.scrollbar.setToolTip("拖曳查看更早的 K 線；拉到最左邊會自動載入更早的資料")
        self.scrollbar.setStyleSheet(SCROLLBAR_QSS)
        self.scrollbar.valueChanged.connect(self._on_scrollbar)
        self._syncing = False
        self._sync_scrollbar()

    # ---- data ---------------------------------------------------------------------

    def set_data(self, candles: list[Candle], ma: dict[int, list[float | None]], interval: int,
                 hide_dates: bool, prepended: bool = False) -> None:
        """Show new data. A view scrolled back stays on the same candles as new ones arrive.

        `prepended`: older candles were added at the front; the right-anchored view keeps its offset.
        """
        if prepended:
            self._older_asked_at = -1
        elif self.offset and interval == self.interval:
            self.offset = max(0, self.offset + len(candles) - self._count)
        elif interval != self.interval:
            self.offset = 0
        self.candles, self.ma, self.interval, self.hide_dates = candles, ma, interval, hide_dates
        self.offset = min(self.offset, max(0, len(candles) - 1))
        self._sync_scrollbar()
        self._count = len(candles)
        self._firsts = [c.first for c in candles]
        self.update()

    def set_overlay(self, lines: list[ChartLine], marks: list[ChartMark]) -> None:
        self.lines, self.marks = lines, marks
        self.update()

    def index_of(self, t: datetime) -> int | None:
        """The candle containing time `t` (or the last one before it)."""
        i = bisect_right(self._firsts, t) - 1
        return i if i >= 0 else None

    def follow_latest(self) -> None:
        self.set_offset(0)

    def reset_zoom(self) -> None:
        """Default candle width, following the latest candle."""
        self.slot = DEFAULT_SLOT
        self.set_offset(0)

    def set_offset(self, offset: int) -> None:
        self.offset = max(0, min(self.max_offset(), offset))
        self._sync_scrollbar()
        self.update()

    def visible_count(self) -> int:
        """Candles that fit in the plot (besides the empty slots on the right)."""
        return max(1, int(self._plot_right() / self.slot) - RIGHT_PAD)

    def max_offset(self) -> int:
        """Scrolled back as far as possible: the oldest loaded candle at the left edge."""
        return max(0, len(self.candles) - self.visible_count())

    def _sync_scrollbar(self) -> None:
        sb, top = self.scrollbar, self.max_offset()
        self._syncing = True
        sb.setRange(0, top)
        sb.setPageStep(self.visible_count())
        sb.setSingleStep(max(1, self.visible_count() // 10))
        sb.setValue(top - min(self.offset, top))
        self._syncing = False

    def _on_scrollbar(self, value: int) -> None:
        if not self._syncing:
            self.offset = self.max_offset() - value
            self.update()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._sync_scrollbar()

    # ---- geometry -----------------------------------------------------------------

    def _plot_right(self) -> float:
        return self.width() - AXIS_W

    def _panes(self) -> tuple[QRectF, QRectF]:
        top, bottom = LEGEND_H, self.height() - TIME_H
        h = bottom - top
        vol_h = h * VOL_RATIO
        right = self._plot_right()
        price = QRectF(0, top, right, h - vol_h - PANE_GAP)
        vol = QRectF(0, bottom - vol_h, right, vol_h)
        return price, vol

    def _last_index(self) -> int:
        return len(self.candles) - 1 - self.offset

    def _x(self, i: int) -> float:
        """Centre x of candle i."""
        return self._plot_right() - (self._last_index() + RIGHT_PAD - i + 0.5) * self.slot

    def _index_at(self, x: float) -> int | None:
        i = math.floor((x - self._plot_right()) / self.slot) + self._last_index() + RIGHT_PAD + 1
        return i if 0 <= i <= self._last_index() else None

    def _visible(self) -> range:
        last = self._last_index()
        count = int(self._plot_right() / self.slot) - RIGHT_PAD + 1
        return range(max(0, last - count + 1), last + 1)

    # ---- painting -------------------------------------------------------------------

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setFont(self._font)
        p.fillRect(self.rect(), QColor(theme.LADDER_BG))
        price_pane, vol_pane = self._panes()
        vis = self._visible()
        if not self.candles or not vis:
            p.setPen(QColor(theme.MUTED))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "沒有資料")
            p.end()
            return
        if vis.start == 0 and self._older_asked_at != len(self.candles):
            self._older_asked_at = len(self.candles)
            self._older_timer.start()  # emit after painting, never during it

        lo = min(self.candles[i].low for i in vis)
        hi = max(self.candles[i].high for i in vis)
        for values in self.ma.values():
            for i in vis:
                v = values[i] if i < len(values) else None
                if v is not None:
                    lo, hi = min(lo, v), max(hi, v)
        pad = max(1.0, (hi - lo) * 0.06)
        lo, hi = lo - pad, hi + pad

        def y(price: float) -> float:
            return price_pane.top() + (hi - price) / (hi - lo) * price_pane.height()

        self._draw_grid(p, lo, hi, y)
        labels = self._time_labels(p, vis)
        p.setPen(QPen(QColor(theme.GRID), 1, Qt.PenStyle.DotLine))
        for x, _ in labels:  # vertical grid at the labelled times
            p.drawLine(QPointF(x, price_pane.top()), QPointF(x, vol_pane.bottom()))
        self._draw_markers(p, vis, price_pane, vol_pane)
        self._draw_candles(p, vis, y, vol_pane)
        self._draw_ma(p, vis, y, price_pane)
        self._draw_overlay(p, vis, y, price_pane)
        self._draw_last(p, y, price_pane)
        self._draw_time_labels(p, labels)
        self._draw_crosshair(p, price_pane, vol_pane, lo, hi)
        self._draw_legend(p)
        p.end()

    def _draw_grid(self, p: QPainter, lo: float, hi: float, y) -> None:
        step = _nice_step(hi - lo)
        right = self._plot_right()
        v = math.ceil(lo / step) * step
        while v <= hi:
            yy = y(v)
            p.setPen(QPen(QColor(theme.GRID), 1))
            p.drawLine(QPointF(0, yy), QPointF(right, yy))
            p.setPen(QColor(AXIS_TEXT))
            p.drawText(QRectF(right + 4, yy - 8, AXIS_W - 6, 16),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{v:,}")
            v += step
        p.setPen(QPen(QColor(theme.GRID), 1))
        p.drawLine(QPointF(right, 0), QPointF(right, self.height()))

    def _draw_markers(self, p: QPainter, vis: range, price_pane: QRectF, vol_pane: QRectF) -> None:
        """Session separators and contract-month changes.

        Separators only up to 1-hour candles (longer ones would put one every few candles).
        On day charts the month changes every ~20 candles, so it is a short tick at the top.
        """
        separators = self.interval <= 60
        for i in vis:
            c = self.candles[i]
            x = self._x(i) - self.slot / 2
            if c.new_session and i > 0 and separators:
                p.setPen(QPen(QColor(SEPARATOR), 1, Qt.PenStyle.DotLine))
                p.drawLine(QPointF(x, price_pane.top()), QPointF(x, vol_pane.bottom()))
            if c.roll and is_daily(self.interval):
                p.setPen(QPen(QColor(ROLL_COLOR), 2))
                p.drawLine(QPointF(x, price_pane.top()), QPointF(x, price_pane.top() + 8))
            elif c.roll:
                p.setPen(QPen(QColor(ROLL_COLOR), 1, Qt.PenStyle.DashLine))
                p.drawLine(QPointF(x, price_pane.top()), QPointF(x, vol_pane.bottom()))
                p.setPen(QColor(ROLL_COLOR))
                p.drawText(QPointF(x + 3, price_pane.top() + 12), "換月")

    def _draw_candles(self, p: QPainter, vis: range, y, vol_pane: QRectF) -> None:
        body_w = max(1.0, self.slot * 0.7)
        vmax = max((self.candles[i].volume for i in vis), default=0) or 1
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        for i in vis:
            c = self.candles[i]
            color = QColor(theme.UP if c.up else theme.DOWN)
            x = self._x(i)
            p.setPen(QPen(color, 1))
            p.drawLine(QPointF(x, y(c.high)), QPointF(x, y(c.low)))
            if self.slot >= 3:
                top, bot = y(max(c.open, c.close)), y(min(c.open, c.close))
                p.fillRect(QRectF(x - body_w / 2, top, body_w, max(1.0, bot - top)), color)
            vh = c.volume / vmax * vol_pane.height()
            p.fillRect(QRectF(x - body_w / 2, vol_pane.bottom() - vh, body_w, vh), color)

    def _draw_ma(self, p: QPainter, vis: range, y, pane: QRectF) -> None:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.save()
        p.setClipRect(pane)
        for period in MA_PERIODS:
            values = self.ma.get(period, [])
            path = QPainterPath()
            started = False
            for i in vis:
                v = values[i] if i < len(values) else None
                if v is None:
                    started = False
                    continue
                pt = QPointF(self._x(i), y(v))
                if started:
                    path.lineTo(pt)
                else:
                    path.moveTo(pt)
                    started = True
            p.setPen(QPen(QColor(MA_COLORS[period]), 1.3))
            p.drawPath(path)
        p.restore()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)

    def _draw_overlay(self, p: QPainter, vis: range, y, pane: QRectF) -> None:
        if not (self.lines or self.marks):
            return
        p.save()
        p.setClipRect(pane)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        last = len(self.candles) - 1
        stacked = {True: 0, False: 0}  # edge tags already drawn at the top / bottom
        for ln in self.lines:
            i0 = self.index_of(ln.start)
            i0 = 0 if i0 is None else i0
            i1 = self.index_of(ln.end) if ln.end is not None else last
            if i1 is None or i1 < vis.start or i0 > vis.stop - 1:
                continue
            yy = y(ln.price)
            color = QColor(BUY_MARK if ln.buy else SELL_MARK)
            if not pane.top() < yy < pane.bottom():
                if ln.end is None:  # a working order outside the visible prices: tag at the edge
                    kind = ("觸" if ln.mit else "限") + ("買" if ln.buy else "賣")
                    above = yy <= pane.top()
                    shift = 16 * stacked[above]
                    stacked[above] += 1
                    p.setPen(color)
                    p.drawText(QPointF(self._plot_right() - 130,
                                       pane.top() + 14 + shift if above else pane.bottom() - 4 - shift),
                               f"{'▲' if above else '▼'} {kind} {ln.price:,}")
                continue
            style = Qt.PenStyle.DotLine if ln.mit else Qt.PenStyle.DashLine
            p.setPen(QPen(color, 1.6, style))
            x0 = self._x(i0) - self.slot / 2
            x1 = self._x(i1) + self.slot / 2
            p.drawLine(QPointF(x0, yy), QPointF(x1, yy))
            if ln.end is None:
                kind = ("觸" if ln.mit else "限") + ("買" if ln.buy else "賣")
                text = f"{kind} {ln.price:,}"
                w = p.fontMetrics().horizontalAdvance(text)
                p.setPen(color)
                # after the line's end, but never past the price axis (it would be clipped)
                p.drawText(QPointF(min(x1 + 3, self._plot_right() - w - 4), yy - 3), text)
        size = max(4.0, min(8.0, self.slot * 0.6))
        for mk in self.marks:
            i = self.index_of(mk.time)
            if i is None or i not in vis:
                continue
            x, yy = self._x(i), y(mk.price)
            d = size if mk.buy else -size  # buy: apex at the price pointing up; sell: pointing down
            tri = QPolygonF([QPointF(x, yy), QPointF(x - size * 0.8, yy + d * 1.4),
                             QPointF(x + size * 0.8, yy + d * 1.4)])
            color = QColor(BUY_MARK if mk.buy else SELL_MARK)
            p.setPen(QPen(color, 1.5))
            p.setBrush(color if mk.opening else QColor(theme.LADDER_BG))
            p.drawPolygon(tri)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.restore()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)

    def _draw_last(self, p: QPainter, y, pane: QRectF) -> None:
        c = self.candles[-1]
        yy = y(c.close)
        if not pane.top() <= yy <= pane.bottom():
            return
        color = QColor(theme.UP if c.up else theme.DOWN)
        p.setPen(QPen(color, 1, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(0, yy), QPointF(self._plot_right(), yy))
        self._axis_tag(p, yy, f"{c.close:,}", color, QColor("#000000"))

    def _axis_tag(self, p: QPainter, yy: float, text: str, bg: QColor, fg: QColor) -> None:
        r = QRectF(self._plot_right() + 1, yy - 9, AXIS_W - 2, 18)
        p.fillRect(r, bg)
        p.setPen(fg)
        p.drawText(r.adjusted(3, 0, 0, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)

    def _time_labels(self, p: QPainter, vis: range) -> list[tuple[float, str]]:
        """(x, text) of the time labels that fit inside the plot."""
        fm = p.fontMetrics()
        out = []
        for lb in time_labels(self.candles, vis.start, vis.stop, self.interval, self.slot,
                              self.hide_dates, fm.horizontalAdvance):
            x = self._plot_right() - (self._last_index() + RIGHT_PAD - lb.pos + 0.5) * self.slot
            w = fm.horizontalAdvance(lb.text)
            if x - w / 2 >= 0 and x + w / 2 <= self._plot_right():
                out.append((x, lb.text))
        return out

    def _draw_time_labels(self, p: QPainter, labels: list[tuple[float, str]]) -> None:
        p.setPen(QColor(AXIS_TEXT))
        base = self.height() - TIME_H
        for x, text in labels:
            w = p.fontMetrics().horizontalAdvance(text)
            p.drawText(QRectF(x - w / 2, base + 2, w + 2, TIME_H - 2), Qt.AlignmentFlag.AlignCenter, text)

    def _draw_crosshair(self, p: QPainter, price_pane: QRectF, vol_pane: QRectF,
                        lo: float, hi: float) -> None:
        m = self._mouse
        if m is None or m.x() >= self._plot_right() or self._drag is not None:
            return
        p.setPen(QPen(QColor(CROSSHAIR), 1, Qt.PenStyle.DotLine))
        p.drawLine(QPointF(m.x(), price_pane.top()), QPointF(m.x(), vol_pane.bottom()))
        if price_pane.top() <= m.y() <= price_pane.bottom():
            p.drawLine(QPointF(0, m.y()), QPointF(self._plot_right(), m.y()))
            price = hi - (m.y() - price_pane.top()) / price_pane.height() * (hi - lo)
            self._axis_tag(p, m.y(), f"{round(price):,}", QColor("#3d3d3d"), QColor(theme.TEXT))
        i = self._index_at(m.x())
        if i is None:
            return
        c = self.candles[i]
        lines = [candle_label(c, self.interval, self.hide_dates) or "日K",
                 f"開 {c.open:,}", f"高 {c.high:,}", f"低 {c.low:,}", f"收 {c.close:,}",
                 f"量 {c.volume:,}"]
        fm = p.fontMetrics()
        w = max(fm.horizontalAdvance(s) for s in lines) + 14
        h = fm.height() * len(lines) + 8
        left = 6 if m.x() > self._plot_right() / 2 else self._plot_right() - w - 6
        box = QRectF(left, price_pane.top() + 4, w, h)
        p.fillRect(box, QColor(20, 20, 20, 225))
        p.setPen(QColor(theme.GRID))
        p.drawRect(box)
        p.setPen(QColor(theme.TEXT))
        for k, s in enumerate(lines):
            p.drawText(QPointF(box.left() + 7, box.top() + 4 + fm.ascent() + k * fm.height()), s)

    def _draw_legend(self, p: QPainter) -> None:
        i = self._index_at(self._mouse.x()) if self._mouse is not None else None
        if i is None:
            i = len(self.candles) - 1
        x = 6.0
        for period in MA_PERIODS:
            values = self.ma.get(period, [])
            v = values[i] if i < len(values) else None
            text = f"MA{period} {v:,.1f}" if v is not None else f"MA{period} —"
            p.setPen(QColor(MA_COLORS[period]))
            p.drawText(QPointF(x, LEGEND_H - 5), text)
            x += p.fontMetrics().horizontalAdvance(text) + 18

    # ---- mouse ------------------------------------------------------------------------

    def mousePressEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag = (e.position().x(), self.offset)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        self._mouse = e.position()
        if self._drag is not None:
            x0, off0 = self._drag
            moved = round((e.position().x() - x0) / self.slot)
            self.offset = max(0, min(self.max_offset(), off0 + moved))
            self._sync_scrollbar()
        self.update()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:
        self._drag = None
        self.unsetCursor()
        self.update()

    def mouseDoubleClickEvent(self, e: QMouseEvent) -> None:
        self.follow_latest()

    def leaveEvent(self, e) -> None:
        self._mouse = None
        self.update()

    def wheelEvent(self, e: QWheelEvent) -> None:
        factor = 1.15 if e.angleDelta().y() > 0 else 1 / 1.15
        self.slot = max(MIN_SLOT, min(MAX_SLOT, self.slot * factor))
        self.offset = min(self.offset, self.max_offset())
        self._sync_scrollbar()
        self.update()
