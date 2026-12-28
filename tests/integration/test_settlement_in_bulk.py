"""A settlement run writes the same rows whether its captures fit one chunk or several.

``run_settlement`` posts a chunk of captures at a time. These tests settle one mixed set and compare
every row of the tenant, in every table, with rows written out by hand. The receivable is offset
across several captures, so its running remainder has to survive the end of a chunk.
"""

import hashlib
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import relaypay.models  # noqa: F401 - registers every table
from relaypay.database import Base
from relaypay.fees.service import FeeCalculator, create_fee_schedule_version
from relaypay.fees.types import FeeBreakdown, FeeScheduleTerms
from relaypay.idempotency import digest_secret
from relaypay.ledger.models import LedgerAccount
from relaypay.merchant_balances import service
from relaypay.payments.models import Capture, PaymentIntent
from relaypay.proof import capture_snapshot, check_invariants
from sqlalchemy import event, select
from sqlalchemy.orm import Session, sessionmaker

from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.overlap import overlapping
from tests.support.snapshots import fake_provider_effects
from tests.support.world import (
    World,
    authorize,
    balances,
    build_world,
    capture,
    create_payment,
    fund_available,
    make_beneficiary,
    paid_payment,
    refund,
    request_payout,
    request_settlement,
    settlement_fingerprint,
)

pytestmark = [pytest.mark.integration, pytest.mark.concurrency]

APPLICATION = "settlement-in-bulk"
FEE, GST = 2_000, 360

Row = dict[str, Any]
Tables = dict[str, dict[tuple[Any, ...], Row]]


def WITH_FEES(amount: int, _terms: FeeScheduleTerms) -> FeeBreakdown:
    return FeeBreakdown(fee=FEE, gst=GST, net=amount - FEE - GST)


def NO_FEES(amount: int, _terms: FeeScheduleTerms) -> FeeBreakdown:
    return FeeBreakdown(fee=0, gst=0, net=amount)


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory(APPLICATION, pool_size=6) as session_factory:
        yield session_factory


@dataclass(frozen=True, slots=True)
class Move:
    """What settling one capture has to do."""

    capture_id: uuid.UUID
    capture_public_id: str
    amount: int  # out of PENDING
    offset: int  # of it, repaid to the platform through RECEIVABLE
    credit: int  # of it, into AVAILABLE


def _captured(
    factory: sessionmaker[Session],
    world: World,
    provider: FakeProvider,
    amount: int,
    *,
    fees: FeeCalculator = NO_FEES,
    authorized: int | None = None,
    refunds: tuple[int, ...] = (),
) -> tuple[uuid.UUID, str]:
    payment = create_payment(factory, world, amount=authorized or amount)
    authorize(factory, world, payment, provider)
    capture(factory, world, payment, provider, amount=amount, fee_calculator=fees)
    for refunded in refunds:
        refund(factory, world, payment, refunded, provider)
    with factory() as session, session.begin():
        row = session.execute(
            select(Capture.id, Capture.public_id)
            .join(PaymentIntent, PaymentIntent.id == Capture.payment_intent_id)
            .where(PaymentIntent.public_id == payment, Capture.status == "SUCCEEDED")
        ).one()
        return row.id, row.public_id


def _mixed_captures(
    factory: sessionmaker[Session], world: World, provider: FakeProvider
) -> list[Move]:
    """Eight captures, oldest first, of which five have something left to settle."""
    # A payout holds 130_000 of these 140_000, so refunding them leaves 130_000 receivable.
    funded = fund_available(factory, world, provider, 140_000)
    request_payout(factory, world, make_beneficiary(factory, world), 130_000)
    refund(factory, world, funded.payment_id, 140_000, provider)
    with factory() as session, session.begin():
        create_fee_schedule_version(
            session,
            merchant_account_id=world.merchant_account_id,
            effective_from=datetime.now(UTC) - timedelta(minutes=1),
            mdr_bps=200,
            fixed_paise=0,
        )

    def captured(amount: int, **details: Any) -> tuple[uuid.UUID, str]:
        return _captured(factory, world, provider, amount, **details)

    plain = captured(50_000)
    captured(30_000, refunds=(30_000,))
    part_refunded = captured(100_000, fees=WITH_FEES, refunds=(20_000,))
    offset_ends_here = captured(60_000)
    part_captured = captured(45_000, authorized=90_000, fees=WITH_FEES)
    captured(FEE + GST, fees=WITH_FEES)  # nothing is left for the merchant
    # The merchant held 37_640 of these 40_000; the other 2_360 join the receivable.
    captured(40_000, fees=WITH_FEES, refunds=(40_000,))
    twice_refunded = captured(80_000, refunds=(10_000, 5_000))

    held = balances(factory, world)
    assert (held.pending, held.available, held.reserved, held.receivable) == (
        295_280,
        130_000,
        130_000,
        132_360,
    )
    return [
        Move(*plain, amount=50_000, offset=50_000, credit=0),
        Move(*part_refunded, amount=77_640, offset=77_640, credit=0),
        Move(*offset_ends_here, amount=60_000, offset=4_720, credit=55_280),
        Move(*part_captured, amount=42_640, offset=0, credit=42_640),
        Move(*twice_refunded, amount=65_000, offset=0, credit=65_000),
    ]


