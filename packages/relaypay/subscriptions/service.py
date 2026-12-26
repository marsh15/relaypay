import hashlib
import logging
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from relaypay.agent_runtime.models import WorkflowRun
from relaypay.agent_runtime.workflows import resolve_admin_scope
from relaypay.errors import RelayPayError, not_found
from relaypay.idempotency import canonical_json_bytes
from relaypay.identity.models import Environment
from relaypay.identity.security import Principal
from relaypay.identity.service import append_system_audit
from relaypay.ids import new_public_id, new_uuid
from relaypay.payments.models import Customer
from relaypay.subscriptions.models import (
    RecoveryCase,
    RecoveryOptOut,
    RecoveryPolicyVersion,
    RecurringPaymentAttempt,
    ScheduledRecoveryAction,
    Subscription,
    SubscriptionInvoice,
)
from relaypay.subscriptions.policy import (
    PROVIDER_CODE_CLASSIFICATION,
    FailureClassification,
    PolicyDefinition,
    ProposedAction,
    classify_provider_code,
    propose_actions,
)

logger = logging.getLogger(__name__)

TERMINAL_CASE_STATES = frozenset({"RECOVERED", "TERMINATED"})
# Stable keys of scheduled recovery actions; also their recurring attempts' provider ids.
RECOVERY_KEY_PREFIX = "recovery:"


def create_subscription(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    customer_public_id: str,
    external_id: str,
    plan_reference: str,
    amount: int,
    consent: dict[str, object],
) -> Subscription:
    consent_bytes = canonical_json_bytes(consent)
    consent_digest = hashlib.sha256(consent_bytes).digest()
    # Equal requests at the same moment take turns, so that the later ones find the first one's row.
    session.execute(
        select(Environment.id)
        .where(Environment.id == environment_id)
        .with_for_update(key_share=True)
    )
    existing = session.scalar(
        select(Subscription).where(
            Subscription.organisation_id == organisation_id,
            Subscription.environment_id == environment_id,
            Subscription.external_id == external_id,
        )
    )
    if existing is not None:
        if (
            existing.plan_reference != plan_reference
            or existing.amount != amount
            or existing.consent_sha256 != consent_digest
        ):
            raise RelayPayError(
                code="SUBSCRIPTION_SOURCE_CONFLICT",
                message="Subscription identifier was reused with different content",
                http_status=409,
            )
        return existing
    customer = session.scalar(
        select(Customer).where(
            Customer.organisation_id == organisation_id,
            Customer.environment_id == environment_id,
            Customer.public_id == customer_public_id,
        )
    )
    if customer is None:
        raise not_found("Customer")
    item = Subscription(
        id=new_uuid(),
        public_id=new_public_id("sub"),
        organisation_id=organisation_id,
        environment_id=environment_id,
        customer_id=customer.id,
        external_id=external_id,
        plan_reference=plan_reference,
        amount=amount,
        currency="INR",
        consent=consent,
        consent_sha256=consent_digest,
        status="ACTIVE",
    )
    session.add(item)
    return item


def create_invoice(
    session: Session,
    *,
    subscription: Subscription,
    external_id: str,
    due_at: datetime,
) -> SubscriptionInvoice:
    session.execute(  # taking turns, as above
        select(Subscription.id)
        .where(Subscription.id == subscription.id)
        .with_for_update(key_share=True)
    )
    existing = session.scalar(
        select(SubscriptionInvoice).where(
            SubscriptionInvoice.subscription_id == subscription.id,
            SubscriptionInvoice.external_id == external_id,
        )
    )
    if existing is not None:
        if existing.due_at != due_at or existing.amount != subscription.amount:
            raise RelayPayError(
                code="INVOICE_SOURCE_CONFLICT",
                message="Invoice identifier was reused with different content",
                http_status=409,
            )
        return existing
    item = SubscriptionInvoice(
        id=new_uuid(),
        public_id=new_public_id("inv"),
        organisation_id=subscription.organisation_id,
        environment_id=subscription.environment_id,
        subscription_id=subscription.id,
        external_id=external_id,
        amount=subscription.amount,
        currency=subscription.currency,
        due_at=due_at,
        status="OPEN",
    )
    session.add(item)
    return item


