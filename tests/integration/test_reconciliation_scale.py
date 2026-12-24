"""M18: streamed COPY import and the chunked, resumable, set-based reconciliation (algorithm 2).

Algorithm 2 must classify exactly like algorithm 1 for the types they share, which the
differential test asserts on the same logical statement imported both ways.
"""

import asyncio
import csv
import hashlib
import io
import json
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from relaypay.config import Settings
from relaypay.errors import RelayPayError
from relaypay.identity.models import OrganisationMembership, User
from relaypay.mock_provider.models import (
    ProviderAccount,
    ProviderEffect,
    ProviderStatementItem,
    ProviderWebhookOutbox,
)
from relaypay.mock_provider.service import (
    EffectCommand,
    apply_effect,
    configure_fault,
    export_statement,
    lookup_effect,
)
from relaypay.provider_operations.models import ProviderOperation
from relaypay.reconciliation.models import (
    MismatchEvidenceVersion,
    ReconciliationMatch,
    ReconciliationMismatch,
    ReconciliationRun,
    StatementImport,
    StatementItem,
)
from relaypay.reconciliation.scale import (
    StreamedStatementHasher,
    complete_chunked_reconciliation,
    import_streamed_statement,
)
from relaypay.reconciliation.schedule import json_statement_to_csv
from relaypay.reconciliation.service import (
    claim_reconciliation_run,
    import_statement,
    list_mismatches,
    process_reconciliation_claim,
    run_reconciliation_batch,
)
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from apps.api.main import create_app
from apps.api.routes import admin
from tests.support.db import provider_factory, relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.world import World, build_world, paid_payment

pytestmark = pytest.mark.integration

DATABASE_URL = "postgresql+psycopg://relaypay_app:relaypay_app_dev@localhost:55432/relaypay"
BASE_HEADER = [
    "providerItemId",
    "stableKey",
    "operationKind",
    "amount",
    "currency",
    "status",
    "occurredAt",
]
FEE_HEADER = [*BASE_HEADER, "feeAmount", "taxAmount"]


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("reconciliation-scale-tests", pool_size=8) as session_factory:
        yield session_factory


@dataclass(frozen=True, slots=True)
class Op:
    stable_key: str
    kind: str
    amount: int


def _operations(factory: sessionmaker[Session], world: World, *public_ids: str) -> list[Op]:
    with factory() as session, session.begin():
        rows = session.scalars(
            select(ProviderOperation).where(
                ProviderOperation.organisation_id == world.organisation_id,
                ProviderOperation.public_id.in_(public_ids),
            )
        )
        return [Op(row.stable_provider_key, row.kind, 100_000) for row in rows]


def _item(
    op: Op | None,
    *,
    when: datetime,
    key: str | None = None,
    amount: int | None = None,
    status: str = "SUCCEEDED",
    kind: str | None = None,
    fee: int | None = None,
    tax: int | None = None,
) -> dict[str, object]:
    row: dict[str, object] = {
        "providerItemId": f"prov_{uuid.uuid4().hex}",
        "stableKey": key or (op.stable_key if op else f"capture:ghost_{uuid.uuid4().hex}"),
        "operationKind": kind or (op.kind if op else "CAPTURE"),
        "amount": amount if amount is not None else (op.amount if op else 100_000),
        "currency": "INR",
        "status": status,
        "occurredAt": when.isoformat(),
    }
    if fee is not None or tax is not None:
        row["feeAmount"] = fee
        row["taxAmount"] = tax
    return row


def _json_bytes(items: list[dict[str, object]]) -> bytes:
    base = [{k: v for k, v in i.items() if k in BASE_HEADER} for i in items]
    return json.dumps({"items": base}, separators=(",", ":"), sort_keys=True).encode()


def _csv_bytes(items: list[dict[str, object]], *, header: list[str] | None = None) -> bytes:
    columns = header or BASE_HEADER
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(columns)
    for item in items:
        writer.writerow(["" if item.get(c) is None else item[c] for c in columns])
    return out.getvalue().encode()


def _import_v2(
    factory: sessionmaker[Session],
    world: World,
    raw: bytes,
    *,
    when: datetime,
    reference: str | None = None,
    span: timedelta = timedelta(hours=1),
) -> tuple[StatementImport, ReconciliationRun, bool]:
    with tempfile.SpooledTemporaryFile() as body, factory() as session, session.begin():
        body.write(raw)
        body.seek(0)
        result = import_streamed_statement(
            session,
            principal=world.admin_principal,
            environment_public_id=world.environment_public_id,
            provider="PAYMENT_PROVIDER",
            source_reference=reference or f"stream-{uuid.uuid4().hex}",
            period_start=when - timedelta(hours=1),
            period_end=when + span,
            body=body,
            sha256=hashlib.sha256(raw).digest(),
        )
        session.expunge_all()
        return result.statement_import, result.reconciliation_run, result.created


