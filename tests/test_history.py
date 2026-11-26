"""history.db: CSV cleaning and import, live-bar copying, session index."""
import csv
import os
import random
from datetime import datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

from simtrade.app import build_context
from simtrade.core.calendar import TradingCalendar
from simtrade.core.models import Bar, Quote, Session
from simtrade.market.bars import BarRecorder
from simtrade.market.shioaji_source import ShioajiSource
from simtrade.storage.history import (CSV, LIVE, CsvImportError, HistoryStore, ImportStats,
                                      clean_rows, guess_product, import_csv)

from .conftest import FakeClock
from .test_shioaji import FAKE_SJ

HEADER = ["datetime", "contract", "open", "high", "low", "close", "volume"]


def row(t, contract="202403", o=100, h=101, l=99, c=100, v=5):
    return [t, contract, f"{o}.0", f"{h}.0", f"{l}.0", f"{c}.0", f"{v}.0"]


def clean(rows, header=HEADER):
    stats = ImportStats()
    return list(clean_rows([header, *rows], stats)), stats


@pytest.fixture
def store(tmp_path):
    st = HistoryStore(tmp_path / "history.db")
    yield st
    st.close()


# ---- cleaning ------------------------------------------------------------------------------

def test_header_must_have_required_columns():
    with pytest.raises(CsvImportError, match="volume"):
        clean([], header=["datetime", "open", "high", "low", "close"])
    with pytest.raises(CsvImportError):
        clean_rows([], ImportStats()).__next__()


def test_contract_column_optional_and_header_case_insensitive():
    out, stats = clean([["2024-03-15 08:45:00", "1", "2", "0", "1", "3"]],
                       header=["DateTime", "Open", "High", "Low", "Close", "Volume"])
    assert out == [(datetime(2024, 3, 15, 8, 45), 1, 2, 0, 1, 3, None)]


def test_month_change_only_moves_forward():
    out, stats = clean([
        row("2024-03-19 12:44:00", "202403"),
        row("2024-03-19 12:45:00", "202404"),
        row("2024-03-19 12:46:00", "202403"),   # flips back: dropped
        row("2024-03-19 12:47:00", "202404"),
    ])
    assert [r[6] for r in out] == ["202403", "202404", "202404"]
    assert stats.dropped_roll == 1 and stats.imported == 3


def test_invalid_out_of_hours_and_unsorted_rows_counted():
    out, stats = clean([
        row("2024-03-15 08:45:00"),
        row("2024-03-15 08:46:00", o=100, h=99),       # high below open
        ["2024-03-15 08:47:00", "202403", "100.5", "101", "99", "100", "1"],  # fractional price
        row("not a time"),
        row("2024-03-15 08:48:30"),                    # seconds
        row("2024-03-15 08:45:00"),                    # duplicate
        row("2024-03-15 08:49:00"),
        row("2024-03-15 14:00:00"),                    # between sessions
        [],
    ])
    assert len(out) == 2
    assert (stats.rows, stats.invalid, stats.unsorted, stats.out_of_hours) == (8, 4, 1, 1)
    assert stats.first == datetime(2024, 3, 15, 8, 45) and stats.last == datetime(2024, 3, 15, 8, 49)


def test_guess_product():
    assert guess_product(r"D:\x\TXF_RPT_minute.csv") == "TX"
    assert guess_product("mxf.csv") == "MTX"
    assert guess_product("TMF_1m.csv") == "TMF"
    assert guess_product("other.csv") == "TX"


# ---- import ---------------------------------------------------------------------------------

def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(HEADER)
        w.writerows(rows)


def test_import_stores_bars_and_sessions_and_reimport_does_not_duplicate(tmp_path, store):
    path = tmp_path / "TXF.csv"
    write_csv(path, [row("2024-03-14 15:00:00"), row("2024-03-15 04:59:00"),
                     row("2024-03-15 08:45:00"), row("2024-03-15 13:44:00", c=101)])
    progress = []
    stats = import_csv(path, "TX", store, progress.append)
    assert stats.imported == 4 and progress[-1] == 1.0
    assert store.count("TX") == 4
    assert store.products() == ["TX"]
    sessions = store.sessions("TX")
    assert [(s.open, s.bars, s.kind) for s in sessions] == [
        (datetime(2024, 3, 14, 15, 0), 2, Session.NIGHT),
        (datetime(2024, 3, 15, 8, 45), 2, Session.DAY),
    ]
    assert sessions[0].last == datetime(2024, 3, 15, 4, 59)
    import_csv(path, "TX", store)
    assert store.count() == 4
    m = store.minutes("TX", datetime(2024, 3, 15, 13, 44), datetime(2024, 3, 15, 13, 44))
    assert m[0].close == 101 and m[0].source == CSV and m[0].contract == "202403"


