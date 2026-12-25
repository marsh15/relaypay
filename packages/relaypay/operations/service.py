from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, get_args

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from relaypay.contracts import PaymentStatus
from relaypay.errors import RelayPayError, not_found
from relaypay.identity.models import Environment
from relaypay.identity.security import Principal
from relaypay.ledger.models import Journal, LedgerAccount, Posting
from relaypay.merchant_balances.models import MerchantAccount
from relaypay.pagination import CursorPosition, decode_cursor, encode_cursor
from relaypay.reconciliation.visibility import VISIBLE_MISMATCH_SQL

PAYMENT_STATUSES = frozenset(get_args(PaymentStatus))
SETTLING_STATUSES = frozenset({"PROCESSING", "REQUIRES_REVIEW", "SUCCEEDED", "FAILED"})
FEE_SCHEDULE_STATUSES = frozenset({"IN_EFFECT", "SCHEDULED", "REPLACED"})
# Audit actions that report a finished result which later evidence contradicted.
CONTRADICTIONS = (
    "PROVIDER_EVIDENCE_CONTRADICTS_RESULT",
    "BANK_EVIDENCE_CONTRADICTS_RESULT",
    "RECOVERY_ANSWER_CONTRADICTS_RESULT",
    "INVOICE_PAID_TWICE",
)


@dataclass(frozen=True, slots=True)
class OperationsPage:
    data: list[dict[str, object]]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class ResourceQuery:
    source: str
    fields: str
    predicate: str = ""
    statuses: frozenset[str] = frozenset()  # what ?status= accepts; empty: no such filter
    by_merchant_account: bool = False  # whether ?merchantAccountId= narrows the list


