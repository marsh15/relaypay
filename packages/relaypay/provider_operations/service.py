import hashlib
import logging
import uuid
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

import httpx
from sqlalchemy import and_, func, select, true
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from relaypay.database import is_transient_database_error
from relaypay.errors import RelayPayError
from relaypay.idempotency import canonical_json_bytes
from relaypay.outbound_tls import outbound_tls_context
from relaypay.payments.models import Authorization, Capture, Refund, Void
from relaypay.proof.crashpoints import maybe_crash
from relaypay.provider_operations.finalizer import (
    PENDING_DEADLINE_EXCEEDED,
    PROVIDER_INDETERMINATE,
    ActorType,
    finalize_verified_attempt,
    mark_operation_for_review,
    mark_requires_action,
    record_apply_failure,
)
from relaypay.provider_operations.models import ProviderAttempt, ProviderOperation
from relaypay.provider_operations.service_types import ProviderObservation
from relaypay.provider_operations.validation import (
    ClassifiedProviderResult,
    ExpectedProviderResult,
    classify_provider_observation,
    transport_error_result,
)
from relaypay.send_window import send_window_passed

logger = logging.getLogger(__name__)


class ProviderTransport(Protocol):
    def mutate(self, request_bytes: bytes) -> ProviderObservation: ...

    def lookup(self, *, account_id: str, stable_key: str) -> ProviderObservation: ...


