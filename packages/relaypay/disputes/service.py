import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from relaypay.agent_runtime.models import ApprovalDecision, ApprovalRequest, WorkflowRun
from relaypay.agent_runtime.workflows import resolve_admin_scope, store_artifact
from relaypay.disputes.models import (
    DisputeCase,
    DisputeDraftVersion,
    DisputePackageVersion,
    DisputeSubmissionAttempt,
)
from relaypay.disputes.package import PackageFile, freeze_package
from relaypay.errors import RelayPayError, not_found
from relaypay.idempotency import canonical_json_bytes
from relaypay.identity.security import Principal
from relaypay.identity.service import append_audit, display_names
from relaypay.ids import new_public_id, new_uuid
from relaypay.payments.models import PaymentIntent
from relaypay.send_window import send_window_passed

REASON_CODES = {
    "FRAUD",
    "PRODUCT_NOT_RECEIVED",
    "NOT_AS_DESCRIBED",
    "DUPLICATE",
    "CREDIT_NOT_PROCESSED",
    "OTHER",
}

# How long the network may answer "never received" before an attempt counts as lost. It must
# exceed any submission still in flight, so it is far above the network client's timeout.
SUBMISSION_NOT_FOUND_GRACE = timedelta(minutes=15)


class Citation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    record_type: str = Field(alias="recordType", min_length=1, max_length=64)
    record_id: str = Field(alias="recordId", min_length=1, max_length=128)
    field_paths: list[str] = Field(alias="fieldPaths", min_length=1, max_length=32)
    snapshot_sha256: str = Field(alias="snapshotSha256", pattern=r"^[0-9a-f]{64}$")


class StructuredDisputeDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    classification: str = Field(min_length=1, max_length=64)
    confidence: Literal["LOW", "MEDIUM", "HIGH"]
    missing_evidence: list[str] = Field(alias="missingEvidence", max_length=32)
    response_text: str = Field(alias="responseText", min_length=1, max_length=20_000)
    citations: list[Citation] = Field(min_length=1, max_length=64)


@dataclass(frozen=True, slots=True)
class NetworkObservation:
    status: Literal["SUCCEEDED", "FAILED", "UNKNOWN"]
    code: str
    response_bytes: bytes


class DisputeNetwork(Protocol):
    def submit(self, *, stable_key: str, package_bytes: bytes) -> NetworkObservation: ...

    def lookup(self, *, stable_key: str) -> NetworkObservation: ...


def open_case(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    payment_public_id: str,
    workflow_run_id: uuid.UUID,
    network_dispute_id: str,
    reason_code: str,
    amount: int,
    due_at: datetime,
    source_snapshot: dict[str, object],
) -> DisputeCase:
    if reason_code not in REASON_CODES:
        raise ValueError("unsupported dispute reason code")
    existing = session.scalar(
        select(DisputeCase).where(
            DisputeCase.organisation_id == organisation_id,
            DisputeCase.environment_id == environment_id,
            DisputeCase.network_dispute_id == network_dispute_id,
        )
    )
    if existing is not None:
        return existing
    payment = session.scalar(
        select(PaymentIntent).where(
            PaymentIntent.organisation_id == organisation_id,
            PaymentIntent.environment_id == environment_id,
            PaymentIntent.public_id == payment_public_id,
        )
    )
    if payment is None:
        raise not_found("Payment intent")
    snapshot_bytes = canonical_json_bytes(source_snapshot)
    item = DisputeCase(
        id=new_uuid(),
        public_id=new_public_id("dpc"),
        organisation_id=organisation_id,
        environment_id=environment_id,
        payment_intent_id=payment.id,
        workflow_run_id=workflow_run_id,
        network_dispute_id=network_dispute_id,
        reason_code=reason_code,
        amount=amount,
        currency="INR",
        due_at=due_at,
        source_snapshot=source_snapshot,
        source_sha256=hashlib.sha256(snapshot_bytes).digest(),
        status="OPEN",
    )
    session.add(item)
    return item


def _case_for_admin(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    case_public_id: str,
    permission: str,
) -> DisputeCase:
    organisation_id, environment_id = resolve_admin_scope(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        permission=permission,
    )
    case = session.scalar(
        select(DisputeCase).where(
            DisputeCase.organisation_id == organisation_id,
            DisputeCase.environment_id == environment_id,
            DisputeCase.public_id == case_public_id,
        )
    )
    if case is None:
        raise not_found("Dispute case")
    return case


