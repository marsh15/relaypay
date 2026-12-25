import hashlib
import hmac
import json
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from pydantic import BaseModel
from relaypay.contracts import EmptyCommand
from relaypay.database import build_engine, build_session_factory
from relaypay.errors import RelayPayError
from relaypay.idempotency import (
    Fingerprint,
    build_fingerprint,
    canonical_json_bytes,
    digest_secret,
)
from relaypay.merchant_balances.service import (
    create_merchant_account,
    derive_balances,
    list_admin_merchant_accounts,
)
from relaypay.mock_bank.models import BankAccount, BankEffect
from relaypay.mock_bank.service import (
    apply_transfer,
    configure_fault,
    lookup_transfer,
    parse_command,
)
from relaypay.payments.models import Capture, PaymentIntent
from relaypay.payouts import service as payout_service
from relaypay.payouts.models import (
    Payout,
    PayoutAttempt,
    PayoutAttemptEvidence,
    PayoutEvent,
    PayoutHistory,
    PayoutReservationHistory,
)
from relaypay.payouts.service import (
    create_beneficiary,
    create_payout,
    create_retry,
    dispatch_payout_attempt,
    list_beneficiaries,
    list_payouts,
)
from relaypay.provider_operations.service_types import ProviderObservation
from sqlalchemy import event, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from tests.integration.test_m3_merchant_balances import (
    _default_merchant,
    _identity,
    _settle,
    _successful_capture,
)
from tests.support import world as proof_world
from tests.support.db import bank_database_url, relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.overlap import overlapping
from tests.support.world import (
    balances,
    build_world,
    fund_available,
    make_beneficiary,
    paid_payment,
    refund,
    request_payout,
    settle,
)

pytestmark = [pytest.mark.integration, pytest.mark.concurrency]

BANK_DATABASE_URL = bank_database_url()
BANK_ACCOUNT = "bank_m4_test"
BANK_SECRET = "m4-synthetic-bank-secret"


class PayoutBody(BaseModel):
    merchant_account_id: str
    beneficiary_id: str
    amount: int


class LocalBankTransport:
    def __init__(self, factory: sessionmaker[Session]) -> None:
        self.factory = factory

    def mutate(self, request_bytes: bytes) -> ProviderObservation:
        reply = apply_transfer(
            self.factory,
            command=parse_command(request_bytes),
            signing_secret=BANK_SECRET,
        )
        return ProviderObservation(reply.status_code, reply.body, reply.headers)

    def lookup(self, *, account_id: str, stable_key: str) -> ProviderObservation:
        reply = lookup_transfer(
            self.factory,
            account_public_id=account_id,
            stable_key=stable_key,
            signing_secret=BANK_SECRET,
        )
        return ProviderObservation(reply.status_code, reply.body, reply.headers)


def _fingerprint(environment_id: str, body: PayoutBody) -> Fingerprint:
    return build_fingerprint(
        api_version="admin-v1",
        method="POST",
        route_template="/environments/{environment_id}/payouts",
        path_params={"environment_id": environment_id},
        body=body,
    )


