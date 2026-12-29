"""Closing a recovery case must neither lose a sent charge nor let a new send through.

Before the fix, opt-out and expiry cancelled actions that were already sent, so a charge whose
response was lost was never looked up and the invoice stayed unpaid. A send also did not lock the
case, so it could go out after an opt-out had started.
"""

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from relaypay import send_window
from relaypay.errors import RelayPayError
from relaypay.identity.models import AuditRecord
from relaypay.ids import new_public_id
from relaypay.subscriptions import execution
from relaypay.subscriptions.execution import (
    CLOSED_CASE_NOT_FOUND_GRACE,
    execute_message_action,
    execute_payment_action,
    run_recovery_action_batch,
)
from relaypay.subscriptions.models import (
    CommunicationRecord,
    RecoveryCase,
    RecurringPaymentAttempt,
    ScheduledRecoveryAction,
    Subscription,
    SubscriptionInvoice,
)
from relaypay.subscriptions.network import (
    DeterministicCommunicationNetwork,
    DeterministicRecurringPaymentNetwork,
    RecoveryNetworkObservation,
)
from relaypay.subscriptions.service import record_opt_out
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from tests.integration.test_m12_subscription_recovery import _open_case
from tests.support.db import relaypay_factory, require_postgres
from tests.support.world import contradiction_count

pytestmark = pytest.mark.integration


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("recovery-closed-case-tests", pool_size=6) as session_factory:
        yield session_factory


class LosesOneResponse(DeterministicRecurringPaymentNetwork):
    """Loses the reply to its first charge; the batch may then run other tests' charges on it."""

    def __init__(self) -> None:
        super().__init__(outcome="SUCCEEDED")
        self.charged: list[str] = []

    def retry(self, *, stable_key: str, invoice_id: str, amount: int) -> RecoveryNetworkObservation:
        self.charged.append(stable_key)
        observation = super().retry(stable_key=stable_key, invoice_id=invoice_id, amount=amount)
        if len(self.charged) == 1:
            raise TimeoutError("response lost after the charge took effect")
        return observation


class Recovery:
    """One open recovery case and its first payment and message actions."""

    def __init__(self, factory: sessionmaker[Session], name: str) -> None:
        self.factory = factory
        self.now = datetime.now(UTC)
        with factory() as session, session.begin():
            case = _open_case(session, self.now, name)
            self.case_id = case.id
            self.expires_at = case.expires_at
            actions = session.scalars(
                select(ScheduledRecoveryAction)
                .where(ScheduledRecoveryAction.recovery_case_id == case.id)
                .order_by(ScheduledRecoveryAction.sequence)
            ).all()
            payment = next(item for item in actions if item.action_type == "PAYMENT_RETRY")
            message = next(item for item in actions if item.action_type == "MESSAGE")
            self.payment, self.payment_due = payment.public_id, payment.scheduled_for
            self.message, self.message_due = message.public_id, message.scheduled_for

    def opt_out(self, at: datetime) -> None:
        with self.factory() as session, session.begin():
            self.opt_out_in(session, at)

    def opt_out_in(self, session: Session, at: datetime) -> None:
        case = session.get(RecoveryCase, self.case_id, with_for_update=True)
        assert case is not None
        record_opt_out(
            session,
            case=case,
            source_event_id=new_public_id("bev"),
            channel="ALL",
            received_at=at,
        )

    def batch(self, payments: DeterministicRecurringPaymentNetwork, at: datetime) -> None:
        # The batch is shared and oldest-first, so other tests' due actions may go first.
        for _ in range(200):
            if run_recovery_action_batch(
                self.factory,
                communication_network=DeterministicCommunicationNetwork(),
                payment_network=payments,
                now=at,
            ) == 0 or self.action(self.payment).status not in {"EXECUTING", "AMBIGUOUS"}:
                return

    def action(self, public_id: str) -> ScheduledRecoveryAction:
        with self.factory() as session, session.begin():
            item = session.scalar(
                select(ScheduledRecoveryAction).where(
                    ScheduledRecoveryAction.public_id == public_id
                )
            )
            assert item is not None
            return item

    def outcome(self) -> tuple[str, str | None, str, str]:
        """Case status and reason, invoice status, subscription status."""
        with self.factory() as session, session.begin():
            case = session.get(RecoveryCase, self.case_id)
            assert case is not None
            invoice = session.get(SubscriptionInvoice, case.invoice_id)
            subscription = session.get(Subscription, case.subscription_id)
            assert invoice is not None and subscription is not None
            return case.status, case.termination_reason, invoice.status, subscription.status


