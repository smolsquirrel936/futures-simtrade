"""Contract specifications, near-month codes, settlement dates and price limits."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

from .calendar import TradingCalendar

MONTH_CODES = "ABCDEFGHIJKL"
SETTLEMENT_TIME = time(13, 30)
DEFAULT_TAX_RATE = Decimal("0.00002")


@dataclass(frozen=True)
class ContractSpec:
    product: str          # TX / MTX / TMF
    name: str             # official name, e.g. 微型臺指
    label: str            # ladder label, e.g. 微台指 (shown as 微台指12)
    code_prefix: str      # TXF / MXF / TMF
    multiplier: int       # NT$ per point
    original_margin: int
    maintenance_margin: int
    commission: int       # per contract per side
    tax_rate: Decimal = DEFAULT_TAX_RATE
    tick: int = 1

    def tax(self, price: int) -> int:
        """期交稅 per contract, rounded half-up to NT$1."""
        value = Decimal(price * self.multiplier) * self.tax_rate
        return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))

    def fee_per_contract(self, price: int) -> int:
        return self.commission + self.tax(price)

    def validate(self) -> None:
        for field in ("multiplier", "original_margin", "maintenance_margin", "commission"):
            v = getattr(self, field)
            if not isinstance(v, int) or v <= 0:
                raise ValueError(f"{field} 必須為正整數")
        if self.maintenance_margin > self.original_margin:
            raise ValueError("維持保證金不可高於原始保證金")
        if self.tax_rate < 0:
            raise ValueError("期交稅率不可為負")


DEFAULT_SPECS: dict[str, ContractSpec] = {
    "TX": ContractSpec("TX", "臺股期貨", "台指", "TXF", 200, 701_000, 538_000, 1_040),
    "MTX": ContractSpec("MTX", "小型臺指", "小台指", "MXF", 50, 175_250, 134_500, 260),
    "TMF": ContractSpec("TMF", "微型臺指", "微台指", "TMF", 10, 35_050, 26_900, 52),
}

PRODUCTS = tuple(DEFAULT_SPECS)


def third_wednesday(year: int, month: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(2 - first.weekday()) % 7 + 14)


def settlement_date(year: int, month: int, calendar: TradingCalendar) -> date:
    d = third_wednesday(year, month)
    while not calendar.is_business_day(d):
        d += timedelta(days=1)
    return d


def near_month(now: datetime, calendar: TradingCalendar) -> tuple[int, int]:
    """(year, month) of the near-month contract at `now`.

    The expiring contract stops trading at 13:30 on its settlement day; from then on
    the next month is the near month.
    """
    y, m = now.year, now.month
    if now >= datetime.combine(settlement_date(y, m, calendar), SETTLEMENT_TIME):
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return y, m


def contract_code(spec: ContractSpec, year: int, month: int) -> str:
    return f"{spec.code_prefix}{MONTH_CODES[month - 1]}{year % 10}"


def near_contract_code(spec: ContractSpec, now: datetime, calendar: TradingCalendar) -> str:
    return contract_code(spec, *near_month(now, calendar))


def display_name(spec: ContractSpec, now: datetime, calendar: TradingCalendar) -> str:
    """商品名稱 as on the ladder, e.g. 微台指12."""
    _, month = near_month(now, calendar)
    return f"{spec.label}{month:02d}"


def price_limits(reference: int) -> tuple[int, int]:
    """(漲停, 跌停) = (floor(ref*1.1), ceil(ref*0.9))."""
    return reference * 11 // 10, -((-reference * 9) // 10)
