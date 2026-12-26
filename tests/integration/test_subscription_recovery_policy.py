"""What a recovery case does when reports repeat, answers come late or the worker stops."""

import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta

import pytest
from relaypay.agent_runtime.models import WorkflowRun
from relaypay.analytics.service import portfolio_analytics
from relaypay.errors import RelayPayError
from relaypay.identity.models import AuditRecord, Environment, Organisation
from relaypay.subscriptions import execution
from relaypay.subscriptions.execution import (
    execute_message_action,
    execute_payment_action,
    run_recovery_action_batch,
)
from relaypay.subscriptions.intake import RecoveryIntakeResult, consume_recurring_payment_failed
from relaypay.subscriptions.models import (
    RecoveryCase,
    RecurringPaymentAttempt,
    ScheduledRecoveryAction,
    Subscription,
    SubscriptionInvoice,
)
from relaypay.subscriptions.network import (
    DeterministicCommunicationNetwork,
    DeterministicRecurringPaymentNetwork,
)
from relaypay.subscriptions.service import create_invoice, record_recovered_payment
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from tests.integration.test_m12_subscription_recovery import _envelope
from tests.integration.test_subscription_recovery_closed_case import Recovery
from tests.support.db import relaypay_factory, require_postgres
from tests.support.operator_http import admin_client, console_user
from tests.support.overlap import overlapping
from tests.support.world import build_world

pytestmark = pytest.mark.integration

APPLICATION = "recovery-policy-tests"
PAID = DeterministicRecurringPaymentNetwork(outcome="SUCCEEDED")


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory(APPLICATION, pool_size=6) as session_factory:
        yield session_factory


def _new_invoice(recovery: Recovery) -> uuid.UUID:
    """Another open invoice of the same subscription."""
    with recovery.factory() as session, session.begin():
        case = session.get_one(RecoveryCase, recovery.case_id)
        invoice = create_invoice(
            session,
            subscription=session.get_one(Subscription, case.subscription_id),
            external_id=f"invoice-{uuid.uuid4().hex}",
            due_at=recovery.now,
        )
        session.flush([invoice])
        return invoice.id


def _report(
    recovery: Recovery,
    *,
    attempt_id: str,
    code: str,
    outcome: str,
    invoice_id: uuid.UUID | None = None,
    at: datetime | None = None,
) -> RecoveryIntakeResult:
    """Report one attempt, by default for the invoice already in recovery."""
    with recovery.factory() as session, session.begin():
        return _report_in(
            session,
            recovery,
            attempt_id=attempt_id,
            code=code,
            outcome=outcome,
            invoice_id=invoice_id,
            at=at,
        )


def _report_in(
    session: Session,
    recovery: Recovery,
    *,
    attempt_id: str,
    code: str,
    outcome: str,
    invoice_id: uuid.UUID | None = None,
    at: datetime | None = None,
) -> RecoveryIntakeResult:
    case = session.get_one(RecoveryCase, recovery.case_id)
    invoice = session.get_one(SubscriptionInvoice, invoice_id or case.invoice_id)
    return consume_recurring_payment_failed(
        session,
        _envelope(
            organisation=session.get_one(Organisation, case.organisation_id),
            environment=session.get_one(Environment, case.environment_id),
            subscription_id=session.get_one(Subscription, case.subscription_id).public_id,
            invoice_id=invoice.public_id,
            provider_attempt_id=attempt_id,
            provider_code=code,
            outcome=outcome,
            occurred_at=at or recovery.now,
        ),
    )


def _actions(
    recovery: Recovery, kind: str, case_id: uuid.UUID | None = None
) -> list[ScheduledRecoveryAction]:
    with recovery.factory() as session, session.begin():
        return list(
            session.scalars(
                select(ScheduledRecoveryAction)
                .where(
                    ScheduledRecoveryAction.recovery_case_id == (case_id or recovery.case_id),
                    ScheduledRecoveryAction.action_type == kind,
                )
                .order_by(ScheduledRecoveryAction.sequence)
            ).all()
        )


