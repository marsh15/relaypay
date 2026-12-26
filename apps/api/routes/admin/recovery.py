"""Subscriptions and the recovery of failed recurring payments."""

import hashlib
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query
from pydantic import AwareDatetime, Field
from relaypay.agent_runtime.workflows import resolve_admin_scope
from relaypay.contracts import StrictRequest
from relaypay.errors import not_found
from relaypay.idempotency import canonical_json_bytes
from relaypay.identity.security import Principal
from relaypay.identity.service import append_audit
from relaypay.payments.models import Customer
from relaypay.payments.service import MAX_PAYMENT_AMOUNT
from relaypay.subscriptions.execution import (
    execute_message_action,
    execute_payment_action,
)
from relaypay.subscriptions.intake import (
    RecurringPaymentFailedEnvelope,
    consume_recurring_payment_failed,
)
from relaypay.subscriptions.models import (
    RecoveryCase,
    RecoveryOptOut,
    RecurringPaymentAttempt,
    ScheduledRecoveryAction,
    Subscription,
    SubscriptionInvoice,
)
from relaypay.subscriptions.service import (
    create_invoice,
    create_subscription,
    list_recovery_cases,
    read_recovery_case,
    record_opt_out,
)
from sqlalchemy import select

from apps.api.routes.admin.common import AdminDeps


class SubscriptionConsent(StrictRequest):
    channels: list[Literal["EMAIL", "WHATSAPP", "IN_APP"]] = Field(max_length=3)
    display_name: str = Field(alias="displayName", min_length=1, max_length=128)


class SubscriptionCreate(StrictRequest):
    customer_id: str = Field(alias="customerId", pattern=r"^cus_[0-9a-f]{32}$")
    external_id: str = Field(alias="externalId", min_length=1, max_length=128)
    plan_reference: str = Field(alias="planReference", min_length=1, max_length=128)
    amount: int = Field(gt=0, le=MAX_PAYMENT_AMOUNT)
    consent: SubscriptionConsent


class SubscriptionInvoiceCreate(StrictRequest):
    external_id: str = Field(alias="externalId", min_length=1, max_length=128)
    # Strict mode refuses JSON strings here, which would refuse every request.
    due_at: AwareDatetime = Field(alias="dueAt", strict=False)


class RecurringFailureCreate(StrictRequest):
    subscription_id: str = Field(alias="subscriptionId", pattern=r"^sub_[0-9a-f]{32}$")
    provider_attempt_id: str = Field(alias="providerAttemptId", min_length=1, max_length=128)
    provider_code: str = Field(alias="providerCode", min_length=1, max_length=64)
    # A success is accepted only to resolve an attempt first reported as TRANSPORT_UNKNOWN.
    outcome: Literal["VERIFIED_FAILED", "VERIFIED_SUCCEEDED", "TRANSPORT_UNKNOWN"]
    evidence: dict[str, object]


class RecoveryOptOutCreate(StrictRequest):
    source_event_id: str = Field(alias="sourceEventId", pattern=r"^bev_[0-9a-f]{32}$")
    channel: Literal["ALL", "EMAIL", "WHATSAPP", "IN_APP"] = "ALL"


def _customer_view(customer: Customer) -> dict[str, str | None]:
    return {
        "id": customer.public_id,
        "merchantCustomerReference": customer.merchant_customer_reference,
        "displayName": customer.display_name,
    }