def test_lost_response_is_lookup_only_and_consumes_one_reservation() -> None:
    engine, principal, environment = _identity()
    factory = build_session_factory(engine)
    bank_engine = build_engine(BANK_DATABASE_URL, application_name="m4-payout-bank-test")
    bank_factory = sessionmaker(bind=bank_engine, expire_on_commit=False, autobegin=False)
    try:
        _successful_capture(factory, principal, environment, 100_000)
        merchant = _default_merchant(factory, principal, environment)
        assert _settle(factory, principal, environment, merchant) == 100_000
        with factory() as session, session.begin():
            beneficiary = create_beneficiary(
                session,
                principal=principal,
                environment_public_id=environment.public_id,
                reference=f"m4-{uuid.uuid4().hex}",
                display_name="Synthetic beneficiary",
                bank_account_reference=f"synthetic-bank-{uuid.uuid4().hex}",
            )
        body = PayoutBody(
            merchant_account_id=merchant.public_id,
            beneficiary_id=beneficiary.public_id,
            amount=60_000,
        )
        created = create_payout(
            factory,
            principal=principal,
            environment_public_id=environment.public_id,
            merchant_public_id=merchant.public_id,
            beneficiary_public_id=beneficiary.public_id,
            amount=body.amount,
            idempotency_key=f"m4-{uuid.uuid4().hex}",
            fingerprint=_fingerprint(environment.public_id, body),
            key_pepper="m4-test-pepper",
        )
        payout_id = json.loads(created.body)["id"]
        stable_key = f"payout:{payout_id}:attempt:1"

        with bank_factory() as session, session.begin():
            if (
                session.scalar(select(BankAccount).where(BankAccount.public_id == BANK_ACCOUNT))
                is None
            ):
                session.add(
                    BankAccount(
                        public_id=BANK_ACCOUNT,
                        name="M4 synthetic account",
                        signing_secret_digest=hashlib.sha256(BANK_SECRET.encode()).digest(),
                    )
                )
        configure_fault(
            bank_factory,
            account_public_id=BANK_ACCOUNT,
            stable_key=stable_key,
            fault_type="LOSE_RESPONSE",
        )
        transport = LocalBankTransport(bank_factory)
        dispatch_payout_attempt(
            factory,
            payout_public_id=payout_id,
            bank_account_id=BANK_ACCOUNT,
            bank_signing_secret=BANK_SECRET,
            transport=transport,
        )
        with factory() as session, session.begin():
            payout = session.scalar(select(Payout).where(Payout.public_id == payout_id))
            current_merchant = session.get(type(merchant), merchant.id)
            assert payout is not None and current_merchant is not None
            assert payout.status == "REQUIRES_REVIEW"
            balances = derive_balances(session, current_merchant)
            assert (balances.available, balances.reserved, balances.payout_eligible) == (
                100_000,
                60_000,
                40_000,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(
                pool.map(
                    lambda _: dispatch_payout_attempt(
                        factory,
                        payout_public_id=payout_id,
                        bank_account_id=BANK_ACCOUNT,
                        bank_signing_secret=BANK_SECRET,
                        transport=transport,
                    ),
                    range(2),
                )
            )

        with factory() as session, session.begin():
            payout = session.scalar(select(Payout).where(Payout.public_id == payout_id))
            current_merchant = session.get(type(merchant), merchant.id)
            assert payout is not None and current_merchant is not None
            assert payout.status == "SUCCEEDED"
            balances = derive_balances(session, current_merchant)
            assert (balances.available, balances.reserved) == (40_000, 0)
            attempt = session.scalar(
                select(PayoutAttempt).where(PayoutAttempt.payout_id == payout.id)
            )
            assert attempt is not None and attempt.attempt_number == 1
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(PayoutEvent)
                    .where(PayoutEvent.payout_id == payout.id)
                )
                == 1
            )
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(PayoutAttemptEvidence)
                    .where(
                        PayoutAttemptEvidence.payout_attempt_id == attempt.id,
                        PayoutAttemptEvidence.evidence_kind == "MUTATION_SEND",
                    )
                )
                == 1
            )
            assert (
                session.scalar(
                    select(func.sum(PayoutReservationHistory.amount_delta)).where(
                        PayoutReservationHistory.payout_id == payout.id
                    )
                )
                == 0
            )
        with bank_factory() as session, session.begin():
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(BankEffect)
                    .where(BankEffect.stable_key == stable_key)
                )
                == 1
            )
    finally:
        bank_engine.dispose()
        engine.dispose()


