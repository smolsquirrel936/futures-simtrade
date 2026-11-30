import json
import re
from datetime import date, datetime

from simtrade.core.calendar import TradingCalendar
from simtrade.core.models import Bar, Quote, Session, Side
from simtrade.market.bars import BarRecorder
from simtrade.report.builder import ReportInput, _json_for_script, bucket, build_report, kline_data
from simtrade.storage.db import Storage

from .conftest import make_engine, make_quote

cal = TradingCalendar()


def q(t, last, volume, product="TMF"):
    return Quote(product, last, 38_000, volume, ((last, 1),), ((last + 1, 1),), t)


# ---- recorder ----------------------------------------------------------------------

def test_recorder_builds_minute_bars():
    rec = BarRecorder(cal)
    rec.on_quote(q(datetime(2026, 11, 26, 10, 0, 5), 38_000, 100))
    rec.on_quote(q(datetime(2026, 11, 26, 10, 0, 20), 38_004, 103))
    rec.on_quote(q(datetime(2026, 11, 26, 10, 0, 50), 37_998, 110))
    rec.on_quote(q(datetime(2026, 11, 26, 10, 1, 2), 37_999, 111))
    (first, second) = rec.take()
    assert (first.start, first.open, first.high, first.low, first.close) == \
        (datetime(2026, 11, 26, 10, 0), 38_000, 38_004, 37_998, 37_998)
    assert first.volume == 10                      # 100 -> 110
    assert first.trading_day == date(2026, 11, 26) and first.session is Session.DAY
    assert (second.start, second.open, second.volume) == (datetime(2026, 11, 26, 10, 1), 37_999, 1)
    assert rec.take() == [second]                  # forming bar is returned again until it closes


def test_recorder_night_session_and_volume_reset():
    rec = BarRecorder(cal)
    rec.on_quote(q(datetime(2026, 11, 26, 13, 44, 0), 38_000, 500))
    rec.on_quote(q(datetime(2026, 11, 26, 15, 0, 1), 38_010, 3))   # new trading day: volume restarts
    bars = rec.take()
    assert bars[1].session is Session.NIGHT and bars[1].trading_day == date(2026, 11, 27)
    assert bars[1].volume == 0


def test_recorder_reset_closes_bars():
    rec = BarRecorder(cal)
    rec.on_quote(q(datetime(2026, 11, 26, 10, 0, 5), 38_000, 100))
    rec.reset()
    rec.on_quote(q(datetime(2026, 11, 26, 10, 0, 30), 37_500, 7))  # another feed, same minute
    bars = rec.take()
    assert [b.open for b in bars] == [38_000, 37_500] and bars[1].volume == 0


# ---- storage -----------------------------------------------------------------------

def test_bars_round_trip_and_upsert(tmp_path):
    s = Storage(tmp_path / "t.db")
    b = Bar("TMF", datetime(2026, 11, 26, 10, 0), date(2026, 11, 26), Session.DAY, 1, 2, 0, 1, 5)
    s.save_bars([b])
    b.close, b.volume = 2, 9
    s.save_bars([b, Bar("TX", datetime(2026, 11, 27, 9, 0), date(2026, 11, 27), Session.DAY, 1, 1, 1, 1, 1)])
    assert s.load_bars(date(2026, 11, 26), date(2026, 11, 26)) == [b]
    assert [x.product for x in s.load_bars(date(2026, 11, 26), date(2026, 11, 27))] == ["TMF", "TX"]
    assert s.load_bars(date(2026, 11, 26), date(2026, 11, 27), "TX")[0].trading_day == date(2026, 11, 27)
    s.close()


# ---- chart data ------------------------------------------------------------------------

def bar(minute, o, h, l, c, v=1, hour=10, product="TMF"):
    return Bar(product, datetime(2026, 11, 26, hour, minute), date(2026, 11, 26), Session.DAY, o, h, l, c, v)


