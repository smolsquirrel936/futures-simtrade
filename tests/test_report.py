from datetime import date, datetime

import pytest

from simtrade.core.models import Bar, ClosedTrade, FillTag, Session, Side
from simtrade.report.builder import (
    ReportInput, build_report, daily_rows, equity_svg, summarize, write_report,
)

from .conftest import make_engine, make_quote


def trade(net, day=date(2026, 11, 26), session=Session.DAY, i=1):
    t = datetime(2026, 11, 26, 10, i)
    return ClosedTrade(i, "TMF", "TMFL6", Side.BUY, 1, i, i, t, t, 38_000, 38_000, 0,
                       net, 0, 0, net, day, session, FillTag.NORMAL)


def test_summary_metrics():
    trades = [trade(1_000, i=1), trade(-400, i=2), trade(-600, i=3), trade(2_000, i=4)]
    s = summarize(trades, [])
    assert s["net"] == 2_000
    assert s["win_rate"] == 0.5
    assert s["avg_win"] == 1_500 and s["avg_loss"] == -500
    assert s["profit_factor"] == pytest.approx(3.0)
    assert s["largest_win"] == 2_000 and s["largest_loss"] == -600
    assert s["max_drawdown"] == 1_000  # peak 1,000 -> trough 0


def test_summary_empty():
    s = summarize([], [])
    assert s["trades"] == 0 and s["win_rate"] is None and s["profit_factor"] is None


def test_daily_rows_split_night_and_day():
    trades = [trade(100, session=Session.NIGHT, i=1), trade(200, session=Session.DAY, i=2),
              trade(50, day=date(2026, 11, 27), session=Session.NIGHT, i=3)]
    rows = daily_rows(trades, [])
    assert [r["day"] for r in rows] == [date(2026, 11, 26), date(2026, 11, 27)]
    first = rows[0]
    assert [s["session"] for s in first["sessions"]] == ["夜盤", "日盤"]
    assert [s["net"] for s in first["sessions"]] == [100, 200]
    assert first["total"]["net"] == 300


def test_equity_svg():
    assert equity_svg([]) == ""
    svg = equity_svg([trade(100, i=1), trade(-50, i=2)])
    assert svg.startswith("<svg") and "polyline" in svg


def test_full_report_from_engine(tmp_path):
    eng = make_engine()
    eng.update_quote(make_quote(last=38_000))
    eng.place_market("TMF", Side.BUY, 1)
    mit = eng.place_mit("TMF", Side.SELL, 38_100, 1)
    eng.update_quote(make_quote(last=38_100, bid=38_100, ask=38_101))
    eng.place_mit("TMF", Side.BUY, 37_000, 1)
    eng.place_limit("TMF", Side.BUY, 34_000, 1)  # rejected: outside limits
    acct = eng.account
    data = ReportInput(list(eng.orders.values()), acct.fills, acct.closed_trades, acct.cash_flows, eng.specs)
    html = build_report(data, date(2026, 11, 26), date(2026, 11, 26), datetime(2026, 11, 26, 12, 0))

    net = acct.closed_trades[0].net
    assert net == (38_100 - 38_001) * 10 - 2 * 52 - 8 - 8
    assert f"{net:,}" in html
    assert "<svg" in html
    assert "超出漲跌停" in html
    assert f"由觸價單 #{mit.id} 觸發" in html
    assert "觸 37,000" in html
    path = write_report(html, tmp_path / "out", date(2026, 11, 26), date(2026, 11, 26))
    assert path.name == "報表_2026-11-26_2026-11-26.html" and path.read_text(encoding="utf-8") == html


def test_report_covers_all_products_and_filters_range():
    eng = make_engine(balance=1_000_000)
    for p in ("TMF", "MTX"):
        eng.update_quote(make_quote(product=p))
        eng.place_market(p, Side.BUY, 1)
        eng.place_market(p, Side.SELL, 1)
    acct = eng.account
    data = ReportInput(list(eng.orders.values()), acct.fills, acct.closed_trades, acct.cash_flows, eng.specs)
    html = build_report(data, date(2026, 11, 26), date(2026, 11, 26), datetime(2026, 11, 26))
    assert "MXFL6" in html and "TMFL6" in html
    empty = build_report(data, date(2026, 11, 27), date(2026, 11, 27), datetime(2026, 11, 27))
    assert "此期間無平倉紀錄" in empty


def test_kline_only_for_traded_products():
    eng = make_engine()
    eng.update_quote(make_quote(last=38_000))
    eng.place_market("TMF", Side.BUY, 1)
    eng.place_market("TMF", Side.SELL, 1)
    acct = eng.account
    t, day = datetime(2026, 11, 26, 9, 0), date(2026, 11, 26)
    bars = [Bar(p, t, day, Session.DAY, 38_000, 38_010, 37_990, 38_005, 10) for p in ("TMF", "MTX", "TX")]
    data = ReportInput(list(eng.orders.values()), acct.fills, acct.closed_trades, acct.cash_flows,
                       eng.specs, bars)
    html = build_report(data, day, day, datetime(2026, 11, 26, 12, 0))
    kline = html[html.index('<section id="kline">'):html.index('<section id="daily">')]
    assert kline.count('<div class="kchart">') == 1 and "(TMF)" in kline
    assert "(MTX)" not in kline and "(TX)" not in kline  # recorded bars, but not traded
    quiet = build_report(data, date(2026, 11, 27), date(2026, 11, 27), datetime(2026, 11, 27))
    assert "此期間沒有成交" in quiet
    assert '<aside class="toc">' in html
