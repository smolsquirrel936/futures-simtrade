"""User preferences persisted in the settings table."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class AppSettings:
    seed_price: int = 38_000          # 初始價格: first run and 重設行情
    starting_balance: int = 100_000   # 起始資金: first run and default for 帳戶重置
    ignore_session_hours: bool = False
    feed_mode: str = "auto"           # auto / manual
    product: str = "TMF"
    qty: int = 1
    auto_center: bool = True
    report_dir: str = ""              # empty = <app>/reports
    data_source: str = "simulated"    # simulated / shioaji
    report_interval: int = 5          # K-bar minutes in the report chart: 1 / 5 / 15 / 60
    mit_send: str = "market"          # 觸價下單: market (以市價送出) / limit (以指定價格送出)
    mit_ticks: int = 0                # 指定價格下單檔次間距: buy +N ticks, sell -N ticks from the last price

    @property
    def mit_limit_ticks(self) -> int | None:
        """What the engine uses: None sends a market order, N a limit at last ± N ticks."""
        return self.mit_ticks if self.mit_send == "limit" else None
