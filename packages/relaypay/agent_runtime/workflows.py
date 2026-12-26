import hashlib
import uuid
from typing import Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from relaypay.agent_runtime.models import (
    ApprovalDecision,
    ApprovalRequest,
    DeadLetter,
    WorkflowArtifact,
    WorkflowDefinition,
    WorkflowRun,
    WorkflowStep,
)
from relaypay.errors import RelayPayError, not_found
from relaypay.idempotency import canonical_json_bytes
from relaypay.identity.models import Environment
from relaypay.identity.security import Principal
from relaypay.ids import new_public_id, new_uuid

MAX_ARTIFACT_BYTES = 5 * 1024 * 1024
MAX_PACKAGE_BYTES = 20 * 1024 * 1024


def resolve_admin_scope(
    session: Session, *, principal: Principal, environment_public_id: str, permission: str
) -> tuple[uuid.UUID, uuid.UUID]:
    if permission not in principal.scopes and "admin" not in principal.scopes:
        raise RelayPayError(code="FORBIDDEN", message="Permission denied", http_status=403)
    environment_id = session.scalar(
        select(Environment.id).where(
            Environment.organisation_id == principal.organisation_id,
            Environment.public_id == environment_public_id,
            Environment.status == "ACTIVE",
        )
    )
    if environment_id is None:
        raise not_found("Environment")
    return principal.organisation_id, environment_id


def list_runs(
    session: Session, *, principal: Principal, environment_public_id: str, limit: int = 50
) -> list[WorkflowRun]:
    organisation_id, environment_id = resolve_admin_scope(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        permission="technical:read",
    )
    return list(
        session.scalars(
            select(WorkflowRun)
            .where(
                WorkflowRun.organisation_id == organisation_id,
                WorkflowRun.environment_id == environment_id,
            )
            .order_by(WorkflowRun.created_at.desc(), WorkflowRun.id.desc())
            .limit(limit)
        ).all()
    )


def read_run(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    run_public_id: str,
) -> tuple[
    WorkflowRun,
    list[WorkflowStep],
    list[WorkflowArtifact],
    list[ApprovalRequest],
    list[DeadLetter],
]:
    organisation_id, environment_id = resolve_admin_scope(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        permission="technical:read",
    )
    run = session.scalar(
        select(WorkflowRun).where(
            WorkflowRun.organisation_id == organisation_id,
            WorkflowRun.environment_id == environment_id,
            WorkflowRun.public_id == run_public_id,
        )
    )
    if run is None:
        raise not_found("Workflow run")
    # One transaction creates every step of a run, so their times are equal. The definition has the
    # order in which they run.
    definition = session.get_one(WorkflowDefinition, run.workflow_definition_id)
    defined = definition.definition.get("steps")
    keys = [step["key"] for step in defined] if isinstance(defined, list) else []
    steps = sorted(
        session.scalars(select(WorkflowStep).where(WorkflowStep.workflow_run_id == run.id)),
        key=lambda step: keys.index(step.step_key) if step.step_key in keys else len(keys),
    )
    artifacts = list(
        session.scalars(
            select(WorkflowArtifact)
            .where(WorkflowArtifact.workflow_run_id == run.id)
            .order_by(WorkflowArtifact.created_at, WorkflowArtifact.id)
        ).all()
    )
    dead_letters = list(
        session.scalars(
            select(DeadLetter)
            .where(DeadLetter.workflow_run_id == run.id)
            .order_by(DeadLetter.created_at, DeadLetter.id)
        ).all()
    )
    approvals = list(
        session.scalars(
            select(ApprovalRequest)
            .where(ApprovalRequest.workflow_run_id == run.id)
            .order_by(ApprovalRequest.created_at, ApprovalRequest.id)
        ).all()
    )
    return run, steps, artifacts, approvals, dead_letters