def test_payout_cannot_reserve_more_than_available() -> None:
    engine, principal, environment = _identity()
    factory = build_session_factory(engine)
    try:
        _successful_capture(factory, principal, environment, 50_000)
        merchant = _default_merchant(factory, principal, environment)
        _settle(factory, principal, environment, merchant)
        with factory() as session, session.begin():
            beneficiary = create_beneficiary(
                session,
                principal=principal,
                environment_public_id=environment.public_id,
                reference=f"m4-limit-{uuid.uuid4().hex}",
                display_name="Synthetic limit beneficiary",
                bank_account_reference=f"synthetic-limit-{uuid.uuid4().hex}",
            )
        body = PayoutBody(
            merchant_account_id=merchant.public_id,
            beneficiary_id=beneficiary.public_id,
            amount=40_000,
        )

        def reserve(key: str) -> str:
            try:
                create_payout(
                    factory,
                    principal=principal,
                    environment_public_id=environment.public_id,
                    merchant_public_id=merchant.public_id,
                    beneficiary_public_id=beneficiary.public_id,
                    amount=40_000,
                    idempotency_key=key,
                    fingerprint=_fingerprint(environment.public_id, body),
                    key_pepper="m4-concurrency-pepper",
                )
                return "created"
            except RelayPayError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(reserve, [uuid.uuid4().hex, uuid.uuid4().hex]))
        assert sorted(outcomes) == ["INSUFFICIENT_PAYOUT_BALANCE", "created"]
    finally:
        engine.dispose()


def test_verified_decline_releases_and_explicit_retry_is_numbered() -> None:
    engine, principal, environment = _identity()
    factory = build_session_factory(engine)
    bank_engine = build_engine(BANK_DATABASE_URL, application_name="m4-payout-retry-test")
    bank_factory = sessionmaker(bind=bank_engine, expire_on_commit=False, autobegin=False)
    try:
        _successful_capture(factory, principal, environment, 75_000)
        merchant = _default_merchant(factory, principal, environment)
        _settle(factory, principal, environment, merchant)
        with factory() as session, session.begin():
            beneficiary = create_beneficiary(
                session,
                principal=principal,
                environment_public_id=environment.public_id,
                reference=f"m4-retry-{uuid.uuid4().hex}",
                display_name="Synthetic retry beneficiary",
                bank_account_reference=f"synthetic-retry-{uuid.uuid4().hex}",
            )
        body = PayoutBody(
            merchant_account_id=merchant.public_id,
            beneficiary_id=beneficiary.public_id,
            amount=25_000,
        )
        created = create_payout(
            factory,
            principal=principal,
            environment_public_id=environment.public_id,
            merchant_public_id=merchant.public_id,
            beneficiary_public_id=beneficiary.public_id,
            amount=body.amount,
            idempotency_key=uuid.uuid4().hex,
            fingerprint=_fingerprint(environment.public_id, body),
            key_pepper="m4-retry-pepper",
        )
        payout_id = json.loads(created.body)["id"]
        with bank_factory() as session, session.begin():
            if (
                session.scalar(select(BankAccount).where(BankAccount.public_id == BANK_ACCOUNT))
                is None
            ):
                session.add(
                    BankAccount(
                        public_id=BANK_ACCOUNT,
                        name="M4 synthetic account",
                        signing_secret_digest=hashlib.sha256(BANK_SECRET.encode()).digest(),
                    )
                )
        configure_fault(
            bank_factory,
            account_public_id=BANK_ACCOUNT,
            stable_key=f"payout:{payout_id}:attempt:1",
            fault_type="DECLINE",
        )
        transport = LocalBankTransport(bank_factory)
        dispatch_payout_attempt(
            factory,
            payout_public_id=payout_id,
            bank_account_id=BANK_ACCOUNT,
            bank_signing_secret=BANK_SECRET,
            transport=transport,
        )
        retry_fingerprint = build_fingerprint(
            api_version="admin-v1",
            method="POST",
            route_template="/environments/{environment_id}/payouts/{payout_id}/attempts",
            path_params={"environment_id": environment.public_id, "payout_id": payout_id},
            body=EmptyCommand(),
        )
        retry = create_retry(
            factory,
            principal=principal,
            environment_public_id=environment.public_id,
            payout_public_id=payout_id,
            idempotency_key=uuid.uuid4().hex,
            fingerprint=retry_fingerprint,
            key_pepper="m4-retry-pepper",
        )
        assert json.loads(retry.body)["attemptNumber"] == 2
        dispatch_payout_attempt(
            factory,
            payout_public_id=payout_id,
            bank_account_id=BANK_ACCOUNT,
            bank_signing_secret=BANK_SECRET,
            transport=transport,
        )
        with factory() as session, session.begin():
            payout = session.scalar(select(Payout).where(Payout.public_id == payout_id))
            assert payout is not None and payout.status == "SUCCEEDED"
            attempts = list(
                session.scalars(
                    select(PayoutAttempt)
                    .where(PayoutAttempt.payout_id == payout.id)
                    .order_by(PayoutAttempt.attempt_number)
                )
            )
            assert [(item.attempt_number, item.status) for item in attempts] == [
                (1, "FAILED"),
                (2, "SUCCEEDED"),
            ]
            history = list(
                session.scalars(
                    select(PayoutHistory)
                    .where(PayoutHistory.payout_id == payout.id)
                    .order_by(PayoutHistory.created_at, PayoutHistory.id)
                )
            )
            assert [item.reason_code for item in history] == [
                "PAYOUT_CREATED",
                "BENEFICIARY_REJECTED",
                "ADMIN_RETRY",
                "VERIFIED_BANK_SUCCESS",
            ]
            assert (
                session.scalar(
                    select(func.sum(PayoutReservationHistory.amount_delta)).where(
                        PayoutReservationHistory.payout_id == payout.id
                    )
                )
                == 0
            )
    finally:
        bank_engine.dispose()
        engine.dispose()