_RESOURCES: dict[str, ResourceQuery] = {
    "merchant-accounts": ResourceQuery(
        "merchant_accounts",
        'public_id AS "id", reference, name, currency, status, is_default AS "isDefault"',
    ),
    "settlements": ResourceQuery(
        "(SELECT s.*, m.public_id AS merchant_public_id FROM settlement_runs s "
        "JOIN merchant_accounts m ON m.id = s.merchant_account_id) AS settlement_rows",
        'public_id AS "id", merchant_public_id AS "merchantAccountId", status, '
        'settled_amount AS "settledAmount", completed_at AS "completedAt"',
        by_merchant_account=True,
    ),
    "beneficiaries": ResourceQuery(
        "beneficiaries",
        'public_id AS "id", reference, display_name AS "displayName", '
        "concat('••••', right(bank_account_reference, 4)) AS \"bankAccountReference\", "
        "currency, status",
    ),
    "payouts": ResourceQuery(
        "(SELECT p.*, m.public_id AS merchant_public_id, b.public_id AS beneficiary_public_id, "
        "b.display_name, (SELECT max(t.attempt_number) FROM payout_attempts t "
        "WHERE t.payout_id = p.id) AS attempt_number FROM payouts p "
        "JOIN merchant_accounts m ON m.id = p.merchant_account_id "
        "JOIN beneficiaries b ON b.id = p.beneficiary_id) AS payout_rows",
        'public_id AS "id", amount, currency, status, failure_code AS "failureCode", '
        'review_reason AS "reviewReason", attempt_number AS "attemptNumber", '
        'merchant_public_id AS "merchantAccountId", beneficiary_public_id AS "beneficiaryId", '
        'display_name AS "beneficiaryName", completed_at AS "completedAt"',
        statuses=SETTLING_STATUSES,
        by_merchant_account=True,
    ),
    # ``REQUIRES_REVIEW`` is the queue an administrator works through with retry_lookup.
    "provider-operations": ResourceQuery(
        "(SELECT o.*, p.public_id AS payment_public_id, "
        "COALESCE(a.amount, c.amount, r.amount, v.amount) AS amount FROM provider_operations o "
        "JOIN payment_intents p ON p.id = o.payment_intent_id "
        "LEFT JOIN authorizations a ON a.provider_operation_id = o.id "
        "LEFT JOIN captures c ON c.provider_operation_id = o.id "
        "LEFT JOIN refunds r ON r.provider_operation_id = o.id "
        "LEFT JOIN voids v ON v.provider_operation_id = o.id) AS operation_rows",
        'public_id AS "id", kind, status, review_reason AS "reviewReason", amount, '
        'payment_public_id AS "paymentIntentId", attempt_count AS "attemptCount", '
        'last_sent_at AS "lastSentAt", finalized_at AS "finalizedAt"',
        statuses=SETTLING_STATUSES,
    ),
    "connectors": ResourceQuery(
        "connectors",
        'public_id AS "id", reference, kind, status, circuit_state AS "circuitState", '
        'consecutive_failures AS "consecutiveFailures"',
    ),
    "inbound-webhooks": ResourceQuery(
        "inbound_webhook_events",
        'public_id AS "id", provider_event_id AS "providerEventId", status, '
        'attempt_count AS "attemptCount", encode(payload_sha256, \'hex\') AS "payloadSha256"',
    ),
    "outbound-webhooks": ResourceQuery(
        "webhook_deliveries",
        'public_id AS "id", status, attempt_count AS "attemptCount", '
        'next_attempt_at AS "nextAttemptAt", delivered_at AS "deliveredAt"',
    ),
    "dead-letters": ResourceQuery(
        "webhook_deliveries",
        'public_id AS "id", status, attempt_count AS "attemptCount", '
        "dead_lettered_at AS \"deadLetteredAt\", 'OUTBOUND_WEBHOOK' AS kind",
        "AND status = 'DEAD_LETTER'",
    ),
    "reconciliation": ResourceQuery(
        "reconciliation_mismatches",
        'public_id AS "id", mismatch_type AS "type", workflow_status AS status, '
        'acknowledgement_note AS "acknowledgementNote", resolution_note AS "resolutionNote"',
        f"AND {VISIBLE_MISMATCH_SQL}",
    ),
    # The prefixes trace a leaked key to the key that has to be revoked.
    "api-keys": ResourceQuery(
        "(SELECT k.*, (SELECT json_agg(json_build_object('version', v.version, "
        "'prefix', v.public_prefix, 'status', v.status, 'lastUsedAt', v.last_used_at) "
        "ORDER BY v.version DESC) FROM api_key_versions v WHERE v.api_key_id = k.id) AS versions "
        "FROM api_keys k) AS key_rows",
        'public_id AS "id", name, scopes, status, revoked_at AS "revokedAt", versions, '
        'rate_limit_rps AS "rateLimitRps", rate_limit_burst AS "rateLimitBurst"',
    ),
    # Sign-ins and membership changes belong to the organisation, so every environment lists them.
    "audit-logs": ResourceQuery(
        "(SELECT r.id, r.public_id, r.created_at, r.actor_type, r.action, r.target_type, "
        "r.target_id, r.details, r.organisation_id, e.id AS environment_id, "
        "CASE WHEN r.environment_id IS NULL THEN 'ORGANISATION' ELSE 'ENVIRONMENT' END AS scope "
        "FROM audit_records r JOIN environments e ON e.organisation_id = r.organisation_id "
        "AND (r.environment_id = e.id OR r.environment_id IS NULL)) AS audit_rows",
        'public_id AS "id", scope, actor_type AS "actorType", action, '
        'target_type AS "targetType", target_id AS "targetId", details',
    ),
    # Each needs a person, who would not find it among every other audit entry.
    "contradictions": ResourceQuery(
        "audit_records",
        'public_id AS "id", action, target_type AS "targetType", target_id AS "targetId", details',
        f"AND action IN ({', '.join(repr(action) for action in CONTRADICTIONS)})",
    ),
    "usage": ResourceQuery(
        "request_logs",
        'request_id AS "id", method, route, status_code AS "statusCode", '
        'duration_ms AS "durationMs"',
    ),
    "operational-metrics": ResourceQuery(
        "request_logs",
        'request_id AS "id", method, route, status_code AS "statusCode", '
        'duration_ms AS "durationMs"',
    ),
    "payments": ResourceQuery(
        "payment_intents",
        'public_id AS "id", merchant_reference AS "merchantReference", amount, currency, status',
        statuses=PAYMENT_STATUSES,
        by_merchant_account=True,
    ),
    "journals": ResourceQuery(
        "journals",
        'public_id AS "id", journal_type AS "journalType", '
        'reference_type AS "referenceType", currency, posted_at AS "postedAt"',
    ),
    # Captures pay the highest version that has started (``active_fee_schedule``). A version is
    # therefore replaced as soon as a higher one has started, or will start no later than it does.
    "fee-schedules": ResourceQuery(
        "(SELECT f.*, m.public_id AS merchant_public_id, CASE "
        "WHEN EXISTS (SELECT 1 FROM fee_schedule_versions n "
        "WHERE n.merchant_account_id = f.merchant_account_id AND n.version > f.version "
        "AND n.effective_from <= GREATEST(f.effective_from, now())) THEN 'REPLACED' "
        "WHEN f.effective_from > now() THEN 'SCHEDULED' ELSE 'IN_EFFECT' END AS status "
        "FROM fee_schedule_versions f "
        "JOIN merchant_accounts m ON m.id = f.merchant_account_id) AS fee_schedule_rows",
        'public_id AS "id", merchant_public_id AS "merchantAccountId", version, status, '
        'effective_from AS "effectiveFrom", mdr_bps AS "mdrBps", fixed_paise AS "fixedPaise", '
        'gst_bps AS "gstBps", min_fee_paise AS "minFeePaise", max_fee_paise AS "maxFeePaise", '
        'refund_fee_policy AS "refundFeePolicy"',
        statuses=FEE_SCHEDULE_STATUSES,
        by_merchant_account=True,
    ),
}


