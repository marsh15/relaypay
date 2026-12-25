"""What an unreachable or unresponsive counterparty costs: one payment's time, never everyone's."""

import time
from collections.abc import Iterator
from datetime import timedelta

import httpx
import pytest
from relaypay.database import build_engine
from relaypay.payouts.service import run_payout_batch
from relaypay.provider_operations.models import ProviderOperation
from relaypay.provider_operations.recovery import run_recovery_batch
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from apps.worker.health import METRIC, seconds_since_last_round
from tests.support.db import relaypay_database_url, relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.world import (
    World,
    authorize,
    build_world,
    create_payment,
    fund_available,
    make_beneficiary,
    operation_status,
    payment_row,
    request_payout,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("provider-outage-tests", pool_size=6) as session_factory:
        yield session_factory


class Unreachable:
    """Refuses every request after ``seconds``; counts them."""

    def __init__(self, seconds: float = 0) -> None:
        self.seconds = seconds
        self.requests = 0

    def _refuse(self) -> None:
        self.requests += 1
        time.sleep(self.seconds)
        raise httpx.ConnectError("connection refused")

    def mutate(self, request_bytes: bytes):
        self._refuse()

    def lookup(self, *, account_id: str, stable_key: str):
        self._refuse()

    def transfer(self, request_bytes: bytes):
        self._refuse()


def _tick(factory: sessionmaker[Session], world: World, provider: object, **options: float) -> int:
    return run_recovery_batch(
        factory,
        provider_account_id=world.provider_account_id,
        provider_signing_secret=world.provider_signing_secret,
        transport=provider,  # type: ignore[arg-type]
        organisation_id=world.organisation_id,
        **options,
    )


def _next_lookup_in(factory: sessionmaker[Session], world: World) -> timedelta:
    with factory() as session, session.begin():
        [due] = session.scalars(
            select(ProviderOperation.next_lookup_at - ProviderOperation.updated_at).where(
                ProviderOperation.organisation_id == world.organisation_id
            )
        )
    assert due is not None
    return due


def _make_due(factory: sessionmaker[Session], world: World, **changes: object) -> None:
    with factory() as session, session.begin():
        session.execute(
            update(ProviderOperation)
            .where(
                ProviderOperation.organisation_id == world.organisation_id,
                ProviderOperation.next_lookup_at.is_not(None),
            )
            .values(next_lookup_at=func.now() - timedelta(seconds=1), **changes)
        )


def test_payments_made_during_an_outage_settle_themselves_when_it_ends(
    factory: sessionmaker[Session],
) -> None:
    """After five unanswered lookups a person is told, and RelayPay goes on asking."""
    world, down = build_world(factory, label="outage"), Unreachable()
    payment = create_payment(factory, world)
    operation = authorize(factory, world, payment, down)
    for _ in range(7):
        _make_due(factory, world)
        _tick(factory, world, down)
    assert operation_status(factory, world, operation) == "REQUIRES_REVIEW"
    assert down.requests == 1 + 7
    # Each lookup is kept, so in review they grow further apart than the minute that applied before.
    assert timedelta(seconds=60) < _next_lookup_in(factory, world) <= timedelta(minutes=15)

    # The provider is back. It never received the request, and the grace period has passed.
    _make_due(factory, world, last_sent_at=ProviderOperation.last_sent_at - timedelta(minutes=11))
    _tick(factory, world, FakeProvider())

    assert operation_status(factory, world, operation) == "FAILED"
    assert payment_row(factory, world, payment).status == "failed"


def test_a_slow_provider_gets_only_its_share_of_a_round(factory: sessionmaker[Session]) -> None:
    world, slow = build_world(factory, label="slow-provider"), Unreachable(seconds=0.2)
    for _ in range(4):
        authorize(factory, world, create_payment(factory, world), slow)
    _make_due(factory, world)
    slow.requests = 0

    _tick(factory, world, slow, time_budget_seconds=0.1)
    assert slow.requests == 1  # at least one, so every operation has its turn on a later round
    _tick(factory, world, slow, time_budget_seconds=0.3)
    assert slow.requests == 1 + 2


def test_a_slow_bank_gets_only_its_share_of_a_round(factory: sessionmaker[Session]) -> None:
    world, slow = build_world(factory, label="slow-bank"), Unreachable(seconds=0.2)
    fund_available(factory, world, FakeProvider(), 100_000)
    beneficiary = make_beneficiary(factory, world)
    for _ in range(4):
        request_payout(factory, world, beneficiary, 10_000)

    run_payout_batch(
        factory,
        bank_account_id="bank_outage",
        bank_signing_secret="outage-bank-secret",
        transport=slow,  # type: ignore[arg-type]
        organisation_id=world.organisation_id,
        time_budget_seconds=0.1,
    )

    assert slow.requests == 1


def test_a_worker_does_not_wait_for_a_row_lock_for_ever(factory: sessionmaker[Session]) -> None:
    world = build_world(factory, label="held-lock")
    payment = create_payment(factory, world)
    row = text("SELECT id FROM payment_intents WHERE public_id = :id FOR UPDATE")
    worker = build_engine(
        relaypay_database_url(), application_name="held-lock-worker", lock_timeout_seconds=1
    )
    try:
        with factory() as holder, holder.begin(), worker.connect() as connection:
            holder.execute(row, {"id": payment})
            with pytest.raises(OperationalError, match="lock timeout"):
                connection.execute(row, {"id": payment})
            connection.rollback()
            # And one that is suspended inside a transaction loses its locks after a minute.
            assert connection.scalar(text("SHOW idle_in_transaction_session_timeout")) == "1min"
    finally:
        worker.dispose()


def test_the_health_check_reads_when_the_poller_last_finished_a_round() -> None:
    metrics = f"# HELP {METRIC}...\n{METRIC}1.7666e+09\nrelaypay_other 1.0\n"
    assert seconds_since_last_round(metrics, now=1_766_600_042.0) == 42
