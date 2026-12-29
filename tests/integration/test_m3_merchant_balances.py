import json
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from relaypay.contracts import EmptyCommand
from relaypay.idempotency import build_fingerprint
from relaypay.ids import new_public_id, new_uuid
from relaypay.ledger.models import Journal, Posting
from relaypay.ledger.service import account
from relaypay.merchant_balances.models import BalanceTransaction, SettlementItem
from relaypay.merchant_balances.service import SettlementResult, run_settlement
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.operator_http import admin_client, console_user
from tests.support.world import (
    World,
    balances,
    build_world,
    paid_payment,
    refund,
    settle,
)

pytestmark = [pytest.mark.integration, pytest.mark.concurrency]


@pytest.fixture(scope="module")
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("m3-merchant-balances-tests") as session_factory:
        yield session_factory


def _settle_with_key(factory: sessionmaker[Session], world: World, key: str) -> SettlementResult:
    return run_settlement(
        factory,
        principal=world.admin_principal,
        environment_public_id=world.environment_public_id,
        merchant_public_id=world.merchant_public_id,
        idempotency_key=key,
        fingerprint=build_fingerprint(
            api_version="admin-v1",
            method="POST",
            route_template=(
                "/environments/{environment_id}/merchant-accounts/{merchant_account_id}/settlements"
            ),
            path_params={
                "environment_id": world.environment_public_id,
                "merchant_account_id": world.merchant_public_id,
            },
            body=EmptyCommand(),
        ),
        key_pepper=world.key_pepper,
    )


def _settled_captures(factory: sessionmaker[Session], world: World) -> int:
    with factory() as session, session.begin():
        return (
            session.scalar(
                select(func.count())
                .select_from(SettlementItem)
                .where(SettlementItem.organisation_id == world.organisation_id)
            )
            or 0
        )


def _simulate_payout(
    factory: sessionmaker[Session],
    world: World,
    amount: int,
) -> None:
    with factory() as session, session.begin():
        journal = Journal(
            public_id=new_public_id("jrn"),
            organisation_id=world.organisation_id,
            environment_id=world.environment_id,
            merchant_account_id=world.merchant_account_id,
            provider_operation_id=None,
            journal_type="COMPENSATION",
            reference_type="SYNTHETIC_PAYOUT",
            reference_id=new_uuid(),
            currency="INR",
        )
        session.add(journal)
        session.flush()
        available = account(
            session,
            world.organisation_id,
            world.environment_id,
            "AVAILABLE_PAYABLE_LIABILITY",
            merchant_account_id=world.merchant_account_id,
        )
        clearing = account(
            session,
            world.organisation_id,
            world.environment_id,
            "PAYOUT_CLEARING_ASSET",
            merchant_account_id=world.merchant_account_id,
        )
        session.add_all(
            [
                Posting(
                    organisation_id=world.organisation_id,
                    environment_id=world.environment_id,
                    journal_id=journal.id,
                    account_id=available.id,
                    side="DEBIT",
                    amount=amount,
                    currency="INR",
                ),
                Posting(
                    organisation_id=world.organisation_id,
                    environment_id=world.environment_id,
                    journal_id=journal.id,
                    account_id=clearing.id,
                    side="CREDIT",
                    amount=amount,
                    currency="INR",
                ),
            ]
        )


def test_capture_settlement_and_replay_are_posting_derived(factory: sessionmaker[Session]) -> None:
    world = build_world(factory, label="m3-settlement")
    paid_payment(factory, world, FakeProvider(), amount=100_000)
    assert balances(factory, world).pending == 100_000

    key = f"settle-{uuid.uuid4().hex}"
    created = _settle_with_key(factory, world, key)
    replayed = _settle_with_key(factory, world, key)
    assert created.status_code == 201
    assert json.loads(created.body)["settledAmount"] == 100_000
    assert replayed.status_code == 200
    assert replayed.body == created.body
    assert replayed.replayed is True

    after = balances(factory, world)
    assert (after.pending, after.available, after.receivable) == (0, 100_000, 0)
    assert _settled_captures(factory, world) == 1
    with factory() as session, session.begin():
        transactions = list(
            session.scalars(
                select(BalanceTransaction).where(
                    BalanceTransaction.merchant_account_id == world.merchant_account_id
                )
            )
        )
    assert len(transactions) == 2
    assert (
        sum(item.pending_delta for item in transactions),
        sum(item.available_delta for item in transactions),
        sum(item.receivable_delta for item in transactions),
    ) == (after.pending, after.available, after.receivable)