def _run_worker(
    recovery: Recovery, payments: DeterministicRecurringPaymentNetwork, at: datetime
) -> None:
    """Run the shared batch until nothing is due, as the worker does within a few ticks."""
    for _ in range(200):
        if (
            run_recovery_action_batch(
                recovery.factory,
                communication_network=DeterministicCommunicationNetwork(),
                payment_network=payments,
                now=at,
            )
            == 0
        ):
            return


def _attempts(recovery: Recovery, attempt_id: str) -> list[tuple[str, str]]:
    with recovery.factory() as session, session.begin():
        return [
            (item.outcome, item.provider_code)
            for item in session.scalars(
                select(RecurringPaymentAttempt)
                .where(RecurringPaymentAttempt.provider_attempt_id == attempt_id)
                .order_by(RecurringPaymentAttempt.attempt_number)
            )
        ]


def test_a_worker_back_after_days_spreads_the_overdue_actions_again(
    factory: sessionmaker[Session],
) -> None:
    recovery = Recovery(factory, "Worker stopped for days")
    declined = DeterministicRecurringPaymentNetwork(outcome="FAILED")
    back = recovery.now + timedelta(days=8)

    _run_worker(recovery, declined, back)

    # One of each kind went out. The policy's gaps now count from that late send: 48 then 96 hours
    # between charges, 48 then 72 between messages.
    retries, messages = _actions(recovery, "PAYMENT_RETRY"), _actions(recovery, "MESSAGE")
    assert [item.status for item in retries] == ["EXECUTED", "SCHEDULED", "CANCELLED"]
    assert retries[1].scheduled_for == back + timedelta(hours=48)
    # The third charge would fall on day 14, when the recovery window has closed.
    assert retries[2].response_code == "POLICY_EXPIRED"
    assert [item.status for item in messages] == ["EXECUTED", "SCHEDULED", "SCHEDULED"]
    assert [item.scheduled_for for item in messages[1:]] == [
        back + timedelta(hours=48),
        back + timedelta(hours=120),
    ]

    _run_worker(recovery, declined, back + timedelta(hours=48))
    assert [item.status for item in _actions(recovery, "PAYMENT_RETRY")] == [
        "EXECUTED",
        "EXECUTED",
        "CANCELLED",
    ]
    assert [item.status for item in _actions(recovery, "MESSAGE")] == [
        "EXECUTED",
        "EXECUTED",
        "SCHEDULED",
    ]


def test_a_charge_answered_late_does_not_release_the_next_two_together(
    factory: sessionmaker[Session],
) -> None:
    recovery = Recovery(factory, "Charge answered late")
    payments = DeterministicRecurringPaymentNetwork(outcome="FAILED", lose_first_response=True)
    sent = execute_payment_action(
        factory, action_public_id=recovery.payment, network=payments, now=recovery.payment_due
    )
    assert sent.status == "AMBIGUOUS"

    # The lookup answers at hour 200, when the retries of hours 72 and 168 are both overdue.
    answered = recovery.now + timedelta(hours=200)
    _run_worker(recovery, payments, answered)

    retries = _actions(recovery, "PAYMENT_RETRY")
    assert [item.status for item in retries] == ["EXECUTED", "EXECUTED", "SCHEDULED"]
    assert retries[2].scheduled_for == answered + timedelta(hours=96)


def test_running_a_later_overdue_charge_first_holds_the_earlier_one_back(
    factory: sessionmaker[Session],
) -> None:
    recovery = Recovery(factory, "Charges out of order")
    declined = DeterministicRecurringPaymentNetwork(outcome="FAILED")
    first, second, _ = _actions(recovery, "PAYMENT_RETRY")
    overdue = recovery.now + timedelta(days=8)

    execute_payment_action(
        factory, action_public_id=second.public_id, network=declined, now=overdue
    )

    with pytest.raises(RelayPayError) as refused:
        execute_payment_action(
            factory, action_public_id=first.public_id, network=declined, now=overdue
        )
    assert refused.value.code == "RECOVERY_ACTION_NOT_DUE"
    assert _actions(recovery, "PAYMENT_RETRY")[0].scheduled_for == overdue + timedelta(hours=48)


