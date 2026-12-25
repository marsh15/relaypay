"""Work that reads a merchant's balance and then moves it waits for other such work.

Without the merchant-account lock two of them would act on the same reading: the money of one
capture could be refunded to the customer and also become available to the merchant.
"""

import uuid
from collections.abc import Iterator

import pytest
from relaypay.contracts import EmptyCommand
from relaypay.idempotency import build_fingerprint
from relaypay.ledger.service import post_refund_journal
from relaypay.merchant_balances.service import _run_settlement_transaction
from relaypay.payments.models import Refund
from relaypay.proof import capture_snapshot, check_invariants
from relaypay.provider_operations.models import ProviderOperation
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.overlap import overlapping
from tests.support.snapshots import fake_provider_effects
from tests.support.world import (
    World,
    balances,
    build_world,
    dispatch,
    make_beneficiary,
    paid_payment,
    refund,
    request_payout,
    settle,
)

pytestmark = [pytest.mark.integration, pytest.mark.concurrency]

APPLICATION = "balance-writers-overlap"


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory(APPLICATION, pool_size=6) as session_factory:
        yield session_factory


def _settle_in(session: Session, world: World) -> None:
    _run_settlement_transaction(
        session,
        principal=world.admin_principal,
        environment_public_id=world.environment_public_id,
        merchant_public_id=world.merchant_public_id,
        key_digest=uuid.uuid4().bytes * 2,
        fingerprint=build_fingerprint(
            api_version="admin-v1", method="POST", route_template="", path_params={},
            body=EmptyCommand(),
        ),
    )  # fmt: skip


def test_a_refund_waits_for_a_settlement_of_its_capture(factory: sessionmaker[Session]) -> None:
    world, provider = build_world(factory, label="refund-during-settlement"), FakeProvider()
    paid = paid_payment(factory, world, provider, amount=100_000)
    operation = refund(factory, world, paid.payment_id, 100_000)

    overlapping(
        factory,
        APPLICATION,
        lambda session: _settle_in(session, world),
        lambda: dispatch(factory, world, operation, provider),
    )

    # The customer has the money back, so nothing is left for the merchant to withdraw.
    held = balances(factory, world)
    assert (held.pending, held.available, held.receivable, held.payout_eligible) == (0, 0, 0, 0)
    snapshot = capture_snapshot(
        factory,
        None,
        organisation_ids=[world.organisation_id],
        extra_provider_effects=fake_provider_effects(provider),
    )
    assert check_invariants(snapshot, quiesced=True) == []


def test_refunds_finished_together_share_what_is_available(factory: sessionmaker[Session]) -> None:
    """Together they need 200_000 and a payout has reserved a quarter of it."""
    world, provider = build_world(factory, label="refunds-together"), FakeProvider()
    paid = [paid_payment(factory, world, provider, amount=100_000) for _ in range(2)]
    settle(factory, world)
    request_payout(factory, world, make_beneficiary(factory, world), 50_000)
    first, second = (refund(factory, world, payment.payment_id, 100_000) for payment in paid)

    def book_the_first(session: Session) -> None:
        operation_id, refund_id = session.execute(
            select(ProviderOperation.id, Refund.id)
            .join(Refund, Refund.provider_operation_id == ProviderOperation.id)
            .where(ProviderOperation.public_id == first)
        ).one()
        post_refund_journal(
            session,
            organisation_id=world.organisation_id,
            environment_id=world.environment_id,
            provider_operation_id=operation_id,
            refund_id=refund_id,
            amount=100_000,
        )

    overlapping(
        factory, APPLICATION, book_the_first, lambda: dispatch(factory, world, second, provider)
    )

    held = balances(factory, world)
    assert (held.available, held.reserved, held.receivable) == (50_000, 50_000, 50_000)
