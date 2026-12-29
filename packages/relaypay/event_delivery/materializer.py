"""Initial webhook deliveries, and the sweep for recipients that have none (ADR-003)."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import exists, select, true
from sqlalchemy.orm import Session, sessionmaker

from relaypay.event_delivery.models import EventRecipient, WebhookDelivery
from relaypay.ids import new_public_id

# Every batch reads the whole delivery history to find the recipients without a delivery, so it
# takes many at once.
MATERIALIZE_BATCH_SIZE = 500


def initial_delivery(recipient: EventRecipient) -> WebhookDelivery:
    """The first delivery of a recipient that is already in the database, due at once."""
    return WebhookDelivery(
        public_id=new_public_id("del"),
        organisation_id=recipient.organisation_id,
        environment_id=recipient.environment_id,
        event_recipient_id=recipient.id,
        status="PENDING",
        attempt_count=0,
        next_attempt_at=datetime.now(UTC),
    )


def materialize_delivery_batch(
    session: Session,
    *,
    batch_size: int = MATERIALIZE_BATCH_SIZE,
    organisation_id: uuid.UUID | None = None,
) -> int:
    """Create the initial delivery of each recipient that older code stored without one."""
    recipients = list(
        session.scalars(
            select(EventRecipient)
            .where(
                EventRecipient.organisation_id == organisation_id
                if organisation_id is not None
                else true(),
                ~exists(
                    select(WebhookDelivery.id).where(
                        WebhookDelivery.event_recipient_id == EventRecipient.id,
                        WebhookDelivery.replay_of_delivery_id.is_(None),
                    )
                ),
            )
            .order_by(EventRecipient.id)
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        )
    )
    session.add_all([initial_delivery(recipient) for recipient in recipients])
    return len(recipients)


def materialize_deliveries(
    factory: sessionmaker[Session],
    *,
    batch_size: int = MATERIALIZE_BATCH_SIZE,
    organisation_id: uuid.UUID | None = None,
) -> int:
    with factory() as session, session.begin():
        return materialize_delivery_batch(
            session, batch_size=batch_size, organisation_id=organisation_id
        )
