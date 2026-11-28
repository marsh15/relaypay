"""Coordinated destructive reset for RelayPay's synthetic sandbox data only."""

from __future__ import annotations

import os

from pydantic import SecretStr
from relaypay.config import Settings, get_settings
from sqlalchemy import create_engine, text

from scripts.seed import DEMO_ORGANISATIONS, seed

CONFIRMATION = "RESET_SYNTHETIC_RELAYPAY"


def assert_reset_allowed(settings: Settings, environment: dict[str, str]) -> None:
    if environment.get("SANDBOX_RESET_CONFIRM") != CONFIRMATION:
        raise RuntimeError(f"set SANDBOX_RESET_CONFIRM={CONFIRMATION} to reset synthetic data")
    if settings.APP_ENV == "production" and environment.get("ALLOW_SANDBOX_RESET") != "true":
        raise RuntimeError("production reset requires ALLOW_SANDBOX_RESET=true")


def _url(value: SecretStr | None, fallback: SecretStr) -> str:
    return (value or fallback).get_secret_value()


def reset() -> None:
    settings = get_settings()
    assert_reset_allowed(settings, dict(os.environ))
    relay_url = _url(settings.RELAYPAY_MIGRATION_DATABASE_URL, settings.RELAYPAY_DATABASE_URL)
    provider_url = _url(settings.PROVIDER_MIGRATION_DATABASE_URL, settings.PROVIDER_DATABASE_URL)
    bank_url = _url(settings.BANK_MIGRATION_DATABASE_URL, settings.BANK_DATABASE_URL)
    commerce_url = _url(settings.COMMERCE_MIGRATION_DATABASE_URL, settings.COMMERCE_DATABASE_URL)

    databases = (
        (settings.RECEIVER_DATABASE_URL.get_secret_value(), "TRUNCATE receiver.received_events"),
        # CASCADE follows dependent tables, so users and tables without foreign keys
        # must be named directly. Keep Alembic's revision table and global pricing.
        (
            relay_url,
            "TRUNCATE organisations, users, api_rate_limit_state, request_logs, "
            "usage_rollups CASCADE",
        ),
        (provider_url, "TRUNCATE provider_accounts CASCADE"),
        (bank_url, "TRUNCATE bank_accounts CASCADE"),
        (commerce_url, "TRUNCATE commerce_accounts CASCADE"),
    )
    for database_url, statement in databases:
        engine = create_engine(database_url)
        try:
            with engine.begin() as connection:
                connection.execute(text(statement))
        finally:
            engine.dispose()
    issued = seed()
    if settings.APP_ENV == "production":
        print("Synthetic RelayPay sandbox reset. Simulator accounts restored.")
    elif len(issued) != len(DEMO_ORGANISATIONS):
        raise RuntimeError("sandbox reset did not restore both seeded organisations")
    else:
        print("Synthetic RelayPay sandbox reset and two demo organisations restored.")


if __name__ == "__main__":
    reset()
