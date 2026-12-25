import hashlib
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, Field, model_validator
from relaypay.agent_runtime.contracts import StructuredModelProvider
from relaypay.agent_runtime.models import ApprovalRequest
from relaypay.agent_runtime.workflows import (
    decide_approval,
    list_runs,
    read_run,
    resolve_admin_scope,
)
from relaypay.analytics.service import portfolio_analytics, refresh_portfolio_metrics
from relaypay.config import Settings
from relaypay.connectors.adapters import (
    BankConnectorAdapter,
    CommerceConnectorAdapter,
    PaymentConnectorAdapter,
)
from relaypay.connectors.protocols import ConnectorAdapter
from relaypay.connectors.service import (
    activate_connector_version,
    connector_kind_of_version,
    create_connector_version,
    verify_connector_version,
)
from relaypay.contracts import EmptyCommand, StrictRequest
from relaypay.demo_scenarios.service import (
    ScenarioFaultController,
    read_scenario_run,
    run_lost_capture_scenario,
)
from relaypay.disputes.evidence import draft_from_allowlisted_evidence
from relaypay.disputes.models import DisputePackageVersion
from relaypay.disputes.network import DeterministicDisputeNetwork
from relaypay.disputes.service import (
    DisputeNetwork,
    StructuredDisputeDraft,
    create_draft,
    freeze_draft,
    latest_draft_for_admin,
    list_cases,
    lock_case_for_approval,
    mark_package_approved,
    read_case,
    read_package_for_admin,
    submit_approved_package,
)
from relaypay.errors import RelayPayError, not_found
from relaypay.event_delivery.admin import read_delivery, replay_delivery
from relaypay.event_delivery.delivery import WebhookTransport
from relaypay.fees.service import create_fee_schedule_version
from relaypay.idempotency import build_fingerprint, canonical_json_bytes
from relaypay.identity.admin_commands import run_admin_command
from relaypay.identity.security import APIKeyScope, Principal, verify_csrf
from relaypay.identity.service import (
    activate_api_key_version,
    append_audit,
    create_api_key,
    list_environments,
    list_memberships,
    provision_organisation,
    require_organisation_admin,
    revoke_api_key,
    rotate_api_key,
    set_api_key_scopes,
    set_membership,
)
from relaypay.ledger.models import Journal
from relaypay.merchant_balances.models import (
    MerchantAccount,
)
from relaypay.merchant_balances.service import (
    create_admin_merchant_account,
    list_admin_merchant_accounts,
    list_balance_transactions,
    read_admin_balances,
    run_settlement,
)
from relaypay.observability.metrics import operations_metrics
from relaypay.operations.service import get_journal_detail, list_operations_resource
from relaypay.pagination import derive_cursor_secret
from relaypay.payments.service import MAX_PAYMENT_AMOUNT
from relaypay.payouts.service import (
    create_beneficiary,
    create_payout,
    create_retry,
    list_beneficiaries,
    list_payouts,
)
from relaypay.provider_operations.service import ProviderTransport
from relaypay.reconciliation.models import (
    ReconciliationMismatch,
    ReconciliationRun,
    StatementImport,
)
from relaypay.reconciliation.scale import StreamedStatementHasher, import_streamed_statement
from relaypay.reconciliation.service import (
    MAX_STATEMENT_BYTES,
    acknowledge_mismatch,
    import_statement,
    journal_public_ids,
    list_mismatches,
    list_reconciliation_runs,
    manual_import_environment,
    read_mismatch,
    read_reconciliation_run,
    refresh_mismatch_evidence,
    resolve_mismatch,
    retry_reconciliation_run,
)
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
from relaypay.settlement_intelligence.models import (
    SettlementForecast,
    SettlementForecastItem,
    SettlementPolicy,
    SettlementQuestion,
)
from relaypay.settlement_intelligence.provider import SettlementFakeProvider
from relaypay.settlement_intelligence.service import (
    answer_question,
    create_policy,
    policy_window,
    record_pre_cutoff_forecast,
)
from relaypay.settlement_intelligence.windows import PolicyWindow, format_inr
from relaypay.subscriptions.execution import (
    CommunicationNetwork,
    RecurringPaymentNetwork,
    execute_message_action,
    execute_payment_action,
)
from relaypay.subscriptions.intake import (
    RecurringPaymentFailedEnvelope,
    consume_recurring_payment_failed,
)
from relaypay.subscriptions.models import (
    RecoveryCase,
    ScheduledRecoveryAction,
    Subscription,
    SubscriptionInvoice,
)
from relaypay.subscriptions.network import (
    DeterministicCommunicationNetwork,
    DeterministicRecurringPaymentNetwork,
)
from relaypay.subscriptions.service import (
    create_invoice,
    create_subscription,
    list_recovery_cases,
    read_recovery_case,
    record_opt_out,
)
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from apps.api.routes.seller_reconciliation import PREVIEW_ROUTE, build_preview_response


class ScenarioCreate(StrictRequest):
    scenario_type: Literal["LOST_CAPTURE_RESPONSE"] = Field(alias="scenarioType")


class APIKeyCreate(StrictRequest):
    name: str = Field(min_length=1, max_length=128)
    scopes: list[APIKeyScope] = Field(min_length=1, max_length=32)


class OrganisationCreate(StrictRequest):
    name: str = Field(min_length=1, max_length=128)


class MembershipUpdate(StrictRequest):
    email: str = Field(min_length=3, max_length=320)
    role: Literal["ORGANISATION_ADMIN", "DEVELOPER", "VIEWER", "OPERATIONS_ANALYST", "APPROVER"]
    status: Literal["ACTIVE", "DISABLED"] = "ACTIVE"


class APIKeyScopesUpdate(StrictRequest):
    scopes: list[APIKeyScope] = Field(min_length=1, max_length=32)


class MismatchNote(StrictRequest):
    note: str = Field(min_length=1, max_length=1000)


class MismatchResolution(StrictRequest):
    note: str = Field(min_length=1, max_length=1000)
    compensating_journal_id: str | None = Field(
        default=None, alias="compensatingJournalId", min_length=1, max_length=64
    )


class MerchantAccountCreate(StrictRequest):
    reference: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)


class BeneficiaryCreate(StrictRequest):
    reference: str = Field(min_length=1, max_length=128)
    display_name: str = Field(alias="displayName", min_length=1, max_length=128)
    bank_account_reference: str = Field(alias="bankAccountReference", min_length=1, max_length=128)


class PayoutCreate(StrictRequest):
    merchant_account_id: str = Field(alias="merchantAccountId", min_length=1, max_length=64)
    beneficiary_id: str = Field(alias="beneficiaryId", min_length=1, max_length=64)
    amount: int = Field(strict=True, gt=0)
    currency: Literal["INR"]


class ConnectorVersionCreate(StrictRequest):
    reference: str = Field(min_length=1, max_length=128)
    kind: Literal["PAYMENT", "BANK", "COMMERCE"]
    base_url: str = Field(alias="baseUrl", min_length=1, max_length=512)
    capabilities: list[str] = Field(min_length=1, max_length=16)
    timeout_ms: int = Field(alias="timeoutMs", ge=100, le=30000)
    credential_name: str = Field(
        default="api_secret", alias="credentialName", min_length=1, max_length=64
    )


class ConnectorVerify(StrictRequest):
    kind: Literal["PAYMENT", "BANK", "COMMERCE"]


class ApprovalDecisionCreate(StrictRequest):
    decision: Literal["APPROVED", "REJECTED"]
    note: str | None = Field(default=None, max_length=1000)


class SubscriptionConsent(StrictRequest):
    channels: list[Literal["EMAIL", "WHATSAPP", "IN_APP"]] = Field(max_length=3)
    display_name: str = Field(alias="displayName", min_length=1, max_length=128)


class SubscriptionCreate(StrictRequest):
    customer_id: str = Field(alias="customerId", pattern=r"^cus_[0-9a-f]{32}$")
    external_id: str = Field(alias="externalId", min_length=1, max_length=128)
    plan_reference: str = Field(alias="planReference", min_length=1, max_length=128)
    amount: int = Field(gt=0, le=MAX_PAYMENT_AMOUNT)
    consent: SubscriptionConsent


class SubscriptionInvoiceCreate(StrictRequest):
    external_id: str = Field(alias="externalId", min_length=1, max_length=128)
    # Strict mode refuses JSON strings here, which would refuse every request.
    due_at: AwareDatetime = Field(alias="dueAt", strict=False)


class RecurringFailureCreate(StrictRequest):
    subscription_id: str = Field(alias="subscriptionId", pattern=r"^sub_[0-9a-f]{32}$")
    provider_attempt_id: str = Field(alias="providerAttemptId", min_length=1, max_length=128)
    provider_code: str = Field(alias="providerCode", min_length=1, max_length=64)
    # A success is accepted only to resolve an attempt first reported as TRANSPORT_UNKNOWN.
    outcome: Literal["VERIFIED_FAILED", "VERIFIED_SUCCEEDED", "TRANSPORT_UNKNOWN"]
    evidence: dict[str, object]