def test_concurrent_refunds_and_payout_reservation_never_breach_reserved_or_zero() -> None:
    """Two refunds race a payout reservation on one merchant.

    All three take the merchant-account lock, so whichever order they run in, AVAILABLE never
    drops below what is reserved (or below zero) and the refunds net out against settlement.
    """
    require_postgres()
    amount = 100_000
    with relaypay_factory("m4-refund-vs-reservation-tests") as factory:
        world = build_world(factory, label="m4-refund-vs-reservation")
        provider = FakeProvider()
        payments = [paid_payment(factory, world, provider, amount=amount) for _ in range(2)]
        assert settle(factory, world) == 2 * amount
        beneficiary = make_beneficiary(factory, world)
        barrier = threading.Barrier(3)

        def refund_payment(payment_id: str) -> None:
            barrier.wait()
            refund(factory, world, payment_id, amount, provider)

        def reserve_payout() -> bool:
            barrier.wait()
            try:
                request_payout(factory, world, beneficiary, amount)
            except RelayPayError as error:
                assert error.code == "INSUFFICIENT_PAYOUT_BALANCE"
                return False
            return True

        with ThreadPoolExecutor(max_workers=3) as pool:
            refunds = [pool.submit(refund_payment, payment.payment_id) for payment in payments]
            reservation = pool.submit(reserve_payout)
            for future in refunds:
                future.result()
            reserved = reservation.result()

        after = proof_world.balances(factory, world)
        assert after.available >= 0
        assert after.available >= after.reserved
        assert after.reserved == (amount if reserved else 0)
        # Settled 200000 and refunded 200000: AVAILABLE net of the receivable is exactly zero.
        assert after.available == after.receivable
        if reserved:
            assert (after.available, after.receivable) == (amount, amount)