@pytest.mark.parametrize("code", ["EXPIRED_METHOD", "AUTHENTICATION_REQUIRED"])
def test_a_decline_the_policy_does_not_retry_stops_the_charges_but_not_the_messages(
    factory: sessionmaker[Session], code: str
) -> None:
    recovery = Recovery(factory, f"Retry declined with {code}")

    execute_payment_action(
        factory,
        action_public_id=recovery.payment,
        network=DeterministicRecurringPaymentNetwork(outcome="FAILED", failure_code=code),
        now=recovery.payment_due,
    )

    assert [(item.status, item.response_code) for item in _actions(recovery, "PAYMENT_RETRY")] == [
        ("EXECUTED", code),
        ("CANCELLED", "NON_RETRYABLE_FAILURE"),
        ("CANCELLED", "NON_RETRYABLE_FAILURE"),
    ]
    assert {item.status for item in _actions(recovery, "MESSAGE")} == {"SCHEDULED"}
    assert recovery.outcome()[:2] == ("SCHEDULED", None)


def test_a_subscription_recovers_only_with_its_last_open_invoice(
    factory: sessionmaker[Session],
) -> None:
    recovery = Recovery(factory, "Two failed invoices")
    second = _report(
        recovery,
        invoice_id=_new_invoice(recovery),
        attempt_id=uuid.uuid4().hex,
        code="INSUFFICIENT_FUNDS",
        outcome="VERIFIED_FAILED",
    )
    assert second.case is not None

    execute_payment_action(
        factory, action_public_id=recovery.payment, network=PAID, now=recovery.payment_due
    )
    assert recovery.outcome() == ("RECOVERED", "PAYMENT_SUCCEEDED", "PAID", "PAST_DUE")

    other = _actions(recovery, "PAYMENT_RETRY", second.case.id)[0]
    execute_payment_action(
        factory, action_public_id=other.public_id, network=PAID, now=other.scheduled_for
    )
    assert recovery.outcome()[3] == "RECOVERED"


def test_two_invoices_paid_at_the_same_moment_still_recover_the_subscription(
    factory: sessionmaker[Session],
) -> None:
    recovery = Recovery(factory, "Two invoices paid at once")
    second = _report(
        recovery,
        invoice_id=_new_invoice(recovery),
        attempt_id=uuid.uuid4().hex,
        code="INSUFFICIENT_FUNDS",
        outcome="VERIFIED_FAILED",
    )
    assert second.case is not None
    second_case_id = second.case.id

    def pay(session: Session, case_id: uuid.UUID) -> None:
        case = session.get_one(RecoveryCase, case_id, with_for_update=True)
        session.get_one(SubscriptionInvoice, case.invoice_id).status = "PAID"
        record_recovered_payment(session, case=case, now=recovery.now)

    def pay_second() -> None:
        with factory() as session, session.begin():
            pay(session, second_case_id)

    # Neither may leave the subscription to the other, or it would stay past due for ever.
    overlapping(factory, APPLICATION, lambda session: pay(session, recovery.case_id), pay_second)
    assert recovery.outcome()[3] == "RECOVERED"


def test_an_invoice_that_fails_while_another_is_being_paid_keeps_the_subscription_past_due(
    factory: sessionmaker[Session],
) -> None:
    recovery = Recovery(factory, "Second invoice fails during a payment")
    second_invoice = _new_invoice(recovery)

    def pay_the_first(session: Session) -> None:
        case = session.get_one(RecoveryCase, recovery.case_id, with_for_update=True)
        session.get_one(SubscriptionInvoice, case.invoice_id).status = "PAID"
        record_recovered_payment(session, case=case, now=recovery.now)

    reported = overlapping(
        factory,
        APPLICATION,
        pay_the_first,
        lambda: _report(
            recovery,
            invoice_id=second_invoice,
            attempt_id=uuid.uuid4().hex,
            code="INSUFFICIENT_FUNDS",
            outcome="VERIFIED_FAILED",
        ),
    )

    assert reported.case is not None and reported.case.status == "SCHEDULED"
    assert recovery.outcome()[3] == "PAST_DUE"


