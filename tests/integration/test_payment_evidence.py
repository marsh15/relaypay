"""The evidence answer, compared whole with the rows it stands for."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from relaypay.config import get_settings
from relaypay.event_delivery.admin import replay_delivery
from relaypay.event_delivery.crypto import encrypt_webhook_secret
from relaypay.event_delivery.delivery import DeliveryResponse, run_delivery_batch
from relaypay.event_delivery.materializer import materialize_deliveries
from relaypay.event_delivery.models import (
    EventRecipient,
    MerchantEvent,
    WebhookDelivery,
    WebhookDeliveryAttempt,
    WebhookEndpoint,
    WebhookEndpointVersion,
)
from relaypay.evidence import service as evidence_service
from relaypay.identity.security import Principal
from relaypay.ids import new_public_id
from relaypay.ledger.models import Journal, LedgerAccount, Posting
from relaypay.payments.models import (
    Authorization,
    Capture,
    Customer,
    PaymentIntent,
    Refund,
    Void,
)
from relaypay.provider_operations.models import (
    IdempotencyRecord,
    OperationHistory,
    ProviderAttempt,
    ProviderOperation,
)
from sqlalchemy import event, select
from sqlalchemy.orm import Session, sessionmaker

from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider, Outcome
from tests.support.operator_http import admin_client, console_user
from tests.support.world import (
    World,
    authorize,
    build_world,
    capture,
    create_payment,
    dispatch,
    operation_status,
    recover,
    refund,
    void,
)

pytestmark = [pytest.mark.integration]
ENCRYPTION_KEY = get_settings().WEBHOOK_SECRET_ENCRYPTION_KEY.get_secret_value()


class AcceptingTransport:
    def send(self, *, url: str, body: bytes, headers: dict[str, str]) -> DeliveryResponse:
        return DeliveryResponse(200)


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("evidence-tests") as session_factory:
        yield session_factory


def _stable_key(factory: sessionmaker[Session], operation_id: str) -> str:
    with factory() as session, session.begin():
        return session.scalars(
            select(ProviderOperation.stable_provider_key).where(
                ProviderOperation.public_id == operation_id
            )
        ).one()


def _scripted_refund(
    factory: sessionmaker[Session],
    world: World,
    payment_id: str,
    amount: int,
    provider: FakeProvider,
    outcome: Outcome,
) -> str:
    operation_id = refund(factory, world, payment_id, amount)
    provider.script(_stable_key(factory, operation_id), outcome)
    dispatch(factory, world, operation_id, provider)
    return operation_id


def _endpoint(factory: sessionmaker[Session], world: World) -> None:
    with factory() as session, session.begin():
        endpoint = WebhookEndpoint(
            public_id=new_public_id("wh"),
            organisation_id=world.organisation_id,
            environment_id=world.environment_id,
            name="Receiver",
            status="ACTIVE",
        )
        session.add(endpoint)
        session.flush()
        session.add(
            WebhookEndpointVersion(
                public_id=new_public_id("whv"),
                organisation_id=world.organisation_id,
                environment_id=world.environment_id,
                webhook_endpoint_id=endpoint.id,
                version=1,
                url="http://receiver:8002/webhooks/relaypay",
                encrypted_secret=encrypt_webhook_secret("s" * 40, ENCRYPTION_KEY),
                subscribed_event_types=["payment.authorized.v1", "payment.captured.v1"],
                active_from=datetime.now(UTC),
            )
        )


def _payments(factory: sessionmaker[Session], world: World) -> tuple[str, str]:
    """One partly captured and refunded payment, and one voided payment, with webhooks."""
    provider = FakeProvider()
    captured, voided = (create_payment(factory, world) for _ in range(2))
    for payment_id in (captured, voided):
        authorize(factory, world, payment_id, provider)
    void(factory, world, voided, provider)
    capture(factory, world, captured, provider, amount=80_000)
    refund(factory, world, captured, 10_000, provider)
    _scripted_refund(factory, world, captured, 5_000, provider, Outcome.DECLINE)
    refund(factory, world, captured, 3_000, provider)
    in_review = _scripted_refund(factory, world, captured, 7_000, provider, Outcome.PENDING)
    for _ in range(10):
        if operation_status(factory, world, in_review) == "REQUIRES_REVIEW":
            break
        recover(factory, world, in_review, provider)

    def deliver() -> None:
        while materialize_deliveries(factory):
            pass
        while run_delivery_batch(
            factory,
            encryption_key=ENCRYPTION_KEY,
            transport=AcceptingTransport(),
            time_budget_seconds=60,
        ):
            pass

    deliver()
    with factory() as session, session.begin():
        delivery_id = session.scalars(
            select(WebhookDelivery.public_id)
            .join(EventRecipient, EventRecipient.id == WebhookDelivery.event_recipient_id)
            .join(MerchantEvent, MerchantEvent.id == EventRecipient.merchant_event_id)
            .join(PaymentIntent, PaymentIntent.id == MerchantEvent.payment_intent_id)
            .where(PaymentIntent.public_id == captured)
            .limit(1)
        ).one()
    principal = Principal(
        kind="SESSION",
        organisation_id=world.organisation_id,
        organisation_public_id="org_unused",
        environment_id=None,
        environment_public_id=None,
        display_name="Admin",
        scopes=frozenset(),
        membership_role="ORGANISATION_ADMIN",
    )
    for _ in range(2):  # one replay is delivered, the other still waits
        deliver()
        replay_delivery(factory, principal=principal, delivery_public_id=delivery_id)
    return captured, voided


def _expected(
    factory: sessionmaker[Session], world: World, payment_id: str, limit: int
) -> dict[str, Any]:
    """The answer built from plain table reads, each by its own payment or parent row."""

    def plain(value: Any) -> Any:
        if isinstance(value, datetime):
            return value.isoformat()
        return value.hex() if isinstance(value, bytes) else value

    with factory() as session, session.begin():

        def rows(model: Any, column: str, values: list[Any], *, order: str = "created_at") -> Any:
            table = model.__table__
            return [
                {key: plain(value) for key, value in row.items()}
                for row in session.execute(
                    select(table)
                    .where(
                        table.c.organisation_id == world.organisation_id,
                        table.c[column].in_(values),
                    )
                    .order_by(table.c[order], table.c.id)
                    .limit(None if model is Posting else limit)
                ).mappings()
            ]

        def ids(found: Any) -> list[Any]:
            return [row["id"] for row in found]

        [payment] = rows(PaymentIntent, "public_id", [payment_id])
        [customer] = rows(Customer, "id", [payment["customer_id"]])
        resources = [
            {**row, "type": model.__name__.upper()}
            for model in (Authorization, Capture, Void, Refund)
            for row in rows(model, "payment_intent_id", [payment["id"]])
        ]
        operations = rows(ProviderOperation, "payment_intent_id", [payment["id"]])
        attempts = rows(ProviderAttempt, "provider_operation_id", ids(operations))
        history = rows(OperationHistory, "provider_operation_id", ids(operations))
        idempotency = rows(IdempotencyRecord, "provider_operation_id", ids(operations))
        journals = rows(Journal, "provider_operation_id", ids(operations))
        postings = rows(Posting, "journal_id", ids(journals))
        accounts = {
            row["id"]: row
            for row in rows(LedgerAccount, "id", [item["account_id"] for item in postings])
        }
        events = rows(MerchantEvent, "payment_intent_id", [payment["id"]], order="occurred_at")
        recipients = rows(EventRecipient, "merchant_event_id", ids(events))
        deliveries = rows(WebhookDelivery, "event_recipient_id", ids(recipients))
        sends = rows(WebhookDeliveryAttempt, "webhook_delivery_id", ids(deliveries))
        versions = {
            row["id"]: row["public_id"]
            for row in rows(
                WebhookEndpointVersion, "id", [item["endpoint_version_id"] for item in recipients]
            )
        }

    operation = {row["id"]: row for row in operations}
    event_of = {row["id"]: row for row in events}
    recipient_event = {row["id"]: event_of[row["merchant_event_id"]] for row in recipients}

    def refunded(*statuses: str) -> int:
        return sum(
            row["amount"]
            for row in resources
            if row["type"] == "REFUND" and row["status"] in statuses
        )

    captured = sum(
        row["amount"]
        for row in resources
        if row["type"] == "CAPTURE" and row["status"] == "SUCCEEDED"
    )
    done, reserved = refunded("SUCCEEDED"), refunded("PROCESSING", "REQUIRES_REVIEW")
    return {
        "paymentIntent": {
            "id": payment_id,
            "environmentId": world.environment_public_id,
            "merchantReference": payment["merchant_reference"],
            "customer": {
                "id": customer["public_id"],
                "merchantCustomerReference": customer["merchant_customer_reference"],
                "displayName": customer["display_name"],
            },
            "amount": payment["amount"],
            "currency": payment["currency"],
            "createdAt": payment["created_at"],
            "status": payment["status"].upper(),
            "refundAvailability": {
                "captured": captured,
                "succeededRefunds": done,
                "reservedRefunds": reserved,
                "available": captured - done - reserved,
            },
        },
        "resources": [
            {
                "id": row["public_id"],
                "operationId": operation.get(row["provider_operation_id"], {}).get("public_id"),
                "type": row["type"],
                "status": row["status"],
                "amount": row["amount"],
                "currency": row["currency"],
                "createdAt": row["created_at"],
                "finalizedAt": operation.get(row["provider_operation_id"], {}).get("finalized_at"),
            }
            for row in resources
        ],
        "idempotency": [
            {
                "keyHint": row["key_hint"],
                "fingerprintSummary": row["fingerprint_summary"],
                "isTerminal": row["is_terminal"],
                "responseSha256": row["response_sha256"],
            }
            for row in idempotency
        ],
        "providerOperations": [
            {
                "id": row["public_id"],
                "kind": row["kind"],
                "stableProviderKey": row["stable_provider_key"],
                "status": row["status"],
                "attemptCount": row["attempt_count"],
                "requestSha256": row["provider_request_sha256"],
                "responseSha256": row["terminal_response_sha256"],
                "finalizedAt": row["finalized_at"],
            }
            for row in operations
        ],
        "providerAttempts": [
            {
                "operationId": operation[row["provider_operation_id"]]["public_id"],
                "sequence": row["sequence"],
                "kind": row["attempt_kind"],
                "state": row["state"],
                "requestSha256": row["request_sha256"],
                "responseSha256": row["response_sha256"],
                "httpStatus": row["response_http_status"],
                "classification": row["classification"],
                "safeErrorCode": row["safe_error_code"],
                "startedAt": row["started_at"],
                "completedAt": row["completed_at"],
            }
            for row in attempts
        ],
        "operationHistory": [
            {
                "operationId": operation[row["provider_operation_id"]]["public_id"],
                "from": row["from_status"],
                "to": row["to_status"],
                "reason": row["reason_code"],
                "actor": row["actor_type"],
                "correlationId": row["correlation_id"],
                "at": row["created_at"],
            }
            for row in history
        ],
        "ledger": {
            "journals": [
                {
                    "id": row["public_id"],
                    "type": row["journal_type"],
                    "currency": row["currency"],
                    "postedAt": row["posted_at"],
                }
                for row in journals
            ],
            "postings": [
                {
                    "journalId": next(
                        item["public_id"] for item in journals if item["id"] == row["journal_id"]
                    ),
                    "accountCode": accounts[row["account_id"]]["code"],
                    "side": row["side"],
                    "amount": row["amount"],
                    "currency": row["currency"],
                }
                for row in postings
            ],
        },
        "events": [
            {
                "id": row["public_id"],
                "type": row["event_type"],
                "sha256": row["event_sha256"],
                "occurredAt": row["occurred_at"],
            }
            for row in events
        ],
        "recipients": [
            {
                "id": str(row["id"]),
                "eventId": event_of[row["merchant_event_id"]]["public_id"],
                "endpointVersionId": versions[row["endpoint_version_id"]],
            }
            for row in recipients
        ],
        "deliveries": [
            {
                "id": row["public_id"],
                "eventId": recipient_event[row["event_recipient_id"]]["public_id"],
                "eventType": recipient_event[row["event_recipient_id"]]["event_type"],
                "status": row["status"],
                "attemptCount": row["attempt_count"],
                "deliveredAt": row["delivered_at"],
                "deadLetteredAt": row["dead_lettered_at"],
            }
            for row in deliveries
        ],
        "deliveryAttempts": [
            {
                "deliveryId": next(
                    item["public_id"]
                    for item in deliveries
                    if item["id"] == row["webhook_delivery_id"]
                ),
                "sequence": row["sequence"],
                "result": row["result"],
                "eventSha256": row["event_sha256"],
                "httpStatus": row["response_http_status"],
                "safeErrorCode": row["safe_error_code"],
                "startedAt": row["started_at"],
                "completedAt": row["completed_at"],
            }
            for row in sends
        ],
        "limits": {"perCollection": limit},
    }


def test_the_whole_answer_matches_the_stored_rows(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_world(factory, label="evidence")
    _endpoint(factory, world)
    captured, voided = _payments(factory, world)
    owner = console_user(factory, world, role="ORGANISATION_ADMIN")
    stranger = console_user(
        factory, build_world(factory, label="stranger"), role="ORGANISATION_ADMIN"
    )

    with admin_client(owner) as client, admin_client(stranger) as other:
        for payment_id in (captured, voided):
            url = f"/api/v1/payment_intents/{payment_id}/evidence"
            refused = other.get(url)
            assert (refused.status_code, refused.json()["error"]["code"]) == (404, "NOT_FOUND")
            for limit in (100, 3):  # 3 cuts the refunds and every list below them short
                monkeypatch.setattr(evidence_service, "MAX_EVIDENCE_ROWS", limit)
                answer = client.get(url).json()
                expected = _expected(factory, world, payment_id, limit)
                # These alone are read without an order, so only which ones are shown is promised.
                for side in (answer, expected):
                    if limit == 3:
                        assert len(side["idempotency"]) <= limit
                        side["idempotency"] = []
                    side["idempotency"].sort(key=json.dumps)
                assert json.dumps(answer) == json.dumps(expected)

        monkeypatch.setattr(evidence_service, "MAX_EVIDENCE_ROWS", 100)
        full = _expected(factory, world, captured, 100)
    # The comparison is worth something only if the payment has all of this.
    assert [item["type"] for item in full["resources"]] == ["AUTHORIZATION", "CAPTURE"] + (
        ["REFUND"] * 4
    )
    assert [item["status"] for item in full["providerOperations"]] == [
        *["SUCCEEDED"] * 3,
        "FAILED",  # the declined refund
        "SUCCEEDED",
        "REQUIRES_REVIEW",
    ]
    assert full["paymentIntent"]["refundAvailability"]["available"] == 60_000
    assert [item["status"] for item in full["deliveries"]].count("DELIVERED") == 3
    assert [item["status"] for item in full["deliveries"]].count("PENDING") == 1


def test_operations_are_read_by_id_and_stored_bodies_are_not_read(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="evidence-reads")
    payment_id = create_payment(factory, world)
    authorize(factory, world, payment_id, FakeProvider())
    statements: list[str] = []
    event.listen(
        factory.kw["bind"],
        "before_cursor_execute",
        lambda _c, _cursor, statement, *_: statements.append(statement),
    )
    with factory() as session, session.begin():
        assert evidence_service.payment_evidence(
            session, organisation_id=world.organisation_id, payment_public_id=payment_id
        )
    [operations] = [item for item in statements if "FROM provider_operations" in item]
    assert "provider_operations.id IN" in operations  # no index finds them by payment
    assert not [item for item in statements if "_bytes" in item]
