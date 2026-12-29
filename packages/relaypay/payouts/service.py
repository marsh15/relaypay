import hashlib
import hmac
import json
import logging
import time
import uuid
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from itertools import chain
from typing import Protocol

import httpx
from sqlalchemy import ColumnElement, Integer, and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from relaypay.errors import RelayPayError, not_found
from relaypay.event_delivery.service import append_payout_event
from relaypay.idempotency import Fingerprint, canonical_json_bytes, digest_secret
from relaypay.identity.models import Environment
from relaypay.identity.security import Principal
from relaypay.identity.service import (
    append_audit,
    append_system_audit,
    require_organisation_admin,
)
from relaypay.ids import new_public_id, new_uuid
from relaypay.ledger.service import account, add_balance_transaction, post_journal
from relaypay.merchant_balances.models import MerchantAccount
from relaypay.merchant_balances.service import derive_balances
from relaypay.observability.metrics import operations_metrics
from relaypay.outbound_tls import outbound_tls_context
from relaypay.payouts.models import (
    Beneficiary,
    Payout,
    PayoutAttempt,
    PayoutAttemptEvidence,
    PayoutEvent,
    PayoutHistory,
    PayoutReservationHistory,
)
from relaypay.proof.crashpoints import maybe_crash
from relaypay.provider_operations.service_types import ProviderObservation, storable_code
from relaypay.send_window import send_window_passed
from relaypay.signatures import constant_time_equal

logger = logging.getLogger(__name__)


class BankTransport(Protocol):
    def mutate(self, request_bytes: bytes) -> ProviderObservation: ...

    def lookup(self, *, account_id: str, stable_key: str) -> ProviderObservation: ...


