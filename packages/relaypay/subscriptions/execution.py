import hashlib
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

import httpx
from sqlalchemy import ColumnElement, and_, exists, func, or_, select, update
from sqlalchemy import case as sql_case
from sqlalchemy.orm import Session, aliased, sessionmaker

from relaypay.errors import RelayPayError, not_found
from relaypay.idempotency import canonical_json_bytes
from relaypay.identity.service import append_system_audit
from relaypay.ids import new_public_id, new_uuid
from relaypay.observability.metrics import operations_metrics
from relaypay.send_window import send_window_passed
from relaypay.subscriptions.models import (
    CommunicationRecord,
    RecoveryCase,
    RecurringPaymentAttempt,
    ScheduledRecoveryAction,
    Subscription,
    SubscriptionInvoice,
)
from relaypay.subscriptions.network import RecoveryNetworkObservation
from relaypay.subscriptions.policy import PROVIDER_CODE_CLASSIFICATION
from relaypay.subscriptions.service import (
    TERMINAL_CASE_STATES,
    record_decline,
    record_recovered_payment,
    settle_invoice,
    terminate_case,
)

logger = logging.getLogger(__name__)

# Statuses of an action that was sent but whose outcome is not known yet.
IN_FLIGHT_ACTION_STATES = ("EXECUTING", "AMBIGUOUS")
# Nothing is sent once a case closes. A "not found" this long after closing therefore means the
# last send never took effect (the same window as ADR-011 for provider operations).
CLOSED_CASE_NOT_FOUND_GRACE = timedelta(minutes=10)
# An unknown action is looked up again after half as long as it had waited at the last try, so the
# gap grows from one lookup to the next, up to the same minute as for provider operations and payouts.
SHORTEST_LOOKUP_GAP = timedelta(seconds=1)
LONGEST_LOOKUP_GAP = timedelta(seconds=60)
# One worker tick's share for this batch, like webhook deliveries: the poller runs every task in
# one loop, so a slow recovery network must not hold up the others.
RECOVERY_TIME_BUDGET_SECONDS = 3.0


class CommunicationNetwork(Protocol):
    def send(self, *, stable_key: str, channel: str, body: str) -> RecoveryNetworkObservation: ...

    def lookup(self, *, stable_key: str) -> RecoveryNetworkObservation: ...


class RecurringPaymentNetwork(Protocol):
    def retry(
        self, *, stable_key: str, invoice_id: str, amount: int
    ) -> RecoveryNetworkObservation: ...

    def lookup(self, *, stable_key: str) -> RecoveryNetworkObservation: ...


@dataclass(frozen=True, slots=True)
class PreparedAction:
    action_id: object
    case_id: object
    stable_key: str
    mode: str
    channel: str | None
    body: str | None
    invoice_public_id: str
    amount: int
    sent_at: datetime | None = None  # when the send was recorded, if this is one

    @property
    def may_send(self) -> bool:
        """A process suspended since it recorded the send looks up instead, like a new one.

        The case may have closed meanwhile and a "not found" may have settled the action, so a
        request that left now would charge a customer who opted out.
        """
        return self.sent_at is not None and not send_window_passed(self.sent_at)


def _render_message(subscription: Subscription, invoice: SubscriptionInvoice) -> tuple[str, str]:
    display_name = subscription.consent.get("displayName", "Synthetic customer")
    if not isinstance(display_name, str) or not 1 <= len(display_name) <= 128:
        raise ValueError("synthetic display name is invalid")
    tokenized = (
        "Hello <CUSTOMER_NAME>, synthetic invoice <INVOICE_ID> needs payment-method attention. "
        "No real payment or customer data is involved."
    )
    rendered = tokenized.replace("<CUSTOMER_NAME>", display_name).replace(
        "<INVOICE_ID>", invoice.public_id
    )
    return tokenized, rendered