def test_import_bad_header_raises(tmp_path, store):
    path = tmp_path / "bad.csv"
    path.write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(CsvImportError):
        import_csv(path, "TX", store)
    assert store.count() == 0


def test_import_can_be_cancelled(tmp_path, store, monkeypatch):
    from simtrade.storage import history
    monkeypatch.setattr(history, "BATCH", 2)
    path = tmp_path / "TXF.csv"
    write_csv(path, [row(f"2024-03-15 09:{m:02d}:00") for m in range(10)])
    stats = import_csv(path, "TX", store, cancelled=lambda: True)
    assert stats.cancelled and stats.imported == 2 and store.count() == 2
    assert store.sessions("TX")[0].bars == 2


# ---- live bars -------------------------------------------------------------------------------

def bar(t, close=200, product="TX"):
    return Bar(product, t, t.date(), Session.DAY, close, close, close, close, 3)


def test_live_bars_fill_gaps_but_never_replace_csv(store):
    store.write_csv_rows("TX", [(datetime(2024, 3, 15, 9, 0), 100, 101, 99, 100, 5, "202403")])
    store.rebuild_sessions("TX")
    store.add_live([(bar(datetime(2024, 3, 15, 9, 0)), False),
                    (bar(datetime(2024, 3, 15, 9, 1)), True),
                    (bar(datetime(2024, 3, 15, 14, 0)), False)])   # closed hours: skipped
    got = store.minutes("TX", datetime(2024, 3, 15, 8, 45), datetime(2024, 3, 15, 13, 44))
    assert [(m.close, m.source, m.partial) for m in got] == [(100, CSV, False), (200, LIVE, True)]
    assert store.sessions("TX")[0].bars == 2


def test_live_bar_updates_itself_and_csv_import_replaces_it(tmp_path, store):
    t = datetime(2024, 3, 15, 9, 0)
    store.add_live([(bar(t, 200), True)])
    store.add_live([(bar(t, 201), False)])
    m = store.minutes("TX", t, t)[0]
    assert (m.close, m.source, m.partial) == (201, LIVE, False)
    path = tmp_path / "TXF.csv"
    write_csv(path, [row("2024-03-15 09:00:00", c=100)])
    import_csv(path, "TX", store)
    assert store.minutes("TX", t, t)[0].source == CSV


def test_night_session_index_spans_midnight(store):
    store.add_live([(bar(datetime(2024, 3, 14, 23, 0)), False), (bar(datetime(2024, 3, 15, 1, 0)), False)])
    (s,) = store.sessions("TX")
    assert s.open == datetime(2024, 3, 14, 15, 0) and s.bars == 2


# ---- recorder partial flags ---------------------------------------------------------------------

def quote(t, last, volume):
    return Quote("TX", last, 100, volume, ((last, 1),), ((last + 1, 1),), t)


def test_recorder_flags_first_and_cut_short_bars():
    rec = BarRecorder(TradingCalendar())
    rec.on_quote(quote(datetime(2024, 3, 15, 9, 0, 30), 100, 10))
    rec.on_quote(quote(datetime(2024, 3, 15, 9, 1, 0), 101, 12))
    rec.on_quote(quote(datetime(2024, 3, 15, 9, 2, 0), 102, 15))
    assert [p for _, p in rec.take_flagged()] == [True, False, False]
    rec.reset()  # e.g. closing the app: the 09:02 bar is cut short
    assert [(b.start.minute, p) for b, p in rec.take_flagged()] == [(2, True)]
    rec.on_quote(quote(datetime(2024, 3, 15, 9, 3, 0), 103, 16))
    assert [p for _, p in rec.take_flagged()] == [True]


# ---- app wiring ---------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_only_shioaji_bars_are_copied_to_history(qapp, tmp_path):
    clock = FakeClock(datetime(2026, 11, 26, 10, 0))
    ctx = build_context(tmp_path, clock=clock, rng=random.Random(1))
    ctx.bars.on_quote(quote(datetime(2026, 11, 26, 10, 0, 5), 100, 1))
    ctx.save_bars()
    assert ctx.history.count() == 0  # simulated feed
    simulated = ctx.source
    ctx.source = ShioajiSource("k", "s", clock, sj=FAKE_SJ)
    ctx.bars.on_quote(quote(datetime(2026, 11, 26, 10, 1, 5), 101, 2))
    ctx.save_bars()
    assert ctx.history.count() == 2
    ctx.source = simulated
    ctx.shutdown()
