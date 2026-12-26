"""One recovery action's failure must not stop the shared recovery batch for every tenant.

The batch is global and oldest-first. Before the fix it caught only RelayPayError, so any other
exception from one action (an unmapped decline code from the payment network, or a unique-key
collision on the attempt it records) left the batch on every tick and starved every later
action. Operators also could plant a provider attempt id equal to a scheduled retry's key.
"""

from datetime import UTC, datetime, timedelta

import pytest
from relaypay.database import build_engine, build_session_factory
from relaypay.errors import RelayPayError
from relaypay.subscriptions import execution
from relaypay.subscriptions.execution import run_recovery_action_batch
from relaypay.subscriptions.models import ScheduledRecoveryAction, SubscriptionInvoice
from relaypay.subscriptions.network import (
    DeterministicCommunicationNetwork,
    DeterministicRecurringPaymentNetwork,
)
from relaypay.subscriptions.service import RECOVERY_KEY_PREFIX, record_payment_attempt
from sqlalchemy import select

from tests.integration.test_m12_subscription_recovery import _open_case
from tests.support.db import relaypay_database_url

pytestmark = pytest.mark.integration


def _factory(name: str):  # type: ignore[no-untyped-def]
    url = relaypay_database_url()
    engine = build_engine(url, application_name=name)
    return engine, build_session_factory(engine)


def test_a_failing_action_does_not_stop_other_tenants_actions(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    engine, factory = _factory("recovery-batch-isolation")
    now = datetime.now(UTC)
    try:
        with factory() as session, session.begin():
            poisoned = _open_case(session, now, "Recovery poisoned tenant")
            healthy = _open_case(session, now, "Recovery healthy tenant")
            poisoned_actions = set(
                session.scalars(
                    select(ScheduledRecoveryAction.public_id).where(
                        ScheduledRecoveryAction.recovery_case_id == poisoned.id
                    )
                )
            )
            healthy_id = healthy.id

        calls: dict[str, int] = {}

        def poison(real):  # type: ignore[no-untyped-def]
            def run(*args: object, **kwargs: object) -> object:
                action = str(kwargs["action_public_id"])
                calls[action] = calls.get(action, 0) + 1
                if action in poisoned_actions:
                    raise ValueError("unsupported recurring payment failure code")
                return real(*args, **kwargs)

            return run

        monkeypatch.setattr(
            execution, "execute_message_action", poison(execution.execute_message_action)
        )
        monkeypatch.setattr(
            execution, "execute_payment_action", poison(execution.execute_payment_action)
        )
        when = now + timedelta(days=7)  # past the early action windows, inside the 14 days
        for _ in range(200):  # the batch is global; drain earlier runs' due actions too
            done = run_recovery_action_batch(
                factory,
                communication_network=DeterministicCommunicationNetwork(),
                payment_network=DeterministicRecurringPaymentNetwork(),
                now=when,
                limit=10,
            )
            if all(calls.get(action, 0) for action in poisoned_actions) and done < 10:
                break

        with factory() as session, session.begin():
            statuses = list(
                session.scalars(
                    select(ScheduledRecoveryAction.status).where(
                        ScheduledRecoveryAction.recovery_case_id == healthy_id,
                        ScheduledRecoveryAction.scheduled_for <= when,
                    )
                )
            )
        # The healthy tenant's due actions all ran: a successful retry recovers the case and
        # cancels what is left, so nothing is still waiting behind the failing tenant.
        assert "EXECUTED" in statuses
        assert not {"SCHEDULED", "AMBIGUOUS", "EXECUTING"}.intersection(statuses)
        assert all(calls.get(action, 0) >= 1 for action in poisoned_actions)
        for action in poisoned_actions:  # the log names what to look at
            assert f"subscription_recovery_action_failed action={action}" in caplog.text
    finally:
        engine.dispose()


def test_a_reported_attempt_cannot_take_a_recovery_retry_key() -> None:
    engine, factory = _factory("recovery-attempt-key-namespace")
    now = datetime.now(UTC)
    try:
        with factory() as session, session.begin():
            case = _open_case(session, now, "Recovery key namespace")
            invoice = session.get(SubscriptionInvoice, case.invoice_id)
            assert invoice is not None
            key = session.scalar(
                select(ScheduledRecoveryAction.stable_key)
                .where(ScheduledRecoveryAction.recovery_case_id == case.id)
                .limit(1)
            )
            assert key is not None and key.startswith(RECOVERY_KEY_PREFIX)
            with pytest.raises(RelayPayError) as refused:
                record_payment_attempt(
                    session,
                    invoice=invoice,
                    provider_attempt_id=key,
                    provider_code="INSUFFICIENT_FUNDS",
                    outcome="VERIFIED_FAILED",
                    occurred_at=now,
                    evidence={"source": "operator"},
                )
            assert refused.value.code == "INVALID_PROVIDER_ATTEMPT_ID"
            assert refused.value.http_status == 422
    finally:
        engine.dispose()