def _keep_policy_gaps(
    session: Session, *, case: RecoveryCase, sent: ScheduledRecoveryAction, now: datetime
) -> None:
    """Hold the case's other actions of this kind to their policy gap, counted from this send.

    After a stopped worker or a late answer several are overdue at once, and sending them together
    would charge or message the customer in a burst. An action sent on time moves nothing.
    """
    waiting = session.scalars(
        select(ScheduledRecoveryAction).where(
            ScheduledRecoveryAction.recovery_case_id == case.id,
            ScheduledRecoveryAction.action_type == sent.action_type,
            ScheduledRecoveryAction.status == "SCHEDULED",
            ScheduledRecoveryAction.id != sent.id,
        )
    ).all()
    for action in waiting:
        earliest = now + abs(action.scheduled_for - sent.scheduled_for)
        if action.scheduled_for >= earliest:
            continue
        if earliest >= case.expires_at:
            action.status = "CANCELLED"
            action.response_code = "POLICY_EXPIRED"
        else:
            action.scheduled_for = earliest


def _charge_unresolved(case: RecoveryCase | type[RecoveryCase]) -> ColumnElement[bool]:
    """Whether an earlier charge of the invoice may have succeeded without RelayPay knowing.

    That is a retry still in flight, or an attempt of the merchant's own that was reported as
    unknown. Another retry has its own key, so sending it could charge the customer twice.
    """
    retry = aliased(ScheduledRecoveryAction)
    unknown = aliased(RecurringPaymentAttempt)
    verified = aliased(RecurringPaymentAttempt)
    return or_(
        exists().where(
            retry.recovery_case_id == case.id,
            retry.action_type == "PAYMENT_RETRY",
            retry.status.in_(IN_FLIGHT_ACTION_STATES),
        ),
        exists().where(
            unknown.invoice_id == case.invoice_id,
            unknown.outcome == "TRANSPORT_UNKNOWN",
            ~exists().where(
                verified.provider_attempt_id == unknown.provider_attempt_id,
                verified.outcome != "TRANSPORT_UNKNOWN",
            ),
        ),
    )


def _report_contradiction(
    session: Session,
    *,
    case: RecoveryCase,
    action: ScheduledRecoveryAction,
    observation: RecoveryNetworkObservation,
) -> None:
    """Tell the operator that a finished action took effect after all; finished rows are frozen."""
    charged = {}
    if action.action_type == "PAYMENT_RETRY":
        charged["amount"] = session.get_one(SubscriptionInvoice, case.invoice_id).amount
    append_system_audit(
        session,
        organisation_id=action.organisation_id,
        environment_id=action.environment_id,
        action="RECOVERY_ANSWER_CONTRADICTS_RESULT",
        target_type="RECOVERY_ACTION",
        target_id=action.public_id,
        details={
            "caseId": case.public_id,
            "type": action.action_type,
            "recordedStatus": action.status,
            "recordedCode": action.response_code,
            "answeredCode": observation.code,
            **charged,
        },
    )
    logger.error("recovery network contradicts finished action %s", action.public_id)
    operations_metrics().contradictions.labels("recovery").inc()