def _import_v1(
    factory: sessionmaker[Session], world: World, raw: bytes, *, when: datetime
) -> ReconciliationRun:
    with factory() as session, session.begin():
        result = import_statement(
            session,
            principal=world.admin_principal,
            environment_public_id=world.environment_public_id,
            provider="PAYMENT_PROVIDER",
            source_reference=f"inline-{uuid.uuid4().hex}",
            source_format="JSON",
            period_start=when - timedelta(hours=1),
            period_end=when + timedelta(hours=1),
            raw_bytes=raw,
        )
        session.expunge_all()
        return result.reconciliation_run


def _run(factory: sessionmaker[Session], run: ReconciliationRun) -> None:
    claim = claim_reconciliation_run(factory, run_id=run.id)
    assert claim is not None
    assert process_reconciliation_claim(factory, claim)


@dataclass(frozen=True, slots=True)
class Outcome:
    matched_items: frozenset[str]
    mismatches: dict[str, dict[str, object]]  # subject_key -> evidence
    types: dict[str, str]


def _outcome(factory: sessionmaker[Session], run: ReconciliationRun) -> Outcome:
    with factory() as session, session.begin():
        matched = frozenset(
            session.scalars(
                select(StatementItem.provider_item_id)
                .join(
                    ReconciliationMatch, ReconciliationMatch.statement_item_id == StatementItem.id
                )
                .where(ReconciliationMatch.reconciliation_run_id == run.id)
            )
        )
        evidence: dict[str, dict[str, object]] = {}
        types: dict[str, str] = {}
        for mismatch in session.scalars(
            select(ReconciliationMismatch).where(
                ReconciliationMismatch.reconciliation_run_id == run.id
            )
        ):
            version = session.scalar(
                select(MismatchEvidenceVersion.evidence).where(
                    MismatchEvidenceVersion.reconciliation_mismatch_id == mismatch.id,
                    MismatchEvidenceVersion.version == 1,
                )
            )
            assert version is not None
            evidence[mismatch.subject_key] = version
            types[mismatch.subject_key] = mismatch.mismatch_type
        return Outcome(matched, evidence, types)


def _world_with_payments(
    factory: sessionmaker[Session], label: str, count: int = 5
) -> tuple[World, list[tuple[Op, Op]]]:
    world = build_world(factory, label=label)
    provider = FakeProvider()
    pairs = []
    for _ in range(count):
        paid = paid_payment(factory, world, provider)
        authorization, capture = _operations(
            factory, world, paid.authorization_operation_id, paid.capture_operation_id
        )
        # _operations returns rows unordered; pair them by kind
        if authorization.kind != "AUTHORIZE":
            authorization, capture = capture, authorization
        pairs.append((authorization, capture))
    return world, pairs


def _exception_statement(pairs: list[tuple[Op, Op]], when: datetime) -> list[dict[str, object]]:
    exact_auth, exact_capture = pairs[0]
    wrong_amount_auth, wrong_amount_capture = pairs[1]
    declined_auth, declined_capture = pairs[2]
    duplicated_auth, duplicated_capture = pairs[3]
    # pairs[4] is left off the statement entirely: both operations are MISSING_PROVIDER.
    return [
        _item(exact_auth, when=when),
        _item(exact_capture, when=when),
        _item(wrong_amount_auth, when=when),
        _item(wrong_amount_capture, when=when, amount=99_999),
        _item(declined_auth, when=when),
        _item(declined_capture, when=when, status="DECLINED"),
        _item(duplicated_auth, when=when),
        _item(duplicated_capture, when=when),
        _item(duplicated_capture, when=when),  # same stable key again
        _item(None, when=when),  # a provider effect RelayPay never recorded
    ]


def test_algorithm_two_classifies_exactly_like_algorithm_one(
    factory: sessionmaker[Session],
) -> None:
    world, pairs = _world_with_payments(factory, "recon-differential")
    when = datetime.now(UTC)
    items = _exception_statement(pairs, when)

    legacy_run = _import_v1(factory, world, _json_bytes(items), when=when)
    _run(factory, legacy_run)
    _, streamed_run, created = _import_v2(factory, world, _csv_bytes(items), when=when)
    assert created and streamed_run.algorithm_version == 2
    _run(factory, streamed_run)

    legacy = _outcome(factory, legacy_run)
    streamed = _outcome(factory, streamed_run)
    assert legacy.matched_items == streamed.matched_items
    assert legacy.types == streamed.types
    assert set(legacy.types.values()) >= {
        "AMOUNT_MISMATCH",
        "STATUS_MISMATCH",
        "DUPLICATE_PROVIDER_EFFECT",
        "MISSING_INTERNAL_TRANSACTION",
        "MISSING_PROVIDER_TRANSACTION",
    }
    # Same evidence documents, not only the same labels.
    for subject, document in legacy.mismatches.items():
        assert document == streamed.mismatches[subject], subject
    assert legacy.mismatches == streamed.mismatches
    with factory() as session, session.begin():
        run = session.get(ReconciliationRun, streamed_run.id)
        assert run is not None and run.status == "COMPLETED"
        assert run.matched_count == len(streamed.matched_items)
        assert run.mismatch_count == len(streamed.mismatches)


