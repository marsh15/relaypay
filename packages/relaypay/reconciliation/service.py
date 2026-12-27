import csv
import hashlib
import io
import json
import logging
import re
import time
import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import Select, and_, func, or_, select, text, true
from sqlalchemy.orm import Session, defer, sessionmaker

from relaypay.agent_runtime.workflows import resolve_admin_scope
from relaypay.database import is_transient_database_error
from relaypay.errors import RelayPayError, not_found
from relaypay.idempotency import canonical_json_bytes
from relaypay.identity.models import Environment
from relaypay.identity.security import Principal
from relaypay.identity.service import append_audit, require_operator, require_organisation_admin
from relaypay.ids import new_public_id, new_uuid
from relaypay.ledger.models import Journal
from relaypay.payments.models import Authorization, Capture, PaymentIntent, Refund, Void
from relaypay.provider_operations.models import ProviderOperation
from relaypay.reconciliation.models import (
    MismatchEvidenceVersion,
    MismatchWorkflowHistory,
    ReconciliationMatch,
    ReconciliationMismatch,
    ReconciliationRun,
    StatementImport,
    StatementItem,
)
from relaypay.reconciliation.visibility import VISIBLE_MISMATCH_SQL, VISIBLE_RUN_SQL

logger = logging.getLogger(__name__)

MAX_STATEMENT_BYTES = 1_048_576
MAX_STATEMENT_ITEMS = 10_000
RECONCILIATION_ALGORITHM_VERSION = 1
_FIELDS = {
    "providerItemId",
    "stableKey",
    "operationKind",
    "amount",
    "currency",
    "status",
    "occurredAt",
}
# What the provider charged for the item, when its statement says: both fields or neither.
_FEE_FIELDS = {"feeAmount", "taxAmount"}
# The scheduler names its own imports with these prefixes (``auto:`` before rows were attributed
# to tenants). A manual import under one would make the daily import treat that day as done.
AUTO_SOURCE_PREFIX = "auto:"
SCOPED_AUTO_SOURCE_PREFIX = "auto-scoped:"
_MAX_BIGINT = 2**63 - 1
MAX_EVIDENCE_VERSIONS_READ = 20
# The provider signed that it never received the operation (ADR-011), so its statement is right to
# leave the operation out.
NEVER_RECEIVED = "PROVIDER_EFFECT_NOT_FOUND"

# A worker tick matches streamed runs in chunks of this many rows and hands a run back once this
# much time has passed, so other periodic tasks keep running. A 50,000-row API chunk can take tens
# of seconds on a small host; a tick overruns its budget by at most one worker chunk.
WORKER_CHUNK_ORDINALS = 5_000
WORKER_TIME_BUDGET_SECONDS = 2.0


@dataclass(frozen=True, slots=True)
class ParsedStatementItem:
    provider_item_id: str
    stable_key: str
    operation_kind: str
    amount: int
    currency: str
    provider_status: str
    occurred_at: datetime
    fee_amount: int | None = None
    tax_amount: int | None = None


@dataclass(frozen=True, slots=True)
class StatementImportResult:
    statement_import: StatementImport
    reconciliation_run: ReconciliationRun
    created: bool


@dataclass(frozen=True, slots=True)
class ReconciliationClaim:
    run_id: uuid.UUID
    lease_token: uuid.UUID


@dataclass(frozen=True, slots=True)
class InternalEffect:
    amount: int
    currency: str
    status: str
    journal_id: uuid.UUID | None
    resource_public_id: str
    fee_amount: int | None = None
    gst_amount: int | None = None
    failure_code: str | None = None


def _invalid_statement(message: str) -> RelayPayError:
    return RelayPayError(code="INVALID_STATEMENT", message=message, http_status=422)


# JSON escapes can spell characters that PostgreSQL text cannot store.
_UNSTORABLE_TEXT = re.compile(r"[\x00\ud800-\udfff]")


def _required_text(row: dict[str, object], field: str, *, max_length: int = 128) -> str:
    value = row.get(field)
    if (
        not isinstance(value, str)
        or not value
        or len(value) > max_length
        or _UNSTORABLE_TEXT.search(value)
    ):
        raise _invalid_statement(f"Statement field {field} is invalid")
    return value


