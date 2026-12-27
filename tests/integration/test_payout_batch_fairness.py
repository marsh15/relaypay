"""Payout attempts the bank keeps answering ambiguously must not starve newer payouts.

run_payout_batch takes the oldest PREPARED or AMBIGUOUS attempts first. A repeated ambiguous
answer changes no column, so before the fix those attempts kept their old ``updated_at`` and
filled every batch, and a newly prepared payout was never sent.
"""

import json
from collections.abc import Iterator
from datetime import timedelta

import pytest
from relaypay.payouts.models import Payout, PayoutAttempt, PayoutAttemptEvidence, PayoutHistory
from relaypay.payouts.service import run_payout_batch
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from scripts.chaos.driver import BANK_ACCOUNT, BANK_SECRET
from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.world import build_world, fund_available, make_beneficiary, request_payout

pytestmark = [pytest.mark.integration]


class UnreachableBank:
    """Every call fails in transport, which the dispatcher records as ambiguous."""

    def mutate(self, request_bytes: bytes) -> object:
        raise ConnectionError("bank unreachable")

    def lookup(self, *, account_id: str, stable_key: str) -> object:
        raise ConnectionError("bank unreachable")


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("payout-batch-fairness-tests", pool_size=6) as session_factory:
        yield session_factory


def _payout(factory: sessionmaker[Session], world: object, beneficiary: str) -> str:
    created = request_payout(factory, world, beneficiary, 1_000)  # type: ignore[arg-type]
    return str(json.loads(created.body)["id"])


def _attempt_status(factory: sessionmaker[Session], payout_public_id: str) -> str:
    with factory() as session, session.begin():
        status = session.scalar(
            select(PayoutAttempt.status)
            .join(Payout, PayoutAttempt.payout_id == Payout.id)
            .where(Payout.public_id == payout_public_id)
        )
        assert status is not None
        return status


def test_repeated_ambiguous_attempts_do_not_starve_a_newer_payout(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="payout-fairness")
    fund_available(factory, world, FakeProvider(), 100_000)
    beneficiary = make_beneficiary(factory, world)
    bank = UnreachableBank()

    def batch() -> int:
        return run_payout_batch(
            factory,
            bank_account_id=BANK_ACCOUNT,
            bank_signing_secret=BANK_SECRET,
            transport=bank,  # type: ignore[arg-type]
            limit=2,
            organisation_id=world.organisation_id,
            max_lookup_interval_seconds=0,  # both stay due, so only the ordering can help
        )

    stuck = [_payout(factory, world, beneficiary) for _ in range(2)]
    assert batch() == 2
    assert [_attempt_status(factory, payout) for payout in stuck] == ["AMBIGUOUS", "AMBIGUOUS"]

    newer = _payout(factory, world, beneficiary)
    assert _attempt_status(factory, newer) == "PREPARED"
    batch()  # re-polls the two ambiguous attempts, which now move behind the newer payout
    batch()

    assert _attempt_status(factory, newer) == "AMBIGUOUS"  # it was sent at least once


