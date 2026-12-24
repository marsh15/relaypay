import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from relaypay.config import Settings
from relaypay.contracts import StrictRequest
from relaypay.database import build_engine, build_session_factory
from relaypay.identity.models import APIKey, APIKeyVersion, Environment, Organisation
from relaypay.identity.security import issue_api_key
from relaypay.ids import new_public_id
from relaypay.payments.service import MAX_PAYMENT_AMOUNT
from sqlalchemy import select

from apps.api.main import create_app

pytestmark = pytest.mark.integration


@pytest.fixture
def settings() -> Settings:
    return Settings(
        APP_ENV="test",
        RELAYPAY_DATABASE_URL="postgresql+psycopg://relaypay_app:relaypay_app_dev@localhost:55432/relaypay",
        PROVIDER_DATABASE_URL="postgresql+psycopg://provider_app:provider_app_dev@localhost:55432/provider",
        RECEIVER_DATABASE_URL="postgresql+psycopg://receiver_app:receiver_app_dev@localhost:55432/relaypay",
        SESSION_SECRET="merchant-api-session-secret-at-least-32-bytes",
        CSRF_SECRET="merchant-api-csrf-secret-at-least-32-bytes",
        API_KEY_PEPPER="merchant-api-key-pepper-at-least-32-bytes",
        IDEMPOTENCY_KEY_PEPPER="merchant-idempotency-pepper",
        WEBHOOK_SECRET_ENCRYPTION_KEY="unused-in-merchant-tests",
        PROVIDER_SIGNING_SECRET="provider-signing-test",
        PROVIDER_CONTROL_SECRET="provider-control-test",
        RECEIVER_WEBHOOK_SECRET="receiver-webhook-test",
    )