def _prepare_action(
    session: Session, *, action_public_id: str, expected_type: str, now: datetime
) -> PreparedAction:
    case_id = session.scalar(
        select(ScheduledRecoveryAction.recovery_case_id).where(
            ScheduledRecoveryAction.public_id == action_public_id
        )
    )
    if case_id is None:
        raise not_found("Scheduled recovery action")
    # Lock the case before the action, as every writer does. An opt-out holds this lock too, so
    # it either commits first and stops the send, or sees the action already EXECUTING.
    case = session.scalar(select(RecoveryCase).where(RecoveryCase.id == case_id).with_for_update())
    if case is None:
        raise not_found("Recovery case")
    action = session.scalar(
        select(ScheduledRecoveryAction)
        .where(ScheduledRecoveryAction.public_id == action_public_id)
        .with_for_update()
    )
    if action is None:
        raise not_found("Scheduled recovery action")
    if action.action_type != expected_type:
        raise RelayPayError(
            code="RECOVERY_ACTION_TYPE_MISMATCH",
            message="Scheduled action has a different type",
            http_status=409,
        )
    subscription = session.get(Subscription, case.subscription_id)
    invoice = session.get(SubscriptionInvoice, case.invoice_id)
    if subscription is None or invoice is None:
        raise not_found("Recovery evidence")
    # Replaying an executed action returns its recorded outcome, even after that
    # outcome (a recovered payment, say) made the case terminal or it expired.
    # An in-flight action is only ever looked up, so it may finish after the case closes.
    already_sent = action.status == "EXECUTED" or action.status in IN_FLIGHT_ACTION_STATES
    if case.status in TERMINAL_CASE_STATES and not already_sent:
        raise RelayPayError(
            code="RECOVERY_CASE_TERMINAL",
            message="No action is allowed after recovery terminates",
            http_status=409,
        )
    if now >= case.expires_at and not already_sent:
        raise RelayPayError(
            code="RECOVERY_POLICY_EXPIRED",
            message="Recovery policy window has expired",
            http_status=409,
        )
    if action.scheduled_for > now:
        raise RelayPayError(
            code="RECOVERY_ACTION_NOT_DUE",
            message="Scheduled recovery action is not due",
            http_status=409,
        )
    if action.status in {"EXECUTED", "CANCELLED"}:
        return PreparedAction(
            action.id,
            case.id,
            action.stable_key,
            "COMPLETE",
            action.channel,
            None,
            invoice.public_id,
            invoice.amount,
        )
    mode = "LOOKUP" if action.status in IN_FLIGHT_ACTION_STATES else "SEND"
    if (
        mode == "SEND"
        and expected_type == "PAYMENT_RETRY"
        and session.scalar(select(_charge_unresolved(case)))
    ):
        # The case lock makes this race-free: every retry and every report holds it.
        raise RelayPayError(
            code="RECOVERY_PAYMENT_UNRESOLVED",
            message="An earlier charge of this invoice has no known outcome yet",
            http_status=409,
        )
    action.status = "EXECUTING"
    if mode == "SEND":
        _keep_policy_gaps(session, case=case, sent=action, now=now)
    body: str | None = None
    if expected_type == "MESSAGE":
        if action.channel is None:
            raise ValueError("message action requires a channel")
        tokenized, body = _render_message(subscription, invoice)
        record = session.scalar(
            select(CommunicationRecord).where(CommunicationRecord.scheduled_action_id == action.id)
        )
        if record is None:
            if mode == "LOOKUP":
                raise RelayPayError(
                    code="COMMUNICATION_EVIDENCE_MISSING",
                    message="Sent message has no immutable attempt evidence",
                    http_status=409,
                )
            request_bytes = canonical_json_bytes(
                {"stableKey": action.stable_key, "channel": action.channel, "body": body}
            )
            session.add(
                CommunicationRecord(
                    id=new_uuid(),
                    public_id=new_public_id("com"),
                    organisation_id=case.organisation_id,
                    environment_id=case.environment_id,
                    recovery_case_id=case.id,
                    scheduled_action_id=action.id,
                    stable_key=action.stable_key,
                    channel=action.channel,
                    tokenized_body=tokenized,
                    rendered_body=body,
                    request_sha256=hashlib.sha256(request_bytes).digest(),
                    status="SENT",
                )
            )
        else:
            body = record.rendered_body
    return PreparedAction(
        action.id,
        case.id,
        action.stable_key,
        mode,
        action.channel,
        body,
        invoice.public_id,
        invoice.amount,
        sent_at=datetime.now(UTC) if mode == "SEND" else None,
    )


def _safe_network_call(call: object) -> RecoveryNetworkObservation:
    try:
        if not callable(call):
            raise TypeError("network operation is not callable")
        value = call()
        if not isinstance(value, RecoveryNetworkObservation):
            raise TypeError("network returned an invalid observation")
        return value
    except (TimeoutError, ConnectionError, httpx.HTTPError, ValueError):
        # The HTTP clients raise httpx errors (timeouts, refused connections,
        # non-2xx) and ValueError for an unreadable body. The request may still
        # have taken effect, so each is an ambiguous outcome for lookup later.
        return RecoveryNetworkObservation("UNKNOWN", "TRANSPORT_UNKNOWN", b"")


def _lock_action_and_case(
    session: Session, prepared: "PreparedAction"
) -> tuple[ScheduledRecoveryAction, RecoveryCase]:
    """Lock the case, then the action, so two executors record one outcome."""
    case = session.get(RecoveryCase, prepared.case_id, with_for_update=True)
    action = session.get(ScheduledRecoveryAction, prepared.action_id, with_for_update=True)
    if action is None or case is None:
        raise not_found("Recovery action")
    return action, case