def test_a_second_failure_of_an_invoice_in_recovery_starts_no_second_run(
    factory: sessionmaker[Session],
) -> None:
    recovery = Recovery(factory, "Second failure report")

    repeated = _report(
        recovery,
        attempt_id=uuid.uuid4().hex,
        code="INSUFFICIENT_FUNDS",
        outcome="VERIFIED_FAILED",
    )

    assert repeated.case is not None and repeated.case.id == recovery.case_id
    with factory() as session, session.begin():
        runs = session.scalar(
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.organisation_id == repeated.case.organisation_id)
        )
        assert runs == 1


def test_an_unknown_attempt_verified_as_failed_starts_the_recovery(
    factory: sessionmaker[Session],
) -> None:
    recovery = Recovery(factory, "Unknown attempt failed")
    invoice_id, attempt_id = _new_invoice(recovery), uuid.uuid4().hex

    def report(code: str, outcome: str) -> RecoveryIntakeResult:
        return _report(
            recovery, invoice_id=invoice_id, attempt_id=attempt_id, code=code, outcome=outcome
        )

    assert report("TRANSPORT_UNKNOWN", "TRANSPORT_UNKNOWN").case is None
    verified = report("INSUFFICIENT_FUNDS", "VERIFIED_FAILED")

    assert verified.case is not None and verified.case.status == "SCHEDULED"
    # The unknown report stays as evidence beside the outcome that resolved it.
    resolved = [
        ("TRANSPORT_UNKNOWN", "TRANSPORT_UNKNOWN"),
        ("VERIFIED_FAILED", "INSUFFICIENT_FUNDS"),
    ]
    assert _attempts(recovery, attempt_id) == resolved
    assert report("INSUFFICIENT_FUNDS", "VERIFIED_FAILED").attempt.id == verified.attempt.id
    for code, outcome in (
        ("EXPIRED_METHOD", "VERIFIED_FAILED"),
        ("CAPTURED", "VERIFIED_SUCCEEDED"),
    ):
        with pytest.raises(RelayPayError) as contradicted:
            report(code, outcome)
        assert contradicted.value.code == "RECURRING_ATTEMPT_CONFLICT"
    assert _attempts(recovery, attempt_id) == resolved


def test_an_unknown_attempt_verified_as_paid_ends_the_recovery(
    factory: sessionmaker[Session],
) -> None:
    recovery = Recovery(factory, "Unknown attempt paid")
    attempt_id = uuid.uuid4().hex
    _report(recovery, attempt_id=attempt_id, code="TRANSPORT_UNKNOWN", outcome="TRANSPORT_UNKNOWN")

    _report(recovery, attempt_id=attempt_id, code="CAPTURED", outcome="VERIFIED_SUCCEEDED")

    # The customer has paid, so nothing may charge or chase them again.
    assert recovery.outcome() == ("RECOVERED", "PAYMENT_SUCCEEDED", "PAID", "RECOVERED")
    for kind in ("PAYMENT_RETRY", "MESSAGE"):
        assert {item.status for item in _actions(recovery, kind)} == {"CANCELLED"}


@pytest.mark.parametrize(
    ("code", "case_status", "retries"),
    [
        ("LOST_OR_STOLEN", "TERMINATED", "CANCELLED"),
        ("EXPIRED_METHOD", "SCHEDULED", "CANCELLED"),
        ("TEMPORARY_DECLINE", "SCHEDULED", "SCHEDULED"),
    ],
)
def test_a_decline_the_merchant_reports_stops_what_it_rules_out(
    factory: sessionmaker[Session], code: str, case_status: str, retries: str
) -> None:
    """The same rule as for a decline of recovery's own charge."""
    recovery = Recovery(factory, f"Merchant reports {code}")

    _report(recovery, attempt_id=uuid.uuid4().hex, code=code, outcome="VERIFIED_FAILED")

    assert recovery.outcome()[0] == case_status
    assert {item.status for item in _actions(recovery, "PAYMENT_RETRY")} == {retries}