def test_fee_tax_and_timing_exceptions_exist_only_in_algorithm_two(
    factory: sessionmaker[Session],
) -> None:
    world, pairs = _world_with_payments(factory, "recon-fee-tax-timing", count=4)
    when = datetime.now(UTC)
    captures = [capture for _, capture in pairs]
    items = [
        _item(captures[0], when=when, fee=0, tax=0),  # equals what RelayPay charged: matches
        _item(captures[1], when=when, fee=250, tax=0),  # provider fee differs
        _item(captures[2], when=when, fee=0, tax=45),  # provider tax differs
        _item(captures[3], when=when + timedelta(days=2)),  # settled two days after the operation
    ]
    # The authorizations are deliberately left off; they become MISSING_PROVIDER_TRANSACTION rows.
    _, run, _ = _import_v2(
        factory, world, _csv_bytes(items, header=FEE_HEADER), when=when, span=timedelta(days=3)
    )
    _run(factory, run)
    outcome = _outcome(factory, run)

    by_type = sorted(set(outcome.types.values()))
    assert "FEE_MISMATCH" in by_type and "TAX_MISMATCH" in by_type and "TIMING" in by_type
    assert len(outcome.matched_items) == 1
    fee_subject = next(k for k, t in outcome.types.items() if t == "FEE_MISMATCH")
    statement_item = outcome.mismatches[fee_subject]["statementItem"]
    assert isinstance(statement_item, dict) and statement_item["feeAmount"] == 250
    internal = outcome.mismatches[fee_subject]["internal"]
    assert isinstance(internal, dict) and internal["feeAmount"] == 0


def test_a_run_that_stops_part_way_resumes_without_redoing_or_losing_chunks(
    factory: sessionmaker[Session],
) -> None:
    world, pairs = _world_with_payments(factory, "recon-resume")
    when = datetime.now(UTC)
    items = _exception_statement(pairs, when)

    reference_run = _import_v1(factory, world, _json_bytes(items), when=when)
    _run(factory, reference_run)
    expected = _outcome(factory, reference_run)

    _, run, _ = _import_v2(factory, world, _csv_bytes(items), when=when)
    claim = claim_reconciliation_run(factory, run_id=run.id)
    assert claim is not None
    # Three ordinals per chunk, then die after one chunk, as a crashed worker would.
    assert complete_chunked_reconciliation(
        factory, claim.run_id, claim.lease_token, chunk_ordinals=3, stop_after_chunks=1
    )
    with factory() as session, session.begin():
        partial = session.get(ReconciliationRun, run.id)
        assert partial is not None
        assert (partial.status, partial.progress_ordinal) == ("RUNNING", 3)

    assert complete_chunked_reconciliation(
        factory, claim.run_id, claim.lease_token, chunk_ordinals=3
    )
    resumed = _outcome(factory, run)

    assert resumed.matched_items == expected.matched_items
    assert resumed.types == expected.types
    with factory() as session, session.begin():
        done = session.get(ReconciliationRun, run.id)
        assert done is not None and done.status == "COMPLETED"
        assert done.progress_ordinal == len(items)
        assert (
            session.scalar(
                select(func.count())
                .select_from(ReconciliationMatch)
                .where(ReconciliationMatch.reconciliation_run_id == run.id)
            )
            == done.matched_count
        )


