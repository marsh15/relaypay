import hashlib
import hmac
import random
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

import httpx
from sqlalchemy import and_, or_, select, true
from sqlalchemy.orm import Session, sessionmaker

from relaypay.event_delivery.crypto import decrypt_webhook_secret
from relaypay.event_delivery.models import (
    EventRecipient,
    MerchantEvent,
    WebhookDelivery,
    WebhookDeliveryAttempt,
    WebhookEndpoint,
    WebhookEndpointVersion,
)
from relaypay.ids import new_uuid
from relaypay.observability.metrics import operations_metrics
from relaypay.outbound_tls import outbound_tls_context

MAX_ATTEMPTS = 8
RETRY_BASE_SECONDS = 5
RETRY_CAP_SECONDS = 3600
# The poller runs every task in one loop, so a batch stops claiming once this much time has
# passed. A hung receiver then costs one tick at most this plus a single request's timeout.
DELIVERY_TIME_BUDGET_SECONDS = 3.0
# High enough that the time budget ends a backlog's batch first. A lower number only adds sleeps:
# the poller waits a second between rounds.
DELIVERY_BATCH_SIZE = 500


def next_backoff(sequence: int, delivery_id: uuid.UUID) -> timedelta:
    """Delay before retry ``sequence + 1`` after ``sequence`` failed attempts (full jitter).

    The ceiling doubles per attempt from ``RETRY_BASE_SECONDS`` up to ``RETRY_CAP_SECONDS``, and
    the delay is uniform in ``[0, ceiling]``. That spreads retries after a receiver outage instead
    of retrying every failed delivery in lockstep. The draw is seeded by the delivery and attempt
    number, so it is reproducible for a given delivery but differs across deliveries. With 8
    attempts, the worst case rides out about 10 minutes of receiver failure.
    """
    if sequence < 1:
        raise ValueError("backoff applies after at least one failed attempt")
    ceiling = min(RETRY_CAP_SECONDS, RETRY_BASE_SECONDS * 2 ** (sequence - 1))
    rng = random.Random(f"{delivery_id}:{sequence}")  # noqa: S311 - jitter, not security
    return timedelta(milliseconds=rng.randint(0, ceiling * 1000))


@dataclass(frozen=True, slots=True)
class DeliveryClaim:
    delivery_id: uuid.UUID
    lease_token: uuid.UUID


@dataclass(frozen=True, slots=True)
class DeliveryRequest:
    url: str
    event_id: str
    event_bytes: bytes
    event_sha256: bytes
    secret: str | None
    endpoint_active: bool = True


@dataclass(frozen=True, slots=True)
class DeliveryResponse:
    status_code: int


class WebhookTransport(Protocol):
    def send(self, *, url: str, body: bytes, headers: dict[str, str]) -> DeliveryResponse: ...


class HTTPWebhookTransport:
    def __init__(self, *, allowed_url: str, timeout_seconds: float = 3.0) -> None:
        self._allowed_url = allowed_url
        self._timeout = timeout_seconds

    def send(self, *, url: str, body: bytes, headers: dict[str, str]) -> DeliveryResponse:
        if url != self._allowed_url:
            raise ValueError("webhook destination is not allowlisted")
        response = httpx.post(
            url,
            content=body,
            headers=headers,
            timeout=self._timeout,
            verify=outbound_tls_context(),
            follow_redirects=False,
        )
        return DeliveryResponse(status_code=response.status_code)


