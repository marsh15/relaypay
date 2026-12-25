"""An organisation created only through the documented API can take a payment."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from relaypay.identity.models import Organisation
from relaypay.ledger.models import Journal
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from apps.api.main import create_app
from scripts.bootstrap_platform_admin import bootstrap_platform_admin
from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.operator_http import PASSWORD, api_settings

pytestmark = pytest.mark.integration


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("onboarding-tests") as session_factory:
        yield session_factory


def _sign_in(client: TestClient, email: str, organisation_id: str | None = None) -> None:
    client.headers.pop("X-CSRF-Token", None)
    login = client.post(
        "/api/session/login",
        json={"email": email, "password": PASSWORD}
        | ({"organisationId": organisation_id} if organisation_id else {}),
    )
    assert login.status_code == 200, login.text
    client.headers["X-CSRF-Token"] = login.json()["csrfToken"]


@pytest.mark.parametrize("environment_type", ["TEST", "LIVE_LIKE"])
def test_a_new_organisation_can_authorize_capture_and_refund(
    factory: sessionmaker[Session], environment_type: str
) -> None:
    """It used to be charged at the provider and then fail for want of a clearing account."""
    email = f"platform-{uuid.uuid4().hex}@example.test"
    with factory() as session, session.begin():
        bootstrap_platform_admin(session, email=email, password=PASSWORD, display_name="Platform")
    app = create_app(api_settings(), provider_transport=FakeProvider())
    with TestClient(app) as client:
        _sign_in(client, email)
        created = client.post("/api/admin/v1/organisations", json={"name": "New merchant"})
        organisation = created.json()["id"]
        _sign_in(client, email, organisation)
        environment = next(
            item
            for item in client.get("/api/admin/v1/environments").json()
            if item["type"] == environment_type
        )
        issued = client.post(
            f"/api/admin/v1/environments/{environment['id']}/api-keys",
            json={
                "name": "merchant",
                "scopes": ["customers:write", "payments:read", "payments:write"],
            },
        )
        assert issued.status_code == 201, issued.text
        api_key = next(value for value in issued.json().values() if str(value).startswith("rpk_"))

    with TestClient(app) as merchant:
        merchant.headers["Authorization"] = f"Bearer {api_key}"
        customer = merchant.post(
            "/api/v1/customers", json={"merchant_customer_reference": uuid.uuid4().hex}
        ).json()

        def command(path: str, body: dict[str, object]) -> dict[str, object]:
            response = merchant.post(
                f"/api/v1/payment_intents{path}",
                headers={"Idempotency-Key": uuid.uuid4().hex},
                json=body,
            )
            assert response.status_code in {200, 201}, response.text
            return response.json()

        payment = command(
            "",
            {
                "customer_id": customer["id"],
                "merchant_reference": uuid.uuid4().hex,
                "amount": 50_000,
                "currency": "INR",
            },
        )["id"]
        command(f"/{payment}/authorize", {})
        command(f"/{payment}/capture", {})
        command(
            f"/{payment}/refunds",
            {"amount": 20_000, "currency": "INR", "merchant_refund_reference": uuid.uuid4().hex},
        )
        status = merchant.get(f"/api/v2/payment_intents/{payment}").json()["status"]

    assert status == "partially_refunded"
    with factory() as session, session.begin():
        journals = session.scalar(
            select(func.count())
            .select_from(Journal)
            .join(Organisation, Organisation.id == Journal.organisation_id)
            .where(Organisation.public_id == organisation)
        )
    assert journals == 2