def _unresolved_status(
    case: RecoveryCase, observation: RecoveryNetworkObservation, now: datetime
) -> Literal["CANCELLED", "AMBIGUOUS"]:
    """Status for an action whose outcome is still unknown after this observation."""
    if (
        observation.code == "NOT_FOUND"
        and case.status in TERMINAL_CASE_STATES
        and case.terminated_at is not None
        and now >= case.terminated_at + CLOSED_CASE_NOT_FOUND_GRACE
    ):
        return "CANCELLED"
    return "AMBIGUOUS"


def _lookup_due(now: datetime) -> ColumnElement[bool]:
    """Whether the batch should look an action in flight up again; updated_at is its last try."""
    last_try = ScheduledRecoveryAction.updated_at
    waited = last_try - ScheduledRecoveryAction.scheduled_for
    gap = func.least(func.greatest(waited / 2, SHORTEST_LOOKUP_GAP), LONGEST_LOOKUP_GAP)
    grace_end = RecoveryCase.terminated_at + CLOSED_CASE_NOT_FOUND_GRACE
    return or_(
        last_try + gap <= now,
        # The first "not found" after the grace period settles the action, so it does not wait.
        and_(last_try < grace_end, grace_end <= now),
    )


def expire_recovery_cases(session: Session, *, now: datetime, limit: int) -> int:
    """Expire open cases past their policy window, whatever actions they still hold.

    The action batch only reaches cases that have a due action, so a case whose
    actions have all run (a message-only case, for example) would otherwise
    stay open after its window closes.
    """
    cases = session.scalars(
        select(RecoveryCase)
        .where(
            ~RecoveryCase.status.in_(TERMINAL_CASE_STATES),
            RecoveryCase.expires_at <= now,
        )
        .order_by(RecoveryCase.expires_at, RecoveryCase.id)
        .with_for_update(skip_locked=True)
        .limit(limit)
    ).all()
    for case in cases:
        terminate_case(session, case=case, reason="POLICY_EXPIRED", now=now)
    return len(cases)


def execute_message_action(
    factory: sessionmaker[Session],
    *,
    action_public_id: str,
    network: CommunicationNetwork,
    now: datetime | None = None,
) -> ScheduledRecoveryAction:
    timestamp = now or datetime.now(UTC)
    with factory() as session, session.begin():
        prepared = _prepare_action(
            session, action_public_id=action_public_id, expected_type="MESSAGE", now=timestamp
        )
    if prepared.mode == "COMPLETE":
        with factory() as session, session.begin():
            item = session.get(ScheduledRecoveryAction, prepared.action_id)
            if item is None:
                raise not_found("Scheduled recovery action")
            return item
    if prepared.channel is None or prepared.body is None:
        raise ValueError("prepared message is incomplete")
    observation = _safe_network_call(
        lambda: (
            network.send(
                stable_key=prepared.stable_key,
                channel=prepared.channel or "",
                body=prepared.body or "",
            )
            if prepared.may_send
            else network.lookup(stable_key=prepared.stable_key)
        )
    )
    with factory() as session, session.begin():
        action, case = _lock_action_and_case(session, prepared)
        if action.status not in IN_FLIGHT_ACTION_STATES:
            # Another executor recorded an outcome while this answer was on its way.
            if observation.status == "SUCCEEDED" and action.response_code != observation.code:
                _report_contradiction(session, case=case, action=action, observation=observation)
            return action
        record = session.scalar(
            select(CommunicationRecord).where(CommunicationRecord.scheduled_action_id == action.id)
        )
        if record is None:
            raise not_found("Communication record")
        digest = hashlib.sha256(observation.response_bytes).digest()
        action.response_code = observation.code
        action.response_sha256 = digest
        record.response_code = observation.code
        record.response_sha256 = digest
        if observation.status == "UNKNOWN":
            action.status = _unresolved_status(case, observation, timestamp)
            action.updated_at = datetime.now(UTC)  # lets the batch rotate unresolved lookups
            record.status = "FAILED" if action.status == "CANCELLED" else "AMBIGUOUS"
        elif observation.status == "FAILED":
            action.status = "EXECUTED"
            action.executed_at = timestamp
            record.status = "FAILED"
        else:
            action.status = "EXECUTED"
            action.executed_at = timestamp
            record.status = "DELIVERED"
            case.message_count += 1
        return action