def claim_delivery(
    factory: sessionmaker[Session],
    *,
    lease_seconds: int = 30,
    organisation_id: uuid.UUID | None = None,
    delivery_id: uuid.UUID | None = None,
) -> DeliveryClaim | None:
    now = datetime.now(UTC)
    with factory() as session, session.begin():
        delivery = session.scalar(
            select(WebhookDelivery)
            .where(
                WebhookDelivery.organisation_id == organisation_id
                if organisation_id is not None
                else true(),
                WebhookDelivery.id == delivery_id if delivery_id is not None else true(),
                or_(
                    and_(
                        WebhookDelivery.status == "PENDING",
                        WebhookDelivery.next_attempt_at <= now,
                    ),
                    and_(
                        WebhookDelivery.status == "DELIVERING",
                        WebhookDelivery.lease_expires_at <= now,
                    ),
                ),
            )
            .order_by(WebhookDelivery.next_attempt_at, WebhookDelivery.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if delivery is None:
            return None
        token = new_uuid()
        delivery.status = "DELIVERING"
        delivery.lease_token = token
        delivery.lease_expires_at = now + timedelta(seconds=lease_seconds)
        return DeliveryClaim(delivery.id, token)


def _load_request(
    factory: sessionmaker[Session], claim: DeliveryClaim, *, encryption_key: str
) -> DeliveryRequest | None:
    with factory() as session, session.begin():
        row = session.execute(
            select(MerchantEvent, WebhookEndpointVersion, WebhookEndpoint.status)
            .select_from(WebhookDelivery)
            .join(EventRecipient, EventRecipient.id == WebhookDelivery.event_recipient_id)
            .join(MerchantEvent, MerchantEvent.id == EventRecipient.merchant_event_id)
            .join(
                WebhookEndpointVersion,
                WebhookEndpointVersion.id == EventRecipient.endpoint_version_id,
            )
            .join(WebhookEndpoint, WebhookEndpoint.id == WebhookEndpointVersion.webhook_endpoint_id)
            .where(
                WebhookDelivery.id == claim.delivery_id,
                WebhookDelivery.status == "DELIVERING",
                WebhookDelivery.lease_token == claim.lease_token,
            )
        ).one_or_none()
        if row is None:
            return None
        event, version, endpoint_status = row
        try:
            secret = decrypt_webhook_secret(version.encrypted_secret, encryption_key)
        except ValueError:
            secret = None
        return DeliveryRequest(
            version.url,
            event.public_id,
            event.event_bytes,
            event.event_sha256,
            secret,
            endpoint_status == "ACTIVE",
        )


def _classify(status: int | None) -> str:
    if status is None:
        return "TRANSPORT_ERROR"
    if 200 <= status < 300:
        return "ACKNOWLEDGED"
    if status in (408, 429) or status >= 500:
        return "RETRYABLE"
    return "PERMANENT"


def _record_attempt(
    factory: sessionmaker[Session],
    claim: DeliveryClaim,
    request: DeliveryRequest,
    *,
    timestamp: int,
    status_code: int | None,
    result: str,
    started_at: datetime,
    safe_error_code: str | None,
    force_dead_letter: bool = False,
) -> bool:
    now = datetime.now(UTC)
    metric_outcome = ""
    with factory() as session, session.begin():
        delivery = session.scalar(
            select(WebhookDelivery)
            .where(
                WebhookDelivery.id == claim.delivery_id,
                WebhookDelivery.status == "DELIVERING",
                WebhookDelivery.lease_token == claim.lease_token,
            )
            .with_for_update()
        )
        if delivery is None:
            return False
        sequence = delivery.attempt_count + 1
        attempt = WebhookDeliveryAttempt(
            id=new_uuid(),
            organisation_id=delivery.organisation_id,
            environment_id=delivery.environment_id,
            webhook_delivery_id=delivery.id,
            sequence=sequence,
            lease_token=claim.lease_token,
            request_timestamp=timestamp,
            event_sha256=request.event_sha256,
            response_http_status=status_code,
            result=result,
            safe_error_code=safe_error_code,
            started_at=started_at,
            completed_at=now,
        )
        session.add(attempt)
        session.flush([attempt])
        delivery.attempt_count = sequence
        delivery.lease_token = None
        delivery.lease_expires_at = None
        if result == "ACKNOWLEDGED":
            delivery.status = "DELIVERED"
            delivery.delivered_at = now
            metric_outcome = "success"
        elif force_dead_letter or result == "PERMANENT" or sequence >= MAX_ATTEMPTS:
            delivery.status = "DEAD_LETTER"
            delivery.dead_lettered_at = now
            metric_outcome = "dead_letter"
        else:
            delivery.status = "PENDING"
            delivery.next_attempt_at = now + next_backoff(sequence, delivery.id)
            metric_outcome = "retry"
    operations_metrics().webhooks.labels(metric_outcome).inc()
    return True


def deliver_claim(
    factory: sessionmaker[Session],
    claim: DeliveryClaim,
    *,
    encryption_key: str,
    transport: WebhookTransport,
) -> bool:
    request = _load_request(factory, claim, encryption_key=encryption_key)
    if request is None:
        return False
    if request.secret is None or not request.endpoint_active:
        return _record_attempt(
            factory,
            claim,
            request,
            timestamp=int(datetime.now(UTC).timestamp()),
            status_code=None,
            result="TRANSPORT_ERROR",
            started_at=datetime.now(UTC),
            safe_error_code=(
                "WEBHOOK_SECRET_UNREADABLE"
                if request.endpoint_active
                else "WEBHOOK_ENDPOINT_DISABLED"
            ),
            force_dead_letter=True,
        )
    timestamp = int(datetime.now(UTC).timestamp())
    signature = hmac.new(
        request.secret.encode(), f"{timestamp}.".encode() + request.event_bytes, hashlib.sha256
    ).hexdigest()
    started_at = datetime.now(UTC)
    status: int | None = None
    safe_error: str | None = None
    try:
        status = transport.send(
            url=request.url,
            body=request.event_bytes,
            headers={
                "Content-Type": "application/json",
                "X-RelayPay-Event-Id": request.event_id,
                "X-RelayPay-Timestamp": str(timestamp),
                "X-RelayPay-Signature": f"v1={signature}",
            },
        ).status_code
    except Exception:
        safe_error = "WEBHOOK_TRANSPORT_ERROR"
    return _record_attempt(
        factory,
        claim,
        request,
        timestamp=timestamp,
        status_code=status,
        result=_classify(status),
        started_at=started_at,
        safe_error_code=safe_error,
    )


def run_delivery_batch(
    factory: sessionmaker[Session],
    *,
    encryption_key: str,
    transport: WebhookTransport,
    batch_size: int = DELIVERY_BATCH_SIZE,
    time_budget_seconds: float = DELIVERY_TIME_BUDGET_SECONDS,
) -> int:
    """Send due deliveries within one tick's time budget; at least one is always attempted."""
    processed = 0
    deadline = time.monotonic() + time_budget_seconds
    for attempted in range(batch_size):
        if attempted and time.monotonic() >= deadline:
            break
        claim = claim_delivery(factory)
        if claim is None:
            break
        if deliver_claim(factory, claim, encryption_key=encryption_key, transport=transport):
            processed += 1
    return processed
