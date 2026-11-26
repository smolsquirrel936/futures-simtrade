"""Shioaji API keys.

Stored in the Windows Credential Manager (through `keyring`), never in the
database or a settings file. Falls back to the SHIOAJI_API_KEY /
SHIOAJI_SECRET_KEY environment variables.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

SERVICE = "SimulationTrading.Shioaji"
ENV_KEY, ENV_SECRET = "SHIOAJI_API_KEY", "SHIOAJI_SECRET_KEY"


@dataclass(frozen=True)
class Credential:
    api_key: str
    secret_key: str
    source: str  # "keyring" or "env"


def load() -> Credential | None:
    try:
        key = keyring.get_password(SERVICE, "api_key")
        secret = keyring.get_password(SERVICE, "secret_key")
    except KeyringError:
        key = secret = None
    if key and secret:
        return Credential(key, secret, "keyring")
    key, secret = os.environ.get(ENV_KEY), os.environ.get(ENV_SECRET)
    if key and secret:
        return Credential(key, secret, "env")
    return None


def save(api_key: str, secret_key: str) -> None:
    """Raises KeyringError if the credential store is unavailable."""
    keyring.set_password(SERVICE, "api_key", api_key)
    keyring.set_password(SERVICE, "secret_key", secret_key)


def clear() -> None:
    for name in ("api_key", "secret_key"):
        try:
            keyring.delete_password(SERVICE, name)
        except (PasswordDeleteError, KeyringError):
            pass