def ensure_default_policy(
    session: Session, *, organisation_id: uuid.UUID, environment_id: uuid.UUID
) -> RecoveryPolicyVersion:
    existing = session.scalar(
        select(RecoveryPolicyVersion).where(
            RecoveryPolicyVersion.organisation_id == organisation_id,
            RecoveryPolicyVersion.environment_id == environment_id,
            RecoveryPolicyVersion.status == "ACTIVE",
        )
    )
    if existing is not None:
        return existing
    definition = PolicyDefinition()
    value = {
        "maxPaymentRetries": definition.max_payment_retries,
        "maxMessages": definition.max_messages,
        "windowDays": definition.window_days,
        "retryWindowsHours": list(definition.retry_windows_hours),
        "messageWindowsHours": list(definition.message_windows_hours),
    }
    item = RecoveryPolicyVersion(
        id=new_uuid(),
        public_id=new_public_id("rpv"),
        organisation_id=organisation_id,
        environment_id=environment_id,
        version=1,
        max_payment_retries=definition.max_payment_retries,
        max_messages=definition.max_messages,
        window_days=definition.window_days,
        retry_windows_hours=list(definition.retry_windows_hours),
        message_windows_hours=list(definition.message_windows_hours),
        policy_sha256=hashlib.sha256(canonical_json_bytes(value)).digest(),
        status="ACTIVE",
    )
    session.add(item)
    return item


def policy_definition(policy: RecoveryPolicyVersion) -> PolicyDefinition:
    return PolicyDefinition(
        max_payment_retries=policy.max_payment_retries,
        max_messages=policy.max_messages,
        window_days=policy.window_days,
        retry_windows_hours=tuple(policy.retry_windows_hours),
        message_windows_hours=tuple(policy.message_windows_hours),
    )


def record_payment_attempt(
    session: Session,
    *,
    invoice: SubscriptionInvoice,
    provider_attempt_id: str,
    provider_code: str,
    outcome: str,
    occurred_at: datetime,
    evidence: dict[str, object],
) -> RecurringPaymentAttempt:
    if provider_attempt_id.startswith(RECOVERY_KEY_PREFIX):
        # The recovery executor stores its own retries under this prefix in the same unique
        # column. A reported attempt there could pre-empt a scheduled retry's key.
        raise RelayPayError(
            code="INVALID_PROVIDER_ATTEMPT_ID",
            message=f"providerAttemptId must not start with {RECOVERY_KEY_PREFIX}",
            http_status=422,
        )
    digest = hashlib.sha256(canonical_json_bytes(evidence)).digest()
    earlier = session.scalars(
        select(RecurringPaymentAttempt).where(
            RecurringPaymentAttempt.provider_attempt_id == provider_attempt_id
        )
    ).all()
    for existing in earlier:
        if (
            existing.invoice_id == invoice.id
            and existing.provider_code == provider_code
            and existing.outcome == outcome
            and existing.evidence_sha256 == digest
        ):
            return existing
    resolves_unknown = (
        outcome != "TRANSPORT_UNKNOWN"
        and len(earlier) == 1
        and earlier[0].outcome == "TRANSPORT_UNKNOWN"
        and earlier[0].invoice_id == invoice.id
    )
    if earlier and not resolves_unknown:
        raise RelayPayError(
            code="RECURRING_ATTEMPT_CONFLICT",
            message="Provider attempt identifier is already bound to a different payment",
            http_status=409,
        )
    if outcome not in {"VERIFIED_FAILED", "VERIFIED_SUCCEEDED", "TRANSPORT_UNKNOWN"}:
        raise ValueError("unsupported recurring payment outcome")
    if outcome == "VERIFIED_SUCCEEDED" and not resolves_unknown:
        raise RelayPayError(
            code="RECOVERY_NOT_REQUIRED",
            message="A success is accepted only for an attempt reported as TRANSPORT_UNKNOWN",
            http_status=409,
        )
    classification: FailureClassification | None = None
    try:
        if outcome != "VERIFIED_SUCCEEDED":
            classification = classify_provider_code(provider_code)
        elif provider_code in PROVIDER_CODE_CLASSIFICATION:
            raise ValueError("a success cannot carry a failure code")
        if outcome == "VERIFIED_FAILED" and classification == "TRANSPORT_UNKNOWN":
            raise ValueError("an unknown transport outcome is not a verified failure")
    except ValueError as error:
        raise RelayPayError(
            code="UNSUPPORTED_PROVIDER_CODE",
            message="The provider code does not fit the reported recurring payment outcome",
            http_status=422,
        ) from error
    previous = session.scalar(
        select(RecurringPaymentAttempt.attempt_number)
        .where(RecurringPaymentAttempt.invoice_id == invoice.id)
        .order_by(RecurringPaymentAttempt.attempt_number.desc())
        .limit(1)
    )
    item = RecurringPaymentAttempt(
        id=new_uuid(),
        public_id=new_public_id("rpa"),
        organisation_id=invoice.organisation_id,
        environment_id=invoice.environment_id,
        invoice_id=invoice.id,
        attempt_number=(previous or 0) + 1,
        provider_attempt_id=provider_attempt_id,
        outcome=outcome,
        failure_classification=classification,
        provider_code=provider_code,
        evidence=evidence,
        evidence_sha256=digest,
        occurred_at=occurred_at,
    )
    session.add(item)
    if outcome == "VERIFIED_SUCCEEDED":
        settle_invoice(session, invoice=invoice, attempt=item)
    elif invoice.status != "PAID":  # a later attempt never un-pays an invoice
        invoice.status = "FAILED"
    return item


