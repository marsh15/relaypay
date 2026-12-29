import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from fastapi import Response
from fastapi.testclient import TestClient
from relaypay.config import get_settings
from relaypay.database import build_engine, build_session_factory
from relaypay.observability import service as observability_service
from relaypay.observability.models import RequestLog, UsageRollup
from relaypay.observability.service import record_request
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from starlette.requests import ClientDisconnect

from apps.api.main import create_app

pytestmark = pytest.mark.integration


def test_slow_request_logging_does_not_block_liveness(monkeypatch: pytest.MonkeyPatch) -> None:
    started, release = Event(), Event()

    def slow_record(*args: object, **kwargs: object) -> None:
        started.set()
        if not release.wait(10):
            raise RuntimeError("test did not release the logging worker")

    monkeypatch.setattr("apps.api.main.record_request", slow_record)
    with TestClient(create_app(get_settings())) as client, ThreadPoolExecutor() as pool:
        ordinary_request = pool.submit(client.get, "/api/not-present")
        try:
            assert started.wait(5)
            health = pool.submit(client.get, "/health/live")
            assert health.result(timeout=3).status_code == 200
            assert not ordinary_request.done()
        finally:
            release.set()
        assert ordinary_request.result(timeout=5).status_code == 404


def test_actual_api_uses_bounded_route_and_method_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(observability_service, "_PRUNE_PROBABILITY", 0.0)
    app = create_app(get_settings())
    prefix = f"req_bounded_{uuid.uuid4().hex}"
    with TestClient(app) as client:
        for index, (method, path) in enumerate(
            [
                ("GET", "/api/missing-a"),
                ("GET", "/api/missing-b"),
                ("PROBEA", "/api/missing-c"),
                ("PROBEB", "/api/missing-d"),
                ("GET", "/api/v1/payment_intents/pi_a/evidence"),
                ("GET", "/api/v1/payment_intents/pi_b/evidence"),
            ]
        ):
            response = client.request(method, path, headers={"X-Request-ID": f"{prefix}_{index}"})
            assert response.status_code in {401, 404}
        with app.state.session_factory() as session, session.begin():
            logs = list(
                session.scalars(select(RequestLog).where(RequestLog.request_id.startswith(prefix)))
            )
            assert len(logs) == 6
            assert {row.route for row in logs} == {
                "unmatched",
                "/api/v1/payment_intents/{payment_id}/evidence",
            }
            assert {row.method for row in logs} == {"GET", "OTHER"}
            rollups = list(
                session.scalars(
                    select(UsageRollup).where(
                        UsageRollup.route == "unmatched", UsageRollup.method == "OTHER"
                    )
                )
            )
            assert rollups and sum(row.request_count for row in rollups) >= 2
            session.execute(delete(RequestLog).where(RequestLog.request_id.startswith(prefix)))


def test_reused_request_id_does_not_drop_another_requests_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(observability_service, "_PRUNE_PROBABILITY", 0.0)
    settings = get_settings()
    engine = build_engine(
        settings.RELAYPAY_DATABASE_URL.get_secret_value(),
        application_name="relaypay-m7-request-id-collision-test",
    )
    factory = build_session_factory(engine)
    request_id = f"req_collision_{uuid.uuid4().hex}"
    route = f"/m7-collision/{uuid.uuid4().hex}"
    try:
        # An anonymous caller registers the id first; a tenant then sends the same id.
        record_request(
            factory,
            request_id=request_id,
            organisation_id=None,
            environment_id=None,
            method="GET",
            route=route,
            status_code=401,
            duration_ms=1,
            retention=settings.REQUEST_LOG_RETENTION,
        )
        tenant = uuid.uuid4()
        record_request(
            factory,
            request_id=request_id,
            organisation_id=tenant,
            environment_id=None,
            method="POST",
            route=route,
            status_code=200,
            duration_ms=2,
            retention=settings.REQUEST_LOG_RETENTION,
        )
        with factory() as session, session.begin():
            logs = list(
                session.scalars(select(RequestLog).where(RequestLog.request_id == request_id))
            )
            assert {row.organisation_id for row in logs} == {None, tenant}
            tenant_rollups = session.scalar(
                select(func.sum(UsageRollup.request_count)).where(
                    UsageRollup.route == route,
                    UsageRollup.scope_key == f"{tenant}:none",
                )
            )
            assert tenant_rollups == 1
            session.execute(delete(RequestLog).where(RequestLog.request_id == request_id))
            session.execute(delete(UsageRollup).where(UsageRollup.route == route))
    finally:
        engine.dispose()


