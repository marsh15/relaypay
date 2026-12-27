"""Settings that reach a payment only because the API passes them on."""

import uuid
from collections.abc import Iterator
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from relaypay.payments.models import Authorization
from relaypay.provider_operations.models import ProviderOperation
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from apps.api.main import create_app
from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.operator_http import api_settings
from tests.support.world import World, build_world

pytestmark = pytest.mark.integration


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("api-settings-tests") as session_factory:
        yield session_factory


def _create_payment(client: TestClient, world: World) -> str:
    created = client.post(
        "/api/v1/payment_intents",
        headers={"Idempotency-Key": uuid.uuid4().hex},
        json={
            "customer_id": world.customer_public_id,
            "merchant_reference": uuid.uuid4().hex,
            "amount": 50_000,
        },
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


def _authorize(client: TestClient, payment: str, key: str) -> httpx.Response:
    url = f"/api/v1/payment_intents/{payment}/authorize"
    return client.post(url, headers={"Idempotency-Key": key}, json={})


def test_an_authorization_without_its_own_hold_gets_the_configured_one(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="api-hold")
    settings = api_settings(AUTH_HOLD_SECONDS=3_600)
    with TestClient(create_app(settings, provider_transport=FakeProvider())) as client:
        client.headers["Authorization"] = f"Bearer {world.api_key}"
        assert _authorize(client, _create_payment(client, world), "hold").status_code == 200
    with factory() as session, session.begin():
        held = select(Authorization.hold_seconds).where(
            Authorization.organisation_id == world.organisation_id
        )
        assert session.scalars(held).all() == [3_600]


class _Unreachable(FakeProvider):
    def mutate(self, request_bytes: bytes):  # type: ignore[no-untyped-def]
        raise httpx.ConnectError("connection refused")


def test_a_repeated_request_applies_the_configured_grace_period(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="api-grace")
    settings = api_settings(PROVIDER_NOT_FOUND_GRACE_SECONDS=60)
    with TestClient(create_app(settings, provider_transport=_Unreachable())) as client:
        client.headers["Authorization"] = f"Bearer {world.api_key}"
        payment = _create_payment(client, world)
        assert _authorize(client, payment, "grace").status_code == 202
        with factory() as session, session.begin():  # two minutes pass
            session.execute(
                update(ProviderOperation)
                .where(ProviderOperation.organisation_id == world.organisation_id)
                .values(last_sent_at=ProviderOperation.last_sent_at - timedelta(minutes=2))
                .values(next_lookup_at=func.now())
            )
        answer = _authorize(client, payment, "grace")
    # The provider never received it, and the default of ten minutes would still wait.
    assert (answer.status_code, answer.json()["status"]) == (200, "FAILED")
