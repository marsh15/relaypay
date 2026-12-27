"""Merchant risk reviews, annotations and escalation decisions."""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field
from relaypay.agent_runtime.workflows import resolve_admin_scope
from relaypay.contracts import StrictRequest
from relaypay.errors import not_found
from relaypay.identity.security import Principal
from relaypay.identity.service import append_audit
from relaypay.risk_review.models import (
    RiskEscalation,
    RiskReview,
)
from relaypay.risk_review.service import (
    annotate_review,
    disposition_escalation,
    execute_review,
    list_reviews,
    prepare_review,
    read_review_payload,
)
from relaypay.risk_review.snapshot import (
    DeterministicSiteSnapshotSource,
    HTTPSiteSnapshotSource,
    SiteSnapshotSource,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.routes.admin.common import AdminDeps, IdempotencyKey


class RiskReviewCreate(StrictRequest):
    site_ref: Literal[
        "COMPLETE_CLEAN",
        "MISSING_POLICIES",
        "YOUNG_DOMAIN",
        "PRICE_OUTLIER",
        "SUSPICIOUS_CLAIMS",
        "PROHIBITED_CATEGORY",
    ] = Field(alias="siteRef")


class RiskAnnotationCreate(StrictRequest):
    note: str = Field(min_length=1, max_length=2000)


class RiskDispositionCreate(StrictRequest):
    disposition: Literal["REJECT_ONBOARDING", "REQUEST_DOCUMENTS", "CLOSE_NO_ACTION"]
    note: str = Field(min_length=1, max_length=2000)


def add_routes(router: APIRouter, deps: AdminDeps) -> None:
    PrincipalDep = Annotated[Principal, Depends(deps.principal)]
    WriterDep = Annotated[Principal, Depends(deps.writer)]
    session_factory = deps.session_factory
    settings = deps.settings
    run_once = deps.run_once
    resolved_risk_provider = deps.risk_findings_provider

    def _risk_site_source() -> SiteSnapshotSource:
        base_url = settings.RISK_SITE_BASE_URL
        if base_url:
            return HTTPSiteSnapshotSource(base_url)
        return DeterministicSiteSnapshotSource()

    @router.get("/admin/v1/environments/{environment_id}/risk-reviews")
    def get_risk_reviews(
        environment_id: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="technical:read",
            )
            return [
                {
                    "id": review.public_id,
                    "siteRef": site_ref,
                    "status": review.status,
                    "scoreVersion": review.score_version,
                    "createdAt": review.created_at.isoformat(),
                }
                for review, site_ref in list_reviews(
                    session,
                    organisation_id=organisation_id,
                    environment_id=resolved_environment_id,
                    limit=limit,
                )
            ]

    @router.post("/admin/v1/environments/{environment_id}/risk-reviews")
    def post_risk_review(
        environment_id: str,
        payload: RiskReviewCreate,
        principal: WriterDep,
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="workflows:write",
            )
        prepared = prepare_review(
            session_factory,
            organisation_id=organisation_id,
            environment_id=resolved_environment_id,
            organisation_public_id=principal.organisation_public_id,
            environment_public_id=environment_id,
            site_ref=payload.site_ref,
            source=_risk_site_source(),
            source_url=str(settings.RISK_SITE_BASE_URL),
        )
        return execute_review(
            session_factory,
            prepared,
            provider=resolved_risk_provider,
            now=datetime.now(UTC),
        )

    @router.get("/admin/v1/environments/{environment_id}/risk-reviews/{review_id}")
    def get_risk_review(
        environment_id: str, review_id: str, principal: PrincipalDep
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="technical:read",
            )
        return read_review_payload(
            session_factory,
            review_id,
            organisation_id=organisation_id,
            environment_id=resolved_environment_id,
        )

    @router.post(
        "/admin/v1/environments/{environment_id}/risk-reviews/{review_id}/annotations",
        status_code=201,
    )
    def post_risk_annotation(
        environment_id: str,
        review_id: str,
        payload: RiskAnnotationCreate,
        principal: WriterDep,
        idempotency_key: IdempotencyKey,
    ) -> Response:
        def annotate(
            session: Session, organisation_id: uuid.UUID, resolved_environment_id: uuid.UUID
        ) -> dict[str, object]:
            review = session.scalar(
                select(RiskReview).where(
                    RiskReview.organisation_id == organisation_id,
                    RiskReview.environment_id == resolved_environment_id,
                    RiskReview.public_id == review_id,
                )
            )
            if review is None:
                raise not_found("Risk review")
            if principal.user_id is None:
                raise not_found("User")
            item = annotate_review(
                session,
                review=review,
                author_user_id=principal.user_id,
                note=payload.note,
            )
            append_audit(
                session,
                principal=principal,
                environment_id=resolved_environment_id,
                action="RISK_REVIEW_ANNOTATED",
                target_type="RISK_REVIEW",
                target_id=review.public_id,
            )
            return {"id": item.public_id, "note": item.note}

        return run_once(
            principal,
            environment_id,
            idempotency_key,
            "/risk-reviews/{review_id}/annotations",
            {"review_id": review_id},
            payload,
            annotate,
        )

    @router.post(
        "/admin/v1/environments/{environment_id}/risk-reviews/{review_id}/escalation/disposition"
    )
    def post_risk_disposition(
        environment_id: str,
        review_id: str,
        payload: RiskDispositionCreate,
        principal: WriterDep,
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="approvals:write",
            )
            review = session.scalar(
                select(RiskReview).where(
                    RiskReview.organisation_id == organisation_id,
                    RiskReview.environment_id == resolved_environment_id,
                    RiskReview.public_id == review_id,
                )
            )
            if review is None:
                raise not_found("Risk review")
            escalation = session.scalar(
                select(RiskEscalation).where(RiskEscalation.risk_review_id == review.id)
            )
            if escalation is None:
                raise not_found("Risk escalation")
            if principal.user_id is None:
                raise not_found("User")
            item = disposition_escalation(
                session,
                escalation=escalation,
                review=review,
                disposition=payload.disposition,
                note=payload.note,
                actor_user_id=principal.user_id,
                now=datetime.now(UTC),
            )
            append_audit(
                session,
                principal=principal,
                environment_id=resolved_environment_id,
                action="RISK_ESCALATION_DISPOSITIONED",
                target_type="RISK_REVIEW",
                target_id=review.public_id,
                details={"disposition": item.disposition},
            )
            return {"id": item.public_id, "status": item.status, "disposition": item.disposition}