def test_balance_transactions_are_immutable(factory: sessionmaker[Session]) -> None:
    world = build_world(factory, label="m3-immutable")
    paid_payment(factory, world, FakeProvider(), amount=10_000)
    with (
        pytest.raises(DBAPIError, match="immutable"),
        factory() as session,
        session.begin(),
    ):
        session.execute(
            update(BalanceTransaction)
            .where(BalanceTransaction.organisation_id == world.organisation_id)
            .values(pending_delta=1)
        )


def test_concurrent_settlements_move_each_capture_once(factory: sessionmaker[Session]) -> None:
    world = build_world(factory, label="m3-concurrent-settlement")
    paid_payment(factory, world, FakeProvider(), amount=100_000)

    def settle_once(key: str) -> int:
        return int(json.loads(_settle_with_key(factory, world, key).body)["settledAmount"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        amounts = list(
            pool.map(
                settle_once,
                [f"settlement-a-{uuid.uuid4().hex}", f"settlement-b-{uuid.uuid4().hex}"],
            )
        )
    assert sorted(amounts) == [0, 100_000]
    assert _settled_captures(factory, world) == 1


def test_refund_after_payout_creates_receivable_and_future_settlement_offsets_it(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="m3-receivable")
    provider = FakeProvider()
    first = paid_payment(factory, world, provider, amount=100_000)
    assert settle(factory, world) == 100_000
    _simulate_payout(factory, world, 80_000)
    refund(factory, world, first.payment_id, 100_000, provider)

    refunded = balances(factory, world)
    assert (refunded.pending, refunded.available, refunded.receivable) == (0, 0, 80_000)
    with factory() as session, session.begin():
        refund_transaction = session.scalar(
            select(BalanceTransaction).where(
                BalanceTransaction.merchant_account_id == world.merchant_account_id,
                BalanceTransaction.transaction_type == "REFUND",
            )
        )
        assert refund_transaction is not None
        assert (
            refund_transaction.pending_delta,
            refund_transaction.available_delta,
            refund_transaction.receivable_delta,
        ) == (0, -20_000, 80_000)

    paid_payment(factory, world, provider, amount=50_000)
    assert settle(factory, world) == 50_000
    after = balances(factory, world)
    assert (after.pending, after.available, after.receivable) == (0, 0, 30_000)


def test_merchant_balance_admin_api_preserves_exact_settlement_replay(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="m3-http")
    paid_payment(factory, world, FakeProvider(), amount=50_000)
    base = f"/api/admin/v1/environments/{world.environment_public_id}/merchant-accounts"
    with admin_client(console_user(factory, world, role="ORGANISATION_ADMIN")) as client:
        listed = client.get(base)
        assert listed.status_code == 200
        default = next(item for item in listed.json() if item["isDefault"])

        created_account = client.post(
            base,
            json={"reference": f"secondary-{uuid.uuid4().hex}", "name": "Secondary"},
        )
        assert created_account.status_code == 201
        assert created_account.json()["isDefault"] is False
        duplicate = client.post(
            base,
            json={"reference": created_account.json()["reference"], "name": "Again"},
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "MERCHANT_ACCOUNT_REFERENCE_CONFLICT"

        settlement_path = f"{base}/{default['id']}/settlements"
        headers = {"Idempotency-Key": f"m3-http-settlement-{uuid.uuid4().hex}"}
        first = client.post(settlement_path, headers=headers, json={})
        replay = client.post(settlement_path, headers=headers, json={})
        assert first.status_code == 201, first.text
        assert replay.status_code == 200, replay.text
        assert replay.content == first.content
        assert replay.headers["Idempotency-Replayed"] == "true"

        balance = client.get(f"{base}/{default['id']}/balances")
        assert balance.status_code == 200
        assert balance.json() == {
            "merchantAccountId": default["id"],
            "currency": "INR",
            "pending": 0,
            "available": 50_000,
            "reserved": 0,
            "receivable": 0,
            "payoutEligible": 50_000,
        }
        transactions = client.get(f"{base}/{default['id']}/balance-transactions")
        assert transactions.status_code == 200
        # Newest first, so the 500-row limit drops the oldest rows.
        assert [item["type"] for item in transactions.json()] == [
            "SETTLEMENT",
            "CAPTURE",
        ]
