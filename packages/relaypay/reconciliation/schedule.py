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
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from itertools import batched
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from relaypay.errors import RelayPayError
from relaypay.identity.models import Environment
from relaypay.provider_operations.models import ProviderOperation
from relaypay.reconciliation.models import StatementImport
from relaypay.reconciliation.scale import (
    MAX_STREAMED_BYTES,
    MAX_STREAMED_ITEMS,
    import_streamed_statement_as_system,
)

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

_OWNERSHIP_BATCH_SIZE = 1000
_STREAM_COLUMNS = (*_HEADER, "feeAmount", "taxAmount")

# Each item comes from the provider's streamed snapshot.
StatementFetcher = Callable[[str, datetime, datetime], Iterable[dict[str, object]]]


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


def _environments_with_local_activity(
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
    session: Session, items: tuple[dict[str, object], ...], pending: set[EnvironmentScope]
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
    """Discover owners from provider rows and import the previous UTC day once per tenant."""
    day, start, end = previous_utc_day(now or datetime.now(UTC))
    source_reference = f"{SCOPED_AUTO_SOURCE_PREFIX}{day.isoformat()}"
    with factory() as session, session.begin():
        active = set(
            session.execute(
                select(Environment.organisation_id, Environment.id).where(
                    Environment.status == "ACTIVE"
                )
            )
            .tuples()
            .all()
        )
        done = set(
            session.scalars(
                select(StatementImport.environment_id).where(
                    StatementImport.source_reference == source_reference
                )
            )
        )
        pending = {(org, env) for org, env in active if env not in done}
        targets = pending.intersection(_environments_with_local_activity(session, start, end))
    if not pending:
        return 0

    with tempfile.TemporaryDirectory(prefix="relaypay-statement-") as directory:
        paths: dict[EnvironmentScope, Path] = {}
        rows = size = 0
        for batch in batched(
            fetch(f"{AUTO_SOURCE_PREFIX}{day.isoformat()}", start, end), _OWNERSHIP_BATCH_SIZE
        ):
            rows += len(batch)
            if rows > MAX_STREAMED_ITEMS:
                raise RelayPayError(
                    code="INVALID_STATEMENT",
                    message="Provider statement has too many items",
                    http_status=422,
                )
            with factory() as session, session.begin():
                partition = _partition_items(session, batch, pending)
            for scope, items in partition.items():
                path = paths.get(scope)
                with io.StringIO(newline="") as buffer:
                    writer = csv.writer(buffer, lineterminator="\n")
                    if path is None:
                        path = paths[scope] = Path(directory) / f"{scope[1]}.csv"
                        writer.writerow(_STREAM_COLUMNS)
                    writer.writerows(
                        [
                            "" if item.get(column) is None else item[column]
                            for column in _STREAM_COLUMNS
                        ]
                        for item in items
                    )
                    data = buffer.getvalue().encode()
                size += len(data)
                if size > MAX_STREAMED_BYTES:
                    raise RelayPayError(
                        code="INVALID_STATEMENT",
                        message="Provider statement is too large",
                        http_status=422,
                    )
                with path.open("ab") as spool:
                    spool.write(data)
        return _import_partitions(factory, source_reference, start, end, targets, paths)


def _import_partitions(
    factory: sessionmaker[Session],
    source_reference: str,
    start: datetime,
    end: datetime,
    targets: set[EnvironmentScope],
    paths: dict[EnvironmentScope, Path],
) -> int:
    created = 0
    for organisation_id, environment_id in sorted(targets.union(paths)):
        path = paths.get((organisation_id, environment_id))
        try:
            with (
                path.open("rb") if path is not None else io.BytesIO(_statement_to_csv([])) as body,
                factory() as session,
                session.begin(),
            ):
                digest = hashlib.file_digest(body, "sha256").digest()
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
