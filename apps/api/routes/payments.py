import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import Response
from relaypay.config import Settings
from relaypay.contracts import (
    CreatedCustomer,
    CreatedPaymentIntent,
    CustomerCreate,
    EmptyCommand,
    PaymentIntentCreate,
    PaymentIntentPage,
    PaymentIntentView,
    RefundCreate,
)
from relaypay.errors import RelayPayError
from relaypay.idempotency import build_fingerprint, canonical_json_bytes
from relaypay.identity.rate_limit import GcraLimiter
from relaypay.identity.security import Principal, authenticate_api_key, require_scopes
from relaypay.pagination import derive_cursor_secret
from relaypay.payments.service import (
    HTTPResult,
    create_customer,
    create_payment_intent,
    initiate_authorization,
    initiate_capture,
    initiate_refund,
    list_payments,
    read_operation,
    read_payment,
)
from relaypay.provider_operations.service import ProviderTransport, dispatch_operation
from sqlalchemy.orm import Session, sessionmaker

from apps.api.routes.responses import COMMAND, OUTCOME, READ_ERRORS, WRITE_ERRORS


def _http_response(result: HTTPResult) -> Response:
    return Response(content=result.body, status_code=result.status_code, headers=result.headers)


@dataclass(frozen=True, slots=True)
class MerchantDependencies:
    """Auth, Idempotency-Key and dispatch helpers shared by the /api/v1 and /api/v2 routers."""

    principal: Callable[..., Principal]
    idempotency_key: Callable[..., str]
    dispatch_after_commit: Callable[[HTTPResult, Principal], HTTPResult]


