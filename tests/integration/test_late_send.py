"""A sender that resumes long after recording its send must not send (ADR-011).

A process can be suspended between committing SENT and calling the provider or the bank. If it
sleeps past the not-found grace period, the poller has already recorded the operation as failed, so
a request that left now would charge a customer whose payment is failed, or pay twice.
"""

import json
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial

import psycopg
import pytest
from relaypay.contracts import EmptyCommand
from relaypay.errors import RelayPayError
from relaypay.idempotency import build_fingerprint
from relaypay.mock_bank.models import BankEffect
from relaypay.payouts import service as payouts
from relaypay.payouts.models import Payout, PayoutAttempt, PayoutAttemptEvidence
from relaypay.proof.invariants import check_invariants
from relaypay.proof.snapshot import capture_snapshot
from relaypay.provider_operations import service as operations
from relaypay.provider_operations.models import ProviderAttempt, ProviderOperation
from relaypay.provider_operations.recovery import run_recovery_batch
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from scripts.chaos.driver import BANK_ACCOUNT, BANK_SECRET, LocalBankTransport, bank_factory
from tests.support.db import database_error, relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider, Outcome, ProviderEffectRecord
from tests.support.operator_http import admin_client, console_user
from tests.support.snapshots import fake_provider_effects
from tests.support.world import (
    World,
    authorize,
    balances,
    build_world,
    capture,
    contradiction_count,
    create_payment,
    dispatch,
    fund_available,
    make_beneficiary,
    operation_status,
    paid_payment,
    payment_row,
    recover,
    refund,
    reported_contradictions,
    request_payout,
)

pytestmark = [pytest.mark.integration]

PAUSE = timedelta(minutes=11)  # longer than the default ten-minute grace period


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("late-send-tests", pool_size=8) as session_factory:
        yield session_factory


@pytest.fixture
def bank() -> Iterator[sessionmaker[Session]]:
    with bank_factory(pool_size=4) as session_factory:
        yield session_factory


