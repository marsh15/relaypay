import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from relaypay.database import build_engine, build_session_factory
from relaypay.event_delivery.materializer import (
    materialize_deliveries,
    materialize_delivery_batch,
)
from relaypay.event_delivery.models import (
    EventRecipient,
    MerchantEvent,
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEndpointVersion,
)
from relaypay.event_delivery.service import _store_event, append_merchant_event
from relaypay.identity.models import Environment, Organisation
from relaypay.ids import new_public_id
from relaypay.payments.models import PaymentIntent
from relaypay.provider_operations.models import ProviderOperation
from sqlalchemy import delete, func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from tests.integration.test_week3_provider_recovery import (
    DeterministicTransport,
    _authorize,
    _dispatch,
    _new_payment,
)
from tests.support.db import relaypay_database_url

pytestmark = pytest.mark.integration

DATABASE_URL = relaypay_database_url()


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    engine = build_engine(DATABASE_URL, application_name="event-delivery-schema-tests")
    resolved = build_session_factory(engine)
    yield resolved
    engine.dispose()


def _endpoint_version(
    factory: sessionmaker[Session],
) -> tuple[uuid.UUID, uuid.UUID, datetime]:
    active_from = datetime.now(UTC)
    with factory() as session, session.begin():
        organisation = Organisation(
            public_id=new_public_id("org"), name="Delivery schema tests", status="ACTIVE"
        )
        session.add(organisation)
        session.flush()
        endpoint = WebhookEndpoint(
            public_id=new_public_id("wh"),
            organisation_id=organisation.id,
            name="Bundled receiver",
            status="ACTIVE",
        )
        session.add(endpoint)
        session.flush()
        version = WebhookEndpointVersion(
            public_id=new_public_id("whv"),
            organisation_id=organisation.id,
            webhook_endpoint_id=endpoint.id,
            version=1,
            url="http://receiver:8002/webhooks/relaypay",
            encrypted_secret=b"encrypted-test-secret",
            subscribed_event_types=[
                "payment.authorized.v1",
                "payment.captured.v1",
                "refund.succeeded.v1",
            ],
            active_from=active_from,
        )
        session.add(version)
        session.flush()
        return endpoint.id, version.id, active_from


def test_endpoint_version_is_immutable_except_for_one_way_closure(
    factory: sessionmaker[Session],
) -> None:
    _, version_id, active_from = _endpoint_version(factory)

    with pytest.raises(DBAPIError), factory() as session, session.begin():
        version = session.get(WebhookEndpointVersion, version_id)
        assert version is not None
        version.url = "http://attacker.invalid/webhook"

    closed_at = active_from + timedelta(hours=1)
    with factory() as session, session.begin():
        version = session.get(WebhookEndpointVersion, version_id)
        assert version is not None
        version.active_until = closed_at

    with pytest.raises(DBAPIError), factory() as session, session.begin():
        version = session.get(WebhookEndpointVersion, version_id)
        assert version is not None
        version.active_until = closed_at + timedelta(hours=1)

    with pytest.raises(DBAPIError), factory() as session, session.begin():
        version = session.get(WebhookEndpointVersion, version_id)
        assert version is not None
        session.delete(version)


def test_endpoint_version_rejects_cross_tenant_binding(
    factory: sessionmaker[Session],
) -> None:
    endpoint_id, _, active_from = _endpoint_version(factory)
    with factory() as session, session.begin():
        other = Organisation(public_id=new_public_id("org"), name="Other tenant", status="ACTIVE")
        session.add(other)
        session.flush()
        other_id = other.id

    with pytest.raises(DBAPIError), factory() as session, session.begin():
        session.add(
            WebhookEndpointVersion(
                public_id=new_public_id("whv"),
                organisation_id=other_id,
                webhook_endpoint_id=endpoint_id,
                version=2,
                url="http://receiver:8002/webhooks/relaypay",
                encrypted_secret=b"encrypted-test-secret",
                subscribed_event_types=["payment.captured.v1"],
                active_from=active_from,
            )
        )


def _active_version(factory: sessionmaker[Session], organisation_id: uuid.UUID) -> uuid.UUID:
    with factory() as session, session.begin():
        endpoint = WebhookEndpoint(
            public_id=new_public_id("wh"),
            organisation_id=organisation_id,
            name="Bundled receiver",
            status="ACTIVE",
        )
        session.add(endpoint)
        session.flush()
        version = WebhookEndpointVersion(
            public_id=new_public_id("whv"),
            organisation_id=organisation_id,
            webhook_endpoint_id=endpoint.id,
            version=1,
            url="http://receiver:8002/webhooks/relaypay",
            encrypted_secret=b"encrypted-test-secret",
            subscribed_event_types=["payment.authorized.v1"],
            active_from=datetime.now(UTC) - timedelta(minutes=1),
        )
        session.add(version)
        session.flush()
        return version.id