def execute_payment_action(
    factory: sessionmaker[Session],
    *,
    action_public_id: str,
    network: RecurringPaymentNetwork,
    now: datetime | None = None,
) -> ScheduledRecoveryAction:
    timestamp = now or datetime.now(UTC)
    with factory() as session, session.begin():
        prepared = _prepare_action(
            session,
            action_public_id=action_public_id,
            expected_type="PAYMENT_RETRY",
            now=timestamp,
        )
    if prepared.mode == "COMPLETE":
        with factory() as session, session.begin():
            item = session.get(ScheduledRecoveryAction, prepared.action_id)
            if item is None:
                raise not_found("Scheduled recovery action")
            return item
    observation = _safe_network_call(
        lambda: (
            network.retry(
                stable_key=prepared.stable_key,
                invoice_id=prepared.invoice_public_id,
                amount=prepared.amount,
            )
            if prepared.may_send
            else network.lookup(stable_key=prepared.stable_key)
        )
    )
    with factory() as session, session.begin():
        action, case = _lock_action_and_case(session, prepared)
        if action.status not in IN_FLIGHT_ACTION_STATES:
            # Another executor recorded an outcome while this answer was on its way.
            if observation.status == "SUCCEEDED" and action.response_code != observation.code:
                _report_contradiction(session, case=case, action=action, observation=observation)
            return action
        invoice = session.get(SubscriptionInvoice, case.invoice_id)
        if invoice is None:
            raise not_found("Subscription invoice")
        digest = hashlib.sha256(observation.response_bytes).digest()
        action.response_code = observation.code
        action.response_sha256 = digest
        if observation.status == "UNKNOWN":
            action.status = _unresolved_status(case, observation, timestamp)
            action.updated_at = datetime.now(UTC)  # lets the batch rotate unresolved lookups
            return action
        action.status = "EXECUTED"
        action.executed_at = timestamp
        case.payment_retry_count += 1
        declined = observation.status != "SUCCEEDED"
        # A code this version does not know is still a decline, so record it unclassified.
        classification = PROVIDER_CODE_CLASSIFICATION.get(observation.code) if declined else None
        previous_number = session.scalar(
            select(RecurringPaymentAttempt.attempt_number)
            .where(RecurringPaymentAttempt.invoice_id == invoice.id)
            .order_by(RecurringPaymentAttempt.attempt_number.desc())
            .limit(1)
        )
        attempt = RecurringPaymentAttempt(
            id=new_uuid(),
            public_id=new_public_id("rpa"),
            organisation_id=case.organisation_id,
            environment_id=case.environment_id,
            invoice_id=invoice.id,
            attempt_number=(previous_number or 0) + 1,
            provider_attempt_id=prepared.stable_key,
            outcome=(
                "VERIFIED_SUCCEEDED" if observation.status == "SUCCEEDED" else "VERIFIED_FAILED"
            ),
            failure_classification=classification,
            provider_code=observation.code,
            evidence={"stableKey": prepared.stable_key, "responseSha256": digest.hex()},
            evidence_sha256=hashlib.sha256(
                canonical_json_bytes(
                    {"stableKey": prepared.stable_key, "responseSha256": digest.hex()}
                )
            ).digest(),
            occurred_at=timestamp,
        )
        session.add(attempt)
        if observation.status == "SUCCEEDED":
            settle_invoice(session, invoice=invoice, attempt=attempt)
            record_recovered_payment(session, case=case, now=timestamp)
        else:
            record_decline(session, case=case, classification=classification, now=timestamp)
            if case.payment_retry_count >= 3:
                terminate_case(
                    session, case=case, reason="PAYMENT_RETRIES_EXHAUSTED", now=timestamp
                )
        return action


def _rotate_failed_lookup(factory: sessionmaker[Session], action_id: uuid.UUID) -> None:
    """Move an in-flight action that failed to the back of the queue.

    Its own transaction rolled back, so without this the oldest failing actions would hold the
    front of every batch.
    """
    with factory() as session, session.begin():
        session.execute(
            update(ScheduledRecoveryAction)
            .where(
                ScheduledRecoveryAction.id == action_id,
                ScheduledRecoveryAction.status.in_(IN_FLIGHT_ACTION_STATES),
            )
            .values(updated_at=datetime.now(UTC))
        )