class RecoveryOptOutCreate(StrictRequest):
    source_event_id: str = Field(alias="sourceEventId", pattern=r"^bev_[0-9a-f]{32}$")
    channel: Literal["ALL", "EMAIL", "WHATSAPP", "IN_APP"] = "ALL"


IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255)]


class SettlementPolicyCreate(StrictRequest):
    merchant_account_id: str = Field(alias="merchantAccountId", min_length=1, max_length=64)
    timezone: str = Field(min_length=1, max_length=64)
    cutoff_hour: int = Field(alias="cutoffHour", ge=0, le=23)
    cutoff_minute: int = Field(alias="cutoffMinute", ge=0, le=59)
    settlement_delay_days: int = Field(alias="settlementDelayDays", ge=0, le=2)
    weekend_handling: Literal["INCLUDE", "SKIP"] = Field(alias="weekendHandling")


MAX_FEE_PAISE = 10_000_000  # INR 1 lakh, far above any per-payment platform fee


class FeeScheduleCreate(StrictRequest):
    """The platform fee on captures from now on, or from ``effectiveFrom``."""

    mdr_bps: int = Field(alias="mdrBps", ge=0, le=10_000)
    fixed_paise: int = Field(alias="fixedPaise", ge=0, le=MAX_FEE_PAISE, default=0)
    gst_bps: int = Field(alias="gstBps", ge=0, le=10_000, default=1_800)
    min_fee_paise: int | None = Field(alias="minFeePaise", ge=0, le=MAX_FEE_PAISE, default=None)
    max_fee_paise: int | None = Field(alias="maxFeePaise", ge=0, le=MAX_FEE_PAISE, default=None)
    effective_from: AwareDatetime | None = Field(alias="effectiveFrom", strict=False, default=None)

    @model_validator(mode="after")
    def _bounds_are_ordered(self) -> "FeeScheduleCreate":
        if (
            self.min_fee_paise is not None
            and self.max_fee_paise is not None
            and self.min_fee_paise > self.max_fee_paise
        ):
            raise ValueError("minFeePaise must not exceed maxFeePaise")
        return self


class SettlementQuestionCreate(StrictRequest):
    question: str = Field(min_length=1, max_length=2000)
    merchant_account_id: str | None = Field(
        default=None, alias="merchantAccountId", min_length=1, max_length=64
    )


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


class StreamedStatementImport(BaseModel):
    """What the streamed statement import answers, on creation and on replay."""

    id: str
    run_id: str = Field(alias="runId")
    run_status: str = Field(alias="runStatus")
    algorithm_version: int = Field(alias="algorithmVersion")
    sha256: str


# A streamed statement is hashed and spooled to disk in pieces of at least this size.
SPOOL_CHUNK_BYTES = 1024 * 1024


def _mismatch_view(
    item: ReconciliationMismatch, journals: dict[uuid.UUID, str]
) -> dict[str, object]:
    linked = item.compensating_journal_id
    return {
        "id": item.public_id,
        "type": item.mismatch_type,
        "status": item.workflow_status,
        "createdAt": item.created_at.isoformat(),
        "acknowledgementNote": item.acknowledgement_note,
        "resolutionNote": item.resolution_note,
        "resolvedAt": item.resolved_at.isoformat() if item.resolved_at else None,
        "compensatingJournalId": journals.get(linked) if linked else None,
    }


def _reconciliation_run_view(
    run: ReconciliationRun, statement: StatementImport, total_items: int
) -> dict[str, object]:
    # Algorithm 1 runs completed before it stored its counts have none to report.
    uncounted = run.status == "COMPLETED" and run.progress_ordinal < total_items
    return {
        "id": run.public_id,
        "status": run.status,
        "algorithmVersion": run.algorithm_version,
        "statementImportId": statement.public_id,
        "provider": statement.provider,
        "sourceReference": statement.source_reference,
        "sourceFormat": statement.source_format,
        "periodStart": statement.period_start.isoformat(),
        "periodEnd": statement.period_end.isoformat(),
        "itemsProcessed": total_items if uncounted else run.progress_ordinal,
        "itemsTotal": total_items,
        "matchedCount": None if uncounted else run.matched_count,
        "mismatchCount": None if uncounted else run.mismatch_count,
        "errorCode": run.safe_error_code,
        "createdAt": run.created_at.isoformat(),
        "startedAt": run.started_at.isoformat() if run.started_at else None,
        "completedAt": run.completed_at.isoformat() if run.completed_at else None,
    }