def settle_invoice(
    session: Session, *, invoice: SubscriptionInvoice, attempt: RecurringPaymentAttempt
) -> None:
    """Mark the invoice paid by this attempt, or report that it has now been paid twice."""
    if invoice.status != "PAID":
        invoice.status = "PAID"
        invoice.paid_at = attempt.occurred_at
        return
    append_system_audit(
        session,
        organisation_id=invoice.organisation_id,
        environment_id=invoice.environment_id,
        action="INVOICE_PAID_TWICE",
        target_type="SUBSCRIPTION_INVOICE",
        target_id=invoice.public_id,
        details={"providerAttemptId": attempt.provider_attempt_id, "amount": invoice.amount},
    )
    logger.error("subscription invoice %s was paid twice", invoice.public_id)


def _locked_subscription(session: Session, subscription_id: uuid.UUID) -> Subscription:
    """The subscription as it is now, locked, so that its status follows all of its invoices.

    Two invoices can fail or recover at once. The lock makes the second one see the first, and
    without the refresh SQLAlchemy would compare a new status with a stale one and write nothing.
    """
    return session.get_one(
        Subscription, subscription_id, with_for_update=True, populate_existing=True
    )


def open_recovery_case(
    session: Session,
    *,
    subscription: Subscription,
    invoice: SubscriptionInvoice,
    trigger_attempt: RecurringPaymentAttempt,
    workflow_run: WorkflowRun,
    policy: RecoveryPolicyVersion,
    now: datetime,
) -> RecoveryCase:
    existing = session.scalar(select(RecoveryCase).where(RecoveryCase.invoice_id == invoice.id))
    if existing is not None:
        return existing
    if trigger_attempt.outcome == "TRANSPORT_UNKNOWN":
        raise RelayPayError(
            code="AMBIGUOUS_RECURRING_PAYMENT",
            message="Unknown provider outcomes require lookup and cannot start recovery",
            http_status=409,
        )
    if trigger_attempt.outcome != "VERIFIED_FAILED":
        raise RelayPayError(
            code="RECOVERY_NOT_REQUIRED",
            message="Only a verified failed payment can start recovery",
            http_status=409,
        )
    if trigger_attempt.failure_classification is None:
        raise ValueError("failed payment attempt requires a failure classification")
    classification: FailureClassification = trigger_attempt.failure_classification  # type: ignore[assignment]
    # Decided before the insert so a case is never written in a state it immediately leaves.
    proposed: tuple[ProposedAction, ...] = ()
    closed_because: str | None = None
    if classification == "NON_RETRYABLE_HARD_DECLINE":
        closed_because = "NON_RETRYABLE_FAILURE"
    else:
        proposed = propose_actions(
            classification=classification,
            consent=subscription.consent,
            started_at=now,
            policy=policy_definition(policy),
        )
        if not proposed:
            closed_because = "NO_CONSENTED_ACTION"
    item = RecoveryCase(
        id=new_uuid(),
        public_id=new_public_id("rcy"),
        organisation_id=subscription.organisation_id,
        environment_id=subscription.environment_id,
        subscription_id=subscription.id,
        invoice_id=invoice.id,
        trigger_attempt_id=trigger_attempt.id,
        policy_version_id=policy.id,
        workflow_run_id=workflow_run.id,
        status="TERMINATED" if closed_because else "SCHEDULED",
        classification=classification,
        payment_retry_count=0,
        message_count=0,
        started_at=now,
        expires_at=now + timedelta(days=policy.window_days),
        terminated_at=now if closed_because else None,
        termination_reason=closed_because,
    )
    _locked_subscription(session, subscription.id).status = "PAST_DUE"
    session.add(item)
    session.flush([item])
    if closed_because:
        workflow_run.status = "CANCELLED"
        workflow_run.completed_at = now
        return item
    for sequence, action in enumerate(proposed, start=1):
        payload = {
            "caseId": item.public_id,
            "invoiceId": invoice.public_id,
            "actionType": action.action_type,
            "channel": action.channel,
        }
        session.add(
            ScheduledRecoveryAction(
                id=new_uuid(),
                public_id=new_public_id("rsa"),
                organisation_id=item.organisation_id,
                environment_id=item.environment_id,
                recovery_case_id=item.id,
                sequence=sequence,
                action_type=action.action_type,
                channel=action.channel,
                scheduled_for=action.scheduled_for,
                stable_key=f"{RECOVERY_KEY_PREFIX}{item.public_id}:action:{sequence}",
                payload=payload,
                payload_sha256=hashlib.sha256(canonical_json_bytes(payload)).digest(),
                status="SCHEDULED",
            )
        )
    return item