class HTTPProviderTransport:
    def __init__(self, *, base_url: str, timeout_seconds: float = 2.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds

    def mutate(self, request_bytes: bytes) -> ProviderObservation:
        response = httpx.post(
            f"{self._base_url}/v1/effects",
            content=request_bytes,
            headers={"Content-Type": "application/json"},
            timeout=self._timeout,
            verify=outbound_tls_context(),
        )
        return ProviderObservation(response.status_code, response.content, dict(response.headers))

    def lookup(self, *, account_id: str, stable_key: str) -> ProviderObservation:
        response = httpx.get(
            f"{self._base_url}/v1/effects/{stable_key}",
            params={"account_id": account_id},
            timeout=self._timeout,
            verify=outbound_tls_context(),
        )
        return ProviderObservation(response.status_code, response.content, dict(response.headers))


@dataclass(frozen=True, slots=True)
class PreparedOperation:
    operation_id: uuid.UUID
    stable_key: str
    request_bytes: bytes
    already_sent: bool
    terminal: bool  # nothing to dispatch: finished, or held in REQUIRES_REVIEW
    sent_at: datetime | None = None  # set for a first send only


@dataclass(frozen=True, slots=True)
class RecordedOutcome:
    attempt_id: uuid.UUID
    action: str
    review_reason: str | None
    # Set when the provider said the operation waits for the customer (UPI collect).
    next_action: dict[str, object] | None = None


def _resource_facts(session: Session, operation: ProviderOperation) -> tuple[str, int, str]:
    if operation.resource_type == "AUTHORIZATION":
        authorization = session.get(Authorization, operation.resource_id)
        if authorization is None:
            raise RuntimeError("provider operation resource is missing")
        return authorization.public_id, authorization.amount, authorization.currency
    elif operation.resource_type == "CAPTURE":
        capture = session.get(Capture, operation.resource_id)
        if capture is None:
            raise RuntimeError("provider operation resource is missing")
        return capture.public_id, capture.amount, capture.currency
    elif operation.resource_type == "VOID":
        void = session.get(Void, operation.resource_id)
        if void is None:
            raise RuntimeError("provider operation resource is missing")
        return void.public_id, void.amount, void.currency
    refund = session.get(Refund, operation.resource_id)
    if refund is None:
        raise RuntimeError("provider operation resource is missing")
    return refund.public_id, refund.amount, refund.currency


def _expected_result(
    factory: sessionmaker[Session],
    *,
    operation_id: uuid.UUID,
    provider_account_id: str,
) -> ExpectedProviderResult:
    with factory() as session, session.begin():
        operation = session.get(ProviderOperation, operation_id)
        if operation is None:
            raise RuntimeError("provider operation is missing")
        return expected_result_for(session, operation, provider_account_id=provider_account_id)


def expected_result_for(
    session: Session, operation: ProviderOperation, *, provider_account_id: str
) -> ExpectedProviderResult:
    """The identity any provider evidence for ``operation`` must carry."""
    reference, amount, currency = _resource_facts(session, operation)
    return ExpectedProviderResult(
        account_id=provider_account_id,
        stable_key=operation.stable_provider_key,
        operation_kind=operation.kind,
        reference=reference,
        amount=amount,
        currency=currency,
    )


def prepare_first_send(
    factory: sessionmaker[Session],
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID | None = None,
    operation_public_id: str,
    provider_account_id: str,
) -> PreparedOperation:
    with factory() as session, session.begin():
        operation = session.scalar(
            select(ProviderOperation)
            .where(
                ProviderOperation.organisation_id == organisation_id,
                ProviderOperation.environment_id == environment_id
                if environment_id is not None
                else true(),
                ProviderOperation.public_id == operation_public_id,
            )
            .with_for_update()
        )
        if operation is None:
            raise RuntimeError("provider operation is missing after command initiation")
        if operation.status in {"SUCCEEDED", "FAILED"}:
            return PreparedOperation(operation.id, operation.stable_provider_key, b"", True, True)
        if operation.status == "REQUIRES_REVIEW":
            # Quarantined until an organisation admin calls retry_lookup. A merchant command
            # replay reaches this point too, and must not send or look up on the admin's behalf.
            return PreparedOperation(operation.id, operation.stable_provider_key, b"", True, True)
        if operation.last_sent_at is not None:
            if operation.provider_request_bytes is None:
                raise RuntimeError("sent operation is missing canonical request bytes")
            return PreparedOperation(
                operation.id,
                operation.stable_provider_key,
                operation.provider_request_bytes,
                True,
                False,
            )

        reference, amount, currency = _resource_facts(session, operation)
        request_bytes = canonical_json_bytes(
            {
                "accountId": provider_account_id,
                "amount": amount,
                "currency": currency,
                "operationKind": operation.kind,
                "reference": reference,
                "stableKey": operation.stable_provider_key,
            }
        )
        request_sha = hashlib.sha256(request_bytes).digest()
        now = datetime.now(UTC)
        operation.provider_request_bytes = request_bytes
        operation.provider_request_sha256 = request_sha
        operation.attempt_count = 1
        operation.last_sent_at = now
        operation.next_lookup_at = now
        session.add(
            ProviderAttempt(
                organisation_id=organisation_id,
                environment_id=operation.environment_id,
                provider_operation_id=operation.id,
                sequence=1,
                attempt_kind="MUTATION",
                state="SENT",
                request_sha256=request_sha,
                started_at=now,
            )
        )
    return PreparedOperation(
        operation.id, operation.stable_provider_key, request_bytes, False, False, sent_at=now
    )


# Default for ADR-011's not-found grace period; the API and the poller pass the configured value.
DEFAULT_NOT_FOUND_GRACE_SECONDS = 600
# How long a pending authorization that waits for the customer may stay pending before a person
# decides (migration 0034). The API and the poller pass the configured value.
DEFAULT_PENDING_DEADLINE_SECONDS = 900


def _arm_pending_deadline(
    operation: ProviderOperation,
    classified: ClassifiedProviderResult,
    now: datetime,
    seconds: int,
) -> None:
    """Start the customer-wait clock once, on the first verified next action."""
    if classified.next_action is not None and operation.pending_deadline_at is None:
        operation.pending_deadline_at = now + timedelta(seconds=seconds)


def _next_lookup(operation: ProviderOperation, now: datetime) -> datetime:
    """Back off to once a minute, and in review to once in 15 minutes: each lookup is kept."""
    longest = 900 if operation.status == "REQUIRES_REVIEW" else 60
    return now + timedelta(seconds=min(2 ** max(operation.attempt_count - 2, 0), longest))


def _record_classification(
    attempt: ProviderAttempt,
    *,
    observation: ProviderObservation | None,
    classified: ClassifiedProviderResult,
    now: datetime,
) -> None:
    attempt.completed_at = now
    attempt.state = (
        "TRANSPORT_ERROR"
        if observation is None
        else "VALIDATION_REJECTED"
        if classified.action == "REVIEW"
        else "RESPONSE_RECEIVED"
    )
    attempt.response_http_status = observation.status_code if observation else None
    attempt.response_bytes = observation.body if observation else None
    attempt.response_sha256 = hashlib.sha256(observation.body).digest() if observation else None
    attempt.provider_signature_valid = classified.signature_valid
    attempt.classification = classified.classification
    attempt.safe_error_code = classified.decline_code or classified.safe_error_code


def _complete_mutation(
    factory: sessionmaker[Session],
    *,
    operation_id: uuid.UUID,
    observation: ProviderObservation | None,
    classified: ClassifiedProviderResult,
    pending_deadline_seconds: int,
) -> RecordedOutcome | None:
    with factory() as session, session.begin():
        operation = session.scalar(
            select(ProviderOperation).where(ProviderOperation.id == operation_id).with_for_update()
        )
        if operation is None:
            raise RuntimeError("provider operation disappeared after send")
        attempt = session.scalar(
            select(ProviderAttempt)
            .where(
                ProviderAttempt.provider_operation_id == operation_id,
                ProviderAttempt.attempt_kind == "MUTATION",
            )
            .with_for_update()
        )
        if attempt is None or attempt.completed_at is not None:
            return None
        now = datetime.now(UTC)
        _record_classification(attempt, observation=observation, classified=classified, now=now)
        if operation.status not in {"SUCCEEDED", "FAILED"}:
            operation.next_lookup_at = (
                now if classified.action == "LOOKUP" else _next_lookup(operation, now)
            )
            _arm_pending_deadline(operation, classified, now, pending_deadline_seconds)
        return RecordedOutcome(
            attempt.id,
            classified.action,
            "INVALID_EVIDENCE" if classified.action == "REVIEW" else None,
            classified.next_action,
        )


def _contradicts(operation: ProviderOperation, classified: ClassifiedProviderResult) -> bool:
    """Whether a verified answer disagrees with how the operation finished."""
    if classified.action not in {"FINALIZE_SUCCESS", "FINALIZE_FAILURE"}:
        return False
    return (classified.action == "FINALIZE_SUCCESS") != (operation.status == "SUCCEEDED")


def _add_lookup_attempt(
    session: Session,
    operation: ProviderOperation,
    observation: ProviderObservation | None,
    classified: ClassifiedProviderResult,
    now: datetime,
) -> ProviderAttempt:
    """Keep the answer to a lookup as the operation's next piece of evidence.

    Callers flush once they have settled its classification: a stored attempt is immutable.
    """
    last = session.scalar(
        select(func.max(ProviderAttempt.sequence)).where(
            ProviderAttempt.provider_operation_id == operation.id
        )
    )
    attempt = ProviderAttempt(
        organisation_id=operation.organisation_id,
        environment_id=operation.environment_id,
        provider_operation_id=operation.id,
        sequence=(last or 0) + 1,
        attempt_kind="LOOKUP",
        state="RESPONSE_RECEIVED",
        request_sha256=hashlib.sha256(
            canonical_json_bytes(
                {"accountId": "configured", "stableKey": operation.stable_provider_key}
            )
        ).digest(),
        started_at=now,
    )
    _record_classification(attempt, observation=observation, classified=classified, now=now)
    session.add(attempt)
    return attempt


def _learned_nothing_early(
    operation: ProviderOperation, classified: ClassifiedProviderResult, now: datetime
) -> bool:
    """Whether a repeated client request looked up ahead of schedule and changed nothing.

    A client may repeat its request to refresh a pending payment, so the lookup is made. Recording
    each one would let a few quick repeats spend the whole review budget.
    """
    return (
        operation.next_lookup_at is not None
        and operation.next_lookup_at > now
        and classified.action in {"LOOKUP", "PROCESSING", "NOT_FOUND"}
        and (classified.next_action is None or operation.pending_deadline_at is not None)
    )


def record_lookup_observation(
    factory: sessionmaker[Session],
    *,
    operation_id: uuid.UUID,
    lease_token: uuid.UUID | None,
    observation: ProviderObservation | None,
    classified: ClassifiedProviderResult,
    indeterminate_after: int = 5,
    not_found_grace_seconds: int = DEFAULT_NOT_FOUND_GRACE_SECONDS,
    pending_deadline_seconds: int = DEFAULT_PENDING_DEADLINE_SECONDS,
) -> RecordedOutcome | None:
    with factory() as session, session.begin():
        operation = session.scalar(
            select(ProviderOperation).where(ProviderOperation.id == operation_id).with_for_update()
        )
        if operation is None:
            return None
        now = datetime.now(UTC)
        if operation.status in {"SUCCEEDED", "FAILED"}:
            if not _contradicts(operation, classified):
                return None
            # Something else finished the operation while this answer was on its way.
            attempt = _add_lookup_attempt(session, operation, observation, classified, now)
            session.flush([attempt])
            return RecordedOutcome(attempt.id, classified.action, None)
        if lease_token is not None and operation.lookup_lease_token != lease_token:
            return None
        if lease_token is None and _learned_nothing_early(operation, classified, now):
            return None
        # This lookup plus the earlier ones; webhook evidence must not count toward the
        # indeterminate-review limit, and neither do signed not-founds within the grace period
        # (ADR-011). While the customer is being waited for, lookups that verifiably said
        # "still pending" are the provider answering, not failing to answer.
        waiting_for_customer = operation.pending_deadline_at is not None
        counted = and_(
            ProviderAttempt.attempt_kind == "LOOKUP",
            ProviderAttempt.classification.is_distinct_from("VERIFIED_NOT_FOUND_WITHIN_GRACE"),
        )
        if waiting_for_customer:
            counted = and_(
                counted, ProviderAttempt.classification.is_distinct_from("VERIFIED_PENDING")
            )
        lookup_count = 1 + int(
            session.scalar(
                select(func.count()).where(
                    ProviderAttempt.provider_operation_id == operation.id, counted
                )
            )
            or 0
        )
        attempt = _add_lookup_attempt(session, operation, observation, classified, now)
        _arm_pending_deadline(operation, classified, now, pending_deadline_seconds)
        operation.attempt_count += 1
        operation.lookup_lease_token = None
        operation.lookup_lease_expires_at = None
        operation.next_lookup_at = _next_lookup(operation, now)

        review_reason = "INVALID_EVIDENCE" if classified.action == "REVIEW" else None
        action = classified.action
        if action == "NOT_FOUND":
            # ADR-011: a signed not-found is proof of absence only after the grace period since
            # the recorded send (the provider's lookup-consistency window). Until then keep
            # polling, without counting toward the indeterminate review limit.
            if operation.last_sent_at is None:
                raise RuntimeError("lookup recorded for an operation that was never sent")
            deadline = operation.last_sent_at + timedelta(seconds=not_found_grace_seconds)
            if now >= deadline:
                attempt.classification = "VERIFIED_NOT_FOUND_FINAL"
                action = "FINALIZE_FAILURE"
            else:
                attempt.classification = "VERIFIED_NOT_FOUND_WITHIN_GRACE"
                action = "PROCESSING"
                operation.next_lookup_at = min(operation.next_lookup_at, deadline)
        elif (
            classified.classification == "VERIFIED_PENDING"
            and operation.pending_deadline_at is not None
        ):
            # A verified pending answer to a request that waits for the customer: keep polling
            # without spending the review budget, until the deadline.
            if now >= operation.pending_deadline_at:
                action = "REVIEW"
                review_reason = PENDING_DEADLINE_EXCEEDED
        elif action in {"LOOKUP", "PROCESSING"} and lookup_count >= indeterminate_after:
            action = "REVIEW"
            review_reason = PROVIDER_INDETERMINATE
        session.flush([attempt])
        return RecordedOutcome(
            attempt.id,
            action,
            review_reason,
            classified.next_action if action == "PROCESSING" else None,
        )


def apply_recorded_outcome(
    factory: sessionmaker[Session],
    *,
    operation_id: uuid.UUID,
    outcome: RecordedOutcome | None,
    actor_type: ActorType,
    correlation_id: str,
) -> None:
    if outcome is None:
        return
    if outcome.action in {"FINALIZE_SUCCESS", "FINALIZE_FAILURE"}:
        try:
            finalize_verified_attempt(
                factory,
                operation_id=operation_id,
                evidence_attempt_id=outcome.attempt_id,
                actor_type=actor_type,
                correlation_id=correlation_id,
            )
        except (RelayPayError, SQLAlchemyError) as error:
            if is_transient_database_error(error):
                # Not a fault of this operation, so it must not count toward its review. The
                # answer is recorded, and the next lookup applies it.
                logger.warning("outcome of operation %s not applied yet", operation_id)
                return
            record_apply_failure(
                factory,
                operation_id=operation_id,
                evidence_attempt_id=outcome.attempt_id,
                correlation_id=correlation_id,
            )
    elif outcome.action == "PROCESSING" and outcome.next_action is not None:
        mark_requires_action(
            factory,
            operation_id=operation_id,
            next_action=outcome.next_action,
            actor_type=actor_type,
        )
    elif outcome.action == "REVIEW":
        mark_operation_for_review(
            factory,
            operation_id=operation_id,
            reason=outcome.review_reason or "INVALID_EVIDENCE",
            evidence_attempt_id=outcome.attempt_id,
            actor_type=actor_type,
            correlation_id=correlation_id,
        )


def classify_and_record_lookup(
    factory: sessionmaker[Session],
    *,
    operation_id: uuid.UUID,
    lease_token: uuid.UUID | None,
    provider_account_id: str,
    provider_signing_secret: str,
    observation: ProviderObservation | None,
    not_found_grace_seconds: int = DEFAULT_NOT_FOUND_GRACE_SECONDS,
    pending_deadline_seconds: int = DEFAULT_PENDING_DEADLINE_SECONDS,
) -> RecordedOutcome | None:
    expected = _expected_result(
        factory, operation_id=operation_id, provider_account_id=provider_account_id
    )
    classified = (
        transport_error_result()
        if observation is None
        else classify_provider_observation(
            observation,
            expected=expected,
            signing_secret=provider_signing_secret,
            is_lookup=True,
        )
    )
    return record_lookup_observation(
        factory,
        operation_id=operation_id,
        lease_token=lease_token,
        observation=observation,
        classified=classified,
        not_found_grace_seconds=not_found_grace_seconds,
        pending_deadline_seconds=pending_deadline_seconds,
    )


def dispatch_operation(
    factory: sessionmaker[Session],
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID | None = None,
    operation_public_id: str,
    provider_account_id: str,
    transport: ProviderTransport,
    provider_signing_secret: str,
    not_found_grace_seconds: int = DEFAULT_NOT_FOUND_GRACE_SECONDS,
    pending_deadline_seconds: int = DEFAULT_PENDING_DEADLINE_SECONDS,
) -> None:
    prepared = prepare_first_send(
        factory,
        organisation_id=organisation_id,
        environment_id=environment_id,
        operation_public_id=operation_public_id,
        provider_account_id=provider_account_id,
    )
    if prepared.terminal:
        return
    expected = _expected_result(
        factory,
        operation_id=prepared.operation_id,
        provider_account_id=provider_account_id,
    )
    if prepared.already_sent:
        try:
            observation = transport.lookup(
                account_id=provider_account_id, stable_key=prepared.stable_key
            )
        except Exception:
            observation = None
        maybe_crash("provider.after_lookup_response")
        classified = (
            transport_error_result()
            if observation is None
            else classify_provider_observation(
                observation,
                expected=expected,
                signing_secret=provider_signing_secret,
                is_lookup=True,
            )
        )
        outcome = record_lookup_observation(
            factory,
            operation_id=prepared.operation_id,
            lease_token=None,
            observation=observation,
            classified=classified,
            not_found_grace_seconds=not_found_grace_seconds,
            pending_deadline_seconds=pending_deadline_seconds,
        )
    else:
        maybe_crash("provider.after_prepare_send")
        observation = None
        if prepared.sent_at is not None and not send_window_passed(prepared.sent_at):
            with suppress(Exception):
                observation = transport.mutate(prepared.request_bytes)
        maybe_crash("provider.after_mutate_response")
        classified = (
            transport_error_result()
            if observation is None
            else classify_provider_observation(
                observation,
                expected=expected,
                signing_secret=provider_signing_secret,
                is_lookup=False,
            )
        )
        outcome = _complete_mutation(
            factory,
            operation_id=prepared.operation_id,
            observation=observation,
            classified=classified,
            pending_deadline_seconds=pending_deadline_seconds,
        )
    apply_recorded_outcome(
        factory,
        operation_id=prepared.operation_id,
        outcome=outcome,
        actor_type="REQUEST",
        correlation_id=f"dispatch:{prepared.operation_id}",
    )
