"""Single broker-less scheduler for every RelayPay background batch.

PostgreSQL is the only correctness authority: each batch claims leased work
with row locks (``SKIP LOCKED`` plus lease tokens), so a crashed poller simply
restarts and reclaims. There is no broker — one process owns the whole
schedule below, time-gated at the cadences the platform was shipped with.
"""

import json
import logging
import time
from collections.abc import Iterator
from datetime import UTC, datetime

import httpx
from relaypay.agent_runtime.events import RedpandaPublisher, event_due, publish_one
from relaypay.config import Settings, get_settings
from relaypay.connectors.service import claim_inbound_webhook, process_inbound_claim
from relaypay.database import build_engine, build_session_factory
from relaypay.event_delivery.delivery import HTTPWebhookTransport, run_delivery_batch
from relaypay.event_delivery.materializer import materialize_deliveries
from relaypay.identity.rate_limit import prune_rate_limit_state
from relaypay.mock_commerce.service import synchronize_event
from relaypay.mock_provider.service import STATEMENT_END_MARKER
from relaypay.observability.metrics import (
    observe_worker_task,
    operations_metrics,
    start_worker_metrics_server,
)
from relaypay.observability.telemetry import configure_logging, configure_tracing
from relaypay.payments.expiry import expire_authorizations
from relaypay.payouts.service import HTTPBankTransport, run_payout_batch
from relaypay.proof.crashpoints import maybe_crash
from relaypay.provider_operations.recovery import run_recovery_batch
from relaypay.provider_operations.service import HTTPProviderTransport
from relaypay.psp.applier import run_psp_event_batch
from relaypay.reconciliation.schedule import run_daily_statement_import
from relaypay.reconciliation.service import run_reconciliation_batch
from relaypay.settlement_intelligence.execution import run_forecast_batch
from relaypay.subscriptions.execution import run_recovery_action_batch
from relaypay.subscriptions.network import HTTPCommunicationNetwork, HTTPRecurringPaymentNetwork
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

logger = logging.getLogger(__name__)

# Seconds between runs of each batch; cadences preserved from the shipped
# beat schedule. Every task is a periodic authoritative scan of PostgreSQL.
SCHEDULE_SECONDS: dict[str, float] = {
    "recover_provider_operations": 1.0,
    "materialize_webhook_deliveries": 1.0,
    "deliver_webhooks": 1.0,
    "reconcile_statements": 1.0,
    "dispatch_payouts": 1.0,
    "run_subscription_recovery": 1.0,
    "process_inbound_webhooks": 2.0,
    "record_settlement_forecasts": 3600.0,
    "expire_authorizations": 5.0,
    "apply_psp_events": 1.0,
    "prune_rate_limit_state": 600.0,
    "import_daily_statements": 3600.0,
}
# Runs at the end of every round, after the scheduled tasks.
PUBLISH_TASK = "publish_business_events"
OUTBOX_DRAIN_CAP = 100
# How long one row lock may hold up the whole schedule. The work is retried on a later round.
LOCK_TIMEOUT_SECONDS = 5
# Inbound webhooks are claimed at most this many per tick. An unbounded drain lets a steady
# arrival stream hold one tick in the claim loop, starving the safety tasks scheduled after it;
# the remainder is picked up at the next due tick.
INBOUND_CLAIMS_PER_BATCH = 25


@observe_worker_task("recover_provider_operations")
def _recover_provider_operations(factory: sessionmaker[Session], settings: Settings) -> int:
    return run_recovery_batch(
        factory,
        provider_account_id=settings.PROVIDER_ACCOUNT_ID,
        provider_signing_secret=settings.PROVIDER_SIGNING_SECRET.get_secret_value(),
        transport=HTTPProviderTransport(base_url=settings.PROVIDER_BASE_URL),
        not_found_grace_seconds=settings.PROVIDER_NOT_FOUND_GRACE_SECONDS,
        pending_deadline_seconds=settings.PROVIDER_PENDING_DEADLINE_SECONDS,
    )


@observe_worker_task("materialize_webhook_deliveries")
def _materialize_webhook_deliveries(factory: sessionmaker[Session], settings: Settings) -> int:
    del settings
    return materialize_deliveries(factory)


@observe_worker_task("deliver_webhooks")
def _deliver_webhooks(factory: sessionmaker[Session], settings: Settings) -> int:
    receiver_url = f"{settings.RECEIVER_BASE_URL.rstrip('/')}/webhooks/relaypay"
    return run_delivery_batch(
        factory,
        encryption_key=settings.WEBHOOK_SECRET_ENCRYPTION_KEY.get_secret_value(),
        transport=HTTPWebhookTransport(allowed_url=receiver_url),
    )


@observe_worker_task("reconcile_statements")
def _reconcile_statements(factory: sessionmaker[Session], settings: Settings) -> int:
    del settings
    return run_reconciliation_batch(factory)