def cancel_waiting_actions(
    session: Session, *, case: RecoveryCase, reason: str, action_types: tuple[str, ...]
) -> None:
    """Cancel actions that were never sent; ``response_code`` keeps the reason."""
    session.execute(
        update(ScheduledRecoveryAction)
        .where(
            ScheduledRecoveryAction.recovery_case_id == case.id,
            ScheduledRecoveryAction.action_type.in_(action_types),
            ScheduledRecoveryAction.status == "SCHEDULED",
        )
        .values(status="CANCELLED", response_code=reason)
    )


def record_decline(
    session: Session, *, case: RecoveryCase, classification: str | None, now: datetime
) -> None:
    """Stop what a verified decline rules out, whoever made the charge.

    The policy charges again only after a soft decline. Callers hold the case's row lock.
    """
    if classification == "NON_RETRYABLE_HARD_DECLINE":
        terminate_case(session, case=case, reason="NON_RETRYABLE_FAILURE", now=now)
    elif classification is None:
        # Nothing says the customer may be charged again.
        terminate_case(session, case=case, reason="UNCLASSIFIED_FAILURE", now=now)
    elif classification != "RETRYABLE_SOFT_DECLINE":
        # A message may still help the customer to replace the payment method.
        cancel_waiting_actions(
            session, case=case, reason="NON_RETRYABLE_FAILURE", action_types=("PAYMENT_RETRY",)
        )


def record_recovered_payment(session: Session, *, case: RecoveryCase, now: datetime) -> None:
    """The case's invoice is paid: close the case, and mark the subscription when that settles it.

    A payment can also land after an opt-out or expiry closed the case. The case then keeps its
    published outcome, but the money moved. Callers hold the case's row lock.
    """
    terminate_case(session, case=case, reason="PAYMENT_SUCCEEDED", now=now, recovered=True)
    subscription = _locked_subscription(session, case.subscription_id)
    still_failing = session.scalar(
        select(RecoveryCase.id)
        .join(SubscriptionInvoice, SubscriptionInvoice.id == RecoveryCase.invoice_id)
        .where(
            RecoveryCase.subscription_id == subscription.id,
            RecoveryCase.id != case.id,
            ~RecoveryCase.status.in_(TERMINAL_CASE_STATES),
            SubscriptionInvoice.status == "FAILED",
        )
        .limit(1)
    )
    if still_failing is None:
        subscription.status = "RECOVERED"