def test_one_retry_key_on_two_failed_payouts_and_a_duplicate_beneficiary_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both used to surface the database's unique violation as a server error."""
    engine, principal, environment = _identity()
    factory = build_session_factory(engine)
    try:
        _successful_capture(factory, principal, environment, 50_000)
        merchant = _default_merchant(factory, principal, environment)
        _settle(factory, principal, environment, merchant)

        def beneficiary(reference: str) -> str:
            with factory() as session, session.begin():
                return create_beneficiary(
                    session,
                    principal=principal,
                    environment_public_id=environment.public_id,
                    reference=reference,
                    display_name="Synthetic beneficiary",
                    bank_account_reference=f"synthetic-{uuid.uuid4().hex}",
                ).public_id

        reference = f"m4-duplicate-{uuid.uuid4().hex}"
        beneficiary_id = beneficiary(reference)
        with pytest.raises(RelayPayError) as duplicate:
            beneficiary(reference)
        assert duplicate.value.code == "BENEFICIARY_REFERENCE_CONFLICT"

        payouts = []
        for _ in range(2):
            body = PayoutBody(
                merchant_account_id=merchant.public_id, beneficiary_id=beneficiary_id, amount=10_000
            )
            created = create_payout(
                factory,
                principal=principal,
                environment_public_id=environment.public_id,
                merchant_public_id=merchant.public_id,
                beneficiary_public_id=beneficiary_id,
                amount=body.amount,
                idempotency_key=uuid.uuid4().hex,
                fingerprint=_fingerprint(environment.public_id, body),
                key_pepper="m4-retry-pepper",
            )
            payouts.append(json.loads(created.body)["id"])
        with factory() as session, session.begin():
            failed = select(Payout.id).where(Payout.public_id.in_(payouts))
            session.execute(
                update(PayoutAttempt)
                .where(PayoutAttempt.payout_id.in_(failed))
                .values(status="FAILED", failure_code="BENEFICIARY_REJECTED")
            )
            session.execute(
                update(Payout)
                .where(Payout.public_id.in_(payouts))
                .values(status="FAILED", failure_code="BENEFICIARY_REJECTED")
            )

        # Hold both requests after their last replay check, so neither sees the other's key.
        checked = threading.Barrier(2, timeout=10)
        calls = threading.local()
        real = payout_service._retry_replay

        def held(*args: Any) -> Any:
            result = real(*args)
            calls.count = getattr(calls, "count", 0) + 1
            if calls.count == 2:
                checked.wait()
            return result

        monkeypatch.setattr(payout_service, "_retry_replay", held)
        key = uuid.uuid4().hex

        def retry(payout_id: str) -> str:
            try:
                create_retry(
                    factory,
                    principal=principal,
                    environment_public_id=environment.public_id,
                    payout_public_id=payout_id,
                    idempotency_key=key,
                    fingerprint=build_fingerprint(
                        api_version="admin-v1",
                        method="POST",
                        route_template="/environments/{environment_id}/payouts/{payout_id}/attempts",
                        path_params={
                            "environment_id": environment.public_id,
                            "payout_id": payout_id,
                        },
                        body=EmptyCommand(),
                    ),
                    key_pepper="m4-retry-pepper",
                )
                return "CREATED"
            except RelayPayError as error:
                return error.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = sorted(pool.map(retry, payouts))
        assert outcomes == ["CREATED", "IDEMPOTENCY_KEY_REUSED"]
    finally:
        engine.dispose()


def test_a_duplicate_payout_request_that_waited_for_the_first_is_replayed() -> None:
    """Both spend the whole balance under one key; the second used to be told it was too little."""
    require_postgres()
    application_name = "m4-duplicate-payout"
    with relaypay_factory(application_name) as factory:
        world = build_world(factory, label=application_name)
        fund_available(factory, world, FakeProvider(), 100_000)
        beneficiary = make_beneficiary(factory, world)
        key = f"payout-{uuid.uuid4().hex}"
        first: list[payout_service.CommandResult] = []

        def reserve(session: Session) -> None:
            # The first request, held open between its reservation and its commit.
            first.append(
                payout_service._create_payout_transaction(
                    session,
                    principal=world.admin_principal,
                    environment_public_id=world.environment_public_id,
                    merchant_public_id=world.merchant_public_id,
                    beneficiary_public_id=beneficiary,
                    amount=100_000,
                    key_digest=digest_secret(key, world.key_pepper),
                    fingerprint=_fingerprint(
                        world.environment_public_id,
                        PayoutBody(
                            merchant_account_id=world.merchant_public_id,
                            beneficiary_id=beneficiary,
                            amount=100_000,
                        ),
                    ),
                )
            )

        second = overlapping(
            factory,
            application_name,
            reserve,
            lambda: request_payout(factory, world, beneficiary, 100_000, key=key),
        )

    assert second.replayed
    assert (second.status_code, second.body) == (first[0].status_code, first[0].body)


