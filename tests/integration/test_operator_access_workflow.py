"""Connector, membership, API-key, sign-in and risk-review requests that overlap or are refused."""

import importlib.util
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from relaypay.config import get_settings
from relaypay.connectors.models import (
    Connector,
    ConnectorHealthObservation,
    ConnectorVersion,
)
from relaypay.connectors.service import (
    IssuedConnectorVersion,
    activate_connector_version,
    create_connector_version,
    verify_connector_version,
)
from relaypay.errors import RelayPayError
from relaypay.identity import security
from relaypay.identity.models import APIKey, OrganisationMembership, User
from relaypay.identity.security import Principal
from relaypay.identity.service import rotate_api_key, set_membership
from relaypay.provider_operations.service_types import ProviderObservation
from relaypay.risk_review.service import PreparedReview, prepare_review, store_snapshot
from relaypay.risk_review.snapshot import DeterministicSiteSnapshotSource
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from tests.integration.test_m5_connectors import HealthyAdapter
from tests.support.db import relaypay_factory, require_postgres
from tests.support.operator_http import PASSWORD, admin_client, console_user
from tests.support.overlap import overlapping
from tests.support.world import World, build_world

pytestmark = [pytest.mark.integration, pytest.mark.concurrency]

APPLICATION = "operator-access-workflow"


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory(APPLICATION, pool_size=8) as session_factory:
        yield session_factory


@pytest.fixture
def world(factory: sessionmaker[Session]) -> World:
    return build_world(factory, label="access")


def _connector_version(
    session: Session, world: World, reference: str, *, kind: str = "PAYMENT"
) -> IssuedConnectorVersion:
    return create_connector_version(
        session,
        principal=world.admin_principal,
        environment_public_id=world.environment_public_id,
        reference=reference,
        kind=kind,
        base_url="http://provider.test",
        capabilities=["payments.effects"],
        timeout_ms=1000,
        encryption_key="operator-connector-encryption",
    )


def _verified_versions(factory: sessionmaker[Session], world: World, count: int) -> list[str]:
    reference = f"payment-{uuid.uuid4().hex}"
    versions: list[str] = []
    for _ in range(count):
        with factory() as session, session.begin():
            versions.append(_connector_version(session, world, reference).version_public_id)
        verify_connector_version(
            factory,
            principal=world.admin_principal,
            environment_public_id=world.environment_public_id,
            version_public_id=versions[-1],
            adapter=HealthyAdapter(),
        )
    return versions


def _statuses(factory: sessionmaker[Session], versions: list[str]) -> list[str]:
    with factory() as session, session.begin():
        rows = dict(
            session.execute(
                select(ConnectorVersion.public_id, ConnectorVersion.status).where(
                    ConnectorVersion.public_id.in_(versions)
                )
            )
            .tuples()
            .all()
        )
    return [rows[item] for item in versions]


def test_overlapping_activations_leave_one_active_version(
    factory: sessionmaker[Session], world: World
) -> None:
    versions = _verified_versions(factory, world, 3)

    def activate(session: Session, version: str) -> None:
        activate_connector_version(
            session,
            principal=world.admin_principal,
            environment_public_id=world.environment_public_id,
            version_public_id=version,
        )

    def second() -> None:
        with factory() as session, session.begin():
            activate(session, versions[2])

    with factory() as session, session.begin():
        activate(session, versions[0])
    overlapping(factory, APPLICATION, lambda session: activate(session, versions[1]), second)
    assert _statuses(factory, versions) == ["REVOKED", "REVOKED", "ACTIVE"]

    # The index refuses a second ACTIVE version even from code that forgets the lock.
    with pytest.raises(IntegrityError), factory() as session, session.begin():
        session.execute(
            update(ConnectorVersion)
            .where(ConnectorVersion.public_id == versions[0])
            .values(status="ACTIVE")
        )


def test_overlapping_first_versions_share_one_connector(
    factory: sessionmaker[Session], world: World
) -> None:
    reference = f"payment-{uuid.uuid4().hex}"

    def second() -> int:
        with factory() as session, session.begin():
            return _connector_version(session, world, reference).version

    assert (
        overlapping(factory, APPLICATION, lambda s: _connector_version(s, world, reference), second)
        == 2
    )


def test_an_unreachable_connector_is_recorded_as_a_failed_check(
    factory: sessionmaker[Session], world: World
) -> None:
    with factory() as session, session.begin():
        issued = _connector_version(session, world, f"payment-{uuid.uuid4().hex}")

    class Unreachable(HealthyAdapter):
        def health(self) -> ProviderObservation:
            raise httpx.ConnectError("connection refused")

    with pytest.raises(RelayPayError) as refused:
        verify_connector_version(
            factory,
            principal=world.admin_principal,
            environment_public_id=world.environment_public_id,
            version_public_id=issued.version_public_id,
            adapter=Unreachable(),
        )
    assert (refused.value.code, refused.value.http_status) == ("CONNECTOR_VERIFICATION_FAILED", 409)
    with factory() as session, session.begin():
        observation = session.scalars(
            select(ConnectorHealthObservation)
            .join(Connector, Connector.id == ConnectorHealthObservation.connector_id)
            .where(Connector.public_id == issued.connector_public_id)
        ).one()
        assert observation.status == "UNAVAILABLE"