class HTTPBankTransport:
    def __init__(self, *, base_url: str, timeout_seconds: float = 2.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds

    def mutate(self, request_bytes: bytes) -> ProviderObservation:
        response = httpx.post(
            f"{self._base_url}/v1/transfers",
            content=request_bytes,
            headers={"Content-Type": "application/json"},
            timeout=self._timeout,
            verify=outbound_tls_context(),
        )
        return ProviderObservation(response.status_code, response.content, dict(response.headers))

    def lookup(self, *, account_id: str, stable_key: str) -> ProviderObservation:
        response = httpx.get(
            f"{self._base_url}/v1/transfers/{stable_key}",
            params={"account_id": account_id},
            timeout=self._timeout,
            verify=outbound_tls_context(),
        )
        return ProviderObservation(response.status_code, response.content, dict(response.headers))


class ReservationGuard(StrEnum):
    """How concurrent payout reservations for one merchant are kept from overdrawing."""

    ROW_LOCK = "ROW_LOCK"  # SELECT ... FOR UPDATE on the merchant account
    VERSION = "VERSION"  # optimistic compare-and-swap on merchant_accounts.balance_version
    CONSTRAINT = "CONSTRAINT"  # no lock; the deferred coverage trigger rejects an overdraw


class StaleBalanceVersion(Exception):
    """Another reservation advanced ``balance_version`` first; the caller retries."""


@dataclass(frozen=True, slots=True)
class CommandResult:
    status_code: int
    body: bytes
    replayed: bool


@dataclass(frozen=True, slots=True)
class PreparedAttempt:
    payout_id: uuid.UUID
    attempt_id: uuid.UUID
    stable_key: str
    request_bytes: bytes
    lookup_only: bool
    terminal: bool
    sent_at: datetime | None = None  # set for a first send only


@dataclass(frozen=True, slots=True)
class BankClassification:
    terminal: bool
    succeeded: bool
    ambiguous: bool
    signature_valid: bool | None
    code: str | None


def _environment(session: Session, principal: Principal, public_id: str) -> Environment:
    environment = session.scalar(
        select(Environment).where(
            Environment.organisation_id == principal.organisation_id,
            Environment.public_id == public_id,
            Environment.status == "ACTIVE",
        )
    )
    if environment is None:
        raise not_found("Environment")
    return environment


def _merchant(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    public_id: str,
    lock: bool = False,
) -> MerchantAccount:
    statement = select(MerchantAccount).where(
        MerchantAccount.organisation_id == organisation_id,
        MerchantAccount.environment_id == environment_id,
        MerchantAccount.public_id == public_id,
        MerchantAccount.status == "ACTIVE",
    )
    merchant = session.scalar(statement.with_for_update() if lock else statement)
    if merchant is None:
        raise not_found("Merchant account")
    return merchant


def create_beneficiary(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    reference: str,
    display_name: str,
    bank_account_reference: str,
) -> Beneficiary:
    require_organisation_admin(principal)
    environment = _environment(session, principal, environment_public_id)
    beneficiary = Beneficiary(
        id=new_uuid(),
        public_id=new_public_id("bnf"),
        organisation_id=principal.organisation_id,
        environment_id=environment.id,
        reference=reference,
        display_name=display_name,
        bank_account_reference=bank_account_reference,
        currency="INR",
        status="ACTIVE",
    )
    try:
        with session.begin_nested():
            session.add(beneficiary)
    except IntegrityError as error:
        raise RelayPayError(
            code="BENEFICIARY_REFERENCE_CONFLICT",
            message="The beneficiary reference already exists",
            http_status=409,
        ) from error
    append_audit(
        session,
        principal=principal,
        environment_id=environment.id,
        action="BENEFICIARY_CREATED",
        target_type="BENEFICIARY",
        target_id=beneficiary.public_id,
        details={"reference": reference},
    )
    return beneficiary


def _reservation(
    session: Session,
    payout: Payout,
    *,
    action: str,
    amount_delta: int,
    reason_code: str,
) -> None:
    sequence = (
        int(
            session.scalar(
                select(
                    func.coalesce(func.max(PayoutReservationHistory.sequence), 0).cast(Integer)
                ).where(PayoutReservationHistory.payout_id == payout.id)
            )
            or 0
        )
        + 1
    )
    session.add(
        PayoutReservationHistory(
            organisation_id=payout.organisation_id,
            environment_id=payout.environment_id,
            merchant_account_id=payout.merchant_account_id,
            payout_id=payout.id,
            sequence=sequence,
            action=action,
            amount_delta=amount_delta,
            reason_code=reason_code,
        )
    )


def _history(
    session: Session,
    payout: Payout,
    *,
    attempt: PayoutAttempt | None,
    from_status: str | None,
    to_status: str,
    reason_code: str,
    actor_type: str,
) -> None:
    session.add(
        PayoutHistory(
            organisation_id=payout.organisation_id,
            environment_id=payout.environment_id,
            payout_id=payout.id,
            payout_attempt_id=attempt.id if attempt else None,
            from_status=from_status,
            to_status=to_status,
            reason_code=reason_code,
            actor_type=actor_type,
            # Not the transaction's start: this one may have waited for the payout lock.
            created_at=func.clock_timestamp(),
        )
    )


def _payout_body(
    payout: Payout,
    beneficiary: Beneficiary,
    attempt: PayoutAttempt,
) -> bytes:
    return canonical_json_bytes(
        {
            "amount": payout.amount,
            "attemptNumber": attempt.attempt_number,
            "beneficiaryId": beneficiary.public_id,
            "currency": payout.currency,
            "failureCode": payout.failure_code,
            "id": payout.public_id,
            "reviewReason": payout.review_reason,
            "stableProviderKey": attempt.stable_provider_key,
            "status": payout.status,
        }
    )


def _store_response(payout: Payout, http_status: int, body: bytes) -> None:
    payout.response_http_status = http_status
    payout.response_bytes = body
    payout.response_sha256 = hashlib.sha256(body).digest()


def _payout_replay(
    session: Session,
    principal: Principal,
    environment_id: uuid.UUID,
    key_digest: bytes,
    fingerprint: Fingerprint,
) -> CommandResult | None:
    existing = session.scalar(
        select(Payout).where(
            Payout.organisation_id == principal.organisation_id,
            Payout.environment_id == environment_id,
            Payout.idempotency_key_digest == key_digest,
        )
    )
    if existing is None:
        return None
    if existing.fingerprint_sha256 != fingerprint.sha256:
        raise RelayPayError(
            code="IDEMPOTENCY_KEY_REUSED",
            message="The idempotency key was already used for a different request",
            http_status=409,
        )
    if existing.response_bytes is None or existing.response_http_status is None:
        raise RelayPayError(
            code="PAYOUT_IN_PROGRESS",
            message="The payout command is still processing",
            http_status=409,
        )
    return CommandResult(existing.response_http_status, existing.response_bytes, True)


def _create_payout_transaction(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    merchant_public_id: str,
    beneficiary_public_id: str,
    amount: int,
    key_digest: bytes,
    fingerprint: Fingerprint,
    guard: ReservationGuard = ReservationGuard.ROW_LOCK,
) -> CommandResult:
    require_organisation_admin(principal)
    environment = _environment(session, principal, environment_public_id)
    replay = _payout_replay(session, principal, environment.id, key_digest, fingerprint)
    if replay is not None:
        return replay
    beneficiary = session.scalar(
        select(Beneficiary).where(
            Beneficiary.organisation_id == principal.organisation_id,
            Beneficiary.environment_id == environment.id,
            Beneficiary.public_id == beneficiary_public_id,
            Beneficiary.status == "ACTIVE",
        )
    )
    if beneficiary is None:
        raise not_found("Beneficiary")
    merchant = _merchant(
        session,
        organisation_id=principal.organisation_id,
        environment_id=environment.id,
        public_id=merchant_public_id,
        lock=guard is ReservationGuard.ROW_LOCK,
    )
    # A request with the same key may have committed while this one waited for the merchant lock.
    # Replay it: its reservation could make this duplicate look unaffordable.
    replay = _payout_replay(session, principal, environment.id, key_digest, fingerprint)
    if replay is not None:
        return replay
    read_version = merchant.balance_version
    balances = derive_balances(session, merchant)
    # The constraint guard leaves the overdraw decision to the deferred trigger at commit.
    overdraws = amount > balances.payout_eligible and guard is not ReservationGuard.CONSTRAINT
    if amount <= 0 or overdraws:
        raise RelayPayError(
            code="INSUFFICIENT_PAYOUT_BALANCE",
            message="The payout exceeds the positive payout-eligible balance",
            http_status=409,
            details={"payoutEligible": balances.payout_eligible},
        )
    payout = Payout(
        id=new_uuid(),
        public_id=new_public_id("pot"),
        organisation_id=principal.organisation_id,
        environment_id=environment.id,
        merchant_account_id=merchant.id,
        beneficiary_id=beneficiary.id,
        amount=amount,
        currency="INR",
        status="PROCESSING",
        idempotency_key_digest=key_digest,
        fingerprint_sha256=fingerprint.sha256,
    )
    session.add(payout)
    session.flush()
    attempt = PayoutAttempt(
        id=new_uuid(),
        public_id=new_public_id("pat"),
        organisation_id=payout.organisation_id,
        environment_id=payout.environment_id,
        payout_id=payout.id,
        attempt_number=1,
        stable_provider_key=f"payout:{payout.public_id}:attempt:1",
        status="PREPARED",
    )
    session.add(attempt)
    _reservation(
        session,
        payout,
        action="RESERVED",
        amount_delta=amount,
        reason_code="PAYOUT_CREATED",
    )
    if guard is ReservationGuard.VERSION:
        advanced = session.scalar(
            update(MerchantAccount)
            .where(
                MerchantAccount.id == merchant.id,
                MerchantAccount.balance_version == read_version,
            )
            .values(balance_version=read_version + 1)
            .returning(MerchantAccount.id)
            .execution_options(synchronize_session=False)
        )
        if advanced is None:
            raise StaleBalanceVersion
    _history(
        session,
        payout,
        attempt=attempt,
        from_status=None,
        to_status="PROCESSING",
        reason_code="PAYOUT_CREATED",
        actor_type="ADMIN",
    )
    body = _payout_body(payout, beneficiary, attempt)
    _store_response(payout, 202, body)
    append_audit(
        session,
        principal=principal,
        environment_id=environment.id,
        action="PAYOUT_CREATED",
        target_type="PAYOUT",
        target_id=payout.public_id,
        details={"amount": amount, "merchantAccountId": merchant.public_id},
    )
    return CommandResult(202, body, False)


def create_payout(
    factory: sessionmaker[Session],
    *,
    principal: Principal,
    environment_public_id: str,
    merchant_public_id: str,
    beneficiary_public_id: str,
    amount: int,
    idempotency_key: str,
    fingerprint: Fingerprint,
    key_pepper: str,
    guard: ReservationGuard = ReservationGuard.ROW_LOCK,
) -> CommandResult:
    key_digest = digest_secret(idempotency_key, key_pepper)
    try:
        with factory() as session, session.begin():
            return _create_payout_transaction(
                session,
                principal=principal,
                environment_public_id=environment_public_id,
                merchant_public_id=merchant_public_id,
                beneficiary_public_id=beneficiary_public_id,
                amount=amount,
                key_digest=key_digest,
                fingerprint=fingerprint,
                guard=guard,
            )
    except IntegrityError:
        with factory() as session, session.begin():
            return _create_payout_transaction(
                session,
                principal=principal,
                environment_public_id=environment_public_id,
                merchant_public_id=merchant_public_id,
                beneficiary_public_id=beneficiary_public_id,
                amount=amount,
                key_digest=key_digest,
                fingerprint=fingerprint,
                guard=guard,
            )


def _retry_replay(
    session: Session,
    principal: Principal,
    environment_id: uuid.UUID,
    key_digest: bytes,
    fingerprint: Fingerprint,
) -> CommandResult | None:
    existing = session.scalar(
        select(PayoutAttempt).where(
            PayoutAttempt.organisation_id == principal.organisation_id,
            PayoutAttempt.environment_id == environment_id,
            PayoutAttempt.idempotency_key_digest == key_digest,
        )
    )
    if existing is None:
        return None
    if existing.fingerprint_sha256 != fingerprint.sha256:
        raise RelayPayError(
            code="IDEMPOTENCY_KEY_REUSED",
            message="The idempotency key was already used for a different request",
            http_status=409,
        )
    if existing.response_bytes is None:
        raise RuntimeError("payout retry record is missing its stored response")
    return CommandResult(201, existing.response_bytes, True)


def create_retry(
    factory: sessionmaker[Session],
    *,
    principal: Principal,
    environment_public_id: str,
    payout_public_id: str,
    idempotency_key: str,
    fingerprint: Fingerprint,
    key_pepper: str,
) -> CommandResult:
    require_organisation_admin(principal)
    key_digest = digest_secret(idempotency_key, key_pepper)

    def attempt() -> CommandResult:
        return _create_retry_transaction(
            factory,
            principal=principal,
            environment_public_id=environment_public_id,
            payout_public_id=payout_public_id,
            key_digest=key_digest,
            fingerprint=fingerprint,
        )

    try:
        return attempt()
    except IntegrityError:
        # The payout lock does not serialise one key used on two payouts; the loser now
        # finds the winner's attempt and gets the usual key-reuse answer.
        return attempt()


def _create_retry_transaction(
    factory: sessionmaker[Session],
    *,
    principal: Principal,
    environment_public_id: str,
    payout_public_id: str,
    key_digest: bytes,
    fingerprint: Fingerprint,
) -> CommandResult:
    with factory() as session, session.begin():
        environment = _environment(session, principal, environment_public_id)
        replay = _retry_replay(session, principal, environment.id, key_digest, fingerprint)
        if replay is not None:
            return replay
        payout = session.scalar(
            select(Payout)
            .where(
                Payout.organisation_id == principal.organisation_id,
                Payout.environment_id == environment.id,
                Payout.public_id == payout_public_id,
            )
            .with_for_update()
        )
        if payout is None:
            raise not_found("Payout")
        # A concurrent request with the same key may have committed while this
        # one waited for the payout lock; replay it instead of refusing.
        replay = _retry_replay(session, principal, environment.id, key_digest, fingerprint)
        if replay is not None:
            return replay
        if payout.status != "FAILED":
            raise RelayPayError(
                code="PAYOUT_RETRY_NOT_ALLOWED",
                message="Only a verified failed payout can be retried explicitly",
                http_status=409,
            )
        paid_after_all = session.scalar(
            select(PayoutAttempt.attempt_number)
            .join(
                PayoutAttemptEvidence, PayoutAttemptEvidence.payout_attempt_id == PayoutAttempt.id
            )
            .where(
                PayoutAttempt.payout_id == payout.id,
                PayoutAttemptEvidence.classification == "VERIFIED_SUCCESS",
            )
            .limit(1)
        )
        if paid_after_all is not None:
            raise RelayPayError(
                code="PAYOUT_ALREADY_PAID",
                message="The bank has signed that it paid this payout, so a retry would pay twice",
                http_status=409,
                details={"attemptNumber": paid_after_all},
            )
        merchant = session.scalar(
            select(MerchantAccount)
            .where(MerchantAccount.id == payout.merchant_account_id)
            .with_for_update()
        )
        if merchant is None:
            raise RuntimeError("payout merchant account is missing")
        if derive_balances(session, merchant).payout_eligible < payout.amount:
            raise RelayPayError(
                code="INSUFFICIENT_PAYOUT_BALANCE",
                message="The payout amount cannot be reacquired",
                http_status=409,
            )
        number = (
            int(
                session.scalar(
                    select(func.max(PayoutAttempt.attempt_number).cast(Integer)).where(
                        PayoutAttempt.payout_id == payout.id
                    )
                )
                or 0
            )
            + 1
        )
        attempt = PayoutAttempt(
            id=new_uuid(),
            public_id=new_public_id("pat"),
            organisation_id=payout.organisation_id,
            environment_id=payout.environment_id,
            payout_id=payout.id,
            attempt_number=number,
            stable_provider_key=f"payout:{payout.public_id}:attempt:{number}",
            status="PREPARED",
            idempotency_key_digest=key_digest,
            fingerprint_sha256=fingerprint.sha256,
        )
        session.add(attempt)
        beneficiary = session.get(Beneficiary, payout.beneficiary_id)
        if beneficiary is None:
            raise RuntimeError("payout beneficiary is missing")
        prior = payout.status
        payout.status = "PROCESSING"
        payout.failure_code = None
        payout.review_reason = None
        payout.completed_at = None
        _reservation(
            session,
            payout,
            action="RESERVED",
            amount_delta=payout.amount,
            reason_code="ADMIN_RETRY",
        )
        _history(
            session,
            payout,
            attempt=attempt,
            from_status=prior,
            to_status="PROCESSING",
            reason_code="ADMIN_RETRY",
            actor_type="ADMIN",
        )
        body = _payout_body(payout, beneficiary, attempt)
        attempt.response_bytes = body
        _store_response(payout, 202, body)  # what repeating the original request now answers
        append_audit(
            session,
            principal=principal,
            environment_id=environment.id,
            action="PAYOUT_RETRY_CREATED",
            target_type="PAYOUT",
            target_id=payout.public_id,
            details={"attemptNumber": number},
        )
        return CommandResult(201, body, False)


def prepare_attempt_send(
    factory: sessionmaker[Session],
    *,
    payout_public_id: str,
    bank_account_id: str,
) -> PreparedAttempt:
    with factory() as session, session.begin():
        payout = session.scalar(
            select(Payout).where(Payout.public_id == payout_public_id).with_for_update()
        )
        if payout is None:
            raise not_found("Payout")
        attempt = session.scalar(
            select(PayoutAttempt)
            .where(PayoutAttempt.payout_id == payout.id)
            .order_by(PayoutAttempt.attempt_number.desc())
            .limit(1)
            .with_for_update()
        )
        if attempt is None:
            raise RuntimeError("payout attempt is missing")
        if attempt.status in {"SUCCEEDED", "FAILED"}:
            return PreparedAttempt(
                payout.id, attempt.id, attempt.stable_provider_key, b"", True, True
            )
        if attempt.last_sent_at is not None:
            if attempt.request_bytes is None:
                raise RuntimeError("sent payout attempt is missing request bytes")
            return PreparedAttempt(
                payout.id,
                attempt.id,
                attempt.stable_provider_key,
                attempt.request_bytes,
                True,
                False,
            )
        beneficiary = session.get(Beneficiary, payout.beneficiary_id)
        if beneficiary is None:
            raise RuntimeError("payout beneficiary is missing")
        request_bytes = canonical_json_bytes(
            {
                "accountId": bank_account_id,
                "amount": payout.amount,
                "beneficiaryReference": beneficiary.bank_account_reference,
                "currency": payout.currency,
                "payoutReference": payout.public_id,
                "stableKey": attempt.stable_provider_key,
            }
        )
        request_sha = hashlib.sha256(request_bytes).digest()
        now = datetime.now(UTC)
        attempt.request_bytes = request_bytes
        attempt.request_sha256 = request_sha
        attempt.last_sent_at = now
        attempt.status = "SENT"
        session.add(
            PayoutAttemptEvidence(
                organisation_id=payout.organisation_id,
                environment_id=payout.environment_id,
                payout_attempt_id=attempt.id,
                sequence=1,
                evidence_kind="MUTATION_SEND",
                state="SENT",
                request_sha256=request_sha,
            )
        )
    return PreparedAttempt(
        payout.id, attempt.id, attempt.stable_provider_key, request_bytes, False, False, sent_at=now
    )


BANK_NOT_FOUND_CODE = "BANK_EFFECT_NOT_FOUND"
DEFAULT_NOT_FOUND_GRACE_SECONDS = 600


def _classify(
    observation: ProviderObservation | None,
    *,
    expected_request: bytes,
    signing_secret: str,
) -> BankClassification:
    if observation is None or observation.status_code >= 500 or not observation.body:
        return BankClassification(False, False, True, None, "BANK_TRANSPORT_AMBIGUOUS")
    provided = next(
        (value for key, value in observation.headers.items() if key.lower() == "x-bank-signature"),
        None,
    )
    expected_signature = hmac.new(
        signing_secret.encode(), observation.body, hashlib.sha256
    ).hexdigest()
    signature_valid = provided is not None and constant_time_equal(provided, expected_signature)
    if not signature_valid:
        return BankClassification(False, False, True, False, "BANK_SIGNATURE_INVALID")
    request = json.loads(expected_request)
    try:
        response = json.loads(observation.body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        response = None
    if not isinstance(response, dict):
        return BankClassification(False, False, True, True, "BANK_RESPONSE_INVALID")
    expected_fields = {
        "accountId": request["accountId"],
        "amount": request["amount"],
        "beneficiaryReference": request["beneficiaryReference"],
        "currency": request["currency"],
        "payoutReference": request["payoutReference"],
        "stableKey": request["stableKey"],
    }
    if observation.status_code == 404 and response.get("outcome") == "NOT_FOUND":
        if (response.get("accountId"), response.get("stableKey")) != (
            request["accountId"],
            request["stableKey"],
        ) or set(response) != {"accountId", "outcome", "stableKey"}:
            return BankClassification(False, False, True, True, "BANK_RESPONSE_MISMATCHED")
        # Ambiguous until record_bank_observation applies the grace period (ADR-011).
        return BankClassification(False, False, True, True, BANK_NOT_FOUND_CODE)
    if any(response.get(key) != value for key, value in expected_fields.items()):
        return BankClassification(False, False, True, True, "BANK_RESPONSE_MISMATCHED")
    if response.get("outcome") == "SUCCEEDED":
        return BankClassification(True, True, False, True, None)
    if response.get("outcome") == "DECLINED" and response.get("declineCode"):
        code = storable_code(str(response["declineCode"]))
        return BankClassification(True, False, False, True, code)
    return BankClassification(False, False, True, True, "BANK_OUTCOME_PENDING")


def _append_evidence(
    session: Session,
    payout: Payout,
    attempt: PayoutAttempt,
    *,
    lookup_only: bool,
    observation: ProviderObservation | None,
    classification: BankClassification,
) -> None:
    if attempt.request_sha256 is None:
        raise RuntimeError("sent payout attempt is missing its request digest")
    sequence = (
        int(
            session.scalar(
                select(func.max(PayoutAttemptEvidence.sequence).cast(Integer)).where(
                    PayoutAttemptEvidence.payout_attempt_id == attempt.id
                )
            )
            or 0
        )
        + 1
    )
    session.add(
        PayoutAttemptEvidence(
            organisation_id=payout.organisation_id,
            environment_id=payout.environment_id,
            payout_attempt_id=attempt.id,
            sequence=sequence,
            evidence_kind="LOOKUP" if lookup_only else "MUTATION_RESULT",
            state=(
                "TRANSPORT_ERROR"
                if observation is None
                else "VALIDATION_REJECTED"
                if classification.ambiguous
                else "RESPONSE_RECEIVED"
            ),
            request_sha256=attempt.request_sha256,
            response_http_status=observation.status_code if observation else None,
            response_bytes=observation.body if observation else None,
            response_sha256=hashlib.sha256(observation.body).digest() if observation else None,
            bank_signature_valid=classification.signature_valid,
            classification=(
                "VERIFIED_SUCCESS"
                if classification.succeeded
                else "VERIFIED_BUSINESS_DECLINE"
                if classification.terminal
                else "AMBIGUOUS"
            ),
            safe_error_code=classification.code,
            completed_at=datetime.now(UTC),
        )
    )


def record_bank_observation(
    factory: sessionmaker[Session],
    *,
    prepared: PreparedAttempt,
    observation: ProviderObservation | None,
    classification: BankClassification,
    not_found_grace_seconds: int = DEFAULT_NOT_FOUND_GRACE_SECONDS,
) -> None:
    with factory() as session, session.begin():
        payout = session.scalar(
            select(Payout).where(Payout.id == prepared.payout_id).with_for_update()
        )
        attempt = session.scalar(
            select(PayoutAttempt).where(PayoutAttempt.id == prepared.attempt_id).with_for_update()
        )
        if payout is None or attempt is None:
            raise RuntimeError("payout graph is missing")
        if attempt.status in {"SUCCEEDED", "FAILED"}:
            if classification.terminal and classification.succeeded != (
                attempt.status == "SUCCEEDED"
            ):
                # The money moved, or did not, against our record. Nothing here may change a
                # finished payout, so keep the bank's signed answer and tell the operator.
                _append_evidence(
                    session,
                    payout,
                    attempt,
                    lookup_only=prepared.lookup_only,
                    observation=observation,
                    classification=classification,
                )
                append_system_audit(
                    session,
                    organisation_id=payout.organisation_id,
                    environment_id=payout.environment_id,
                    action="BANK_EVIDENCE_CONTRADICTS_RESULT",
                    target_type="PAYOUT",
                    target_id=payout.public_id,
                    details={
                        "attemptNumber": attempt.attempt_number,
                        "recordedStatus": attempt.status,
                        "amount": payout.amount,
                    },
                )
                logger.error(
                    "bank answer contradicts finished payout attempt %s", attempt.public_id
                )
                operations_metrics().contradictions.labels("bank").inc()
            return
        if (
            classification.code == BANK_NOT_FOUND_CODE
            and attempt.last_sent_at is not None
            and datetime.now(UTC) - attempt.last_sent_at
            >= timedelta(seconds=not_found_grace_seconds)
        ):
            # ADR-011: the bank's signed not-found past the grace period proves the transfer
            # never happened, so the attempt fails and the reservation is released.
            classification = BankClassification(True, False, False, True, BANK_NOT_FOUND_CODE)
        _append_evidence(
            session,
            payout,
            attempt,
            lookup_only=prepared.lookup_only,
            observation=observation,
            classification=classification,
        )
        prior = payout.status
        beneficiary = session.get(Beneficiary, payout.beneficiary_id)
        if beneficiary is None:
            raise RuntimeError("payout beneficiary is missing")
        if classification.ambiguous:
            attempt.status = "AMBIGUOUS"
            attempt.review_reason = classification.code
            # A repeated ambiguous answer changes no column, so stamp the attempt explicitly:
            # run_payout_batch serves the oldest updated_at first, and an unstamped re-poll
            # would hold the front of the shared batch and starve every newer payout.
            # The stamp also sets when the next lookup is due (``_lookup_due``).
            attempt.updated_at = datetime.now(UTC)
            unchanged = (prior, payout.review_reason) == ("REQUIRES_REVIEW", classification.code)
            payout.status = "REQUIRES_REVIEW"
            payout.review_reason = classification.code
            if not unchanged:  # the lookup itself is in the attempt's evidence either way
                _history(
                    session,
                    payout,
                    attempt=attempt,
                    from_status=prior,
                    to_status="REQUIRES_REVIEW",
                    reason_code=classification.code or "BANK_AMBIGUOUS",
                    actor_type="RECOVERY_WORKER" if prepared.lookup_only else "PAYOUT_WORKER",
                )
        elif not classification.succeeded:
            attempt.status = "FAILED"
            attempt.failure_code = classification.code
            payout.status = "FAILED"
            payout.failure_code = classification.code
            payout.review_reason = None
            payout.completed_at = datetime.now(UTC)
            _reservation(
                session,
                payout,
                action="RELEASED",
                amount_delta=-payout.amount,
                reason_code="VERIFIED_BANK_FAILURE",
            )
            _history(
                session,
                payout,
                attempt=attempt,
                from_status=prior,
                to_status="FAILED",
                reason_code=classification.code or "BANK_DECLINED",
                actor_type="FINALIZER",
            )
        else:
            journal = post_journal(
                session,
                organisation_id=payout.organisation_id,
                environment_id=payout.environment_id,
                merchant_account_id=payout.merchant_account_id,
                provider_operation_id=None,
                journal_type="PAYOUT",
                reference_type="PAYOUT",
                reference_id=payout.id,
                entries=[
                    (
                        account(
                            session,
                            payout.organisation_id,
                            payout.environment_id,
                            "AVAILABLE_PAYABLE_LIABILITY",
                            merchant_account_id=payout.merchant_account_id,
                        ),
                        "DEBIT",
                        payout.amount,
                    ),
                    (
                        account(
                            session,
                            payout.organisation_id,
                            payout.environment_id,
                            "PAYOUT_CLEARING_ASSET",
                            merchant_account_id=payout.merchant_account_id,
                        ),
                        "CREDIT",
                        payout.amount,
                    ),
                ],
            )
            add_balance_transaction(
                session,
                organisation_id=payout.organisation_id,
                environment_id=payout.environment_id,
                merchant_account_id=payout.merchant_account_id,
                journal_id=journal.journal_id,
                transaction_type="PAYOUT",
                available_delta=-payout.amount,
                payout_clearing_delta=payout.amount,
            )
            _reservation(
                session,
                payout,
                action="CONSUMED",
                amount_delta=-payout.amount,
                reason_code="VERIFIED_BANK_SUCCESS",
            )
            attempt.status = "SUCCEEDED"
            payout.status = "SUCCEEDED"
            payout.review_reason = None
            payout.journal_id = journal.journal_id
            payout.completed_at = datetime.now(UTC)
            event_bytes = canonical_json_bytes(
                {
                    "amount": payout.amount,
                    "currency": payout.currency,
                    "eventId": f"evt_{payout.public_id}",
                    "payoutId": payout.public_id,
                    "type": "payout.succeeded.v1",
                }
            )
            session.add(
                PayoutEvent(
                    id=new_uuid(),
                    public_id=new_public_id("evt"),
                    organisation_id=payout.organisation_id,
                    environment_id=payout.environment_id,
                    payout_id=payout.id,
                    event_type="payout.succeeded.v1",
                    event_bytes=event_bytes,
                    event_sha256=hashlib.sha256(event_bytes).digest(),
                )
            )
            append_payout_event(session, payout=payout, occurred_at=payout.completed_at)
            _history(
                session,
                payout,
                attempt=attempt,
                from_status=prior,
                to_status="SUCCEEDED",
                reason_code="VERIFIED_BANK_SUCCESS",
                actor_type="FINALIZER",
            )
        _store_response(payout, 200, _payout_body(payout, beneficiary, attempt))


def dispatch_payout_attempt(
    factory: sessionmaker[Session],
    *,
    payout_public_id: str,
    bank_account_id: str,
    bank_signing_secret: str,
    transport: BankTransport,
    not_found_grace_seconds: int = DEFAULT_NOT_FOUND_GRACE_SECONDS,
) -> None:
    maybe_crash("payout.after_reservation")
    prepared = prepare_attempt_send(
        factory, payout_public_id=payout_public_id, bank_account_id=bank_account_id
    )
    if prepared.terminal:
        return
    maybe_crash("payout.after_prepare_send")
    observation = None
    with suppress(Exception):
        if prepared.lookup_only:
            observation = transport.lookup(
                account_id=bank_account_id, stable_key=prepared.stable_key
            )
        elif prepared.sent_at is not None and not send_window_passed(prepared.sent_at):
            observation = transport.mutate(prepared.request_bytes)
    maybe_crash("payout.after_bank_response")
    classification = _classify(
        observation,
        expected_request=prepared.request_bytes,
        signing_secret=bank_signing_secret,
    )
    record_bank_observation(
        factory,
        prepared=prepared,
        observation=observation,
        classification=classification,
        not_found_grace_seconds=not_found_grace_seconds,
    )


def list_payouts(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    limit: int = 500,
) -> list[Payout]:
    environment = _environment(session, principal, environment_public_id)
    return list(
        session.scalars(
            select(Payout)
            .where(
                Payout.organisation_id == principal.organisation_id,
                Payout.environment_id == environment.id,
            )
            # Newest first: the list is capped, so oldest first would hide every later payout.
            .order_by(Payout.created_at.desc(), Payout.id.desc())
            .limit(limit)
        )
    )


def list_beneficiaries(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    limit: int = 500,
) -> list[Beneficiary]:
    environment = _environment(session, principal, environment_public_id)
    return list(
        session.scalars(
            select(Beneficiary)
            .where(
                Beneficiary.organisation_id == principal.organisation_id,
                Beneficiary.environment_id == environment.id,
            )
            .order_by(Beneficiary.created_at.desc(), Beneficiary.id.desc())
            .limit(limit)
        )
    )


# A SENT attempt means a worker committed the send and then either is still talking to the bank
# or died. Bank calls time out in seconds, so an attempt SENT for longer than the grace period
# has lost its dispatcher; it is then recovered by a lookup only (never a second transfer).
SENT_RECOVERY_GRACE_SECONDS = 30
SENT_RECOVERY_LEASE_SECONDS = 30


def claim_stale_sent_attempts(
    factory: sessionmaker[Session],
    *,
    organisation_id: uuid.UUID | None = None,
    grace_seconds: int = SENT_RECOVERY_GRACE_SECONDS,
    lease_seconds: int = SENT_RECOVERY_LEASE_SECONDS,
    limit: int = 25,
) -> list[str]:
    """Lease SENT attempts whose send is older than the grace period; returns payout ids.

    ``payout_attempts`` has no lease columns (and recovery adds no migration), so the lease is
    the attempt's ``updated_at``: claiming stamps it, and an attempt is claimable only once both
    the send and the last stamp are older than their windows. Claim rows are taken
    ``FOR UPDATE SKIP LOCKED``, so concurrent sweeps never claim the same attempt; a sweep that
    dies simply lets the lease lapse. The lease only avoids duplicate lookups: correctness comes
    from ``record_bank_observation``, which re-locks the payout and attempt and ignores a
    terminal attempt, and from the recovery being lookup-only (``last_sent_at`` is set).
    """
    with factory() as session, session.begin():
        statement = (
            select(PayoutAttempt.id, Payout.public_id)
            .join(Payout, Payout.id == PayoutAttempt.payout_id)
            .where(
                PayoutAttempt.status == "SENT",
                PayoutAttempt.last_sent_at <= func.now() - timedelta(seconds=grace_seconds),
                PayoutAttempt.updated_at <= func.now() - timedelta(seconds=lease_seconds),
            )
            .order_by(PayoutAttempt.last_sent_at, PayoutAttempt.id)
            .limit(limit)
            .with_for_update(of=PayoutAttempt, skip_locked=True)
        )
        if organisation_id is not None:
            statement = statement.where(Payout.organisation_id == organisation_id)
        rows = session.execute(statement).all()
        if rows:
            session.execute(
                update(PayoutAttempt)
                .where(PayoutAttempt.id.in_([row[0] for row in rows]))
                .values(updated_at=func.now())
            )
        return [str(row[1]) for row in rows]


def _defer_failed_attempt(factory: sessionmaker[Session], payout_public_id: str) -> None:
    """Move a payout whose dispatch raised behind the others waiting in the shared batch."""
    with factory() as session, session.begin():
        session.execute(
            update(PayoutAttempt)
            .where(
                PayoutAttempt.payout_id == Payout.id,
                Payout.public_id == payout_public_id,
                PayoutAttempt.status.in_(("PREPARED", "AMBIGUOUS")),
            )
            .values(updated_at=func.now())
            .execution_options(synchronize_session=False)
        )


# The longest an unresolved attempt waits between two bank lookups.
MAX_LOOKUP_INTERVAL_SECONDS = 60


def _lookup_due(max_interval_seconds: int) -> ColumnElement[bool]:
    """Whether an AMBIGUOUS attempt has waited long enough since its latest lookup.

    The wait equals the time from the send to that lookup, so the gaps double from one second to
    ``max_interval_seconds``. ``updated_at`` holds the latest lookup, so no extra column is needed.
    """
    waited = func.greatest(
        PayoutAttempt.updated_at - PayoutAttempt.last_sent_at, timedelta(seconds=1)
    )
    interval = func.least(waited, timedelta(seconds=max_interval_seconds))
    return PayoutAttempt.updated_at + interval <= func.now()


# One worker tick's share for this batch, as for provider operations.
PAYOUT_TIME_BUDGET_SECONDS = 3.0


def run_payout_batch(
    factory: sessionmaker[Session],
    *,
    bank_account_id: str,
    bank_signing_secret: str,
    transport: BankTransport,
    limit: int = 25,
    organisation_id: uuid.UUID | None = None,
    sent_grace_seconds: int = SENT_RECOVERY_GRACE_SECONDS,
    sent_lease_seconds: int = SENT_RECOVERY_LEASE_SECONDS,
    not_found_grace_seconds: int = DEFAULT_NOT_FOUND_GRACE_SECONDS,
    max_lookup_interval_seconds: int = MAX_LOOKUP_INTERVAL_SECONDS,
    time_budget_seconds: float = PAYOUT_TIME_BUDGET_SECONDS,
) -> int:
    """Send or look up due payouts within the time budget; at least one is always attempted."""
    deadline = time.monotonic() + time_budget_seconds
    with factory() as session, session.begin():
        statement = (
            select(Payout.public_id)
            .join(PayoutAttempt, PayoutAttempt.payout_id == Payout.id)
            .where(
                or_(
                    PayoutAttempt.status == "PREPARED",
                    and_(
                        PayoutAttempt.status == "AMBIGUOUS",
                        _lookup_due(max_lookup_interval_seconds),
                    ),
                )
            )
            .order_by(PayoutAttempt.updated_at, PayoutAttempt.id)
            .limit(limit)
        )
        if organisation_id is not None:
            statement = statement.where(Payout.organisation_id == organisation_id)
        due = list(session.scalars(statement))

    def stale() -> Iterator[str]:
        # F2: a worker that died after the bank answered leaves the attempt SENT. Dispatching it
        # takes the lookup-only path (``prepare_attempt_send`` sees ``last_sent_at``), never a
        # resend. Claimed one at a time, so none waits under a lease that this batch cannot use.
        for _ in range(limit):
            claimed = claim_stale_sent_attempts(
                factory,
                organisation_id=organisation_id,
                grace_seconds=sent_grace_seconds,
                lease_seconds=sent_lease_seconds,
                limit=1,
            )
            if not claimed:
                return
            yield from claimed

    waiting = chain(stale(), due)
    attempted = failed = 0
    while (not attempted or time.monotonic() < deadline) and (payout_id := next(waiting, None)):
        attempted += 1
        # One payout's failure is that payout's alone. Uncontained, it would end the batch, and
        # the same payout would come first again on the next tick, blocking every merchant.
        try:
            dispatch_payout_attempt(
                factory,
                payout_public_id=payout_id,
                bank_account_id=bank_account_id,
                bank_signing_secret=bank_signing_secret,
                transport=transport,
                not_found_grace_seconds=not_found_grace_seconds,
            )
        except Exception:
            failed += 1
            logger.exception("payout dispatch failed for %s", payout_id)
            try:
                _defer_failed_attempt(factory, payout_id)
            except Exception:
                logger.exception("could not defer failed payout %s", payout_id)
    if attempted:
        operations_metrics().payouts.labels("attempted").inc(attempted)
    if failed:
        operations_metrics().payouts.labels("dispatch_failed").inc(failed)
    return attempted - failed