def _dispatch_after_a_pause(
    factory: sessionmaker[Session],
    world: World,
    operation: str,
    provider: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Record the send, sleep past the grace period while the poller runs, then resume."""
    prepare = operations.prepare_first_send

    def prepare_then_sleep(*args, **kwargs):
        prepared = prepare(*args, **kwargs)
        with factory() as session, session.begin():
            session.execute(
                update(ProviderOperation)
                .where(ProviderOperation.id == prepared.operation_id)
                .values(
                    last_sent_at=ProviderOperation.last_sent_at - PAUSE,
                    next_lookup_at=func.now() - timedelta(seconds=1),
                )
            )
        run_recovery_batch(
            factory,
            provider_account_id=world.provider_account_id,
            provider_signing_secret=world.provider_signing_secret,
            transport=provider,
            organisation_id=world.organisation_id,
        )
        return replace(prepared, sent_at=prepared.sent_at - PAUSE)

    with monkeypatch.context() as patch:
        patch.setattr(operations, "prepare_first_send", prepare_then_sleep)
        dispatch(factory, world, operation, provider)


def _effects(provider: FakeProvider, kind: str) -> list[ProviderEffectRecord]:
    return [effect for effect in provider.effects.values() if effect.operation_kind == kind]


def test_a_capture_resumed_after_the_grace_period_never_charges_the_customer(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    world, provider = build_world(factory, label="late-capture"), FakeProvider()
    payment = create_payment(factory, world)
    authorize(factory, world, payment, provider)
    operation = capture(factory, world, payment)

    _dispatch_after_a_pause(factory, world, operation, provider, monkeypatch)

    assert operation_status(factory, world, operation) == "FAILED"
    assert payment_row(factory, world, payment).status == "failed"
    assert _effects(provider, "CAPTURE") == []


def test_a_refund_resumed_after_the_grace_period_is_not_paid_beside_its_replacement(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    world, provider = build_world(factory, label="late-refund"), FakeProvider()
    paid = paid_payment(factory, world, provider, amount=100_000)
    first = refund(factory, world, paid.payment_id, 100_000)
    _dispatch_after_a_pause(factory, world, first, provider, monkeypatch)

    second = refund(factory, world, paid.payment_id, 100_000, provider)

    assert operation_status(factory, world, second) == "SUCCEEDED"
    assert [effect.amount for effect in _effects(provider, "REFUND")] == [100_000]


def _payout(factory: sessionmaker[Session], world: World) -> str:
    fund_available(factory, world, FakeProvider(), 200_000)
    created = request_payout(factory, world, make_beneficiary(factory, world), 200_000)
    return str(json.loads(created.body)["id"])


def _send(
    factory: sessionmaker[Session], payout: str, transport: payouts.BankTransport, **options: int
) -> None:
    payouts.dispatch_payout_attempt(
        factory,
        payout_public_id=payout,
        bank_account_id=BANK_ACCOUNT,
        bank_signing_secret=BANK_SECRET,
        transport=transport,
        **options,
    )


def _retry(factory: sessionmaker[Session], world: World, payout: str) -> None:
    payouts.create_retry(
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


def _bank_payments(bank: sessionmaker[Session], payout: str) -> list[int]:
    with bank() as session, session.begin():
        return list(
            session.scalars(
                select(BankEffect.amount).where(
                    BankEffect.payout_reference == payout, BankEffect.outcome == "SUCCEEDED"
                )
            )
        )


def test_a_payout_resumed_after_the_grace_period_is_not_paid_beside_its_retry(
    factory: sessionmaker[Session],
    bank: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world, transport = build_world(factory, label="late-payout"), LocalBankTransport(bank)
    payout = _payout(factory, world)
    prepare = payouts.prepare_attempt_send

    def prepare_then_sleep(*args, **kwargs):
        prepared = prepare(*args, **kwargs)
        with factory() as session, session.begin():
            session.execute(
                update(PayoutAttempt)
                .where(PayoutAttempt.id == prepared.attempt_id)
                .values(
                    last_sent_at=PayoutAttempt.last_sent_at - PAUSE,
                    updated_at=PayoutAttempt.updated_at - PAUSE,
                )
            )
        monkeypatch.undo()  # the poller prepares its own lookup
        payouts.run_payout_batch(
            factory,
            bank_account_id=BANK_ACCOUNT,
            bank_signing_secret=BANK_SECRET,
            transport=transport,
            organisation_id=world.organisation_id,
        )
        return replace(prepared, sent_at=prepared.sent_at - PAUSE)

    monkeypatch.setattr(payouts, "prepare_attempt_send", prepare_then_sleep)
    _send(factory, payout, transport)
    _retry(factory, world, payout)
    _send(factory, payout, transport)

    assert _bank_payments(bank, payout) == [200_000]
    assert balances(factory, world).reserved == 0


class _AnswersAfter:
    """The bank pays, but something else happens before its answer is read."""

    def __init__(self, bank: LocalBankTransport, meanwhile: Callable[[], None]) -> None:
        self.bank, self.meanwhile = bank, meanwhile

    def mutate(self, request_bytes: bytes):
        answer = self.bank.mutate(request_bytes)
        self.meanwhile()
        return answer

    def lookup(self, *, account_id: str, stable_key: str):
        return self.bank.lookup(account_id=account_id, stable_key=stable_key)


def test_a_bank_payment_that_contradicts_a_failed_payout_is_kept_and_reported(
    factory: sessionmaker[Session], bank: sessionmaker[Session]
) -> None:
    """A bank that hides a transfer past the grace period makes RelayPay fail a paid payout."""
    world, transport = build_world(factory, label="late-bank-answer"), LocalBankTransport(bank)
    counted = contradiction_count("bank")
    payout = _payout(factory, world)

    class ForgetfulBank:
        def lookup(self, *, account_id: str, stable_key: str):
            return transport.lookup(account_id=account_id, stable_key=f"{stable_key}:unknown")

    def fail_meanwhile() -> None:
        with factory() as session, session.begin():
            attempt = session.scalar(
                select(PayoutAttempt)
                .join(Payout, Payout.id == PayoutAttempt.payout_id)
                .where(Payout.public_id == payout)
            )
            assert attempt is not None and attempt.request_bytes is not None
            prepared = payouts.PreparedAttempt(
                attempt.payout_id,
                attempt.id,
                attempt.stable_provider_key,
                attempt.request_bytes,
                lookup_only=True,
                terminal=False,
            )
        payouts.record_bank_observation(
            factory,
            prepared=prepared,
            observation=None,
            classification=payouts.BankClassification(
                False, False, True, True, payouts.BANK_NOT_FOUND_CODE
            ),
            not_found_grace_seconds=0,
        )

    _send(factory, payout, _AnswersAfter(transport, fail_meanwhile))

    with factory() as session, session.begin():
        status, last_evidence = session.execute(
            select(Payout.status, PayoutAttemptEvidence.classification)
            .join(PayoutAttempt, PayoutAttempt.payout_id == Payout.id)
            .join(
                PayoutAttemptEvidence, PayoutAttemptEvidence.payout_attempt_id == PayoutAttempt.id
            )
            .where(Payout.public_id == payout)
            .order_by(PayoutAttemptEvidence.sequence.desc())
            .limit(1)
        ).one()
    assert (status, last_evidence) == ("FAILED", "VERIFIED_SUCCESS")
    assert reported_contradictions(factory, world) == [("BANK_EVIDENCE_CONTRADICTS_RESULT", payout)]
    assert contradiction_count("bank") == counted + 1
    with pytest.raises(RelayPayError) as refused:
        _retry(factory, world, payout)  # would pay the beneficiary a second time
    assert refused.value.code == "PAYOUT_ALREADY_PAID"
    snapshot = capture_snapshot(
        factory, None, organisation_ids=[world.organisation_id], bank_factory=bank
    )
    assert "BANK_OUTCOME_MISMATCH" in {
        violation.code for violation in check_invariants(snapshot, quiesced=True)
    }


def _provider_forgets(factory: sessionmaker[Session], world: World, operation: str) -> None:
    """The grace period passes, and the poller reads a signed not-found and fails the operation."""
    with factory() as session, session.begin():
        session.execute(
            update(ProviderOperation)
            .where(ProviderOperation.public_id == operation)
            .values(
                last_sent_at=ProviderOperation.last_sent_at - PAUSE,
                next_lookup_at=func.now() - timedelta(seconds=1),
            )
        )
    run_recovery_batch(
        factory,
        provider_account_id=world.provider_account_id,
        provider_signing_secret=world.provider_signing_secret,
        transport=FakeProvider(),  # this one has never heard of the effect
        organisation_id=world.organisation_id,
    )
    assert operation_status(factory, world, operation) == "FAILED"


@dataclass(frozen=True, slots=True)
class _ProviderAnswersAfter:
    """The provider acts on the request; ``meanwhile`` happens before its answer is read."""

    provider: FakeProvider
    meanwhile: Callable[[], None]

    def mutate(self, request_bytes: bytes):
        answer = self.provider.mutate(request_bytes)
        self.meanwhile()
        return answer

    def lookup(self, *, account_id: str, stable_key: str):
        answer = self.provider.lookup(account_id=account_id, stable_key=stable_key)
        self.meanwhile()
        return answer


def test_a_refund_the_provider_signed_as_paid_is_not_paid_again(
    factory: sessionmaker[Session],
) -> None:
    world, provider = build_world(factory, label="late-refund-answer"), FakeProvider()
    paid = paid_payment(factory, world, provider, amount=100_000)
    first = refund(factory, world, paid.payment_id, 60_000)
    forgets = partial(_provider_forgets, factory, world, first)
    dispatch(factory, world, first, _ProviderAnswersAfter(provider, forgets))

    with pytest.raises(RelayPayError) as refused:
        refund(factory, world, paid.payment_id, 60_000)

    assert refused.value.code == "REFUND_AMOUNT_EXCEEDS_AVAILABLE"
    assert refused.value.details == {"availableAmount": 40_000, "currency": "INR"}


def test_a_lookup_that_contradicts_a_finished_operation_is_kept_and_reported(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="late-lookup-answer")
    provider = FakeProvider(default=Outcome.LOSE_RESPONSE)
    payment = create_payment(factory, world)
    operation = authorize(factory, world, payment, provider)
    forgets = partial(_provider_forgets, factory, world, operation)
    counted = contradiction_count("provider")

    # The merchant repeats its request, which looks the operation up.
    dispatch(factory, world, operation, _ProviderAnswersAfter(provider, forgets))
    make_beneficiary(factory, world)  # audited too, and no contradiction

    assert reported_contradictions(factory, world) == [
        ("PROVIDER_EVIDENCE_CONTRADICTS_RESULT", operation)
    ]
    assert contradiction_count("provider") == counted + 1
    with admin_client(console_user(factory, world, role="VIEWER")) as client:
        listed = client.get(
            f"/api/admin/v1/environments/{world.environment_public_id}/operations/contradictions"
        ).json()["data"]
    assert [(item["targetId"], item["details"]["paymentIntentId"]) for item in listed] == [
        (operation, payment)
    ]
    assert listed[0]["details"]["amount"] == 100_000
    with factory() as session, session.begin():
        kept = session.scalar(
            select(ProviderAttempt.classification)
            .join(ProviderOperation, ProviderOperation.id == ProviderAttempt.provider_operation_id)
            .where(ProviderOperation.public_id == operation)
            .order_by(ProviderAttempt.sequence.desc())
            .limit(1)
        )
    assert kept == "VERIFIED_SUCCESS"


def test_a_success_that_loses_the_race_to_finish_the_operation_is_reported(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    world, provider = build_world(factory, label="late-finalizer"), FakeProvider()
    operation = authorize(factory, world, create_payment(factory, world))
    apply = operations.apply_recorded_outcome

    def lose_the_race(*args, **kwargs) -> None:
        monkeypatch.undo()
        _provider_forgets(factory, world, operation)
        apply(*args, **kwargs)

    monkeypatch.setattr(operations, "apply_recorded_outcome", lose_the_race)
    dispatch(factory, world, operation, provider)

    assert reported_contradictions(factory, world) == [
        ("PROVIDER_EVIDENCE_CONTRADICTS_RESULT", operation)
    ]


@pytest.mark.parametrize(
    ("fault", "after_three_tries"),
    [
        (psycopg.errors.DeadlockDetected("deadlock"), ("PROCESSING", None, 0)),
        (psycopg.errors.CheckViolation("no"), ("REQUIRES_REVIEW", "APPLY_FAILURE", 3)),
    ],
)
def test_only_the_operation_s_own_failures_send_it_to_review(
    factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    fault: psycopg.Error,
    after_three_tries: tuple[str, str | None, int],
) -> None:
    """The answer is recorded each time; what fails is writing its consequences."""
    world, provider = build_world(factory, label="apply-failures"), FakeProvider()
    operation = authorize(factory, world, create_payment(factory, world))

    def finalize(*args: object, **kwargs: object) -> None:
        raise database_error(fault)

    monkeypatch.setattr(operations, "finalize_verified_attempt", finalize)
    dispatch(factory, world, operation, provider)
    for _ in range(2):
        recover(factory, world, operation, provider)

    with factory() as session, session.begin():
        state = session.execute(
            select(
                ProviderOperation.status,
                ProviderOperation.review_reason,
                ProviderOperation.apply_failure_count,
            ).where(ProviderOperation.public_id == operation)
        ).one()
    assert tuple(state) == after_three_tries


def test_a_provider_success_recorded_here_as_failed_breaks_an_invariant(
    factory: sessionmaker[Session],
) -> None:
    world, provider = build_world(factory, label="late-invariant"), FakeProvider()
    operation = authorize(factory, world, create_payment(factory, world))
    forgets = partial(_provider_forgets, factory, world, operation)

    dispatch(factory, world, operation, _ProviderAnswersAfter(provider, forgets))

    assert operation_status(factory, world, operation) == "FAILED"
    assert reported_contradictions(factory, world) == [
        ("PROVIDER_EVIDENCE_CONTRADICTS_RESULT", operation)
    ]
    snapshot = capture_snapshot(
        factory,
        None,
        organisation_ids=[world.organisation_id],
        extra_provider_effects=fake_provider_effects(provider),
    )
    assert [violation.code for violation in check_invariants(snapshot, quiesced=True)] == [
        "PROVIDER_OUTCOME_MISMATCH"
    ]