def terminate_case(
    session: Session, *, case: RecoveryCase, reason: str, now: datetime, recovered: bool = False
) -> None:
    """Close a case and cancel every action that has not been sent.

    An EXECUTING or AMBIGUOUS action was already sent, so its charge or message may have taken
    effect. It stays open and the worker resolves it by lookup only: cancelling it would lose
    track of money that may have moved. Callers hold the case's row lock.
    """
    if case.status in TERMINAL_CASE_STATES:
        return
    case.status = "RECOVERED" if recovered else "TERMINATED"
    case.terminated_at = now
    case.termination_reason = reason
    cancel_waiting_actions(
        session, case=case, reason=reason, action_types=("PAYMENT_RETRY", "MESSAGE")
    )
    workflow = session.get(WorkflowRun, case.workflow_run_id)
    if workflow is not None:
        workflow.status = "SUCCEEDED" if recovered else "CANCELLED"
        workflow.completed_at = now
    from relaypay.agent_runtime.events import append_business_event
    from relaypay.identity.models import Environment as EnvironmentModel
    from relaypay.identity.models import Organisation as OrganisationModel

    scope_row = session.execute(
        select(OrganisationModel.public_id, EnvironmentModel.public_id)
        .join(EnvironmentModel, EnvironmentModel.organisation_id == OrganisationModel.id)
        .where(
            OrganisationModel.id == case.organisation_id,
            EnvironmentModel.id == case.environment_id,
        )
    ).one_or_none()
    if scope_row is not None:
        append_business_event(
            session,
            organisation_id=case.organisation_id,
            organisation_public_id=scope_row[0],
            environment_id=case.environment_id,
            environment_public_id=scope_row[1],
            event_type="recovery-case.closed.v1",
            resource_type="recovery_case",
            resource_id=case.public_id,
            payload={
                "recovered": recovered,
                "reason": reason,
                "paymentRetryCount": case.payment_retry_count,
                "messageCount": case.message_count,
            },
            now=now,
        )


def record_opt_out(
    session: Session,
    *,
    case: RecoveryCase,
    source_event_id: str,
    channel: str,
    received_at: datetime,
) -> RecoveryOptOut:
    existing = session.scalar(
        select(RecoveryOptOut).where(RecoveryOptOut.source_event_id == source_event_id)
    )
    if existing is not None:
        # source_event_id is unique across all tenants. Only the same opt-out for the same case
        # is a replay; anything else must not skip terminating this case or reveal the other
        # record.
        if existing.recovery_case_id == case.id and existing.channel == channel:
            return existing
        raise RelayPayError(
            code="EVENT_REPLAY_CONFLICT",
            message="Opt-out event id is already recorded for a different case or channel",
            http_status=409,
        )
    if channel not in {"ALL", "EMAIL", "WHATSAPP", "IN_APP"}:
        raise ValueError("unsupported opt-out channel")
    item = RecoveryOptOut(
        id=new_uuid(),
        public_id=new_public_id("opt"),
        organisation_id=case.organisation_id,
        environment_id=case.environment_id,
        recovery_case_id=case.id,
        source_event_id=source_event_id,
        channel=channel,
        received_at=received_at,
    )
    session.add(item)
    terminate_case(session, case=case, reason="CUSTOMER_OPT_OUT", now=received_at)
    return item


def list_recovery_cases(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    limit: int = 50,
) -> list[tuple[RecoveryCase, SubscriptionInvoice, Subscription, Customer]]:
    organisation_id, environment_id = resolve_admin_scope(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        permission="financial:read",
    )
    return list(
        session.execute(
            select(RecoveryCase, SubscriptionInvoice, Subscription, Customer)
            .join(SubscriptionInvoice, SubscriptionInvoice.id == RecoveryCase.invoice_id)
            .join(Subscription, Subscription.id == RecoveryCase.subscription_id)
            .join(Customer, Customer.id == Subscription.customer_id)
            .where(
                RecoveryCase.organisation_id == organisation_id,
                RecoveryCase.environment_id == environment_id,
            )
            .order_by(RecoveryCase.created_at.desc(), RecoveryCase.id.desc())
            .limit(limit)
        )
        .tuples()
        .all()
    )


def read_recovery_case(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    case_public_id: str,
) -> tuple[RecoveryCase, Subscription, SubscriptionInvoice, list[ScheduledRecoveryAction]]:
    organisation_id, environment_id = resolve_admin_scope(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        permission="financial:read",
    )
    case = session.scalar(
        select(RecoveryCase).where(
            RecoveryCase.organisation_id == organisation_id,
            RecoveryCase.environment_id == environment_id,
            RecoveryCase.public_id == case_public_id,
        )
    )
    if case is None:
        raise not_found("Recovery case")
    subscription = session.get(Subscription, case.subscription_id)
    invoice = session.get(SubscriptionInvoice, case.invoice_id)
    if subscription is None or invoice is None:
        raise not_found("Recovery evidence")
    actions = list(
        session.scalars(
            select(ScheduledRecoveryAction)
            .where(ScheduledRecoveryAction.recovery_case_id == case.id)
            .order_by(ScheduledRecoveryAction.sequence)
        ).all()
    )
    return case, subscription, invoice, actions
