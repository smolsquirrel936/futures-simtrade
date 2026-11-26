"""Live TAIFEX quotes from Sinopac's Shioaji API (read-only).

Lessons carried over from the forecast_eval live runner:
  * Login with `simulation=True`: quotes are real, and there is no code path to
    a production account. This app never sends orders to Shioaji anyway, so
    `subscribe_trade=False` as well.
  * Near month via the `R1` alias (`TXFR1`). Ticks come back stamped with the
    resolved month (`TXFL6`), so products are matched on the 3-letter root.
  * `api.Contracts.Futures.<root>` is the proven route; `api.contracts.futures`
    is tried as a fallback. Container lookups can raise KeyError, not only
    AttributeError.
  * Callbacks run on Shioaji's thread: they only enqueue. Everything else runs
    on the Qt thread when the queue is drained.
  * `simtrade` prints (pre-open trial matching) are not trades and are skipped.
  * Subscribe (push) rather than poll snapshots, which count against the quota.
"""
from __future__ import annotations

import queue
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from PyQt6.QtCore import QTimer

from ..core.models import Quote
from .source import MarketDataSource

PRODUCT_ROOTS = {"TX": "TXF", "MTX": "MXF", "TMF": "TMF"}
_ROOT_PRODUCT = {root: product for product, root in PRODUCT_ROOTS.items()}
DRAIN_MS = 100


def product_of(code: Any) -> str | None:
    """'TXFL6' / 'TXFR1' -> 'TX'; None for anything that is not ours."""
    return _ROOT_PRODUCT.get(str(code or "")[:3])


def _px(value: Any) -> int:
    return int(round(float(value)))


def _levels(prices: Any, volumes: Any) -> tuple[tuple[int, int], ...]:
    """Pair up a depth side, dropping empty levels (price or volume 0)."""
    out = []
    for p, v in zip(prices or (), volumes or ()):
        if p and v and float(p) > 0 and int(v) > 0:
            out.append((_px(p), int(v)))
    return tuple(out)


# ---- message -> Quote ---------------------------------------------------------

@dataclass
class _Book:
    last: int | None = None
    reference: int | None = None
    volume: int = 0
    bids: tuple[tuple[int, int], ...] = ()
    asks: tuple[tuple[int, int], ...] = ()


@dataclass
class QuoteBook:
    """Keeps the latest state per product and builds Quote objects. No I/O, no Qt."""
    books: dict[str, _Book] = field(default_factory=lambda: {p: _Book() for p in PRODUCT_ROOTS})

    def seed(self, product: str, reference: int | None = None, last: int | None = None,
             volume: int | None = None, bids=None, asks=None) -> None:
        b = self.books[product]
        if reference:
            b.reference = reference
        if last:
            b.last = last
        if volume is not None:
            b.volume = volume
        if bids:
            b.bids = bids
        if asks:
            b.asks = asks
        if b.last is None and b.reference:
            b.last = b.reference  # nothing traded yet today

    def on_tick(self, tick: Any) -> str | None:
        product = product_of(getattr(tick, "code", None))
        if product is None or getattr(tick, "simtrade", False):
            return None
        b = self.books[product]
        close = float(tick.close)
        b.last = _px(close)
        b.reference = _px(close - float(tick.price_chg))
        b.volume = int(tick.total_volume)
        return product

    def on_bidask(self, ba: Any) -> str | None:
        product = product_of(getattr(ba, "code", None))
        if product is None or getattr(ba, "simtrade", False):
            return None
        b = self.books[product]
        b.bids = _levels(ba.bid_price, ba.bid_volume)
        b.asks = _levels(ba.ask_price, ba.ask_volume)
        return product

    def quote(self, product: str, now: datetime) -> Quote | None:
        b = self.books[product]
        if b.last is None or b.reference is None:
            return None
        return Quote(product, b.last, b.reference, b.volume, b.bids, b.asks, now)


# ---- contract lookup ----------------------------------------------------------

def _lookup(container: Any, name: str) -> Any:
    for access in (lambda: getattr(container, name), lambda: container[name]):
        try:
            found = access()
        except (AttributeError, KeyError, TypeError):
            continue
        if found is not None:
            return found
    return None


def resolve_near_month(api: Any, root: str) -> Any:
    """The `<root>R1` near-month alias contract, or None."""
    for get_root in (lambda: api.Contracts.Futures, lambda: api.contracts.futures):
        try:
            futures = get_root()
        except Exception:  # noqa: BLE001 - try the next route
            continue
        container = _lookup(futures, root)
        contract = _lookup(container, f"{root}R1") if container is not None else None
        if contract is not None:
            return contract
    return None


# ---- the Qt source ------------------------------------------------------------

