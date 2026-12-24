"""Prove migrations 0039 and 0040 merge old states without losing data, both ways.

In an isolated schema at 0038, holding one row for every state that 0039 merges:

1. An unexpected removed value stops the upgrade, names itself, and changes nothing.
2. The upgrade rewrites only ``status``, each to its documented replacement.
3. The downgrade restores the exact original rows; upgrading again gives the same result.
"""

import os
import uuid
from datetime import UTC, datetime
from unittest.mock import patch

from alembic import command
from relaypay.event_delivery.models import WebhookDelivery
from relaypay.psp.models import PspEvent
from relaypay.subscriptions.models import RecoveryCase, Subscription
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.orm import Session

from scripts.verify_m2_upgrade import (
    RELAYPAY_CONFIG_PATH,
    _base_url,
    _configuration,
    _create_schema,
    _drop_schema,
    _schema_url,
)

BEFORE = "0038_request_log_id_not_unique"
AFTER = "0040_terminal_state_guards"
KEY = "RELAYPAY_MIGRATION_DATABASE_URL"
TABLES = ("webhook_deliveries", "recovery_cases", "psp_events")
# label -> (state at 0038, state at 0039)
MERGED = {
    "delivery-new": ("PENDING", "PENDING"),
    "delivery-retry": ("RETRY_WAIT", "PENDING"),
    "case-new": ("OPEN", "SCHEDULED"),
    "case-expired": ("EXPIRED", "TERMINATED"),
    "case-opted-out": ("TERMINATED", "TERMINATED"),
    "event-deferred": ("DEFERRED", "IGNORED"),
    "event-stale": ("IGNORED", "IGNORED"),
}
# OPEN is the one merge that is not undone: no committed row ever held it.
RESTORED = {label: old for label, (old, _new) in MERGED.items()} | {"case-new": "SCHEDULED"}


def _drop_foreign_keys(connection: Connection) -> None:
    """The rows under test need no parents; this schema is thrown away afterwards."""
    for table, name in connection.execute(
        text(
            "SELECT conrelid::regclass::text, conname FROM pg_constraint WHERE contype = 'f' "
            "AND connamespace = current_schema()::regnamespace "
            "AND conrelid::regclass::text = ANY (:tables)"
        ),
        {"tables": [*TABLES, "subscriptions"]},
    ).all():
        connection.execute(text(f"ALTER TABLE {table} DROP CONSTRAINT {name}"))


def _seed(session: Session) -> None:
    now = datetime.now(UTC)

    def scope() -> dict[str, uuid.UUID]:
        return {"organisation_id": uuid.uuid4(), "environment_id": uuid.uuid4()}

    for label, attempts in (("delivery-new", 0), ("delivery-retry", 2)):
        session.add(
            WebhookDelivery(
                **scope(),
                public_id=label,
                event_recipient_id=uuid.uuid4(),
                status=MERGED[label][0],
                attempt_count=attempts,
                next_attempt_at=now,
            )
        )
    for label, reason in (
        ("case-new", None),
        ("case-expired", "POLICY_EXPIRED"),
        ("case-opted-out", "CUSTOMER_OPT_OUT"),
    ):
        session.add(
            RecoveryCase(
                **scope(),
                public_id=label,
                subscription_id=uuid.uuid4(),
                invoice_id=uuid.uuid4(),
                trigger_attempt_id=uuid.uuid4(),
                policy_version_id=uuid.uuid4(),
                workflow_run_id=uuid.uuid4(),
                status=MERGED[label][0],
                classification="RETRYABLE_SOFT_DECLINE",
                payment_retry_count=1,
                message_count=0,
                started_at=now,
                expires_at=now,
                terminated_at=now if reason else None,
                termination_reason=reason,
            )
        )
    for label, outcome in (
        ("event-deferred", "ORDERING_DECISION_UNAVAILABLE"),
        ("event-stale", "STALE"),
    ):
        session.add(
            PspEvent(
                **scope(),
                public_id=label,
                provider="SIMULATOR",
                provider_event_id=label,
                event_type="payment",
                signature_timestamp=now,
                payload_bytes=b"{}",
                payload_sha256=bytes(32),
                provider_operation_id=uuid.uuid4(),
                status=MERGED[label][0],
                outcome_code=outcome,
            )
        )