def list_cases(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    limit: int = 50,
) -> list[DisputeCase]:
    organisation_id, environment_id = resolve_admin_scope(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        permission="financial:read",
    )
    return list(
        session.scalars(
            select(DisputeCase)
            .where(
                DisputeCase.organisation_id == organisation_id,
                DisputeCase.environment_id == environment_id,
            )
            .order_by(DisputeCase.created_at.desc(), DisputeCase.id.desc())
            .limit(limit)
        ).all()
    )


def read_case(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    case_public_id: str,
    permission: str = "financial:read",
) -> tuple[DisputeCase, list[DisputeDraftVersion], list[DisputePackageVersion]]:
    case = _case_for_admin(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        case_public_id=case_public_id,
        permission=permission,
    )
    drafts = list(
        session.scalars(
            select(DisputeDraftVersion)
            .where(DisputeDraftVersion.dispute_case_id == case.id)
            .order_by(DisputeDraftVersion.version.desc())
        ).all()
    )
    packages = list(
        session.scalars(
            select(DisputePackageVersion)
            .where(DisputePackageVersion.dispute_case_id == case.id)
            .order_by(DisputePackageVersion.version.desc())
        ).all()
    )
    return case, drafts, packages


def package_trail(
    session: Session, package: DisputePackageVersion, *, viewer_id: uuid.UUID | None
) -> dict[str, object]:
    """Who prepared, decided and sent a package, and what the network answered."""
    approval = session.scalar(
        select(ApprovalRequest).where(ApprovalRequest.artifact_id == package.workflow_artifact_id)
    )
    decision = session.scalar(
        select(ApprovalDecision)
        .join(ApprovalRequest, ApprovalRequest.id == ApprovalDecision.approval_request_id)
        .where(ApprovalRequest.artifact_id == package.workflow_artifact_id)
    )
    submission = session.scalar(
        select(DisputeSubmissionAttempt)
        .where(DisputeSubmissionAttempt.package_version_id == package.id)
        .order_by(DisputeSubmissionAttempt.attempt_number.desc())
        .limit(1)
    )
    maker_id = approval.maker_user_id if approval else None
    decided_by = decision.decision_maker_user_id if decision else None
    names = display_names(session, (maker_id, decided_by))
    return {
        "approvalRequestId": approval.public_id if approval else None,
        "approvalStatus": approval.status if approval else None,
        "makerIsCurrentUser": maker_id is not None and maker_id == viewer_id,
        "preparedBy": names.get(maker_id) if maker_id else None,
        "decision": {
            "result": decision.decision,
            "by": names.get(decision.decision_maker_user_id),
            "note": decision.note,
            "at": decision.created_at.isoformat(),
        }
        if decision
        else None,
        "submission": {
            "status": submission.status,
            "responseCode": submission.response_code,
            "sentAt": submission.sent_at.isoformat(),
            "completedAt": submission.completed_at.isoformat() if submission.completed_at else None,
        }
        if submission
        else None,
    }


def latest_draft_for_admin(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    case_public_id: str,
) -> tuple[DisputeCase, DisputeDraftVersion]:
    case = _case_for_admin(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        case_public_id=case_public_id,
        permission="workflows:write",
    )
    # Locked before the read, so the caller cannot act on a draft that was just replaced.
    _lock_case(session, case)
    draft = session.scalar(
        select(DisputeDraftVersion)
        .where(DisputeDraftVersion.dispute_case_id == case.id)
        .order_by(DisputeDraftVersion.version.desc())
        .limit(1)
    )
    if draft is None:
        raise not_found("Dispute draft")
    return case, draft


def read_package_for_admin(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    package_public_id: str,
    permission: str = "financial:read",
) -> DisputePackageVersion:
    organisation_id, environment_id = resolve_admin_scope(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        permission=permission,
    )
    package = session.scalar(
        select(DisputePackageVersion).where(
            DisputePackageVersion.organisation_id == organisation_id,
            DisputePackageVersion.environment_id == environment_id,
            DisputePackageVersion.public_id == package_public_id,
        )
    )
    if package is None:
        raise not_found("Dispute package")
    return package


def _lock_case(session: Session, case: DisputeCase) -> None:
    """Take the case row lock, which every write to a dispute takes before any other lock.

    Drafts, packages, approval decisions and submissions of one case therefore run one at a
    time and cannot deadlock.
    """
    session.refresh(case, with_for_update=True)


def lock_case_for_approval(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    request_public_id: str,
) -> None:
    """Lock the dispute case behind an approval request, if there is one, before deciding it."""
    organisation_id, environment_id = resolve_admin_scope(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        permission="approvals:write",
    )
    session.scalar(
        select(DisputeCase)
        .join(DisputePackageVersion, DisputePackageVersion.dispute_case_id == DisputeCase.id)
        .join(
            ApprovalRequest,
            ApprovalRequest.artifact_id == DisputePackageVersion.workflow_artifact_id,
        )
        .where(
            DisputeCase.organisation_id == organisation_id,
            DisputeCase.environment_id == environment_id,
            ApprovalRequest.public_id == request_public_id,
        )
        .with_for_update(of=DisputeCase)
    )


