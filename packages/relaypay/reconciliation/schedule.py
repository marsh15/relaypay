"""Daily automatic statement import (M18 T18.2).

The provider supplies an account-wide export. RelayPay attributes rows to a single environment
using its own operation keys and persists only that environment's rows in its SYSTEM import.
Unknown or ambiguous keys stay out of tenant statements. Each import runs in its own transaction.
"""

import csv
import hashlib
import io
import json
import logging
import tempfile
import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from relaypay.errors import RelayPayError
from relaypay.identity.models import Environment
from relaypay.provider_operations.models import ProviderOperation
from relaypay.reconciliation.models import StatementImport
from relaypay.reconciliation.scale import import_streamed_statement_as_system

logger = logging.getLogger(__name__)

AUTO_SOURCE_PREFIX = "auto:"
SCOPED_AUTO_SOURCE_PREFIX = "auto-scoped:"
_HEADER = (
    "providerItemId",
    "stableKey",
    "operationKind",
    "amount",
    "currency",
    "status",
    "occurredAt",
)

# source_reference, period start, period end -> the provider's statement as JSON bytes.
StatementFetcher = Callable[[str, datetime, datetime], bytes]


def previous_utc_day(now: datetime) -> tuple[date, datetime, datetime]:
    day = (now.astimezone(UTC) - timedelta(days=1)).date()
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    return day, start, start + timedelta(days=1)


def json_statement_to_csv(raw: bytes) -> bytes:
    """Re-encode the provider's JSON export as the CSV the streamed import takes."""
    return _statement_to_csv(_statement_items(raw))


def _statement_items(raw: bytes) -> list[dict[str, object]]:
    document = json.loads(raw)
    items = document.get("items") if isinstance(document, dict) else None
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise RelayPayError(
            code="INVALID_STATEMENT",
            message="Provider statement items must be objects",
            http_status=422,
        )
    return items


def _statement_to_csv(items: list[dict[str, object]]) -> bytes:
    # Fee and tax columns are present only when the provider's export carries them.
    with_fees = any("feeAmount" in item or "taxAmount" in item for item in items)
    columns = (*_HEADER, "feeAmount", "taxAmount") if with_fees else _HEADER
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(columns)
    for item in items:
        writer.writerow(["" if item.get(column) is None else item[column] for column in columns])
    return out.getvalue().encode()


type EnvironmentScope = tuple[uuid.UUID, uuid.UUID]


def _active_environments(
    session: Session, start: datetime, end: datetime
) -> list[EnvironmentScope]:
    return [
        (row.organisation_id, row.id)
        for row in session.execute(
            select(Environment.organisation_id, Environment.id)
            .where(
                Environment.status == "ACTIVE",
                Environment.id.in_(
                    select(ProviderOperation.environment_id).where(
                        ProviderOperation.created_at >= start, ProviderOperation.created_at < end
                    )
                ),
            )
            .order_by(Environment.id)
        )
    ]


def _partition_items(
    session: Session, items: list[dict[str, object]], pending: set[EnvironmentScope]
) -> dict[EnvironmentScope, list[dict[str, object]]]:
    stable_keys = {key for item in items if isinstance(key := item.get("stableKey"), str)}
    owners: dict[str, set[EnvironmentScope]] = defaultdict(set)
    for key, organisation_id, environment_id in session.execute(
        select(
            ProviderOperation.stable_provider_key,
            ProviderOperation.organisation_id,
            ProviderOperation.environment_id,
        ).where(ProviderOperation.stable_provider_key.in_(stable_keys))
    ):
        owners[key].add((organisation_id, environment_id))

    partition: dict[EnvironmentScope, list[dict[str, object]]] = defaultdict(list)
    for item in items:
        key = item.get("stableKey")
        if isinstance(key, str) and len(owners.get(key, ())) == 1:
            (owner,) = owners[key]
            if owner in pending:
                partition[owner].append(item)
    return partition


def run_daily_statement_import(
    factory: sessionmaker[Session],
    *,
    fetch: StatementFetcher,
    now: datetime | None = None,
) -> int:
    """Import yesterday's statement where it has not been imported yet. Returns imports created."""
    day, start, end = previous_utc_day(now or datetime.now(UTC))
    source_reference = f"{SCOPED_AUTO_SOURCE_PREFIX}{day.isoformat()}"
    with factory() as session, session.begin():
        targets = _active_environments(session, start, end)
        done = {
            row
            for row in session.scalars(
                select(StatementImport.environment_id).where(
                    StatementImport.source_reference == source_reference
                )
            )
        }
    pending = [(org, env) for org, env in targets if env not in done]
    if not pending:
        return 0
    items = _statement_items(fetch(f"{AUTO_SOURCE_PREFIX}{day.isoformat()}", start, end))
    with factory() as session, session.begin():
        partition = _partition_items(session, items, set(pending))
    created = 0
    for organisation_id, environment_id in pending:
        try:
            csv_bytes = _statement_to_csv(partition.get((organisation_id, environment_id), []))
            digest = hashlib.sha256(csv_bytes).digest()
            with (
                tempfile.SpooledTemporaryFile() as body,
                factory() as session,
                session.begin(),
            ):
                body.write(csv_bytes)
                body.seek(0)
                result = import_streamed_statement_as_system(
                    session,
                    organisation_id=organisation_id,
                    environment_id=environment_id,
                    provider="PAYMENT_PROVIDER",
                    source_reference=source_reference,
                    period_start=start,
                    period_end=end,
                    body=body,
                    sha256=digest,
                )
                created += int(result.created)
        except Exception:
            logger.exception("daily statement import failed for environment %s", environment_id)
    return created
