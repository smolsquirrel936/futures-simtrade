"""Builds and wires the application objects. Requires a QApplication to exist."""
from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import credentials
from .core.calendar import TradingCalendar
from .core.contracts import DEFAULT_SPECS, ContractSpec
from .market.bars import BarRecorder
from .market.shioaji_source import ShioajiSource
from .market.simulated import SimulatedMarket
from .market.source import MarketDataSource, SimulatedSource
from .settings import AppSettings
from .storage.db import Storage
from .storage.history import HistoryStore
from .trading.account import Account
from .trading.engine import TradingEngine


@dataclass
class AppContext:
    base_dir: Path
    storage: Storage
    settings: AppSettings
    specs: dict[str, ContractSpec]   # shared, mutable: 設定 replaces entries in place
    calendar: TradingCalendar
    engine: TradingEngine
    market: SimulatedMarket
    source: MarketDataSource
    clock: Callable[[], datetime]
    bars: BarRecorder
    history: HistoryStore            # 1-minute bars for replay (data/history.db)
    startup_warning: str = ""
    shioaji_module: Any = None   # tests inject a fake `shioaji`

    def make_source(self) -> MarketDataSource:
        """The source the settings ask for. Falls back to simulated if Shioaji has no keys."""
        self.startup_warning = ""
        if self.settings.data_source == "shioaji":
            cred = credentials.load()
            if cred is not None:
                return ShioajiSource(cred.api_key, cred.secret_key, self.clock, self.shioaji_module)
            self.startup_warning = "尚未設定 Shioaji API 金鑰，暫用模擬行情（設定 → 行情來源）"
        return SimulatedSource(self.market, self.engine.is_open, self.clock, self.settings.feed_mode)

    def save_settings(self) -> None:
        self.storage.save_app_settings(self.settings)

    def report_dir(self) -> Path:
        return Path(self.settings.report_dir) if self.settings.report_dir else self.base_dir / "reports"

    def save_bars(self) -> None:
        """Bars from any feed go to the report's table; only Shioaji bars go to the replay history."""
        flagged = self.bars.take_flagged()
        self.storage.save_bars([b for b, _ in flagged])
        if isinstance(self.source, ShioajiSource):
            self.history.add_live(flagged)

    def shutdown(self) -> None:
        self.source.stop(wait=True)
        self.storage.save_market_state(self.market.state)
        self.bars.reset()  # the bars still forming are cut short: mark them partial
        self.save_bars()
        self.save_settings()
        self.storage.close()
        self.history.close()


def build_context(base_dir: Path, clock: Callable[[], datetime] = datetime.now,
                  rng: random.Random | None = None, shioaji_module: Any = None) -> AppContext:
    data_dir = base_dir / "data"
    storage = Storage(data_dir / "simtrade.db")
    settings = storage.load_app_settings()
    specs = storage.load_specs(DEFAULT_SPECS)
    calendar = TradingCalendar.from_json(data_dir / "holidays.json")
    now = clock()

    has_history = storage.has_history()
    account = Account(specs) if has_history else Account(specs, settings.starting_balance, now)
    engine = TradingEngine(specs, calendar, account, clock, settings.ignore_session_hours)
    engine.mit_limit_ticks = settings.mit_limit_ticks
    if has_history:
        storage.restore(engine)
    storage.attach(engine)

    market = SimulatedMarket(calendar, now, settings.seed_price, rng, storage.load_market_state())
    simulated = SimulatedSource(market, engine.is_open, clock, settings.feed_mode)
    ctx = AppContext(base_dir, storage, settings, specs, calendar, engine, market, simulated, clock,
                     BarRecorder(calendar), HistoryStore(data_dir / "history.db"),
                     shioaji_module=shioaji_module)
    ctx.source = ctx.make_source()
    return ctx
