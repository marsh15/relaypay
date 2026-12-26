"""A merchant integrating with nothing but the SDK, against the real API."""

import uuid
from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from relaypay.identity.models import Environment
from relaypay.identity.service import create_api_key
from relaypay_sdk import IdempotencyKey, RelayPayAPIError, RelayPayClient
from relaypay_sdk._generated._relaypay_generated.api.payments import (
    post_refund_api_v1_payment_intents_payment_intent_id_refunds_post as post_refund,
)
from relaypay_sdk._generated._relaypay_generated.client import Client
from relaypay_sdk._generated._relaypay_generated.models import (
    ErrorResponse,
    OperationResult,
    RefundCreate,
)
from sqlalchemy import select

from apps.api.main import create_app
from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.operator_http import api_settings
from tests.support.world import World, build_world

pytestmark = pytest.mark.integration


@pytest.fixture
def world() -> Iterator[World]:
    require_postgres()
    with relaypay_factory("sdk-journey-tests") as factory:
        yield build_world(factory, label="sdk-journey")


@pytest.fixture
def http() -> Iterator[TestClient]:
    with TestClient(create_app(api_settings(), provider_transport=FakeProvider())) as client:
        yield client


@pytest.fixture
def merchant(world: World, http: TestClient) -> Iterator[RelayPayClient]:
    with RelayPayClient(
        base_url="http://testserver", api_key=world.api_key, transport=http._transport
    ) as client:
        yield client


def _paid(merchant: RelayPayClient, customer_id: str, amount: int = 50_000) -> str:
    payment = merchant.create_payment_intent(
        customer_id=customer_id,
        merchant_reference=f"order-{uuid.uuid4().hex}",
        amount=amount,
        idempotency_key=IdempotencyKey.new(),
    )["id"]
    merchant.authorize(payment, idempotency_key=IdempotencyKey.new())
    merchant.capture(payment, idempotency_key=IdempotencyKey.new())
    return str(payment)


def test_a_customer_whose_creation_answer_was_lost_can_still_be_used(
    merchant: RelayPayClient,
) -> None:
    """The retry used to be refused without the id, and nothing could look it up."""
    reference = f"customer-{uuid.uuid4().hex}"
    created = merchant.create_customer(merchant_customer_reference=reference, display_name="Asha")

    with pytest.raises(RelayPayAPIError) as refused:
        merchant.create_customer(merchant_customer_reference=reference, display_name="Asha")

    assert refused.value.code == "MERCHANT_CUSTOMER_REFERENCE_CONFLICT"
    assert refused.value.details == {"customerId": created["id"]}
    found = merchant.find_customer(merchant_customer_reference=reference)
    assert found is not None
    assert (found["id"], found["displayName"]) == (created["id"], "Asha")
    assert merchant.find_customer(merchant_customer_reference="nobody") is None


def test_refunds_can_be_made_followed_and_reconciled_by_reference(
    merchant: RelayPayClient, world: World
) -> None:
    payment = _paid(merchant, world.customer_public_id)
    references = [f"refund-{uuid.uuid4().hex}" for _ in range(3)]
    refunds = [
        merchant.refund(
            payment,
            amount=10_000,
            merchant_refund_reference=reference,
            idempotency_key=IdempotencyKey.new(),
        )
        for reference in references
    ]

    with pytest.raises(RelayPayAPIError) as refused:
        merchant.refund(
            payment,
            amount=10_000,
            merchant_refund_reference=references[0],
            idempotency_key=IdempotencyKey.new(),
        )
    assert refused.value.code == "MERCHANT_REFUND_REFERENCE_CONFLICT"
    assert refused.value.details == {"refundId": refunds[0]["resourceId"]}

    listed = list(merchant.iter_refunds(payment, page_size=2))
    assert [item["merchantRefundReference"] for item in listed] == references[::-1]
    assert {item["status"] for item in listed} == {"SUCCEEDED"}
    assert merchant.get_operation(refunds[0]["operationId"]) == refunds[0]
    assert merchant.get_payment_intent_v2(payment)["status"] == "partially_refunded"


