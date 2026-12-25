"""Workflow runs and maker-checker decisions."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import Field
from relaypay.agent_runtime.models import ApprovalRequest, WorkflowRun
from relaypay.agent_runtime.workflows import (
    decide_approval,
    list_runs,
    read_run,
)
from relaypay.contracts import StrictRequest
from relaypay.disputes.models import DisputeCase, DisputePackageVersion
from relaypay.disputes.service import (
    lock_case_for_approval,
    mark_package_approved,
    mark_package_rejected,
)
from relaypay.identity.security import Principal
from relaypay.identity.service import append_audit
from relaypay.settlement_intelligence.models import SettlementQuestion
from relaypay.subscriptions.models import RecoveryCase
from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.routes.admin.common import AdminDeps


class ApprovalDecisionCreate(StrictRequest):
    decision: Literal["APPROVED", "REJECTED"]
    note: str | None = Field(default=None, max_length=1000)


def run_source(session: Session, run: WorkflowRun) -> dict[str, str] | None:
    """The question, recovery case or dispute that this run works for."""
    for kind, model in (
        ("SETTLEMENT_QUESTION", SettlementQuestion),
        ("RECOVERY_CASE", RecoveryCase),
        ("DISPUTE", DisputeCase),
    ):
        source: str | None = session.scalar(
            select(model.public_id).where(model.workflow_run_id == run.id)
        )
        if source is not None:
            return {"type": kind, "id": source}
    return None


def add_routes(router: APIRouter, deps: AdminDeps) -> None:
    PrincipalDep = Annotated[Principal, Depends(deps.principal)]
    WriterDep = Annotated[Principal, Depends(deps.writer)]
    session_factory = deps.session_factory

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
            finished = run.completed_at is not None
            return {
                "id": run.public_id,
                "status": run.status,
                "route": run.route,
                "source": run_source(session, run),
                "createdAt": run.created_at.isoformat(),
                "completedAt": run.completed_at.isoformat() if run.completed_at else None,
                "steps": [
                    {
                        "id": item.public_id,
                        "key": item.step_key,
                        "kind": item.step_kind,
                        # A step the finished run did not need never runs: an unsupported question
                        # is classified and has nothing to narrate.
                        "status": "SKIPPED"
                        if finished and item.status == "QUEUED"
                        else item.status,
                        "attemptCount": item.attempt_count,
                        "completedAt": item.completed_at.isoformat() if item.completed_at else None,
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
        principal: WriterDep,
    ) -> dict[str, str]:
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
            approval = session.get_one(ApprovalRequest, item.approval_request_id)
            package = session.scalar(
                select(DisputePackageVersion).where(
                    DisputePackageVersion.workflow_artifact_id == approval.artifact_id
                )
            )
            if package is not None and item.decision == "APPROVED":
                mark_package_approved(
                    session, package_public_id=package.public_id, approval=approval
                )
            elif package is not None:
                mark_package_rejected(session, package)
            append_audit(
                session,
                principal=principal,
                environment_id=item.environment_id,
                action=f"DISPUTE_PACKAGE_{item.decision}",
                target_type="DISPUTE_PACKAGE",
                target_id=package.public_id if package is not None else approval.public_id,
            )
            return {"id": item.public_id, "decision": item.decision}
