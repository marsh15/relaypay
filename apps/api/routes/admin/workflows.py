"""Workflow runs and maker-checker decisions."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query
from pydantic import Field
from relaypay.agent_runtime.models import ApprovalRequest
from relaypay.agent_runtime.workflows import (
    decide_approval,
    list_runs,
    read_run,
)
from relaypay.contracts import StrictRequest
from relaypay.disputes.models import DisputePackageVersion
from relaypay.disputes.service import (
    lock_case_for_approval,
    mark_package_approved,
)
from relaypay.identity.security import Principal
from sqlalchemy import select

from apps.api.routes.admin.common import AdminDeps


class ApprovalDecisionCreate(StrictRequest):
    decision: Literal["APPROVED", "REJECTED"]
    note: str | None = Field(default=None, max_length=1000)


def add_routes(router: APIRouter, deps: AdminDeps) -> None:
    PrincipalDep = Annotated[Principal, Depends(deps.principal)]
    session_factory = deps.session_factory
    require_csrf = deps.require_csrf

    @router.get("/admin/v1/environments/{environment_id}/workflow-runs")
    def get_workflow_runs(
        environment_id: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            items = list_runs(
                session,
                principal=principal,
                environment_public_id=environment_id,
                limit=limit,
            )
            return [
                {
                    "id": item.public_id,
                    "status": item.status,
                    "route": item.route,
                    "tokensUsed": item.tokens_used,
                    "tokenBudget": item.token_budget,
                    "costUsedUsdMicros": item.cost_used_usd_micros,
                    "costBudgetUsdMicros": item.cost_budget_usd_micros,
                    "createdAt": item.created_at.isoformat(),
                }
                for item in items
            ]

    @router.get("/admin/v1/environments/{environment_id}/workflow-runs/{run_id}")
    def get_workflow_run(
        environment_id: str, run_id: str, principal: PrincipalDep
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            run, steps, artifacts, approvals, dead_letters = read_run(
                session,
                principal=principal,
                environment_public_id=environment_id,
                run_public_id=run_id,
            )
            return {
                "id": run.public_id,
                "status": run.status,
                "route": run.route,
                "steps": [
                    {
                        "id": item.public_id,
                        "key": item.step_key,
                        "kind": item.step_kind,
                        "status": item.status,
                        "attemptCount": item.attempt_count,
                        "safeErrorCode": item.safe_error_code,
                    }
                    for item in steps
                ],
                "artifacts": [
                    {
                        "id": item.public_id,
                        "type": item.artifact_type,
                        "version": item.version,
                        "mediaType": item.media_type,
                        "sha256": item.content_sha256.hex(),
                        "byteLength": item.byte_length,
                    }
                    for item in artifacts
                ],
                "approvals": [
                    {
                        "id": item.public_id,
                        "artifactSha256": item.artifact_sha256.hex(),
                        "status": item.status,
                    }
                    for item in approvals
                ],
                "deadLetters": [
                    {
                        "id": item.public_id,
                        "reasonCode": item.reason_code,
                        "replayCount": item.replay_count,
                        "evidence": item.evidence,
                    }
                    for item in dead_letters
                ],
            }

    @router.post(
        "/admin/v1/environments/{environment_id}/approval-requests/{request_id}/decisions",
        status_code=201,
    )
    def post_approval_decision(
        environment_id: str,
        request_id: str,
        payload: ApprovalDecisionCreate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, str]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            lock_case_for_approval(
                session,
                principal=principal,
                environment_public_id=environment_id,
                request_public_id=request_id,
            )
            item = decide_approval(
                session,
                principal=principal,
                environment_public_id=environment_id,
                request_public_id=request_id,
                decision=payload.decision,
                note=payload.note,
            )
            if payload.decision == "APPROVED":
                approval = session.get(ApprovalRequest, item.approval_request_id)
                if approval is not None:
                    package = session.scalar(
                        select(DisputePackageVersion).where(
                            DisputePackageVersion.workflow_artifact_id == approval.artifact_id,
                            DisputePackageVersion.status == "FROZEN",
                        )
                    )
                    if package is not None:
                        mark_package_approved(
                            session, package_public_id=package.public_id, approval=approval
                        )
            return {"id": item.public_id, "decision": item.decision}