@pytest.mark.parametrize("closed_by", ["CUSTOMER_OPT_OUT", "POLICY_EXPIRED"])
def test_a_charge_with_a_lost_response_is_still_found_after_the_case_closes(
    factory: sessionmaker[Session], closed_by: str
) -> None:
    recovery = Recovery(factory, f"Closed case {closed_by}")
    payments = LosesOneResponse()
    sent = execute_payment_action(
        factory, action_public_id=recovery.payment, network=payments, now=recovery.payment_due
    )
    assert sent.status == "AMBIGUOUS"

    if closed_by == "CUSTOMER_OPT_OUT":
        recovery.opt_out(recovery.payment_due)
        looked_up_at = recovery.payment_due + timedelta(minutes=1)
    else:
        looked_up_at = recovery.expires_at + timedelta(minutes=1)
    recovery.batch(payments, looked_up_at)

    assert recovery.action(recovery.payment).status == "EXECUTED"
    assert payments.charged.count(sent.stable_key) == 1  # found by lookup, never charged again
    assert recovery.outcome() == ("TERMINATED", closed_by, "PAID", "RECOVERED")
    with factory() as session, session.begin():
        case = session.get(RecoveryCase, recovery.case_id)
        assert case is not None
        attempts = session.scalars(
            select(RecurringPaymentAttempt.outcome)
            .where(RecurringPaymentAttempt.invoice_id == case.invoice_id)
            .order_by(RecurringPaymentAttempt.attempt_number)
        ).all()
        waiting = session.scalars(
            select(ScheduledRecoveryAction.id).where(
                ScheduledRecoveryAction.recovery_case_id == case.id,
                ScheduledRecoveryAction.status == "SCHEDULED",
            )
        ).all()
    assert attempts == ["VERIFIED_FAILED", "VERIFIED_SUCCEEDED"]
    assert waiting == []


def test_an_opt_out_during_the_send_keeps_the_true_result(factory: sessionmaker[Session]) -> None:
    recovery = Recovery(factory, "Opt-out during send")

    class OptOutWhileSending(DeterministicCommunicationNetwork):
        def send(self, *, stable_key: str, channel: str, body: str) -> RecoveryNetworkObservation:
            recovery.opt_out(recovery.message_due)
            assert recovery.action(recovery.message).status == "EXECUTING"  # not CANCELLED
            return super().send(stable_key=stable_key, channel=channel, body=body)

    result = execute_message_action(
        factory,
        action_public_id=recovery.message,
        network=OptOutWhileSending(),
        now=recovery.message_due,
    )
    assert result.status == "EXECUTED"
    assert recovery.outcome()[:2] == ("TERMINATED", "CUSTOMER_OPT_OUT")


def test_an_uncommitted_opt_out_holds_back_the_send(factory: sessionmaker[Session]) -> None:
    """The send waits for the opt-out's case lock, then sees the closed case."""
    recovery = Recovery(factory, "Opt-out before send")
    network = DeterministicCommunicationNetwork()
    finished = threading.Event()

    def send() -> str:
        try:
            execute_message_action(
                factory,
                action_public_id=recovery.message,
                network=network,
                now=recovery.message_due,
            )
            return "SENT"
        except RelayPayError as error:
            return error.code
        finally:
            finished.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with factory() as session, session.begin():
            # The opt-out holds the case lock, as the API route does, but has not closed it yet.
            session.get(RecoveryCase, recovery.case_id, with_for_update=True)
            result = pool.submit(send)
            assert not finished.wait(0.5)
            recovery.opt_out_in(session, recovery.message_due)
        assert result.result(timeout=10) == "RECOVERY_CASE_TERMINAL"
    assert network.effect_count == 0