class ShioajiSource(MarketDataSource):
    name = "Shioaji 即時行情"

    def __init__(self, api_key: str, secret_key: str,
                 clock: Callable[[], datetime] = datetime.now, sj: Any = None):
        super().__init__()
        self.api_key, self.secret_key = api_key, secret_key
        self.clock = clock
        self._sj = sj                      # injectable for tests
        self.book = QuoteBook()
        self.status, self.healthy = "未連線", False
        self.contract_codes: dict[str, str] = {}   # product -> resolved month code
        self._queue: queue.Queue = queue.Queue()
        self._api: Any = None
        self._contracts: dict[str, Any] = {}
        self._stopped = False
        self._thread: threading.Thread | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(DRAIN_MS)
        self._timer.timeout.connect(self.drain)

    # ---- lifecycle (Qt thread) ----------------------------------------------

    def start(self) -> None:
        self._stopped = False
        self._set_status("Shioaji 連線中…", False)
        self._timer.start()
        self._thread = threading.Thread(target=self._connect, name="shioaji-connect", daemon=True)
        self._thread.start()

    def stop(self, wait: bool = False) -> None:
        self._stopped = True
        self._timer.stop()
        api, contracts = self._api, list(self._contracts.values())
        self._api = None
        if api is None:
            return
        t = threading.Thread(target=self._teardown, args=(api, contracts), daemon=True)
        t.start()
        if wait:
            t.join(timeout=5)

    def current(self) -> list[Quote]:
        now = self.clock()
        return [q for p in PRODUCT_ROOTS if (q := self.book.quote(p, now)) is not None]

    def drain(self) -> None:
        """Apply everything the Shioaji thread queued; emit the changed quotes."""
        changed: set[str] = set()
        while True:
            try:
                kind, payload = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                if kind == "tick":
                    product = self.book.on_tick(payload)
                elif kind == "bidask":
                    product = self.book.on_bidask(payload)
                elif kind == "seed":
                    product = payload["product"]
                    self.book.seed(**payload)
                else:  # status
                    self._set_status(*payload)
                    product = None
            except (AttributeError, TypeError, ValueError):
                product = None  # malformed message: skip it, keep the feed alive
            if product:
                changed.add(product)
        now = self.clock()
        quotes = [q for p in changed if (q := self.book.quote(p, now)) is not None]
        if quotes:
            self.quotes_updated.emit(quotes)

    # ---- worker thread ---------------------------------------------------------

    def _connect(self) -> None:
        try:
            sj = self._sj
            if sj is None:
                import shioaji as sj
            api = sj.Shioaji(simulation=True)
            api.login(api_key=self.api_key, secret_key=self.secret_key, subscribe_trade=False)

            contracts, missing = {}, []
            for product, root in PRODUCT_ROOTS.items():
                c = resolve_near_month(api, root)
                if c is None:
                    missing.append(root)
                else:
                    contracts[product] = c
            if not contracts:
                raise RuntimeError("找不到 TXF / MXF / TMF 近月合約")
            self.contract_codes = {
                p: str(getattr(c, "target_code", None) or getattr(c, "code", "")) for p, c in contracts.items()}

            for product, c in contracts.items():
                ref = getattr(c, "reference", None)
                self._queue.put(("seed", {"product": product, "reference": _px(ref) if ref else None}))
            self._seed_from_snapshots(api, contracts)

            api.on_tick_fop_v1()(self._on_tick)
            api.on_bidask_fop_v1()(self._on_bidask)
            api.on_session_down(self._on_session_down)
            for c in contracts.values():
                api.subscribe(c, quote_type=sj.QuoteType.Tick)
                api.subscribe(c, quote_type=sj.QuoteType.BidAsk)

            if self._stopped:  # stop() was called while we were connecting
                self._teardown(api, list(contracts.values()))
                return
            self._api, self._contracts = api, contracts
            text = "Shioaji 已連線"
            if missing:
                text += f"（無法取得 {', '.join(missing)}）"
            self._queue.put(("status", (text, True)))
        except Exception as exc:  # noqa: BLE001 - every failure is reported to the user
            self._queue.put(("status", (f"Shioaji 連線失敗：{exc}", False)))

    def _seed_from_snapshots(self, api: Any, contracts: dict[str, Any]) -> None:
        try:
            snaps = api.snapshots(list(contracts.values()), timeout=5000)
        except Exception:  # noqa: BLE001 - snapshots are a nice-to-have
            return
        for s in snaps or ():
            product = product_of(getattr(s, "code", None))
            if product is None:
                continue
            close = float(getattr(s, "close", 0) or 0)
            seed: dict[str, Any] = {"product": product,
                                    "volume": int(getattr(s, "total_volume", 0) or 0)}
            if close > 0:
                seed["last"] = _px(close)
                seed["reference"] = _px(close - float(getattr(s, "change_price", 0) or 0))
            bid, ask = getattr(s, "buy_price", 0), getattr(s, "sell_price", 0)
            seed["bids"] = _levels([bid], [getattr(s, "buy_volume", 0)])
            seed["asks"] = _levels([ask], [getattr(s, "sell_volume", 0)])
            self._queue.put(("seed", seed))

    def _teardown(self, api: Any, contracts: list[Any]) -> None:
        sj = self._sj
        try:
            if sj is None:
                import shioaji as sj
            for c in contracts:
                for qt in (sj.QuoteType.Tick, sj.QuoteType.BidAsk):
                    try:
                        api.unsubscribe(c, quote_type=qt)
                    except Exception:  # noqa: BLE001
                        pass
        finally:
            try:
                api.logout()
            except Exception:  # noqa: BLE001
                pass

    # ---- Shioaji callbacks (Shioaji's thread): enqueue only -------------------

    def _on_tick(self, *args: Any) -> None:
        self._queue.put(("tick", args[-1]))  # accepts both (tick) and (exchange, tick)

    def _on_bidask(self, *args: Any) -> None:
        self._queue.put(("bidask", args[-1]))

    def _on_session_down(self, *args: Any) -> None:
        self._queue.put(("status", ("Shioaji 連線中斷，請用「行情 → 重新連線」", False)))