def add_routes(router: APIRouter, deps: AdminDeps) -> None:
    PrincipalDep = Annotated[Principal, Depends(deps.principal)]
    WriterDep = Annotated[Principal, Depends(deps.writer)]
    session_factory = deps.session_factory
    resolved_communication_network = deps.communication_network
    resolved_recurring_payment_network = deps.recurring_payment_network

    @router.get("/admin/v1/environments/{environment_id}/subscriptions")
    def get_subscriptions(
        environment_id: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="financial:read",
            )
            items = session.scalars(
                select(Subscription)
                .where(
                    Subscription.organisation_id == organisation_id,
                    Subscription.environment_id == resolved_environment_id,
                )
                .order_by(Subscription.created_at.desc(), Subscription.id.desc())
                .limit(limit)
            ).all()
            return [
                {
                    "id": item.public_id,
                    "externalId": item.external_id,
                    "planReference": item.plan_reference,
                    "amount": item.amount,
                    "currency": item.currency,
                    "status": item.status,
                    "consentSha256": item.consent_sha256.hex(),
                    "createdAt": item.created_at.isoformat(),
                }
                for item in items
            ]

    @router.post("/admin/v1/environments/{environment_id}/subscriptions", status_code=201)
    def post_subscription(
        environment_id: str,
        payload: SubscriptionCreate,
        principal: WriterDep,
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="workflows:write",
            )
            item = create_subscription(
                session,
                organisation_id=organisation_id,
                environment_id=resolved_environment_id,
                customer_public_id=payload.customer_id,
                external_id=payload.external_id,
                plan_reference=payload.plan_reference,
                amount=payload.amount,
                consent=payload.consent.model_dump(mode="json", by_alias=True),
            )
            if item in session.new:  # a repeat returns the stored subscription
                append_audit(
                    session,
                    principal=principal,
                    environment_id=resolved_environment_id,
                    action="SUBSCRIPTION_CREATED",
                    target_type="SUBSCRIPTION",
                    target_id=item.public_id,
                    details={"customerId": payload.customer_id, "amount": item.amount},
                )
            return {"id": item.public_id, "status": item.status}

    @router.post(
        "/admin/v1/environments/{environment_id}/subscriptions/{subscription_id}/invoices",
        status_code=201,
    )
    def post_subscription_invoice(
        environment_id: str,
        subscription_id: str,
        payload: SubscriptionInvoiceCreate,
        principal: WriterDep,
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="workflows:write",
            )
            subscription = session.scalar(
                select(Subscription).where(
                    Subscription.organisation_id == organisation_id,
                    Subscription.environment_id == resolved_environment_id,
                    Subscription.public_id == subscription_id,
                )
            )
            if subscription is None:
                raise not_found("Subscription")
            item = create_invoice(
                session,
                subscription=subscription,
                external_id=payload.external_id,
                due_at=datetime.fromisoformat(payload.due_at.isoformat()),
            )
            if item in session.new:  # a repeat returns the stored invoice
                append_audit(
                    session,
                    principal=principal,
                    environment_id=resolved_environment_id,
                    action="SUBSCRIPTION_INVOICE_CREATED",
                    target_type="SUBSCRIPTION_INVOICE",
                    target_id=item.public_id,
                    details={"subscriptionId": subscription.public_id, "amount": item.amount},
                )
            return {"id": item.public_id, "status": item.status}

    @router.post(
        "/admin/v1/environments/{environment_id}/subscription-invoices/{invoice_id}/failures",
        status_code=202,
    )
    def post_recurring_failure(
        environment_id: str,
        invoice_id: str,
        payload: RecurringFailureCreate,
        principal: WriterDep,
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=255)
        ],
    ) -> dict[str, object]:
        now = datetime.now(UTC)
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="workflows:write",
            )
            invoice = session.scalar(
                select(SubscriptionInvoice).where(
                    SubscriptionInvoice.organisation_id == organisation_id,
                    SubscriptionInvoice.environment_id == resolved_environment_id,
                    SubscriptionInvoice.public_id == invoice_id,
                )
            )
            if invoice is None:
                raise not_found("Subscription invoice")
            event_payload = {
                "subscriptionId": payload.subscription_id,
                "invoiceId": invoice.public_id,
                "providerAttemptId": payload.provider_attempt_id,
                "providerCode": payload.provider_code,
                "outcome": payload.outcome,
                "evidence": payload.evidence,
            }
            event_hex = hashlib.sha256(
                f"{organisation_id}:{resolved_environment_id}:{idempotency_key}".encode()
            ).hexdigest()[:32]
            envelope = RecurringPaymentFailedEnvelope.model_validate(
                {
                    "eventId": f"bev_{event_hex}",
                    "eventType": "recurring-payment.failed.v1",
                    "schemaVersion": 1,
                    "occurredAt": now,
                    "organisationId": principal.organisation_public_id,
                    "environmentId": environment_id,
                    "resourceType": "subscription_invoice",
                    "resourceId": invoice.public_id,
                    "payload": event_payload,
                    "payloadSha256": hashlib.sha256(
                        canonical_json_bytes(event_payload)
                    ).hexdigest(),
                }
            )
            result = consume_recurring_payment_failed(session, envelope)
            case_id = None if result.case is None else result.case.public_id
            if not result.replayed:
                append_audit(
                    session,
                    principal=principal,
                    environment_id=resolved_environment_id,
                    action="RECURRING_PAYMENT_REPORTED",
                    target_type="SUBSCRIPTION_INVOICE",
                    target_id=invoice.public_id,
                    details={
                        "attemptId": result.attempt.public_id,
                        "outcome": result.attempt.outcome,
                        "recoveryCaseId": case_id,
                    },
                )
            if result.case is not None:
                status: str = result.case.status
            elif result.attempt.outcome == "TRANSPORT_UNKNOWN":
                status = "LOOKUP_REQUIRED"
            else:
                status = "PAID"  # nothing to recover
            return {
                "attemptId": result.attempt.public_id,
                "caseId": case_id,
                "status": status,
            }

    @router.get("/admin/v1/environments/{environment_id}/recovery-cases")
    def get_recovery_cases(
        environment_id: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            return [
                {
                    "id": item.public_id,
                    "status": item.status,
                    "classification": item.classification,
                    "paymentRetryCount": item.payment_retry_count,
                    "messageCount": item.message_count,
                    "expiresAt": item.expires_at.isoformat(),
                    "createdAt": item.created_at.isoformat(),
                    "customer": _customer_view(customer),
                    "planReference": subscription.plan_reference,
                    "amount": invoice.amount,
                    "currency": invoice.currency,
                }
                for item, invoice, subscription, customer in list_recovery_cases(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                    limit=limit,
                )
            ]

    @router.get("/admin/v1/environments/{environment_id}/recovery-cases/{case_id}")
    def get_recovery_case(
        environment_id: str, case_id: str, principal: PrincipalDep
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            case, subscription, invoice, actions = read_recovery_case(
                session,
                principal=principal,
                environment_public_id=environment_id,
                case_public_id=case_id,
            )
            customer = session.get_one(Customer, subscription.customer_id)
            failure = session.get_one(RecurringPaymentAttempt, case.trigger_attempt_id)
            return {
                "id": case.public_id,
                "status": case.status,
                "classification": case.classification,
                "terminationReason": case.termination_reason,
                "customer": _customer_view(customer),
                "failedAttempt": {
                    "id": failure.provider_attempt_id,
                    "code": failure.provider_code,
                    "occurredAt": failure.occurred_at.isoformat(),
                },
                "subscription": {
                    "id": subscription.public_id,
                    "planReference": subscription.plan_reference,
                    "consentChannels": subscription.consent.get("channels", []),
                    "consentSha256": subscription.consent_sha256.hex(),
                },
                "invoice": {
                    "id": invoice.public_id,
                    "amount": invoice.amount,
                    "currency": invoice.currency,
                    "status": invoice.status,
                },
                "actions": [
                    {
                        "id": action.public_id,
                        "sequence": action.sequence,
                        "type": action.action_type,
                        "channel": action.channel,
                        "status": action.status,
                        "scheduledFor": action.scheduled_for.isoformat(),
                        "due": action.scheduled_for <= datetime.now(UTC),
                        "payloadSha256": action.payload_sha256.hex(),
                        "responseCode": action.response_code,
                    }
                    for action in actions
                ],
            }

    @router.post(
        "/admin/v1/environments/{environment_id}/recovery-actions/{action_id}/execute",
        status_code=202,
    )
    def post_recovery_action(
        environment_id: str,
        action_id: str,
        principal: WriterDep,
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="workflows:write",
            )
            action = session.scalar(
                select(ScheduledRecoveryAction).where(
                    ScheduledRecoveryAction.organisation_id == organisation_id,
                    ScheduledRecoveryAction.environment_id == resolved_environment_id,
                    ScheduledRecoveryAction.public_id == action_id,
                )
            )
            if action is None:
                raise not_found("Recovery action")
            action_type = action.action_type
            case_id = session.get_one(RecoveryCase, action.recovery_case_id).public_id
            append_audit(
                session,
                principal=principal,
                environment_id=resolved_environment_id,
                action="RECOVERY_ACTION_REQUESTED",
                target_type="RECOVERY_CASE",
                target_id=case_id,
                details={"actionId": action.public_id, "type": action_type},
            )
        item = (
            execute_message_action(
                session_factory,
                action_public_id=action_id,
                network=resolved_communication_network,
            )
            if action_type == "MESSAGE"
            else execute_payment_action(
                session_factory,
                action_public_id=action_id,
                network=resolved_recurring_payment_network,
            )
        )
        return {"id": item.public_id, "status": item.status}

    @router.post(
        "/admin/v1/environments/{environment_id}/recovery-cases/{case_id}/opt-outs",
        status_code=201,
    )
    def post_recovery_opt_out(
        environment_id: str,
        case_id: str,
        payload: RecoveryOptOutCreate,
        principal: WriterDep,
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="workflows:write",
            )
            case = session.scalar(
                select(RecoveryCase)
                .where(
                    RecoveryCase.organisation_id == organisation_id,
                    RecoveryCase.environment_id == resolved_environment_id,
                    RecoveryCase.public_id == case_id,
                )
                .with_for_update()
            )
            if case is None:
                raise not_found("Recovery case")
            known = session.scalar(
                select(RecoveryOptOut.id).where(
                    RecoveryOptOut.source_event_id == payload.source_event_id
                )
            )
            item = record_opt_out(
                session,
                case=case,
                source_event_id=payload.source_event_id,
                channel=payload.channel,
                received_at=datetime.now(UTC),
            )
            if known is None:  # a repeat of the same opt-out changes nothing
                append_audit(
                    session,
                    principal=principal,
                    environment_id=resolved_environment_id,
                    action="RECOVERY_OPT_OUT_RECORDED",
                    target_type="RECOVERY_CASE",
                    target_id=case.public_id,
                    details={"channel": item.channel},
                )
            return {"id": item.public_id, "caseStatus": case.status}
