import json
import logging
import time
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Cookie, Depends, FastAPI, Header, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from relaypay.body_limit import install_request_body_limit, safe_request_id
from relaypay.config import Settings, get_settings
from relaypay.contracts import EmptyCommand, ErrorResponse, StrictRequest
from relaypay.database import build_engine, build_session_factory
from relaypay.demo_scenarios.service import HTTPScenarioFaultController, ScenarioFaultController
from relaypay.disputes.network import HTTPDisputeNetwork
from relaypay.edge.origin import install_edge_origin_boundary
from relaypay.errors import RelayPayError
from relaypay.event_delivery.delivery import HTTPWebhookTransport, WebhookTransport
from relaypay.evidence.service import payment_evidence
from relaypay.identity.rate_limit import FixedWindowRateLimiter, GcraLimiter
from relaypay.identity.security import (
    Principal,
    authenticate_session,
    current_csrf_token,
    issue_session,
    revoke_session,
    verify_csrf,
)
from relaypay.identity.service import append_audit, require_operator
from relaypay.observability.metrics import http_method_label, http_route_label, operations_metrics
from relaypay.observability.service import record_request, refresh_operational_gauges
from relaypay.observability.telemetry import configure_logging, instrument_fastapi
from relaypay.payments.service import read_operation
from relaypay.provider_operations.recovery import claim_specific_operation, recover_claim
from relaypay.provider_operations.service import HTTPProviderTransport, ProviderTransport
from relaypay.reconciliation.scale import MAX_STREAMED_BYTES
from relaypay.subscriptions.network import HTTPCommunicationNetwork, HTTPRecurringPaymentNetwork
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect

from apps.api.routes.admin import build_admin_router
from apps.api.routes.inbound import build_inbound_router
from apps.api.routes.inbound_psp import build_inbound_psp_router
from apps.api.routes.payments import build_payments_router
from apps.api.routes.payments_v2 import build_payments_v2_router
from apps.api.routes.seller_reconciliation import MAX_PREVIEW_BODY_BYTES, PREVIEW_PATH

logger = logging.getLogger("relaypay.api")

_FRAMEWORK_ERRORS = {
    404: ("NOT_FOUND", "Resource not found"),
    405: ("METHOD_NOT_ALLOWED", "The resource does not support this method"),
}


class LoginRequest(StrictRequest):
    email: Annotated[
        str,
        Field(
            min_length=3,
            max_length=320,
            pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$",
        ),
    ]
    password: Annotated[str, Field(min_length=8, max_length=256)]
    organisation_id: Annotated[
        str | None, Field(alias="organisationId", pattern=r"^org_[0-9a-f]{32}$")
    ] = None


class SessionResponse(BaseModel):
    userId: str
    displayName: str
    organisationId: str
    organisationName: str | None
    organisationRole: str | None
    platformRole: str
    csrfToken: str
    expiresAt: str | None = None


def _error_response(error: RelayPayError) -> JSONResponse:
    headers = {"Retry-After": str(error.retry_after)} if error.retry_after is not None else None
    return JSONResponse(
        status_code=error.http_status,
        content={
            "error": {
                "code": error.code,
                "message": error.message,
                "details": error.details or None,
            }
        },
        headers=headers,
    )