def _states(connection: Connection) -> dict[str, str]:
    query = " UNION ALL ".join(f"SELECT public_id, status FROM {t}" for t in TABLES)  # noqa: S608
    return {row[0]: row[1] for row in connection.execute(text(query))}


def _contents(connection: Connection) -> dict[str, object]:
    """Every row as JSON without ``status``: neither direction may touch anything else."""
    query = " UNION ALL ".join(
        f"SELECT public_id, to_jsonb(t) - 'status' FROM {t} t"  # noqa: S608
        for t in TABLES
    )
    return {row[0]: row[1] for row in connection.execute(text(query))}


def _checks(connection: Connection) -> set[tuple[str, str, frozenset[str]]]:
    """Every CHECK as (table, name, quoted values), so value order does not matter."""
    return {
        (table, name, frozenset(values))
        for table, name, values in connection.execute(
            text(
                "SELECT conrelid::regclass::text, conname, ARRAY(SELECT m[1] FROM "
                "regexp_matches(pg_get_constraintdef(oid), '''([^'']*)''', 'g') m) "
                "FROM pg_constraint WHERE contype = 'c' "
                "AND connamespace = current_schema()::regnamespace"
            )
        )
    }


def main() -> None:
    base = _base_url(RELAYPAY_CONFIG_PATH, KEY)
    schema = f"fewer_states_{uuid.uuid4().hex}"
    url = _schema_url(base, schema)
    config = _configuration(RELAYPAY_CONFIG_PATH, url)
    engine = create_engine(url)
    _create_schema(base, schema)
    try:
        with patch.dict(os.environ, {KEY: url}):
            command.upgrade(config, BEFORE)
            with engine.begin() as connection:
                _drop_foreign_keys(connection)
            with Session(engine) as session, session.begin():
                _seed(session)
                leftover = Subscription(
                    organisation_id=uuid.uuid4(),
                    environment_id=uuid.uuid4(),
                    public_id="leftover",
                    customer_id=uuid.uuid4(),
                    external_id="leftover",
                    plan_reference="plan",
                    amount=1,
                    currency="INR",
                    consent={},
                    consent_sha256=bytes(32),
                    status="CANCELLED",
                )
                session.add(leftover)
            with engine.connect() as connection:
                contents = _contents(connection)
                checks = _checks(connection)
                old_states = _states(connection)
            assert old_states == {label: old for label, (old, _new) in MERGED.items()}

            try:
                command.upgrade(config, AFTER)
            except RuntimeError as error:
                assert "subscriptions.status" in str(error) and "CANCELLED=1" in str(error)
            else:
                raise AssertionError("upgrade accepted a removed value")
            with engine.begin() as connection:
                assert connection.scalar(text("SELECT version_num FROM alembic_version")) == BEFORE
                assert _states(connection) == old_states, "a refused upgrade changed rows"
                assert _checks(connection) == checks, "a refused upgrade changed constraints"
                connection.execute(text("DELETE FROM subscriptions"))

            for _ in range(2):
                command.upgrade(config, AFTER)
                with engine.connect() as connection:
                    assert _states(connection) == {k: new for k, (_old, new) in MERGED.items()}
                    assert _contents(connection) == contents, "upgrade changed more than status"
                command.downgrade(config, BEFORE)
                with engine.connect() as connection:
                    assert _states(connection) == RESTORED
                    assert _contents(connection) == contents, "downgrade changed more than status"
                    assert _checks(connection) == checks, "downgrade must restore every CHECK"
    finally:
        engine.dispose()
        _drop_schema(base, schema)
    print("0039/0040: states merged, refused leftovers, restored on downgrade: PASS")


if __name__ == "__main__":
    main()
