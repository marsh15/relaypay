"""M18 T18.2: the daily automatic statement import."""

import hashlib
import io
import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from relaypay.errors import RelayPayError
from relaypay.identity.models import AuditRecord, Environment
from relaypay.operations.service import list_operations_resource
from relaypay.provider_operations.models import ProviderOperation
from relaypay.reconciliation import schedule
from relaypay.reconciliation.models import (
    ReconciliationMismatch,
    ReconciliationRun,
    StatementImport,
    StatementItem,
)
from relaypay.reconciliation.scale import import_streamed_statement_as_system
from relaypay.reconciliation.schedule import (
    CATCH_UP_DAYS,
    StatementFetcher,
    json_statement_to_csv,
    previous_utc_day,
)
from relaypay.reconciliation.service import (
    acknowledge_mismatch,
    claim_reconciliation_run,
    list_mismatches,
    process_reconciliation_claim,
)
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.world import World, authorize, build_world, capture, create_payment, dispatch

pytestmark = pytest.mark.integration


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("reconciliation-schedule-tests", pool_size=6) as session_factory:
        yield session_factory


def _created_at(factory: sessionmaker[Session], world: World, when: datetime) -> None:
    with factory() as session, session.begin():
        session.execute(
            update(Environment)
            .where(Environment.id == world.environment_id)
            .values(created_at=when)
        )


def _world_with_yesterdays_payment(
    factory: sessionmaker[Session], label: str, yesterday: datetime
) -> World:
    world = build_world(factory, label=label)
    provider = FakeProvider()
    # No environment is younger than its operations.
    _created_at(factory, world, yesterday - timedelta(hours=1))
    payment_id = create_payment(factory, world)
    for command in (authorize, capture):
        operation_id = command(factory, world, payment_id)
        # Backdate before dispatch: a finished operation can no longer be edited.
        with factory() as session, session.begin():
            session.execute(
                update(ProviderOperation)
                .where(ProviderOperation.public_id == operation_id)
                .values(created_at=yesterday)
            )
        dispatch(factory, world, operation_id, provider)
    return world


def _older_days(now: datetime, *, but: tuple[date, ...] = ()) -> set[date]:
    yesterday, _, _ = previous_utc_day(now)
    days = {yesterday - timedelta(days=age) for age in range(1, CATCH_UP_DAYS)}
    return days - set(but)


def run_daily_statement_import(
    factory: sessionmaker[Session], *, fetch: StatementFetcher, now: datetime
) -> int:
    """Import yesterday: the older days have had their turn, whatever other tests left there."""
    return schedule.run_daily_statement_import(
        factory, fetch=fetch, now=now, tried=_older_days(now)
    )


def _statement_for(factory: sessionmaker[Session], world: World, when: datetime) -> bytes:
    with factory() as session, session.begin():
        operations = list(
            session.scalars(
                select(ProviderOperation).where(
                    ProviderOperation.organisation_id == world.organisation_id
                )
            )
        )
        items = [
            {
                "providerItemId": f"prov_{operation.public_id}",
                "stableKey": operation.stable_provider_key,
                "operationKind": operation.kind,
                "amount": 100_000,
                "currency": "INR",
                "status": "SUCCEEDED",
                "occurredAt": when.isoformat(),
            }
            for operation in operations
        ]
    return json.dumps({"items": items}).encode()


def test_previous_utc_day_is_the_whole_day_before_now() -> None:
    day, start, end = previous_utc_day(datetime(2026, 11, 19, 0, 5, tzinfo=UTC))
    assert day.isoformat() == "2026-11-18"
    assert (start.isoformat(), end.isoformat()) == (
        "2026-11-18T00:00:00+00:00",
        "2026-11-19T00:00:00+00:00",
    )


def test_json_export_becomes_the_streamed_csv() -> None:
    raw = json.dumps(
        {
            "items": [
                {
                    "providerItemId": "p1",
                    "stableKey": "capture:pay_1",
                    "operationKind": "CAPTURE",
                    "amount": 5,
                    "currency": "INR",
                    "status": "SUCCEEDED",
                    "occurredAt": "2026-11-18T10:00:00+00:00",
                }
            ]
        }
    ).encode()
    lines = json_statement_to_csv(raw).decode().splitlines()
    assert lines[0] == "providerItemId,stableKey,operationKind,amount,currency,status,occurredAt"
    assert lines[1] == "p1,capture:pay_1,CAPTURE,5,INR,SUCCEEDED,2026-11-18T10:00:00+00:00"