def test_event_only_snapshots_endpoints_in_its_environment(factory: sessionmaker[Session]) -> None:
    organisation_id, payment_public_id = _new_payment(factory)
    operation_public_id = _authorize(factory, organisation_id, payment_public_id)
    with factory() as session, session.begin():
        payment = session.scalar(
            select(PaymentIntent).where(PaymentIntent.public_id == payment_public_id)
        )
        assert payment is not None
        operation = session.scalar(
            select(ProviderOperation).where(ProviderOperation.public_id == operation_public_id)
        )
        assert operation is not None
        other = session.scalar(
            select(Environment).where(
                Environment.organisation_id == organisation_id,
                Environment.id != payment.environment_id,
            )
        )
        assert other is not None
        endpoint = WebhookEndpoint(
            public_id=new_public_id("wh"),
            organisation_id=organisation_id,
            environment_id=other.id,
            name="Other environment",
            status="ACTIVE",
        )
        session.add(endpoint)
        session.flush()
        version = WebhookEndpointVersion(
            public_id=new_public_id("whv"),
            organisation_id=organisation_id,
            environment_id=other.id,
            webhook_endpoint_id=endpoint.id,
            version=1,
            url="https://example.test/webhook",
            encrypted_secret=b"secret",
            subscribed_event_types=["payment.authorized.v1"],
            active_from=datetime.now(UTC) - timedelta(minutes=1),
        )
        session.add(version)
        session.flush()
        event = _store_event(
            session,
            organisation_id=organisation_id,
            environment_id=payment.environment_id,
            event_type="payment.authorized.v1",
            data={},
            occurred_at=datetime.now(UTC),
            payment_intent_id=payment.id,
            provider_operation_id=operation.id,
        )
        session.flush()
        assert (
            session.scalars(
                select(EventRecipient).where(EventRecipient.merchant_event_id == event.id)
            ).all()
            == []
        )


def _initial_deliveries(factory: sessionmaker[Session], recipient_id: uuid.UUID) -> list[str]:
    with factory() as session, session.begin():
        return list(
            session.scalars(
                select(WebhookDelivery.status).where(
                    WebhookDelivery.event_recipient_id == recipient_id,
                    WebhookDelivery.replay_of_delivery_id.is_(None),
                )
            )
        )


def _finalized_recipient(factory: sessionmaker[Session]) -> tuple[uuid.UUID, uuid.UUID]:
    """An organisation and the one recipient of its finalized authorization."""
    organisation_id, payment_id = _new_payment(factory)
    endpoint_version_id = _active_version(factory, organisation_id)
    operation_id = _authorize(factory, organisation_id, payment_id)
    _dispatch(factory, organisation_id, operation_id, DeterministicTransport())
    with factory() as session, session.begin():
        recipient = session.scalars(
            select(EventRecipient).where(EventRecipient.organisation_id == organisation_id)
        ).one()
        assert recipient.endpoint_version_id == endpoint_version_id
        return organisation_id, recipient.id


def _as_older_code_left_it(factory: sessionmaker[Session], recipient_id: uuid.UUID) -> None:
    """Older code stored a recipient without a delivery and left that to the materializer."""
    with factory() as session, session.begin():
        session.execute(
            delete(WebhookDelivery).where(WebhookDelivery.event_recipient_id == recipient_id)
        )


def test_finalizer_snapshots_recipient_with_its_first_delivery(
    factory: sessionmaker[Session],
) -> None:
    organisation_id, recipient_id = _finalized_recipient(factory)
    assert _initial_deliveries(factory, recipient_id) == ["PENDING"]

    _active_version(factory, organisation_id)
    assert materialize_deliveries(factory, organisation_id=organisation_id) == 0
    with factory() as session, session.begin():
        recipients = session.scalars(
            select(EventRecipient.id).where(EventRecipient.organisation_id == organisation_id)
        ).all()
    assert recipients == [recipient_id]

    with pytest.raises(DBAPIError), factory() as session, session.begin():
        recipient = session.get(EventRecipient, recipient_id)
        assert recipient is not None
        session.delete(recipient)