@observe_worker_task("dispatch_payouts")
def _dispatch_payouts(factory: sessionmaker[Session], settings: Settings) -> int:
    return run_payout_batch(
        factory,
        bank_account_id=settings.BANK_ACCOUNT_ID,
        bank_signing_secret=settings.BANK_SIGNING_SECRET.get_secret_value(),
        transport=HTTPBankTransport(base_url=settings.BANK_BASE_URL),
        not_found_grace_seconds=settings.PROVIDER_NOT_FOUND_GRACE_SECONDS,
    )


@observe_worker_task("run_subscription_recovery")
def _run_subscription_recovery(factory: sessionmaker[Session], settings: Settings) -> int:
    return run_recovery_action_batch(
        factory,
        communication_network=HTTPCommunicationNetwork(settings.RECOVERY_NETWORK_BASE_URL),
        payment_network=HTTPRecurringPaymentNetwork(settings.RECOVERY_NETWORK_BASE_URL),
    )


@observe_worker_task("process_inbound_webhooks")
def _process_inbound_webhooks(
    factory: sessionmaker[Session],
    commerce_factory: sessionmaker[Session],
    *,
    max_claims: int = INBOUND_CLAIMS_PER_BATCH,
) -> int:
    processed = 0
    while processed < max_claims and (claim := claim_inbound_webhook(factory)) is not None:
        process_inbound_claim(
            factory,
            claim,
            handler=lambda payload, event_id: synchronize_event(
                commerce_factory, payload, event_id
            ),
        )
        processed += 1
    return processed


@observe_worker_task("record_settlement_forecasts")
def _record_settlement_forecasts(factory: sessionmaker[Session], settings: Settings) -> int:
    del settings
    return run_forecast_batch(factory)


class KeptPublisher:
    """The Kafka producer kept from round to round, because connecting takes 0.1 s."""

    def __init__(self) -> None:
        self.current: RedpandaPublisher | None = None

    def close(self) -> None:
        publisher, self.current = self.current, None
        if publisher is not None:
            publisher.close()


def _publish_business_events(
    factory: sessionmaker[Session], settings: Settings, kept: KeptPublisher
) -> int:
    # Be connected before claiming. An event that is claimed but cannot be sent waits out a
    # backoff, so a broker outage would make it late and let newer events overtake it.
    if kept.current is not None and not kept.current.connected():
        kept.close()
    if kept.current is None:
        if not event_due(factory, now=datetime.now(UTC)):
            return 0
        kept.current = RedpandaPublisher(settings.REDPANDA_BROKERS)
    published = 0
    try:
        while published < OUTBOX_DRAIN_CAP and publish_one(
            factory, kept.current, now=datetime.now(UTC)
        ):
            published += 1
    except Exception:
        # The failed record may still sit in this producer, which must not send it later.
        kept.close()
        raise
    return published


def poll_once(
    settings: Settings,
    *,
    factory: sessionmaker[Session] | None = None,
    commerce_factory: sessionmaker[Session] | None = None,
    due: dict[str, float] | None = None,
    publisher: KeptPublisher | None = None,
) -> dict[str, int]:
    """Run due batches independently and advance only their own deadlines.

    Callers that pass persistent factories and a publisher avoid per-tick churn; standalone callers
    get disposable ones. Ordinary batch failures are logged without starving later tasks.
    """
    owned_relay_engine: Engine | None = None
    owned_commerce_engine: Engine | None = None
    if factory is None:
        owned_relay_engine = build_engine(
            settings.RELAYPAY_DATABASE_URL.get_secret_value(),
            application_name="relaypay-postgres-poller",
        )
        factory = build_session_factory(owned_relay_engine)
    if commerce_factory is None:
        owned_commerce_engine = build_engine(
            settings.COMMERCE_DATABASE_URL.get_secret_value(),
            application_name="relaypay-inbound-commerce",
        )
        commerce_factory = build_session_factory(owned_commerce_engine)
    kept = publisher or KeptPublisher()
    try:
        now = time.monotonic()
        results: dict[str, int] = {}
        for task in SCHEDULE_SECONDS:
            if due is not None and now < due.get(task, 0.0):
                continue
            try:
                if task == "process_inbound_webhooks":
                    results[task] = _process_inbound_webhooks(factory, commerce_factory)
                else:
                    results[task] = _RUNNERS[task](factory, settings)
            except Exception:
                logger.exception("postgres_poller_task_failed task=%s", task)
            finally:
                if due is not None:
                    due[task] = time.monotonic() + SCHEDULE_SECONDS[task]
            maybe_crash("poller.between_tasks")
        with operations_metrics().worker_timer(PUBLISH_TASK):
            results["published"] = _publish_business_events(factory, settings, kept)
        return results
    finally:
        if publisher is None:
            kept.close()
        if owned_relay_engine is not None:
            owned_relay_engine.dispose()
        if owned_commerce_engine is not None:
            owned_commerce_engine.dispose()