def _json_value(value: Any) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    return value


def _environment_scope(
    session: Session, *, principal: Principal, environment_public_id: str
) -> Environment:
    environment = (
        session.query(Environment)
        .filter_by(
            organisation_id=principal.organisation_id,
            public_id=environment_public_id,
            status="ACTIVE",
        )
        .one_or_none()
    )
    if environment is None:
        raise not_found("Environment")
    return environment


def _invalid_filter(name: str, message: str) -> RelayPayError:
    # Same wire shape as the request-validation handler in apps/api/main.py.
    return RelayPayError(
        code="VALIDATION_ERROR",
        message="Request validation failed",
        http_status=422,
        details={"errors": [{"type": "value_error", "loc": ["query", name], "msg": message}]},
    )


def list_operations_resource(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    resource: str,
    limit: int,
    after: str | None,
    cursor_secret: str,
    status: str | None = None,
    merchant_account_id: str | None = None,
) -> OperationsPage:
    definition = _RESOURCES.get(resource)
    if definition is None:
        raise RelayPayError(
            code="RESOURCE_NOT_SUPPORTED",
            message="The requested operations resource is not supported",
            http_status=404,
        )
    if status is not None:
        if not definition.statuses:
            raise _invalid_filter("status", f"{resource} cannot be filtered by status")
        if status not in definition.statuses:
            raise _invalid_filter("status", f"Unknown status for {resource}")
    if merchant_account_id is not None and not definition.by_merchant_account:
        raise _invalid_filter(
            "merchantAccountId", f"{resource} cannot be filtered by merchant account"
        )
    environment = _environment_scope(
        session, principal=principal, environment_public_id=environment_public_id
    )

    filters: dict[str, object] = {
        "organisationId": principal.organisation_public_id,
        "environmentId": environment_public_id,
        "resource": resource,
    }
    if status is not None:
        filters["status"] = status
    if merchant_account_id is not None:
        filters["merchantAccountId"] = merchant_account_id
    position = (
        decode_cursor(after, filters=filters, secret=cursor_secret) if after is not None else None
    )
    cursor_clause = ""
    parameters: dict[str, object] = {
        "organisation_id": principal.organisation_id,
        "environment_id": environment.id,
        "limit": limit + 1,
    }
    if position is not None:
        cursor_clause = "AND (created_at, id) < (:cursor_created_at, CAST(:cursor_id AS uuid))"
        parameters.update(
            cursor_created_at=position.created_at,
            cursor_id=position.identifier,
        )
    filter_clause = ""
    if status is not None:
        filter_clause = "AND status = :status"
        parameters["status"] = status
    if merchant_account_id is not None:
        account = session.scalar(
            select(MerchantAccount.id).where(
                MerchantAccount.organisation_id == principal.organisation_id,
                MerchantAccount.environment_id == environment.id,
                MerchantAccount.public_id == merchant_account_id,
            )
        )
        if account is None:
            raise not_found("Merchant account")
        filter_clause += " AND merchant_account_id = :merchant_account_id"
        parameters["merchant_account_id"] = account
    statement = text(
        f'SELECT {definition.fields}, created_at AS "createdAt", id AS "cursorId" '  # noqa: S608
        f"FROM {definition.source} WHERE organisation_id = :organisation_id "
        f"AND environment_id = :environment_id {definition.predicate} {filter_clause} "
        f'{cursor_clause} ORDER BY created_at DESC, "cursorId" DESC LIMIT :limit'
    )
    rows = list(session.execute(statement, parameters).mappings())
    page_rows = rows[:limit]
    data = [
        {str(key): _json_value(value) for key, value in row.items() if key != "cursorId"}
        for row in page_rows
    ]
    next_cursor = None
    if len(rows) > limit and page_rows:
        last = page_rows[-1]
        next_cursor = encode_cursor(
            CursorPosition(
                created_at=last["createdAt"],
                identifier=str(last["cursorId"]),
            ),
            filters=filters,
            secret=cursor_secret,
        )
    return OperationsPage(data=data, next_cursor=next_cursor)


