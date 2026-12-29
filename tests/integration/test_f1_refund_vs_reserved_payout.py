"""F1 directed probe: can a refund consume money already reserved for an in-flight payout?

Scenario: capture -> settle (value moves to AVAILABLE) -> reserve a payout for all of AVAILABLE
-> refund the capture in full -> finalize the payout through the bank path.

``ledger.service._refund_sources`` sizes the AVAILABLE draw from raw AVAILABLE_PAYABLE postings,
while ``merchant_balances.service.derive_balances`` subtracts payout reservations to get
``payout_eligible``. The correct behaviour asserted here: AVAILABLE never goes negative,
reserved never exceeds AVAILABLE, and the refund is funded from the merchant receivable rather
than from the reserved funds. See ``docs/history/plans/v2.0-never-loses-a-paisa.md`` (M15, F1).
"""

import json
from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from relaypay.errors import RelayPayError
from relaypay.merchant_balances.models import BalanceTransaction
from relaypay.merchant_balances.service import MerchantBalances
from relaypay.mock_bank.service import (
    configure_fault,
)
from relaypay.payouts.models import Payout
from relaypay.payouts.service import dispatch_payout_attempt
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from scripts.chaos.driver import BANK_ACCOUNT, BANK_SECRET, LocalBankTransport, bank_factory
from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.world import (
    World,
    balances,
    build_world,
    fund_available,
    make_beneficiary,
    operation_status,
    paid_payment,
    refund,
    request_payout,
    settle,
)

pytestmark = [pytest.mark.integration, pytest.mark.concurrency]

AMOUNT = 100_000


@dataclass(frozen=True, slots=True)
class Stage:
    name: str
    pending: int
    available: int
    receivable: int
    reserved: int
    payout_eligible: int

    @classmethod
    def of(cls, name: str, value: MerchantBalances) -> "Stage":
        return cls(
            name,
            value.pending,
            value.available,
            value.receivable,
            value.reserved,
            value.payout_eligible,
        )


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("f1-refund-vs-payout-tests") as session_factory:
        yield session_factory


@pytest.fixture
def bank() -> Iterator[sessionmaker[Session]]:
    with bank_factory() as session_factory:
        yield session_factory


def _payout_status(factory: sessionmaker[Session], world: World, payout_id: str) -> str:
    with factory() as session, session.begin():
        status = session.scalar(
            select(Payout.status).where(
                Payout.organisation_id == world.organisation_id, Payout.public_id == payout_id
            )
        )
    assert status is not None
    return str(status)


def test_refund_does_not_consume_funds_reserved_for_an_inflight_payout(
    factory: sessionmaker[Session], bank: sessionmaker[Session]
) -> None:
    world = build_world(factory, label="f1-refund-vs-payout")
    provider = FakeProvider()
    trace: list[Stage] = []

    def observe(name: str) -> Stage:
        stage = Stage.of(name, balances(factory, world))
        trace.append(stage)
        # Invariants that must hold at every stage, whatever order the money moved in.
        assert stage.available >= 0, f"AVAILABLE went negative: {trace}"
        assert stage.reserved <= stage.available, f"reserved exceeds AVAILABLE: {trace}"
        assert stage.payout_eligible >= 0, f"payout_eligible went negative: {trace}"
        return stage

    flow = fund_available(factory, world, provider, AMOUNT)
    funded = observe("settled")
    assert (funded.pending, funded.available, funded.reserved) == (0, AMOUNT, 0)

    beneficiary = make_beneficiary(factory, world)
    created = request_payout(factory, world, beneficiary, AMOUNT)
    payout_id = str(json.loads(created.body)["id"])
    reserved = observe("payout reserved")
    assert (reserved.available, reserved.reserved, reserved.payout_eligible) == (AMOUNT, AMOUNT, 0)

    refund_op = refund(factory, world, flow.payment_id, AMOUNT, provider)
    assert operation_status(factory, world, refund_op) == "SUCCEEDED"
    refunded = observe("refunded")
    # The refund must not touch the reserved funds; the platform fronts it as receivable.
    assert refunded.available == AMOUNT, f"refund drew on reserved funds: {trace}"
    assert refunded.receivable == AMOUNT, f"refund was not booked to receivable: {trace}"

    dispatch_payout_attempt(
        factory,
        payout_public_id=payout_id,
        bank_account_id=BANK_ACCOUNT,
        bank_signing_secret=BANK_SECRET,
        transport=LocalBankTransport(bank),
    )
    assert _payout_status(factory, world, payout_id) == "SUCCEEDED"
    finished = observe("payout finalized")
    assert (finished.available, finished.reserved) == (0, 0)