def test_request_metadata_is_bounded_and_rolls_up_without_sensitive_material(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(observability_service, "_PRUNE_PROBABILITY", 1.0)
    settings = get_settings()
    engine = build_engine(
        settings.RELAYPAY_DATABASE_URL.get_secret_value(),
        application_name="relaypay-m7-observability-test",
    )
    factory = build_session_factory(engine)
    route = f"/m7-proof/{uuid.uuid4().hex}"
    try:
        for index in range(3):
            record_request(
                factory,
                request_id=f"req_m7_{uuid.uuid4().hex}",
                organisation_id=None,
                environment_id=None,
                method="POST",
                route=route,
                status_code=200,
                duration_ms=index + 1,
                retention=2,
            )
        with factory() as session, session.begin():
            logs = list(session.scalars(select(RequestLog).where(RequestLog.route == route)))
            rollup = session.scalar(select(UsageRollup).where(UsageRollup.route == route))
            assert len(logs) == 2
            assert rollup is not None
            assert rollup.request_count == 3
            assert rollup.duration_ms_total == 6
            assert rollup.duration_ms_max == 3
            columns = set(RequestLog.__table__.columns.keys())
            assert not columns.intersection(
                {"authorization", "headers", "cookies", "body", "api_key", "secret"}
            )
            session.execute(delete(RequestLog).where(RequestLog.route == route))
            session.execute(delete(UsageRollup).where(UsageRollup.route == route))
            assert session.scalar(select(func.count()).select_from(RequestLog)) is not None
    finally:
        engine.dispose()


def test_retention_prune_runs_probabilistically(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(observability_service, "_PRUNE_PROBABILITY", 0.0)
    settings = get_settings()
    engine = build_engine(
        settings.RELAYPAY_DATABASE_URL.get_secret_value(),
        application_name="relaypay-m7-observability-test",
    )
    factory = build_session_factory(engine)
    route = f"/m7-prune-proof/{uuid.uuid4().hex}"
    try:
        for index in range(4):
            record_request(
                factory,
                request_id=f"req_m7_{uuid.uuid4().hex}",
                organisation_id=None,
                environment_id=None,
                method="POST",
                route=route,
                status_code=200,
                duration_ms=index + 1,
                retention=2,
            )
        with factory() as session, session.begin():
            logs = list(session.scalars(select(RequestLog).where(RequestLog.route == route)))
            assert len(logs) == 4
            session.execute(delete(RequestLog).where(RequestLog.route == route))
            session.execute(delete(UsageRollup).where(UsageRollup.route == route))
    finally:
        engine.dispose()


def test_an_unhandled_error_is_still_counted_and_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(observability_service, "_PRUNE_PROBABILITY", 0.0)
    app = create_app(get_settings())

    @app.get("/test-only/boom")
    def boom() -> None:
        raise RuntimeError("synthetic failure")

    @app.get("/test-only/gone")
    def gone() -> None:
        raise ClientDisconnect

    prefix = f"req_boom_{uuid.uuid4().hex}"
    with TestClient(app, raise_server_exceptions=False) as client:
        for path in ("boom", "gone"):
            client.get(f"/test-only/{path}", headers={"X-Request-ID": f"{prefix}_{path}"})
        with app.state.session_factory() as session, session.begin():
            rows = session.scalars(
                select(RequestLog).where(RequestLog.request_id.startswith(prefix))
            ).all()
            # An abandoned upload is not a server error.
            assert {(row.route, row.status_code) for row in rows} == {
                ("/test-only/boom", 500),
                ("/test-only/gone", 499),
            }
            session.execute(delete(RequestLog).where(RequestLog.request_id.startswith(prefix)))


def test_requests_in_one_hour_share_an_exact_rollup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(observability_service, "_PRUNE_PROBABILITY", 0.0)
    settings = get_settings()
    engine = build_engine(
        settings.RELAYPAY_DATABASE_URL.get_secret_value(),
        application_name="relaypay-m7-rollup-test",
    )
    factory = build_session_factory(engine)
    route = f"/m7-rollup/{uuid.uuid4().hex}"
    organisation_id, environment_id = uuid.uuid4(), uuid.uuid4()
    hour = datetime(2026, 3, 1, 9, tzinfo=UTC)

    def record(duration_ms: int, recorded_at: datetime, status_code: int = 200) -> None:
        record_request(
            factory,
            request_id=f"req_{duration_ms}",
            organisation_id=organisation_id,
            environment_id=environment_id,
            method="GET",
            route=route,
            status_code=status_code,
            duration_ms=duration_ms,
            retention=settings.REQUEST_LOG_RETENTION,
            recorded_at=recorded_at,
        )

    def rollup_at(bucket: datetime) -> UsageRollup:
        with factory() as session, session.begin():
            return session.scalars(
                select(UsageRollup).where(
                    UsageRollup.route == route,
                    UsageRollup.bucket_start == bucket,
                    UsageRollup.status_class == "2xx",
                )
            ).one()

    try:
        record(9, hour + timedelta(minutes=10))
        first = rollup_at(hour)
        assert (first.request_count, first.duration_ms_total, first.duration_ms_max) == (1, 9, 9)
        assert first.scope_key == f"{organisation_id}:{environment_id}"

        # A shorter request leaves the maximum alone.
        second_at = hour + timedelta(minutes=50, microseconds=7)
        record(4, second_at)
        second = rollup_at(hour)
        assert second.id == first.id
        assert (second.request_count, second.duration_ms_total, second.duration_ms_max) == (
            2,
            13,
            9,
        )
        assert second.updated_at == second_at != first.updated_at
        assert second.created_at == first.created_at

        # Another status class and another hour each have their own row.
        record(5, second_at, status_code=404)
        record(6, hour + timedelta(hours=1))
        assert rollup_at(hour).request_count == 2
        assert rollup_at(hour + timedelta(hours=1)).request_count == 1

        # The first of these creates the row while the others wait for it.
        busy = hour + timedelta(hours=2)
        durations = list(range(1, 61))
        with ThreadPoolExecutor(12) as pool:
            list(pool.map(lambda duration: record(duration, busy), durations))
        crowded = rollup_at(busy)
        assert crowded.request_count == len(durations)
        assert crowded.duration_ms_total == sum(durations)
        assert crowded.duration_ms_max == max(durations)
        with factory() as session, session.begin():
            logged = session.scalar(
                select(func.count()).select_from(RequestLog).where(RequestLog.route == route)
            )
            assert logged == 4 + len(durations)
    finally:
        with factory() as session, session.begin():
            session.execute(delete(RequestLog).where(RequestLog.route == route))
            session.execute(delete(UsageRollup).where(UsageRollup.route == route))
        engine.dispose()


def test_recorded_values_are_cut_to_fit_and_written_together(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(observability_service, "_PRUNE_PROBABILITY", 0.0)
    settings = get_settings()
    engine = build_engine(
        settings.RELAYPAY_DATABASE_URL.get_secret_value(),
        application_name="relaypay-m7-values-test",
    )
    factory = build_session_factory(engine)
    route = f"/m7-values/{uuid.uuid4().hex}/{'r' * 300}"
    stored_route = route[:256]

    def record(status_code: int) -> None:
        record_request(
            factory,
            request_id="q" * 200,
            organisation_id=None,
            environment_id=None,
            method="PROBE",
            route=route,
            status_code=status_code,
            duration_ms=-5,
            retention=settings.REQUEST_LOG_RETENTION,
        )

    try:
        # The table refuses this status, so its rollup must not be counted either.
        with pytest.raises(IntegrityError):
            record(99)
        with factory() as session, session.begin():
            assert not session.scalars(
                select(UsageRollup).where(UsageRollup.route == stored_route)
            ).all()

        before = datetime.now(UTC)
        record(503)
        with factory() as session, session.begin():
            log = session.scalars(select(RequestLog).where(RequestLog.route == stored_route)).one()
            rollup = session.scalars(
                select(UsageRollup).where(UsageRollup.route == stored_route)
            ).one()
        assert (log.request_id, log.method, log.status_code) == ("q" * 96, "OTHER", 503)
        assert (log.organisation_id, log.environment_id, log.duration_ms) == (None, None, 0)
        assert abs(log.created_at - before) < timedelta(minutes=1)
        assert (rollup.scope_key, rollup.method) == ("anonymous:none", "OTHER")
        assert (rollup.status_class, rollup.duration_ms_total) == ("5xx", 0)
    finally:
        with factory() as session, session.begin():
            session.execute(delete(RequestLog).where(RequestLog.route == stored_route))
            session.execute(delete(UsageRollup).where(UsageRollup.route == stored_route))
        engine.dispose()


def test_a_refused_log_write_does_not_fail_the_request(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(observability_service, "_PRUNE_PROBABILITY", 0.0)
    app = create_app(get_settings())

    @app.get("/test-only/odd-status")
    def odd_status() -> Response:
        return Response("answered", status_code=700)  # request_logs accepts 100 to 599

    prefix = f"req_refused_{uuid.uuid4().hex}"
    with TestClient(app) as client:
        refused = client.get("/test-only/odd-status", headers={"X-Request-ID": f"{prefix}_odd"})
        assert (refused.status_code, refused.text) == (700, "answered")
        assert f"request_metadata_persistence_failed request_id={prefix}_odd" in caplog.text
        client.get("/api/not-present", headers={"X-Request-ID": f"{prefix}_next"})
        with app.state.session_factory() as session, session.begin():
            written = session.scalars(
                select(RequestLog.request_id).where(RequestLog.request_id.startswith(prefix))
            ).all()
            assert written == [f"{prefix}_next"]
            session.execute(delete(RequestLog).where(RequestLog.request_id.startswith(prefix)))