def test_the_worker_advances_a_large_run_a_chunk_at_a_time_and_hands_it_back(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One claim must not run a whole streamed import inside a single poller tick.

    Before the fix the worker ran every chunk of a run (up to 10 million rows) in one tick, so
    recovery, payouts and deliveries for every tenant waited for it to finish.
    """
    from relaypay.reconciliation import scale

    world, pairs = _world_with_payments(factory, "recon-yield")
    when = datetime.now(UTC)
    items = _exception_statement(pairs, when)
    assert len(items) > 3
    reference_run = _import_v1(factory, world, _json_bytes(items), when=when)
    _run(factory, reference_run)
    expected = _outcome(factory, reference_run)

    real = scale.complete_chunked_reconciliation
    monkeypatch.setattr(
        scale,
        "complete_chunked_reconciliation",
        lambda *args, **kwargs: real(*args, chunk_ordinals=3, **kwargs),
    )
    _, run, _ = _import_v2(factory, world, _csv_bytes(items), when=when)
    claim = claim_reconciliation_run(factory, run_id=run.id)
    assert claim is not None
    assert process_reconciliation_claim(factory, claim, max_chunks=1)
    with factory() as session, session.begin():
        paused = session.get(ReconciliationRun, run.id)
        assert paused is not None
        assert (paused.status, paused.progress_ordinal) == ("RUNNING", 3)
        assert paused.lease_expires_at is not None
        assert paused.lease_expires_at <= datetime.now(UTC)

    # A batch never claims the same run twice, and the run is claimable again at once.
    assert claim_reconciliation_run(factory, run_id=run.id, exclude={run.id}) is None
    again = claim_reconciliation_run(factory, run_id=run.id)
    assert again is not None
    assert process_reconciliation_claim(factory, again)

    resumed = _outcome(factory, run)
    assert resumed.matched_items == expected.matched_items
    assert resumed.types == expected.types
    with factory() as session, session.begin():
        done = session.get(ReconciliationRun, run.id)
        assert done is not None and done.status == "COMPLETED"


def test_the_worker_batch_hands_a_run_back_when_its_time_budget_is_spent(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker tick stops matching at its deadline, not at the end of a 50,000-row chunk.

    One 50,000-row chunk alone can take tens of seconds on a small host, so the worker matches
    in small chunks and yields once its time budget is spent, after at least one chunk.
    """
    world, pairs = _world_with_payments(factory, "recon-budget")
    when = datetime.now(UTC)
    items = _exception_statement(pairs, when)
    assert len(items) > 3
    reference_run = _import_v1(factory, world, _json_bytes(items), when=when)
    _run(factory, reference_run)
    expected = _outcome(factory, reference_run)
    _, run, _ = _import_v2(factory, world, _csv_bytes(items), when=when)
    # The test database is shared, so the batch may only claim this test's run.
    from relaypay.reconciliation import service

    real_claim = service.claim_reconciliation_run
    monkeypatch.setattr(
        service,
        "claim_reconciliation_run",
        lambda f, **kwargs: real_claim(f, run_id=run.id, **kwargs),
    )

    # A spent budget still advances the claimed run by one chunk, then hands it back.
    assert run_reconciliation_batch(factory, time_budget_seconds=0, chunk_ordinals=3) == 1
    with factory() as session, session.begin():
        paused = session.get(ReconciliationRun, run.id)
        assert paused is not None
        assert (paused.status, paused.progress_ordinal) == ("RUNNING", 3)
        assert paused.lease_expires_at is not None
        assert paused.lease_expires_at <= datetime.now(UTC)

    # Later ticks resume from the saved progress and reach the same result.
    for _ in range(len(items) + 2):
        with factory() as session, session.begin():
            current = session.get(ReconciliationRun, run.id)
            assert current is not None
            if current.status == "COMPLETED":
                break
        run_reconciliation_batch(factory, time_budget_seconds=0, chunk_ordinals=3)
    resumed = _outcome(factory, run)
    assert resumed.matched_items == expected.matched_items
    assert resumed.types == expected.types
    with factory() as session, session.begin():
        done = session.get(ReconciliationRun, run.id)
        assert done is not None and done.status == "COMPLETED"


def test_a_worker_that_lost_its_lease_cannot_advance_the_run(
    factory: sessionmaker[Session],
) -> None:
    world, pairs = _world_with_payments(factory, "recon-lease")
    when = datetime.now(UTC)
    _, run, _ = _import_v2(
        factory, world, _csv_bytes(_exception_statement(pairs, when)[:3]), when=when
    )
    claim = claim_reconciliation_run(factory, run_id=run.id)
    assert claim is not None

    assert not complete_chunked_reconciliation(factory, claim.run_id, uuid.uuid4())

    with factory() as session, session.begin():
        untouched = session.get(ReconciliationRun, run.id)
        assert untouched is not None
        assert (untouched.status, untouched.progress_ordinal) == ("RUNNING", 0)


@pytest.mark.parametrize(
    ("raw", "fragment"),
    [
        (b"", "header"),
        (b"providerItemId,stableKey\n", "headers"),
        (_csv_bytes([]), "no items"),
    ],
)
def test_structurally_invalid_statements_are_rejected_and_leave_nothing(
    factory: sessionmaker[Session], raw: bytes, fragment: str
) -> None:
    world = build_world(factory, label="recon-invalid-structure")
    with pytest.raises(RelayPayError) as refused:
        _import_v2(factory, world, raw, when=datetime.now(UTC))
    assert refused.value.code == "INVALID_STATEMENT"
    assert fragment in refused.value.message.lower()
    _assert_nothing_stored(factory, world)


def _assert_nothing_stored(factory: sessionmaker[Session], world: World) -> None:
    with factory() as session, session.begin():
        assert (
            session.scalar(
                select(func.count())
                .select_from(StatementImport)
                .where(StatementImport.organisation_id == world.organisation_id)
            )
            == 0
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(StatementItem)
                .where(StatementItem.organisation_id == world.organisation_id)
            )
            == 0
        )


def test_row_level_problems_name_the_row_and_never_echo_its_content(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="recon-invalid-rows")
    when = datetime.now(UTC)
    good = _item(None, when=when)
    cases = {
        "amount": {**good, "providerItemId": "p-2", "amount": "-5"},
        "currency": {**good, "providerItemId": "p-2", "currency": "inr"},
        "status": {**good, "providerItemId": "p-2", "status": "SETTLED"},
        "operationKind": {**good, "providerItemId": "p-2", "operationKind": "CHARGEBACK"},
        "occurredAt": {**good, "providerItemId": "p-2", "occurredAt": "yesterday secret-token"},
    }
    for field, bad in cases.items():
        with pytest.raises(RelayPayError) as refused:
            _import_v2(factory, world, _csv_bytes([good, bad]), when=when)
        assert refused.value.code == "INVALID_STATEMENT"
        assert f"row 2 has an invalid {field}" in refused.value.message
        assert "secret-token" not in refused.value.message
    _assert_nothing_stored(factory, world)