@pytest.fixture
def merchant_keys(settings: Settings) -> tuple[str, str]:
    engine = build_engine(
        settings.RELAYPAY_DATABASE_URL.get_secret_value(), application_name="merchant-api-seed"
    )
    factory = build_session_factory(engine)
    keys: list[str] = []
    with factory() as session, session.begin():
        for label in ("First", "Second"):
            organisation = Organisation(
                public_id=new_public_id("org"), name=f"{label} merchant", status="ACTIVE"
            )
            session.add(organisation)
            session.flush()
            environment = session.scalar(
                select(Environment).where(
                    Environment.organisation_id == organisation.id,
                    Environment.environment_type == "TEST",
                )
            )
            assert environment is not None
            issued, digest = issue_api_key(pepper=settings.API_KEY_PEPPER.get_secret_value())
            key = APIKey(
                public_id=new_public_id("key"),
                organisation_id=organisation.id,
                environment_id=environment.id,
                name=f"{label} merchant key",
                scopes=["customers:write", "payments:read", "payments:write"],
                status="ACTIVE",
            )
            session.add(key)
            session.flush()
            session.add(
                APIKeyVersion(
                    organisation_id=organisation.id,
                    environment_id=environment.id,
                    api_key_id=key.id,
                    version=1,
                    public_prefix=issued.public_prefix,
                    secret_digest=digest,
                    status="ACTIVE",
                )
            )
            keys.append(issued.plaintext)
    engine.dispose()
    return keys[0], keys[1]


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def _authorization(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def test_merchant_payment_contract_and_cross_tenant_404(
    client: TestClient, merchant_keys: tuple[str, str]
) -> None:
    first_key, second_key = merchant_keys
    customer = client.post(
        "/api/v1/customers",
        headers=_authorization(first_key),
        json={
            "merchant_customer_reference": f"customer-{uuid.uuid4().hex}",
            "display_name": "Synthetic API customer",
        },
    )
    assert customer.status_code == 201

    payment_payload = {
        "customer_id": customer.json()["id"],
        "merchant_reference": f"order-{uuid.uuid4().hex}",
        "amount": 125_000,
        "currency": "INR",
    }
    missing_key = client.post(
        "/api/v1/payment_intents",
        headers=_authorization(first_key),
        json=payment_payload,
    )
    assert missing_key.status_code == 400
    assert missing_key.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"

    idempotency_key = f"payment-{uuid.uuid4().hex}"
    headers = {**_authorization(first_key), "Idempotency-Key": idempotency_key}
    created = client.post("/api/v1/payment_intents", headers=headers, json=payment_payload)
    replayed = client.post("/api/v1/payment_intents", headers=headers, json=payment_payload)
    assert created.status_code == replayed.status_code == 201
    assert created.content == replayed.content
    assert replayed.headers["Idempotency-Replayed"] == "true"

    payment_id = created.json()["id"]
    cross_tenant = client.get(
        f"/api/v1/payment_intents/{payment_id}", headers=_authorization(second_key)
    )
    assert cross_tenant.status_code == 404
    assert cross_tenant.json()["error"]["code"] == "RESOURCE_NOT_FOUND"

    authorize_a = client.post(
        f"/api/v1/payment_intents/{payment_id}/authorize",
        headers={**_authorization(first_key), "Idempotency-Key": f"auth-a-{uuid.uuid4().hex}"},
        json={},
    )
    authorize_b = client.post(
        f"/api/v1/payment_intents/{payment_id}/authorize",
        headers={**_authorization(first_key), "Idempotency-Key": f"auth-b-{uuid.uuid4().hex}"},
        json={},
    )
    assert authorize_a.status_code == authorize_b.status_code == 202
    assert authorize_a.content == authorize_b.content


def test_financial_routes_reject_unknown_fields_without_echoing_values(
    client: TestClient, merchant_keys: tuple[str, str]
) -> None:
    first_key, _ = merchant_keys
    marker = "sensitive-marker-never-echo"
    response = client.post(
        "/api/v1/payment_intents",
        headers={**_authorization(first_key), "Idempotency-Key": "unknown-field-test"},
        json={
            "customer_id": "cus_" + "a" * 32,
            "merchant_reference": "order",
            "amount": 100,
            "currency": "INR",
            "unknown": marker,
        },
    )
    assert response.status_code == 422
    assert marker not in response.text


def test_payment_collection_uses_stable_filter_bound_cursors(
    client: TestClient, merchant_keys: tuple[str, str]
) -> None:
    first_key, second_key = merchant_keys
    customer = client.post(
        "/api/v1/customers",
        headers=_authorization(first_key),
        json={
            "merchant_customer_reference": f"page-customer-{uuid.uuid4().hex}",
            "display_name": "Pagination customer",
        },
    )
    assert customer.status_code == 201

    created_ids: list[str] = []
    for index in range(3):
        created = client.post(
            "/api/v1/payment_intents",
            headers={
                **_authorization(first_key),
                "Idempotency-Key": f"page-{uuid.uuid4().hex}",
            },
            json={
                "customer_id": customer.json()["id"],
                "merchant_reference": f"page-order-{index}-{uuid.uuid4().hex}",
                "amount": 1_000 + index,
                "currency": "INR",
            },
        )
        assert created.status_code == 201
        created_ids.append(created.json()["id"])

    first_page = client.get("/api/v1/payment_intents?limit=2", headers=_authorization(first_key))
    assert first_page.status_code == 200
    assert len(first_page.json()["data"]) == 2
    cursor = first_page.json()["nextCursor"]
    assert isinstance(cursor, str)

    second_page = client.get(
        f"/api/v1/payment_intents?limit=2&after={cursor}",
        headers=_authorization(first_key),
    )
    assert second_page.status_code == 200
    returned = {item["id"] for item in first_page.json()["data"] + second_page.json()["data"]}
    assert set(created_ids).issubset(returned)

    incompatible = client.get(
        f"/api/v1/payment_intents?limit=2&merchantReference=different&after={cursor}",
        headers=_authorization(first_key),
    )
    assert incompatible.status_code == 400
    assert incompatible.json()["error"]["code"] == "INVALID_CURSOR"

    isolated = client.get("/api/v1/payment_intents?limit=100", headers=_authorization(second_key))
    assert isolated.status_code == 200
    assert not set(created_ids).intersection(item["id"] for item in isolated.json()["data"])


def test_merchant_api_key_cannot_call_administrative_retry_lookup(
    client: TestClient, merchant_keys: tuple[str, str]
) -> None:
    first_key, _ = merchant_keys
    response = client.post(
        "/api/v1/operations/op_00000000000000000000000000000000/retry_lookup",
        headers=_authorization(first_key),
        json={},
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "ADMIN_SESSION_REQUIRED"


def test_unstorable_and_oversized_input_is_refused_not_a_server_error(
    client: TestClient, merchant_keys: tuple[str, str]
) -> None:
    headers = _authorization(merchant_keys[0])
    nul = client.post(
        "/api/v1/customers", headers=headers, json={"merchant_customer_reference": "a\x00b"}
    )
    assert (nul.status_code, nul.json()["error"]["code"]) == (422, "VALIDATION_ERROR")
    assert client.get("/api/v1/payment_intents/pay_%00", headers=headers).status_code == 404

    customer = client.post(
        "/api/v1/customers",
        headers=headers,
        json={"merchant_customer_reference": f"customer-{uuid.uuid4().hex}"},
    ).json()["id"]

    def create(amount: int) -> tuple[int, dict[str, object]]:
        response = client.post(
            "/api/v1/payment_intents",
            headers={**headers, "Idempotency-Key": uuid.uuid4().hex},
            json={"customer_id": customer, "merchant_reference": "large", "amount": amount},
        )
        return response.status_code, response.json()

    assert create(MAX_PAYMENT_AMOUNT)[0] == 201
    status, body = create(MAX_PAYMENT_AMOUNT + 1)
    assert status == 422
    assert body["error"]["code"] == "PAYMENT_AMOUNT_TOO_LARGE"  # type: ignore[index]


def test_a_nul_in_a_sign_in_or_nested_value_is_a_validation_error(client: TestClient) -> None:
    login = client.post(
        "/api/session/login", json={"email": "a\x00b@example.test", "password": "long-enough"}
    )
    assert (login.status_code, login.json()["error"]["code"]) == (422, "VALIDATION_ERROR")

    class Nested(StrictRequest):
        evidence: dict[str, object]

    with pytest.raises(ValidationError, match="NUL"):
        Nested(evidence={"items": [{"note": "a\x00b"}]})