def test_admin_routes_refuse_bad_connector_and_key_requests(
    factory: sessionmaker[Session], world: World
) -> None:
    email = console_user(factory, world, role="ORGANISATION_ADMIN")
    base = f"/api/admin/v1/environments/{world.environment_public_id}"
    with factory() as session, session.begin():
        bank = _connector_version(session, world, f"bank-{uuid.uuid4().hex}", kind="BANK")
        key = session.scalars(
            select(APIKey).where(APIKey.organisation_id == world.organisation_id)
        ).one()
        key.scopes = ["reports:read"]  # stored before scopes were restricted
        key_id = key.public_id

    with admin_client(email) as client:
        mismatch = client.post(
            f"{base}/connector-versions/{bank.version_public_id}/verify", json={"kind": "PAYMENT"}
        )
        assert mismatch.status_code == 409, mismatch.text
        assert mismatch.json()["error"]["code"] == "CONNECTOR_KIND_MISMATCH"

        too_long = client.post(
            f"{base}/connector-versions",
            json={
                "reference": f"payment-{uuid.uuid4().hex}",
                "kind": "PAYMENT",
                "baseUrl": "http://provider.test",
                "capabilities": [f"capability-{index}-{'x' * 60}" for index in range(4)],
                "timeoutMs": 1000,
            },
        )
        assert too_long.status_code == 422, too_long.text
        assert too_long.json()["error"]["code"] == "CONNECTOR_CAPABILITIES_TOO_LONG"

        created = client.post(
            f"{base}/api-keys", json={"name": "Typo", "scopes": ["payments:wirte"]}
        )
        assert created.status_code == 422, created.text
        changed = client.patch(f"{base}/api-keys/{key_id}/scopes", json={"scopes": ["admin"]})
        assert changed.status_code == 422, changed.text
        allowed = client.patch(
            f"{base}/api-keys/{key_id}/scopes",
            json={"scopes": ["customers:write", "payments:read", "payments:write"]},
        )
        assert allowed.status_code == 200, allowed.text


