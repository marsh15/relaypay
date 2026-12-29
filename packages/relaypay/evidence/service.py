import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from relaypay.event_delivery.models import (
    EventRecipient,
    MerchantEvent,
    WebhookDelivery,
    WebhookDeliveryAttempt,
    WebhookEndpointVersion,
)
from relaypay.identity.models import Environment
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

MAX_EVIDENCE_ROWS = 100
# The payment's own status in this view's established upper-case spelling.
_STATUS_LABELS = {"authorised": "AUTHORIZED"}


def _time(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _digest(value: bytes | None) -> str | None:
    return value.hex() if value else None


def payment_evidence(
    session: Session, *, organisation_id: uuid.UUID, payment_public_id: str
) -> dict[str, Any] | None:
    payment = session.scalar(
        select(PaymentIntent).where(
            PaymentIntent.organisation_id == organisation_id,
            PaymentIntent.public_id == payment_public_id,
        )
    )
    if payment is None:
        return None
    resources: list[Any] = []
    for model in (Authorization, Capture, Void, Refund):
        resources.extend(
            session.scalars(
                select(model)
                .where(
                    model.organisation_id == organisation_id,
                    model.payment_intent_id == payment.id,
                )
                .order_by(model.created_at, model.id)
                .limit(MAX_EVIDENCE_ROWS)
            )
        )
    # No index finds operations by payment. A commit trigger gives each one a resource above, made
    # in the same transaction, so the first rows of both are the same even past the limit.
    operations = (
        list(
            session.scalars(
                select(ProviderOperation)
                .where(
                    ProviderOperation.organisation_id == organisation_id,
                    ProviderOperation.payment_intent_id == payment.id,
                    ProviderOperation.id.in_([item.provider_operation_id for item in resources]),
                )
                .options(
                    defer(ProviderOperation.provider_request_bytes, raiseload=True),
                    defer(ProviderOperation.terminal_response_bytes, raiseload=True),
                )
                .order_by(ProviderOperation.created_at, ProviderOperation.id)
                .limit(MAX_EVIDENCE_ROWS)
            )
        )
        if resources
        else []
    )
    operation_ids = [item.id for item in operations]
    attempts = (
        list(
            session.scalars(
                select(ProviderAttempt)
                .where(
                    ProviderAttempt.organisation_id == organisation_id,
                    ProviderAttempt.provider_operation_id.in_(operation_ids),
                )
                .options(defer(ProviderAttempt.response_bytes, raiseload=True))
                .order_by(ProviderAttempt.created_at, ProviderAttempt.id)
                .limit(MAX_EVIDENCE_ROWS)
            )
        )
        if operation_ids
        else []
    )
    histories = (
        list(
            session.scalars(
                select(OperationHistory)
                .where(
                    OperationHistory.organisation_id == organisation_id,
                    OperationHistory.provider_operation_id.in_(operation_ids),
                )
                .order_by(OperationHistory.created_at, OperationHistory.id)
                .limit(MAX_EVIDENCE_ROWS)
            )
        )
        if operation_ids
        else []
    )
    events = list(
        session.scalars(
            select(MerchantEvent)
            .where(
                MerchantEvent.organisation_id == organisation_id,
                MerchantEvent.payment_intent_id == payment.id,
            )
            .options(defer(MerchantEvent.event_bytes, raiseload=True))
            .order_by(MerchantEvent.occurred_at, MerchantEvent.id)
            .limit(MAX_EVIDENCE_ROWS)
        )
    )
    event_ids = [item.id for item in events]
    recipients = (
        list(
            session.scalars(
                select(EventRecipient)
                .where(
                    EventRecipient.organisation_id == organisation_id,
                    EventRecipient.merchant_event_id.in_(event_ids),
                )
                .order_by(EventRecipient.created_at, EventRecipient.id)
                .limit(MAX_EVIDENCE_ROWS)
            )
        )
        if event_ids
        else []
    )
    recipient_ids = [item.id for item in recipients]
    deliveries = (
        list(
            session.scalars(
                select(WebhookDelivery)
                .where(
                    WebhookDelivery.organisation_id == organisation_id,
                    WebhookDelivery.event_recipient_id.in_(recipient_ids),
                )
                .order_by(WebhookDelivery.created_at, WebhookDelivery.id)
                .limit(MAX_EVIDENCE_ROWS)
            )
        )
        if recipient_ids
        else []
    )
    delivery_ids = [item.id for item in deliveries]
    delivery_attempts = (
        list(
            session.scalars(
                select(WebhookDeliveryAttempt)
                .where(
                    WebhookDeliveryAttempt.organisation_id == organisation_id,
                    WebhookDeliveryAttempt.webhook_delivery_id.in_(delivery_ids),
                )
                .order_by(WebhookDeliveryAttempt.created_at, WebhookDeliveryAttempt.id)
                .limit(MAX_EVIDENCE_ROWS)
            )
        )
        if delivery_ids
        else []
    )
    journals = (
        list(
            session.scalars(
                select(Journal)
                .where(
                    Journal.organisation_id == organisation_id,
                    Journal.provider_operation_id.in_(operation_ids),
                )
                .order_by(Journal.created_at, Journal.id)
                .limit(MAX_EVIDENCE_ROWS)
            )
        )
        if operation_ids
        else []
    )
    journal_ids = [item.id for item in journals]
    posting_rows = (
        list(
            session.execute(
                select(Posting, LedgerAccount.code)
                .join(
                    LedgerAccount,
                    (LedgerAccount.id == Posting.account_id)
                    & (LedgerAccount.organisation_id == Posting.organisation_id),
                )
                .where(
                    Posting.organisation_id == organisation_id,
                    Posting.journal_id.in_(journal_ids),
                )
                # Bounded by the journals above. Cutting a journal's postings short would
                # make a balanced ledger look unbalanced.
                .order_by(Posting.created_at, Posting.id)
            )
        )
        if journal_ids
        else []
    )
    idempotency = (
        list(
            session.scalars(
                select(IdempotencyRecord)
                .where(
                    IdempotencyRecord.organisation_id == organisation_id,
                    IdempotencyRecord.provider_operation_id.in_(operation_ids),
                )
                .options(defer(IdempotencyRecord.response_bytes, raiseload=True))
                .limit(MAX_EVIDENCE_ROWS)
            )
        )
        if operation_ids
        else []
    )
    captures = [item for item in resources if isinstance(item, Capture)]
    refunds = [item for item in resources if isinstance(item, Refund)]
    captured_amount = sum(item.amount for item in captures if item.status == "SUCCEEDED")
    refunded_amount = sum(item.amount for item in refunds if item.status == "SUCCEEDED")
    reserved_amount = sum(
        item.amount for item in refunds if item.status in {"PROCESSING", "REQUIRES_REVIEW"}
    )
    journal_public_ids = {item.id: item.public_id for item in journals}
    operation_public_ids = {item.id: item.public_id for item in operations}
    finalized_at = {item.id: item.finalized_at for item in operations}
    event_public_ids = {item.id: item.public_id for item in events}
    recipient_event_public_ids = {
        item.id: event_public_ids.get(item.merchant_event_id) for item in recipients
    }
    types = {item.id: item.event_type for item in events}
    event_types = {item.id: types.get(item.merchant_event_id) for item in recipients}
    delivery_public_ids = {item.id: item.public_id for item in deliveries}
    endpoint_public_ids: dict[uuid.UUID, str] = {
        endpoint_id: public_id
        for endpoint_id, public_id in session.execute(
            select(WebhookEndpointVersion.id, WebhookEndpointVersion.public_id).where(
                WebhookEndpointVersion.organisation_id == organisation_id,
                WebhookEndpointVersion.id.in_([item.endpoint_version_id for item in recipients]),
            )
        )
    }
    customer = session.get_one(Customer, payment.customer_id)
    return {
        "paymentIntent": {
            "id": payment.public_id,
            "environmentId": session.scalar(
                select(Environment.public_id).where(Environment.id == payment.environment_id)
            ),
            "merchantReference": payment.merchant_reference,
            "customer": {
                "id": customer.public_id,
                "merchantCustomerReference": customer.merchant_customer_reference,
                "displayName": customer.display_name,
            },
            "amount": payment.amount,
            "currency": payment.currency,
            "createdAt": _time(payment.created_at),
            "status": _STATUS_LABELS.get(payment.status, payment.status.upper()),
            "refundAvailability": {
                "captured": captured_amount,
                "succeededRefunds": refunded_amount,
                "reservedRefunds": reserved_amount,
                "available": captured_amount - refunded_amount - reserved_amount,
            },
        },
        "resources": [
            {
                "id": item.public_id,
                "operationId": operation_public_ids.get(item.provider_operation_id),
                "type": item.__class__.__name__.upper(),
                "status": item.status,
                "amount": item.amount,
                "currency": item.currency,
                "createdAt": _time(item.created_at),
                "finalizedAt": _time(finalized_at.get(item.provider_operation_id)),
            }
            for item in resources
        ],
        "idempotency": [
            {
                "keyHint": item.key_hint,
                "fingerprintSummary": item.fingerprint_summary,
                "isTerminal": item.is_terminal,
                "responseSha256": _digest(item.response_sha256),
            }
            for item in idempotency
        ],
        "providerOperations": [
            {
                "id": item.public_id,
                "kind": item.kind,
                "stableProviderKey": item.stable_provider_key,
                "status": item.status,
                "attemptCount": item.attempt_count,
                "requestSha256": _digest(item.provider_request_sha256),
                "responseSha256": _digest(item.terminal_response_sha256),
                "finalizedAt": _time(item.finalized_at),
            }
            for item in operations
        ],
        "providerAttempts": [
            {
                "operationId": operation_public_ids.get(item.provider_operation_id),
                "sequence": item.sequence,
                "kind": item.attempt_kind,
                "state": item.state,
                "requestSha256": _digest(item.request_sha256),
                "responseSha256": _digest(item.response_sha256),
                "httpStatus": item.response_http_status,
                "classification": item.classification,
                "safeErrorCode": item.safe_error_code,
                "startedAt": _time(item.started_at),
                "completedAt": _time(item.completed_at),
            }
            for item in attempts
        ],
        "operationHistory": [
            {
                "operationId": operation_public_ids.get(item.provider_operation_id),
                "from": item.from_status,
                "to": item.to_status,
                "reason": item.reason_code,
                "actor": item.actor_type,
                "correlationId": item.correlation_id,
                "at": _time(item.created_at),
            }
            for item in histories
        ],
        "ledger": {
            "journals": [
                {
                    "id": item.public_id,
                    "type": item.journal_type,
                    "currency": item.currency,
                    "postedAt": _time(item.posted_at),
                }
                for item in journals
            ],
            "postings": [
                {
                    "journalId": journal_public_ids[item.journal_id],
                    "accountCode": account_code,
                    "side": item.side,
                    "amount": item.amount,
                    "currency": item.currency,
                }
                for item, account_code in posting_rows
            ],
        },
        "events": [
            {
                "id": item.public_id,
                "type": item.event_type,
                "sha256": _digest(item.event_sha256),
                "occurredAt": _time(item.occurred_at),
            }
            for item in events
        ],
        "recipients": [
            {
                "id": str(item.id),
                "eventId": event_public_ids.get(item.merchant_event_id),
                "endpointVersionId": endpoint_public_ids.get(item.endpoint_version_id),
            }
            for item in recipients
        ],
        "deliveries": [
            {
                "id": item.public_id,
                "eventId": recipient_event_public_ids.get(item.event_recipient_id),
                "eventType": event_types.get(item.event_recipient_id),
                "status": item.status,
                "attemptCount": item.attempt_count,
                "deliveredAt": _time(item.delivered_at),
                "deadLetteredAt": _time(item.dead_lettered_at),
            }
            for item in deliveries
        ],
        "deliveryAttempts": [
            {
                "deliveryId": delivery_public_ids.get(item.webhook_delivery_id),
                "sequence": item.sequence,
                "result": item.result,
                "eventSha256": _digest(item.event_sha256),
                "httpStatus": item.response_http_status,
                "safeErrorCode": item.safe_error_code,
                "startedAt": _time(item.started_at),
                "completedAt": _time(item.completed_at),
            }
            for item in delivery_attempts
        ],
        "limits": {"perCollection": MAX_EVIDENCE_ROWS},
    }
