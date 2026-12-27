"""Every refusal has the documented body and carries a request id, whoever refuses."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from apps.api.main import create_app
from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.operator_http import api_settings
from tests.support.world import build_world

pytestmark = pytest.mark.integration


@pytest.fixture
def merchant() -> Iterator[TestClient]:
    require_postgres()
    with relaypay_factory("error-envelope-tests") as factory:
        world = build_world(factory, label="error-envelope")
    with TestClient(create_app(api_settings(), provider_transport=FakeProvider())) as client:
        client.headers["Authorization"] = f"Bearer {world.api_key}"
        yield client


@pytest.mark.parametrize(
    ("method", "path", "status", "code"),
    [
        ("GET", "/api/v1/nope", 404, "NOT_FOUND"),
        ("DELETE", "/api/v1/customers", 405, "METHOD_NOT_ALLOWED"),
    ],
)
def test_unknown_routes_and_methods(
    merchant: TestClient, method: str, path: str, status: int, code: str
) -> None:
    response = merchant.request(method, path)
    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    assert response.headers["X-Request-ID"]
    assert response.headers.get("Allow") == ("POST" if status == 405 else None)


def test_a_body_that_cannot_be_read(merchant: TestClient) -> None:
    response = merchant.post(
        "/api/v1/customers",
        content=b'{"merchant_customer_reference":"\xff"}',
        headers={"Content-Type": "application/json"},
    )
    assert (response.status_code, response.json()["error"]["code"]) == (400, "MALFORMED_REQUEST")


def test_an_unexpected_failure_hides_its_cause_but_can_be_traced(
    merchant: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise LookupError("synthetic internal detail")

    monkeypatch.setattr("apps.api.routes.payments.list_payments", fail)
    request_id = f"trace-{uuid.uuid4().hex}"

    response = merchant.get("/api/v1/payment_intents", headers={"X-Request-ID": request_id})

    assert (response.status_code, response.json()["error"]["code"]) == (500, "INTERNAL_ERROR")
    assert response.headers["X-Request-ID"] == request_id
    assert "synthetic internal detail" not in response.text
    assert request_id in caplog.text and "synthetic internal detail" in caplog.text


def test_v2_authorize_and_the_contract_agree_that_the_key_is_required(
    merchant: TestClient,
) -> None:
    refused = merchant.post("/api/v2/payment_intents/pay_x/authorize", json={})
    assert (refused.status_code, refused.json()["error"]["code"]) == (
        400,
        "IDEMPOTENCY_KEY_REQUIRED",
    )
    contract = merchant.get("/openapi.json").json()
    optional = [
        f"{method} {path}"
        for path, operations in contract["paths"].items()
        for method, operation in operations.items()
        for parameter in operation.get("parameters", [])
        if parameter["name"] == "Idempotency-Key" and not parameter["required"]
    ]
    assert optional == []
