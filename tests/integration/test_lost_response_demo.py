"""`make demo` stays reproducible on a database other tenants have used.

The demo materializes webhook deliveries for its own tenant only. Unscoped, the materializer
<<<<<<< a4e8680a5496dff6a7414f167ac0f70008f95d2c
takes one batch of 50 recipients in random-UUID order, so another tenant's large backlog usually
pushed the demo's recipient out of the batch and the demo failed after the payment had already
recovered correctly. A small backlog shows the same fault: an unscoped batch would deliver it.
||||||| 9f4ea13
takes one batch of 50 recipients in random-UUID order, so another tenant's backlog of
undelivered recipients usually pushed the demo's recipient out of the batch and the demo failed
after the payment had already recovered correctly.
=======
takes one batch of 500 recipients in random-UUID order, so another tenant's backlog of
undelivered recipients usually pushed the demo's recipient out of the batch and the demo failed
after the payment had already recovered correctly.
>>>>>>> origin/perf/w6-webhook-batch
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from relaypay.config import get_settings
from relaypay.event_delivery.materializer import materialize_deliveries
from relaypay.event_delivery.models import (
    EventRecipient,
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEndpointVersion,
)
from relaypay.ids import new_public_id
from sqlalchemy import delete, exists, func, select
from sqlalchemy.orm import Session, sessionmaker

from scripts.lost_response_demo import run
from tests.integration.test_week3_provider_recovery import (
    DeterministicTransport,
    _authorize,
    _dispatch,
    _new_payment,
)
from tests.support.db import relaypay_factory, require_postgres

pytestmark = pytest.mark.integration

<<<<<<< a4e8680a5496dff6a7414f167ac0f70008f95d2c
BACKLOG = 5  # fits in the materializer's batch of 50, so an unscoped one would take them all
||||||| 9f4ea13
BACKLOG = 120  # well past the materializer's batch of 50
=======
BACKLOG = 1200  # well past the materializer's batch of 500
>>>>>>> origin/perf/w6-webhook-batch


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("lost-response-demo-tests") as session_factory:
        yield session_factory


def _undelivered_backlog(factory: sessionmaker[Session]) -> uuid.UUID:
    """Another tenant with BACKLOG event recipients that have no delivery yet."""
    organisation_id, payment_id = _new_payment(factory)
    with factory() as session, session.begin():
        for _ in range(BACKLOG):
            endpoint = WebhookEndpoint(
                public_id=new_public_id("wh"),
                organisation_id=organisation_id,
                name="Backlog receiver",
                status="ACTIVE",
            )
            session.add(endpoint)
            session.flush()
            session.add(
                WebhookEndpointVersion(
                    public_id=new_public_id("whv"),
                    organisation_id=organisation_id,
                    webhook_endpoint_id=endpoint.id,
                    version=1,
                    url="http://receiver:8002/webhooks/relaypay",
                    encrypted_secret=b"encrypted-test-secret",
                    subscribed_event_types=["payment.authorized.v1"],
                    active_from=datetime.now(UTC) - timedelta(minutes=1),
                )
            )
    operation_id = _authorize(factory, organisation_id, payment_id)
    _dispatch(factory, organisation_id, operation_id, DeterministicTransport())
    with factory() as session, session.begin():
        # Older code stored an event without its deliveries and left them to the materializer.
        session.execute(
            delete(WebhookDelivery).where(WebhookDelivery.organisation_id == organisation_id)
        )
    return organisation_id


def _undelivered(factory: sessionmaker[Session], organisation_id: uuid.UUID) -> int:
    with factory() as session, session.begin():
        return int(
            session.scalar(
                select(func.count())
                .select_from(EventRecipient)
                .where(
                    EventRecipient.organisation_id == organisation_id,
                    ~exists().where(WebhookDelivery.event_recipient_id == EventRecipient.id),
                )
            )
            or 0
        )


def test_demo_proves_the_journey_despite_another_tenants_delivery_backlog(
    factory: sessionmaker[Session],
) -> None:
    backlog_tenant = _undelivered_backlog(factory)
    assert _undelivered(factory, backlog_tenant) == BACKLOG
    try:
        proof = run(get_settings())  # raises if any assertion of the journey fails
        # Catch unscoped materialization even if random recipient ordering lets the demo pass.
        assert _undelivered(factory, backlog_tenant) == BACKLOG
    finally:
        # Leave no recipients behind for tests that materialize without a tenant scope.
        while materialize_deliveries(factory, organisation_id=backlog_tenant):
            pass

    assert _undelivered(factory, backlog_tenant) == 0
    assert proof["stableReplay"] is True
    assert proof["mutationAttempts"] == 1
    assert proof["lookupAttempts"] == 1
    assert proof["deliveredDeliveries"] == 1
    assert proof["operationStatus"] == "SUCCEEDED"
    assert proof["paymentStatus"] == "captured"
