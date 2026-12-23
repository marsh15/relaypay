"""Migration 0040: PostgreSQL refuses to change a finished operation, payout or recovery case.

Rows are finished by the real services, then attacked with plain SQL that skips every
application check. Each attempt runs in a SAVEPOINT that is rolled back.
"""

import json
import uuid
from collections.abc import Iterator

import pytest
from relaypay.mock_bank.service import configure_fault
from relaypay.payouts.models import Payout, PayoutAttempt
from relaypay.payouts.service import run_payout_batch
from relaypay.provider_operations.models import ProviderOperation
from relaypay.subscriptions.models import RecoveryCase, ScheduledRecoveryAction
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from scripts.chaos.driver import BANK_ACCOUNT, BANK_SECRET, LocalBankTransport, bank_factory
from tests.integration.test_subscription_recovery_closed_case import Recovery
from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider, Outcome
from tests.support.world import (
    authorize,
    build_world,
    create_payment,
    dispatch,
    fund_available,
    make_beneficiary,
    request_payout,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("terminal-state-guard-tests") as session_factory:
        yield session_factory


@pytest.fixture(scope="module")
def bank() -> Iterator[sessionmaker[Session]]:
    with bank_factory() as session_factory:
        yield session_factory


def _rejected(
    factory: sessionmaker[Session], table: str, row: uuid.UUID, *assignments: str
) -> None:
    with factory() as session, session.begin():
        for assignment in assignments:
            savepoint = session.begin_nested()
            with pytest.raises(DBAPIError) as error:
                session.execute(
                    text(f"UPDATE {table} SET {assignment} WHERE id = :id"),  # noqa: S608
                    {"id": row},
                )
            assert getattr(error.value.orig, "sqlstate", None) == "55000", assignment
            savepoint.rollback()


def _allowed(factory: sessionmaker[Session], table: str, row: uuid.UUID, assignment: str) -> None:
    with factory() as session, session.begin():
        savepoint = session.begin_nested()
        result = session.execute(
            text(f"UPDATE {table} SET {assignment} WHERE id = :id"),  # noqa: S608
            {"id": row},
        )
        assert result.rowcount == 1  # type: ignore[attr-defined]
        savepoint.rollback()


@pytest.mark.parametrize(
    ("outcome", "finished"), [(Outcome.SUCCEED, "SUCCEEDED"), (Outcome.DECLINE, "FAILED")]
)
def test_a_finished_provider_operation_is_frozen(
    factory: sessionmaker[Session], outcome: Outcome, finished: str
) -> None:
    world = build_world(factory, label="guard-operation")
    public_id = authorize(factory, world, create_payment(factory, world))
    provider = FakeProvider()
    with factory() as session, session.begin():
        operation = session.scalar(
            select(ProviderOperation).where(ProviderOperation.public_id == public_id)
        )
        assert operation is not None
        row = operation.id
        provider.script(operation.stable_provider_key, outcome)
    _allowed(factory, "provider_operations", row, "next_lookup_at = now()")
    dispatch(factory, world, public_id, provider)
    with factory() as session, session.begin():
        assert session.scalar(
            select(ProviderOperation.status).where(ProviderOperation.id == row)
        ) == (finished)

    _rejected(
        factory,
        "provider_operations",
        row,
        # A complete, CHECK-valid reopening: only the trigger stands in the way.
        "status = 'PROCESSING', terminal_http_status = NULL, terminal_response_headers = NULL, "
        "terminal_response_bytes = NULL, terminal_response_sha256 = NULL, finalized_at = NULL",
        "finalized_at = now() + interval '1 day'",
        "stable_provider_key = 'other'",
    )


def test_a_finished_payout_is_frozen_but_a_failed_one_can_be_retried(
    factory: sessionmaker[Session], bank: sessionmaker[Session]
) -> None:
    world = build_world(factory, label="guard-payout")
    provider = FakeProvider()
    fund_available(factory, world, provider, 100_000)
    beneficiary = make_beneficiary(factory, world)
    rows: dict[str, tuple[uuid.UUID, uuid.UUID]] = {}
    for fault, finished in ((None, "SUCCEEDED"), ("DECLINE", "FAILED")):
        public_id = str(json.loads(request_payout(factory, world, beneficiary, 1_000).body)["id"])
        with factory() as session, session.begin():
            payout, attempt = session.execute(
                select(Payout, PayoutAttempt)
                .join(PayoutAttempt, PayoutAttempt.payout_id == Payout.id)
                .where(Payout.public_id == public_id)
            ).one()
            rows[finished] = (payout.id, attempt.id)
            stable_key = attempt.stable_provider_key
        if fault is not None:
            configure_fault(
                bank, account_public_id=BANK_ACCOUNT, stable_key=stable_key, fault_type=fault
            )
        run_payout_batch(
            factory,
            bank_account_id=BANK_ACCOUNT,
            bank_signing_secret=BANK_SECRET,
            transport=LocalBankTransport(bank),
            organisation_id=world.organisation_id,
        )
        with factory() as session, session.begin():
            assert session.scalar(select(Payout.status).where(Payout.id == rows[finished][0])) == (
                finished
            )

    paid, paid_attempt = rows["SUCCEEDED"]
    declined, declined_attempt = rows["FAILED"]
    _rejected(
        factory,
        "payouts",
        paid,
        "status = 'PROCESSING', journal_id = NULL",
        "amount = amount + 1",
        "completed_at = now() + interval '1 day'",
    )
    for attempt_id in (paid_attempt, declined_attempt):
        _rejected(factory, "payout_attempts", attempt_id, "status = 'PREPARED'")
    _allowed(factory, "payouts", declined, "status = 'PROCESSING', completed_at = NULL")


def test_a_closed_recovery_case_keeps_its_outcome(factory: sessionmaker[Session]) -> None:
    recovery = Recovery(factory, "Terminal guard")
    recovery.opt_out(recovery.now)
    with factory() as session, session.begin():
        case = session.get(RecoveryCase, recovery.case_id)
        assert case is not None and case.status == "TERMINATED"
        cancelled = session.scalars(
            select(ScheduledRecoveryAction.id).where(
                ScheduledRecoveryAction.recovery_case_id == case.id,
                ScheduledRecoveryAction.status == "CANCELLED",
            )
        ).first()
        assert cancelled is not None
    _rejected(
        factory,
        "recovery_cases",
        recovery.case_id,
        "status = 'SCHEDULED', terminated_at = NULL, termination_reason = NULL",
        "status = 'RECOVERED'",
        "termination_reason = 'OTHER'",
    )
    # A charge already in flight when the case closed is still counted (ADR-007).
    _allowed(
        factory,
        "recovery_cases",
        recovery.case_id,
        "payment_retry_count = payment_retry_count + 1",
    )
    _rejected(factory, "scheduled_recovery_actions", cancelled, "status = 'SCHEDULED'")