def test_payments_can_be_listed_by_the_status_a_merchant_acts_on(
    http: TestClient, merchant: RelayPayClient, world: World
) -> None:
    """The v1 list shows a voided and a paid authorization alike."""
    paid = _paid(merchant, world.customer_public_id)
    voided = merchant.create_payment_intent(
        customer_id=world.customer_public_id,
        merchant_reference=f"order-{uuid.uuid4().hex}",
        amount=70_000,
        idempotency_key=IdempotencyKey.new(),
    )["id"]
    merchant.authorize(voided, idempotency_key=IdempotencyKey.new())
    merchant.void(voided, idempotency_key=IdempotencyKey.new())
    headers = {"Authorization": f"Bearer {world.api_key}"}

    def listed(**query: str | int) -> dict[str, object]:
        response = http.get("/api/v2/payment_intents", params=query, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()

    assert [item["id"] for item in listed(status="cancelled")["data"]] == [voided]
    assert [item["id"] for item in listed(status="captured")["data"]] == [paid]
    first = listed(limit=1)
    second = listed(limit=1, after=str(first["nextCursor"]))
    assert [first["data"][0]["id"], second["data"][0]["id"]] == [voided, paid]
    assert second["nextCursor"] is None
    assert (
        http.get("/api/v2/payment_intents", params={"status": "CANCELLED"}, headers=headers).json()[
            "error"
        ]["code"]
        == "VALIDATION_ERROR"
    )


def _another_key(world: World, *, environment_type: str, scopes: list[str]) -> dict[str, str]:
    """The header of a new API key of the same organisation."""
    with relaypay_factory("sdk-journey-key") as factory, factory() as session, session.begin():
        environment = session.scalars(
            select(Environment.public_id).where(
                Environment.organisation_id == world.organisation_id,
                Environment.environment_type == environment_type,
            )
        ).one()
        _, _, issued = create_api_key(
            session,
            principal=world.admin_principal,
            environment_public_id=environment,
            name="Another key",
            scopes=scopes,
            pepper=api_settings().API_KEY_PEPPER.get_secret_value(),
        )
        return {"Authorization": f"Bearer {issued.plaintext}"}


def _reads(world: World, payment: str) -> tuple[list[str], list[str]]:
    """Every v2 read: of one record, and of a list."""
    return [
        f"/api/v2/customers/{world.customer_public_id}",
        f"/api/v2/payment_intents/{payment}",
        f"/api/v2/payment_intents/{payment}/refunds",
    ], ["/api/v2/customers", "/api/v2/payment_intents"]


@pytest.mark.parametrize("reader", ["another organisation", "the live environment"])
def test_a_key_reads_only_its_own_environment(
    http: TestClient, merchant: RelayPayClient, world: World, reader: str
) -> None:
    payment = _paid(merchant, world.customer_public_id)
    if reader == "another organisation":
        with relaypay_factory("sdk-journey-stranger") as factory:
            stranger = build_world(factory, label="sdk-stranger")
        headers = {"Authorization": f"Bearer {stranger.api_key}"}
    else:
        headers = _another_key(world, environment_type="LIVE_LIKE", scopes=["payments:read"])

    records, lists = _reads(world, payment)
    for path in records:
        assert http.get(path, headers=headers).status_code == 404, path
    for path in lists:
        seen = {item["id"] for item in http.get(path, headers=headers).json()["data"]}
        assert not seen & {world.customer_public_id, payment}, path


def test_every_read_needs_the_read_scope(
    http: TestClient, merchant: RelayPayClient, world: World
) -> None:
    payment = _paid(merchant, world.customer_public_id)
    headers = _another_key(
        world, environment_type="TEST", scopes=["customers:write", "payments:write"]
    )

    records, lists = _reads(world, payment)
    for path in records + lists:
        assert http.get(path, headers=headers).status_code == 403, path


def test_another_hold_for_an_authorized_payment_is_refused(
    merchant: RelayPayClient, world: World
) -> None:
    payment = merchant.create_payment_intent(
        customer_id=world.customer_public_id,
        merchant_reference=f"order-{uuid.uuid4().hex}",
        amount=50_000,
        idempotency_key=IdempotencyKey.new(),
    )["id"]
    merchant.authorize(payment, idempotency_key=IdempotencyKey.new(), hold_seconds=3_600)

    with pytest.raises(RelayPayAPIError) as refused:
        merchant.authorize(payment, idempotency_key=IdempotencyKey.new(), hold_seconds=7_200)
    assert (refused.value.code, refused.value.details) == (
        "AUTHORIZATION_ALREADY_EXISTS",
        {"holdSeconds": 3_600},
    )
    again = merchant.authorize(payment, idempotency_key=IdempotencyKey.new())  # no hold asked for
    assert again["status"] == "SUCCEEDED"


def test_the_generated_client_parses_what_the_api_really_answers(
    http: TestClient, merchant: RelayPayClient, world: World
) -> None:
    """Both answers used to parse to ``None``: the contract declared neither of them."""
    payment = _paid(merchant, world.customer_public_id)
    generated = Client(base_url="http://testserver").set_httpx_client(
        httpx.Client(
            base_url="http://testserver",
            transport=http._transport,
            headers={"Authorization": f"Bearer {world.api_key}"},
        )
    )

    def refund(amount: int) -> object:
        return post_refund.sync_detailed(
            payment,
            client=generated,
            body=RefundCreate(amount=amount),
            idempotency_key=uuid.uuid4().hex,
        ).parsed

    refunded, refused = refund(50_000), refund(1)
    assert isinstance(refunded, OperationResult) and refunded.status == "SUCCEEDED"
    assert isinstance(refused, ErrorResponse)
    assert refused.error.code == "REFUND_AMOUNT_EXCEEDS_AVAILABLE"