def test_bucket():
    assert bucket(datetime(2026, 11, 26, 10, 7, 42), 5) == datetime(2026, 11, 26, 10, 5)
    assert bucket(datetime(2026, 11, 26, 10, 59), 60) == datetime(2026, 11, 26, 10, 0)
    assert bucket(datetime(2026, 11, 26, 10, 7, 42), 1) == datetime(2026, 11, 26, 10, 7)


def test_kline_aggregates_and_marks():
    eng = make_engine()
    eng.clock.now = datetime(2026, 11, 26, 10, 2)
    eng.update_quote(make_quote(last=38_000))
    eng.place_market("TMF", Side.BUY, 1)            # opens  @38,001
    eng.clock.now = datetime(2026, 11, 26, 10, 31)   # a minute with no recorded bar
    eng.update_quote(make_quote(last=38_020, bid=38_020))
    eng.place_market("TMF", Side.SELL, 1)           # closes @38,020
    acct = eng.account
    bars = [bar(0, 100, 105, 99, 104, 2), bar(3, 104, 110, 103, 108, 3), bar(5, 108, 108, 90, 95, 4)]

    chart = kline_data("TMF", bars, acct.fills, acct.closed_trades, 5)
    slots = chart["slots"]
    assert [s[0] for s in slots] == ["11-26 10:00", "11-26 10:05", "11-26 10:30"]
    assert slots[0][1:] == ["2026-11-26", "日盤", 100, 110, 99, 108, 5]   # 10:00 + 10:03 merged
    assert slots[2][3:] == [None] * 5                                     # fill-only slot
    buy, sell = chart["marks"]
    assert (buy["i"], buy["b"], buy["open"], buy["oc"], buy["pnl"]) == (0, True, True, "新", None)
    assert (sell["i"], sell["b"], sell["open"], sell["oc"]) == (2, False, False, "平")
    assert sell["pnl"] == acct.closed_trades[0].net
    assert chart["has_bars"]

    assert kline_data("TX", bars, acct.fills, acct.closed_trades, 5) is None


def test_kline_fills_without_bars():
    eng = make_engine()
    eng.update_quote(make_quote())
    eng.place_market("TMF", Side.BUY, 1)
    chart = kline_data("TMF", [], eng.account.fills, [], 1)
    assert not chart["has_bars"] and len(chart["slots"]) == 1 and chart["slots"][0][3] is None


def test_json_is_script_safe():
    out = _json_for_script({"x": "</script><b>"})
    assert "<" not in out and json.loads(out) == {"x": "</script><b>"}


def test_report_contains_kline_section():
    eng = make_engine()
    eng.update_quote(make_quote())
    eng.place_market("TMF", Side.BUY, 1)
    acct = eng.account
    base = (list(eng.orders.values()), acct.fills, acct.closed_trades, acct.cash_flows, eng.specs)
    day = date(2026, 11, 26)

    with_bars = build_report(ReportInput(*base, [bar(0, 1, 2, 0, 1)]), day, day, datetime(2026, 11, 26))
    assert 'class="kchart"' in with_bars and "只顯示買賣點" not in with_bars
    # a switch beside the chart for every interval, the default one pressed
    assert [m.group(1) for m in re.finditer(r'data-iv="(\d+)"', with_bars)] == ["1", "5", "15", "60"]
    assert 'data-iv="5" aria-pressed="true"' in with_bars
    embedded = re.search(r'<script type="application/json">(.*?)</script>', with_bars).group(1)
    data = json.loads(embedded)
    assert data["default"] == 5 and sorted(map(int, data["charts"])) == [1, 5, 15, 60]
    assert all(c["marks"] for c in data["charts"].values())

    no_bars = build_report(ReportInput(*base), day, day, datetime(2026, 11, 26))
    assert 'class="kchart"' in no_bars and "此期間沒有記錄到 K 線資料，只顯示買賣點" in no_bars

    empty = build_report(ReportInput([], [], [], [], eng.specs), day, day, datetime(2026, 11, 26))
    assert 'class="kchart"' not in empty and "此期間沒有成交" in empty
