"""ShioajiSource against a fake `shioaji` module: no network, no real login."""
import os
from datetime import datetime
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

from simtrade import credentials
from simtrade.market.shioaji_source import QuoteBook, ShioajiSource, product_of, resolve_near_month

NOW = datetime(2026, 11, 26, 10, 0)


def contract(code, target, reference):
    return SimpleNamespace(code=code, target_code=target, reference=reference)


class FakeApi:
    instances: list = []
    fail_login = False
    roots = ("TXF", "MXF", "TMF")

    def __init__(self, simulation=False):
        self.simulation = simulation
        self.subscribed, self.unsubscribed = [], []
        self.logged_out = False
        self.login_kwargs = None
        futures = {}
        for root, code in (("TXF", "TXFL6"), ("MXF", "MXFL6"), ("TMF", "TMFL6")):
            if root in self.roots:
                futures[root] = {f"{root}R1": contract(f"{root}R1", code, 37_950.0)}
        self.Contracts = SimpleNamespace(Futures=SimpleNamespace(**futures))
        FakeApi.instances.append(self)

    def login(self, **kw):
        self.login_kwargs = kw
        if FakeApi.fail_login:
            raise RuntimeError("帳號或金鑰錯誤")

    def snapshots(self, contracts, timeout=None):
        return [SimpleNamespace(code=c.target_code, close=38_000.0, change_price=50.0, total_volume=1_000,
                                buy_price=37_999.0, buy_volume=3, sell_price=38_000.0, sell_volume=4)
                for c in contracts]

    def on_tick_fop_v1(self):
        return lambda fn: setattr(self, "tick_cb", fn)

    def on_bidask_fop_v1(self):
        return lambda fn: setattr(self, "bidask_cb", fn)

    def on_session_down(self, fn):
        self.down_cb = fn

    def subscribe(self, c, quote_type=None):
        self.subscribed.append((c.code, quote_type))

    def unsubscribe(self, c, quote_type=None):
        self.unsubscribed.append((c.code, quote_type))

    def logout(self):
        self.logged_out = True


FAKE_SJ = SimpleNamespace(Shioaji=FakeApi, QuoteType=SimpleNamespace(Tick="Tick", BidAsk="BidAsk"))


def tick(code="TMFL6", close=38_010.0, chg=60.0, total=1_234, simtrade=False):
    return SimpleNamespace(code=code, close=close, price_chg=chg, total_volume=total, simtrade=simtrade)


def bidask(code="TMFL6", bids=(38_009.0, 38_008.0, 0), bvol=(2, 5, 0), asks=(38_010.0, 38_011.0), avol=(1, 7)):
    return SimpleNamespace(code=code, bid_price=list(bids), bid_volume=list(bvol),
                           ask_price=list(asks), ask_volume=list(avol), simtrade=False)


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def reset_fake():
    FakeApi.instances.clear()
    FakeApi.fail_login = False
    FakeApi.roots = ("TXF", "MXF", "TMF")


def connected(qapp):
    src = ShioajiSource("key", "secret", lambda: NOW, sj=FAKE_SJ)
    got = []
    src.quotes_updated.connect(got.extend)
    src.start()
    src._thread.join(timeout=5)
    src.drain()
    return src, FakeApi.instances[-1], got


# ---- pure parts -------------------------------------------------------------------

def test_product_mapping():
    assert product_of("TXFL6") == "TX" and product_of("TXFR1") == "TX"
    assert product_of("MXFA7") == "MTX" and product_of("TMFL6") == "TMF"
    assert product_of("TXO") is None and product_of(None) is None


def test_quote_book_tick_and_depth():
    book = QuoteBook()
    assert book.on_tick(tick()) == "TMF"
    assert book.on_bidask(bidask()) == "TMF"
    q = book.quote("TMF", NOW)
    assert (q.last, q.reference, q.volume) == (38_010, 37_950, 1_234)
    assert q.bids == ((38_009, 2), (38_008, 5))      # empty level dropped
    assert q.asks == ((38_010, 1), (38_011, 7))
    assert book.quote("TX", NOW) is None              # nothing known yet


def test_simtrade_prints_ignored():
    book = QuoteBook()
    assert book.on_tick(tick(simtrade=True)) is None
    assert book.quote("TMF", NOW) is None


def test_resolve_falls_back_to_new_contracts_api():
    leaf = contract("TMFR1", "TMFL6", 1.0)
    api = SimpleNamespace(contracts=SimpleNamespace(futures={"TMF": {"TMFR1": leaf}}))
    assert resolve_near_month(api, "TMF") is leaf
    assert resolve_near_month(api, "TXF") is None


# ---- the source ---------------------------------------------------------------------

def test_connect_seeds_and_subscribes(qapp):
    src, api, got = connected(qapp)
    assert api.simulation is True
    assert api.login_kwargs == {"api_key": "key", "secret_key": "secret", "subscribe_trade": False}
    assert src.healthy and src.status == "Shioaji 已連線"
    assert src.contract_codes == {"TX": "TXFL6", "MTX": "MXFL6", "TMF": "TMFL6"}
    assert len(api.subscribed) == 6
    tx = next(q for q in got if q.product == "TX")
    assert (tx.last, tx.reference, tx.volume) == (38_000, 37_950, 1_000)
    assert tx.bids == ((37_999, 3),) and tx.asks == ((38_000, 4),)
    src.stop(wait=True)


def test_ticks_flow_through_queue(qapp):
    src, api, got = connected(qapp)
    got.clear()
    api.tick_cb(tick())                  # one-argument callback form
    api.bidask_cb("TAIFEX", bidask())    # legacy (exchange, data) form
    api.tick_cb(tick(simtrade=True, close=1.0))
    assert got == []                     # nothing emitted until the Qt thread drains
    src.drain()
    tmf = [q for q in got if q.product == "TMF"][-1]
    assert (tmf.last, tmf.reference, tmf.volume) == (38_010, 37_950, 1_234)
    assert tmf.best_bid == 38_009 and tmf.best_ask == 38_010
    src.stop(wait=True)


def test_session_down_reported(qapp):
    src, api, _ = connected(qapp)
    api.down_cb()
    src.drain()
    assert not src.healthy and "中斷" in src.status
    src.stop(wait=True)


def test_stop_unsubscribes_and_logs_out(qapp):
    src, api, _ = connected(qapp)
    src.stop(wait=True)
    assert api.logged_out and len(api.unsubscribed) == 6


def test_login_failure_reported(qapp):
    FakeApi.fail_login = True
    src = ShioajiSource("bad", "bad", lambda: NOW, sj=FAKE_SJ)
    src.start()
    src._thread.join(timeout=5)
    src.drain()
    assert not src.healthy and "連線失敗" in src.status and "帳號或金鑰錯誤" in src.status


def test_missing_product_still_connects(qapp):
    FakeApi.roots = ("TXF", "MXF")
    src, api, got = connected(qapp)
    assert src.healthy and "TMF" in src.status
    assert {q.product for q in got} == {"TX", "MTX"}
    src.stop(wait=True)


# ---- credentials ---------------------------------------------------------------------

def test_credentials_keyring_then_env(monkeypatch):
    assert credentials.load() is None
    monkeypatch.setenv("SHIOAJI_API_KEY", "envk")
    monkeypatch.setenv("SHIOAJI_SECRET_KEY", "envs")
    assert credentials.load() == credentials.Credential("envk", "envs", "env")
    credentials.save("k", "s")
    assert credentials.load() == credentials.Credential("k", "s", "keyring")
    credentials.clear()
    assert credentials.load().source == "env"
    credentials.clear()  # clearing twice is harmless