def test_a_send_that_never_landed_is_cancelled_only_after_the_grace_period(
    factory: sessionmaker[Session],
) -> None:
    recovery = Recovery(factory, "Send never landed")

    class DroppedMessages(DeterministicCommunicationNetwork):
        def send(self, *, stable_key: str, channel: str, body: str) -> RecoveryNetworkObservation:
            raise ConnectionError("request lost before it reached the network")

    network = DroppedMessages()

    def execute(at: datetime) -> str:
        return execute_message_action(
            factory, action_public_id=recovery.message, network=network, now=at
        ).status

    closed_at = recovery.message_due
    assert execute(closed_at) == "AMBIGUOUS"
    # While the case is open, "not found" never settles it, however old the send is.
    assert execute(closed_at + CLOSED_CASE_NOT_FOUND_GRACE) == "AMBIGUOUS"
    recovery.opt_out(closed_at)
    assert execute(closed_at + CLOSED_CASE_NOT_FOUND_GRACE - timedelta(seconds=1)) == "AMBIGUOUS"
    assert execute(closed_at + CLOSED_CASE_NOT_FOUND_GRACE) == "CANCELLED"
    with factory() as session, session.begin():
        record = session.scalar(
            select(CommunicationRecord).where(
                CommunicationRecord.recovery_case_id == recovery.case_id
            )
        )
        assert record is not None and record.status == "FAILED"


def test_no_second_charge_is_sent_while_the_first_is_unresolved(
    factory: sessionmaker[Session],
) -> None:
    """Each retry has its own key, so the network cannot deduplicate the second charge."""
    recovery = Recovery(factory, "One unresolved charge")
    payments = LosesOneResponse()
    first = execute_payment_action(
        factory, action_public_id=recovery.payment, network=payments, now=recovery.payment_due
    )
    assert first.status == "AMBIGUOUS"
    with factory() as session, session.begin():
        second = session.scalars(
            select(ScheduledRecoveryAction)
            .where(
                ScheduledRecoveryAction.recovery_case_id == recovery.case_id,
                ScheduledRecoveryAction.action_type == "PAYMENT_RETRY",
                ScheduledRecoveryAction.status == "SCHEDULED",
            )
            .order_by(ScheduledRecoveryAction.scheduled_for)
        ).first()
        assert second is not None

    with pytest.raises(RelayPayError) as refused:
        execute_payment_action(
            factory,
            action_public_id=second.public_id,
            network=payments,
            now=second.scheduled_for,
        )
    assert refused.value.code == "RECOVERY_PAYMENT_UNRESOLVED"

    # Both are due. The batch settles the first by lookup, which recovers the case.
    recovery.batch(payments, second.scheduled_for)
    assert recovery.action(recovery.payment).status == "EXECUTED"
    assert recovery.action(second.public_id).status == "CANCELLED"
    assert second.stable_key not in payments.charged
    assert recovery.outcome() == ("RECOVERED", "PAYMENT_SUCCEEDED", "PAID", "RECOVERED")


def test_a_decline_with_an_unknown_code_is_recorded_and_stops_the_case(
    factory: sessionmaker[Session],
) -> None:
    """The unmapped code used to roll back every lookup, so the action was retried forever."""
    recovery = Recovery(factory, "Unknown decline code")
    payments = DeterministicRecurringPaymentNetwork(outcome="FAILED", failure_code="CARD_BLOCKED")

    result = execute_payment_action(
        factory, action_public_id=recovery.payment, network=payments, now=recovery.payment_due
    )

    assert result.status == "EXECUTED"
    assert recovery.outcome()[:3] == ("TERMINATED", "UNCLASSIFIED_FAILURE", "FAILED")
    with factory() as session, session.begin():
        attempt = session.scalar(
            select(RecurringPaymentAttempt).where(
                RecurringPaymentAttempt.provider_attempt_id == result.stable_key
            )
        )
        assert attempt is not None
        assert (attempt.outcome, attempt.provider_code, attempt.failure_classification) == (
            "VERIFIED_FAILED",
            "CARD_BLOCKED",
            None,
        )