@observe_worker_task("expire_authorizations")
def _expire_authorizations(factory: sessionmaker[Session], settings: Settings) -> int:
    return expire_authorizations(factory)


@observe_worker_task("apply_psp_events")
def _apply_psp_events(factory: sessionmaker[Session], settings: Settings) -> int:
    return run_psp_event_batch(factory, provider_account_id=settings.PROVIDER_ACCOUNT_ID)


@observe_worker_task("prune_rate_limit_state")
def _prune_rate_limit_state(factory: sessionmaker[Session], settings: Settings) -> int:
    del settings
    return prune_rate_limit_state(factory)


@observe_worker_task("import_daily_statements")
def _import_daily_statements(factory: sessionmaker[Session], settings: Settings) -> int:
    if not settings.AUTO_STATEMENT_IMPORT_ENABLED:
        return 0
    base_url = settings.PROVIDER_BASE_URL.rstrip("/")

    def fetch(source_reference: str, start: datetime, end: datetime) -> Iterator[dict[str, object]]:
        with httpx.stream(
            "POST",
            f"{base_url}/control/statements/stream",
            headers={"X-Provider-Control": settings.PROVIDER_CONTROL_SECRET.get_secret_value()},
            json={
                "accountId": settings.PROVIDER_ACCOUNT_ID,
                "sourceReference": source_reference,
                "periodStart": start.isoformat(),
                "periodEnd": end.isoformat(),
            },
            timeout=30.0,
        ) as response:
            response.raise_for_status()
            yield from statement_rows(response.iter_lines())

    return run_daily_statement_import(factory, fetch=fetch)


def statement_rows(lines: Iterator[str]) -> Iterator[dict[str, object]]:
    """Yield streamed statement rows, refusing a stream that lacks its end marker.

    A provider error after the 200 response ends the body early but cleanly, so only the
    marker and its row count show the statement is whole. Raising here stops the daily import
    before it records the day, so the next run fetches it again.
    """
    count = 0
    ended = False
    for line in lines:
        if ended:
            raise ValueError("Provider statement has rows after its end marker")
        item = json.loads(line)
        if not isinstance(item, dict):
            raise ValueError("Provider statement row must be an object")
        if STATEMENT_END_MARKER in item:
            if item.get(STATEMENT_END_MARKER) is not True or item.get("itemCount") != count:
                raise ValueError("Provider statement end marker does not match the rows sent")
            ended = True
            continue
        count += 1
        yield item
    if not ended:
        raise ValueError("Provider statement ended before its end marker")


_RUNNERS = {
    "recover_provider_operations": _recover_provider_operations,
    "materialize_webhook_deliveries": _materialize_webhook_deliveries,
    "deliver_webhooks": _deliver_webhooks,
    "reconcile_statements": _reconcile_statements,
    "dispatch_payouts": _dispatch_payouts,
    "run_subscription_recovery": _run_subscription_recovery,
    "record_settlement_forecasts": _record_settlement_forecasts,
    "expire_authorizations": _expire_authorizations,
    "apply_psp_events": _apply_psp_events,
    "prune_rate_limit_state": _prune_rate_limit_state,
    "import_daily_statements": _import_daily_statements,
}


def main() -> None:
    settings = get_settings()
    configure_logging(settings)
    configure_tracing(settings, service_name="relaypay-poller")
    for task in (*SCHEDULE_SECONDS, PUBLISH_TASK):
        operations_metrics().worker_failures.labels(task)
    start_worker_metrics_server(settings.PROMETHEUS_WORKER_PORT)
    engine = build_engine(
        settings.RELAYPAY_DATABASE_URL.get_secret_value(),
        application_name="relaypay-postgres-poller",
        lock_timeout_seconds=LOCK_TIMEOUT_SECONDS,
    )
    commerce_engine = build_engine(
        settings.COMMERCE_DATABASE_URL.get_secret_value(),
        application_name="relaypay-inbound-commerce",
        lock_timeout_seconds=LOCK_TIMEOUT_SECONDS,
    )
    factory = build_session_factory(engine)
    commerce_factory = build_session_factory(commerce_engine)
    next_due: dict[str, float] = {}
    publisher = KeptPublisher()
    try:
        while True:
            try:
                poll_once(
                    settings,
                    factory=factory,
                    commerce_factory=commerce_factory,
                    due=next_due,
                    publisher=publisher,
                )
            except Exception:
                logger.exception("postgres_poller_iteration_failed")
            operations_metrics().poller_last_round.set_to_current_time()
            time.sleep(1)
    finally:
        publisher.close()
        commerce_engine.dispose()
        engine.dispose()


if __name__ == "__main__":
    main()