def test_a_payout_whose_dispatch_raises_does_not_block_the_others(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before the fix the error ended the batch, and the same payout came first every tick."""
    from relaypay.payouts import service

    world = build_world(factory, label="payout-poison")
    fund_available(factory, world, FakeProvider(), 100_000)
    beneficiary = make_beneficiary(factory, world)
    poisoned = _payout(factory, world, beneficiary)
    healthy = _payout(factory, world, beneficiary)
    real_dispatch = service.dispatch_payout_attempt

    def dispatch(*args: object, **kwargs: object) -> object:
        if kwargs["payout_public_id"] == poisoned:
            raise RuntimeError("unreadable payout evidence")
        return real_dispatch(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(service, "dispatch_payout_attempt", dispatch)

    def batch() -> int:
        return run_payout_batch(
            factory,
            bank_account_id=BANK_ACCOUNT,
            bank_signing_secret=BANK_SECRET,
            transport=UnreachableBank(),  # type: ignore[arg-type]
            limit=1,  # the poisoned payout fills the whole batch, as 25 of them would in production
            organisation_id=world.organisation_id,
        )

    assert batch() == 0  # the poisoned payout, contained and moved to the back
    assert batch() == 1
    assert _attempt_status(factory, healthy) == "AMBIGUOUS"
    assert _attempt_status(factory, poisoned) == "PREPARED"  # still due, so it is retried


def _age(factory: sessionmaker[Session], payout_public_id: str, *, sent: int, looked: int) -> None:
    """Date an attempt's send and its latest lookup this many seconds into the past."""
    with factory() as session, session.begin():
        session.execute(
            update(PayoutAttempt)
            .where(
                PayoutAttempt.payout_id == Payout.id,
                Payout.public_id == payout_public_id,
            )
            .values(
                last_sent_at=func.now() - timedelta(seconds=sent),
                updated_at=func.now() - timedelta(seconds=looked),
            )
            .execution_options(synchronize_session=False)
        )


def test_an_unresolved_payout_is_looked_up_less_often_the_longer_it_waits(
    factory: sessionmaker[Session],
) -> None:
    """The poller runs every second; it used to look up every unresolved payout on every tick."""
    world = build_world(factory, label="payout-backoff")
    fund_available(factory, world, FakeProvider(), 100_000)
    payout = _payout(factory, world, make_beneficiary(factory, world))

    def batch() -> int:
        return run_payout_batch(
            factory,
            bank_account_id=BANK_ACCOUNT,
            bank_signing_secret=BANK_SECRET,
            transport=UnreachableBank(),  # type: ignore[arg-type]
            organisation_id=world.organisation_id,
        )

    assert batch() == 1  # the send, which ends ambiguous
    assert batch() == 0  # nothing is due in the same second

    # (seconds since the send, seconds since the latest lookup, is another lookup due?)
    for sent, looked, due in (
        (10, 4, 0),  # it had waited 6 s when last looked up, so the next is due after 6 more
        (10, 6, 1),
        (3_600, 50, 0),  # the gap stops growing at a minute
        (3_600, 61, 1),
    ):
        _age(factory, payout, sent=sent, looked=looked)
        assert batch() == due, (sent, looked)


def test_repeated_ambiguous_lookups_add_evidence_but_no_repeated_history(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="payout-history")
    fund_available(factory, world, FakeProvider(), 100_000)
    payout = _payout(factory, world, make_beneficiary(factory, world))
    for _ in range(4):
        run_payout_batch(
            factory,
            bank_account_id=BANK_ACCOUNT,
            bank_signing_secret=BANK_SECRET,
            transport=UnreachableBank(),  # type: ignore[arg-type]
            organisation_id=world.organisation_id,
        )
        _age(factory, payout, sent=600, looked=300)

    with factory() as session, session.begin():
        history = session.execute(
            select(PayoutHistory.from_status, PayoutHistory.to_status, PayoutHistory.reason_code)
            .join(Payout, Payout.id == PayoutHistory.payout_id)
            .where(Payout.public_id == payout)
            .order_by(PayoutHistory.created_at, PayoutHistory.id)
        ).all()
        evidence = session.scalars(
            select(PayoutAttemptEvidence.evidence_kind)
            .join(PayoutAttempt, PayoutAttempt.id == PayoutAttemptEvidence.payout_attempt_id)
            .join(Payout, Payout.id == PayoutAttempt.payout_id)
            .where(Payout.public_id == payout)
            .order_by(PayoutAttemptEvidence.sequence)
        ).all()
    assert [tuple(row) for row in history] == [
        (None, "PROCESSING", "PAYOUT_CREATED"),
        ("PROCESSING", "REQUIRES_REVIEW", "BANK_TRANSPORT_AMBIGUOUS"),
    ]
    assert list(evidence) == ["MUTATION_SEND", "MUTATION_RESULT", "LOOKUP", "LOOKUP", "LOOKUP"]