def test_daily_import_runs_once_per_day_and_audits_as_system(
    factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC)
    day, start, _ = previous_utc_day(now)
    yesterday = start + timedelta(hours=12)
    world = _world_with_yesterdays_payment(factory, "schedule-once", yesterday)
    # A quiet environment that existed yesterday never gets an import, so the day stays open.
    _created_at(factory, build_world(factory, label="schedule-once-quiet"), start)
    statement = _statement_for(factory, world, yesterday)
    calls: list[str] = []

    def fetch(
        reference: str, period_start: datetime, period_end: datetime
    ) -> Iterator[dict[str, object]]:
        calls.append(reference)
        assert (period_start, period_end - period_start) == (start, timedelta(days=1))
        yield from json.loads(statement)["items"]

    first = run_daily_statement_import(factory, fetch=fetch, now=now)
    second = run_daily_statement_import(factory, fetch=fetch, now=now)

    assert first >= 1 and second == 0
    assert calls == [f"auto:{day.isoformat()}"] * 2  # provider rows can discover new owners
    with factory() as session, session.begin():
        statement_import = session.scalar(
            select(StatementImport).where(StatementImport.organisation_id == world.organisation_id)
        )
        assert statement_import is not None
        assert statement_import.source_reference == f"auto-scoped:{day.isoformat()}"
        assert statement_import.streamed
        run = session.scalar(
            select(ReconciliationRun).where(
                ReconciliationRun.statement_import_id == statement_import.id
            )
        )
        assert run is not None and run.algorithm_version == 2 and run.status == "PENDING"
        assert (
            session.scalar(
                select(func.count())
                .select_from(StatementItem)
                .where(StatementItem.statement_import_id == statement_import.id)
            )
            == 2
        )
        audit = session.scalar(
            select(AuditRecord).where(
                AuditRecord.organisation_id == world.organisation_id,
                AuditRecord.action == "STATEMENT_IMPORTED",
            )
        )
        assert audit is not None
        assert (audit.actor_type, audit.actor_id) == ("SYSTEM", None)


def test_an_environment_with_no_activity_yesterday_is_not_imported(
    factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC)
    _, start, _ = previous_utc_day(now)
    quiet = build_world(factory, label="schedule-quiet")  # no operations at all
    active = _world_with_yesterdays_payment(factory, "schedule-active", start + timedelta(hours=3))
    statement = _statement_for(factory, active, start + timedelta(hours=3))

    run_daily_statement_import(
        factory, fetch=lambda *_: iter(json.loads(statement)["items"]), now=now
    )

    with factory() as session, session.begin():
        imported = set(
            session.scalars(
                select(StatementImport.organisation_id).where(
                    StatementImport.organisation_id.in_(
                        [quiet.organisation_id, active.organisation_id]
                    )
                )
            )
        )
    assert imported == {active.organisation_id}