def create_app(
    settings: Settings | None = None,
    provider_transport: ProviderTransport | None = None,
    scenario_fault_controller: ScenarioFaultController | None = None,
    webhook_transport: WebhookTransport | None = None,
) -> FastAPI:
    resolved = settings or get_settings()
    configure_logging(resolved)
    engine = build_engine(
        resolved.RELAYPAY_DATABASE_URL.get_secret_value(), application_name="relaypay-api"
    )
    session_factory = build_session_factory(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI):  # type: ignore[no-untyped-def]
        yield
        engine.dispose()

    app = FastAPI(
        # Replaces FastAPI's own 422 schema in the contract: every error has our envelope.
        responses={422: {"model": ErrorResponse}},
        title="RelayPay API",
        version="2.0.0",
        description=(
            "Synthetic-data-only RelayPay merchant and operator API. "
            "Never submit real payment, bank-account, identity, or customer data."
        ),
        lifespan=lifespan,
        # Both load scripts from a CDN, which this API's own security headers refuse. The contract
        # is at /openapi.json.
        docs_url=None,
        redoc_url=None,
    )
    app.state.settings = resolved
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.login_limiter = FixedWindowRateLimiter(limit=10, window_seconds=60)
    # One statement per admission, so no transaction is needed; shares the API's pool.
    app.state.api_rate_limiter = (
        GcraLimiter(engine.execution_options(isolation_level="AUTOCOMMIT"))
        if resolved.API_RATE_LIMIT_ENABLED
        else None
    )
    app.state.operations_metrics = operations_metrics()
    install_edge_origin_boundary(app, resolved)
    # Added after the edge boundary so it wraps it: the cap runs before the origin signature
    # check reads the body. security_headers below wraps this, so its headers cover the 413 too.
    install_request_body_limit(
        app,
        buffered_routes={PREVIEW_PATH: MAX_PREVIEW_BODY_BYTES},
        streaming_routes={
            r"/api/admin/v1/environments/[^/]+/statement-imports/stream": MAX_STREAMED_BYTES
        },
    )
    transport = provider_transport or HTTPProviderTransport(base_url=resolved.PROVIDER_BASE_URL)
    scenario_transport = provider_transport or HTTPProviderTransport(
        base_url=resolved.PROVIDER_BASE_URL,
        timeout_seconds=10.0,
    )
    app.include_router(
        build_payments_router(
            settings=resolved,
            session_factory=session_factory,
            provider_transport=transport,
        )
    )
    app.include_router(
        build_payments_v2_router(
            settings=resolved,
            session_factory=session_factory,
            provider_transport=transport,
        )
    )
    app.include_router(build_inbound_router(settings=resolved, session_factory=session_factory))
    app.include_router(build_inbound_psp_router(settings=resolved, session_factory=session_factory))

    @app.exception_handler(RelayPayError)
    async def handle_relaypay_error(_: Request, error: RelayPayError) -> JSONResponse:
        return _error_response(error)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Request validation failed",
                    "details": {
                        "errors": [
                            {"type": item["type"], "loc": item["loc"], "msg": item["msg"]}
                            for item in error.errors()
                        ]
                    },
                }
            },
        )

    @app.exception_handler(HTTPException)
    async def handle_framework_error(_: Request, error: HTTPException) -> JSONResponse:
        """Unknown routes, wrong methods and unreadable bodies, which the framework refuses."""
        code, message = _FRAMEWORK_ERRORS.get(
            error.status_code, ("MALFORMED_REQUEST", "The request could not be read")
        )
        response = _error_response(
            RelayPayError(code=code, message=message, http_status=error.status_code)
        )
        response.headers.update(error.headers or {})  # Allow, on a 405
        return response

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        request_id = safe_request_id(request.headers.get("X-Request-ID"))
        started = time.monotonic()
        # PostgreSQL text cannot hold NUL, so no identifier or cursor containing one can match.
        if "\x00" in request.scope["path"] or "%00" in request.url.query:
            response = _error_response(
                RelayPayError(code="NOT_FOUND", message="Resource not found", http_status=404)
            )
        else:
            try:
                response = await call_next(request)
            except ClientDisconnect:
                # Nobody is left to answer; 499 keeps an abandoned upload out of the 5xx count.
                await record_outcome(request, request_id, started, 499)
                raise
            except Exception:
                logger.exception("unhandled_error request_id=%s", request_id)
                response = _error_response(
                    RelayPayError(
                        code="INTERNAL_ERROR",
                        message="The request failed. Quote its X-Request-ID when reporting it",
                        http_status=500,
                    )
                )
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        response.headers["Server-Timing"] = f"app;dur={(time.monotonic() - started) * 1000:.1f}"
        await record_outcome(request, request_id, started, response.status_code)
        return response

    async def record_outcome(
        request: Request, request_id: str, started: float, status_code: int
    ) -> None:
        elapsed_seconds = time.monotonic() - started
        route = http_route_label(request)
        method = http_method_label(request.method)
        app.state.operations_metrics.observe_http(
            service="api",
            method=request.method,
            route=route,
            status_code=status_code,
            duration_seconds=elapsed_seconds,
        )
        if status_code < 400 and request.method == "POST":
            if route == "/api/v1/payment_intents":
                app.state.operations_metrics.payments.labels("create", "accepted").inc()
            elif route.endswith("/authorize"):
                app.state.operations_metrics.payments.labels("authorize", "accepted").inc()
            elif route.endswith("/capture"):
                app.state.operations_metrics.payments.labels("capture", "accepted").inc()
            elif route.endswith("/refunds"):
                app.state.operations_metrics.payments.labels("refund", "accepted").inc()
        path = request.url.path.rstrip("/")
        probe = path in {"/health/live", "/health/ready", "/metrics"}
        if not probe or status_code >= 500:
            logger.info(
                json.dumps(
                    {
                        "event": "http_request",
                        "requestId": request_id,
                        "method": method,
                        "path": route,
                        "status": status_code,
                        "durationMs": round(elapsed_seconds * 1000, 1),
                    },
                    separators=(",", ":"),
                )
            )
        if not probe and path != PREVIEW_PATH:
            principal = getattr(request.state, "principal", None)
            try:
                await run_in_threadpool(
                    record_request,
                    session_factory,
                    request_id=request_id,
                    organisation_id=principal.organisation_id if principal else None,
                    environment_id=principal.environment_id if principal else None,
                    method=method,
                    route=route,
                    status_code=status_code,
                    duration_ms=round(elapsed_seconds * 1000),
                    retention=resolved.REQUEST_LOG_RETENTION,
                )
            except Exception:
                logger.exception("request_metadata_persistence_failed request_id=%s", request_id)

    def get_session_factory(request: Request) -> sessionmaker[Session]:
        return request.app.state.session_factory  # type: ignore[no-any-return]

    def get_principal(
        request: Request,
        token: Annotated[str | None, Cookie(alias=resolved.SESSION_COOKIE_NAME)] = None,
        authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    ) -> Principal:
        if token is None:
            if authorization is not None and authorization.startswith("Bearer "):
                raise RelayPayError(
                    code="ADMIN_SESSION_REQUIRED",
                    message="This operation requires an administrator session",
                    http_status=403,
                )
            raise RelayPayError(
                code="UNAUTHENTICATED", message="Authentication required", http_status=401
            )
        factory: sessionmaker[Session] = request.app.state.session_factory
        with factory() as session, session.begin():
            principal = authenticate_session(
                session,
                token=token,
                session_secret=resolved.SESSION_SECRET.get_secret_value(),
            )
        request.state.principal = principal
        return principal

    receiver_url = f"{resolved.RECEIVER_BASE_URL.rstrip('/')}/webhooks/relaypay"
    app.include_router(
        build_admin_router(
            settings=resolved,
            session_factory=session_factory,
            provider_transport=scenario_transport,
            fault_controller=scenario_fault_controller
            or HTTPScenarioFaultController(resolved, timeout_seconds=10.0),
            webhook_transport=webhook_transport
            or HTTPWebhookTransport(allowed_url=receiver_url, timeout_seconds=30.0),
            principal_dependency=get_principal,
            dispute_network=HTTPDisputeNetwork(resolved.DISPUTE_NETWORK_BASE_URL),
            communication_network=HTTPCommunicationNetwork(resolved.RECOVERY_NETWORK_BASE_URL),
            recurring_payment_network=HTTPRecurringPaymentNetwork(
                resolved.RECOVERY_NETWORK_BASE_URL
            ),
        )
    )

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "live"}

    @app.get("/health/ready")
    def ready(
        factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    ) -> dict[str, str]:
        try:
            with factory() as session, session.begin():
                session.execute(text("SELECT 1 FROM webhook_deliveries LIMIT 1"))
        except Exception as exc:
            raise RelayPayError(
                code="DEPENDENCY_UNAVAILABLE",
                message="A required dependency is unavailable",
                http_status=503,
                retry_after=5,
            ) from exc
        return {"status": "ready", "database": "available"}

    @app.get("/metrics", include_in_schema=False)
    def metrics() -> Response:
        if not resolved.OBSERVABILITY_ENABLED:
            raise RelayPayError(code="NOT_FOUND", message="Resource not found", http_status=404)
        with session_factory() as session, session.begin():
            refresh_operational_gauges(session, app.state.operations_metrics)
        return Response(
            content=app.state.operations_metrics.render(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    @app.get("/api/v1/payment_intents/{payment_id}/evidence")
    def get_payment_evidence(
        payment_id: str,
        principal: Annotated[Principal, Depends(get_principal)],
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            evidence = payment_evidence(
                session,
                organisation_id=principal.organisation_id,
                payment_public_id=payment_id,
            )
        if evidence is None:
            raise RelayPayError(
                code="NOT_FOUND", message="Payment intent not found", http_status=404
            )
        return evidence

    @app.post("/api/session/login", response_model=SessionResponse)
    def login(payload: LoginRequest, request: Request, response: Response) -> SessionResponse:
        # Uvicorn resolves forwarded addresses only for configured, trusted peers.
        request.app.state.login_limiter.check(request.client.host if request.client else "unknown")
        with session_factory() as session, session.begin():
            issued = issue_session(
                session,
                email=str(payload.email),
                password=payload.password,
                session_secret=resolved.SESSION_SECRET.get_secret_value(),
                csrf_secret=resolved.CSRF_SECRET.get_secret_value(),
                organisation_public_id=payload.organisation_id,
            )
            append_audit(
                session,
                principal=issued.principal,
                action="SESSION_LOGIN",
                target_type="SESSION",
                target_id=str(issued.principal.session_id),
                environment_id=issued.principal.environment_id,
            )
        response.set_cookie(
            key=resolved.SESSION_COOKIE_NAME,
            value=issued.token,
            max_age=8 * 60 * 60,
            expires=issued.expires_at,
            path="/",
            secure=resolved.APP_ENV == "production",
            httponly=True,
            samesite="lax",
        )
        return SessionResponse(
            userId=str(issued.principal.user_id),
            displayName=issued.principal.display_name,
            organisationId=issued.principal.organisation_public_id,
            organisationName=issued.principal.organisation_name,
            organisationRole=issued.principal.membership_role,
            platformRole=issued.principal.platform_role,
            csrfToken=issued.csrf_token,
            expiresAt=issued.expires_at.isoformat(),
        )

    @app.get("/api/session/me", response_model=SessionResponse)
    def me(principal: Annotated[Principal, Depends(get_principal)]) -> SessionResponse:
        return SessionResponse(
            userId=str(principal.user_id),
            displayName=principal.display_name,
            organisationId=principal.organisation_public_id,
            organisationName=principal.organisation_name,
            organisationRole=principal.membership_role,
            platformRole=principal.platform_role,
            csrfToken=current_csrf_token(principal, resolved.CSRF_SECRET.get_secret_value()),
        )

    @app.post("/api/session/logout")
    def logout(
        principal: Annotated[Principal, Depends(get_principal)],
        response: Response,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, bool]:
        with session_factory() as session, session.begin():
            verify_csrf(
                session,
                principal=principal,
                csrf_token=csrf_token,
                csrf_secret=resolved.CSRF_SECRET.get_secret_value(),
            )
            revoke_session(session, principal)
            append_audit(
                session,
                principal=principal,
                action="SESSION_LOGOUT",
                target_type="SESSION",
                target_id=str(principal.session_id),
                environment_id=principal.environment_id,
            )
        response.delete_cookie(
            resolved.SESSION_COOKIE_NAME,
            path="/",
            secure=resolved.APP_ENV == "production",
            httponly=True,
            samesite="lax",
        )
        return {"loggedOut": True}

    @app.post("/api/v1/operations/{operation_id}/retry_lookup")
    def retry_provider_lookup(
        operation_id: str,
        _payload: EmptyCommand,
        principal: Annotated[Principal, Depends(get_principal)],
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> Response:
        with session_factory() as session, session.begin():
            verify_csrf(
                session,
                principal=principal,
                csrf_token=csrf_token,
                csrf_secret=resolved.CSRF_SECRET.get_secret_value(),
            )
        require_operator(principal)
        claim = claim_specific_operation(
            session_factory,
            organisation_id=principal.organisation_id,
            operation_public_id=operation_id,
            require_review=True,
        )
        recover_claim(
            session_factory,
            claim=claim,
            provider_account_id=resolved.PROVIDER_ACCOUNT_ID,
            provider_signing_secret=resolved.PROVIDER_SIGNING_SECRET.get_secret_value(),
            transport=transport,
            actor_type="ADMIN_LOOKUP",
            not_found_grace_seconds=resolved.PROVIDER_NOT_FOUND_GRACE_SECONDS,
            pending_deadline_seconds=resolved.PROVIDER_PENDING_DEADLINE_SECONDS,
        )
        result = read_operation(
            session_factory,
            organisation_id=principal.organisation_id,
            environment_id=claim.environment_id,
            operation_public_id=operation_id,
        )
        return Response(content=result.body, status_code=result.status_code, headers=result.headers)

    document = app.openapi

    def openapi() -> dict[str, Any]:
        """The key is read as optional only so that a missing one gets its own error code."""
        schema = document()
        for operations in schema["paths"].values():
            for operation in operations.values():
                for parameter in operation.get("parameters", []):
                    if parameter["name"] == "Idempotency-Key":
                        parameter["required"] = True
        return schema

    app.openapi = openapi  # type: ignore[method-assign]
    instrument_fastapi(app, resolved, service_name="relaypay-api", engine=engine)
    return app