def test_no_charge_is_sent_while_an_earlier_attempt_may_have_succeeded(
    factory: sessionmaker[Session],
) -> None:
    recovery = Recovery(factory, "Unknown attempt beside a retry")
    attempt_id = uuid.uuid4().hex
    _report(recovery, attempt_id=attempt_id, code="TRANSPORT_UNKNOWN", outcome="TRANSPORT_UNKNOWN")
    network = DeterministicRecurringPaymentNetwork(outcome="FAILED")

    with pytest.raises(RelayPayError) as refused:
        execute_payment_action(
            factory, action_public_id=recovery.payment, network=network, now=recovery.payment_due
        )
    assert refused.value.code == "RECOVERY_PAYMENT_UNRESOLVED"
    _run_worker(recovery, network, recovery.payment_due)
    assert _actions(recovery, "PAYMENT_RETRY")[0].status == "SCHEDULED"

    _report(recovery, attempt_id=attempt_id, code="INSUFFICIENT_FUNDS", outcome="VERIFIED_FAILED")
    _run_worker(recovery, network, recovery.payment_due)
    assert _actions(recovery, "PAYMENT_RETRY")[0].status == "EXECUTED"


def test_a_charge_waits_for_a_report_that_is_being_recorded(
    factory: sessionmaker[Session],
) -> None:
    """The merchant says that its own attempt may have succeeded just as the worker would charge."""
    recovery = Recovery(factory, "Report beside a retry")
    network = DeterministicRecurringPaymentNetwork(outcome="SUCCEEDED")

    def report(session: Session) -> None:
        unknown = "TRANSPORT_UNKNOWN"
        _report_in(session, recovery, attempt_id=uuid.uuid4().hex, code=unknown, outcome=unknown)

    def charge() -> str:
        with pytest.raises(RelayPayError) as refused:
            execute_payment_action(
                factory,
                action_public_id=recovery.payment,
                network=network,
                now=recovery.payment_due,
            )
        return refused.value.code

    assert overlapping(factory, APPLICATION, report, charge) == "RECOVERY_PAYMENT_UNRESOLVED"
    assert network.effect_count == 0


def test_a_customer_who_paid_an_invoice_twice_is_reported(factory: sessionmaker[Session]) -> None:
    recovery = Recovery(factory, "Invoice paid twice")
    execute_payment_action(
        factory,
        action_public_id=recovery.payment,
        network=DeterministicRecurringPaymentNetwork(outcome="SUCCEEDED"),
        now=recovery.payment_due,
    )
    # The merchant had also tried, and only now learns that its own attempt was paid.
    attempt_id = uuid.uuid4().hex
    _report(recovery, attempt_id=attempt_id, code="TRANSPORT_UNKNOWN", outcome="TRANSPORT_UNKNOWN")
    _report(recovery, attempt_id=attempt_id, code="CAPTURED", outcome="VERIFIED_SUCCEEDED")

    with factory() as session, session.begin():
        case = session.get_one(RecoveryCase, recovery.case_id)
        invoice = session.get_one(SubscriptionInvoice, case.invoice_id)
        reported = session.execute(
            select(AuditRecord.action, AuditRecord.details["providerAttemptId"].astext).where(
                AuditRecord.target_id == invoice.public_id
            )
        ).all()
    assert [tuple(row) for row in reported] == [("INVOICE_PAID_TWICE", attempt_id)]


@pytest.mark.parametrize(
    ("code", "outcome", "refusal"),
    [
        # An unknown transport outcome is not a verified failure.
        ("TRANSPORT_UNKNOWN", "VERIFIED_FAILED", ("UNSUPPORTED_PROVIDER_CODE", 422)),
        # A success may only resolve an attempt that was reported as unknown.
        ("CAPTURED", "VERIFIED_SUCCEEDED", ("RECOVERY_NOT_REQUIRED", 409)),
    ],
)
def test_a_contradictory_attempt_report_is_refused(
    factory: sessionmaker[Session], code: str, outcome: str, refusal: tuple[str, int]
) -> None:
    recovery = Recovery(factory, "Contradictory report")
    attempt_id = uuid.uuid4().hex

    with pytest.raises(RelayPayError) as refused:
        _report(recovery, attempt_id=attempt_id, code=code, outcome=outcome)

    assert (refused.value.code, refused.value.http_status) == refusal
    assert _attempts(recovery, attempt_id) == []