def store_artifact(
    session: Session,
    *,
    run: WorkflowRun,
    artifact_type: str,
    media_type: str,
    content: bytes,
    creator_user_id: uuid.UUID | None,
) -> WorkflowArtifact:
    if len(content) > MAX_ARTIFACT_BYTES:
        raise ValueError("artifact exceeds 5 MiB")
    current_bytes = sum(
        session.scalars(
            select(WorkflowArtifact.byte_length).where(WorkflowArtifact.workflow_run_id == run.id)
        ).all()
    )
    if current_bytes + len(content) > MAX_PACKAGE_BYTES:
        raise ValueError("assembled package exceeds 20 MiB")
    latest = session.scalar(
        select(WorkflowArtifact.version)
        .where(
            WorkflowArtifact.workflow_run_id == run.id,
            WorkflowArtifact.artifact_type == artifact_type,
        )
        .order_by(WorkflowArtifact.version.desc())
        .limit(1)
    )
    artifact = WorkflowArtifact(
        id=new_uuid(),
        public_id=new_public_id("art"),
        organisation_id=run.organisation_id,
        environment_id=run.environment_id,
        workflow_run_id=run.id,
        artifact_type=artifact_type,
        version=(latest or 0) + 1,
        media_type=media_type,
        content_bytes=content,
        content_sha256=hashlib.sha256(content).digest(),
        byte_length=len(content),
        created_by_user_id=creator_user_id,
    )
    session.add(artifact)
    return artifact


def decide_approval(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    request_public_id: str,
    decision: Literal["APPROVED", "REJECTED"],
    note: str | None,
) -> ApprovalDecision:
    organisation_id, environment_id = resolve_admin_scope(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        permission="approvals:write",
    )
    request = session.scalar(
        select(ApprovalRequest)
        .where(
            ApprovalRequest.public_id == request_public_id,
            ApprovalRequest.organisation_id == organisation_id,
            ApprovalRequest.environment_id == environment_id,
            ApprovalRequest.status == "PENDING",
        )
        # The lock waits out a concurrent draft edit; PostgreSQL then re-checks
        # PENDING, so an approval invalidated meanwhile is not found.
        .with_for_update()
    )
    if request is None:
        raise not_found("Approval request")
    if principal.user_id is None or principal.user_id == request.maker_user_id:
        raise RelayPayError(
            code="MAKER_CHECKER_REQUIRED",
            message="A maker cannot approve their own artifact",
            http_status=403,
        )
    if decision not in {"APPROVED", "REJECTED"}:
        raise ValueError("invalid approval decision")
    item = ApprovalDecision(
        id=new_uuid(),
        public_id=new_public_id("apd"),
        organisation_id=organisation_id,
        environment_id=environment_id,
        approval_request_id=request.id,
        maker_user_id=request.maker_user_id,
        decision_maker_user_id=principal.user_id,
        decision=decision,
        note=note,
    )
    request.status = decision
    session.add(item)
    from relaypay.agent_runtime.events import append_business_event
    from relaypay.identity.models import Organisation as OrganisationModel

    scope_row = session.execute(
        select(OrganisationModel.public_id, Environment.public_id)
        .join(Environment, Environment.organisation_id == OrganisationModel.id)
        .where(
            OrganisationModel.id == organisation_id,
            Environment.id == environment_id,
        )
    ).one_or_none()
    if scope_row is not None:
        append_business_event(
            session,
            organisation_id=organisation_id,
            organisation_public_id=scope_row[0],
            environment_id=environment_id,
            environment_public_id=scope_row[1],
            event_type="approval.decided.v1",
            resource_type="approval_request",
            resource_id=request.public_id,
            payload={"decision": decision, "note": note},
        )
    return item


def ensure_active_definition(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    name: str,
    steps: list[dict[str, object]],
) -> WorkflowDefinition:
    """The newest active definition of a built-in workflow, created on an environment's first use.

    An environment whose definitions were all retired gets none back: retiring one is a decision,
    not a missing row.
    """
    newest_active = (
        select(WorkflowDefinition)
        .where(
            WorkflowDefinition.organisation_id == organisation_id,
            WorkflowDefinition.environment_id == environment_id,
            WorkflowDefinition.name == name,
            WorkflowDefinition.status == "ACTIVE",
        )
        .order_by(WorkflowDefinition.version.desc())
        .limit(1)
    )
    definition = session.scalar(newest_active)
    if definition is None:
        value: dict[str, object] = {"steps": steps}
        session.execute(
            insert(WorkflowDefinition)
            .values(
                id=new_uuid(),
                public_id=new_public_id("wdf"),
                organisation_id=organisation_id,
                environment_id=environment_id,
                name=name,
                version=1,
                definition_sha256=hashlib.sha256(canonical_json_bytes(value)).digest(),
                definition=value,
                status="ACTIVE",
            )
            # A concurrent first use may insert it; both then read the same row.
            .on_conflict_do_nothing(
                index_elements=["organisation_id", "environment_id", "name", "version"]
            )
        )
        definition = session.scalar(newest_active)
    if definition is None:
        raise not_found("Active workflow definition")
    return definition