def test_capped_payout_lists_keep_the_newest_records() -> None:
    """Oldest first, a full list never showed another new payout, beneficiary or account."""
    require_postgres()
    with relaypay_factory("m4-newest-first") as factory:
        world = build_world(factory, label="m4-newest-first")
        fund_available(factory, world, FakeProvider(), 100_000)
        beneficiaries = [make_beneficiary(factory, world) for _ in range(3)]
        payouts = [
            json.loads(request_payout(factory, world, beneficiaries[0], 1_000).body)["id"]
            for _ in range(3)
        ]
        accounts = []
        for number in range(3):
            with factory() as session, session.begin():
                account = create_merchant_account(
                    session,
                    organisation_id=world.organisation_id,
                    environment_id=world.environment_id,
                    reference=f"account-{number}",
                    name=f"Synthetic account {number}",
                    is_default=False,
                )
                accounts.append(account.public_id)
        scope: dict[str, Any] = {
            "principal": world.admin_principal,
            "environment_public_id": world.environment_public_id,
            "limit": 2,
        }
        with factory() as session, session.begin():
            assert [item.public_id for item in list_payouts(session, **scope)] == payouts[:0:-1]
            assert [
                item.public_id for item in list_beneficiaries(session, **scope)
            ] == beneficiaries[:0:-1]
            # The default account stays first: callers without a choice of account use it.
            assert [item.public_id for item in list_admin_merchant_accounts(session, **scope)] == [
                world.merchant_public_id,
                accounts[-1],
            ]


class SigningBank:
    """A bank that signs whatever answer the test makes from the transfer it was sent."""

    def __init__(self, answer: Callable[[dict[str, Any]], object]) -> None:
        self.answer = answer
        self.request: dict[str, Any] = {}

    def mutate(self, request_bytes: bytes) -> ProviderObservation:
        self.request = json.loads(request_bytes)
        return self.lookup(account_id=BANK_ACCOUNT, stable_key=self.request["stableKey"])

    def lookup(self, *, account_id: str, stable_key: str) -> ProviderObservation:
        body = canonical_json_bytes(self.answer(self.request))
        signature = hmac.new(BANK_SECRET.encode(), body, hashlib.sha256).hexdigest()
        return ProviderObservation(200, body, {"X-Bank-Signature": signature})


def _send(factory: sessionmaker[Session], payout: str, bank: SigningBank) -> None:
    dispatch_payout_attempt(
        factory,
        payout_public_id=payout,
        bank_account_id=BANK_ACCOUNT,
        bank_signing_secret=BANK_SECRET,
        transport=bank,
    )


def test_signed_bank_answers_that_cannot_be_used_as_they_are_never_block_the_payout() -> None:
    require_postgres()
    with relaypay_factory("m4-odd-answers") as factory:
        world = build_world(factory, label="m4-odd-answers")
        fund_available(factory, world, FakeProvider(), 100_000)
        created = request_payout(factory, world, make_beneficiary(factory, world), 100_000)
        payout = json.loads(created.body)["id"]
        bank = SigningBank(lambda request: ["not", "an", "object"])

        _send(factory, payout, bank)
        with factory() as session, session.begin():
            row = session.scalar(select(Payout).where(Payout.public_id == payout))
            assert row is not None
            assert (row.status, row.review_reason) == ("REQUIRES_REVIEW", "BANK_RESPONSE_INVALID")

        bank.answer = lambda request: (
            request | {"outcome": "DECLINED", "declineCode": "BENEFICIARY_REJECTED" * 9}
        )
        _send(factory, payout, bank)
        with factory() as session, session.begin():
            row = session.scalar(select(Payout).where(Payout.public_id == payout))
            assert row is not None
            assert (row.status, row.failure_code) == (
                "FAILED",
                ("BENEFICIARY_REJECTED" * 9)[:64],
            )


