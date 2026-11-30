"""Transaction report: metrics + a self-contained HTML file."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ..core.contracts import ContractSpec
from ..core.models import Bar, CashFlow, ClosedTrade, Fill, FillTag, Order, OrderType, Session, Side

TEMPLATE_DIR = Path(__file__).parent
SESSIONS = (Session.NIGHT, Session.DAY)  # a trading day starts with its night session


INTERVALS = (1, 5, 15, 60)  # K-bar minutes the report chart can switch between
DEFAULT_INTERVAL = 5


@dataclass
class ReportInput:
    orders: list[Order]
    fills: list[Fill]
    closed_trades: list[ClosedTrade]
    cash_flows: list[CashFlow]
    specs: Mapping[str, ContractSpec]
    bars: list[Bar] = field(default_factory=list)  # recorded 1-minute bars


def bucket(t: datetime, interval: int) -> datetime:
    """Start of the `interval`-minute bucket containing `t` (interval divides 60)."""
    t = t.replace(second=0, microsecond=0)
    return t - timedelta(minutes=t.minute % interval)


def kline_data(product: str, bars: list[Bar], fills: list[Fill], trades: list[ClosedTrade],
               interval: int) -> dict | None:
    """Chart data for one product: time slots (with or without a candle) and fill marks.

    Slots are the union of bar buckets and fill buckets, in time order, so session
    gaps take no space and a fill with no recorded candle still gets its own slot.
    Returns None when the product has neither bars nor fills.
    """
    bars = [b for b in bars if b.product == product]
    fills = [f for f in fills if f.product == product]
    if not bars and not fills:
        return None

    candles: dict[datetime, list] = {}  # bucket -> [o, h, l, c, v]
    labels: dict[datetime, tuple[str, str]] = {}  # bucket -> (trading day, session)
    for b in sorted(bars, key=lambda b: b.start):
        k = bucket(b.start, interval)
        labels.setdefault(k, (b.trading_day.isoformat(), b.session.value))
        c = candles.get(k)
        if c is None:
            candles[k] = [b.open, b.high, b.low, b.close, b.volume]
        else:
            c[1], c[2], c[3] = max(c[1], b.high), min(c[2], b.low), b.close
            c[4] += b.volume
    for f in fills:
        labels.setdefault(bucket(f.time, interval), (f.trading_day.isoformat(), f.session.value))

    keys = sorted(labels)
    index = {k: i for i, k in enumerate(keys)}
    slots = [[f"{k:%m-%d %H:%M}", *labels[k], *(candles.get(k) or [None] * 5)] for k in keys]

    net_by_fill: dict[int, int] = {}
    for t in trades:
        net_by_fill[t.close_fill_id] = net_by_fill.get(t.close_fill_id, 0) + t.net
    marks = []
    for f in sorted(fills, key=lambda f: (f.time, f.id)):
        if f.open_qty and f.close_qty:
            oc = f"平 {f.close_qty}／新 {f.open_qty}"
        else:
            oc = "平" if f.close_qty else "新"
        marks.append({
            "i": index[bucket(f.time, interval)],
            "b": f.side is Side.BUY,
            "open": f.close_qty == 0,       # solid when the fill only opened a position
            "p": f.price, "q": f.qty, "t": f"{f.time:%m-%d %H:%M:%S}", "oc": oc,
            "pnl": net_by_fill.get(f.id) if f.close_qty else None,
            "tag": "" if f.tag is FillTag.NORMAL else f.tag.value,
        })
    return {"slots": slots, "marks": marks, "has_bars": bool(candles)}


def _json_for_script(obj: Any) -> str:
    """JSON safe to embed in <script type="application/json">."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def summarize(trades: list[ClosedTrade], fills: Iterable[Fill]) -> dict:
    nets = [t.net for t in trades]
    wins = [n for n in nets if n > 0]
    losses = [n for n in nets if n < 0]
    cum = peak = max_dd = 0
    for n in nets:
        cum += n
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
    return {
        "trades": len(trades),
        "contracts": sum(f.qty for f in fills),
        "gross": sum(t.gross for t in trades),
        "commission": sum(t.commission for t in trades),
        "tax": sum(t.tax for t in trades),
        "net": sum(nets),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": len(wins) / len(trades) if trades else None,
        "avg_win": sum(wins) / len(wins) if wins else None,
        "avg_loss": sum(losses) / len(losses) if losses else None,
        "profit_factor": sum(wins) / -sum(losses) if losses else None,
        "largest_win": max(wins, default=None),
        "largest_loss": min(losses, default=None),
        "max_drawdown": max_dd,
    }


def daily_rows(trades: list[ClosedTrade], fills: list[Fill]) -> list[dict]:
    days = sorted({t.trading_day for t in trades} | {f.trading_day for f in fills})
    out = []
    for d in days:
        sessions = []
        for s in SESSIONS:
            ts = [t for t in trades if t.trading_day == d and t.session is s]
            fs = [f for f in fills if f.trading_day == d and f.session is s]
            if ts or fs:  # skip sessions with no activity
                sessions.append({"session": s.value, **summarize(ts, fs)})
        ts = [t for t in trades if t.trading_day == d]
        fs = [f for f in fills if f.trading_day == d]
        out.append({"day": d, "sessions": sessions, "total": summarize(ts, fs)})
    return out