def _tables(factory: sessionmaker[Session], world: World) -> Tables:
    """Every row of the tenant, in every table, by primary key."""
    with factory() as session, session.begin():
        return {
            table.name: {
                tuple(row[column.name] for column in table.primary_key): dict(row)
                for row in session.execute(
                    select(table).where(table.c.organisation_id == world.organisation_id)
                ).mappings()
            }
            for table in Base.metadata.sorted_tables
            if "organisation_id" in table.c
        }


def _ordered(rows: list[Row], *, without: tuple[str, ...] = ()) -> list[Row]:
    kept = [{name: row[name] for name in sorted(row) if name not in without} for row in rows]
    return sorted(kept, key=repr)


@pytest.mark.parametrize("chunk", [None, 5, 2, 1])
def test_a_mixed_set_settles_to_exactly_these_rows(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, chunk: int | None
) -> None:
    if chunk is not None:
        monkeypatch.setattr(service, "SETTLEMENT_CHUNK", chunk)
    world, provider = build_world(factory, label="settle-mixed"), FakeProvider()
    moves = _mixed_captures(factory, world, provider)
    before = _tables(factory, world)

    result = request_settlement(factory, world, key="settle-mixed")

    after = _tables(factory, world)
    created = {
        name: [row for key, row in rows.items() if key not in before[name]]
        for name, rows in after.items()
    }
    [run] = created["settlement_runs"]
    items = ",".join(
        f'{{"amount":{move.amount},"captureId":"{move.capture_public_id}"}}' for move in moves
    )
    body = (
        f'{{"currency":"INR","id":"{run["public_id"]}","items":[{items}],'
        f'"merchantAccountId":"{world.merchant_public_id}","settledAmount":295280,'
        f'"status":"COMPLETED"}}'
    ).encode()
    assert (result.status_code, result.replayed, result.body) == (201, False, body)

    # One transaction: the database gives every row it writes the same time.
    now = run["created_at"]
    scope = {"organisation_id": world.organisation_id, "environment_id": world.environment_id}
    owned = {**scope, "merchant_account_id": world.merchant_account_id}
    with factory() as session, session.begin():
        accounts = {
            code: account_id
            for code, account_id in session.execute(
                select(LedgerAccount.code, LedgerAccount.id).where(
                    LedgerAccount.merchant_account_id == world.merchant_account_id
                )
            )
        }
    pending, available, receivable = (
        accounts["PENDING_PAYABLE_LIABILITY"],
        accounts["AVAILABLE_PAYABLE_LIABILITY"],
        accounts["MERCHANT_RECEIVABLE_ASSET"],
    )
    journals = {row["reference_id"]: row["id"] for row in created["journals"]}
    assert set(journals) == {move.capture_id for move in moves}
    common = {**scope, "currency": "INR", "created_at": now}
    expected = {
        "settlement_runs": [
            {
                **owned,
                "idempotency_key_digest": digest_secret("settle-mixed", world.key_pepper),
                "fingerprint_sha256": settlement_fingerprint(world).sha256,
                "status": "COMPLETED",
                "settled_amount": 295_280,
                "response_bytes": body,
                "response_sha256": hashlib.sha256(body).digest(),
                "completed_at": run["completed_at"],
                "created_at": now,
            }
        ],
        "journals": [
            {
                **owned,
                "provider_operation_id": None,
                "journal_type": "SETTLEMENT",
                "reference_type": "CAPTURE",
                "reference_id": move.capture_id,
                "currency": "INR",
                "created_at": now,
                "posted_at": now,
            }
            for move in moves
        ],
        "postings": [
            {
                **common,
                "journal_id": journals[move.capture_id],
                "account_id": account_id,
                "side": side,
                "amount": amount,
            }
            for move in moves
            for account_id, side, amount in (
                (pending, "DEBIT", move.amount),
                (receivable, "CREDIT", move.offset),
                (available, "CREDIT", move.credit),
            )
            if amount
        ],
        "settlement_items": [
            {
                **common,
                "settlement_run_id": run["id"],
                "capture_id": move.capture_id,
                "journal_id": journals[move.capture_id],
                "amount": move.amount,
            }
            for move in moves
        ],
        "balance_transactions": [
            {
                **common,
                "merchant_account_id": world.merchant_account_id,
                "journal_id": journals[move.capture_id],
                "transaction_type": "SETTLEMENT",
                "pending_delta": -move.amount,
                "available_delta": move.credit,
                "receivable_delta": -move.offset,
                "payout_clearing_delta": 0,
            }
            for move in moves
        ],
        "audit_records": [
            {
                **scope,
                "actor_type": "USER",
                "actor_id": world.admin_principal.user_id,
                "action": "SETTLEMENT_COMPLETED",
                "target_type": "SETTLEMENT_RUN",
                "target_id": run["public_id"],
                "details": {
                    "merchantAccountId": world.merchant_public_id,
                    "settledAmount": 295_280,
                },
                "created_at": now,
            }
        ],
    }
    assert {name for name, rows in created.items() if rows} == set(expected)
    for name, rows in expected.items():
        assert _ordered(created[name], without=("id", "public_id")) == _ordered(rows), name

    # Of the rows that were there already, only the stored totals moved.
    totals = before["ledger_account_balances"]
    for account_id, credits, debits, postings in (
        (pending, 0, 295_280, 5),
        (receivable, 132_360, 0, 3),
        (available, 162_920, 0, 3),
    ):
        totals[(account_id,)]["credit_total"] += credits
        totals[(account_id,)]["debit_total"] += debits
        totals[(account_id,)]["posting_count"] += postings
    kept = {
        name: {key: row for key, row in rows.items() if key in before[name]}
        for name, rows in after.items()
    }
    assert kept == before

    held = balances(factory, world)
    assert (held.pending, held.available, held.reserved, held.receivable) == (
        0,
        292_920,
        130_000,
        0,
    )
    snapshot = capture_snapshot(
        factory,
        None,
        organisation_ids=[world.organisation_id],
        extra_provider_effects=fake_provider_effects(provider),
    )
    assert check_invariants(snapshot, quiesced=False) == []

    repeated = request_settlement(factory, world, key="settle-mixed")
    assert (repeated.status_code, repeated.replayed, repeated.body) == (200, True, body)
    assert _tables(factory, world) == after


