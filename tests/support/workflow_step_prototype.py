"""Isolated M10 lease and budget prototype used by the integration proof."""

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from relaypay.agent_runtime.models import (
    WorkflowDefinition,
    WorkflowRun,
    WorkflowStep,
)
from relaypay.errors import RelayPayError, not_found
from relaypay.idempotency import canonical_json_bytes
from relaypay.identity.security import Principal
from relaypay.ids import new_public_id, new_uuid
from sqlalchemy import select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session


@dataclass(frozen=True, slots=True)
class StepLease:
    step_id: uuid.UUID
    lease_token: uuid.UUID
    definition: dict[str, object]


def _require_scope(principal: Principal, permission: str) -> tuple[uuid.UUID, uuid.UUID]:
    if permission not in principal.scopes or principal.environment_id is None:
        raise RelayPayError(code="FORBIDDEN", message="Permission denied", http_status=403)
    return principal.organisation_id, principal.environment_id


def activate_definition(
    session: Session,
    *,
    principal: Principal,
    name: str,
    definition: dict[str, object],
) -> WorkflowDefinition:
    organisation_id, environment_id = _require_scope(principal, "workflows:write")
    previous = session.scalar(
        select(WorkflowDefinition)
        .where(
            WorkflowDefinition.organisation_id == organisation_id,
            WorkflowDefinition.environment_id == environment_id,
            WorkflowDefinition.name == name,
        )
        .order_by(WorkflowDefinition.version.desc())
        .limit(1)
    )
    version = 1 if previous is None else previous.version + 1
    if previous is not None:
        previous.status = "RETIRED"
    value = canonical_json_bytes(definition)
    item = WorkflowDefinition(
        id=new_uuid(),
        public_id=new_public_id("wdf"),
        organisation_id=organisation_id,
        environment_id=environment_id,
        name=name,
        version=version,
        definition_sha256=hashlib.sha256(value).digest(),
        definition=definition,
        status="ACTIVE",
    )
    session.add(item)
    return item


def start_run(
    session: Session,
    *,
    principal: Principal,
    definition_public_id: str,
    route: str,
    idempotency_key: str,
    token_budget: int,
    cost_budget_usd_micros: int,
    now: datetime | None = None,
) -> WorkflowRun:
    organisation_id, environment_id = _require_scope(principal, "workflows:write")
    digest = hashlib.sha256(f"{route}:{idempotency_key}".encode()).digest()
    existing = session.scalar(
        select(WorkflowRun).where(
            WorkflowRun.organisation_id == organisation_id,
            WorkflowRun.environment_id == environment_id,
            WorkflowRun.route == route,
            WorkflowRun.idempotency_digest == digest,
        )
    )
    if existing is not None:
        return existing
    definition = session.scalar(
        select(WorkflowDefinition).where(
            WorkflowDefinition.organisation_id == organisation_id,
            WorkflowDefinition.environment_id == environment_id,
            WorkflowDefinition.public_id == definition_public_id,
            WorkflowDefinition.status == "ACTIVE",
        )
    )
    if definition is None:
        raise not_found("Workflow definition")
    run = WorkflowRun(
        id=new_uuid(),
        public_id=new_public_id("wfr"),
        organisation_id=organisation_id,
        environment_id=environment_id,
        workflow_definition_id=definition.id,
        route=route,
        idempotency_digest=digest,
        status="QUEUED",
        token_budget=token_budget,
        cost_budget_usd_micros=cost_budget_usd_micros,
        tokens_used=0,
        cost_used_usd_micros=0,
    )
    try:
        with session.begin_nested():
            session.add(run)
            session.flush()
    except IntegrityError:
        # A concurrent run with the same (route, idempotency key) won the
        # unique race; the savepoint rollback keeps this transaction usable.
        winner = session.scalar(
            select(WorkflowRun).where(
                WorkflowRun.organisation_id == organisation_id,
                WorkflowRun.environment_id == environment_id,
                WorkflowRun.route == route,
                WorkflowRun.idempotency_digest == digest,
            )
        )
        if winner is not None:
            return winner
        raise
    timestamp = now or datetime.now(UTC)
    steps = definition.definition.get("steps", [])
    if not isinstance(steps, list):
        raise ValueError("workflow steps must be a list")
    for raw in steps:
        if not isinstance(raw, dict):
            raise ValueError("workflow step must be an object")
        kind = str(raw.get("kind", "SYSTEM"))
        session.add(
            WorkflowStep(
                id=new_uuid(),
                public_id=new_public_id("wfs"),
                organisation_id=organisation_id,
                environment_id=environment_id,
                workflow_run_id=run.id,
                step_key=str(raw["key"]),
                step_kind=kind,
                definition=raw,
                status="QUEUED",
                attempt_count=0,
                max_attempts=3 if kind == "MODEL" else 5,
                next_attempt_at=timestamp,
            )
        )
    return run


def claim_step(
    session: Session,
    *,
    now: datetime,
    lease_seconds: int = 60,
    organisation_id: uuid.UUID | None = None,
    environment_id: uuid.UUID | None = None,
) -> StepLease | None:
    step = session.scalar(
        select(WorkflowStep)
        .join(WorkflowRun, WorkflowRun.id == WorkflowStep.workflow_run_id)
        .where(
            WorkflowStep.status.in_(("QUEUED", "WAITING_UNTIL", "RUNNING")),
            WorkflowRun.organisation_id == organisation_id
            if organisation_id is not None
            else true(),
            WorkflowRun.environment_id == environment_id if environment_id is not None else true(),
            WorkflowStep.next_attempt_at <= now,
            (WorkflowStep.lease_expires_at.is_(None)) | (WorkflowStep.lease_expires_at <= now),
            WorkflowRun.cancellation_requested_at.is_(None),
        )
        .order_by(WorkflowStep.next_attempt_at, WorkflowStep.created_at, WorkflowStep.id)
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    if step is None:
        return None
    token = new_uuid()
    step.status = "RUNNING"
    step.attempt_count += 1
    step.lease_token = token
    step.lease_expires_at = now + timedelta(seconds=lease_seconds)
    return StepLease(step.id, token, step.definition)


def complete_step(
    session: Session,
    *,
    lease: StepLease,
    output: dict[str, object],
    tokens_used: int = 0,
    cost_usd_micros: int = 0,
    now: datetime | None = None,
) -> WorkflowStep:
    step = session.scalar(
        select(WorkflowStep).where(
            WorkflowStep.id == lease.step_id, WorkflowStep.lease_token == lease.lease_token
        )
    )
    if step is None:
        raise RelayPayError(
            code="LEASE_LOST", message="Step lease is no longer valid", http_status=409
        )
    run = session.get(WorkflowRun, step.workflow_run_id)
    if run is None:
        raise not_found("Workflow run")
    if run.tokens_used + tokens_used > run.token_budget or (
        run.cost_used_usd_micros + cost_usd_micros > run.cost_budget_usd_micros
    ):
        step.status = "REQUIRES_REVIEW"
        step.safe_error_code = "MODEL_BUDGET_EXHAUSTED"
        run.status = "REQUIRES_REVIEW"
    else:
        run.tokens_used += tokens_used
        run.cost_used_usd_micros += cost_usd_micros
        step.status = "SUCCEEDED"
        step.output = output
        step.completed_at = now or datetime.now(UTC)
    step.lease_token = None
    step.lease_expires_at = None
    return step
