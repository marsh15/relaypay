"""What an operator can see and do about reconciliation runs, and what their evidence says."""

import hashlib
import io
import json
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from relaypay.errors import RelayPayError
from relaypay.identity.models import AuditRecord
from relaypay.observability.metrics import OperationsMetrics
from relaypay.observability.service import refresh_operational_gauges
from relaypay.provider_operations.models import ProviderOperation
from relaypay.reconciliation import scale, service
from relaypay.reconciliation.models import ReconciliationMismatch, ReconciliationRun
from relaypay.reconciliation.scale import import_streamed_statement_as_system
from relaypay.reconciliation.schedule import json_statement_to_csv, previous_utc_day
from relaypay.reconciliation.service import (
    claim_reconciliation_run,
    process_reconciliation_claim,
    refresh_mismatch_evidence,
    run_reconciliation_batch,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from tests.integration.test_f4_signed_not_found import _crash_before_send, _lookup
from tests.integration.test_reconciliation_scale import (
    _csv_bytes,
    _exception_statement,
    _import_v1,
    _import_v2,
    _item,
    _json_bytes,
    _outcome,
    _run,
    _world_with_payments,
)
from tests.integration.test_reconciliation_schedule import (
    _statement_for,
    _world_with_yesterdays_payment,
    run_daily_statement_import,
)
from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.operator_http import admin_client, console_user
from tests.support.world import World, authorize, build_world, create_payment

pytestmark = pytest.mark.integration


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("reconciliation-runs-tests", pool_size=6) as session_factory:
        yield session_factory


@pytest.fixture
def world(factory: sessionmaker[Session]) -> World:
    return build_world(factory, label="recon-runs")


@pytest.fixture
def admin(factory: sessionmaker[Session], world: World) -> Iterator[TestClient]:
    with admin_client(console_user(factory, world, role="ORGANISATION_ADMIN")) as client:
        yield client


def _runs_path(world: World, suffix: str = "") -> str:
    return f"/api/admin/v1/environments/{world.environment_public_id}/reconciliation-runs{suffix}"


def _status(factory: sessionmaker[Session], run: ReconciliationRun) -> str:
    with factory() as session, session.begin():
        return session.get_one(ReconciliationRun, run.id).status


def _fail(
    factory: sessionmaker[Session], run_id: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Match one run with a matcher that hits a bug, as a worker tick would."""

    def broken(*args: object, **kwargs: object) -> bool:
        raise ValueError("simulated matching bug")

    with monkeypatch.context() as patched:
        patched.setattr(service, "_complete_reconciliation", broken)
        patched.setattr(scale, "complete_chunked_reconciliation", broken)
        claim = claim_reconciliation_run(factory, run_id=run_id)
        assert claim is not None
        assert not process_reconciliation_claim(factory, claim)


def test_a_large_run_in_progress_does_not_hold_back_a_small_one(
    factory: sessionmaker[Session], world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    when = datetime.now(UTC)
    many = _csv_bytes([_item(None, when=when) for _ in range(5)])
    _, large, _ = _import_v2(factory, world, many, when=when)
    _, small, _ = _import_v2(factory, world, _csv_bytes([_item(None, when=when)]), when=when)
    real_claim = service.claim_reconciliation_run

    def claim_own_run(*args: Any, exclude: set[uuid.UUID], **kwargs: Any) -> Any:
        # The test database is shared, so the batch may only claim this test's runs.
        with factory() as session, session.begin():
            others = session.scalars(
                select(ReconciliationRun.id).where(
                    ReconciliationRun.organisation_id != world.organisation_id,
                    ReconciliationRun.status.in_(("PENDING", "RUNNING")),
                )
            ).all()
        return real_claim(*args, exclude=exclude.union(others), **kwargs)

    monkeypatch.setattr(service, "claim_reconciliation_run", claim_own_run)
    for _ in range(2):  # two ticks that each have time for a single chunk
        run_reconciliation_batch(factory, time_budget_seconds=0, chunk_ordinals=1)

    assert (_status(factory, large), _status(factory, small)) == ("RUNNING", "COMPLETED")


def test_timing_evidence_carries_both_times(factory: sessionmaker[Session]) -> None:
    world, [(authorization, capture)] = _world_with_payments(factory, "recon-timing", count=1)
    when = datetime.now(UTC)
    settled_at = when + timedelta(days=2)
    items = [_item(authorization, when=when), _item(capture, when=settled_at)]
    _, run, _ = _import_v2(factory, world, _csv_bytes(items), when=when, span=timedelta(days=3))
    _run(factory, run)

    outcome = _outcome(factory, run)
    (subject,) = [key for key, kind in outcome.types.items() if kind == "TIMING"]
    with factory() as session, session.begin():
        recorded_at = session.scalars(
            select(ProviderOperation.created_at).where(
                ProviderOperation.stable_provider_key == capture.stable_key
            )
        ).one()
        mismatch_id = session.scalars(
            select(ReconciliationMismatch.public_id).where(
                ReconciliationMismatch.reconciliation_run_id == run.id,
                ReconciliationMismatch.subject_key == subject,
            )
        ).one()
        # Refreshed evidence is written by algorithm 1's builder.
        refreshed = refresh_mismatch_evidence(
            session,
            principal=world.admin_principal,
            environment_public_id=world.environment_public_id,
            mismatch_public_id=mismatch_id,
        ).evidence

    for evidence in (outcome.mismatches[subject], refreshed):
        statement_item, operation = evidence["statementItem"], evidence["providerOperation"]
        assert isinstance(statement_item, dict) and isinstance(operation, dict)
        assert datetime.fromisoformat(statement_item["occurredAt"]) == settled_at
        assert datetime.fromisoformat(operation["createdAt"]) == recorded_at


def test_a_known_reference_with_another_period_is_a_conflict(
    factory: sessionmaker[Session], world: World
) -> None:
    when = datetime.now(UTC)
    rows = [_item(None, when=when)]
    corrected = when + timedelta(minutes=5)

    def inline(reference: str, start: datetime) -> bool:
        with factory() as session, session.begin():
            return service.import_statement(
                session,
                principal=world.admin_principal,
                environment_public_id=world.environment_public_id,
                provider="PAYMENT_PROVIDER",
                source_reference=reference,
                source_format="JSON",
                period_start=start - timedelta(hours=1),
                period_end=start + timedelta(hours=1),
                raw_bytes=_json_bytes(rows),
            ).created

    def streamed(reference: str, start: datetime) -> bool:
        return _import_v2(factory, world, _csv_bytes(rows), when=start, reference=reference)[2]

    imports: tuple[Callable[[str, datetime], bool], ...] = (inline, streamed)
    for load in imports:
        reference = f"period-{uuid.uuid4().hex}"
        assert load(reference, when)
        assert not load(reference, when)  # the same statement again is still a replay
        with pytest.raises(RelayPayError) as conflict:
            load(reference, corrected)
        assert (conflict.value.code, conflict.value.http_status) == (
            "STATEMENT_SOURCE_CONFLICT",
            409,
        )


def test_an_operator_reads_every_run_newest_first(
    factory: sessionmaker[Session], admin: TestClient, world: World
) -> None:
    paid, pairs = _world_with_payments(factory, "recon-run-counts")
    when = datetime.now(UTC)
    items = _exception_statement(pairs, when)
    first = _import_v1(factory, paid, _json_bytes(items), when=when)
    _run(factory, first)
    expected = _outcome(factory, first)
    statement, second, _ = _import_v2(factory, paid, _csv_bytes(items), when=when)

    with admin_client(console_user(factory, paid, role="DEVELOPER")) as client:
        runs = client.get(_runs_path(paid)).json()
        assert [item["id"] for item in runs] == [second.public_id, first.public_id]
        pending, completed = runs
        assert pending == {
            "id": second.public_id,
            "status": "PENDING",
            "algorithmVersion": 2,
            "statementImportId": statement.public_id,
            "provider": "PAYMENT_PROVIDER",
            "sourceReference": statement.source_reference,
            "sourceFormat": "CSV",
            "periodStart": statement.period_start.isoformat(),
            "periodEnd": statement.period_end.isoformat(),
            "itemsProcessed": 0,
            "itemsTotal": len(items),
            "matchedCount": 0,
            "mismatchCount": 0,
            "mismatchTypes": {},
            "errorCode": None,
            "createdAt": pending["createdAt"],
            "startedAt": None,
            "completedAt": None,
        }
        # Algorithm 1 stores its counts too.
        assert (completed["status"], completed["algorithmVersion"]) == ("COMPLETED", 1)
        assert completed["matchedCount"] == len(expected.matched_items)
        assert completed["mismatchCount"] == len(expected.mismatches)
        assert completed["itemsProcessed"] == completed["itemsTotal"] == len(items)
        assert client.get(_runs_path(paid, f"/{first.public_id}")).json() == completed
        assert len(client.get(_runs_path(paid), params={"limit": 1}).json()) == 1
        assert client.get(_runs_path(paid), params={"limit": 101}).status_code == 422

    # Another organisation sees neither the list entries nor the run.
    assert admin.get(_runs_path(world)).json() == []
    assert admin.get(_runs_path(world, f"/{first.public_id}")).status_code == 404


def test_a_run_finished_before_counts_were_stored_reports_none(
    factory: sessionmaker[Session], admin: TestClient, world: World
) -> None:
    when = datetime.now(UTC)
    run = _import_v1(factory, world, _json_bytes([_item(None, when=when)]), when=when)
    _run(factory, run)
    with factory() as session, session.begin():
        older = session.get_one(ReconciliationRun, run.id)
        older.progress_ordinal = older.matched_count = older.mismatch_count = 0

    body = admin.get(_runs_path(world, f"/{run.public_id}")).json()

    assert (body["matchedCount"], body["mismatchCount"]) == (None, None)
    assert (body["itemsProcessed"], body["itemsTotal"]) == (1, 1)


@pytest.mark.parametrize("algorithm", [1, 2])
def test_an_analyst_retries_a_failed_run(
    factory: sessionmaker[Session],
    admin: TestClient,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    algorithm: int,
) -> None:
    when = datetime.now(UTC)
    rows = [_item(None, when=when)]
    run = (
        _import_v1(factory, world, _json_bytes(rows), when=when)
        if algorithm == 1
        else _import_v2(factory, world, _csv_bytes(rows), when=when)[1]
    )
    retry = _runs_path(world, f"/{run.public_id}/retry")
    waiting = admin.post(retry)
    assert waiting.status_code == 409
    assert waiting.json()["error"]["code"] == "RECONCILIATION_RUN_NOT_FAILED"

    _fail(factory, run.id, monkeypatch)
    failed = admin.get(_runs_path(world, f"/{run.public_id}")).json()
    assert (failed["status"], failed["errorCode"]) == ("FAILED", "RECONCILIATION_FAILED")
    assert failed["completedAt"] is not None
    with admin_client(console_user(factory, world, role="VIEWER")) as viewer:
        assert viewer.post(retry).status_code == 403
    with admin_client(console_user(factory, world, role="OPERATIONS_ANALYST")) as analyst:
        accepted = analyst.post(retry)
    assert accepted.status_code == 202, accepted.text
    body = accepted.json()
    assert (body["status"], body["errorCode"], body["completedAt"]) == ("PENDING", None, None)
    _run(factory, run)
    done = admin.get(_runs_path(world, f"/{run.public_id}")).json()
    assert (done["status"], done["mismatchCount"], done["itemsProcessed"]) == ("COMPLETED", 1, 1)
    assert admin.post(retry).status_code == 409
    with factory() as session, session.begin():
        audit = session.scalars(
            select(AuditRecord).where(
                AuditRecord.target_id == run.public_id,
                AuditRecord.action == "RECONCILIATION_RUN_RETRIED",
            )
        ).one()
        assert audit.actor_id is not None
        assert audit.details == {"errorCode": "RECONCILIATION_FAILED"}


def test_a_failed_daily_import_is_finished_by_a_retry(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    _, start, _ = previous_utc_day(now)
    when = start + timedelta(hours=6)
    world = _world_with_yesterdays_payment(factory, "daily-run-failed", when)
    items = json.loads(_statement_for(factory, world, when))["items"]

    def import_day() -> ReconciliationRun:
        run_daily_statement_import(factory, fetch=lambda *_: iter(items), now=now)
        with factory() as session, session.begin():
            return session.scalars(
                select(ReconciliationRun).where(
                    ReconciliationRun.organisation_id == world.organisation_id
                )
            ).one()

    run = import_day()
    _fail(factory, run.id, monkeypatch)

    # The day's rows are stored, so the schedule leaves the failed run as it is.
    again = import_day()
    assert (again.id, again.status) == (run.id, "FAILED")
    with admin_client(console_user(factory, world, role="ORGANISATION_ADMIN")) as client:
        assert client.post(_runs_path(world, f"/{run.public_id}/retry")).status_code == 202
    _run(factory, run)
    assert _status(factory, run) == "COMPLETED"
    assert len(_outcome(factory, run).matched_items) == len(items)


def _account_wide_import(factory: sessionmaker[Session], world: World) -> ReconciliationRun:
    """A historical SYSTEM import that held every tenant's rows, matched."""
    day, start, end = previous_utc_day(datetime.now(UTC))
    row = _item(None, when=start + timedelta(hours=1))
    csv = json_statement_to_csv(_json_bytes([row]))
    with factory() as session, session.begin():
        run = import_streamed_statement_as_system(
            session,
            organisation_id=world.organisation_id,
            environment_id=world.environment_id,
            provider="PAYMENT_PROVIDER",
            source_reference=f"auto:{day.isoformat()}",
            period_start=start,
            period_end=end,
            body=io.BytesIO(csv),
            sha256=hashlib.sha256(csv).digest(),
        ).reconciliation_run
    _run(factory, run)
    return run


def test_historical_account_wide_runs_stay_out_of_tenant_reads(
    factory: sessionmaker[Session], admin: TestClient, world: World
) -> None:
    run = _account_wide_import(factory, world)

    assert admin.get(_runs_path(world)).json() == []
    assert admin.get(_runs_path(world, f"/{run.public_id}")).status_code == 404
    assert admin.post(_runs_path(world, f"/{run.public_id}/retry")).status_code == 404


def test_the_open_mismatch_gauge_leaves_out_what_no_operator_can_see(
    factory: sessionmaker[Session], world: World
) -> None:
    hidden = _account_wide_import(factory, world)
    metrics = OperationsMetrics()
    open_mismatches = (
        select(func.count())
        .select_from(ReconciliationMismatch)
        .where(ReconciliationMismatch.workflow_status == "OPEN")
    )
    with factory() as session, session.begin():
        # One snapshot, so mismatches other tests add meanwhile cannot change the comparison.
        session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        everything = session.scalar(open_mismatches)
        invisible = session.scalar(
            open_mismatches.where(ReconciliationMismatch.reconciliation_run_id == hidden.id)
        )
        refresh_operational_gauges(session, metrics)
    assert everything is not None and invisible == 1
    gauge = metrics.registry.get_sample_value(
        "relaypay_reconciliation_mismatches", {"status": "open"}
    )
    assert gauge is not None and gauge <= everything - invisible


@pytest.mark.parametrize("algorithm", [1, 2])
def test_an_operation_the_provider_never_received_is_not_reported_missing(
    factory: sessionmaker[Session], world: World, algorithm: int
) -> None:
    operation_id = authorize(factory, world, create_payment(factory, world))
    _crash_before_send(factory, world, operation_id)
    _lookup(factory, world, operation_id, FakeProvider(), grace=0)
    unsent_id = authorize(factory, world, create_payment(factory, world))
    when = datetime.now(UTC)
    rows: list[dict[str, Any]] = [_item(None, when=when)]
    run = (
        _import_v1(factory, world, _json_bytes(rows), when=when)
        if algorithm == 1
        else _import_v2(factory, world, _csv_bytes(rows), when=when)[1]
    )
    _run(factory, run)

    # RelayPay failed the first one on the provider's own signed "not found", so both agree.
    missing = {
        key
        for key, kind in _outcome(factory, run).types.items()
        if kind == "MISSING_PROVIDER_TRANSACTION"
    }
    assert missing == {f"operation:{unsent_id}:MISSING_PROVIDER_TRANSACTION"}