def test_duplicate_item_ids_and_out_of_period_items_are_rejected(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="recon-invalid-set")
    when = datetime.now(UTC)
    one = _item(None, when=when)
    with pytest.raises(RelayPayError) as duplicated:
        _import_v2(factory, world, _csv_bytes([one, one]), when=when)
    assert "unique" in duplicated.value.message

    late = _item(None, when=when + timedelta(days=30))
    with pytest.raises(RelayPayError) as outside:
        _import_v2(factory, world, _csv_bytes([late]), when=when)
    assert "outside the declared period" in outside.value.message
    _assert_nothing_stored(factory, world)


def test_both_import_formats_accept_an_authorization_completed_after_midnight(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="recon-cross-midnight")
    midnight = datetime(2026, 1, 2, tzinfo=UTC)
    created_at = midnight - timedelta(seconds=1)
    secret = "cross-midnight-provider-signing-secret"
    account = f"acct_midnight_{uuid.uuid4().hex}"
    stable_key = f"authorize:pay_{uuid.uuid4().hex}"
    with provider_factory("statement-midnight-test") as provider:
        with provider() as session, session.begin():
            session.add(
                ProviderAccount(
                    public_id=account,
                    name="Cross-midnight statement test",
                    signing_secret_digest=hashlib.sha256(secret.encode()).digest(),
                )
            )
        configure_fault(
            provider, account_public_id=account, stable_key=stable_key, fault_type="UPI_COLLECT"
        )
        pending = apply_effect(
            provider,
            command=EffectCommand(account, stable_key, "AUTHORIZE", "ref_upi", 5000, "INR"),
            signing_secret=secret,
        )
        effect = json.loads(pending.body)
        assert effect["outcome"] == "PENDING"
        effect_id = uuid.UUID(effect["effectId"])
        with provider() as session, session.begin():
            session.execute(
                update(ProviderEffect)
                .where(ProviderEffect.id == effect_id)
                .values(created_at=created_at, resolve_at=midnight + timedelta(seconds=2))
            )
        completed = lookup_effect(
            provider,
            account_public_id=account,
            stable_key=stable_key,
            signing_secret=secret,
            webhooks=True,
        )
        assert json.loads(completed.body)["outcome"] == "SUCCEEDED"
        exported = export_statement(
            provider,
            account_public_id=account,
            source_reference=f"midnight-{uuid.uuid4().hex}",
            period_start=midnight - timedelta(hours=2),
            period_end=midnight,
        )
        with provider() as session, session.begin():
            stored = session.get(ProviderEffect, effect_id)
            webhook = session.scalar(
                select(ProviderWebhookOutbox.payload_bytes).where(
                    ProviderWebhookOutbox.provider_effect_id == effect_id
                )
            )
            assert stored is not None and stored.completed_at is not None and webhook is not None
            assert datetime.fromisoformat(json.loads(webhook)["occurredAt"]) == stored.completed_at
            assert stored.completed_at >= midnight
            statement_at = session.scalar(
                select(ProviderStatementItem.occurred_at).where(
                    ProviderStatementItem.stable_key == stable_key
                )
            )

    when = midnight - timedelta(hours=1)
    json_run = _import_v1(factory, world, exported.body, when=when)
    _, csv_run, _ = _import_v2(factory, world, json_statement_to_csv(exported.body), when=when)
    with factory() as session, session.begin():
        imported = session.scalars(
            select(StatementItem.occurred_at).where(
                StatementItem.statement_import_id.in_(
                    [json_run.statement_import_id, csv_run.statement_import_id]
                )
            )
        ).all()
    assert imported == [created_at, created_at]
    assert statement_at == created_at


def test_inline_import_replays_existing_streamed_run(factory: sessionmaker[Session]) -> None:
    world = build_world(factory, label="stream-inline-replay")
    when = datetime.now(UTC)
    raw = _csv_bytes([_item(None, when=when)])
    reference = f"replay-{uuid.uuid4().hex}"
    imported, run, created = _import_v2(factory, world, raw, when=when, reference=reference)
    assert created and run.algorithm_version == 2
    with factory() as session, session.begin():
        replay = import_statement(
            session,
            principal=world.admin_principal,
            environment_public_id=world.environment_public_id,
            provider="PAYMENT_PROVIDER",
            source_reference=reference,
            source_format="CSV",
            period_start=when - timedelta(hours=1),
            period_end=when + timedelta(hours=1),
            raw_bytes=raw,
        )
        assert not replay.created
        assert replay.statement_import.id == imported.id
        assert replay.reconciliation_run.id == run.id


