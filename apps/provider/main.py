import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Annotated, Literal

import httpx
from fastapi import FastAPI, Header
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from relaypay.body_limit import install_request_body_limit
from relaypay.config import Settings, get_settings
from relaypay.database import build_engine, build_session_factory
from relaypay.errors import RelayPayError
from relaypay.mock_provider.chaos import ChaosSettings, configure_chaos
from relaypay.mock_provider.models import ProviderAccount, ProviderEffect
from relaypay.mock_provider.service import (
    EffectCommand,
    apply_effect,
    configure_fault,
    configure_fee_terms,
    export_statement,
    lookup_effect,
    stream_statement,
)
from relaypay.mock_provider.webhooks import http_webhook_transport, push_webhook_batch
from relaypay.observability.metrics import install_asgi_metrics
from relaypay.observability.telemetry import instrument_fastapi
from relaypay.outbound_tls import outbound_tls_context
from relaypay.signatures import constant_time_equal
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

logger = logging.getLogger(__name__)

# The largest values the BIGINT and INTEGER columns these amounts are stored in can hold.
MAX_BIGINT = 2**63 - 1
MAX_INTEGER = 2**31 - 1


class EffectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    account_id: str = Field(alias="accountId", min_length=1, max_length=64)
    stable_key: str = Field(alias="stableKey", min_length=1, max_length=128)
    operation_kind: Literal["AUTHORIZE", "CAPTURE", "REFUND", "VOID"] = Field(alias="operationKind")
    reference: str = Field(min_length=1, max_length=128)
    amount: int = Field(strict=True, gt=0, le=MAX_BIGINT)
    currency: Literal["INR"]


class FaultRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    account_id: str = Field(alias="accountId", min_length=1, max_length=64)
    stable_key: str = Field(alias="stableKey", min_length=1, max_length=128)
    fault_type: Literal[
        "LOSE_RESPONSE",
        "DECLINE",
        "MALFORMED",
        "UNSIGNED",
        "MISMATCHED",
        "PENDING",
        "SLOW_RESPONSE",
        "UPI_COLLECT",
    ] = Field(alias="faultType")


Bps = Annotated[int, Field(ge=0, le=10_000)]


class ChaosRequest(BaseModel):
    """A seeded chaos profile for one account; ``enabled: false`` removes it."""

    model_config = ConfigDict(extra="forbid", strict=True)

    account_id: str = Field(alias="accountId", min_length=1, max_length=64)
    enabled: bool = True
    seed: int = Field(default=0, ge=0, le=2**62)
    error_before_bps: Bps = Field(default=0, alias="errorBeforeBps")
    error_after_bps: Bps = Field(default=0, alias="errorAfterBps")
    lose_response_bps: Bps = Field(default=0, alias="loseResponseBps")
    slow_bps: Bps = Field(default=0, alias="slowBps")
    slow_ms: int = Field(default=0, ge=0, le=10_000, alias="slowMs")
    pending_bps: Bps = Field(default=0, alias="pendingBps")
    decline_bps: Bps = Field(default=0, alias="declineBps")
    webhook_drop_bps: Bps = Field(default=0, alias="webhookDropBps")
    webhook_duplicate_bps: Bps = Field(default=0, alias="webhookDuplicateBps")
    webhook_max_delay_ms: int = Field(default=0, ge=0, le=600_000, alias="webhookMaxDelayMs")

    def settings(self) -> ChaosSettings | None:
        if not self.enabled:
            return None
        return ChaosSettings(**self.model_dump(exclude={"account_id", "enabled"}, by_alias=False))


class FeeTermsRequest(BaseModel):
    """Fee terms for statement exports; omit all three to clear them."""

    model_config = ConfigDict(extra="forbid", strict=True)

    account_id: str = Field(alias="accountId", min_length=1, max_length=64)
    mdr_bps: int | None = Field(default=None, alias="mdrBps", ge=0, le=10_000)
    fixed_paise: int | None = Field(default=None, alias="fixedPaise", ge=0, le=MAX_INTEGER)
    gst_bps: int | None = Field(default=None, alias="gstBps", ge=0, le=10_000)


class StatementExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: str = Field(alias="accountId", min_length=1, max_length=64)
    source_reference: str = Field(alias="sourceReference", min_length=1, max_length=128)
    period_start: AwareDatetime = Field(alias="periodStart")
    period_end: AwareDatetime = Field(alias="periodEnd")


def _error_response(error: RelayPayError) -> JSONResponse:
    return JSONResponse(
        status_code=error.http_status,
        content={"error": {"code": error.code, "message": error.message}},
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or get_settings()
    engine = build_engine(
        resolved.PROVIDER_DATABASE_URL.get_secret_value(), application_name="relaypay-provider"
    )
    factory = build_session_factory(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        pusher = None
        if resolved.PROVIDER_WEBHOOK_URL is not None:
            pusher = asyncio.create_task(_push_webhooks(factory, resolved))
        yield
        if pusher is not None:
            pusher.cancel()
            with suppress(asyncio.CancelledError):
                await pusher
        engine.dispose()

    app = FastAPI(title="RelayPay Mock Provider", version="2.0.0", lifespan=lifespan)
    # The default cap fits every route: statement exports are large responses to small requests.
    install_request_body_limit(app)

    @app.exception_handler(RelayPayError)
    async def handle_relaypay_error(_, error: RelayPayError):  # type: ignore[no-untyped-def]
        return _error_response(error)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_, error: RequestValidationError):  # type: ignore[no-untyped-def]
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Request validation failed",
                    "details": [
                        {"type": item["type"], "loc": item["loc"], "msg": item["msg"]}
                        for item in error.errors()
                    ],
                }
            },
        )

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "live"}

    @app.post("/v1/effects")
    def mutate(payload: EffectRequest) -> Response:
        result = apply_effect(
            factory,
            command=EffectCommand(
                account_id=payload.account_id,
                stable_key=payload.stable_key,
                operation_kind=payload.operation_kind,
                reference=payload.reference,
                amount=payload.amount,
                currency=payload.currency,
            ),
            signing_secret=resolved.PROVIDER_SIGNING_SECRET.get_secret_value(),
            webhooks=resolved.PROVIDER_WEBHOOK_URL is not None,
        )
        return Response(content=result.body, status_code=result.status_code, headers=result.headers)

    @app.get("/v1/effects/{stable_key}")
    def lookup(stable_key: str, account_id: str) -> Response:
        result = lookup_effect(
            factory,
            account_public_id=account_id,
            stable_key=stable_key,
            signing_secret=resolved.PROVIDER_SIGNING_SECRET.get_secret_value(),
            webhooks=resolved.PROVIDER_WEBHOOK_URL is not None,
        )
        return Response(content=result.body, status_code=result.status_code, headers=result.headers)

    @app.post("/control/faults", status_code=204)
    def fault(
        payload: FaultRequest,
        control_secret: Annotated[str | None, Header(alias="X-Provider-Control")] = None,
    ) -> Response:
        expected = resolved.PROVIDER_CONTROL_SECRET.get_secret_value()
        if control_secret is None or not constant_time_equal(control_secret, expected):
            raise RelayPayError(
                code="UNAUTHENTICATED", message="Authentication required", http_status=401
            )
        configure_fault(
            factory,
            account_public_id=payload.account_id,
            stable_key=payload.stable_key,
            fault_type=payload.fault_type,
        )
        return Response(status_code=204)

    @app.post("/control/chaos", status_code=204)
    def chaos(
        payload: ChaosRequest,
        control_secret: Annotated[str | None, Header(alias="X-Provider-Control")] = None,
    ) -> Response:
        expected = resolved.PROVIDER_CONTROL_SECRET.get_secret_value()
        if control_secret is None or not constant_time_equal(control_secret, expected):
            raise RelayPayError(
                code="UNAUTHENTICATED", message="Authentication required", http_status=401
            )
        configure_chaos(factory, account_public_id=payload.account_id, chaos=payload.settings())
        return Response(status_code=204)

    @app.get("/control/effects/{stable_key}/proof")
    def effect_proof(
        stable_key: str,
        account_id: str,
        control_secret: Annotated[str | None, Header(alias="X-Provider-Control")] = None,
    ) -> dict[str, int | str]:
        expected = resolved.PROVIDER_CONTROL_SECRET.get_secret_value()
        if control_secret is None or not constant_time_equal(control_secret, expected):
            raise RelayPayError(
                code="UNAUTHENTICATED", message="Authentication required", http_status=401
            )
        with factory() as session, session.begin():
            count = session.scalar(
                select(func.count())
                .select_from(ProviderEffect)
                .join(ProviderAccount, ProviderAccount.id == ProviderEffect.provider_account_id)
                .where(
                    ProviderAccount.public_id == account_id,
                    ProviderEffect.stable_key == stable_key,
                )
            )
        return {"stableKey": stable_key, "effectCount": count or 0}

    @app.post("/control/fee-terms", status_code=204)
    def fee_terms(
        payload: FeeTermsRequest,
        control_secret: Annotated[str | None, Header(alias="X-Provider-Control")] = None,
    ) -> None:
        expected = resolved.PROVIDER_CONTROL_SECRET.get_secret_value()
        if control_secret is None or not constant_time_equal(control_secret, expected):
            raise RelayPayError(
                code="UNAUTHENTICATED", message="Authentication required", http_status=401
            )
        configure_fee_terms(
            factory,
            account_public_id=payload.account_id,
            mdr_bps=payload.mdr_bps,
            fixed_paise=payload.fixed_paise,
            gst_bps=payload.gst_bps,
        )

    @app.post("/control/statements")
    def statement_export(
        payload: StatementExportRequest,
        control_secret: Annotated[str | None, Header(alias="X-Provider-Control")] = None,
    ) -> Response:
        expected = resolved.PROVIDER_CONTROL_SECRET.get_secret_value()
        if control_secret is None or not constant_time_equal(control_secret, expected):
            raise RelayPayError(
                code="UNAUTHENTICATED", message="Authentication required", http_status=401
            )
        result = export_statement(
            factory,
            account_public_id=payload.account_id,
            source_reference=payload.source_reference,
            period_start=payload.period_start,
            period_end=payload.period_end,
        )
        return Response(
            content=result.body,
            media_type="application/json",
            headers={
                "X-Statement-Id": result.public_id,
                "X-Statement-SHA256": result.sha256,
                "X-Statement-Item-Count": str(result.item_count),
            },
        )

    @app.post("/control/statements/stream")
    def statement_stream(
        payload: StatementExportRequest,
        control_secret: Annotated[str | None, Header(alias="X-Provider-Control")] = None,
    ) -> StreamingResponse:
        expected = resolved.PROVIDER_CONTROL_SECRET.get_secret_value()
        if control_secret is None or not constant_time_equal(control_secret, expected):
            raise RelayPayError(
                code="UNAUTHENTICATED", message="Authentication required", http_status=401
            )
        return StreamingResponse(
            stream_statement(
                factory,
                account_public_id=payload.account_id,
                period_start=payload.period_start,
                period_end=payload.period_end,
            ),
            media_type="application/x-ndjson",
        )

    install_asgi_metrics(app, resolved, service="provider")
    instrument_fastapi(app, resolved, service_name="relaypay-provider", engine=engine)
    return app


async def _push_webhooks(factory: sessionmaker[Session], settings: Settings) -> None:
    """Deliver due webhooks until cancelled; a failed round is logged and retried."""
    url = settings.PROVIDER_WEBHOOK_URL
    if url is None:
        return
    secret = settings.PROVIDER_WEBHOOK_SECRET.get_secret_value()
    with httpx.Client(timeout=5.0, verify=outbound_tls_context()) as client:
        transport = http_webhook_transport(client)
        while True:
            try:
                await asyncio.to_thread(
                    push_webhook_batch, factory, url=url, secret=secret, transport=transport
                )
            except Exception:  # the push is best effort; RelayPay's polling is the guarantee
                logger.exception("provider_webhook_push_failed")
            await asyncio.sleep(settings.PROVIDER_WEBHOOK_PUSH_SECONDS)