def test_an_operator_resolves_an_unknown_attempt_through_the_api(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="unknown-attempt")
    with admin_client(console_user(factory, world, role="ORGANISATION_ADMIN")) as client:
        base = f"/api/admin/v1/environments/{world.environment_public_id}"
        subscription = client.post(
            f"{base}/subscriptions",
            json={
                "customerId": world.customer_public_id,
                "externalId": uuid.uuid4().hex,
                "planReference": "plan",
                "amount": 10_000,
                "consent": {"channels": ["EMAIL"], "displayName": "Synthetic"},
            },
        ).json()
        invoice = client.post(
            f"{base}/subscriptions/{subscription['id']}/invoices",
            json={"externalId": uuid.uuid4().hex, "dueAt": "2026-12-01T00:00:00+00:00"},
        ).json()
        attempt_id = uuid.uuid4().hex

        def report(code: str, outcome: str) -> tuple[int, dict[str, object]]:
            response = client.post(
                f"{base}/subscription-invoices/{invoice['id']}/failures",
                headers={"Idempotency-Key": uuid.uuid4().hex},
                json={
                    "subscriptionId": subscription["id"],
                    "providerAttemptId": attempt_id,
                    "providerCode": code,
                    "outcome": outcome,
                    "evidence": {"source": "test"},
                },
            )
            return response.status_code, response.json()

        status, unknown = report("TRANSPORT_UNKNOWN", "TRANSPORT_UNKNOWN")
        assert (status, unknown["status"], unknown["caseId"]) == (202, "LOOKUP_REQUIRED", None)
        status, paid = report("CAPTURED", "VERIFIED_SUCCEEDED")
        assert (status, paid["status"], paid["caseId"]) == (202, "PAID", None)


def test_actions_cancelled_because_the_customer_paid_are_not_counted_as_invalid(
    factory: sessionmaker[Session],
) -> None:
    def invalid_rate(recovery: Recovery) -> dict[str, object]:
        with factory() as session, session.begin():
            case = session.get_one(RecoveryCase, recovery.case_id)
            return portfolio_analytics(
                session, organisation_id=case.organisation_id, environment_id=case.environment_id
            ).invalid_action_rate

    paid = Recovery(factory, "Recovered at the first retry")
    execute_message_action(
        factory,
        action_public_id=paid.message,
        network=DeterministicCommunicationNetwork(),
        now=paid.message_due,
    )
    execute_payment_action(
        factory, action_public_id=paid.payment, network=PAID, now=paid.payment_due
    )
    assert invalid_rate(paid) == {"numerator": 0, "denominator": 6, "value": 0.0}

    opted_out = Recovery(factory, "Opted out before any action")
    opted_out.opt_out(opted_out.now)
    assert invalid_rate(opted_out) == {"numerator": 6, "denominator": 6, "value": 1.0}


def test_a_slow_recovery_network_cannot_hold_the_worker_past_its_budget(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    due = max(Recovery(factory, "Slow recovery network").now for _ in range(3))
    sent: list[str] = []
    for name in ("execute_message_action", "execute_payment_action"):
        monkeypatch.setattr(
            execution, name, lambda *_, action_public_id, **__: sent.append(action_public_id)
        )

    def actions_in_one_tick(**budget: float) -> int:
        sent.clear()
        run_recovery_action_batch(
            factory,
            communication_network=DeterministicCommunicationNetwork(),
            payment_network=PAID,
            now=due,
            **budget,
        )
        return len(sent)

    # At least one action always runs, then the rest wait for the next tick.
    assert actions_in_one_tick(time_budget_seconds=0) == 1
    assert actions_in_one_tick() >= 3