def build_admin_router(
    *,
    settings: Settings,
    session_factory: sessionmaker[Session],
    provider_transport: ProviderTransport,
    fault_controller: ScenarioFaultController,
    webhook_transport: WebhookTransport,
    principal_dependency: Callable[..., Principal],
    dispute_network: DisputeNetwork | None = None,
    communication_network: CommunicationNetwork | None = None,
    recurring_payment_network: RecurringPaymentNetwork | None = None,
    settlement_model_provider: StructuredModelProvider | None = None,
    risk_findings_provider: StructuredModelProvider | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["admin"])
    PrincipalDep = Annotated[Principal, Depends(principal_dependency)]
    resolved_dispute_network = dispute_network or DeterministicDisputeNetwork()
    resolved_communication_network = communication_network or DeterministicCommunicationNetwork()
    resolved_recurring_payment_network = (
        recurring_payment_network or DeterministicRecurringPaymentNetwork()
    )

    resolved_settlement_provider = settlement_model_provider or SettlementFakeProvider()

    from relaypay.agent_runtime.contracts import ModelRequest, ModelResult
    from relaypay.risk_review.findings import ModelFindings as _ModelFindings
    from relaypay.risk_review.findings import deterministic_findings

    class RiskFindingsFakeProvider:
        name = "fake"

        def generate_structured(self, request: ModelRequest) -> ModelResult:
            if request.schema is not _ModelFindings:
                from relaypay.agent_runtime.contracts import TerminalModelError

                raise TerminalModelError("unsupported risk findings schema")
            output = deterministic_findings_from_prompt(request.prompt)
            request_bytes = canonical_json_bytes(
                {"model": request.model_id, "prompt": request.prompt}
            )
            response_bytes = canonical_json_bytes(output.model_dump(mode="json"))
            return ModelResult(
                output=output,
                provider=self.name,
                model_id=request.model_id,
                request_bytes=request_bytes,
                response_bytes=response_bytes,
                latency_ms=0,
                input_tokens=max(1, len(request.prompt) // 4),
                output_tokens=max(1, len(response_bytes) // 4),
                finish_status="STOP",
            )

    def deterministic_findings_from_prompt(prompt: str) -> _ModelFindings:
        # The prompt embeds the delimited snapshot JSON; extract it deterministically.
        marker = "<relaypay-untrusted-evidence>\n"
        start = prompt.index(marker) + len(marker)
        end = prompt.index("\n</relaypay-untrusted-evidence>", start)
        import json as _json

        snapshot = _json.loads(prompt[start:end])
        return deterministic_findings(snapshot)

    resolved_risk_provider = risk_findings_provider or RiskFindingsFakeProvider()
    operations_metrics_instance = operations_metrics()

    def run_once(
        principal: Principal,
        environment_id: str,
        idempotency_key: str,
        route: str,
        path_params: dict[str, str],
        body: BaseModel,
        command: Callable[[Session, uuid.UUID, uuid.UUID], dict[str, object]],
    ) -> Response:
        """Answer a command, and every repeat of its key, with the same stored bytes."""
        answer, repeated = run_admin_command(
            session_factory,
            scope=lambda session: resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="workflows:write",
            ),
            idempotency_key=idempotency_key,
            key_pepper=settings.IDEMPOTENCY_KEY_PEPPER.get_secret_value(),
            fingerprint=build_fingerprint(
                api_version="admin-v1",
                method="POST",
                route_template=f"/environments/{{environment_id}}{route}",
                path_params={"environment_id": environment_id, **path_params},
                body=body,
            ),
            command=command,
        )
        return Response(
            content=answer,
            status_code=201,
            media_type="application/json",
            headers={"Idempotency-Replayed": "true"} if repeated else None,
        )

    def require_csrf(principal: Principal, csrf_token: str | None) -> None:
        with session_factory() as session, session.begin():
            verify_csrf(
                session,
                principal=principal,
                csrf_token=csrf_token,
                csrf_secret=settings.CSRF_SECRET.get_secret_value(),
            )

    @router.get("/admin/v1/environments")
    def get_environments(principal: PrincipalDep) -> list[dict[str, str]]:
        with session_factory() as session, session.begin():
            return [
                {
                    "id": item.public_id,
                    "name": item.name,
                    "type": item.environment_type,
                    "status": item.status,
                }
                for item in list_environments(session, principal)
            ]

    @router.get("/admin/v1/environments/{environment_id}/operations/{resource}")
    def get_operations_resource(
        environment_id: str,
        resource: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        after: str | None = None,
        status: Annotated[str | None, Query(max_length=32)] = None,
    ) -> JSONResponse:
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
            )
        return JSONResponse(content={"data": page.data, "nextCursor": page.next_cursor})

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

    @router.get("/admin/v1/environments/{environment_id}/merchant-accounts")
    def get_merchant_accounts(
        environment_id: str, principal: PrincipalDep
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            return [
                {
                    "id": item.public_id,
                    "reference": item.reference,
                    "name": item.name,
                    "currency": item.currency,
                    "isDefault": item.is_default,
                    "status": item.status,
                }
                for item in list_admin_merchant_accounts(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                )
            ]

    @router.post("/admin/v1/environments/{environment_id}/merchant-accounts", status_code=201)
    def post_merchant_account(
        environment_id: str,
        payload: MerchantAccountCreate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            item = create_admin_merchant_account(
                session,
                principal=principal,
                environment_public_id=environment_id,
                reference=payload.reference,
                name=payload.name,
            )
            return {
                "id": item.public_id,
                "reference": item.reference,
                "name": item.name,
                "currency": item.currency,
                "isDefault": item.is_default,
                "status": item.status,
            }

    @router.get(
        "/admin/v1/environments/{environment_id}/merchant-accounts/{merchant_account_id}/balances"
    )
    def get_merchant_account_balances(
        environment_id: str,
        merchant_account_id: str,
        principal: PrincipalDep,
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            merchant, balances = read_admin_balances(
                session,
                principal=principal,
                environment_public_id=environment_id,
                merchant_public_id=merchant_account_id,
            )
            return {
                "merchantAccountId": merchant.public_id,
                "currency": merchant.currency,
                "pending": balances.pending,
                "available": balances.available,
                "reserved": balances.reserved,
                "receivable": balances.receivable,
                "payoutEligible": balances.payout_eligible,
            }

    @router.get(
        "/admin/v1/environments/{environment_id}/merchant-accounts/"
        "{merchant_account_id}/balance-transactions"
    )
    def get_merchant_account_balance_transactions(
        environment_id: str,
        merchant_account_id: str,
        principal: PrincipalDep,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            items = list_balance_transactions(
                session,
                principal=principal,
                environment_public_id=environment_id,
                merchant_public_id=merchant_account_id,
            )
            journal_ids = dict(
                session.execute(
                    select(Journal.id, Journal.public_id).where(
                        Journal.id.in_([item.journal_id for item in items])
                    )
                )
                .tuples()
                .all()
            )
            return [
                {
                    "id": item.public_id,
                    "journalId": journal_ids[item.journal_id],
                    "type": item.transaction_type,
                    "pendingDelta": item.pending_delta,
                    "availableDelta": item.available_delta,
                    "receivableDelta": item.receivable_delta,
                    "payoutClearingDelta": item.payout_clearing_delta,
                    "currency": item.currency,
                    "createdAt": item.created_at.isoformat(),
                }
                for item in items
            ]

    @router.post(
        "/admin/v1/environments/{environment_id}/merchant-accounts/"
        "{merchant_account_id}/fee-schedules",
        status_code=201,
    )
    def post_fee_schedule(
        environment_id: str,
        merchant_account_id: str,
        payload: FeeScheduleCreate,
        principal: PrincipalDep,
        idempotency_key: IdempotencyKey,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> Response:
        """Append the account's next fee version. Versions are never edited or removed."""
        require_csrf(principal, csrf_token)
        require_organisation_admin(principal)

        def append_version(
            session: Session, organisation_id: uuid.UUID, resolved_environment_id: uuid.UUID
        ) -> dict[str, object]:
            now = datetime.now(UTC)
            starts = payload.effective_from or now
            if starts < now:
                raise RelayPayError(
                    code="FEE_SCHEDULE_IN_THE_PAST",
                    message="A fee schedule cannot start before it is created",
                    http_status=422,
                )
            account = _resolve_settlement_account(
                session, organisation_id, resolved_environment_id, merchant_account_id
            )
            version = create_fee_schedule_version(
                session,
                merchant_account_id=account.id,
                effective_from=starts,
                mdr_bps=payload.mdr_bps,
                fixed_paise=payload.fixed_paise,
                gst_bps=payload.gst_bps,
                min_fee_paise=payload.min_fee_paise,
                max_fee_paise=payload.max_fee_paise,
            )
            append_audit(
                session,
                principal=principal,
                environment_id=resolved_environment_id,
                action="FEE_SCHEDULE_CREATED",
                target_type="FEE_SCHEDULE",
                target_id=version.public_id,
                details={"merchantAccountId": account.public_id, "version": version.version},
            )
            return {
                "id": version.public_id,
                "merchantAccountId": account.public_id,
                "version": version.version,
                "effectiveFrom": version.effective_from.isoformat(),
                "mdrBps": version.mdr_bps,
                "fixedPaise": version.fixed_paise,
                "gstBps": version.gst_bps,
                "minFeePaise": version.min_fee_paise,
                "maxFeePaise": version.max_fee_paise,
                "refundFeePolicy": version.refund_fee_policy,
            }

        return run_once(
            principal,
            environment_id,
            idempotency_key,
            "/merchant-accounts/{merchant_account_id}/fee-schedules",
            {"merchant_account_id": merchant_account_id},
            payload,
            append_version,
        )

    @router.post(
        "/admin/v1/environments/{environment_id}/merchant-accounts/"
        "{merchant_account_id}/settlements"
    )
    def post_merchant_account_settlement(
        environment_id: str,
        merchant_account_id: str,
        payload: EmptyCommand,
        principal: PrincipalDep,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1)],
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> Response:
        require_csrf(principal, csrf_token)
        fingerprint = build_fingerprint(
            api_version="admin-v1",
            method="POST",
            route_template=(
                "/environments/{environment_id}/merchant-accounts/{merchant_account_id}/settlements"
            ),
            path_params={
                "environment_id": environment_id,
                "merchant_account_id": merchant_account_id,
            },
            body=payload,
        )
        result = run_settlement(
            session_factory,
            principal=principal,
            environment_public_id=environment_id,
            merchant_public_id=merchant_account_id,
            idempotency_key=idempotency_key,
            fingerprint=fingerprint,
            key_pepper=settings.IDEMPOTENCY_KEY_PEPPER.get_secret_value(),
        )
        headers = {"Content-Type": "application/json"}
        if result.replayed:
            headers["Idempotency-Replayed"] = "true"
        return Response(content=result.body, status_code=result.status_code, headers=headers)

    @router.get("/admin/v1/environments/{environment_id}/beneficiaries")
    def get_beneficiaries(environment_id: str, principal: PrincipalDep) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            return [
                {
                    "id": item.public_id,
                    "reference": item.reference,
                    "displayName": item.display_name,
                    "bankAccountReference": item.bank_account_reference,
                    "currency": item.currency,
                    "status": item.status,
                }
                for item in list_beneficiaries(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                )
            ]

    @router.post("/admin/v1/environments/{environment_id}/beneficiaries", status_code=201)
    def post_beneficiary(
        environment_id: str,
        payload: BeneficiaryCreate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            item = create_beneficiary(
                session,
                principal=principal,
                environment_public_id=environment_id,
                reference=payload.reference,
                display_name=payload.display_name,
                bank_account_reference=payload.bank_account_reference,
            )
            return {
                "id": item.public_id,
                "reference": item.reference,
                "displayName": item.display_name,
                "bankAccountReference": item.bank_account_reference,
                "currency": item.currency,
                "status": item.status,
            }

    @router.get("/admin/v1/environments/{environment_id}/payouts")
    def get_payouts(environment_id: str, principal: PrincipalDep) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            return [
                {
                    "id": item.public_id,
                    "amount": item.amount,
                    "currency": item.currency,
                    "status": item.status,
                    "failureCode": item.failure_code,
                    "reviewReason": item.review_reason,
                }
                for item in list_payouts(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                )
            ]

    @router.post("/admin/v1/environments/{environment_id}/payouts")
    def post_payout(
        environment_id: str,
        payload: PayoutCreate,
        principal: PrincipalDep,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1)],
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> Response:
        require_csrf(principal, csrf_token)
        fingerprint = build_fingerprint(
            api_version="admin-v1",
            method="POST",
            route_template="/environments/{environment_id}/payouts",
            path_params={"environment_id": environment_id},
            body=payload,
        )
        result = create_payout(
            session_factory,
            principal=principal,
            environment_public_id=environment_id,
            merchant_public_id=payload.merchant_account_id,
            beneficiary_public_id=payload.beneficiary_id,
            amount=payload.amount,
            idempotency_key=idempotency_key,
            fingerprint=fingerprint,
            key_pepper=settings.IDEMPOTENCY_KEY_PEPPER.get_secret_value(),
        )
        headers = {"Content-Type": "application/json"}
        if result.replayed:
            headers["Idempotency-Replayed"] = "true"
        return Response(content=result.body, status_code=result.status_code, headers=headers)

    @router.post("/admin/v1/environments/{environment_id}/payouts/{payout_id}/attempts")
    def post_payout_retry(
        environment_id: str,
        payout_id: str,
        payload: EmptyCommand,
        principal: PrincipalDep,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1)],
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> Response:
        require_csrf(principal, csrf_token)
        fingerprint = build_fingerprint(
            api_version="admin-v1",
            method="POST",
            route_template="/environments/{environment_id}/payouts/{payout_id}/attempts",
            path_params={"environment_id": environment_id, "payout_id": payout_id},
            body=payload,
        )
        result = create_retry(
            session_factory,
            principal=principal,
            environment_public_id=environment_id,
            payout_public_id=payout_id,
            idempotency_key=idempotency_key,
            fingerprint=fingerprint,
            key_pepper=settings.IDEMPOTENCY_KEY_PEPPER.get_secret_value(),
        )
        headers = {"Content-Type": "application/json"}
        if result.replayed:
            headers["Idempotency-Replayed"] = "true"
        return Response(content=result.body, status_code=result.status_code, headers=headers)

    @router.post("/admin/v1/organisations", status_code=201)
    def post_organisation(
        payload: OrganisationCreate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, str]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            organisation = provision_organisation(session, principal=principal, name=payload.name)
            return {"id": organisation.public_id, "name": organisation.name}

    @router.get("/admin/v1/memberships")
    def get_memberships(principal: PrincipalDep) -> list[dict[str, str]]:
        with session_factory() as session, session.begin():
            return [
                {
                    "userId": str(user.id),
                    "email": user.email_normalized,
                    "displayName": user.display_name,
                    "role": membership.role,
                    "status": membership.status,
                }
                for membership, user in list_memberships(session, principal)
            ]

    @router.put("/admin/v1/memberships")
    def put_membership(
        payload: MembershipUpdate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, str]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            membership = set_membership(
                session,
                principal=principal,
                email=payload.email,
                role=payload.role,
                status=payload.status,
            )
            return {
                "userId": str(membership.user_id),
                "role": membership.role,
                "status": membership.status,
            }

    @router.post("/admin/v1/environments/{environment_id}/api-keys", status_code=201)
    def post_api_key(
        environment_id: str,
        payload: APIKeyCreate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            key, version, issued = create_api_key(
                session,
                principal=principal,
                environment_public_id=environment_id,
                name=payload.name,
                scopes=list(payload.scopes),
                pepper=settings.API_KEY_PEPPER.get_secret_value(),
            )
            return {
                "id": key.public_id,
                "version": version.version,
                "secret": issued.plaintext,
                "status": version.status,
            }

    @router.post(PREVIEW_ROUTE, include_in_schema=False)
    async def post_reconciliation_preview(
        request: Request,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> JSONResponse:
        await run_in_threadpool(require_csrf, principal, csrf_token)
        return await build_preview_response(request)

    @router.post(
        "/admin/v1/environments/{environment_id}/statement-imports",
        responses={201: {"description": "Statement imported; 200 means it already was"}},
    )
    async def post_statement_import(
        environment_id: str,
        principal: PrincipalDep,
        provider: Annotated[Literal["PAYMENT_PROVIDER"], Form()],
        source_reference: Annotated[
            str, Form(alias="sourceReference", min_length=1, max_length=128)
        ],
        source_format: Annotated[Literal["CSV", "JSON"], Form(alias="sourceFormat")],
        period_start: Annotated[AwareDatetime, Form(alias="periodStart")],
        period_end: Annotated[AwareDatetime, Form(alias="periodEnd")],
        statement: Annotated[UploadFile, File()],
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> JSONResponse:
        await run_in_threadpool(require_csrf, principal, csrf_token)
        raw_bytes = await statement.read(MAX_STATEMENT_BYTES + 1)

        def load() -> tuple[dict[str, str], bool]:
            with session_factory() as session, session.begin():
                result = import_statement(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                    provider=provider,
                    source_reference=source_reference,
                    source_format=source_format,
                    period_start=period_start,
                    period_end=period_end,
                    raw_bytes=raw_bytes,
                )
                return (
                    {
                        "id": result.statement_import.public_id,
                        "runId": result.reconciliation_run.public_id,
                        "runStatus": result.reconciliation_run.status,
                        "sha256": result.statement_import.raw_sha256.hex(),
                    },
                    result.created,
                )

        # The import can wait on an advisory lock, so it must not run on the event loop.
        body, created = await run_in_threadpool(load)
        return JSONResponse(status_code=201 if created else 200, content=body)

    @router.post(
        "/admin/v1/environments/{environment_id}/statement-imports/stream",
        status_code=201,
        responses={
            200: {
                "model": StreamedStatementImport,
                "description": "The same source reference and bytes were already imported",
            },
            201: {"model": StreamedStatementImport, "description": "Statement imported"},
        },
        # The handler reads the raw stream itself, so FastAPI cannot infer the body.
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"text/csv": {"schema": {"type": "string", "format": "binary"}}},
            }
        },
    )
    async def post_streamed_statement_import(
        request: Request,
        environment_id: str,
        principal: PrincipalDep,
        source_reference: Annotated[
            str, Query(alias="sourceReference", min_length=1, max_length=128)
        ],
        period_start: Annotated[AwareDatetime, Query(alias="periodStart")],
        period_end: Annotated[AwareDatetime, Query(alias="periodEnd")],
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> JSONResponse:
        """Import a CSV statement of any size: the body is streamed, never held in memory."""

        def authorize() -> None:
            require_csrf(principal, csrf_token)
            with session_factory() as session, session.begin():
                manual_import_environment(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                    source_reference=source_reference,
                )

        # Refuse everything the import would refuse anyway before reading the body: the stream can
        # be up to 512 MiB, so a caller without import authority over this environment must not be
        # able to make the API spool it to disk first. The import repeats these checks.
        await run_in_threadpool(authorize)
        with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as spool:
            sink = StreamedStatementHasher(spool)
            pending = bytearray()
            async for block in request.stream():
                pending += block
                if len(pending) >= SPOOL_CHUNK_BYTES:
                    # Hashing and disk writes block, so they run off the event loop.
                    await run_in_threadpool(sink.write, bytes(pending))
                    pending.clear()

            def load() -> tuple[dict[str, object], bool]:
                sink.write(bytes(pending))
                digest = sink.finish()
                with session_factory() as session, session.begin():
                    result = import_streamed_statement(
                        session,
                        principal=principal,
                        environment_public_id=environment_id,
                        provider="PAYMENT_PROVIDER",
                        source_reference=source_reference,
                        period_start=period_start,
                        period_end=period_end,
                        body=spool,
                        sha256=digest,
                    )
                    return (
                        {
                            "id": result.statement_import.public_id,
                            "runId": result.reconciliation_run.public_id,
                            "runStatus": result.reconciliation_run.status,
                            "algorithmVersion": result.reconciliation_run.algorithm_version,
                            "sha256": result.statement_import.raw_sha256.hex(),
                        },
                        result.created,
                    )

            body, created = await run_in_threadpool(load)
        return JSONResponse(status_code=201 if created else 200, content=body)

    @router.get("/admin/v1/environments/{environment_id}/reconciliation-runs")
    def get_reconciliation_runs(
        environment_id: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            return [
                _reconciliation_run_view(*row)
                for row in list_reconciliation_runs(
                    session, principal=principal, environment_public_id=environment_id, limit=limit
                )
            ]

    @router.get("/admin/v1/environments/{environment_id}/reconciliation-runs/{run_id}")
    def get_reconciliation_run(
        environment_id: str, run_id: str, principal: PrincipalDep
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            return _reconciliation_run_view(
                *read_reconciliation_run(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                    run_public_id=run_id,
                )
            )

    @router.post(
        "/admin/v1/environments/{environment_id}/reconciliation-runs/{run_id}/retry",
        status_code=202,
    )
    def post_reconciliation_run_retry(
        environment_id: str,
        run_id: str,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            return _reconciliation_run_view(
                *retry_reconciliation_run(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                    run_public_id=run_id,
                )
            )

    @router.get("/admin/v1/environments/{environment_id}/reconciliation-mismatches")
    def get_reconciliation_mismatches(
        environment_id: str,
        principal: PrincipalDep,
        status: Literal["OPEN", "ACKNOWLEDGED", "RESOLVED"] | None = None,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            items = list_mismatches(
                session,
                principal=principal,
                environment_public_id=environment_id,
                workflow_status=status,
            )
            journals = journal_public_ids(session, items)
            return [_mismatch_view(item, journals) for item in items]

    @router.get("/admin/v1/environments/{environment_id}/reconciliation-mismatches/{mismatch_id}")
    def get_reconciliation_mismatch(
        environment_id: str, mismatch_id: str, principal: PrincipalDep
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            item, versions = read_mismatch(
                session,
                principal=principal,
                environment_public_id=environment_id,
                mismatch_public_id=mismatch_id,
            )
            return {
                **_mismatch_view(item, journal_public_ids(session, [item])),
                "evidenceVersions": [
                    {
                        "version": version.version,
                        "sha256": version.evidence_sha256.hex(),
                        "createdAt": version.created_at.isoformat(),
                        "evidence": version.evidence,
                    }
                    for version in versions
                ],
            }

    @router.post(
        "/admin/v1/environments/{environment_id}/reconciliation-mismatches/"
        "{mismatch_id}/acknowledge"
    )
    def post_mismatch_acknowledgement(
        environment_id: str,
        mismatch_id: str,
        payload: MismatchNote,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, str]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            mismatch = acknowledge_mismatch(
                session,
                principal=principal,
                environment_public_id=environment_id,
                mismatch_public_id=mismatch_id,
                note=payload.note,
            )
            return {"id": mismatch.public_id, "status": mismatch.workflow_status}

    @router.post(
        "/admin/v1/environments/{environment_id}/reconciliation-mismatches/{mismatch_id}/resolve"
    )
    def post_mismatch_resolution(
        environment_id: str,
        mismatch_id: str,
        payload: MismatchResolution,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, str]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            mismatch = resolve_mismatch(
                session,
                principal=principal,
                environment_public_id=environment_id,
                mismatch_public_id=mismatch_id,
                note=payload.note,
                compensating_journal_public_id=payload.compensating_journal_id,
            )
            return {"id": mismatch.public_id, "status": mismatch.workflow_status}

    @router.post(
        "/admin/v1/environments/{environment_id}/reconciliation-mismatches/"
        "{mismatch_id}/evidence-versions",
        status_code=201,
    )
    def post_mismatch_evidence_version(
        environment_id: str,
        mismatch_id: str,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            version = refresh_mismatch_evidence(
                session,
                principal=principal,
                environment_public_id=environment_id,
                mismatch_public_id=mismatch_id,
            )
            return {
                "version": version.version,
                "sha256": version.evidence_sha256.hex(),
                "evidence": version.evidence,
            }

    @router.post(
        "/admin/v1/environments/{environment_id}/api-keys/{key_id}/rotate",
        status_code=201,
    )
    def post_api_key_rotation(
        environment_id: str,
        key_id: str,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            version, issued = rotate_api_key(
                session,
                principal=principal,
                environment_public_id=environment_id,
                key_public_id=key_id,
                pepper=settings.API_KEY_PEPPER.get_secret_value(),
            )
            return {
                "version": version.version,
                "secret": issued.plaintext,
                "status": version.status,
            }

    @router.post(
        "/admin/v1/environments/{environment_id}/api-keys/{key_id}/versions/{version}/activate"
    )
    def post_api_key_activation(
        environment_id: str,
        key_id: str,
        version: int,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            activate_api_key_version(
                session,
                principal=principal,
                environment_public_id=environment_id,
                key_public_id=key_id,
                version_number=version,
            )
        return {"version": version, "status": "ACTIVE"}

    @router.post("/admin/v1/environments/{environment_id}/api-keys/{key_id}/revoke")
    def post_api_key_revocation(
        environment_id: str,
        key_id: str,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, str]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            revoke_api_key(
                session,
                principal=principal,
                environment_public_id=environment_id,
                key_public_id=key_id,
            )
        return {"id": key_id, "status": "REVOKED"}

    @router.patch("/admin/v1/environments/{environment_id}/api-keys/{key_id}/scopes")
    def patch_api_key_scopes(
        environment_id: str,
        key_id: str,
        payload: APIKeyScopesUpdate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            key = set_api_key_scopes(
                session,
                principal=principal,
                environment_public_id=environment_id,
                key_public_id=key_id,
                scopes=list(payload.scopes),
            )
            return {"id": key.public_id, "scopes": key.scopes}

    @router.post("/demo/scenarios", status_code=201)
    def create_scenario(
        payload: ScenarioCreate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        require_organisation_admin(principal)
        result = run_lost_capture_scenario(
            session_factory,
            organisation_id=principal.organisation_id,
            settings=settings,
            provider_transport=provider_transport,
            fault_controller=fault_controller,
            webhook_transport=webhook_transport,
        )
        return asdict(result)

    @router.get("/demo/scenarios/{scenario_run_id}")
    def get_scenario(scenario_run_id: str, principal: PrincipalDep) -> dict[str, object]:
        return asdict(
            read_scenario_run(
                session_factory,
                organisation_id=principal.organisation_id,
                scenario_run_id=scenario_run_id,
            )
        )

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
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, str]:
        require_csrf(principal, csrf_token)
        require_organisation_admin(principal)
        replay_id = replay_delivery(
            session_factory,
            principal=principal,
            delivery_public_id=delivery_id,
        )
        return {"deliveryId": replay_id, "status": "PENDING"}

    @router.post(
        "/admin/v1/environments/{environment_id}/connector-versions",
        status_code=201,
    )
    def post_connector_version(
        environment_id: str,
        payload: ConnectorVersionCreate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            issued = create_connector_version(
                session,
                principal=principal,
                environment_public_id=environment_id,
                reference=payload.reference,
                kind=payload.kind,
                base_url=payload.base_url,
                capabilities=payload.capabilities,
                timeout_ms=payload.timeout_ms,
                encryption_key=settings.CONNECTOR_CREDENTIAL_ENCRYPTION_KEY.get_secret_value(),
                credential_name=payload.credential_name,
            )
        return {
            "connectorId": issued.connector_public_id,
            "versionId": issued.version_public_id,
            "version": issued.version,
            "credential": issued.credential,
        }

    @router.post(
        "/admin/v1/environments/{environment_id}/connector-versions/{version_id}/verify",
        status_code=204,
    )
    def post_connector_verify(
        environment_id: str,
        version_id: str,
        payload: ConnectorVerify,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> None:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            kind = connector_kind_of_version(
                session,
                principal=principal,
                environment_public_id=environment_id,
                version_public_id=version_id,
            )
        if payload.kind != kind:
            # Otherwise the health of one service would vouch for a connector to another.
            raise RelayPayError(
                code="CONNECTOR_KIND_MISMATCH",
                message="The connector is of a different kind",
                http_status=409,
            )
        adapter: ConnectorAdapter
        if payload.kind == "PAYMENT":
            adapter = PaymentConnectorAdapter(
                base_url=settings.PROVIDER_BASE_URL,
                signing_secret=settings.PROVIDER_SIGNING_SECRET.get_secret_value(),
                timeout_seconds=2,
            )
        elif payload.kind == "BANK":
            adapter = BankConnectorAdapter(
                base_url=settings.BANK_BASE_URL,
                signing_secret=settings.BANK_SIGNING_SECRET.get_secret_value(),
                timeout_seconds=2,
            )
        else:
            adapter = CommerceConnectorAdapter(
                base_url=settings.COMMERCE_BASE_URL,
                signing_secret=settings.COMMERCE_CONTROL_SECRET.get_secret_value(),
                timeout_seconds=2,
            )
        verify_connector_version(
            session_factory,
            principal=principal,
            environment_public_id=environment_id,
            version_public_id=version_id,
            adapter=adapter,
        )

    @router.post(
        "/admin/v1/environments/{environment_id}/connector-versions/{version_id}/activate",
        status_code=204,
    )
    def post_connector_activate(
        environment_id: str,
        version_id: str,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> None:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            activate_connector_version(
                session,
                principal=principal,
                environment_public_id=environment_id,
                version_public_id=version_id,
            )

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
            return {
                "id": run.public_id,
                "status": run.status,
                "route": run.route,
                "steps": [
                    {
                        "id": item.public_id,
                        "key": item.step_key,
                        "kind": item.step_kind,
                        "status": item.status,
                        "attemptCount": item.attempt_count,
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
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, str]:
        require_csrf(principal, csrf_token)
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
            if payload.decision == "APPROVED":
                approval = session.get(ApprovalRequest, item.approval_request_id)
                if approval is not None:
                    package = session.scalar(
                        select(DisputePackageVersion).where(
                            DisputePackageVersion.workflow_artifact_id == approval.artifact_id,
                            DisputePackageVersion.status == "FROZEN",
                        )
                    )
                    if package is not None:
                        mark_package_approved(
                            session, package_public_id=package.public_id, approval=approval
                        )
            return {"id": item.public_id, "decision": item.decision}

    @router.get("/admin/v1/environments/{environment_id}/disputes")
    def get_disputes(
        environment_id: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            return [
                {
                    "id": case.public_id,
                    "networkDisputeId": case.network_dispute_id,
                    "reasonCode": case.reason_code,
                    "amount": case.amount,
                    "currency": case.currency,
                    "status": case.status,
                    "dueAt": case.due_at.isoformat(),
                    "createdAt": case.created_at.isoformat(),
                }
                for case in list_cases(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                    limit=limit,
                )
            ]

    @router.get("/admin/v1/environments/{environment_id}/disputes/{case_id}")
    def get_dispute(
        environment_id: str, case_id: str, principal: PrincipalDep
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            case, drafts, packages = read_case(
                session,
                principal=principal,
                environment_public_id=environment_id,
                case_public_id=case_id,
            )
            approvals = {
                item.artifact_id: item
                for item in session.scalars(
                    select(ApprovalRequest).where(
                        ApprovalRequest.workflow_run_id == case.workflow_run_id
                    )
                ).all()
            }
            return {
                "id": case.public_id,
                "networkDisputeId": case.network_dispute_id,
                "reasonCode": case.reason_code,
                "amount": case.amount,
                "currency": case.currency,
                "status": case.status,
                "dueAt": case.due_at.isoformat(),
                "sourceSha256": case.source_sha256.hex(),
                "drafts": [
                    {
                        "id": draft.public_id,
                        "version": draft.version,
                        "authorType": draft.author_type,
                        "classification": draft.classification,
                        "confidence": draft.confidence,
                        "responseText": draft.response_text,
                        "selectedEvidence": draft.selected_evidence,
                        "missingEvidence": draft.missing_evidence,
                        "sha256": draft.content_sha256.hex(),
                    }
                    for draft in drafts
                ],
                "packages": [
                    {
                        "id": package.public_id,
                        "version": package.version,
                        "status": package.status,
                        "sha256": package.package_sha256.hex(),
                        "byteLength": package.byte_length,
                        "approvalRequestId": (
                            approvals[package.workflow_artifact_id].public_id
                            if package.workflow_artifact_id in approvals
                            else None
                        ),
                        "approvalStatus": (
                            approvals[package.workflow_artifact_id].status
                            if package.workflow_artifact_id in approvals
                            else None
                        ),
                        "makerIsCurrentUser": (
                            package.workflow_artifact_id in approvals
                            and approvals[package.workflow_artifact_id].maker_user_id
                            == principal.user_id
                        ),
                    }
                    for package in packages
                ],
            }

    @router.post(
        "/admin/v1/environments/{environment_id}/disputes/{case_id}/agent-drafts",
        status_code=201,
    )
    def post_agent_dispute_draft(
        environment_id: str,
        case_id: str,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            case, _, _ = read_case(
                session,
                principal=principal,
                environment_public_id=environment_id,
                case_public_id=case_id,
                permission="workflows:write",
            )
            item = create_draft(
                session,
                case=case,
                draft=draft_from_allowlisted_evidence(case),
                author_type="AGENT",
                author_user_id=None,
            )
            append_audit(
                session,
                principal=principal,
                environment_id=case.environment_id,
                action="DISPUTE_DRAFT_CREATED",
                target_type="DISPUTE_DRAFT",
                target_id=item.public_id,
            )
            return {"id": item.public_id, "version": item.version}

    @router.post(
        "/admin/v1/environments/{environment_id}/disputes/{case_id}/drafts",
        status_code=201,
    )
    def post_analyst_dispute_draft(
        environment_id: str,
        case_id: str,
        payload: StructuredDisputeDraft,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        if principal.user_id is None:
            raise RelayPayError(
                code="SESSION_USER_REQUIRED",
                message="A console session user is required for this action",
                http_status=403,
            )
        with session_factory() as session, session.begin():
            case, _ = latest_draft_for_admin(
                session,
                principal=principal,
                environment_public_id=environment_id,
                case_public_id=case_id,
            )
            item = create_draft(
                session,
                case=case,
                draft=payload,
                author_type="ANALYST",
                author_user_id=principal.user_id,
            )
            append_audit(
                session,
                principal=principal,
                environment_id=case.environment_id,
                action="DISPUTE_DRAFT_EDITED",
                target_type="DISPUTE_DRAFT",
                target_id=item.public_id,
            )
            return {"id": item.public_id, "version": item.version}

    @router.post(
        "/admin/v1/environments/{environment_id}/disputes/{case_id}/packages",
        status_code=201,
    )
    def post_dispute_package(
        environment_id: str,
        case_id: str,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        if principal.user_id is None:
            raise RelayPayError(
                code="SESSION_USER_REQUIRED",
                message="A console session user is required for this action",
                http_status=403,
            )
        with session_factory() as session, session.begin():
            case, draft = latest_draft_for_admin(
                session,
                principal=principal,
                environment_public_id=environment_id,
                case_public_id=case_id,
            )
            package, approval = freeze_draft(
                session,
                case=case,
                draft=draft,
                attachments=(),
                signing_secret=settings.DISPUTE_PACKAGE_SIGNING_SECRET.get_secret_value().encode(),
                maker_user_id=principal.user_id,
            )
            if package in session.new:  # a repeated freeze returns the stored package
                append_audit(
                    session,
                    principal=principal,
                    environment_id=case.environment_id,
                    action="DISPUTE_PACKAGE_FROZEN",
                    target_type="DISPUTE_PACKAGE",
                    target_id=package.public_id,
                    details={"sha256": package.package_sha256.hex()},
                )
            return {
                "id": package.public_id,
                "sha256": package.package_sha256.hex(),
                "approvalRequestId": approval.public_id,
                "makerIsCurrentUser": approval.maker_user_id == principal.user_id,
            }

    @router.get("/admin/v1/environments/{environment_id}/dispute-packages/{package_id}/download")
    def get_dispute_package(
        environment_id: str, package_id: str, principal: PrincipalDep
    ) -> Response:
        with session_factory() as session, session.begin():
            package = read_package_for_admin(
                session,
                principal=principal,
                environment_public_id=environment_id,
                package_public_id=package_id,
            )
            content = bytes(package.package_bytes)
            digest = package.package_sha256.hex()
        return Response(
            content=content,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{package_id}.zip"',
                "X-Content-SHA256": digest,
            },
        )

    @router.post(
        "/admin/v1/environments/{environment_id}/dispute-packages/{package_id}/submit",
        status_code=202,
    )
    def post_dispute_submission(
        environment_id: str,
        package_id: str,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            package = read_package_for_admin(
                session,
                principal=principal,
                environment_public_id=environment_id,
                package_public_id=package_id,
                permission="workflows:write",
            )
            resolved_package_id = package.public_id
        attempt = submit_approved_package(
            session_factory,
            package_public_id=resolved_package_id,
            network=resolved_dispute_network,
        )
        return {"id": attempt.public_id, "status": attempt.status}

    @router.get("/admin/v1/environments/{environment_id}/subscriptions")
    def get_subscriptions(
        environment_id: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="financial:read",
            )
            items = session.scalars(
                select(Subscription)
                .where(
                    Subscription.organisation_id == organisation_id,
                    Subscription.environment_id == resolved_environment_id,
                )
                .order_by(Subscription.created_at.desc(), Subscription.id.desc())
                .limit(limit)
            ).all()
            return [
                {
                    "id": item.public_id,
                    "externalId": item.external_id,
                    "planReference": item.plan_reference,
                    "amount": item.amount,
                    "currency": item.currency,
                    "status": item.status,
                    "consentSha256": item.consent_sha256.hex(),
                    "createdAt": item.created_at.isoformat(),
                }
                for item in items
            ]

    @router.post("/admin/v1/environments/{environment_id}/subscriptions", status_code=201)
    def post_subscription(
        environment_id: str,
        payload: SubscriptionCreate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="workflows:write",
            )
            item = create_subscription(
                session,
                organisation_id=organisation_id,
                environment_id=resolved_environment_id,
                customer_public_id=payload.customer_id,
                external_id=payload.external_id,
                plan_reference=payload.plan_reference,
                amount=payload.amount,
                consent=payload.consent.model_dump(mode="json", by_alias=True),
            )
            return {"id": item.public_id, "status": item.status}

    @router.post(
        "/admin/v1/environments/{environment_id}/subscriptions/{subscription_id}/invoices",
        status_code=201,
    )
    def post_subscription_invoice(
        environment_id: str,
        subscription_id: str,
        payload: SubscriptionInvoiceCreate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="workflows:write",
            )
            subscription = session.scalar(
                select(Subscription).where(
                    Subscription.organisation_id == organisation_id,
                    Subscription.environment_id == resolved_environment_id,
                    Subscription.public_id == subscription_id,
                )
            )
            if subscription is None:
                raise not_found("Subscription")
            item = create_invoice(
                session,
                subscription=subscription,
                external_id=payload.external_id,
                due_at=datetime.fromisoformat(payload.due_at.isoformat()),
            )
            return {"id": item.public_id, "status": item.status}

    @router.post(
        "/admin/v1/environments/{environment_id}/subscription-invoices/{invoice_id}/failures",
        status_code=202,
    )
    def post_recurring_failure(
        environment_id: str,
        invoice_id: str,
        payload: RecurringFailureCreate,
        principal: PrincipalDep,
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=255)
        ],
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        now = datetime.now(UTC)
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="workflows:write",
            )
            invoice = session.scalar(
                select(SubscriptionInvoice).where(
                    SubscriptionInvoice.organisation_id == organisation_id,
                    SubscriptionInvoice.environment_id == resolved_environment_id,
                    SubscriptionInvoice.public_id == invoice_id,
                )
            )
            if invoice is None:
                raise not_found("Subscription invoice")
            event_payload = {
                "subscriptionId": payload.subscription_id,
                "invoiceId": invoice.public_id,
                "providerAttemptId": payload.provider_attempt_id,
                "providerCode": payload.provider_code,
                "outcome": payload.outcome,
                "evidence": payload.evidence,
            }
            event_hex = hashlib.sha256(
                f"{organisation_id}:{resolved_environment_id}:{idempotency_key}".encode()
            ).hexdigest()[:32]
            envelope = RecurringPaymentFailedEnvelope.model_validate(
                {
                    "eventId": f"bev_{event_hex}",
                    "eventType": "recurring-payment.failed.v1",
                    "schemaVersion": 1,
                    "occurredAt": now,
                    "organisationId": principal.organisation_public_id,
                    "environmentId": environment_id,
                    "resourceType": "subscription_invoice",
                    "resourceId": invoice.public_id,
                    "payload": event_payload,
                    "payloadSha256": hashlib.sha256(
                        canonical_json_bytes(event_payload)
                    ).hexdigest(),
                }
            )
            result = consume_recurring_payment_failed(session, envelope)
            if result.case is not None:
                status: str = result.case.status
            elif result.attempt.outcome == "TRANSPORT_UNKNOWN":
                status = "LOOKUP_REQUIRED"
            else:
                status = "PAID"  # nothing to recover
            return {
                "attemptId": result.attempt.public_id,
                "caseId": None if result.case is None else result.case.public_id,
                "status": status,
            }

    @router.get("/admin/v1/environments/{environment_id}/recovery-cases")
    def get_recovery_cases(
        environment_id: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            return [
                {
                    "id": item.public_id,
                    "status": item.status,
                    "classification": item.classification,
                    "paymentRetryCount": item.payment_retry_count,
                    "messageCount": item.message_count,
                    "expiresAt": item.expires_at.isoformat(),
                    "createdAt": item.created_at.isoformat(),
                }
                for item in list_recovery_cases(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                    limit=limit,
                )
            ]

    @router.get("/admin/v1/environments/{environment_id}/recovery-cases/{case_id}")
    def get_recovery_case(
        environment_id: str, case_id: str, principal: PrincipalDep
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            case, subscription, invoice, actions = read_recovery_case(
                session,
                principal=principal,
                environment_public_id=environment_id,
                case_public_id=case_id,
            )
            return {
                "id": case.public_id,
                "status": case.status,
                "classification": case.classification,
                "terminationReason": case.termination_reason,
                "subscription": {
                    "id": subscription.public_id,
                    "planReference": subscription.plan_reference,
                    "consentSha256": subscription.consent_sha256.hex(),
                },
                "invoice": {
                    "id": invoice.public_id,
                    "amount": invoice.amount,
                    "currency": invoice.currency,
                    "status": invoice.status,
                },
                "actions": [
                    {
                        "id": action.public_id,
                        "sequence": action.sequence,
                        "type": action.action_type,
                        "channel": action.channel,
                        "status": action.status,
                        "scheduledFor": action.scheduled_for.isoformat(),
                        "due": action.scheduled_for <= datetime.now(UTC),
                        "payloadSha256": action.payload_sha256.hex(),
                        "responseCode": action.response_code,
                    }
                    for action in actions
                ],
            }

    @router.post(
        "/admin/v1/environments/{environment_id}/recovery-actions/{action_id}/execute",
        status_code=202,
    )
    def post_recovery_action(
        environment_id: str,
        action_id: str,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="workflows:write",
            )
            action = session.scalar(
                select(ScheduledRecoveryAction).where(
                    ScheduledRecoveryAction.organisation_id == organisation_id,
                    ScheduledRecoveryAction.environment_id == resolved_environment_id,
                    ScheduledRecoveryAction.public_id == action_id,
                )
            )
            if action is None:
                raise not_found("Recovery action")
            action_type = action.action_type
        item = (
            execute_message_action(
                session_factory,
                action_public_id=action_id,
                network=resolved_communication_network,
            )
            if action_type == "MESSAGE"
            else execute_payment_action(
                session_factory,
                action_public_id=action_id,
                network=resolved_recurring_payment_network,
            )
        )
        return {"id": item.public_id, "status": item.status}

    @router.post(
        "/admin/v1/environments/{environment_id}/recovery-cases/{case_id}/opt-outs",
        status_code=201,
    )
    def post_recovery_opt_out(
        environment_id: str,
        case_id: str,
        payload: RecoveryOptOutCreate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="workflows:write",
            )
            case = session.scalar(
                select(RecoveryCase)
                .where(
                    RecoveryCase.organisation_id == organisation_id,
                    RecoveryCase.environment_id == resolved_environment_id,
                    RecoveryCase.public_id == case_id,
                )
                .with_for_update()
            )
            if case is None:
                raise not_found("Recovery case")
            item = record_opt_out(
                session,
                case=case,
                source_event_id=payload.source_event_id,
                channel=payload.channel,
                received_at=datetime.now(UTC),
            )
            return {"id": item.public_id, "caseStatus": case.status}

    def _resolve_settlement_account(
        session: Session,
        organisation_id: uuid.UUID,
        environment_id: uuid.UUID,
        merchant_account_public_id: str | None,
    ) -> "MerchantAccount":
        statement = select(MerchantAccount).where(
            MerchantAccount.organisation_id == organisation_id,
            MerchantAccount.environment_id == environment_id,
            MerchantAccount.status == "ACTIVE",
        )
        if merchant_account_public_id is None:
            statement = statement.where(MerchantAccount.is_default.is_(True))
        else:
            statement = statement.where(MerchantAccount.public_id == merchant_account_public_id)
        account = session.scalar(statement)
        if account is None:
            raise not_found("Merchant account")
        return account

    def _account_public_id(session: Session, account_id: uuid.UUID) -> str | None:
        value = session.scalar(
            select(MerchantAccount.public_id).where(MerchantAccount.id == account_id)
        )
        return value

    def _account_public_ids(
        session: Session, account_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, str | None]:
        unique_ids = list(dict.fromkeys(account_ids))
        if not unique_ids:
            return {}
        found = {
            row_id: public_id
            for row_id, public_id in session.execute(
                select(MerchantAccount.id, MerchantAccount.public_id).where(
                    MerchantAccount.id.in_(unique_ids)
                )
            ).all()
        }
        return {row_id: found.get(row_id) for row_id in unique_ids}

    def _capture_public_id(session: Session, capture_id: uuid.UUID | None) -> str | None:
        if capture_id is None:
            return None
        from relaypay.payments.models import Capture

        return session.scalar(select(Capture.public_id).where(Capture.id == capture_id))

    def _refund_public_id(session: Session, refund_id: uuid.UUID | None) -> str | None:
        if refund_id is None:
            return None
        from relaypay.payments.models import Refund

        return session.scalar(select(Refund.public_id).where(Refund.id == refund_id))

    def _active_policy_for(
        session: Session,
        organisation_id: uuid.UUID,
        environment_id: uuid.UUID,
        merchant_account_id: uuid.UUID,
    ) -> SettlementPolicy:
        from relaypay.settlement_intelligence.service import (
            active_policy,
            ensure_default_policy,
        )

        policy = active_policy(
            session,
            organisation_id=organisation_id,
            environment_id=environment_id,
            merchant_account_id=merchant_account_id,
        )
        if policy is not None:
            return policy
        created = ensure_default_policy(
            session,
            organisation_id=organisation_id,
            environment_id=environment_id,
            merchant_account_id=merchant_account_id,
        )
        return created

    @router.get("/admin/v1/environments/{environment_id}/settlement-policies")
    def get_settlement_policies(
        environment_id: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="financial:read",
            )
            items = session.scalars(
                select(SettlementPolicy)
                .where(
                    SettlementPolicy.organisation_id == organisation_id,
                    SettlementPolicy.environment_id == resolved_environment_id,
                )
                .order_by(SettlementPolicy.created_at.desc(), SettlementPolicy.id.desc())
                .limit(limit)
            ).all()
            account_ids = _account_public_ids(session, [item.merchant_account_id for item in items])
            return [
                {
                    "id": item.public_id,
                    "merchantAccountId": account_ids.get(item.merchant_account_id),
                    "version": item.version,
                    "timezone": item.timezone_name,
                    "cutoff": f"{item.cutoff_hour:02d}:{item.cutoff_minute:02d}",
                    "cutoffHour": item.cutoff_hour,
                    "cutoffMinute": item.cutoff_minute,
                    "settlementDelayDays": item.settlement_delay_days,
                    "weekendHandling": item.weekend_handling,
                    "status": item.status,
                    "policySha256": item.policy_sha256.hex(),
                    "createdAt": item.created_at.isoformat(),
                }
                for item in items
            ]

    @router.post("/admin/v1/environments/{environment_id}/settlement-policies", status_code=201)
    def post_settlement_policy(
        environment_id: str,
        payload: SettlementPolicyCreate,
        principal: PrincipalDep,
        idempotency_key: IdempotencyKey,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> Response:
        require_csrf(principal, csrf_token)

        def activate_policy(
            session: Session, organisation_id: uuid.UUID, resolved_environment_id: uuid.UUID
        ) -> dict[str, object]:
            account = _resolve_settlement_account(
                session, organisation_id, resolved_environment_id, payload.merchant_account_id
            )
            item = create_policy(
                session,
                organisation_id=organisation_id,
                environment_id=resolved_environment_id,
                merchant_account_id=account.id,
                window=PolicyWindow(
                    timezone_name=payload.timezone,
                    cutoff_hour=payload.cutoff_hour,
                    cutoff_minute=payload.cutoff_minute,
                    settlement_delay_days=payload.settlement_delay_days,
                    weekend_handling=payload.weekend_handling,
                ),
            )
            append_audit(
                session,
                principal=principal,
                environment_id=resolved_environment_id,
                action="SETTLEMENT_POLICY_ACTIVATED",
                target_type="SETTLEMENT_POLICY",
                target_id=item.public_id,
                details={"merchantAccountId": account.public_id, "version": item.version},
            )
            return {
                "id": item.public_id,
                "version": item.version,
                "status": item.status,
                "policySha256": item.policy_sha256.hex(),
            }

        return run_once(
            principal,
            environment_id,
            idempotency_key,
            "/settlement-policies",
            {},
            payload,
            activate_policy,
        )

    @router.post(
        "/admin/v1/environments/{environment_id}/merchant-accounts/{account_id}"
        "/settlement-forecasts",
        status_code=201,
    )
    def post_settlement_forecast(
        environment_id: str,
        account_id: str,
        principal: PrincipalDep,
        idempotency_key: IdempotencyKey,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> Response:
        require_csrf(principal, csrf_token)

        def record_forecast(
            session: Session, organisation_id: uuid.UUID, resolved_environment_id: uuid.UUID
        ) -> dict[str, object]:
            account = _resolve_settlement_account(
                session, organisation_id, resolved_environment_id, account_id
            )
            policy = _active_policy_for(
                session, organisation_id, resolved_environment_id, account.id
            )
            item = record_pre_cutoff_forecast(
                session,
                organisation_id=organisation_id,
                environment_id=resolved_environment_id,
                merchant_account_id=account.id,
                policy=policy,
                now=datetime.now(UTC),
            )
            return {
                "id": item.public_id,
                "businessDate": item.business_date.isoformat(),
                "sequence": item.sequence,
                "expectedSettlementAmount": item.expected_settlement_amount,
                "expectedSettlementFormatted": format_inr(item.expected_settlement_amount),
                "captureTotal": item.capture_total,
                "refundTotal": item.refund_total,
                "receivableOffsetTotal": item.receivable_offset_total,
                "expectedArrivalDate": item.expected_arrival_date.isoformat(),
                "snapshotSha256": item.snapshot_sha256.hex(),
            }

        return run_once(
            principal,
            environment_id,
            idempotency_key,
            "/merchant-accounts/{account_id}/settlement-forecasts",
            {"account_id": account_id},
            EmptyCommand(),
            record_forecast,
        )

    @router.get("/admin/v1/environments/{environment_id}/settlement-forecasts")
    def get_settlement_forecasts(
        environment_id: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="financial:read",
            )
            items = session.scalars(
                select(SettlementForecast)
                .where(
                    SettlementForecast.organisation_id == organisation_id,
                    SettlementForecast.environment_id == resolved_environment_id,
                )
                .order_by(SettlementForecast.created_at.desc(), SettlementForecast.id.desc())
                .limit(limit)
            ).all()
            account_ids = _account_public_ids(session, [item.merchant_account_id for item in items])
            return [
                {
                    "id": item.public_id,
                    "merchantAccountId": account_ids.get(item.merchant_account_id),
                    "businessDate": item.business_date.isoformat(),
                    "sequence": item.sequence,
                    "expectedSettlementAmount": item.expected_settlement_amount,
                    "expectedSettlementFormatted": format_inr(item.expected_settlement_amount),
                    "expectedArrivalDate": item.expected_arrival_date.isoformat(),
                    "snapshotSha256": item.snapshot_sha256.hex(),
                    "createdAt": item.created_at.isoformat(),
                }
                for item in items
            ]

    @router.get("/admin/v1/environments/{environment_id}/settlement-forecasts/{forecast_id}")
    def get_settlement_forecast(
        environment_id: str, forecast_id: str, principal: PrincipalDep
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="financial:read",
            )
            item = session.scalar(
                select(SettlementForecast).where(
                    SettlementForecast.organisation_id == organisation_id,
                    SettlementForecast.environment_id == resolved_environment_id,
                    SettlementForecast.public_id == forecast_id,
                )
            )
            if item is None:
                raise not_found("Settlement forecast")
            items = list(
                session.scalars(
                    select(SettlementForecastItem)
                    .where(SettlementForecastItem.forecast_id == item.id)
                    .order_by(SettlementForecastItem.item_type, SettlementForecastItem.created_at)
                ).all()
            )
            policy = session.get(SettlementPolicy, item.policy_id)
            window = policy_window(policy) if policy is not None else PolicyWindow.default()
            return {
                "id": item.public_id,
                "merchantAccountId": _account_public_id(session, item.merchant_account_id),
                "businessDate": item.business_date.isoformat(),
                "sequence": item.sequence,
                "cutoffAt": item.cutoff_at.isoformat(),
                "expectedArrivalDate": item.expected_arrival_date.isoformat(),
                "captureTotal": item.capture_total,
                "refundTotal": item.refund_total,
                "receivableOffsetTotal": item.receivable_offset_total,
                "expectedSettlementAmount": item.expected_settlement_amount,
                "captureCount": item.capture_count,
                "refundCount": item.refund_count,
                "snapshot": item.snapshot,
                "snapshotSha256": item.snapshot_sha256.hex(),
                "policy": {
                    "timezone": window.timezone_name,
                    "cutoff": f"{window.cutoff_hour:02d}:{window.cutoff_minute:02d}",
                    "settlementDelayDays": window.settlement_delay_days,
                    "weekendHandling": window.weekend_handling,
                },
                "items": [
                    {
                        "id": entry.public_id,
                        "type": entry.item_type,
                        "captureId": _capture_public_id(session, entry.capture_id),
                        "refundId": _refund_public_id(session, entry.refund_id),
                        "amount": entry.amount,
                    }
                    for entry in items
                ],
            }

    @router.post("/admin/v1/environments/{environment_id}/settlement-questions")
    def post_settlement_question(
        environment_id: str,
        payload: SettlementQuestionCreate,
        principal: PrincipalDep,
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=255)
        ],
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="financial:read",
            )
            account = _resolve_settlement_account(
                session, organisation_id, resolved_environment_id, payload.merchant_account_id
            )
            account_id = account.id
        key_digest = hashlib.sha256(
            f"settlement-question:{organisation_id}:{resolved_environment_id}"
            f":{idempotency_key}".encode()
        ).digest()
        payload_value, _replayed = answer_question(
            session_factory,
            organisation_id=organisation_id,
            environment_id=resolved_environment_id,
            merchant_account_id=account_id,
            organisation_public_id=principal.organisation_public_id,
            environment_public_id=environment_id,
            question_text=payload.question,
            idempotency_key_digest=key_digest,
            provider=resolved_settlement_provider,
        )
        return payload_value

    @router.get("/admin/v1/environments/{environment_id}/settlement-questions")
    def get_settlement_questions(
        environment_id: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="financial:read",
            )
            items = session.scalars(
                select(SettlementQuestion)
                .where(
                    SettlementQuestion.organisation_id == organisation_id,
                    SettlementQuestion.environment_id == resolved_environment_id,
                )
                .order_by(SettlementQuestion.created_at.desc(), SettlementQuestion.id.desc())
                .limit(limit)
            ).all()
            account_ids = _account_public_ids(session, [item.merchant_account_id for item in items])
            return [
                {
                    "id": item.public_id,
                    "merchantAccountId": account_ids.get(item.merchant_account_id),
                    "question": item.question_text,
                    "intent": item.intent,
                    "status": item.status,
                    "askedAt": item.asked_at.isoformat(),
                    "createdAt": item.created_at.isoformat(),
                }
                for item in items
            ]

    @router.get("/admin/v1/environments/{environment_id}/settlement-questions/{question_id}")
    def get_settlement_question(
        environment_id: str, question_id: str, principal: PrincipalDep
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            organisation_id, resolved_environment_id = resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="financial:read",
            )
            item = session.scalar(
                select(SettlementQuestion).where(
                    SettlementQuestion.organisation_id == organisation_id,
                    SettlementQuestion.environment_id == resolved_environment_id,
                    SettlementQuestion.public_id == question_id,
                )
            )
            if item is None:
                raise not_found("Settlement question")
            return {
                "id": item.public_id,
                "merchantAccountId": _account_public_id(session, item.merchant_account_id),
                "question": item.question_text,
                "intent": item.intent,
                "status": item.status,
                "classification": item.classification,
                "answer": item.answer,
                "answerSha256": item.answer_sha256.hex() if item.answer_sha256 else None,
                "askedAt": item.asked_at.isoformat(),
                "answeredAt": item.answered_at.isoformat() if item.answered_at else None,
            }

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
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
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
        principal: PrincipalDep,
        idempotency_key: IdempotencyKey,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> Response:
        require_csrf(principal, csrf_token)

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
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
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
            return {"id": item.public_id, "status": item.status, "disposition": item.disposition}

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

    return router