def test_provider_rows_find_owners_across_midnight_and_across_batches(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    _, start, _ = previous_utc_day(now)
    world = _world_with_yesterdays_payment(
        factory, "schedule-cross-midnight", start - timedelta(seconds=1)
    )
    items = json.loads(_statement_for(factory, world, start))["items"]
    monkeypatch.setattr(schedule, "_OWNERSHIP_BATCH_SIZE", 1)

    run_daily_statement_import(factory, fetch=lambda *_: iter(items), now=now)
    assert run_daily_statement_import(factory, fetch=lambda *_: iter(items), now=now) == 0

    with factory() as session, session.begin():
        keys = session.scalars(
            select(StatementItem.stable_key).where(
                StatementItem.environment_id == world.environment_id
            )
        ).all()
    assert sorted(keys) == sorted(item["stableKey"] for item in items)


def test_shared_provider_statement_is_partitioned_by_operation_owner(
    factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC)
    _, start, _ = previous_utc_day(now)
    when = start + timedelta(hours=8)
    first = _world_with_yesterdays_payment(factory, "schedule-owner-1", when)
    second = _world_with_yesterdays_payment(factory, "schedule-owner-2", when)
    empty = _world_with_yesterdays_payment(factory, "schedule-no-provider-match", when)
    owners = {
        world.environment_id: json.loads(_statement_for(factory, world, when))["items"]
        for world in (first, second)
    }
    unrelated = {**owners[first.environment_id][0], "stableKey": "unidentified-provider-item"}
    unrelated["providerItemId"] = "unidentified-provider-item"
    raw = json.dumps(
        {"items": [*owners[first.environment_id], *owners[second.environment_id], unrelated]}
    )

    run_daily_statement_import(factory, fetch=lambda *_: iter(json.loads(raw)["items"]), now=now)

    with factory() as session, session.begin():
        for world in (first, second, empty):
            statement = session.scalar(
                select(StatementImport).where(
                    StatementImport.environment_id == world.environment_id
                )
            )
            assert statement is not None
            keys = set(
                session.scalars(
                    select(StatementItem.stable_key).where(
                        StatementItem.statement_import_id == statement.id
                    )
                )
            )
            assert keys == {item["stableKey"] for item in owners.get(world.environment_id, [])}
        empty_run_id = session.scalar(
            select(ReconciliationRun.id).where(
                ReconciliationRun.environment_id == empty.environment_id
            )
        )
    assert empty_run_id is not None
    claim = claim_reconciliation_run(factory, run_id=empty_run_id)
    assert claim is not None and process_reconciliation_claim(factory, claim)
    with factory() as session, session.begin():
        assert list(
            session.scalars(
                select(ReconciliationMismatch.mismatch_type).where(
                    ReconciliationMismatch.reconciliation_run_id == empty_run_id,
                )
            )
        ) == ["MISSING_PROVIDER_TRANSACTION", "MISSING_PROVIDER_TRANSACTION"]


def test_historical_account_wide_import_stays_out_of_tenant_reads(
    factory: sessionmaker[Session],
) -> None:
    day, start, end = previous_utc_day(datetime.now(UTC))
    when = start + timedelta(hours=9)
    owner = _world_with_yesterdays_payment(factory, "legacy-statement-owner", when)
    other = _world_with_yesterdays_payment(factory, "legacy-statement-other", when)
    csv = json_statement_to_csv(_statement_for(factory, other, when))
    with factory() as session, session.begin():
        legacy = import_streamed_statement_as_system(
            session,
            organisation_id=owner.organisation_id,
            environment_id=owner.environment_id,
            provider="PAYMENT_PROVIDER",
            source_reference=f"auto:{day.isoformat()}",
            period_start=start,
            period_end=end,
            body=io.BytesIO(csv),
            sha256=hashlib.sha256(csv).digest(),
        )

    claim = claim_reconciliation_run(factory, run_id=legacy.reconciliation_run.id)
    assert claim is not None and process_reconciliation_claim(factory, claim)
    with factory() as session, session.begin():
        mismatch_id = session.scalar(
            select(ReconciliationMismatch.public_id)
            .where(
                ReconciliationMismatch.reconciliation_run_id == claim.run_id,
            )
            .limit(1)
        )
        assert mismatch_id is not None
        scope = {
            "environment_public_id": owner.environment_public_id,
            "principal": owner.admin_principal,
        }
        assert list_mismatches(session, **scope) == []
        page = list_operations_resource(
            session,
            **scope,
            resource="reconciliation",
            limit=10,
            after=None,
            cursor_secret="test",
        )
        assert page.data == []
        with pytest.raises(RelayPayError) as refused:
            acknowledge_mismatch(session, **scope, mismatch_public_id=mismatch_id, note="Reviewed")
        assert refused.value.http_status == 404


def test_a_failing_environment_does_not_stop_the_others(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    _, start, _ = previous_utc_day(now)
    when = start + timedelta(hours=6)
    broken = _world_with_yesterdays_payment(factory, "schedule-broken", when)
    healthy = _world_with_yesterdays_payment(factory, "schedule-healthy", when)
    statement = _statement_for(factory, healthy, when)
    real = schedule.import_streamed_statement_as_system

    def flaky(session: Session, **kwargs: Any) -> Any:
        if kwargs["environment_id"] == broken.environment_id:
            raise RuntimeError("simulated failure for one environment")
        return real(session, **kwargs)

    monkeypatch.setattr(schedule, "import_streamed_statement_as_system", flaky)

    created = run_daily_statement_import(
        factory, fetch=lambda *_: iter(json.loads(statement)["items"]), now=now
    )

    assert created >= 1
    with factory() as session, session.begin():
        imported = set(
            session.scalars(
                select(StatementImport.organisation_id).where(
                    StatementImport.organisation_id.in_(
                        [broken.organisation_id, healthy.organisation_id]
                    )
                )
            )
        )
    assert imported == {healthy.organisation_id}


def _imported_days(factory: sessionmaker[Session], world: World) -> list[str]:
    with factory() as session, session.begin():
        return list(
            session.scalars(
                select(StatementImport.source_reference)
                .where(StatementImport.environment_id == world.environment_id)
                .order_by(StatementImport.source_reference)
            )
        )


def test_a_missed_day_is_caught_up_oldest_first_one_export_per_run(
    factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC)
    yesterday, start, _ = previous_utc_day(now)
    missed = [yesterday - timedelta(days=3), yesterday - timedelta(days=2)]
    noons = [start + timedelta(hours=12) - timedelta(days=age) for age in (3, 2)]
    worlds = [
        _world_with_yesterdays_payment(factory, f"schedule-missed-{index}", noon)
        for index, noon in enumerate(noons)
    ]
    items = [
        (noon, item)
        for world, noon in zip(worlds, noons, strict=True)
        for item in json.loads(_statement_for(factory, world, noon))["items"]
    ]
    fetched: list[str] = []

    def fetch(reference: str, first: datetime, last: datetime) -> Iterator[dict[str, object]]:
        fetched.append(reference)
        assert last - first == timedelta(days=1)
        return (item for noon, item in items if first <= noon < last)

    tried = _older_days(now, but=(missed[0], missed[1]))
    counts = [
        schedule.run_daily_statement_import(factory, fetch=fetch, now=now, tried=tried)
        for _ in range(3)
    ]

    assert fetched == [f"auto:{day.isoformat()}" for day in (*missed, yesterday)]
    assert counts[0] >= 1 and counts[1] >= 1
    for world, day in zip(worlds, missed, strict=True):
        assert _imported_days(factory, world) == [f"auto-scoped:{day.isoformat()}"]


def test_a_day_that_keeps_failing_does_not_block_the_next_one(
    factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC)
    yesterday, start, _ = previous_utc_day(now)
    broken = yesterday - timedelta(days=4)
    _world_with_yesterdays_payment(factory, "schedule-poison", start - timedelta(days=4, hours=-9))
    fetched: list[str] = []

    def fetch(reference: str, *_: datetime) -> Iterator[dict[str, object]]:
        fetched.append(reference)
        if reference == f"auto:{broken.isoformat()}":
            raise RuntimeError("the provider cannot export this day")
        return iter(())

    tried = _older_days(now, but=(broken,))
    with pytest.raises(RuntimeError):
        schedule.run_daily_statement_import(factory, fetch=fetch, now=now, tried=tried)
    schedule.run_daily_statement_import(factory, fetch=fetch, now=now, tried=tried)

    assert fetched == [f"auto:{broken.isoformat()}", f"auto:{yesterday.isoformat()}"]


def test_catch_up_ignores_days_out_of_reach_and_days_before_the_environment(
    factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC)
    yesterday, start, end = previous_utc_day(now)
    # Too old: if the window reached this day it would be the oldest missing one.
    _world_with_yesterdays_payment(
        factory, "schedule-too-old", start - timedelta(days=CATCH_UP_DAYS, hours=-6)
    )
    young = _world_with_yesterdays_payment(factory, "schedule-young", start + timedelta(hours=6))
    _created_at(factory, young, end + timedelta(minutes=1))
    with factory() as session, session.begin():
        pending, _ = schedule._pending_scopes(session, yesterday, start, end)
    assert (young.organisation_id, young.environment_id) not in pending
    fetched: list[str] = []

    def fetch(reference: str, *_: datetime) -> Iterator[dict[str, object]]:
        fetched.append(reference)
        return iter(())

    # An environment that existed yesterday keeps yesterday itself worth asking about.
    _world_with_yesterdays_payment(factory, "schedule-in-reach", start + timedelta(hours=6))
    run_daily_statement_import(factory, fetch=fetch, now=now)

    assert fetched == [f"auto:{yesterday.isoformat()}"]
    assert _imported_days(factory, young) == []