def _require_unanswered_case(session: Session, case: DisputeCase) -> None:
    """Lock the case and refuse another draft, package, decision or answer once one has been sent.

    The network holds that package, or may hold it. The attempt says so and not the status of the
    case, because v2.0.0 could set that back to DRAFTED after the answer.
    """
    _lock_case(session, case)
    if session.scalar(
        select(DisputeSubmissionAttempt.id)
        .where(
            DisputeSubmissionAttempt.dispute_case_id == case.id,
            DisputeSubmissionAttempt.status != "FAILED",
        )
        .limit(1)
    ):
        raise RelayPayError(
            code="DISPUTE_ALREADY_SUBMITTED",
            message="The dispute case has already been submitted to the network",
            http_status=409,
        )


def _status_without(
    session: Session, refused: DisputeSubmissionAttempt
) -> Literal["SUBMITTED", "SUBMITTING", "REQUIRES_REVIEW"]:
    """What a case waits for after a failed attempt. Earlier versions could send two packages."""
    others = set(
        session.scalars(
            select(DisputeSubmissionAttempt.status).where(
                DisputeSubmissionAttempt.dispute_case_id == refused.dispute_case_id,
                DisputeSubmissionAttempt.id != refused.id,
                DisputeSubmissionAttempt.status != "FAILED",
            )
        )
    )
    if "SUCCEEDED" in others:
        return "SUBMITTED"
    return "SUBMITTING" if others else "REQUIRES_REVIEW"


def _withdraw_package(session: Session, case: DisputeCase) -> None:
    """Withdraw the package that could still be approved or sent, so a case never has two."""
    artifact_ids = select(DisputePackageVersion.workflow_artifact_id).where(
        DisputePackageVersion.dispute_case_id == case.id
    )
    session.execute(
        update(ApprovalRequest)
        .where(
            ApprovalRequest.artifact_id.in_(artifact_ids),
            ApprovalRequest.status.in_(("PENDING", "APPROVED")),
        )
        .values(status="INVALIDATED")
    )
    session.execute(
        update(DisputePackageVersion)
        .where(
            DisputePackageVersion.dispute_case_id == case.id,
            DisputePackageVersion.status.in_(("FROZEN", "APPROVED")),
        )
        .values(status="INVALIDATED")
    )


def create_draft(
    session: Session,
    *,
    case: DisputeCase,
    draft: StructuredDisputeDraft,
    author_type: Literal["AGENT", "ANALYST"],
    author_user_id: uuid.UUID | None,
) -> DisputeDraftVersion:
    expected_snapshot = case.source_sha256.hex()
    snapshot_fields = set(case.source_snapshot) | {"$"}
    if any(
        item.snapshot_sha256 != expected_snapshot
        or item.record_type != "dispute_case_snapshot"
        or item.record_id != case.public_id
        or not set(item.field_paths) <= snapshot_fields
        for item in draft.citations
    ):
        raise RelayPayError(
            code="INVALID_CITATION",
            message="Citation does not reference the immutable case snapshot",
            http_status=422,
        )
    # Locked before the version is read, so concurrent edits get consecutive versions.
    _require_unanswered_case(session, case)
    previous = session.scalar(
        select(DisputeDraftVersion)
        .where(DisputeDraftVersion.dispute_case_id == case.id)
        .order_by(DisputeDraftVersion.version.desc())
        .limit(1)
    )
    content = draft.model_dump(mode="json", by_alias=True)
    item = DisputeDraftVersion(
        id=new_uuid(),
        public_id=new_public_id("dpd"),
        organisation_id=case.organisation_id,
        environment_id=case.environment_id,
        dispute_case_id=case.id,
        version=1 if previous is None else previous.version + 1,
        author_type=author_type,
        author_user_id=author_user_id,
        classification=draft.classification,
        confidence=draft.confidence,
        response_text=draft.response_text,
        selected_evidence=[item.model_dump(mode="json", by_alias=True) for item in draft.citations],
        missing_evidence=draft.missing_evidence,
        content_sha256=hashlib.sha256(canonical_json_bytes(content)).digest(),
        supersedes_id=None if previous is None else previous.id,
    )
    _withdraw_package(session, case)
    case.status = "DRAFTED"
    session.add(item)
    return item


