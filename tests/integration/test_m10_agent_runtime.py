import uuid
from datetime import UTC, datetime

import pytest
from kafka import KafkaConsumer  # type: ignore[import-untyped]
from relaypay.agent_runtime.events import (
    RedpandaPublisher,
    append_business_event,
    publish_one,
)
from relaypay.agent_runtime.models import BusinessEventOutbox
from relaypay.config import get_settings
from sqlalchemy import select

from tests.support.db import relaypay_factory
from tests.support.world import build_world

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
