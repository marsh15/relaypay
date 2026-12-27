"""/api/v2: payment commands whose behaviour v2.0 changed or added.

v2 adds an authorization hold, partial capture, void, a payment view with the persisted status and
the capture's fee split, and reads of customers, refunds and payments by status. Creating payments
and refunds and reading operations are unchanged and stay on /api/v1, whose requests and answers are
frozen (scripts/check_api_compatibility.py).
Fingerprints use ``api_version="v2"``, so a key used on a v1 route can never replay a v2 command.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, TypedDict

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel
from relaypay.config import Settings
from relaypay.contracts import (
    AuthorizeCommandV2,
    CaptureCommandV2,
    CustomerPage,
    CustomerView,
    EmptyCommand,
    PaymentIntentPageV2,
    PaymentIntentViewV2,
    PaymentStatus,
    RefundPage,
)
from relaypay.idempotency import Fingerprint, build_fingerprint
from relaypay.identity.environments import resolve_environment_id
from relaypay.identity.security import Principal, require_scopes
from relaypay.pagination import derive_cursor_secret
from relaypay.payments.queries import (
    list_customers,
    list_payments_by_status,
    list_refunds,
    read_customer,
)
from relaypay.payments.service import (
    initiate_authorization,
    initiate_capture,
    initiate_void,
    read_payment_v2,
)
from relaypay.provider_operations.service import ProviderTransport
from sqlalchemy.orm import Session, sessionmaker

from apps.api.routes.payments import _http_response, merchant_dependencies
from apps.api.routes.responses import COMMAND, READ_ERRORS

PageLimit = Annotated[int, Query(ge=1, le=100)]


class Scope(TypedDict):
    organisation_id: uuid.UUID
    environment_id: uuid.UUID


def build_payments_v2_router(
    *,
    settings: Settings,
    session_factory: sessionmaker[Session],
    provider_transport: ProviderTransport,
) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["payments-v2"])
    deps = merchant_dependencies(
        settings=settings,
        session_factory=session_factory,
        provider_transport=provider_transport,
    )
    PrincipalDep = Annotated[Principal, Depends(deps.principal)]
    IdempotencyKeyDep = Annotated[str, Depends(deps.idempotency_key)]
    key_pepper = settings.IDEMPOTENCY_KEY_PEPPER.get_secret_value()

    cursor_secret = derive_cursor_secret(settings.API_KEY_PEPPER.get_secret_value())

    @contextmanager
    def reading(principal: Principal) -> Iterator[tuple[Session, Scope]]:
        """One read transaction in the key's organisation and environment."""
        require_scopes(principal, "payments:read")
        with session_factory() as session, session.begin():
            environment_id = resolve_environment_id(
                session,
                organisation_id=principal.organisation_id,
                environment_id=principal.environment_id,
            )
            yield (
                session,
                {"organisation_id": principal.organisation_id, "environment_id": environment_id},
            )

    def fingerprint(payment_intent_id: str, command: str, body: BaseModel) -> Fingerprint:
        return build_fingerprint(
            api_version="v2",
            method="POST",
            route_template=f"/payment_intents/{{payment_intent_id}}/{command}",
            path_params={"payment_intent_id": payment_intent_id},
            body=body,
        )

    @router.get("/customers", response_model=CustomerPage, responses=READ_ERRORS)
    def get_customers(
        principal: PrincipalDep,
        limit: PageLimit = 25,
        after: str | None = None,
        merchant_customer_reference: Annotated[
            str | None, Query(alias="merchantCustomerReference", min_length=1, max_length=128)
        ] = None,
    ) -> CustomerPage:
        with reading(principal) as (session, scope):
            return list_customers(
                session,
                **scope,
                merchant_customer_reference=merchant_customer_reference,
                limit=limit,
                after=after,
                cursor_secret=cursor_secret,
            )

    @router.get("/customers/{customer_id}", response_model=CustomerView, responses=READ_ERRORS)
    def get_customer(customer_id: str, principal: PrincipalDep) -> CustomerView:
        with reading(principal) as (session, scope):
            return read_customer(session, **scope, public_id=customer_id)

    @router.get("/payment_intents", response_model=PaymentIntentPageV2, responses=READ_ERRORS)
    def get_payment_intents(
        principal: PrincipalDep,
        limit: PageLimit = 25,
        after: str | None = None,
        status: PaymentStatus | None = None,
        merchant_reference: Annotated[
            str | None, Query(alias="merchantReference", min_length=1, max_length=128)
        ] = None,
    ) -> PaymentIntentPageV2:
        with reading(principal) as (session, scope):
            return list_payments_by_status(
                session,
                **scope,
                status=status,
                merchant_reference=merchant_reference,
                limit=limit,
                after=after,
                cursor_secret=cursor_secret,
            )

    @router.get(
        "/payment_intents/{payment_intent_id}/refunds",
        response_model=RefundPage,
        responses=READ_ERRORS,
    )
    def get_refunds(
        payment_intent_id: str,
        principal: PrincipalDep,
        limit: PageLimit = 25,
        after: str | None = None,
    ) -> RefundPage:
        with reading(principal) as (session, scope):
            return list_refunds(
                session,
                **scope,
                payment_public_id=payment_intent_id,
                limit=limit,
                after=after,
                cursor_secret=cursor_secret,
            )

    @router.get(
        "/payment_intents/{payment_intent_id}",
        responses={200: {"model": PaymentIntentViewV2}, **READ_ERRORS},
    )
    def get_payment_intent(payment_intent_id: str, principal: PrincipalDep) -> Response:
        require_scopes(principal, "payments:read")
        return _http_response(
            read_payment_v2(
                session_factory,
                organisation_id=principal.organisation_id,
                environment_id=principal.environment_id,
                payment_public_id=payment_intent_id,
            )
        )

    @router.post(
        "/payment_intents/{payment_intent_id}/authorize", status_code=202, responses=COMMAND
    )
    def post_authorize(
        payment_intent_id: str,
        payload: AuthorizeCommandV2,
        principal: PrincipalDep,
        idempotency_key: IdempotencyKeyDep,
    ) -> Response:
        require_scopes(principal, "payments:write")
        return _http_response(
            deps.dispatch_after_commit(
                initiate_authorization(
                    session_factory,
                    organisation_id=principal.organisation_id,
                    environment_id=principal.environment_id,
                    payment_public_id=payment_intent_id,
                    idempotency_key=idempotency_key,
                    fingerprint=fingerprint(payment_intent_id, "authorize", payload),
                    key_pepper=key_pepper,
                    hold_seconds=payload.hold_seconds,
                    default_hold_seconds=settings.AUTH_HOLD_SECONDS,
                ),
                principal,
            )
        )

    @router.post("/payment_intents/{payment_intent_id}/capture", status_code=202, responses=COMMAND)
    def post_capture(
        payment_intent_id: str,
        payload: CaptureCommandV2,
        principal: PrincipalDep,
        idempotency_key: IdempotencyKeyDep,
    ) -> Response:
        require_scopes(principal, "payments:write")
        return _http_response(
            deps.dispatch_after_commit(
                initiate_capture(
                    session_factory,
                    organisation_id=principal.organisation_id,
                    environment_id=principal.environment_id,
                    payment_public_id=payment_intent_id,
                    idempotency_key=idempotency_key,
                    fingerprint=fingerprint(payment_intent_id, "capture", payload),
                    key_pepper=key_pepper,
                    amount=payload.amount,
                ),
                principal,
            )
        )

    @router.post("/payment_intents/{payment_intent_id}/void", status_code=202, responses=COMMAND)
    def post_void(
        payment_intent_id: str,
        payload: EmptyCommand,
        principal: PrincipalDep,
        idempotency_key: IdempotencyKeyDep,
    ) -> Response:
        require_scopes(principal, "payments:write")
        return _http_response(
            deps.dispatch_after_commit(
                initiate_void(
                    session_factory,
                    organisation_id=principal.organisation_id,
                    environment_id=principal.environment_id,
                    payment_public_id=payment_intent_id,
                    idempotency_key=idempotency_key,
                    fingerprint=fingerprint(payment_intent_id, "void", payload),
                    key_pepper=key_pepper,
                ),
                principal,
            )
        )

    return router
