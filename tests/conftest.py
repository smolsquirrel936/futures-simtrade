from datetime import datetime

import pytest

from simtrade.core.calendar import TradingCalendar
from simtrade.core.contracts import DEFAULT_SPECS
from simtrade.core.models import Quote
from simtrade.trading.account import Account
from simtrade.trading.engine import TradingEngine

# Thursday 2026-11-26 10:00 — day session open, near month = Dec 2026 (L6).
OPEN_TIME = datetime(2026, 11, 26, 10, 0)


class FakeClock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def make_quote(product="TMF", last=38_000, bid=None, ask=None, reference=38_000, time=OPEN_TIME):
    """Default book: bid = last, ask = last + 1, five levels of 5 lots each."""
    bid = last if bid is None else bid
    ask = last + 1 if ask is None else ask
    return Quote(product, last, reference, 0,
                 tuple((bid - i, 5) for i in range(5)),
                 tuple((ask + i, 5) for i in range(5)), time)


def make_engine(balance=100_000, now=OPEN_TIME, holidays=()):
    clock = FakeClock(now)
    cal = TradingCalendar(holidays)
    specs = dict(DEFAULT_SPECS)
    account = Account(specs, balance, now)
    return TradingEngine(specs, cal, account, clock)


@pytest.fixture
def engine():
    return make_engine()


class MemoryKeyring:
    """In-memory stand-in so tests never touch the real Windows Credential Manager."""

    def __new__(cls):
        from keyring.backend import KeyringBackend
        from keyring.errors import PasswordDeleteError

        class _Mem(KeyringBackend):
            priority = 1  # type: ignore[assignment]

            def __init__(self):
                super().__init__()
                self.store: dict = {}

            def get_password(self, service, username):
                return self.store.get((service, username))

            def set_password(self, service, username, password):
                self.store[(service, username)] = password

            def delete_password(self, service, username):
                if (service, username) not in self.store:
                    raise PasswordDeleteError(username)
                del self.store[(service, username)]

        return _Mem()


@pytest.fixture(autouse=True)
def isolated_credentials(monkeypatch):
    import keyring
    previous = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    monkeypatch.delenv("SHIOAJI_API_KEY", raising=False)
    monkeypatch.delenv("SHIOAJI_SECRET_KEY", raising=False)
    yield
    keyring.set_keyring(previous)