def _parse_time(value: object) -> datetime:
    if not isinstance(value, str):
        raise _invalid_statement("Statement field occurredAt is invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise _invalid_statement("Statement field occurredAt is invalid") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise _invalid_statement("Statement field occurredAt must include a timezone")
    return parsed


_AMOUNT_TEXT = re.compile(r"[1-9][0-9]{0,17}|0")
_CHARGE_TEXT = re.compile(r"[0-9]{1,18}")


def _optional_charge(row: dict[str, object], field: str) -> int | None:
    value = row.get(field)
    if value is None:
        return None
    if isinstance(value, str) and _CHARGE_TEXT.fullmatch(value) is not None:
        return int(value)
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= _MAX_BIGINT:
        return value
    raise _invalid_statement(f"Statement field {field} is invalid")


def _parse_row(row: dict[str, object]) -> ParsedStatementItem:
    if set(row) not in (_FIELDS, _FIELDS | _FEE_FIELDS):
        raise _invalid_statement("Statement item fields do not match the supported schema")
    amount_value = row.get("amount")
    if isinstance(amount_value, str):
        # int() would also take " 12", "+12", "1_000" and non-ASCII digits;
        # accept plain decimal digits only, as the streamed parser does.
        if _AMOUNT_TEXT.fullmatch(amount_value) is None:
            raise _invalid_statement("Statement field amount is invalid")
        amount = int(amount_value)
    elif isinstance(amount_value, int) and not isinstance(amount_value, bool):
        amount = amount_value
    else:
        raise _invalid_statement("Statement field amount is invalid")
    if amount <= 0:
        raise _invalid_statement("Statement field amount must be positive")
    if amount > _MAX_BIGINT:
        raise _invalid_statement("Statement field amount is invalid")
    operation_kind = _required_text(row, "operationKind", max_length=16)
    if operation_kind not in {"AUTHORIZE", "CAPTURE", "REFUND", "VOID"}:
        raise _invalid_statement("Statement operation kind is unsupported")
    currency = _required_text(row, "currency", max_length=3)
    if re.fullmatch(r"[A-Z]{3}", currency) is None:
        raise _invalid_statement("Statement currency must be an uppercase three-letter code")
    provider_status = _required_text(row, "status", max_length=16)
    if provider_status not in {"PENDING", "SUCCEEDED", "DECLINED"}:
        raise _invalid_statement("Statement provider status is unsupported")
    return ParsedStatementItem(
        provider_item_id=_required_text(row, "providerItemId"),
        stable_key=_required_text(row, "stableKey"),
        operation_kind=operation_kind,
        amount=amount,
        currency=currency,
        provider_status=provider_status,
        occurred_at=_parse_time(row.get("occurredAt")),
        fee_amount=_optional_charge(row, "feeAmount"),
        tax_amount=_optional_charge(row, "taxAmount"),
    )


def parse_statement(raw_bytes: bytes, source_format: str) -> list[ParsedStatementItem]:
    if not raw_bytes or len(raw_bytes) > MAX_STATEMENT_BYTES:
        raise _invalid_statement("Statement size is outside the supported bounds")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise _invalid_statement("Statement must be UTF-8 encoded") from error
    if "\x00" in text:
        raise _invalid_statement("Statement contains an unsupported null character")
    rows: list[dict[str, object]]
    if source_format == "JSON":
        try:
            document = json.loads(text)
        except (ValueError, RecursionError) as error:
            # A body nested a few hundred thousand levels deep exhausts the parser's recursion
            # limit, and an integer of thousands of digits is a plain ValueError; both are
            # malformed input, not a server error.
            raise _invalid_statement("Statement JSON is malformed") from error
        if not isinstance(document, dict) or set(document) != {"items"}:
            raise _invalid_statement("Statement JSON must contain only an items array")
        items_value = document["items"]
        if not isinstance(items_value, list):
            raise _invalid_statement("Statement JSON items must be an array")
        if not all(isinstance(item, dict) for item in items_value):
            raise _invalid_statement("Statement JSON items must be objects")
        rows = [cast(dict[str, object], item) for item in items_value]
    elif source_format == "CSV":
        try:
            reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
            if reader.fieldnames is None or set(reader.fieldnames) != _FIELDS:
                raise _invalid_statement("Statement CSV headers do not match the supported schema")
            csv_rows = list(reader)
        except csv.Error as error:
            raise _invalid_statement("Statement CSV is malformed") from error
        if any(None in row for row in csv_rows):
            raise _invalid_statement("Statement CSV row has too many fields")
        rows = [cast(dict[str, object], row) for row in csv_rows]
    else:
        raise _invalid_statement("Statement format must be CSV or JSON")
    if len(rows) > MAX_STATEMENT_ITEMS:
        raise _invalid_statement("Statement contains too many items")
    parsed = [_parse_row(row) for row in rows]
    provider_item_ids = {item.provider_item_id for item in parsed}
    if len(provider_item_ids) != len(parsed):
        raise _invalid_statement("Statement provider item identifiers must be unique")
    return parsed


def manual_import_environment(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    source_reference: str,
) -> Environment:
    """Check everything about a manual import that does not need its body."""
    require_organisation_admin(principal)
    if (
        not source_reference
        or len(source_reference) > 128
        or _UNSTORABLE_TEXT.search(source_reference)
    ):
        raise _invalid_statement("Statement source reference is invalid")
    if source_reference.startswith((AUTO_SOURCE_PREFIX, SCOPED_AUTO_SOURCE_PREFIX)):
        raise _invalid_statement("Statement source reference prefix is reserved")
    environment = session.scalar(
        select(Environment).where(
            Environment.organisation_id == principal.organisation_id,
            Environment.public_id == environment_public_id,
            Environment.status == "ACTIVE",
        )
    )
    if environment is None:
        raise not_found("Environment")
    return environment


def replay_import(
    session: Session,
    existing: StatementImport,
    *,
    sha256: bytes,
    period_start: datetime,
    period_end: datetime,
) -> StatementImportResult:
    """Answer a repeated source reference with its first import, or refuse another statement."""
    if existing.raw_sha256 != sha256:
        raise RelayPayError(
            code="STATEMENT_SOURCE_CONFLICT",
            message="Statement source reference is bound to different bytes",
            http_status=409,
        )
    if (existing.period_start, existing.period_end) != (period_start, period_end):
        raise RelayPayError(
            code="STATEMENT_SOURCE_CONFLICT",
            message="Statement source reference is bound to a different period",
            http_status=409,
        )
    # The two import routes can run different algorithm versions; replay the newest run.
    run = session.scalar(
        select(ReconciliationRun)
        .where(ReconciliationRun.statement_import_id == existing.id)
        .order_by(ReconciliationRun.algorithm_version.desc())
        .limit(1)
    )
    if run is None:
        raise RuntimeError("statement import is missing its reconciliation run")
    return StatementImportResult(existing, run, False)


def import_statement(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    provider: str,
    source_reference: str,
    source_format: str,
    period_start: datetime,
    period_end: datetime,
    raw_bytes: bytes,
) -> StatementImportResult:
    environment = manual_import_environment(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        source_reference=source_reference,
    )
    if provider != "PAYMENT_PROVIDER":
        raise _invalid_statement("Statement provider is unsupported")
    if period_start.tzinfo is None or period_end.tzinfo is None or period_end <= period_start:
        raise _invalid_statement("Statement period is invalid")
    normalized_format = source_format.upper()
    digest = hashlib.sha256(raw_bytes).digest()
    source_lock_material = (
        f"{principal.organisation_id}:{environment.id}:{provider}:{source_reference}".encode()
    )
    source_lock_key = int.from_bytes(
        hashlib.sha256(source_lock_material).digest()[:8], byteorder="big", signed=True
    )
    session.execute(select(func.pg_advisory_xact_lock(source_lock_key)))
    existing = session.scalar(
        select(StatementImport)
        .where(
            StatementImport.organisation_id == principal.organisation_id,
            StatementImport.environment_id == environment.id,
            StatementImport.provider == provider,
            StatementImport.source_reference == source_reference,
        )
        .with_for_update()
    )
    if existing is not None:
        return replay_import(
            session, existing, sha256=digest, period_start=period_start, period_end=period_end
        )

    parsed = parse_statement(raw_bytes, normalized_format)
    if any(item.occurred_at < period_start or item.occurred_at >= period_end for item in parsed):
        raise _invalid_statement("Statement item occurrence is outside the declared period")
    algorithm_version = RECONCILIATION_ALGORITHM_VERSION
    if any(item.fee_amount is not None or item.tax_amount is not None for item in parsed):
        # Only algorithm 2 compares fees and tax. scale.py imports this module, hence the
        # local import.
        from relaypay.reconciliation.scale import STREAM_ALGORITHM_VERSION

        algorithm_version = STREAM_ALGORITHM_VERSION
    statement_import = StatementImport(
        public_id=new_public_id("stmt"),
        organisation_id=principal.organisation_id,
        environment_id=environment.id,
        provider=provider,
        source_reference=source_reference,
        source_format=normalized_format,
        period_start=period_start,
        period_end=period_end,
        raw_bytes=raw_bytes,
        raw_sha256=digest,
    )
    session.add(statement_import)
    session.flush()
    session.add_all(
        [
            StatementItem(
                organisation_id=principal.organisation_id,
                environment_id=environment.id,
                statement_import_id=statement_import.id,
                ordinal=ordinal,
                provider_item_id=item.provider_item_id,
                stable_key=item.stable_key,
                operation_kind=item.operation_kind,
                amount=item.amount,
                currency=item.currency,
                provider_status=item.provider_status,
                occurred_at=item.occurred_at,
                fee_amount=item.fee_amount,
                tax_amount=item.tax_amount,
            )
            for ordinal, item in enumerate(parsed, 1)
        ]
    )
    run = ReconciliationRun(
        public_id=new_public_id("rrun"),
        organisation_id=principal.organisation_id,
        environment_id=environment.id,
        statement_import_id=statement_import.id,
        algorithm_version=algorithm_version,
        status="PENDING",
        attempt_count=0,
    )
    session.add(run)
    append_audit(
        session,
        principal=principal,
        environment_id=environment.id,
        action="STATEMENT_IMPORTED",
        target_type="STATEMENT_IMPORT",
        target_id=statement_import.public_id,
        details={
            "algorithmVersion": algorithm_version,
            "format": normalized_format,
            "itemCount": len(parsed),
            "provider": provider,
            "sha256": digest.hex(),
            "sourceReference": source_reference,
        },
    )
    session.flush()
    return StatementImportResult(statement_import, run, True)


def claim_reconciliation_run(
    factory: sessionmaker[Session],
    *,
    lease_seconds: int = 30,
    run_id: uuid.UUID | None = None,
    exclude: Collection[uuid.UUID] = (),
) -> ReconciliationClaim | None:
    now = datetime.now(UTC)
    with factory() as session, session.begin():
        run = session.scalar(
            select(ReconciliationRun)
            .where(
                ReconciliationRun.id == run_id if run_id is not None else true(),
                ReconciliationRun.id.not_in(list(exclude)) if exclude else true(),
                or_(
                    ReconciliationRun.status == "PENDING",
                    and_(
                        ReconciliationRun.status == "RUNNING",
                        ReconciliationRun.lease_expires_at <= now,
                    ),
                ),
            )
            # Least recently advanced first, so a large run in progress takes turns with others.
            .order_by(ReconciliationRun.updated_at, ReconciliationRun.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if run is None:
            return None
        token = new_uuid()
        run.status = "RUNNING"
        run.attempt_count += 1
        run.lease_token = token
        run.lease_expires_at = now + timedelta(seconds=lease_seconds)
        run.started_at = run.started_at or now
        run.completed_at = None
        run.safe_error_code = None
        return ReconciliationClaim(run.id, token)


def _provider_status(internal_status: str) -> str:
    if internal_status == "SUCCEEDED":
        return "SUCCEEDED"
    if internal_status == "FAILED":
        return "DECLINED"
    return "PENDING"


def _internal_effects(
    session: Session, operation_ids: set[uuid.UUID]
) -> dict[uuid.UUID, InternalEffect]:
    if not operation_ids:
        return {}
    effects: dict[uuid.UUID, InternalEffect] = {}
    for authorization in session.scalars(
        select(Authorization).where(Authorization.provider_operation_id.in_(operation_ids))
    ):
        effects[authorization.provider_operation_id] = InternalEffect(
            authorization.amount,
            authorization.currency,
            authorization.status,
            None,
            authorization.public_id,
            failure_code=authorization.failure_code,
        )
    for capture in session.scalars(
        select(Capture).where(Capture.provider_operation_id.in_(operation_ids))
    ):
        effects[capture.provider_operation_id] = InternalEffect(
            capture.amount,
            capture.currency,
            capture.status,
            capture.journal_id,
            capture.public_id,
            capture.fee_amount,
            capture.gst_amount,
            capture.failure_code,
        )
    for void in session.scalars(select(Void).where(Void.provider_operation_id.in_(operation_ids))):
        effects[void.provider_operation_id] = InternalEffect(
            void.amount,
            void.currency,
            void.status,
            None,
            void.public_id,
            failure_code=void.failure_code,
        )
    for refund in session.scalars(
        select(Refund).where(Refund.provider_operation_id.in_(operation_ids))
    ):
        effects[refund.provider_operation_id] = InternalEffect(
            refund.amount,
            refund.currency,
            refund.status,
            refund.journal_id,
            refund.public_id,
            failure_code=refund.failure_code,
        )
    return effects


def _evidence(
    *,
    statement_item: StatementItem | None,
    operation: ProviderOperation | None,
    internal: InternalEffect | None,
    reason: str,
) -> dict[str, object]:
    # The same optional fields algorithm 2 records (``scale._evidence_document``): what RelayPay
    # charged is evidence only when the statement made a fee claim to compare.
    claimed: dict[str, object] = {}
    if statement_item is not None and statement_item.fee_amount is not None:
        claimed["feeAmount"] = statement_item.fee_amount
    if statement_item is not None and statement_item.tax_amount is not None:
        claimed["taxAmount"] = statement_item.tax_amount
    charged: dict[str, object] = {}
    if claimed and internal is not None and internal.fee_amount is not None:
        charged = {"feeAmount": internal.fee_amount, "gstAmount": internal.gst_amount}
    return {
        "internal": (
            {
                "amount": internal.amount,
                "currency": internal.currency,
                "journalId": str(internal.journal_id) if internal.journal_id else None,
                "resourceId": internal.resource_public_id,
                "status": internal.status,
                **charged,
            }
            if internal is not None
            else None
        ),
        "providerOperation": (
            {
                "createdAt": operation.created_at.astimezone(UTC).isoformat(),
                "id": operation.public_id,
                "kind": operation.kind,
                "stableKey": operation.stable_provider_key,
                "status": operation.status,
            }
            if operation is not None
            else None
        ),
        "reason": reason,
        "statementItem": (
            {
                "amount": statement_item.amount,
                "currency": statement_item.currency,
                "id": statement_item.provider_item_id,
                "kind": statement_item.operation_kind,
                "occurredAt": statement_item.occurred_at.astimezone(UTC).isoformat(),
                "stableKey": statement_item.stable_key,
                "status": statement_item.provider_status,
                **claimed,
            }
            if statement_item is not None
            else None
        ),
    }


def _add_mismatch(
    session: Session,
    *,
    run: ReconciliationRun,
    subject_key: str,
    mismatch_type: str,
    statement_item: StatementItem | None,
    operation: ProviderOperation | None,
    internal: InternalEffect | None,
    reason: str,
) -> None:
    evidence = _evidence(
        statement_item=statement_item,
        operation=operation,
        internal=internal,
        reason=reason,
    )
    mismatch = ReconciliationMismatch(
        public_id=new_public_id("mis"),
        organisation_id=run.organisation_id,
        environment_id=run.environment_id,
        reconciliation_run_id=run.id,
        subject_key=subject_key,
        mismatch_type=mismatch_type,
        statement_item_id=statement_item.id if statement_item else None,
        provider_operation_id=operation.id if operation else None,
        workflow_status="OPEN",
    )
    run.mismatch_count += 1
    session.add(mismatch)
    session.flush([mismatch])
    session.add_all(
        [
            MismatchEvidenceVersion(
                organisation_id=run.organisation_id,
                environment_id=run.environment_id,
                reconciliation_mismatch_id=mismatch.id,
                version=1,
                evidence=evidence,
                evidence_sha256=hashlib.sha256(canonical_json_bytes(evidence)).digest(),
            ),
            MismatchWorkflowHistory(
                organisation_id=run.organisation_id,
                environment_id=run.environment_id,
                reconciliation_mismatch_id=mismatch.id,
                from_status=None,
                to_status="OPEN",
                actor_id=None,
                note=None,
            ),
        ]
    )


def _complete_reconciliation(session: Session, claim: ReconciliationClaim) -> bool:
    run = session.scalar(
        select(ReconciliationRun)
        .where(
            ReconciliationRun.id == claim.run_id,
            ReconciliationRun.status == "RUNNING",
            ReconciliationRun.lease_token == claim.lease_token,
        )
        .with_for_update()
    )
    if run is None:
        return False
    statement_import = session.get(StatementImport, run.statement_import_id)
    if statement_import is None:
        raise RuntimeError("reconciliation run has no statement import")
    items = list(
        session.scalars(
            select(StatementItem)
            .where(StatementItem.statement_import_id == statement_import.id)
            .order_by(StatementItem.ordinal)
        )
    )
    stable_keys = {item.stable_key for item in items}
    operations = list(
        session.scalars(
            select(ProviderOperation).where(
                ProviderOperation.organisation_id == run.organisation_id,
                ProviderOperation.environment_id == run.environment_id,
                or_(
                    ProviderOperation.stable_provider_key.in_(stable_keys),
                    and_(
                        ProviderOperation.created_at >= statement_import.period_start,
                        ProviderOperation.created_at < statement_import.period_end,
                    ),
                ),
            )
        )
    )
    operation_by_key = {operation.stable_provider_key: operation for operation in operations}
    internal_by_operation = _internal_effects(session, {operation.id for operation in operations})
    key_counts: dict[str, int] = {}
    for item in items:
        key_counts[item.stable_key] = key_counts.get(item.stable_key, 0) + 1

    for item in items:
        operation = operation_by_key.get(item.stable_key)
        internal = internal_by_operation.get(operation.id) if operation else None
        if key_counts[item.stable_key] > 1:
            _add_mismatch(
                session,
                run=run,
                subject_key=f"statement:{item.provider_item_id}:DUPLICATE_PROVIDER_EFFECT",
                mismatch_type="DUPLICATE_PROVIDER_EFFECT",
                statement_item=item,
                operation=operation,
                internal=internal,
                reason="statement contains the stable provider key more than once",
            )
            continue
        if operation is None or internal is None or operation.kind != item.operation_kind:
            _add_mismatch(
                session,
                run=run,
                subject_key=f"statement:{item.provider_item_id}:MISSING_INTERNAL_TRANSACTION",
                mismatch_type="MISSING_INTERNAL_TRANSACTION",
                statement_item=item,
                operation=operation,
                internal=internal,
                reason="no matching internal provider operation and payment child were found",
            )
            continue
        mismatch_count = 0
        comparisons = (
            ("AMOUNT_MISMATCH", item.amount != internal.amount, "amounts differ"),
            ("CURRENCY_MISMATCH", item.currency != internal.currency, "currencies differ"),
            (
                "STATUS_MISMATCH",
                item.provider_status != _provider_status(internal.status)
                or item.provider_status != _provider_status(operation.status),
                "provider and internal statuses differ",
            ),
            (
                "MISSING_INTERNAL_JOURNAL",
                item.provider_status == "SUCCEEDED"
                and item.operation_kind in {"CAPTURE", "REFUND"}
                and internal.journal_id is None,
                "successful money movement has no internal journal",
            ),
        )
        for mismatch_type, differs, reason in comparisons:
            if not differs:
                continue
            mismatch_count += 1
            _add_mismatch(
                session,
                run=run,
                subject_key=f"statement:{item.provider_item_id}:{mismatch_type}",
                mismatch_type=mismatch_type,
                statement_item=item,
                operation=operation,
                internal=internal,
                reason=reason,
            )
        if mismatch_count == 0:
            run.matched_count += 1
            session.add(
                ReconciliationMatch(
                    organisation_id=run.organisation_id,
                    environment_id=run.environment_id,
                    reconciliation_run_id=run.id,
                    statement_item_id=item.id,
                    provider_operation_id=operation.id,
                    journal_id=internal.journal_id,
                    match_type=(
                        "DECLINED_WITHOUT_JOURNAL"
                        if item.provider_status == "DECLINED"
                        else "EXACT"
                    ),
                    evidence=_evidence(
                        statement_item=item,
                        operation=operation,
                        internal=internal,
                        reason="statement and internal evidence match",
                    ),
                )
            )

    for operation in operations:
        if (
            not (
                statement_import.period_start <= operation.created_at < statement_import.period_end
            )
            or operation.stable_provider_key in stable_keys
        ):
            continue
        internal = internal_by_operation.get(operation.id)
        if internal is not None and internal.failure_code == NEVER_RECEIVED:
            continue
        _add_mismatch(
            session,
            run=run,
            subject_key=f"operation:{operation.public_id}:MISSING_PROVIDER_TRANSACTION",
            mismatch_type="MISSING_PROVIDER_TRANSACTION",
            statement_item=None,
            operation=operation,
            internal=internal,
            reason="internal provider operation is absent from the statement period",
        )

    run.progress_ordinal = len(items)
    run.status = "COMPLETED"
    run.lease_token = None
    run.lease_expires_at = None
    run.completed_at = datetime.now(UTC)
    run.safe_error_code = None
    return True


def process_reconciliation_claim(
    factory: sessionmaker[Session],
    claim: ReconciliationClaim,
    *,
    max_chunks: int | None = None,
    deadline: float | None = None,
    chunk_ordinals: int | None = None,
) -> bool:
    # scale.py builds on this module's result types, so it is imported here to avoid a cycle.
    from relaypay.reconciliation.scale import (
        STREAM_ALGORITHM_VERSION,
        complete_chunked_reconciliation,
    )

    try:
        with factory() as session, session.begin():
            algorithm_version = session.scalar(
                select(ReconciliationRun.algorithm_version).where(
                    ReconciliationRun.id == claim.run_id
                )
            )
        if algorithm_version == STREAM_ALGORITHM_VERSION:
            # Chunked runs commit as they go, so they cannot share algorithm 1's single transaction.
            sizing = {} if chunk_ordinals is None else {"chunk_ordinals": chunk_ordinals}
            return complete_chunked_reconciliation(
                factory,
                claim.run_id,
                claim.lease_token,
                yield_after_chunks=max_chunks,
                deadline=deadline,
                **sizing,
            )
        with factory() as session, session.begin():
            return _complete_reconciliation(session, claim)
    except Exception as error:
        logger.exception("reconciliation run %s failed", claim.run_id)
        if is_transient_database_error(error):
            # Committed chunks are intact, so leave the run RUNNING. Once its lease lapses the
            # next claim resumes at the saved progress (algorithm 1 starts over).
            return False
        with factory() as session, session.begin():
            run = session.scalar(
                select(ReconciliationRun)
                .where(
                    ReconciliationRun.id == claim.run_id,
                    ReconciliationRun.status == "RUNNING",
                    ReconciliationRun.lease_token == claim.lease_token,
                )
                .with_for_update()
            )
            if run is not None:
                run.status = "FAILED"
                run.lease_token = None
                run.lease_expires_at = None
                run.completed_at = datetime.now(UTC)
                run.safe_error_code = "RECONCILIATION_FAILED"
        return False


def run_reconciliation_batch(
    factory: sessionmaker[Session],
    *,
    limit: int = 10,
    lease_seconds: int = 30,
    time_budget_seconds: float = WORKER_TIME_BUDGET_SECONDS,
    chunk_ordinals: int = WORKER_CHUNK_ORDINALS,
) -> int:
    """Advance due runs within one worker tick's time budget; returns the runs advanced.

    The poller runs every task in one loop, so a whole streamed run here would stall recovery,
    payouts and deliveries for every tenant. Streamed runs are matched in ``chunk_ordinals``-row
    chunks; once ``time_budget_seconds`` have passed, the current run saves its progress and
    yields its lease, and no further run is claimed. No run is claimed twice in a batch. Each
    claimed run advances at least one chunk and then goes to the back of the queue, so every run
    makes progress however large the others are. Later ticks resume.
    """
    advanced = 0
    seen: set[uuid.UUID] = set()
    deadline = time.monotonic() + time_budget_seconds
    for _ in range(limit):
        if seen and time.monotonic() >= deadline:
            break
        claim = claim_reconciliation_run(factory, lease_seconds=lease_seconds, exclude=seen)
        if claim is None:
            break
        seen.add(claim.run_id)
        if process_reconciliation_claim(
            factory, claim, deadline=deadline, chunk_ordinals=chunk_ordinals
        ):
            advanced += 1
    return advanced


type RunRow = tuple[ReconciliationRun, StatementImport, int]


def _visible_runs(organisation_id: uuid.UUID, environment_id: uuid.UUID) -> Select[RunRow]:
    """Runs an operator may see, each with its statement and how many items that has."""
    total_items = (
        select(func.coalesce(func.max(StatementItem.ordinal), 0))
        .where(StatementItem.statement_import_id == ReconciliationRun.statement_import_id)
        .correlate(ReconciliationRun)
        .scalar_subquery()
    )
    return (
        select(ReconciliationRun, StatementImport, total_items)
        .join(StatementImport, StatementImport.id == ReconciliationRun.statement_import_id)
        .options(defer(StatementImport.raw_bytes))  # up to 1 MiB a run
        .where(
            ReconciliationRun.organisation_id == organisation_id,
            ReconciliationRun.environment_id == environment_id,
            text(VISIBLE_RUN_SQL),
        )
    )


def list_reconciliation_runs(
    session: Session, *, principal: Principal, environment_public_id: str, limit: int = 50
) -> list[RunRow]:
    scope = resolve_admin_scope(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        permission="financial:read",
    )
    return list(
        session.execute(
            _visible_runs(*scope)
            .order_by(ReconciliationRun.created_at.desc(), ReconciliationRun.id.desc())
            .limit(limit)
        ).tuples()
    )


def read_reconciliation_run(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    run_public_id: str,
    lock: bool = False,
) -> RunRow:
    scope = resolve_admin_scope(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        permission="financial:read",
    )
    query = _visible_runs(*scope).where(ReconciliationRun.public_id == run_public_id)
    if lock:
        query = query.with_for_update(of=ReconciliationRun)
    row = session.execute(query).tuples().one_or_none()
    if row is None:
        raise not_found("Reconciliation run")
    return row


def retry_reconciliation_run(
    session: Session, *, principal: Principal, environment_public_id: str, run_public_id: str
) -> RunRow:
    """Queue a failed run again; a streamed run resumes at its last committed chunk."""
    require_operator(principal)
    run, statement, total_items = read_reconciliation_run(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        run_public_id=run_public_id,
        lock=True,
    )
    if run.status != "FAILED":
        raise RelayPayError(
            code="RECONCILIATION_RUN_NOT_FAILED",
            message="Only a failed reconciliation run can be retried",
            http_status=409,
        )
    append_audit(
        session,
        principal=principal,
        environment_id=run.environment_id,
        action="RECONCILIATION_RUN_RETRIED",
        target_type="RECONCILIATION_RUN",
        target_id=run.public_id,
        details={"errorCode": run.safe_error_code},
    )
    run.status = "PENDING"
    run.completed_at = None
    run.safe_error_code = None
    return run, statement, total_items


def _workflow_note(note: str) -> str:
    normalized = note.strip()
    if not normalized or len(normalized) > 1000:
        raise RelayPayError(
            code="INVALID_WORKFLOW_NOTE",
            message="Workflow note must contain between 1 and 1000 characters",
            http_status=422,
        )
    return normalized


def _scoped_mismatch(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    mismatch_public_id: str,
    lock: bool = False,
) -> ReconciliationMismatch:
    query = (
        select(ReconciliationMismatch)
        .join(Environment, Environment.id == ReconciliationMismatch.environment_id)
        .where(
            ReconciliationMismatch.organisation_id == principal.organisation_id,
            Environment.public_id == environment_public_id,
            ReconciliationMismatch.public_id == mismatch_public_id,
            text(VISIBLE_MISMATCH_SQL),
        )
    )
    if lock:
        query = query.with_for_update(of=ReconciliationMismatch)
    mismatch = session.scalar(query)
    if mismatch is None:
        raise not_found("Reconciliation mismatch")
    return mismatch


def acknowledge_mismatch(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    mismatch_public_id: str,
    note: str,
) -> ReconciliationMismatch:
    require_operator(principal)
    normalized_note = _workflow_note(note)
    mismatch = _scoped_mismatch(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        mismatch_public_id=mismatch_public_id,
        lock=True,
    )
    if mismatch.workflow_status != "OPEN":
        raise RelayPayError(
            code="INVALID_MISMATCH_TRANSITION",
            message="Only an open mismatch can be acknowledged",
            http_status=409,
        )
    mismatch.workflow_status = "ACKNOWLEDGED"
    mismatch.acknowledgement_note = normalized_note
    session.add(
        MismatchWorkflowHistory(
            organisation_id=mismatch.organisation_id,
            environment_id=mismatch.environment_id,
            reconciliation_mismatch_id=mismatch.id,
            from_status="OPEN",
            to_status="ACKNOWLEDGED",
            actor_id=principal.user_id,
            note=normalized_note,
        )
    )
    append_audit(
        session,
        principal=principal,
        environment_id=mismatch.environment_id,
        action="RECONCILIATION_MISMATCH_ACKNOWLEDGED",
        target_type="RECONCILIATION_MISMATCH",
        target_id=mismatch.public_id,
    )
    return mismatch


def resolve_mismatch(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    mismatch_public_id: str,
    note: str,
    compensating_journal_public_id: str | None = None,
) -> ReconciliationMismatch:
    require_operator(principal)
    normalized_note = _workflow_note(note)
    mismatch = _scoped_mismatch(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        mismatch_public_id=mismatch_public_id,
        lock=True,
    )
    if mismatch.workflow_status != "ACKNOWLEDGED":
        raise RelayPayError(
            code="INVALID_MISMATCH_TRANSITION",
            message="Only an acknowledged mismatch can be resolved",
            http_status=409,
        )
    journal: Journal | None = None
    if compensating_journal_public_id is not None:
        journal = session.scalar(
            select(Journal).where(
                Journal.organisation_id == principal.organisation_id,
                Journal.environment_id == mismatch.environment_id,
                Journal.public_id == compensating_journal_public_id,
                Journal.journal_type == "COMPENSATION",
            )
        )
        if journal is None:
            raise not_found("Compensating journal")
    mismatch.workflow_status = "RESOLVED"
    mismatch.resolution_note = normalized_note
    mismatch.compensating_journal_id = journal.id if journal else None
    mismatch.resolved_at = datetime.now(UTC)
    session.add(
        MismatchWorkflowHistory(
            organisation_id=mismatch.organisation_id,
            environment_id=mismatch.environment_id,
            reconciliation_mismatch_id=mismatch.id,
            from_status="ACKNOWLEDGED",
            to_status="RESOLVED",
            actor_id=principal.user_id,
            note=normalized_note,
        )
    )
    append_audit(
        session,
        principal=principal,
        environment_id=mismatch.environment_id,
        action="RECONCILIATION_MISMATCH_RESOLVED",
        target_type="RECONCILIATION_MISMATCH",
        target_id=mismatch.public_id,
        details={"compensatingJournalId": compensating_journal_public_id},
    )
    return mismatch


def read_mismatch(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    mismatch_public_id: str,
) -> tuple[ReconciliationMismatch, list[MismatchEvidenceVersion]]:
    """One mismatch and its evidence versions, newest first."""
    mismatch = _scoped_mismatch(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        mismatch_public_id=mismatch_public_id,
    )
    versions = session.scalars(
        select(MismatchEvidenceVersion)
        .where(MismatchEvidenceVersion.reconciliation_mismatch_id == mismatch.id)
        .order_by(MismatchEvidenceVersion.version.desc())
        .limit(MAX_EVIDENCE_VERSIONS_READ)
    )
    return mismatch, list(versions)


def journal_public_ids(
    session: Session, mismatches: Sequence[ReconciliationMismatch]
) -> dict[uuid.UUID, str]:
    """Public ids of the compensating journals linked to these mismatches."""
    linked = [item.compensating_journal_id for item in mismatches if item.compensating_journal_id]
    if not linked:
        return {}
    rows = session.execute(select(Journal.id, Journal.public_id).where(Journal.id.in_(linked)))
    return dict(rows.tuples().all())


def refresh_mismatch_evidence(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    mismatch_public_id: str,
) -> MismatchEvidenceVersion:
    require_operator(principal)
    mismatch = _scoped_mismatch(
        session,
        principal=principal,
        environment_public_id=environment_public_id,
        mismatch_public_id=mismatch_public_id,
        lock=True,
    )
    statement_item = (
        session.get(StatementItem, mismatch.statement_item_id)
        if mismatch.statement_item_id is not None
        else None
    )
    operation = (
        session.get(ProviderOperation, mismatch.provider_operation_id)
        if mismatch.provider_operation_id is not None
        else None
    )
    internal = (
        _internal_effects(session, {operation.id}).get(operation.id)
        if operation is not None
        else None
    )
    evidence = _evidence(
        statement_item=statement_item,
        operation=operation,
        internal=internal,
        reason=f"evidence refreshed for {mismatch.mismatch_type}",
    )
    next_version = (
        session.scalar(
            select(func.max(MismatchEvidenceVersion.version)).where(
                MismatchEvidenceVersion.reconciliation_mismatch_id == mismatch.id
            )
        )
        or 0
    ) + 1
    version = MismatchEvidenceVersion(
        organisation_id=mismatch.organisation_id,
        environment_id=mismatch.environment_id,
        reconciliation_mismatch_id=mismatch.id,
        version=next_version,
        evidence=evidence,
        evidence_sha256=hashlib.sha256(canonical_json_bytes(evidence)).digest(),
    )
    session.add(version)
    append_audit(
        session,
        principal=principal,
        environment_id=mismatch.environment_id,
        action="RECONCILIATION_EVIDENCE_REFRESHED",
        target_type="RECONCILIATION_MISMATCH",
        target_id=mismatch.public_id,
        details={"version": next_version},
    )
    session.flush([version])
    return version


def mismatch_context(
    session: Session, mismatches: Sequence[ReconciliationMismatch]
) -> dict[uuid.UUID, dict[str, object]]:
    """What decides which mismatch to work on: its payment, both amounts and its statement."""
    ids = [item.id for item in mismatches]
    evidence = dict(
        session.execute(
            select(
                MismatchEvidenceVersion.reconciliation_mismatch_id, MismatchEvidenceVersion.evidence
            )
            .distinct(MismatchEvidenceVersion.reconciliation_mismatch_id)
            .where(MismatchEvidenceVersion.reconciliation_mismatch_id.in_(ids))
            .order_by(
                MismatchEvidenceVersion.reconciliation_mismatch_id,
                MismatchEvidenceVersion.version.desc(),
            )
        )
        .tuples()
        .all()
    )
    rows = session.execute(
        select(
            ReconciliationMismatch.id,
            ReconciliationRun.public_id,
            StatementImport.source_reference,
            PaymentIntent.public_id,
            PaymentIntent.merchant_reference,
        )
        .join(
            ReconciliationRun, ReconciliationRun.id == ReconciliationMismatch.reconciliation_run_id
        )
        .join(StatementImport, StatementImport.id == ReconciliationRun.statement_import_id)
        .outerjoin(
            ProviderOperation, ProviderOperation.id == ReconciliationMismatch.provider_operation_id
        )
        .outerjoin(PaymentIntent, PaymentIntent.id == ProviderOperation.payment_intent_id)
        .where(ReconciliationMismatch.id.in_(ids))
    )

    def amount(mismatch_id: uuid.UUID, side: str) -> object:
        recorded = evidence.get(mismatch_id, {}).get(side)
        return recorded.get("amount") if isinstance(recorded, dict) else None

    return {
        mismatch_id: {
            "runId": run_id,
            "sourceReference": reference,
            "paymentIntentId": payment_id,
            "merchantReference": merchant_reference,
            "statementAmount": amount(mismatch_id, "statementItem"),
            "recordedAmount": amount(mismatch_id, "internal"),
        }
        for mismatch_id, run_id, reference, payment_id, merchant_reference in rows
    }


def mismatch_types_by_run(
    session: Session, run_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, dict[str, int]]:
    """How many mismatches of each type every run found."""
    found: dict[uuid.UUID, dict[str, int]] = {}
    for run_id, mismatch_type, count in session.execute(
        select(
            ReconciliationMismatch.reconciliation_run_id,
            ReconciliationMismatch.mismatch_type,
            func.count(),
        )
        .where(ReconciliationMismatch.reconciliation_run_id.in_(run_ids))
        .group_by(
            ReconciliationMismatch.reconciliation_run_id, ReconciliationMismatch.mismatch_type
        )
        .order_by(ReconciliationMismatch.mismatch_type)
    ):
        found.setdefault(run_id, {})[mismatch_type] = count
    return found


def list_mismatches(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    workflow_status: str | None = None,
    run_public_id: str | None = None,
    limit: int = 500,
) -> list[ReconciliationMismatch]:
    query = (
        select(ReconciliationMismatch)
        .join(Environment, Environment.id == ReconciliationMismatch.environment_id)
        .where(
            ReconciliationMismatch.organisation_id == principal.organisation_id,
            Environment.public_id == environment_public_id,
            text(VISIBLE_MISMATCH_SQL),
        )
        # Newest first: the list is capped, so oldest first would hide every later mismatch.
        .order_by(ReconciliationMismatch.created_at.desc(), ReconciliationMismatch.id.desc())
        .limit(limit)
    )
    if workflow_status is not None:
        if workflow_status not in {"OPEN", "ACKNOWLEDGED", "RESOLVED"}:
            raise RelayPayError(
                code="INVALID_WORKFLOW_STATUS",
                message="Mismatch workflow status is invalid",
                http_status=422,
            )
        query = query.where(ReconciliationMismatch.workflow_status == workflow_status)
    if run_public_id is not None:
        query = query.join(
            ReconciliationRun, ReconciliationRun.id == ReconciliationMismatch.reconciliation_run_id
        ).where(ReconciliationRun.public_id == run_public_id)
    return list(session.scalars(query))