def test_a_failing_lookup_moves_to_the_back_of_the_queue(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    recovery = Recovery(factory, "Failing lookup")
    payments = LosesOneResponse()
    execute_payment_action(
        factory, action_public_id=recovery.payment, network=payments, now=recovery.payment_due
    )
    before = recovery.action(recovery.payment).updated_at
    real = execution.execute_payment_action
    seen: list[str] = []

    def failing(*args: Any, **kwargs: Any) -> ScheduledRecoveryAction:
        seen.append(kwargs["action_public_id"])
        if kwargs["action_public_id"] == recovery.payment:
            raise ValueError("unexpected network answer")
        return real(*args, **kwargs)

    monkeypatch.setattr(execution, "execute_payment_action", failing)
    for _ in range(200):
        if recovery.payment in seen:
            break
        run_recovery_action_batch(
            factory,
            communication_network=DeterministicCommunicationNetwork(),
            payment_network=payments,
            now=recovery.payment_due,
        )

    after = recovery.action(recovery.payment)
    assert after.status == "AMBIGUOUS"
    assert after.updated_at > before

    # Once the lookup works again the charge is found. This also leaves nothing in flight: only
    # this network knows the charge, so any later test that drains the shared batch would look it
    # up forever.
    monkeypatch.undo()
    recovery.batch(payments, recovery.payment_due)
    assert recovery.action(recovery.payment).status == "EXECUTED"


class CountsLookups(DeterministicRecurringPaymentNetwork):
    """Never heard of any charge, like a network restarted without its memory."""

    def __init__(self) -> None:
        super().__init__()
        self.looked_up: list[str] = []

    def lookup(self, *, stable_key: str) -> RecoveryNetworkObservation:
        self.looked_up.append(stable_key)
        return super().lookup(stable_key=stable_key)


def _lookups(
    recovery: Recovery, *, waited: timedelta, tried_ago: timedelta, at: datetime
) -> tuple[int, str]:
    """Lookups of a charge that had waited so long at its last try, and its status after them."""
    last_try = at - tried_ago
    with recovery.factory() as session, session.begin():
        session.execute(
            update(ScheduledRecoveryAction)
            .where(ScheduledRecoveryAction.public_id == recovery.payment)
            .values(status="AMBIGUOUS", scheduled_for=last_try - waited, updated_at=last_try)
        )
    network = CountsLookups()
    run_recovery_action_batch(
        recovery.factory,
        communication_network=DeterministicCommunicationNetwork(),
        payment_network=network,
        now=at,
        limit=200,  # the batch is shared, so other tests' actions may go first
        time_budget_seconds=30,
    )
    action = recovery.action(recovery.payment)
    return network.looked_up.count(action.stable_key), action.status


@pytest.mark.parametrize(
    ("waited", "tried_ago", "lookups"),
    [
        (0, 0.9, 0),
        (0, 1, 1),
        (20, 9.9, 0),
        (20, 10, 1),
        (86_400, 59.9, 0),
        (86_400, 60, 1),
    ],
)
def test_an_unknown_charge_is_looked_up_less_often_the_longer_it_waits(
    factory: sessionmaker[Session], waited: float, tried_ago: float, lookups: int
) -> None:
    recovery = Recovery(factory, "Lookup gap")
    result = _lookups(
        recovery,
        waited=timedelta(seconds=waited),
        tried_ago=timedelta(seconds=tried_ago),
        at=recovery.now,
    )
    # Settle the charge before judging: the batch is shared, so an action left in flight here
    # would be looked up by every later test.
    network = DeterministicRecurringPaymentNetwork()
    stable_key = recovery.action(recovery.payment).stable_key
    network.retry(stable_key=stable_key, invoice_id="", amount=0)
    settled = execute_payment_action(
        factory, action_public_id=recovery.payment, network=network, now=recovery.now
    )
    assert (result, settled.status) == ((lookups, "AMBIGUOUS"), "EXECUTED")


def test_the_lookup_gap_does_not_hold_back_the_end_of_the_grace_period(
    factory: sessionmaker[Session],
) -> None:
    recovery = Recovery(factory, "Lookup gap at the end of the grace period")
    day, second = timedelta(days=1), timedelta(seconds=1)
    grace_end = recovery.now + CLOSED_CASE_NOT_FOUND_GRACE
    before = _lookups(recovery, waited=day, tried_ago=2 * second, at=grace_end - second)
    recovery.opt_out(recovery.now)
    # Tried since then without an answer: the gap applies again.
    after = _lookups(recovery, waited=day, tried_ago=second, at=grace_end + second)
    # Last, because it also leaves nothing in flight for later tests.
    at_the_end = _lookups(recovery, waited=day, tried_ago=second, at=grace_end)
    assert (before, after) == ((0, "AMBIGUOUS"), (0, "AMBIGUOUS"))
    assert at_the_end == (1, "CANCELLED")


def _while_suspended(monkeypatch: pytest.MonkeyPatch, meanwhile: Callable[[], None]) -> None:
    """Suspend the next sender after it recorded its send; ``meanwhile`` happens before it wakes."""
    call = execution._safe_network_call
    asleep = [True]

    def sleep_then_call(request: object) -> RecoveryNetworkObservation:
        if asleep:
            asleep.clear()
            meanwhile()
            monkeypatch.setattr(send_window, "SEND_WINDOW", timedelta(0))
        return call(request)

    monkeypatch.setattr(execution, "_safe_network_call", sleep_then_call)


def test_a_charge_resumed_after_an_opt_out_never_reaches_the_customer(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    recovery = Recovery(factory, "Charge resumed after an opt-out")
    network = DeterministicRecurringPaymentNetwork(outcome="SUCCEEDED")

    def execute(at: datetime) -> ScheduledRecoveryAction:
        return execute_payment_action(
            factory, action_public_id=recovery.payment, network=network, now=at
        )

    def the_action_is_settled_as_never_sent() -> None:
        recovery.opt_out(recovery.payment_due)
        assert execute(recovery.payment_due + CLOSED_CASE_NOT_FOUND_GRACE).status == "CANCELLED"

    _while_suspended(monkeypatch, the_action_is_settled_as_never_sent)

    assert execute(recovery.payment_due).status == "CANCELLED"
    assert network.effect_count == 0
    assert recovery.outcome()[2] == "FAILED"


def test_a_message_resumed_after_an_opt_out_is_never_sent(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    recovery = Recovery(factory, "Message resumed after an opt-out")
    network = DeterministicCommunicationNetwork()
    _while_suspended(monkeypatch, lambda: recovery.opt_out(recovery.message_due))

    execute_message_action(
        factory, action_public_id=recovery.message, network=network, now=recovery.message_due
    )

    assert network.effect_count == 0


def test_a_charge_that_succeeded_after_it_was_settled_as_never_sent_is_reported(
    factory: sessionmaker[Session],
) -> None:
    """The network hides a charge past the grace period and answers for it afterwards."""
    recovery = Recovery(factory, "Charge hidden by the network")
    counted = contradiction_count("recovery")

    class Forgetful(DeterministicRecurringPaymentNetwork):
        def retry(self, **request: Any) -> RecoveryNetworkObservation:
            answer = super().retry(**request)
            recovery.opt_out(recovery.payment_due)
            settled = execute_payment_action(
                factory,
                action_public_id=recovery.payment,
                network=DeterministicRecurringPaymentNetwork(outcome="SUCCEEDED"),
                now=recovery.payment_due + CLOSED_CASE_NOT_FOUND_GRACE,
            )
            assert settled.status == "CANCELLED"
            return answer

    execute_payment_action(
        factory,
        action_public_id=recovery.payment,
        network=Forgetful(outcome="SUCCEEDED"),
        now=recovery.payment_due,
    )

    assert _audited(factory, recovery.payment) == ["RECOVERY_ANSWER_CONTRADICTS_RESULT"]
    assert contradiction_count("recovery") == counted + 1


def test_a_message_that_was_sent_after_it_was_settled_as_never_sent_is_reported(
    factory: sessionmaker[Session],
) -> None:
    recovery = Recovery(factory, "Message hidden by the network")

    class Forgetful(DeterministicCommunicationNetwork):
        def send(self, **request: Any) -> RecoveryNetworkObservation:
            answer = super().send(**request)
            recovery.opt_out(recovery.message_due)
            settled = execute_message_action(
                factory,
                action_public_id=recovery.message,
                network=DeterministicCommunicationNetwork(),
                now=recovery.message_due + CLOSED_CASE_NOT_FOUND_GRACE,
            )
            assert settled.status == "CANCELLED"
            return answer

    execute_message_action(
        factory, action_public_id=recovery.message, network=Forgetful(), now=recovery.message_due
    )

    assert _audited(factory, recovery.message) == ["RECOVERY_ANSWER_CONTRADICTS_RESULT"]


def _audited(factory: sessionmaker[Session], target_id: str) -> list[str]:
    with factory() as session, session.begin():
        return list(
            session.scalars(select(AuditRecord.action).where(AuditRecord.target_id == target_id))
        )