def merchant_dependencies(
    *,
    settings: Settings,
    session_factory: sessionmaker[Session],
    provider_transport: ProviderTransport,
) -> MerchantDependencies:
    def merchant_principal(
        request: Request,
        authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    ) -> Principal:
        if authorization is None or not authorization.startswith("Bearer "):
            raise RelayPayError(
                code="UNAUTHENTICATED", message="Authentication required", http_status=401
            )
        plaintext = authorization.removeprefix("Bearer ").strip()
        with session_factory() as session, session.begin():
            principal = authenticate_api_key(
                session,
                plaintext=plaintext,
                pepper=settings.API_KEY_PEPPER.get_secret_value(),
            )
        request.state.principal = principal
        _enforce_rate_limit(request, principal)
        return principal

    def _enforce_rate_limit(request: Request, principal: Principal) -> None:
        limiter: GcraLimiter | None = request.app.state.api_rate_limiter
        if limiter is None or principal.api_key_id is None:
            return
        decision = limiter.admit(
            f"api_key:{principal.api_key_id}",
            rps=principal.rate_limit_rps or settings.API_RATE_LIMIT_RPS,
            burst=principal.rate_limit_burst or settings.API_RATE_LIMIT_BURST,
        )
        outcome = (
            "failed_open" if decision.failed_open else "allowed" if decision.allowed else "limited"
        )
        request.app.state.operations_metrics.rate_limit_decisions.labels(outcome).inc()
        if not decision.allowed:
            raise RelayPayError(
                code="RATE_LIMITED",
                message="Too many requests for this API key",
                http_status=429,
                retry_after=decision.retry_after_seconds,
            )

    def required_idempotency_key(
        value: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> str:
        if value is None or not value.strip():
            raise RelayPayError(
                code="IDEMPOTENCY_KEY_REQUIRED",
                message="Idempotency-Key header is required for this command",
                http_status=400,
            )
        normalized = value.strip()
        if len(normalized) > 255:
            raise RelayPayError(
                code="IDEMPOTENCY_KEY_INVALID",
                message="Idempotency-Key must not exceed 255 characters",
                http_status=400,
            )
        return normalized

    def dispatch_after_commit(result: HTTPResult, principal: Principal) -> HTTPResult:
        if result.status_code == 202:
            operation_id = str(json.loads(result.body)["operationId"])
            dispatch_operation(
                session_factory,
                organisation_id=principal.organisation_id,
                environment_id=principal.environment_id,
                operation_public_id=operation_id,
                provider_account_id=settings.PROVIDER_ACCOUNT_ID,
                provider_signing_secret=settings.PROVIDER_SIGNING_SECRET.get_secret_value(),
                transport=provider_transport,
                not_found_grace_seconds=settings.PROVIDER_NOT_FOUND_GRACE_SECONDS,
                pending_deadline_seconds=settings.PROVIDER_PENDING_DEADLINE_SECONDS,
            )
            return read_operation(
                session_factory,
                organisation_id=principal.organisation_id,
                environment_id=principal.environment_id,
                operation_public_id=operation_id,
            )
        return result

    return MerchantDependencies(
        principal=merchant_principal,
        idempotency_key=required_idempotency_key,
        dispatch_after_commit=dispatch_after_commit,
    )


def build_payments_router(
    *,
    settings: Settings,
    session_factory: sessionmaker[Session],
    provider_transport: ProviderTransport,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["payments"])

    deps = merchant_dependencies(
        settings=settings,
        session_factory=session_factory,
        provider_transport=provider_transport,
    )
    PrincipalDep = Annotated[Principal, Depends(deps.principal)]
    IdempotencyKeyDep = Annotated[str, Depends(deps.idempotency_key)]
    dispatch_after_commit = deps.dispatch_after_commit

    @router.post(
        "/customers",
        status_code=201,
        responses={201: {"model": CreatedCustomer}, **WRITE_ERRORS},
    )
    def post_customer(payload: CustomerCreate, principal: PrincipalDep) -> Response:
        require_scopes(principal, "customers:write")
        customer = create_customer(
            session_factory,
            organisation_id=principal.organisation_id,
            environment_id=principal.environment_id,
            payload=payload,
        )
        return Response(
            content=canonical_json_bytes(
                {
                    "id": customer.public_id,
                    "merchantCustomerReference": customer.merchant_customer_reference,
                    "displayName": customer.display_name,
                }
            ),
            status_code=201,
            media_type="application/json",
        )

    @router.post(
        "/payment_intents",
        status_code=201,
        responses={201: {"model": CreatedPaymentIntent}, **WRITE_ERRORS},
    )
    def post_payment_intent(
        payload: PaymentIntentCreate,
        principal: PrincipalDep,
        idempotency_key: IdempotencyKeyDep,
    ) -> Response:
        require_scopes(principal, "payments:write")
        fingerprint = build_fingerprint(
            api_version="v1",
            method="POST",
            route_template="/payment_intents",
            path_params={},
            body=payload,
        )
        return _http_response(
            create_payment_intent(
                session_factory,
                organisation_id=principal.organisation_id,
                environment_id=principal.environment_id,
                payload=payload,
                idempotency_key=idempotency_key,
                fingerprint=fingerprint,
                key_pepper=settings.IDEMPOTENCY_KEY_PEPPER.get_secret_value(),
            )
        )

    @router.get("/payment_intents", response_model=PaymentIntentPage, responses=READ_ERRORS)
    def get_payment_intents(
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        after: str | None = None,
        merchant_reference: Annotated[
            str | None, Query(alias="merchantReference", min_length=1, max_length=128)
        ] = None,
    ) -> PaymentIntentPage:
        require_scopes(principal, "payments:read")
        page = list_payments(
            session_factory,
            organisation_id=principal.organisation_id,
            environment_id=principal.environment_id,
            limit=limit,
            after=after,
            merchant_reference=merchant_reference,
            cursor_secret=derive_cursor_secret(settings.API_KEY_PEPPER.get_secret_value()),
        )
        return PaymentIntentPage(data=page.data, nextCursor=page.next_cursor)

    @router.get(
        "/payment_intents/{payment_intent_id}",
        responses={200: {"model": PaymentIntentView}, **READ_ERRORS},
    )
    def get_payment_intent(payment_intent_id: str, principal: PrincipalDep) -> Response:
        require_scopes(principal, "payments:read")
        return _http_response(
            read_payment(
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
        payload: EmptyCommand,
        principal: PrincipalDep,
        idempotency_key: IdempotencyKeyDep,
    ) -> Response:
        require_scopes(principal, "payments:write")
        return _http_response(
            dispatch_after_commit(
                initiate_authorization(
                    session_factory,
                    organisation_id=principal.organisation_id,
                    environment_id=principal.environment_id,
                    payment_public_id=payment_intent_id,
                    idempotency_key=idempotency_key,
                    fingerprint=build_fingerprint(
                        api_version="v1",
                        method="POST",
                        route_template="/payment_intents/{payment_intent_id}/authorize",
                        path_params={"payment_intent_id": payment_intent_id},
                        body=payload,
                    ),
                    key_pepper=settings.IDEMPOTENCY_KEY_PEPPER.get_secret_value(),
                    default_hold_seconds=settings.AUTH_HOLD_SECONDS,
                ),
                principal,
            )
        )

    @router.post("/payment_intents/{payment_intent_id}/capture", status_code=202, responses=COMMAND)
    def post_capture(
        payment_intent_id: str,
        payload: EmptyCommand,
        principal: PrincipalDep,
        idempotency_key: IdempotencyKeyDep,
    ) -> Response:
        require_scopes(principal, "payments:write")
        return _http_response(
            dispatch_after_commit(
                initiate_capture(
                    session_factory,
                    organisation_id=principal.organisation_id,
                    environment_id=principal.environment_id,
                    payment_public_id=payment_intent_id,
                    idempotency_key=idempotency_key,
                    fingerprint=build_fingerprint(
                        api_version="v1",
                        method="POST",
                        route_template="/payment_intents/{payment_intent_id}/capture",
                        path_params={"payment_intent_id": payment_intent_id},
                        body=payload,
                    ),
                    key_pepper=settings.IDEMPOTENCY_KEY_PEPPER.get_secret_value(),
                ),
                principal,
            )
        )

    @router.post("/payment_intents/{payment_intent_id}/refunds", status_code=202, responses=COMMAND)
    def post_refund(
        payment_intent_id: str,
        payload: RefundCreate,
        principal: PrincipalDep,
        idempotency_key: IdempotencyKeyDep,
    ) -> Response:
        require_scopes(principal, "payments:write")
        return _http_response(
            dispatch_after_commit(
                initiate_refund(
                    session_factory,
                    organisation_id=principal.organisation_id,
                    environment_id=principal.environment_id,
                    payment_public_id=payment_intent_id,
                    payload=payload,
                    idempotency_key=idempotency_key,
                    fingerprint=build_fingerprint(
                        api_version="v1",
                        method="POST",
                        route_template="/payment_intents/{payment_intent_id}/refunds",
                        path_params={"payment_intent_id": payment_intent_id},
                        body=payload,
                    ),
                    key_pepper=settings.IDEMPOTENCY_KEY_PEPPER.get_secret_value(),
                ),
                principal,
            )
        )

    @router.get(
        "/operations/{operation_id}",
        responses={**READ_ERRORS, **OUTCOME},
    )
    def get_operation(operation_id: str, principal: PrincipalDep) -> Response:
        require_scopes(principal, "payments:read")
        return _http_response(
            read_operation(
                session_factory,
                organisation_id=principal.organisation_id,
                environment_id=principal.environment_id,
                operation_public_id=operation_id,
            )
        )

    return router
