import logging
import random
import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from relaypay.ids import new_uuid
from relaypay.observability.metrics import OperationsMetrics, http_method_label
from relaypay.observability.models import RequestLog

logger = logging.getLogger("relaypay.operations")

# Pruning sorts the whole request log to find the retention tail, so it runs
# probabilistically instead of on every write; the retention bound stays soft
# by at most the rows accrued between prunes.
_PRUNE_PROBABILITY = 0.01

# This runs on every API request. SQLAlchemy never caches a PostgreSQL ``insert()`` (it sets
# ``inherit_cache = False`` because of ON CONFLICT), so it would compile the upsert each time.
_RECORD_REQUEST = text("""
WITH rollup AS (
    INSERT INTO usage_rollups AS r (
        id, bucket_start, scope_key, method, route, status_class,
        request_count, duration_ms_total, duration_ms_max
    ) VALUES (
        :rollup_id, :bucket_start, :scope_key, :method, :route, :status_class,
        1, :duration_ms, :duration_ms
    )
    ON CONFLICT (bucket_start, scope_key, method, route, status_class) DO UPDATE SET
        request_count = r.request_count + 1,
        duration_ms_total = r.duration_ms_total + excluded.duration_ms_total,
        duration_ms_max = greatest(r.duration_ms_max, excluded.duration_ms_max),
        updated_at = :recorded_at
)
INSERT INTO request_logs (
    id, request_id, organisation_id, environment_id, method, route, status_code, duration_ms
) VALUES (
    :log_id, :request_id, :organisation_id, :environment_id, :method, :route, :status_code,
    :duration_ms
)
""")


def _hour_bucket(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def record_request(
    factory: sessionmaker[Session],
    *,
    request_id: str,
    organisation_id: uuid.UUID | None,
    environment_id: uuid.UUID | None,
    method: str,
    route: str,
    status_code: int,
    duration_ms: int,
    retention: int,
    recorded_at: datetime | None = None,
) -> None:
    """Persist bounded metadata and a durable rollup after the response is produced."""

    now = recorded_at or datetime.now(UTC)
    with factory() as session, session.begin():
        session.execute(
            _RECORD_REQUEST,
            {
                "log_id": new_uuid(),
                "rollup_id": new_uuid(),
                "request_id": request_id[:96],
                "organisation_id": organisation_id,
                "environment_id": environment_id,
                "scope_key": f"{organisation_id or 'anonymous'}:{environment_id or 'none'}",
                "method": http_method_label(method)[:12],
                "route": route[:256],
                "status_code": status_code,
                "status_class": f"{status_code // 100}xx",
                "duration_ms": max(0, duration_ms),
                "bucket_start": _hour_bucket(now),
                "recorded_at": now,
            },
        )
        if random.random() < _PRUNE_PROBABILITY:  # noqa: S311 -- retention coin flip, not crypto
            oldest_to_keep = (
                select(RequestLog.id)
                .order_by(RequestLog.created_at.desc(), RequestLog.id.desc())
                .offset(retention)
            )
            session.execute(delete(RequestLog).where(RequestLog.id.in_(oldest_to_keep)))


def emit_structured_audit(
    *,
    audit_id: str,
    action: str,
    actor_type: str,
    actor_id: uuid.UUID | None,
    organisation_id: uuid.UUID | None,
    environment_id: uuid.UUID | None,
    target_type: str,
    target_id: str,
) -> None:
    logger.info(
        "audit action=%s audit_id=%s actor_type=%s actor_id=%s organisation_id=%s "
        "environment_id=%s target_type=%s target_id=%s",
        action,
        audit_id,
        actor_type,
        actor_id,
        organisation_id,
        environment_id,
        target_type,
        target_id,
    )


def refresh_operational_gauges(session: Session, metrics: OperationsMetrics) -> None:
    """Refresh database-authoritative queue, mismatch, and circuit gauges."""

    from relaypay.connectors.models import Connector
    from relaypay.event_delivery.models import WebhookDelivery
    from relaypay.payouts.models import Payout
    from relaypay.provider_operations.models import ProviderOperation
    from relaypay.reconciliation.models import ReconciliationMismatch
    from relaypay.reconciliation.visibility import VISIBLE_MISMATCH_SQL

    for status in ("OPEN", "ACKNOWLEDGED", "RESOLVED"):
        count = session.scalar(
            select(func.count())
            .select_from(ReconciliationMismatch)
            .where(ReconciliationMismatch.workflow_status == status, text(VISIBLE_MISMATCH_SQL))
        )
        metrics.mismatches.labels(status.lower()).set(count or 0)
    queue_queries = {
        "provider_recovery": select(func.count())
        .select_from(ProviderOperation)
        .where(ProviderOperation.status.in_(("PROCESSING", "REQUIRES_REVIEW"))),
        "webhook_delivery": select(func.count())
        .select_from(WebhookDelivery)
        .where(WebhookDelivery.status == "PENDING"),
        "payout": select(func.count())
        .select_from(Payout)
        .where(Payout.status.in_(("PROCESSING", "REQUIRES_REVIEW"))),
    }
    for queue, query in queue_queries.items():
        metrics.claim_depth.labels(queue).set(session.scalar(query) or 0)
    connectors = list(session.execute(select(Connector.public_id, Connector.circuit_state)))
    for connector_id, current_state in connectors:
        for state in ("CLOSED", "OPEN"):
            metrics.circuit_state.labels(connector_id, state.lower()).set(
                1 if current_state == state else 0
            )
