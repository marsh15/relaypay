"""Read-only operator lists, journals and analytics, and webhook delivery replay."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import StringConstraints
from relaypay.agent_runtime.workflows import resolve_admin_scope
from relaypay.analytics.service import portfolio_analytics, refresh_portfolio_metrics
from relaypay.contracts import StrictRequest
from relaypay.event_delivery.admin import read_delivery, replay_delivery
from relaypay.identity.security import Principal
from relaypay.identity.service import require_organisation_admin
from relaypay.observability.metrics import operations_metrics
from relaypay.operations.service import (
    get_journal_detail,
    invalid_filter,
    list_operations_resource,
    payment_of_record,
    resolve_contradiction,
)
from relaypay.pagination import derive_cursor_secret

from apps.api.routes.admin.common import AdminDeps

LIST_PARAMETERS = {"limit", "after", "status", "merchantAccountId", "merchantReference"}


class ContradictionResolution(StrictRequest):
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


def add_routes(router: APIRouter, deps: AdminDeps) -> None:
    PrincipalDep = Annotated[Principal, Depends(deps.principal)]
    WriterDep = Annotated[Principal, Depends(deps.writer)]
    session_factory = deps.session_factory
    settings = deps.settings
    operations_metrics_instance = operations_metrics()

    @router.get("/admin/v1/environments/{environment_id}/operations/{resource}")
    def get_operations_resource(
        request: Request,
        environment_id: str,
        resource: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        after: str | None = None,
        status: Annotated[str | None, Query(max_length=32)] = None,
        merchant_account_id: Annotated[
            str | None, Query(alias="merchantAccountId", max_length=64)
        ] = None,
        merchant_reference: Annotated[
            str | None, Query(alias="merchantReference", min_length=1, max_length=128)
        ] = None,
    ) -> JSONResponse:
        # A filter that is ignored would answer with every record as if they all matched.
        if unknown := set(request.query_params) - LIST_PARAMETERS:
            raise invalid_filter(min(unknown), "Unknown parameter")
        with session_factory() as session, session.begin():
            page = list_operations_resource(
                session,
                principal=principal,
                environment_public_id=environment_id,
                resource=resource,
                limit=limit,
                after=after,
                cursor_secret=derive_cursor_secret(settings.API_KEY_PEPPER.get_secret_value()),
                status=status,
                merchant_account_id=merchant_account_id,
                merchant_reference=merchant_reference,
            )
        return JSONResponse(content={"data": page.data, "nextCursor": page.next_cursor})

    @router.get("/admin/v1/environments/{environment_id}/records/{record_id}")
    def get_record(environment_id: str, record_id: str, principal: PrincipalDep) -> dict[str, str]:
        with session_factory() as session, session.begin():
            payment = payment_of_record(
                session,
                principal=principal,
                environment_public_id=environment_id,
                record_id=record_id,
            )
        return {"id": record_id, "paymentIntentId": payment}

    @router.post(
        "/admin/v1/environments/{environment_id}/contradictions/{contradiction_id}/resolve",
        status_code=204,
    )
    def post_contradiction_resolution(
        environment_id: str,
        contradiction_id: str,
        payload: ContradictionResolution,
        principal: WriterDep,
    ) -> None:
        with session_factory() as session, session.begin():
            resolve_contradiction(
                session,
                principal=principal,
                environment_public_id=environment_id,
                contradiction_id=contradiction_id,
                note=payload.note,
            )

    @router.get("/admin/v1/environments/{environment_id}/journals/{journal_id}")
    def get_journal(
        environment_id: str,
        journal_id: str,
        principal: PrincipalDep,
    ) -> JSONResponse:
        with session_factory() as session, session.begin():
            detail = get_journal_detail(
                session,
                principal=principal,
                environment_public_id=environment_id,
                journal_public_id=journal_id,
            )
        return JSONResponse(content=detail)

    @router.get("/v1/webhook_deliveries/{delivery_id}")
    def get_delivery(delivery_id: str, principal: PrincipalDep) -> dict[str, object]:
        return read_delivery(
            session_factory,
            organisation_id=principal.organisation_id,
            delivery_public_id=delivery_id,
        )

    @router.post("/v1/webhook_deliveries/{delivery_id}/replay", status_code=202)
    def post_delivery_replay(
        delivery_id: str,
        principal: WriterDep,
    ) -> dict[str, str]:
        require_organisation_admin(principal)
        replay_id = replay_delivery(
            session_factory,
            principal=principal,
            delivery_public_id=delivery_id,
        )
        return {"deliveryId": replay_id, "status": "PENDING"}

    @router.get("/admin/v1/environments/{environment_id}/analytics/portfolio")
    def get_portfolio_analytics(
        environment_id: str,
        principal: PrincipalDep,
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="technical:read",
            )
            analytics = portfolio_analytics(
                session,
                organisation_id=organisation_id,
                environment_id=resolved_environment_id,
            )
            refresh_portfolio_metrics(
                session,
                organisation_id=organisation_id,
                environment_id=resolved_environment_id,
                metrics=operations_metrics_instance,
            )
            return analytics.payload()