def freeze_draft(
    session: Session,
    *,
    case: DisputeCase,
    draft: DisputeDraftVersion,
    response_html: bytes,
    attachments: tuple[PackageFile, ...],
    signing_secret: bytes,
    maker_user_id: uuid.UUID,
) -> tuple[DisputePackageVersion, ApprovalRequest]:
    if draft.dispute_case_id != case.id or case.workflow_run_id is None:
        raise ValueError("draft and workflow must belong to the dispute case")
    _require_unanswered_case(session, case)
    run = session.get(WorkflowRun, case.workflow_run_id)
    if run is None:
        raise not_found("Workflow run")
    frozen = freeze_package(
        dispute_id=case.public_id,
        draft_id=draft.public_id,
        response_html=response_html,
        attachments=attachments,
        signing_secret=signing_secret,
    )
    # The bytes depend only on what is passed in, so freezing the same reply again is a retry. They
    # change when another operation of the payment finishes; then this is a new package.
    existing = session.execute(
        select(DisputePackageVersion, ApprovalRequest)
        .join(
            ApprovalRequest,
            ApprovalRequest.artifact_id == DisputePackageVersion.workflow_artifact_id,
        )
        .where(
            DisputePackageVersion.dispute_case_id == case.id,
            DisputePackageVersion.package_sha256 == frozen.sha256,
        )
    ).one_or_none()
    if existing is not None:
        if existing[0].status == "FROZEN" and existing[1].status == "PENDING":
            return existing[0], existing[1]
        raise RelayPayError(
            code="DISPUTE_PACKAGE_ALREADY_DECIDED",
            message="This draft was already packaged and decided; edit the draft first",
            http_status=409,
        )
    _withdraw_package(session, case)
    manifest_bytes = canonical_json_bytes(frozen.manifest)
    artifact = store_artifact(
        session,
        run=run,
        artifact_type="DISPUTE_PACKAGE_MANIFEST",
        media_type="application/json",
        content=manifest_bytes,
        creator_user_id=maker_user_id,
    )
    session.flush([artifact])
    previous_version = session.scalar(
        select(DisputePackageVersion.version)
        .where(DisputePackageVersion.dispute_case_id == case.id)
        .order_by(DisputePackageVersion.version.desc())
        .limit(1)
    )
    package = DisputePackageVersion(
        id=new_uuid(),
        public_id=new_public_id("dpp"),
        organisation_id=case.organisation_id,
        environment_id=case.environment_id,
        dispute_case_id=case.id,
        draft_version_id=draft.id,
        workflow_artifact_id=artifact.id,
        version=(previous_version or 0) + 1,
        manifest=frozen.manifest,
        package_bytes=frozen.content,
        package_sha256=frozen.sha256,
        byte_length=len(frozen.content),
        status="FROZEN",
    )
    approval = ApprovalRequest(
        id=new_uuid(),
        public_id=new_public_id("apr"),
        organisation_id=case.organisation_id,
        environment_id=case.environment_id,
        workflow_run_id=run.id,
        artifact_id=artifact.id,
        artifact_sha256=frozen.sha256,
        maker_user_id=maker_user_id,
        status="PENDING",
    )
    case.status = "WAITING_FOR_APPROVAL"
    session.add_all([package, approval])
    return package, approval


def mark_package_approved(
    session: Session, *, package_public_id: str, approval: ApprovalRequest
) -> DisputePackageVersion:
    package = session.scalar(
        select(DisputePackageVersion).where(
            DisputePackageVersion.public_id == package_public_id,
            DisputePackageVersion.workflow_artifact_id == approval.artifact_id,
            DisputePackageVersion.package_sha256 == approval.artifact_sha256,
            DisputePackageVersion.status == "FROZEN",
        )
    )
    if package is None or approval.status != "APPROVED":
        raise RelayPayError(
            code="PACKAGE_NOT_APPROVED", message="Exact package approval required", http_status=409
        )
    case = session.get(DisputeCase, package.dispute_case_id)
    if case is None:
        raise not_found("Dispute case")
    _require_unanswered_case(session, case)
    package.status = "APPROVED"
    case.status = "APPROVED"
    return package


def mark_package_rejected(session: Session, package: DisputePackageVersion) -> None:
    """Give the case back to whoever drafts. The package stays, as a record of what was refused."""
    case = session.get_one(DisputeCase, package.dispute_case_id)
    _require_unanswered_case(session, case)
    case.status = "DRAFTED"