def _statements(factory: sessionmaker[Session], world: World, *, captures: int) -> int:
    """How many statements one settlement of ``captures`` captures sends."""
    provider = FakeProvider()
    for _ in range(captures):
        paid_payment(factory, world, provider, amount=10_000)
    sent: list[str] = []

    def remember(_connection, _cursor, statement, _parameters, _context, _many) -> None:
        sent.append(statement)

    engine = factory.kw["bind"]
    event.listen(engine, "before_cursor_execute", remember)
    try:
        request_settlement(factory, world)
    finally:
        event.remove(engine, "before_cursor_execute", remember)
    return len(sent)


def test_statements_grow_with_chunks_not_with_captures(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run holds the merchant's row lock, so every round trip makes other money work wait."""
    world = build_world(factory, label="settle-statements")
    one_capture = _statements(factory, world, captures=1)
    assert _statements(factory, world, captures=6) == one_capture

    monkeypatch.setattr(service, "SETTLEMENT_CHUNK", 2)
    # Journals, postings, items and balance transactions for each of the two further chunks.
    assert _statements(factory, world, captures=6) == one_capture + 2 * 4


def test_a_failure_in_a_later_chunk_leaves_nothing_of_the_run(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    world, provider = build_world(factory, label="settle-atomic"), FakeProvider()
    for _ in range(3):
        paid_payment(factory, world, provider, amount=10_000)
    before = _tables(factory, world)
    post_journals, chunks = service.post_journals, []

    def fail_on_the_second(*arguments: Any, **details: Any) -> Any:
        chunks.append(details)
        if len(chunks) == 2:
            raise ConnectionError("the database went away")
        return post_journals(*arguments, **details)

    with monkeypatch.context() as patched:
        patched.setattr(service, "SETTLEMENT_CHUNK", 2)
        patched.setattr(service, "post_journals", fail_on_the_second)
        with pytest.raises(ConnectionError):
            request_settlement(factory, world, key="settle-atomic")

    assert _tables(factory, world) == before
    assert request_settlement(factory, world, key="settle-atomic").status_code == 201
    assert balances(factory, world).available == 30_000


def test_a_repeat_sent_while_the_run_is_open_gets_the_same_answer(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "SETTLEMENT_CHUNK", 2)
    world, provider = build_world(factory, label="settle-repeat"), FakeProvider()
    for _ in range(3):
        paid_payment(factory, world, provider, amount=10_000)
    answers = []

    repeated = overlapping(
        factory,
        APPLICATION,
        lambda session: answers.append(
            service._run_settlement_transaction(
                session,
                principal=world.admin_principal,
                environment_public_id=world.environment_public_id,
                merchant_public_id=world.merchant_public_id,
                key_digest=digest_secret("settle-repeat", world.key_pepper),
                fingerprint=settlement_fingerprint(world),
            )
        ),
        lambda: request_settlement(factory, world, key="settle-repeat"),
    )

    [first] = answers
    assert (first.status_code, repeated.status_code, repeated.replayed) == (201, 200, True)
    assert repeated.body == first.body
    created = _tables(factory, world)
    assert (len(created["settlement_runs"]), len(created["settlement_items"])) == (1, 3)