def equity_svg(trades: list[ClosedTrade], width: int = 960, height: int = 260) -> str:
    """Cumulative net P&L by closed trade, as inline SVG."""
    if not trades:
        return ""
    pad_l, pad_r, pad_t, pad_b = 70, 16, 16, 28
    cum, series = 0, [0]
    for t in trades:
        cum += t.net
        series.append(cum)
    lo, hi = min(series), max(series)
    if lo == hi:
        lo, hi = lo - 1, hi + 1
    w, h = width - pad_l - pad_r, height - pad_t - pad_b
    x = lambda i: pad_l + w * i / (len(series) - 1)  # noqa: E731
    y = lambda v: pad_t + h * (hi - v) / (hi - lo)    # noqa: E731
    pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(series))
    zero = y(0)
    ticks = "".join(
        f'<line x1="{pad_l}" x2="{width - pad_r}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="grid"/>'
        f'<text x="{pad_l - 8}" y="{y(v) + 4:.1f}" text-anchor="end" class="axis">{v:,.0f}</text>'
        for v in (hi, (hi + lo) / 2, lo))
    first, last = trades[0].close_time, trades[-1].close_time
    color = "var(--profit)" if series[-1] >= 0 else "var(--loss)"
    return (
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="累計損益曲線">'
        f'{ticks}'
        f'<line x1="{pad_l}" x2="{width - pad_r}" y1="{zero:.1f}" y2="{zero:.1f}" class="zero"/>'
        f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2"/>'
        f'<circle cx="{x(len(series) - 1):.1f}" cy="{y(series[-1]):.1f}" r="3.5" fill="{color}"/>'
        f'<text x="{pad_l}" y="{height - 8}" class="axis">{first:%Y-%m-%d}</text>'
        f'<text x="{width - pad_r}" y="{height - 8}" text-anchor="end" class="axis">'
        f'{last:%Y-%m-%d}　共 {len(trades)} 筆</text></svg>')


def build_report(data: ReportInput, start: date, end: date, generated: datetime) -> str:
    """Report on every product for the trading days [start, end]."""
    in_range = lambda d: start <= d <= end                        # noqa: E731
    trades = sorted((t for t in data.closed_trades if in_range(t.trading_day)),
                    key=lambda t: (t.close_time, t.id))
    fills = sorted((f for f in data.fills if in_range(f.trading_day)), key=lambda f: (f.time, f.id))
    orders = sorted((o for o in data.orders if in_range(o.trading_day)), key=lambda o: (o.time, o.id))
    flows = [c for c in data.cash_flows if in_range(c.time.date())]
    products = list(data.specs)
    bars = [b for b in data.bars if in_range(b.trading_day)]
    klines = []
    traded = {f.product for f in fills}
    for p in products:
        if p not in traded:  # only the products actually traded in the period get a chart
            continue
        # every interval is embedded, so the page can switch between them without the app
        charts = {iv: kline_data(p, bars, fills, trades, iv) for iv in INTERVALS}
        klines.append({"title": f"{data.specs[p].name} ({p})", "has_bars": charts[DEFAULT_INTERVAL]["has_bars"],
                       "json": _json_for_script({"default": DEFAULT_INTERVAL, "charts": charts})})
    by_product = [
        {"product": p, "name": data.specs[p].name,
         **summarize([t for t in trades if t.product == p], [f for f in fills if f.product == p])}
        for p in products]

    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), autoescape=select_autoescape(["html", "j2"]))
    env.filters["money"] = lambda v: "—" if v is None else f"{v:,.0f}"
    env.filters["pct"] = lambda v: "—" if v is None else f"{v:.1%}"
    env.filters["ratio"] = lambda v: "—" if v is None else f"{v:.2f}"
    env.filters["pnl"] = lambda v: "" if not v else ("profit" if v > 0 else "loss")
    env.filters["direction"] = lambda s: "多單" if s is Side.BUY else "空單"
    return env.get_template("template.html.j2").render(
        start=start, end=end, generated=generated,
        summary=summarize(trades, fills), chart=equity_svg(trades), daily=daily_rows(trades, fills),
        by_product=by_product, trades=trades, fills=fills, orders=orders, flows=flows,
        klines=klines, intervals=INTERVALS, default_interval=DEFAULT_INTERVAL,
        order_price=_order_price_text, OrderType=OrderType,
    )


def _order_price_text(o: Order) -> str:
    if o.type is OrderType.MIT:
        return f"觸 {o.trigger_price:,}"
    if o.type is OrderType.LIMIT:
        return f"{o.price:,}"
    return "市價"


def write_report(html: str, folder: str | Path, start: date, end: date) -> Path:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"報表_{start:%Y-%m-%d}_{end:%Y-%m-%d}.html"
    path.write_text(html, encoding="utf-8")
    return path