def submit_approved_package(
    factory: sessionmaker[Session],
    *,
    package_public_id: str,
    network: DisputeNetwork,
    principal: Principal | None = None,
    now: datetime | None = None,
) -> DisputeSubmissionAttempt:
    timestamp = now or datetime.now(UTC)
    with factory() as session, session.begin():
        package = session.scalar(
            select(DisputePackageVersion).where(
                DisputePackageVersion.public_id == package_public_id
            )
        )
        if package is None:
            raise not_found("Dispute package")
        case = session.get_one(DisputeCase, package.dispute_case_id)
        _lock_case(session, case)
        session.refresh(package, with_for_update=True)
        attempt = session.scalar(
            select(DisputeSubmissionAttempt)
            .where(DisputeSubmissionAttempt.package_version_id == package.id)
            .order_by(DisputeSubmissionAttempt.attempt_number.desc())
            .limit(1)
        )
        # Sending needs the approval. Asking about a package that was sent does not: the network
        # has it or not, whatever became of its approval since.
        if attempt is None and package.status != "APPROVED":
            raise RelayPayError(
                code="PACKAGE_NOT_APPROVED",
                message="Exact package approval required",
                http_status=409,
            )
        is_new_attempt = attempt is None
        if attempt is None:
            _require_unanswered_case(session, case)
            # Numbered per case: an earlier package of this case may have failed.
            last_number = session.scalar(
                select(func.max(DisputeSubmissionAttempt.attempt_number)).where(
                    DisputeSubmissionAttempt.dispute_case_id == case.id
                )
            )
            attempt = DisputeSubmissionAttempt(
                id=new_uuid(),
                public_id=new_public_id("dps"),
                organisation_id=case.organisation_id,
                environment_id=case.environment_id,
                dispute_case_id=case.id,
                package_version_id=package.id,
                attempt_number=(last_number or 0) + 1,
                stable_key=f"dispute:{case.public_id}:{package.package_sha256.hex()}",
                request_sha256=package.package_sha256,
                status="SENT",
                sent_at=timestamp,
            )
            session.add(attempt)
            case.status = "SUBMITTING"
            if principal is not None:
                append_audit(
                    session,
                    principal=principal,
                    environment_id=case.environment_id,
                    action="DISPUTE_PACKAGE_SUBMITTED",
                    target_type="DISPUTE_PACKAGE",
                    target_id=package.public_id,
                    details={"disputeId": case.public_id},
                )
        stable_key, package_bytes, attempt_id, case_id = (
            attempt.stable_key,
            package.package_bytes,
            attempt.id,
            case.id,
        )
        recorded_at = datetime.now(UTC)
    if attempt.status in {"SUCCEEDED", "FAILED"}:
        return attempt
    try:
        # A process suspended since it recorded the submission looks up instead: by now the case
        # may be in review because the network had never received the package.
        observation = (
            network.submit(stable_key=stable_key, package_bytes=package_bytes)
            if is_new_attempt and not send_window_passed(recorded_at)
            else network.lookup(stable_key=stable_key)
        )
    except (ConnectionError, TimeoutError, httpx.HTTPError, ValueError):
        # HTTP clients raise httpx errors and ValueError for an unreadable body;
        # the submission may still have landed, so the outcome is ambiguous.
        observation = NetworkObservation("UNKNOWN", "NETWORK_AMBIGUOUS", b"")
    with factory() as session, session.begin():
        case = session.get_one(DisputeCase, case_id, with_for_update=True)
        persisted = session.get_one(DisputeSubmissionAttempt, attempt_id, with_for_update=True)
        if persisted.status not in {"SENT", "AMBIGUOUS"}:
            # A concurrent call already settled this attempt; a late answer cannot undo that.
            return persisted
        package = session.get_one(DisputePackageVersion, persisted.package_version_id)
        persisted.response_code = observation.code
        persisted.response_sha256 = hashlib.sha256(observation.response_bytes).digest()
        if observation.status == "SUCCEEDED":
            persisted.status = "SUCCEEDED"
            persisted.completed_at = timestamp
            case.status = "SUBMITTED"
            case.submitted_at = timestamp
            package.status = "SUBMITTED"
            session.execute(
                update(WorkflowRun)
                .where(WorkflowRun.id == case.workflow_run_id)
                .values(status="SUCCEEDED", completed_at=timestamp)
            )
        elif observation.status == "FAILED" or (
            # The network never received it, and by now it never will: the process died
            # between committing the attempt and sending it. A person decides what is next;
            # the package is never sent again on its own.
            observation.code == "NOT_FOUND"
            and timestamp - persisted.sent_at >= SUBMISSION_NOT_FOUND_GRACE
        ):
            persisted.status = "FAILED"
            persisted.completed_at = timestamp
            case.status = _status_without(session, persisted)
        else:
            persisted.status = "AMBIGUOUS"
    return persisted