def test_a_rolled_back_event_leaves_neither_a_recipient_nor_a_delivery(
    factory: sessionmaker[Session],
) -> None:
    organisation_id, payment_id = _new_payment(factory)
    _active_version(factory, organisation_id)
    operation_id = _authorize(factory, organisation_id, payment_id)

    def rows(session: Session) -> list[int]:
        return [
            session.scalar(
                select(func.count())
                .select_from(model)
                .where(model.organisation_id == organisation_id)
            )
            or 0
            for model in (MerchantEvent, EventRecipient, WebhookDelivery)
        ]

    with pytest.raises(RuntimeError), factory() as session, session.begin():
        payment = session.scalars(
            select(PaymentIntent).where(PaymentIntent.organisation_id == organisation_id)
        ).one()
        operation = session.scalars(
            select(ProviderOperation).where(ProviderOperation.organisation_id == organisation_id)
        ).one()
        append_merchant_event(
            session,
            payment=payment,
            operation=operation,
            resource_public_id="auth_test",
            amount=100,
            currency="INR",
            event_type="payment.authorized.v1",
        )
        assert rows(session) == [1, 1, 1]
        raise RuntimeError("simulated crash before the finalizer commits")

    with factory() as session, session.begin():
        assert rows(session) == [0, 0, 0]
    # The finalizer that comes after the crash stores all three.
    _dispatch(factory, organisation_id, operation_id, DeterministicTransport())
    with factory() as session, session.begin():
        assert rows(session) == [1, 1, 1]


def test_the_sweep_creates_a_delivery_that_older_code_left_out_exactly_once(
    factory: sessionmaker[Session],
) -> None:
    organisation_id, recipient_id = _finalized_recipient(factory)
    _as_older_code_left_it(factory, recipient_id)

    with pytest.raises(RuntimeError), factory() as session, session.begin():
        assert materialize_delivery_batch(session) == 1
        raise RuntimeError("simulated crash before materializer commit")
    assert _initial_deliveries(factory, recipient_id) == []

    # A second poller skips the recipient while the first one's batch is open, and after it.
    with factory() as first, first.begin():
        assert materialize_delivery_batch(first) == 1
        first.flush()
        assert materialize_deliveries(factory) == 0
    assert materialize_deliveries(factory) == 0
    assert _initial_deliveries(factory, recipient_id) == ["PENDING"]

    # Neither does a replay make the sweep add a second one.
    with factory() as session, session.begin():
        delivery = session.scalars(
            select(WebhookDelivery).where(WebhookDelivery.event_recipient_id == recipient_id)
        ).one()
        delivery.status = "DELIVERED"
        delivery.delivered_at = datetime.now(UTC)
        session.add(
            WebhookDelivery(
                public_id=new_public_id("del"),
                organisation_id=organisation_id,
                environment_id=delivery.environment_id,
                event_recipient_id=recipient_id,
                replay_of_delivery_id=delivery.id,
                status="PENDING",
                next_attempt_at=datetime.now(UTC),
            )
        )
    assert materialize_deliveries(factory) == 0
    assert _initial_deliveries(factory, recipient_id) == ["DELIVERED"]


def test_a_sweep_beside_an_open_finalizer_neither_waits_nor_duplicates(
    factory: sessionmaker[Session],
) -> None:
    organisation_id, payment_id = _new_payment(factory)
    _active_version(factory, organisation_id)
    _authorize(factory, organisation_id, payment_id)
    with factory() as slow, slow.begin():
        payment = slow.scalars(
            select(PaymentIntent).where(PaymentIntent.organisation_id == organisation_id)
        ).one()
        operation = slow.scalars(
            select(ProviderOperation).where(ProviderOperation.organisation_id == organisation_id)
        ).one()
        append_merchant_event(
            slow,
            payment=payment,
            operation=operation,
            resource_public_id="auth_test",
            amount=100,
            currency="INR",
            event_type="payment.authorized.v1",
        )
        slow.flush()
        # A later finalizer commits first, and the sweep runs before the slow one commits.
        _, later_recipient = _finalized_recipient(factory)
        assert materialize_deliveries(factory) == 0
        assert _initial_deliveries(factory, later_recipient) == ["PENDING"]
        slow_recipient = slow.scalars(
            select(EventRecipient.id).where(EventRecipient.organisation_id == organisation_id)
        ).one()
    assert materialize_deliveries(factory) == 0
    assert _initial_deliveries(factory, slow_recipient) == ["PENDING"]