def test_repeating_an_import_replays_and_changed_bytes_conflict(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="recon-replay")
    when = datetime.now(UTC)
    raw = _csv_bytes([_item(None, when=when)])
    reference = f"replay-{uuid.uuid4().hex}"

    first_import, first_run, created = _import_v2(
        factory, world, raw, when=when, reference=reference
    )
    again_import, again_run, created_again = _import_v2(
        factory, world, raw, when=when, reference=reference
    )

    assert created and not created_again
    assert (first_import.id, first_run.id) == (again_import.id, again_run.id)
    assert first_import.streamed and first_import.raw_bytes is None

    with pytest.raises(RelayPayError) as conflict:
        _import_v2(
            factory,
            world,
            _csv_bytes([_item(None, when=when)]),
            when=when,
            reference=reference,
        )
    assert conflict.value.code == "STATEMENT_SOURCE_CONFLICT"


def _http_settings() -> Settings:
    return Settings(
        APP_ENV="test",
        RELAYPAY_DATABASE_URL=DATABASE_URL,
        PROVIDER_DATABASE_URL=(
            "postgresql+psycopg://provider_app:provider_app_dev@localhost:55432/provider"
        ),
        RECEIVER_DATABASE_URL=(
            "postgresql+psycopg://receiver_app:receiver_app_dev@localhost:55432/relaypay"
        ),
        SESSION_SECRET="scale-session-secret-for-tests-at-least-32-bytes",
        CSRF_SECRET="scale-csrf-secret-for-tests-at-least-32-bytes",
        API_KEY_PEPPER="scale-api-key-pepper-for-tests-at-least-32-bytes",
        IDEMPOTENCY_KEY_PEPPER="scale-idempotency-pepper-for-tests",
        WEBHOOK_SECRET_ENCRYPTION_KEY="unused-in-scale-http-tests",
        PROVIDER_SIGNING_SECRET="scale-provider-signing-test",
        PROVIDER_CONTROL_SECRET="scale-provider-control-test",
        RECEIVER_WEBHOOK_SECRET="scale-receiver-webhook-test",
    )


def test_http_streamed_import_needs_csrf_streams_the_body_and_replays(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="recon-http")
    with factory() as session, session.begin():
        user = session.get(User, world.admin_principal.user_id)
        assert user is not None
        email = user.email_normalized
    settings = _http_settings()
    when = datetime.now(UTC)
    raw = _csv_bytes([_item(None, when=when) for _ in range(50)])
    path = f"/api/admin/v1/environments/{world.environment_public_id}/statement-imports/stream"
    params = {
        "sourceReference": f"http-stream-{uuid.uuid4().hex}",
        "periodStart": (when - timedelta(hours=1)).isoformat(),
        "periodEnd": (when + timedelta(hours=1)).isoformat(),
    }
    with TestClient(create_app(settings)) as client:
        login = client.post(
            "/api/session/login",
            json={"email": email, "password": "Synthetic-World-Admin-Password!"},
        )
        assert login.status_code == 200, login.text
        headers = {"X-CSRF-Token": login.json()["csrfToken"], "Content-Type": "text/csv"}

        missing = client.post(path, params=params, content=raw)
        malformed = client.post(
            path, params=params, headers=headers, content=_csv_bytes([]) + b"incomplete-row\n"
        )
        first = client.post(path, params=params, headers=headers, content=raw)
        replay = client.post(path, params=params, headers=headers, content=raw)
        changed = client.post(
            path, params=params, headers=headers, content=_csv_bytes([_item(None, when=when)])
        )

    assert missing.status_code == 403 and missing.json()["error"]["code"] == "CSRF_INVALID"
    assert malformed.status_code == 422 and malformed.json()["error"]["code"] == "INVALID_STATEMENT"
    assert "incomplete-row" not in malformed.text
    assert first.status_code == 201, first.text
    assert first.json()["algorithmVersion"] == 2 and first.json()["runStatus"] == "PENDING"
    assert replay.status_code == 200 and replay.json() == first.json()
    assert changed.status_code == 409


