from datetime import date, datetime
from decimal import Decimal

import pytest

from simtrade.core.calendar import SessionKey, TradingCalendar
from simtrade.core.contracts import (
    DEFAULT_SPECS, contract_code, display_name, near_contract_code, near_month,
    price_limits, settlement_date, third_wednesday,
)
from simtrade.core.models import Session

cal = TradingCalendar()


# ---- sessions -----------------------------------------------------------------

@pytest.mark.parametrize("dt, is_open", [
    (datetime(2026, 11, 26, 8, 44), False),
    (datetime(2026, 11, 26, 8, 45), True),
    (datetime(2026, 11, 26, 13, 44), True),
    (datetime(2026, 11, 26, 13, 45), False),
    (datetime(2026, 11, 26, 14, 59), False),
    (datetime(2026, 11, 26, 15, 0), True),
    (datetime(2026, 11, 27, 4, 59), True),     # Thu night session continues
    (datetime(2026, 11, 27, 5, 0), False),
    (datetime(2026, 11, 28, 4, 59), True),     # Fri night session runs into Saturday
    (datetime(2026, 11, 28, 10, 0), False),    # Saturday
    (datetime(2026, 11, 29, 20, 0), False),    # Sunday night: no session
    (datetime(2026, 11, 30, 3, 0), False),     # Mon early morning: Sunday had no night session
])
def test_is_open(dt, is_open):
    assert cal.is_open(dt) is is_open


def test_night_session_belongs_to_next_business_day():
    assert cal.classify(datetime(2026, 11, 26, 16, 0)) == SessionKey(date(2026, 11, 27), Session.NIGHT)
    # Friday night -> Monday
    assert cal.classify(datetime(2026, 11, 27, 22, 0)) == SessionKey(date(2026, 11, 30), Session.NIGHT)
    assert cal.classify(datetime(2026, 11, 28, 2, 0)) == SessionKey(date(2026, 11, 30), Session.NIGHT)
    assert cal.classify(datetime(2026, 11, 27, 9, 0)) == SessionKey(date(2026, 11, 27), Session.DAY)


def test_holiday_has_no_day_session_and_night_skips_it():
    hol = TradingCalendar([date(2026, 11, 27)])  # make Friday a holiday
    assert not hol.is_open(datetime(2026, 11, 27, 9, 0))
    assert hol.classify(datetime(2026, 11, 26, 16, 0)).trading_day == date(2026, 11, 30)


def test_holidays_from_missing_json_is_empty(tmp_path):
    assert TradingCalendar.from_json(tmp_path / "none.json").holidays == frozenset()


def test_holidays_from_json(tmp_path):
    f = tmp_path / "holidays.json"
    f.write_text('["2026-12-25"]', encoding="utf-8")
    assert not TradingCalendar.from_json(f).is_business_day(date(2026, 12, 25))


# ---- contracts ----------------------------------------------------------------

def test_contract_codes():
    assert contract_code(DEFAULT_SPECS["TMF"], 2026, 12) == "TMFL6"
    assert contract_code(DEFAULT_SPECS["TX"], 2027, 1) == "TXFA7"
    assert contract_code(DEFAULT_SPECS["MTX"], 2026, 11) == "MXFK6"


def test_third_wednesday_and_holiday_shift():
    assert third_wednesday(2026, 12) == date(2026, 12, 16)
    assert third_wednesday(2026, 11) == date(2026, 11, 18)
    hol = TradingCalendar([date(2026, 12, 16)])
    assert settlement_date(2026, 12, hol) == date(2026, 12, 17)


def test_near_month_rolls_at_1330_on_settlement_day():
    tmf = DEFAULT_SPECS["TMF"]
    assert near_contract_code(tmf, datetime(2026, 11, 26, 10, 0), cal) == "TMFL6"
    assert near_contract_code(tmf, datetime(2026, 12, 16, 13, 29), cal) == "TMFL6"
    assert near_contract_code(tmf, datetime(2026, 12, 16, 13, 30), cal) == "TMFA7"
    assert near_month(datetime(2026, 12, 16, 13, 30), cal) == (2027, 1)
    assert display_name(tmf, datetime(2026, 11, 26, 10, 0), cal) == "微台指12"


def test_price_limits_match_screenshot():
    assert price_limits(38_123) == (41_935, 34_311)


def test_tax_rounds_half_up():
    tmf = DEFAULT_SPECS["TMF"]
    assert tmf.tax(38_000) == 8       # 380,000 * 0.00002 = 7.6
    assert tmf.tax(34_800) == 7       # 6.96
    assert DEFAULT_SPECS["TX"].tax(38_000) == 152


def test_spec_validation():
    from dataclasses import replace
    tmf = DEFAULT_SPECS["TMF"]
    tmf.validate()
    with pytest.raises(ValueError):
        replace(tmf, maintenance_margin=tmf.original_margin + 1).validate()
    with pytest.raises(ValueError):
        replace(tmf, commission=0).validate()
    with pytest.raises(ValueError):
        replace(tmf, tax_rate=Decimal("-0.1")).validate()