def get_journal_detail(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    journal_public_id: str,
) -> dict[str, object]:
    """Read one journal with its postings and debit/credit totals (read-only, tenant-scoped)."""
    environment = _environment_scope(
        session, principal=principal, environment_public_id=environment_public_id
    )
    journal = session.scalar(
        select(Journal).where(
            Journal.organisation_id == principal.organisation_id,
            Journal.environment_id == environment.id,
            Journal.public_id == journal_public_id,
        )
    )
    if journal is None:
        raise not_found("Journal")
    rows = session.execute(
        select(
            LedgerAccount.code, LedgerAccount.name, Posting.side, Posting.amount, Posting.currency
        )
        .join(
            LedgerAccount,
            (LedgerAccount.organisation_id == Posting.organisation_id)
            & (LedgerAccount.id == Posting.account_id),
        )
        .where(
            Posting.organisation_id == principal.organisation_id,
            Posting.environment_id == environment.id,
            Posting.journal_id == journal.id,
        )
        .order_by(Posting.created_at, Posting.id)
    ).all()
    debit_total = sum(row.amount for row in rows if row.side == "DEBIT")
    credit_total = sum(row.amount for row in rows if row.side == "CREDIT")
    return {
        "id": journal.public_id,
        "journalType": journal.journal_type,
        "referenceType": journal.reference_type,
        "currency": journal.currency,
        "postedAt": _json_value(journal.posted_at),
        "debitTotal": debit_total,
        "creditTotal": credit_total,
        "balanced": debit_total == credit_total,
        "postings": [
            {
                "accountCode": row.code,
                "accountName": row.name,
                "side": row.side,
                "amount": row.amount,
                "currency": row.currency,
            }
            for row in rows
        ],
    }
