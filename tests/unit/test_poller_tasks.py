"""Every scheduled task runs its own batch, with the configured values."""

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from relaypay.config import Settings
from relaypay.provider_operations.service import HTTPProviderTransport
from relaypay.send_window import SEND_WINDOW

from apps.worker import poller

SETTINGS = Settings(
    _env_file=None,
    RELAYPAY_DATABASE_URL="postgresql+psycopg://app:test@localhost/relaypay",
    PROVIDER_DATABASE_URL="postgresql+psycopg://provider:test@localhost/provider",
    RECEIVER_DATABASE_URL="postgresql+psycopg://receiver:test@localhost/relaypay",
    SESSION_SECRET="s" * 32,
    CSRF_SECRET="c" * 32,
    API_KEY_PEPPER="p" * 32,
    IDEMPOTENCY_KEY_PEPPER="i" * 32,
    WEBHOOK_SECRET_ENCRYPTION_KEY="webhook-key",
    PROVIDER_CONTROL_SECRET="provider-control-secret",
    RECEIVER_WEBHOOK_SECRET="receiver-webhook-secret",
    PROVIDER_ACCOUNT_ID="acct_configured",
    PROVIDER_SIGNING_SECRET="provider-signing-secret",
    PROVIDER_BASE_URL="http://provider.configured",
    PROVIDER_NOT_FOUND_GRACE_SECONDS=611,
    PROVIDER_PENDING_DEADLINE_SECONDS=911,
    BANK_ACCOUNT_ID="bank_configured",
    BANK_SIGNING_SECRET="bank-signing-secret",
    BANK_BASE_URL="http://bank.configured",
    RECEIVER_BASE_URL="http://receiver.configured/",
    RECOVERY_NETWORK_BASE_URL="http://recovery.configured",
    AUTO_STATEMENT_IMPORT_ENABLED=False,
)

BATCHES: dict[str, tuple[str, dict[str, object]]] = {
    "recover_provider_operations": (
        "run_recovery_batch",
        {
            "provider_account_id": "acct_configured",
            "provider_signing_secret": "provider-signing-secret",
            "transport": "http://provider.configured",
            "not_found_grace_seconds": 611,
            "pending_deadline_seconds": 911,
        },
    ),
    "materialize_webhook_deliveries": ("materialize_deliveries", {}),
    "deliver_webhooks": (
        "run_delivery_batch",
        {
            "encryption_key": "webhook-key",
            "transport": "http://receiver.configured/webhooks/relaypay",
        },
    ),
    "reconcile_statements": ("run_reconciliation_batch", {}),
    "dispatch_payouts": (
        "run_payout_batch",
        {
            "bank_account_id": "bank_configured",
            "bank_signing_secret": "bank-signing-secret",
            "transport": "http://bank.configured",
            "not_found_grace_seconds": 611,
        },
    ),
    "run_subscription_recovery": (
        "run_recovery_action_batch",
        {
            "communication_network": "http://recovery.configured",
            "payment_network": "http://recovery.configured",
        },
    ),
    "record_settlement_forecasts": ("run_forecast_batch", {}),
    "expire_authorizations": ("expire_authorizations", {}),
    "apply_psp_events": ("run_psp_event_batch", {"provider_account_id": "acct_configured"}),
    "prune_rate_limit_state": ("prune_rate_limit_state", {}),
}


def _comparable(value: object) -> object:
    """A client as the address it calls; anything else as it is."""
    state = getattr(value, "__dict__", {})
    return state.get("_base_url") or state.get("_allowed_url") or value


@pytest.mark.parametrize("task", BATCHES)
def test_a_task_runs_its_batch_with_the_configured_values(
    task: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    name, expected = BATCHES[task]
    batch, factory = MagicMock(return_value=7), MagicMock()
    monkeypatch.setattr(poller, name, batch)

    assert poller._RUNNERS[task](factory, SETTINGS) == 7

    batch.assert_called_once()
    assert batch.call_args.args == (factory,)
    passed = {key: _comparable(value) for key, value in batch.call_args.kwargs.items()}
    assert passed == expected


def test_statements_are_imported_only_when_that_is_switched_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, factory = MagicMock(return_value=1), MagicMock()
    monkeypatch.setattr(poller, "run_daily_statement_import", batch)
    run = poller._RUNNERS["import_daily_statements"]

    assert run(factory, SETTINGS) == 0
    batch.assert_not_called()
    assert run(factory, SETTINGS.model_copy(update={"AUTO_STATEMENT_IMPORT_ENABLED": True})) == 1
    batch.assert_called_once()


def test_the_delivery_sweep_goes_on_while_its_batches_come_back_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    full = poller.MATERIALIZE_BATCH_SIZE
    batch = MagicMock(side_effect=[full, full, 3])
    monkeypatch.setattr(poller, "materialize_deliveries", batch)

    assert poller._RUNNERS["materialize_webhook_deliveries"](MagicMock(), SETTINGS) == 2 * full + 3


def test_every_scheduled_task_has_a_runner() -> None:
    scheduled = {*BATCHES, "import_daily_statements", "process_inbound_webhooks"}
    assert set(poller.SCHEDULE_SECONDS) == scheduled
    assert set(poller._RUNNERS) == scheduled - {"process_inbound_webhooks"}


def test_a_grace_period_that_the_last_possible_send_could_outlast_is_refused() -> None:
    """ADR-011: "not found" is proof only when no request can still be on its way."""
    timeout = HTTPProviderTransport(base_url="http://provider")._timeout
    phases = 4  # connection from the pool, connect, write, read
    last_arrival = SEND_WINDOW + timedelta(seconds=phases * timeout)
    values = {**SETTINGS.model_dump(), "PROVIDER_NOT_FOUND_GRACE_SECONDS": last_arrival.seconds}
    with pytest.raises(ValidationError, match="PROVIDER_NOT_FOUND_GRACE_SECONDS"):
        Settings(_env_file=None, **values)