def test_http_streamed_import_refuses_non_admins_before_reading_the_body(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The route used to spool the whole body (up to 512 MiB) before the role check ran, so any
    # session member with a CSRF token could make the API write it to disk before the 403.
    world = build_world(factory, label="recon-http-role")
    with factory() as session, session.begin():
        user = session.get(User, world.admin_principal.user_id)
        assert user is not None
        email = user.email_normalized
    when = datetime.now(UTC)
    path = f"/api/admin/v1/environments/{world.environment_public_id}/statement-imports/stream"
    params = {
        "sourceReference": f"http-role-{uuid.uuid4().hex}",
        "periodStart": (when - timedelta(hours=1)).isoformat(),
        "periodEnd": (when + timedelta(hours=1)).isoformat(),
    }
    with TestClient(create_app(_http_settings())) as client:
        login = client.post(
            "/api/session/login",
            json={"email": email, "password": "Synthetic-World-Admin-Password!"},
        )
        assert login.status_code == 200, login.text
        with factory() as session, session.begin():
            session.execute(
                update(OrganisationMembership)
                .where(OrganisationMembership.user_id == world.admin_principal.user_id)
                .values(role="DEVELOPER")
            )

        def spooling_is_forbidden(*_: object, **__: object) -> None:
            raise AssertionError("the body was spooled before the role check")

        monkeypatch.setattr(tempfile, "SpooledTemporaryFile", spooling_is_forbidden)
        refused = client.post(
            path,
            params=params,
            headers={"X-CSRF-Token": login.json()["csrfToken"], "Content-Type": "text/csv"},
            content=_csv_bytes([_item(None, when=when)]),
        )

    assert refused.status_code == 403 and refused.json()["error"]["code"] == "FORBIDDEN"


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (psycopg.errors.DeadlockDetected("deadlock detected"), "RUNNING"),
        (psycopg.errors.CheckViolation("broken evidence"), "FAILED"),
    ],
)
def test_a_transient_error_resumes_the_run_and_a_permanent_one_fails_it(
    factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    error: psycopg.Error,
    status: str,
) -> None:
    from relaypay.reconciliation import scale

    world, pairs = _world_with_payments(factory, f"recon-error-{status.lower()}")
    when = datetime.now(UTC)
    items = _exception_statement(pairs, when)
    _, run, _ = _import_v2(factory, world, _csv_bytes(items), when=when)
    real_chunk = scale._item_chunk
    calls = 0

    def second_chunk_fails(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise DBAPIError.instance("INSERT", {}, error, psycopg.Error)
        return real_chunk(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(scale, "_item_chunk", second_chunk_fails)
    claim = claim_reconciliation_run(factory, run_id=run.id)
    assert claim is not None
    assert not process_reconciliation_claim(factory, claim, chunk_ordinals=3)

    with factory() as session, session.begin():
        stopped = session.get(ReconciliationRun, run.id)
        assert stopped is not None
        assert (stopped.status, stopped.progress_ordinal) == (status, 3)
        if status == "FAILED":
            assert stopped.safe_error_code == "RECONCILIATION_FAILED"
            return
        stopped.lease_expires_at = datetime.now(UTC)  # let the lease lapse without waiting

    resumed = claim_reconciliation_run(factory, run_id=run.id)
    assert resumed is not None
    assert process_reconciliation_claim(factory, resumed, chunk_ordinals=3)
    with factory() as session, session.begin():
        done = session.get(ReconciliationRun, run.id)
        assert done is not None
        assert (done.status, done.progress_ordinal) == ("COMPLETED", len(items))


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def test_quoted_empty_identifiers_are_rejected(factory: sessionmaker[Session]) -> None:
    world = build_world(factory, label="recon-empty-identifiers")
    when = datetime.now(UTC)
    good = _item(None, when=when)
    for field in ("providerItemId", "stableKey"):
        # COPY reads an unquoted empty field as NULL and a quoted one as an empty string.
        raw = _csv_bytes([{**good, field: "MARK"}]).replace(b"MARK", b'""')
        with pytest.raises(RelayPayError) as refused:
            _import_v2(factory, world, raw, when=when)
        assert refused.value.code == "INVALID_STATEMENT"
        assert f"row 1 has an invalid {field}" in refused.value.message
    _assert_nothing_stored(factory, world)


@pytest.mark.parametrize("prefix", ["auto:", "auto-scoped:"])
def test_a_manual_import_cannot_use_the_schedulers_references(
    factory: sessionmaker[Session], prefix: str
) -> None:
    world = build_world(factory, label="recon-reserved-reference")
    when = datetime.now(UTC)
    items = [_item(None, when=when)]
    reference = f"{prefix}{when.date().isoformat()}"
    with pytest.raises(RelayPayError) as streamed:
        _import_v2(factory, world, _csv_bytes(items), when=when, reference=reference)
    with pytest.raises(RelayPayError) as inline, factory() as session, session.begin():
        import_statement(
            session,
            principal=world.admin_principal,
            environment_public_id=world.environment_public_id,
            provider="PAYMENT_PROVIDER",
            source_reference=reference,
            source_format="JSON",
            period_start=when - timedelta(hours=1),
            period_end=when + timedelta(hours=1),
            raw_bytes=_json_bytes(items),
        )
    for refused in (streamed, inline):
        assert (refused.value.code, refused.value.http_status) == ("INVALID_STATEMENT", 422)
        assert "reserved" in refused.value.message
    _assert_nothing_stored(factory, world)


def test_the_capped_mismatch_list_shows_the_newest_first(factory: sessionmaker[Session]) -> None:
    world = build_world(factory, label="recon-newest-first")
    when = datetime.now(UTC)
    runs = []
    for _ in range(2):
        items = [_item(None, when=when) for _ in range(3)]
        _, run, _ = _import_v2(factory, world, _csv_bytes(items), when=when)
        _run(factory, run)
        runs.append(run.id)
    with factory() as session, session.begin():
        scope = {
            "principal": world.admin_principal,
            "environment_public_id": world.environment_public_id,
        }
        everything = list_mismatches(session, **scope)
        assert [row.reconciliation_run_id for row in everything] == [runs[1]] * 3 + [runs[0]] * 3
        # One run's rows share a creation time, so the id has to settle their order.
        keys = [(row.created_at, row.id) for row in everything]
        assert keys == sorted(keys, reverse=True)
        assert list_mismatches(session, **scope, limit=2) == everything[:2]


@contextmanager
def _signed_in(
    factory: sessionmaker[Session], world: World
) -> Iterator[tuple[TestClient, dict[str, str]]]:
    with factory() as session, session.begin():
        user = session.get(User, world.admin_principal.user_id)
        assert user is not None
        email = user.email_normalized
    with TestClient(create_app(_http_settings())) as client:
        login = client.post(
            "/api/session/login",
            json={"email": email, "password": "Synthetic-World-Admin-Password!"},
        )
        assert login.status_code == 200, login.text
        yield client, {"X-CSRF-Token": login.json()["csrfToken"]}


def _stream_params(when: datetime, reference: str | None = None) -> dict[str, str]:
    return {
        "sourceReference": reference or f"http-{uuid.uuid4().hex}",
        "periodStart": (when - timedelta(hours=1)).isoformat(),
        "periodEnd": (when + timedelta(hours=1)).isoformat(),
    }


def test_http_streamed_import_checks_scope_and_reference_before_reading_the_body(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_world(factory, label="recon-http-scope")
    foreign = build_world(factory, label="recon-http-foreign")
    when = datetime.now(UTC)
    raw = _csv_bytes([_item(None, when=when)])

    def spooling_is_forbidden(*_: object, **__: object) -> None:
        raise AssertionError("the body was spooled before the scope check")

    path = "/api/admin/v1/environments/{}/statement-imports/stream"
    with _signed_in(factory, world) as (client, headers):
        monkeypatch.setattr(tempfile, "SpooledTemporaryFile", spooling_is_forbidden)
        other_tenant = client.post(
            path.format(foreign.environment_public_id),
            params=_stream_params(when),
            headers=headers,
            content=raw,
        )
        reserved = client.post(
            path.format(world.environment_public_id),
            params=_stream_params(when, "auto-scoped:2026-12-22"),
            headers=headers,
            content=raw,
        )

    assert other_tenant.status_code == 404, other_tenant.text
    assert other_tenant.json()["error"]["code"] == "RESOURCE_NOT_FOUND"
    assert reserved.status_code == 422, reserved.text
    assert reserved.json()["error"]["code"] == "INVALID_STATEMENT"


def test_http_imports_keep_blocking_work_off_the_event_loop(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_world(factory, label="recon-http-threads")
    when = datetime.now(UTC)
    items = [_item(None, when=when) for _ in range(200)]
    raw = _csv_bytes(items)
    blocks = [raw[start : start + 1000] for start in range(0, len(raw), 1000)]
    writes: list[int] = []
    on_loop: list[bool] = []

    class RecordingHasher(StreamedStatementHasher):
        def write(self, block: bytes) -> None:
            on_loop.append(_on_event_loop())
            writes.append(len(block))
            super().write(block)

    def recording_import(*args: Any, **kwargs: Any) -> Any:
        on_loop.append(_on_event_loop())
        return import_statement(*args, **kwargs)

    monkeypatch.setattr(admin, "StreamedStatementHasher", RecordingHasher)
    monkeypatch.setattr(admin, "SPOOL_CHUNK_BYTES", 8_000)
    monkeypatch.setattr(admin, "import_statement", recording_import)
    path = f"/api/admin/v1/environments/{world.environment_public_id}/statement-imports"
    with _signed_in(factory, world) as (client, headers):
        streamed = client.post(
            f"{path}/stream", params=_stream_params(when), headers=headers, content=iter(blocks)
        )
        form = {"provider": "PAYMENT_PROVIDER", "sourceFormat": "JSON", **_stream_params(when)}
        inline = client.post(
            path,
            headers=headers,
            data=form,
            files={"statement": ("statement.json", _json_bytes(items), "application/json")},
        )

    assert streamed.status_code == 201, streamed.text
    assert streamed.json()["sha256"] == hashlib.sha256(raw).hexdigest()
    assert inline.status_code == 201, inline.text
    assert sum(writes) == len(raw)
    assert len(writes) > 1 and all(size >= 8_000 for size in writes[:-1])
    assert on_loop == [False] * (len(writes) + 1)


def test_the_streamed_import_declares_its_body_and_answers() -> None:
    document = create_app(_http_settings()).openapi()
    operation = document["paths"][
        "/api/admin/v1/environments/{environment_id}/statement-imports/stream"
    ]["post"]
    assert operation["requestBody"] == {
        "required": True,
        "content": {"text/csv": {"schema": {"type": "string", "format": "binary"}}},
    }
    for status in ("200", "201"):
        schema = operation["responses"][status]["content"]["application/json"]["schema"]
        fields = document["components"]["schemas"][schema["$ref"].rsplit("/", 1)[-1]]
        assert set(fields["required"]) == {"id", "runId", "runStatus", "algorithmVersion", "sha256"}
