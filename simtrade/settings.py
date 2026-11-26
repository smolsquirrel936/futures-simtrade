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