def test_partial_reservation_refund_splits_between_available_and_receivable(
    factory: sessionmaker[Session], bank: sessionmaker[Session]
) -> None:
    """Reserve 60000 of 100000, refund 100000: only the unreserved 40000 comes from AVAILABLE."""
    world = build_world(factory, label="f1-partial-reservation")
    provider = FakeProvider()
    reserved_amount = 60_000

    def observe(name: str) -> Stage:
        stage = Stage.of(name, balances(factory, world))
        assert stage.available >= 0, f"{name}: AVAILABLE went negative: {stage}"
        assert stage.reserved <= stage.available, f"{name}: reserved exceeds AVAILABLE: {stage}"
        return stage

    flow = fund_available(factory, world, provider, AMOUNT)
    beneficiary = make_beneficiary(factory, world)
    created = request_payout(factory, world, beneficiary, reserved_amount)
    payout_id = str(json.loads(created.body)["id"])
    observe("payout reserved")

    refund_op = refund(factory, world, flow.payment_id, AMOUNT, provider)
    assert operation_status(factory, world, refund_op) == "SUCCEEDED"
    refunded = observe("refunded")
    assert (refunded.available, refunded.receivable, refunded.reserved) == (
        reserved_amount,
        reserved_amount,
        reserved_amount,
    )
    with factory() as session, session.begin():
        refund_transaction = session.scalar(
            select(BalanceTransaction).where(
                BalanceTransaction.merchant_account_id == world.merchant_account_id,
                BalanceTransaction.transaction_type == "REFUND",
            )
        )
        assert refund_transaction is not None
        # The projection mirrors the journal: 40000 from AVAILABLE, 60000 owed as receivable.
        assert (
            refund_transaction.pending_delta,
            refund_transaction.available_delta,
            refund_transaction.receivable_delta,
        ) == (0, -(AMOUNT - reserved_amount), reserved_amount)

    dispatch_payout_attempt(
        factory,
        payout_public_id=payout_id,
        bank_account_id=BANK_ACCOUNT,
        bank_signing_secret=BANK_SECRET,
        transport=LocalBankTransport(bank),
    )
    assert _payout_status(factory, world, payout_id) == "SUCCEEDED"
    finished = observe("payout finalized")
    assert (finished.available, finished.reserved, finished.receivable) == (
        0,
        0,
        reserved_amount,
    )


def test_settlement_after_refund_leaves_reservation_covered(
    factory: sessionmaker[Session],
) -> None:
    """A capture settled after the refund first pays off the receivable, then nothing is owed."""
    world = build_world(factory, label="f1-second-capture")
    provider = FakeProvider()
    first = fund_available(factory, world, provider, AMOUNT)
    beneficiary = make_beneficiary(factory, world)
    request_payout(factory, world, beneficiary, AMOUNT)
    refund(factory, world, first.payment_id, AMOUNT, provider)
    refunded = balances(factory, world)
    assert (refunded.available, refunded.reserved, refunded.receivable) == (AMOUNT, AMOUNT, AMOUNT)

    paid_payment(factory, world, provider, amount=AMOUNT)
    settle(factory, world)
    after = balances(factory, world)
    assert (after.available, after.reserved, after.receivable) == (AMOUNT, AMOUNT, 0)


def test_funds_released_by_a_failed_payout_first_cover_the_receivable(
    factory: sessionmaker[Session], bank: sessionmaker[Session]
) -> None:
    """Refund 50000 while 100000 is reserved, then the bank declines: only 50000 is payable."""
    world = build_world(factory, label="f1-declined-payout")
    provider = FakeProvider()
    flow = fund_available(factory, world, provider, AMOUNT)
    beneficiary = make_beneficiary(factory, world)
    payout_id = str(json.loads(request_payout(factory, world, beneficiary, AMOUNT).body)["id"])
    refund(factory, world, flow.payment_id, AMOUNT // 2, provider)
    configure_fault(
        bank,
        account_public_id=BANK_ACCOUNT,
        stable_key=f"payout:{payout_id}:attempt:1",
        fault_type="DECLINE",
    )
    dispatch_payout_attempt(
        factory,
        payout_public_id=payout_id,
        bank_account_id=BANK_ACCOUNT,
        bank_signing_secret=BANK_SECRET,
        transport=LocalBankTransport(bank),
    )
    assert _payout_status(factory, world, payout_id) == "FAILED"

    after = balances(factory, world)
    assert (after.available, after.reserved, after.receivable) == (AMOUNT, 0, AMOUNT // 2)
    assert after.payout_eligible == AMOUNT // 2
    with pytest.raises(RelayPayError) as refused:
        request_payout(factory, world, beneficiary, AMOUNT // 2 + 1)
    assert refused.value.code == "INSUFFICIENT_PAYOUT_BALANCE"
    assert request_payout(factory, world, beneficiary, AMOUNT // 2).status_code == 202
