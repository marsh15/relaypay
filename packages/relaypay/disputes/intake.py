"""Record a dispute that the card network opened against a captured payment."""

import hashlib
import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from relaypay.agent_runtime.models import WorkflowRun
from relaypay.agent_runtime.workflows import ensure_active_definition
from relaypay.disputes.evidence import REQUIRED_EVIDENCE
from relaypay.disputes.models import DisputeCase
from relaypay.disputes.service import open_case
from relaypay.errors import RelayPayError, not_found
from relaypay.ids import new_public_id, new_uuid
from relaypay.payments.models import Capture, PaymentIntent
from relaypay.subscriptions.intake import assert_pii_free_evidence

DISPUTE_DEFINITION_STEPS: list[dict[str, object]] = [{"key": "respond", "kind": "SYSTEM"}]


def record_dispute(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    payment_public_id: str,
    network_dispute_id: str,
    reason_code: str,
    amount: int,
    due_at: datetime,
    evidence: dict[str, str],
) -> tuple[DisputeCase, bool]:
    """Open the case, or return the one this network dispute already has and ``False``.

    ``evidence`` holds what the merchant knows, by the fields that the reason asks for. It becomes
    the immutable snapshot that every draft cites, so recording other evidence later is refused.
    """
    payment = session.scalar(
        select(PaymentIntent)
        .where(
            PaymentIntent.organisation_id == organisation_id,
            PaymentIntent.environment_id == environment_id,
            PaymentIntent.public_id == payment_public_id,
        )
        .with_for_update()
    )
    if payment is None:
        raise not_found("Payment intent")
    asked = {*REQUIRED_EVIDENCE[reason_code]} - {"paymentId"}
    if unknown := set(evidence) - asked:
        raise RelayPayError(
            code="DISPUTE_EVIDENCE_NOT_ASKED",
            message=f"{reason_code} does not ask for {', '.join(sorted(unknown))}",
            http_status=422,
            details={"accepted": sorted(asked)},
        )
    assert_pii_free_evidence(evidence)
    snapshot: dict[str, object] = {"paymentId": payment_public_id, **evidence}
    known = session.scalar(
        select(DisputeCase).where(
            DisputeCase.organisation_id == organisation_id,
            DisputeCase.environment_id == environment_id,
            DisputeCase.network_dispute_id == network_dispute_id,
        )
    )
    if known is not None:
        recorded = (known.payment_intent_id, known.reason_code, known.amount, known.due_at)
        if (recorded, known.source_snapshot) == (
            (payment.id, reason_code, amount, due_at),
            snapshot,
        ):
            return known, False
        raise _reference_reused()
    captured = int(
        session.scalar(
            select(func.coalesce(func.sum(Capture.amount), 0)).where(
                Capture.payment_intent_id == payment.id, Capture.status == "SUCCEEDED"
            )
        )
        or 0
    )
    if amount > captured:
        raise RelayPayError(
            code="DISPUTE_AMOUNT_EXCEEDS_CAPTURED",
            message="A dispute cannot be larger than what was captured",
            http_status=422,
            details={"capturedAmount": captured, "currency": "INR"},
        )
    definition = ensure_active_definition(
        session,
        organisation_id=organisation_id,
        environment_id=environment_id,
        name="dispute-response",
        steps=DISPUTE_DEFINITION_STEPS,
    )
    run = WorkflowRun(
        id=new_uuid(),
        public_id=new_public_id("wfr"),
        organisation_id=organisation_id,
        environment_id=environment_id,
        workflow_definition_id=definition.id,
        route="EVENT:dispute.created.v1",
        idempotency_digest=hashlib.sha256(
            f"{environment_id}:{network_dispute_id}".encode()
        ).digest(),
        status="RUNNING",
        token_budget=10_000,
        cost_budget_usd_micros=100_000,
        tokens_used=0,
        cost_used_usd_micros=0,
    )
    try:
        with session.begin_nested():
            session.add(run)
            session.flush([run])
            case = open_case(
                session,
                organisation_id=organisation_id,
                environment_id=environment_id,
                payment_public_id=payment_public_id,
                workflow_run_id=run.id,
                network_dispute_id=network_dispute_id,
                reason_code=reason_code,
                amount=amount,
                due_at=due_at,
                source_snapshot=snapshot,
            )
            session.flush([case])
    except IntegrityError as error:  # the same reference, just recorded for another payment
        raise _reference_reused() from error
    return case, True


def _reference_reused() -> RelayPayError:
    return RelayPayError(
        code="DISPUTE_REFERENCE_REUSED",
        message="This network dispute was already recorded with other details",
        http_status=409,
    )