def run_recovery_action_batch(
    factory: sessionmaker[Session],
    *,
    communication_network: CommunicationNetwork,
    payment_network: RecurringPaymentNetwork,
    now: datetime | None = None,
    limit: int = 10,
    time_budget_seconds: float = RECOVERY_TIME_BUDGET_SECONDS,
) -> int:
    """Run due actions within one tick's time budget; at least one is always attempted."""
    timestamp = now or datetime.now(UTC)
    deadline = time.monotonic() + time_budget_seconds
    with factory() as session, session.begin():
        processed = expire_recovery_cases(session, now=timestamp, limit=limit)
    # Each action runs at most once per batch. An action that stays AMBIGUOUS or fails would
    # otherwise be selected again at the head of the queue and use up the whole batch.
    attempted: set[uuid.UUID] = set()
    blocked_by_unresolved_payment = and_(
        ScheduledRecoveryAction.action_type == "PAYMENT_RETRY",
        _charge_unresolved(RecoveryCase),
    )
    while processed < limit and (not attempted or time.monotonic() < deadline):
        with factory() as session, session.begin():
            candidate = session.execute(
                select(ScheduledRecoveryAction, RecoveryCase)
                .join(RecoveryCase, RecoveryCase.id == ScheduledRecoveryAction.recovery_case_id)
                .where(
                    # A closed case sends nothing new, but what it already sent is still looked up.
                    or_(
                        and_(
                            ScheduledRecoveryAction.status.in_(IN_FLIGHT_ACTION_STATES),
                            _lookup_due(timestamp),
                        ),
                        and_(
                            ScheduledRecoveryAction.status == "SCHEDULED",
                            ~RecoveryCase.status.in_(TERMINAL_CASE_STATES),
                            ~blocked_by_unresolved_payment,
                        ),
                    ),
                    ScheduledRecoveryAction.scheduled_for <= timestamp,
                    ScheduledRecoveryAction.id.not_in(attempted),
                )
                # Oldest first. An unresolved lookup counts from its last try, so actions the
                # network cannot settle do not hold the front of every batch.
                .order_by(
                    sql_case(
                        (
                            ScheduledRecoveryAction.status == "SCHEDULED",
                            ScheduledRecoveryAction.scheduled_for,
                        ),
                        else_=ScheduledRecoveryAction.updated_at,
                    ),
                    ScheduledRecoveryAction.created_at,
                    ScheduledRecoveryAction.id,
                )
                .with_for_update(skip_locked=True)
                .limit(1)
            ).one_or_none()
            if candidate is not None:
                action, case = candidate
                if case.status not in TERMINAL_CASE_STATES and timestamp >= case.expires_at:
                    terminate_case(session, case=case, reason="POLICY_EXPIRED", now=timestamp)
                    processed += 1
                    continue
        if candidate is None:
            break
        public_id, action_type = action.public_id, action.action_type
        attempted.add(action.id)
        try:
            if action_type == "MESSAGE":
                execute_message_action(
                    factory,
                    action_public_id=public_id,
                    network=communication_network,
                    now=timestamp,
                )
            else:
                execute_payment_action(
                    factory,
                    action_public_id=public_id,
                    network=payment_network,
                    now=timestamp,
                )
        except RelayPayError:
            # A racing writer terminated or expired the case between the
            # committed pre-check and the execute transaction; the action's
            # own transaction rolled back untouched. Consume a batch slot for
            # the skip: terminal and expired cases are excluded by the next
            # selection, so this is bounded and the batch keeps moving.
            processed += 1
            continue
        except Exception:
            # One action's failure (an unexpected network answer, a constraint violation) is
            # that action's alone: its transaction rolled back, so record the failure and let
            # every other tenant's due actions run. It is retried on a later batch.
            logger.exception("subscription_recovery_action_failed action=%s", public_id)
            _rotate_failed_lookup(factory, action.id)
            processed += 1
            continue
        processed += 1
    return processed
