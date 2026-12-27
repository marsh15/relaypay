"""Dispute cases, drafts, packages and submission."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import AwareDatetime, Field
from relaypay.agent_runtime.workflows import resolve_admin_scope
from relaypay.contracts import StrictRequest
from relaypay.disputes.evidence import draft_from_allowlisted_evidence
from relaypay.disputes.intake import record_dispute
from relaypay.disputes.response import payment_record, render_response
from relaypay.disputes.service import (
    StructuredDisputeDraft,
    create_draft,
    freeze_draft,
    latest_draft_for_admin,
    list_cases,
    package_trail,
    read_case,
    read_package_for_admin,
    submit_approved_package,
)
from relaypay.errors import RelayPayError
from relaypay.identity.security import Principal
from relaypay.identity.service import append_audit
from relaypay.payments.models import Customer, PaymentIntent
from relaypay.payments.service import MAX_PAYMENT_AMOUNT

from apps.api.routes.admin.common import AdminDeps


class DisputeCreate(StrictRequest):
    payment_intent_id: str = Field(alias="paymentIntentId", pattern=r"^pay_[0-9a-f]{32}$")
    network_dispute_id: str = Field(alias="networkDisputeId", min_length=1, max_length=128)
    reason_code: Literal[
        "FRAUD",
        "PRODUCT_NOT_RECEIVED",
        "NOT_AS_DESCRIBED",
        "DUPLICATE",
        "CREDIT_NOT_PROCESSED",
        "OTHER",
    ] = Field(alias="reasonCode")
    amount: int = Field(gt=0, le=MAX_PAYMENT_AMOUNT)
    # Strict mode refuses JSON strings here, which would refuse every request.
    due_at: AwareDatetime = Field(alias="dueAt", strict=False)
    # The client generator names a model after this title, and a recurring failure already has one.
    evidence: dict[str, Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=dict, max_length=8, title="Dispute Evidence"
    )


def add_routes(router: APIRouter, deps: AdminDeps) -> None:
    PrincipalDep = Annotated[Principal, Depends(deps.principal)]
    WriterDep = Annotated[Principal, Depends(deps.writer)]
    session_factory = deps.session_factory
    settings = deps.settings
    resolved_dispute_network = deps.dispute_network

    @router.get("/admin/v1/environments/{environment_id}/disputes")
    def get_disputes(
        environment_id: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            return [
                {
                    "id": case.public_id,
                    "networkDisputeId": case.network_dispute_id,
                    "reasonCode": case.reason_code,
                    "amount": case.amount,
                    "currency": case.currency,
                    "status": case.status,
                    "dueAt": case.due_at.isoformat(),
                    "createdAt": case.created_at.isoformat(),
                }
                for case in list_cases(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                    limit=limit,
                )
            ]

    @router.post(
        "/admin/v1/environments/{environment_id}/disputes",
        status_code=201,
        responses={200: {"description": "This network dispute was already recorded"}},
    )
    def post_dispute(
        environment_id: str, payload: DisputeCreate, principal: WriterDep, response: Response
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="workflows:write",
            )
            case, created = record_dispute(
                session,
                organisation_id=organisation_id,
                environment_id=resolved_environment_id,
                payment_public_id=payload.payment_intent_id,
                network_dispute_id=payload.network_dispute_id,
                reason_code=payload.reason_code,
                amount=payload.amount,
                due_at=payload.due_at,
                evidence=payload.evidence,
            )
            if created:
                append_audit(
                    session,
                    principal=principal,
                    environment_id=resolved_environment_id,
                    action="DISPUTE_RECORDED",
                    target_type="DISPUTE",
                    target_id=case.public_id,
                    details={"paymentId": payload.payment_intent_id, "amount": case.amount},
                )
            else:
                response.status_code = 200
            return {"id": case.public_id, "status": case.status}

    @router.get("/admin/v1/environments/{environment_id}/disputes/{case_id}")
    def get_dispute(
        environment_id: str, case_id: str, principal: PrincipalDep
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            case, drafts, packages = read_case(
                session,
                principal=principal,
                environment_public_id=environment_id,
                case_public_id=case_id,
            )
            payment = session.get_one(PaymentIntent, case.payment_intent_id)
            customer = session.get_one(Customer, payment.customer_id)
            draft_ids = {draft.id: draft.public_id for draft in drafts}
            return {
                "id": case.public_id,
                "networkDisputeId": case.network_dispute_id,
                "reasonCode": case.reason_code,
                "amount": case.amount,
                "currency": case.currency,
                "status": case.status,
                "dueAt": case.due_at.isoformat(),
                "payment": {
                    "id": payment.public_id,
                    "merchantReference": payment.merchant_reference,
                    "amount": payment.amount,
                    "customer": customer.display_name or customer.merchant_customer_reference,
                },
                "evidence": case.source_snapshot,
                "sourceSha256": case.source_sha256.hex(),
                "drafts": [
                    {
                        "id": draft.public_id,
                        "version": draft.version,
                        "authorType": draft.author_type,
                        "classification": draft.classification,
                        "confidence": draft.confidence,
                        "responseText": draft.response_text,
                        "selectedEvidence": draft.selected_evidence,
                        "missingEvidence": draft.missing_evidence,
                        "sha256": draft.content_sha256.hex(),
                    }
                    for draft in drafts
                ],
                "packages": [
                    {
                        "id": package.public_id,
                        "version": package.version,
                        "draftId": draft_ids.get(package.draft_version_id),
                        "status": package.status,
                        "sha256": package.package_sha256.hex(),
                        "byteLength": package.byte_length,
                        "frozenAt": package.created_at.isoformat(),
                        **package_trail(session, package, viewer_id=principal.user_id),
                    }
                    for package in packages
                ],
            }

    @router.post(
        "/admin/v1/environments/{environment_id}/disputes/{case_id}/agent-drafts",
        status_code=201,
    )
    def post_agent_dispute_draft(
        environment_id: str,
        case_id: str,
        principal: WriterDep,
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            case, _, _ = read_case(
                session,
                principal=principal,
                environment_public_id=environment_id,
                case_public_id=case_id,
                permission="workflows:write",
            )
            item = create_draft(
                session,
                case=case,
                draft=draft_from_allowlisted_evidence(case),
                author_type="AGENT",
                author_user_id=None,
            )
            append_audit(
                session,
                principal=principal,
                environment_id=case.environment_id,
                action="DISPUTE_DRAFT_CREATED",
                target_type="DISPUTE_DRAFT",
                target_id=item.public_id,
            )
            return {"id": item.public_id, "version": item.version}

    @router.post(
        "/admin/v1/environments/{environment_id}/disputes/{case_id}/drafts",
        status_code=201,
    )
    def post_analyst_dispute_draft(
        environment_id: str,
        case_id: str,
        payload: StructuredDisputeDraft,
        principal: WriterDep,
    ) -> dict[str, object]:
        if principal.user_id is None:
            raise RelayPayError(
                code="SESSION_USER_REQUIRED",
                message="A console session user is required for this action",
                http_status=403,
            )
        with session_factory() as session, session.begin():
            case, _ = latest_draft_for_admin(
                session,
                principal=principal,
                environment_public_id=environment_id,
                case_public_id=case_id,
            )
            item = create_draft(
                session,
                case=case,
                draft=payload,
                author_type="ANALYST",
                author_user_id=principal.user_id,
            )
            append_audit(
                session,
                principal=principal,
                environment_id=case.environment_id,
                action="DISPUTE_DRAFT_EDITED",
                target_type="DISPUTE_DRAFT",
                target_id=item.public_id,
            )
            return {"id": item.public_id, "version": item.version}

    @router.post(
        "/admin/v1/environments/{environment_id}/disputes/{case_id}/packages",
        status_code=201,
    )
    def post_dispute_package(
        environment_id: str,
        case_id: str,
        principal: WriterDep,
    ) -> dict[str, object]:
        if principal.user_id is None:
            raise RelayPayError(
                code="SESSION_USER_REQUIRED",
                message="A console session user is required for this action",
                http_status=403,
            )
        with session_factory() as session, session.begin():
            case, draft = latest_draft_for_admin(
                session,
                principal=principal,
                environment_public_id=environment_id,
                case_public_id=case_id,
            )
            reply, payment_evidence = render_response(case, draft, payment_record(session, case))
            package, approval = freeze_draft(
                session,
                case=case,
                draft=draft,
                response_html=reply,
                attachments=(payment_evidence,),
                signing_secret=settings.DISPUTE_PACKAGE_SIGNING_SECRET.get_secret_value().encode(),
                maker_user_id=principal.user_id,
            )
            if package in session.new:  # a repeated freeze returns the stored package
                append_audit(
                    session,
                    principal=principal,
                    environment_id=case.environment_id,
                    action="DISPUTE_PACKAGE_FROZEN",
                    target_type="DISPUTE_PACKAGE",
                    target_id=package.public_id,
                    details={"sha256": package.package_sha256.hex()},
                )
            return {
                "id": package.public_id,
                "sha256": package.package_sha256.hex(),
                "approvalRequestId": approval.public_id,
                "makerIsCurrentUser": approval.maker_user_id == principal.user_id,
            }

    @router.get("/admin/v1/environments/{environment_id}/dispute-packages/{package_id}/download")
    def get_dispute_package(
        environment_id: str, package_id: str, principal: PrincipalDep
    ) -> Response:
        with session_factory() as session, session.begin():
            package = read_package_for_admin(
                session,
                principal=principal,
                environment_public_id=environment_id,
                package_public_id=package_id,
            )
            content = bytes(package.package_bytes)
            digest = package.package_sha256.hex()
        return Response(
            content=content,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{package_id}.zip"',
                "X-Content-SHA256": digest,
            },
        )

    @router.post(
        "/admin/v1/environments/{environment_id}/dispute-packages/{package_id}/submit",
        status_code=202,
    )
    def post_dispute_submission(
        environment_id: str,
        package_id: str,
        principal: WriterDep,
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            package = read_package_for_admin(
                session,
                principal=principal,
                environment_public_id=environment_id,
                package_public_id=package_id,
                permission="workflows:write",
            )
            resolved_package_id = package.public_id
        attempt = submit_approved_package(
            session_factory,
            package_public_id=resolved_package_id,
            network=resolved_dispute_network,
            principal=principal,
        )
        return {"id": attempt.public_id, "status": attempt.status}
