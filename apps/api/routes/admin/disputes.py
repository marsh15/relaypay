"""Dispute cases, drafts, packages and submission."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response
from relaypay.agent_runtime.models import ApprovalRequest
from relaypay.disputes.evidence import draft_from_allowlisted_evidence
from relaypay.disputes.service import (
    StructuredDisputeDraft,
    create_draft,
    freeze_draft,
    latest_draft_for_admin,
    list_cases,
    read_case,
    read_package_for_admin,
    submit_approved_package,
)
from relaypay.errors import RelayPayError
from relaypay.identity.security import Principal
from relaypay.identity.service import (
    append_audit,
)
from sqlalchemy import select

from apps.api.routes.admin.common import AdminDeps


def add_routes(router: APIRouter, deps: AdminDeps) -> None:
    PrincipalDep = Annotated[Principal, Depends(deps.principal)]
    session_factory = deps.session_factory
    settings = deps.settings
    require_csrf = deps.require_csrf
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
            approvals = {
                item.artifact_id: item
                for item in session.scalars(
                    select(ApprovalRequest).where(
                        ApprovalRequest.workflow_run_id == case.workflow_run_id
                    )
                ).all()
            }
            return {
                "id": case.public_id,
                "networkDisputeId": case.network_dispute_id,
                "reasonCode": case.reason_code,
                "amount": case.amount,
                "currency": case.currency,
                "status": case.status,
                "dueAt": case.due_at.isoformat(),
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
                        "status": package.status,
                        "sha256": package.package_sha256.hex(),
                        "byteLength": package.byte_length,
                        "approvalRequestId": (
                            approvals[package.workflow_artifact_id].public_id
                            if package.workflow_artifact_id in approvals
                            else None
                        ),
                        "approvalStatus": (
                            approvals[package.workflow_artifact_id].status
                            if package.workflow_artifact_id in approvals
                            else None
                        ),
                        "makerIsCurrentUser": (
                            package.workflow_artifact_id in approvals
                            and approvals[package.workflow_artifact_id].maker_user_id
                            == principal.user_id
                        ),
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
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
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
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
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
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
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
            package, approval = freeze_draft(
                session,
                case=case,
                draft=draft,
                attachments=(),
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
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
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
        )
        return {"id": attempt.public_id, "status": attempt.status}