def test_repeating_the_payout_request_during_a_retry_shows_the_retry() -> None:
    """It used to answer FAILED, as if nothing were being paid."""
    require_postgres()
    with relaypay_factory("m4-replay-in-retry") as factory:
        world = build_world(factory, label="m4-replay-in-retry")
        fund_available(factory, world, FakeProvider(), 100_000)
        beneficiary, key = make_beneficiary(factory, world), f"payout-{uuid.uuid4().hex}"
        payout = json.loads(request_payout(factory, world, beneficiary, 100_000, key=key).body)[
            "id"
        ]
        _send(
            factory,
            payout,
            SigningBank(lambda request: request | {"outcome": "DECLINED", "declineCode": "NO"}),
        )
        create_retry(
            factory,
            principal=world.admin_principal,
            environment_public_id=world.environment_public_id,
            payout_public_id=payout,
            idempotency_key=f"retry-{uuid.uuid4().hex}",
            fingerprint=build_fingerprint(
                api_version="admin-v1",
                method="POST",
                route_template="/environments/{environment_id}/payouts/{payout_id}/attempts",
                path_params={"environment_id": world.environment_public_id, "payout_id": payout},
                body=EmptyCommand(),
            ),
            key_pepper=world.key_pepper,
        )

        repeated = request_payout(factory, world, beneficiary, 100_000, key=key)

        answer = json.loads(repeated.body)
        assert (repeated.status_code, repeated.replayed) == (202, True)
        assert (answer["status"], answer["attemptNumber"], answer["failureCode"]) == (
            "PROCESSING",
            2,
            None,
        )
        with factory() as session, session.begin():
            steps = session.execute(
                select(PayoutHistory.to_status)
                .join(Payout, Payout.id == PayoutHistory.payout_id)
                .where(Payout.public_id == payout)
                .order_by(PayoutHistory.created_at)
            ).scalars()
            assert list(steps) == ["PROCESSING", "FAILED", "PROCESSING"]


def test_settlement_moves_what_refunds_left_even_while_another_refund_is_being_created() -> None:
    """A capture whose refund was being created used to be left out without a word."""
    require_postgres()
    with relaypay_factory("m4-settle-beside-refund") as factory:
        world, provider = build_world(factory, label="m4-settle-beside-refund"), FakeProvider()
        partly = paid_payment(factory, world, provider, amount=100_000)
        refund(factory, world, partly.payment_id, 30_000, provider)
        fully = paid_payment(factory, world, provider, amount=40_000)
        refund(factory, world, fully.payment_id, 40_000, provider)
        busy = paid_payment(factory, world, provider, amount=50_000)

        with factory() as session, session.begin():
            # The lock a new refund row takes on its capture until its transaction ends.
            session.execute(
                select(Capture.id)
                .join(PaymentIntent, PaymentIntent.id == Capture.payment_intent_id)
                .where(PaymentIntent.public_id == busy.payment_id)
                .with_for_update(read=True, key_share=True, of=Capture)
            )
            assert settle(factory, world) == 70_000 + 50_000

        assert (balances(factory, world).pending, balances(factory, world).available) == (
            0,
            120_000,
        )


def _subquery_runs(node: dict[str, Any]) -> int:
    own = node["Actual Loops"] if node.get("Parent Relationship") == "SubPlan" else 0
    return own + sum(_subquery_runs(child) for child in node.get("Plans", []))


def test_a_settlement_does_not_sum_refunds_of_captures_already_settled() -> None:
    """It holds the merchant's row lock, so its work must not grow with settled history."""
    require_postgres()
    with relaypay_factory("m4-settlement-work") as factory:
        world, provider = build_world(factory, label="m4-settlement-work"), FakeProvider()
        for _ in range(3):
            paid_payment(factory, world, provider, amount=10_000)
        queries: list[tuple[str, Any]] = []

        @event.listens_for(factory.kw["bind"], "before_cursor_execute")
        def remember(_connection, _cursor, statement, parameters, _context, _many) -> None:
            if "FOR NO KEY UPDATE OF captures" in statement:
                queries.append((statement, parameters))

        assert settle(factory, world) == 30_000

        [(statement, parameters)] = queries
        with factory() as session, session.begin():
            [plan] = (
                session.connection()
                .exec_driver_sql(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", parameters)
                .scalar_one()
            )
        assert _subquery_runs(plan["Plan"]) == 0
