import uuid
from datetime import UTC, datetime

import pytest
from kafka import KafkaConsumer  # type: ignore[import-untyped]
from kafka.errors import NoBrokersAvailable  # type: ignore[import-untyped]
from relaypay.agent_runtime.events import (
    RedpandaPublisher,
    append_business_event,
    claim_event,
    event_due,
    publish_one,
)
from relaypay.agent_runtime.models import BusinessEventOutbox
from relaypay.config import get_settings
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

<<<<<<< bb6de0b6faa5650f67292d0ca477d049a7d0edf5
from apps.worker import poller
from tests.support.db import relaypay_database_url, relaypay_factory
from tests.support.workflow_step_prototype import (
    activate_definition,
    claim_step,
    complete_step,
    start_run,
)
from tests.support.world import World, build_world
||||||| 19f8a67
from tests.support.db import relaypay_database_url
from tests.support.workflow_step_prototype import (
    activate_definition,
    claim_step,
    complete_step,
    start_run,
)
=======
from tests.support.db import relaypay_factory
from tests.support.world import build_world
>>>>>>> origin/tests/purge

pytestmark = pytest.mark.integration


class RecordingPublisher:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.values: list[bytes] = []

    def publish(self, *, topic: str, key: bytes, value: bytes) -> None:
        assert topic == "relaypay.workflow.started.v1"
        assert key
        if self.fail:
            raise ConnectionError("synthetic broker outage")
        self.values.append(value)


def test_an_event_survives_a_broker_outage_and_is_published_once_after_it() -> None:
    with relaypay_factory("m10-agent-runtime") as factory:
        world = build_world(factory, label="m10-outbox")
        with factory() as session, session.begin():
            append_business_event(
                session,
                organisation_id=world.organisation_id,
                organisation_public_id=world.organisation_public_id,
                environment_id=world.environment_id,
                environment_public_id=world.environment_public_id,
                event_type="workflow.started.v1",
                resource_type="workflowRun",
                resource_id="run_synthetic",
                payload={"runId": "run_synthetic"},
            )

        now = datetime.now(UTC)
        with pytest.raises(ConnectionError):
            publish_one(
                factory,
                RecordingPublisher(fail=True),
                now=now,
                organisation_id=world.organisation_id,
            )
        with factory() as session, session.begin():
            event = session.scalar(
                select(BusinessEventOutbox).where(
                    BusinessEventOutbox.organisation_id == world.organisation_id
                )
            )
            assert event is not None and event.published_at is None and event.lease_token is None
            event.next_attempt_at = now
        publisher = RecordingPublisher()
        assert publish_one(factory, publisher, now=now, organisation_id=world.organisation_id)
        assert len(publisher.values) == 1


def _append_event(session: Session, world: World, *, now: datetime) -> BusinessEventOutbox:
    return append_business_event(
        session,
        organisation_id=world.organisation_id,
        organisation_public_id=world.organisation_public_id,
        environment_id=world.environment_id,
        environment_public_id=world.environment_public_id,
        event_type="workflow.started.v1",
        resource_type="workflowRun",
        resource_id="wfr_outage",
        payload={},
        now=now,
    )


def _outbox_row(factory: sessionmaker[Session], world: World) -> BusinessEventOutbox:
    with factory() as session, session.begin():
        row = session.scalars(
            select(BusinessEventOutbox).where(
                BusinessEventOutbox.organisation_id == world.organisation_id
            )
        ).one()
        session.expunge(row)
        return row


def test_a_dead_broker_claims_nothing() -> None:
    now = datetime.now(UTC)
    settings = get_settings().model_copy(update={"REDPANDA_BROKERS": "127.0.0.1:1"})
    only_the_outbox = dict.fromkeys(poller.SCHEDULE_SECONDS, float("inf"))
    with relaypay_factory("m10-dead-broker") as factory:
        world = build_world(factory, label="dead-broker")
        with factory() as session, session.begin():
            _append_event(session, world, now=now)
        with pytest.raises(NoBrokersAvailable):
            poller.poll_once(
                settings, factory=factory, commerce_factory=factory, due=only_the_outbox
            )
        row = _outbox_row(factory, world)
    assert (row.publish_attempts, row.next_attempt_at) == (0, now)
    assert (row.lease_token, row.published_at) == (None, None)


@pytest.mark.parametrize(
    ("state", "due"),
    [
        ({}, True),
        ({"next_attempt_at": timedelta(seconds=1)}, False),
        ({"lease_expires_at": timedelta(seconds=1)}, False),
        ({"lease_expires_at": timedelta(0)}, True),
        ({"published_at": timedelta(0)}, False),
    ],
)
def test_an_event_is_due_exactly_when_it_can_be_claimed(
    state: dict[str, timedelta], due: bool
) -> None:
    now = datetime.now(UTC)
    with relaypay_factory("m10-event-due") as factory:
        world = build_world(factory, label="event-due")
        with factory() as session, session.begin():
            row = _append_event(session, world, now=now)
            session.flush()
            if "lease_expires_at" in state:
                row.lease_token = new_uuid()
            for column, offset in state.items():
                setattr(row, column, now + offset)
        assert event_due(factory, now=now, organisation_id=world.organisation_id) is due
        assert _outbox_row(factory, world).publish_attempts == 0
        with factory() as session, session.begin():
            claimed = claim_event(session, now=now, organisation_id=world.organisation_id)
        assert (claimed is not None) is due


def test_the_real_publisher_reaches_the_broker_at_its_default_address() -> None:
    """Every other test replaces the publisher, so only this one notices an unusable address."""
    brokers = get_settings().REDPANDA_BROKERS
    topic, value = f"relaypay.test.{uuid.uuid4().hex}", uuid.uuid4().bytes
    publisher = RedpandaPublisher(brokers)
    try:
        publisher.publish(topic=topic, key=b"key", value=value)
    finally:
        publisher.close()
    consumer = KafkaConsumer(
        topic,
        bootstrap_servers=brokers.split(","),
        auto_offset_reset="earliest",
        consumer_timeout_ms=10_000,
    )
    try:
        assert next(consumer).value == value
    finally:
        consumer.close()