def test_a_commerce_connector_is_verified_against_the_commerce_service(
    factory: sessionmaker[Session], world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    email = console_user(factory, world, role="ORGANISATION_ADMIN")
    base = f"/api/admin/v1/environments/{world.environment_public_id}/connector-versions"
    with factory() as session, session.begin():
        issued = _connector_version(session, world, f"commerce-{uuid.uuid4().hex}", kind="COMMERCE")
    asked: list[str] = []

    def health(url: str, **_: object) -> httpx.Response:
        asked.append(url)
        return httpx.Response(200, json={"status": "healthy", "capability": "commerce.orders"})

    monkeypatch.setattr("relaypay.connectors.adapters.httpx.get", health)
    with admin_client(email) as client:
        version = f"{base}/{issued.version_public_id}"
        verified = client.post(f"{version}/verify", json={"kind": "COMMERCE"})
        assert verified.status_code == 204, verified.text
        assert client.post(f"{version}/activate").status_code == 204
    assert asked == [f"{get_settings().COMMERCE_BASE_URL}/health/connector"]


def test_a_key_stored_with_an_old_scope_still_rotates(
    factory: sessionmaker[Session], world: World
) -> None:
    with factory() as session, session.begin():
        key = session.scalars(
            select(APIKey).where(APIKey.organisation_id == world.organisation_id)
        ).one()
        key.scopes = ["reports:read"]
        session.flush()
        version, _ = rotate_api_key(
            session,
            principal=world.admin_principal,
            environment_public_id=world.environment_public_id,
            key_public_id=key.public_id,
            pepper="operator-api-key-pepper",
        )
        assert version.version == 2


def _set_role(session: Session, by: Principal, email: str, role: str, status: str) -> None:
    set_membership(
        session,
        principal=by,
        email=email,
        role=role,
        status=status,  # type: ignore[arg-type]
    )


def _admin_email(factory: sessionmaker[Session], world: World) -> str:
    with factory() as session, session.begin():
        return session.get_one(User, world.admin_principal.user_id).email_normalized


@pytest.mark.parametrize(
    ("role", "status"), [("VIEWER", "ACTIVE"), ("ORGANISATION_ADMIN", "DISABLED")]
)
def test_the_last_administrator_cannot_be_removed(
    factory: sessionmaker[Session], world: World, role: str, status: str
) -> None:
    email = _admin_email(factory, world)
    with pytest.raises(RelayPayError) as refused, factory() as session, session.begin():
        _set_role(session, world.admin_principal, email, role, status)
    assert (refused.value.code, refused.value.http_status) == ("LAST_ORGANISATION_ADMIN", 409)


def test_two_administrators_cannot_remove_each_other(
    factory: sessionmaker[Session], world: World
) -> None:
    first_email = _admin_email(factory, world)
    second_email = console_user(factory, world, role="ORGANISATION_ADMIN")

    def second() -> None:
        with factory() as session, session.begin():
            _set_role(session, world.admin_principal, first_email, "VIEWER", "ACTIVE")

    with pytest.raises(RelayPayError) as refused:
        overlapping(
            factory,
            APPLICATION,
            lambda s: _set_role(s, world.admin_principal, second_email, "VIEWER", "ACTIVE"),
            second,
        )
    assert refused.value.code == "LAST_ORGANISATION_ADMIN"
    with factory() as session, session.begin():
        admins = session.scalars(
            select(OrganisationMembership.user_id).where(
                OrganisationMembership.organisation_id == world.organisation_id,
                OrganisationMembership.role == "ORGANISATION_ADMIN",
                OrganisationMembership.status == "ACTIVE",
            )
        ).all()
        assert admins == [world.admin_principal.user_id]


def test_sign_in_is_refused_when_every_password_slot_is_busy(
    factory: sessionmaker[Session], world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The container has 512 MiB and each check holds the hasher's memory cost.
    assert security.MAX_CONCURRENT_PASSWORD_CHECKS * security._PASSWORD_HASHER.memory_cost <= (
        256 * 1024
    )
    email = console_user(factory, world, role="VIEWER")
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(security, "_password_check_slots", slots)
    monkeypatch.setattr(security, "PASSWORD_CHECK_WAIT_SECONDS", 0.01)
    with admin_client(email) as client:  # signing in returned the slot
        slots.acquire()
        for address in (email, "nobody@example.test"):
            busy = client.post("/api/session/login", json={"email": address, "password": PASSWORD})
            assert busy.status_code == 503, busy.text
            assert busy.json()["error"]["code"] == "LOGIN_BUSY"
            assert int(busy.headers["Retry-After"]) > 0
        slots.release()
        for address, status in ((email, 200), ("nobody@example.test", 401), (email, 200)):
            after = client.post("/api/session/login", json={"email": address, "password": PASSWORD})
            assert after.status_code == status, after.text


def test_overlapping_first_risk_reviews_share_one_review(
    factory: sessionmaker[Session], world: World
) -> None:
    source = DeterministicSiteSnapshotSource()

    def prepare() -> PreparedReview:
        return prepare_review(
            factory,
            organisation_id=world.organisation_id,
            environment_id=world.environment_id,
            organisation_public_id=world.organisation_public_id,
            environment_public_id=world.environment_public_id,
            site_ref="COMPLETE_CLEAN",
            source=source,
            source_url="deterministic://synthetic",
        )

    def store(session: Session) -> None:
        store_snapshot(
            session,
            organisation_id=world.organisation_id,
            environment_id=world.environment_id,
            fetched=source.fetch("COMPLETE_CLEAN"),
            source_url="deterministic://synthetic",
        )

    second = overlapping(factory, APPLICATION, store, prepare)
    assert second.review_public_id == prepare().review_public_id


def test_migration_keeps_the_highest_active_version(factory: sessionmaker[Session]) -> None:
    """Checked on a temporary copy of the table, without touching the shared schema."""
    path = (
        Path(__file__).resolve().parents[2]
        / "migrations/relaypay/versions/0041_one_active_connector.py"
    )
    spec = importlib.util.spec_from_file_location("migration_0041", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = factory.kw["bind"]
    with engine.connect() as connection, connection.begin() as transaction:
        # A temporary table is found before the real one of the same name.
        connection.execute(
            text(
                "CREATE TEMPORARY TABLE connector_versions "
                "(connector_id int, version int, status text, revoked_at timestamptz)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO connector_versions VALUES (1, 1, 'ACTIVE'), (1, 2, 'PENDING'), "
                "(1, 3, 'ACTIVE'), (1, 4, 'ACTIVE'), (2, 1, 'ACTIVE'), (3, 1, 'REVOKED')"
            )
        )
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
        rows = connection.execute(
            text(
                "SELECT connector_id, version, status, revoked_at IS NOT NULL "
                "FROM connector_versions ORDER BY connector_id, version"
            )
        ).all()
        transaction.rollback()
    assert [tuple(row) for row in rows] == [
        (1, 1, "REVOKED", True),
        (1, 2, "PENDING", False),
        (1, 3, "REVOKED", True),
        (1, 4, "ACTIVE", False),
        (2, 1, "ACTIVE", False),
        (3, 1, "REVOKED", False),
    ]
