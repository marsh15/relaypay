"""Remove states nothing sets, merge duplicate states, drop impossible payment transitions.

Revision ID: 0039_fewer_states
Revises: 0038_request_log_id_not_unique
Create Date: 2026-12-22

Merged (existing rows are rewritten, and ``downgrade`` can tell them apart again):

* ``webhook_deliveries`` RETRY_WAIT -> PENDING. Every reader treated the two alike;
  ``attempt_count > 0`` already says a delivery is waiting for a retry.
* ``recovery_cases`` EXPIRED -> TERMINATED. ``termination_reason = 'POLICY_EXPIRED'`` already
  says why the case closed.
* ``recovery_cases`` OPEN -> SCHEDULED. OPEN only ever existed inside the creating transaction.
* ``psp_events`` DEFERRED -> IGNORED, keeping ``ORDERING_DECISION_UNAVAILABLE`` as the outcome
  code. Releases before the ordering rule existed stored such rows; none is ever re-leased.

Removed: the values in ``REMOVED``, which no release has written. If a row holds one anyway, the
upgrade stops with the table, value and count, and changes nothing.

The payment trigger loses three pairs no code path can take: a void needs a succeeded
authorization, and only an authorised hold expires. No constraint covers history rows, so
existing history stays valid.

An older worker still running after this upgrade fails its RETRY_WAIT or EXPIRED write and rolls
back; the lease then lapses and the work is retried. Stop workers before upgrading to avoid that.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0039_fewer_states"
down_revision: str | None = "0038_request_log_id_not_unique"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# table, column, values kept, values removed. Together the last two are the old constraint.
CHANGES: tuple[tuple[str, str, tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "workflow_runs",
        "status",
        ("RUNNING", "REQUIRES_REVIEW", "SUCCEEDED", "FAILED", "CANCELLED"),
        ("QUEUED", "WAITING_UNTIL", "WAITING_FOR_APPROVAL", "DEAD_LETTER"),
    ),
    (
        "workflow_steps",
        "status",
        ("QUEUED", "RUNNING", "REQUIRES_REVIEW", "SUCCEEDED", "DEAD_LETTER"),
        ("WAITING_UNTIL", "WAITING_FOR_APPROVAL", "FAILED", "CANCELLED"),
    ),
    (
        "subscriptions",
        "status",
        ("ACTIVE", "PAST_DUE", "RECOVERED"),
        ("CANCELLED", "EXPIRED"),
    ),
    ("subscription_invoices", "status", ("OPEN", "FAILED", "PAID"), ("VOID",)),
    (
        "recovery_cases",
        "status",
        ("SCHEDULED", "RECOVERED", "TERMINATED"),
        ("OPEN", "EXPIRED", "REQUIRES_REVIEW"),
    ),
    (
        "scheduled_recovery_actions",
        "status",
        ("SCHEDULED", "EXECUTING", "EXECUTED", "AMBIGUOUS", "CANCELLED"),
        ("SUPPRESSED",),
    ),
    ("connectors", "circuit_state", ("CLOSED", "OPEN"), ("HALF_OPEN",)),
    ("connector_health_observations", "status", ("HEALTHY", "UNAVAILABLE"), ("DEGRADED",)),
    (
        "psp_events",
        "status",
        ("PENDING", "PROCESSING", "APPLIED", "IGNORED", "REVIEW", "UNMATCHED", "DEAD_LETTER"),
        ("DEFERRED",),
    ),
    ("settlement_runs", "status", ("PROCESSING", "COMPLETED"), ("FAILED",)),
    (
        "webhook_deliveries",
        "status",
        ("PENDING", "DELIVERING", "DELIVERED", "DEAD_LETTER"),
        ("RETRY_WAIT",),
    ),
)

DELIVERY_SHAPE = """
    (status IN ({waiting}) AND lease_token IS NULL AND lease_expires_at IS NULL
     AND delivered_at IS NULL AND dead_lettered_at IS NULL) OR
    (status = 'DELIVERING' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL
     AND delivered_at IS NULL AND dead_lettered_at IS NULL) OR
    (status = 'DELIVERED' AND lease_token IS NULL AND lease_expires_at IS NULL
     AND delivered_at IS NOT NULL AND dead_lettered_at IS NULL) OR
    (status = 'DEAD_LETTER' AND lease_token IS NULL AND lease_expires_at IS NULL
     AND delivered_at IS NULL AND dead_lettered_at IS NOT NULL)
"""

# Copied by hand from relaypay.payments.transitions.ALLOWED so this revision never changes
# when application code does; tests/unit/test_transitions.py keeps the two equal.
ALLOWED_TRANSITIONS: tuple[tuple[str, str], ...] = (
    ("created", "requires_action"),
    ("created", "authorised"),
    ("created", "failed"),
    ("requires_action", "authorised"),
    ("requires_action", "failed"),
    ("authorised", "captured"),
    ("authorised", "cancelled"),
    ("authorised", "expired"),
    ("authorised", "failed"),
    ("captured", "partially_refunded"),
    ("captured", "refunded"),
    ("partially_refunded", "partially_refunded"),
    ("partially_refunded", "refunded"),
)
REMOVED_TRANSITIONS: tuple[tuple[str, str], ...] = (
    ("created", "cancelled"),
    ("requires_action", "cancelled"),
    ("requires_action", "expired"),
)


def _in_list(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


# Every statement below interpolates only the module constants above, never input.
def transition_function_sql(pairs: Sequence[tuple[str, str]]) -> str:
    values = ", ".join(f"('{source}', '{target}')" for source, target in pairs)
    return f"""
        CREATE OR REPLACE FUNCTION relaypay_enforce_payment_status_transition() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF NOT EXISTS (
            SELECT 1
            FROM (VALUES {values}) AS allowed (from_status, to_status)
            WHERE allowed.from_status = OLD.status AND allowed.to_status = NEW.status
          ) THEN
            RAISE EXCEPTION 'illegal payment status transition: % -> %', OLD.status, NEW.status
              USING ERRCODE = 'RP001';
          END IF;
          RETURN NEW;
        END;
        $$
        """  # noqa: S608


def _drop_checks() -> None:
    for table, column, _kept, _removed in CHANGES:
        op.drop_constraint(f"{table}_{column}_check", table, type_="check")
    op.drop_constraint("webhook_deliveries_check", "webhook_deliveries", type_="check")


def _refuse_removed_values() -> None:
    for table, column, _kept, removed in CHANGES:
        found = (
            op.get_bind()
            .execute(
                sa.text(
                    f"SELECT {column}, count(*) FROM {table} "  # noqa: S608
                    f"WHERE {column} IN ({_in_list(removed)}) GROUP BY 1 ORDER BY 1"
                )
            )
            .all()
        )
        if found:
            counts = ", ".join(f"{value}={count}" for value, count in found)
            raise RuntimeError(
                f"{table}.{column} still holds removed values ({counts}). "
                "Decide what each row should become, then upgrade again."
            )


def upgrade() -> None:
    _drop_checks()
    op.execute("UPDATE webhook_deliveries SET status = 'PENDING' WHERE status = 'RETRY_WAIT'")
    op.execute(
        "UPDATE recovery_cases SET status = 'TERMINATED' "
        "WHERE status = 'EXPIRED' AND termination_reason = 'POLICY_EXPIRED'"
    )
    op.execute("UPDATE recovery_cases SET status = 'SCHEDULED' WHERE status = 'OPEN'")
    op.execute("UPDATE psp_events SET status = 'IGNORED' WHERE status = 'DEFERRED'")
    _refuse_removed_values()
    for table, column, kept, _removed in CHANGES:
        op.create_check_constraint(
            f"{table}_{column}_check", table, f"{column} IN ({_in_list(kept)})"
        )
    op.create_check_constraint(
        "webhook_deliveries_check", "webhook_deliveries", DELIVERY_SHAPE.format(waiting="'PENDING'")
    )
    op.execute(transition_function_sql(ALLOWED_TRANSITIONS))


def downgrade() -> None:
    op.execute(transition_function_sql((*ALLOWED_TRANSITIONS, *REMOVED_TRANSITIONS)))
    _drop_checks()
    op.execute(
        "UPDATE webhook_deliveries SET status = 'RETRY_WAIT' "
        "WHERE status = 'PENDING' AND attempt_count > 0"
    )
    op.execute(
        "UPDATE recovery_cases SET status = 'EXPIRED' "
        "WHERE status = 'TERMINATED' AND termination_reason = 'POLICY_EXPIRED'"
    )
    op.execute(
        "UPDATE psp_events SET status = 'DEFERRED' "
        "WHERE status = 'IGNORED' AND outcome_code = 'ORDERING_DECISION_UNAVAILABLE'"
    )
    for table, column, kept, removed in CHANGES:
        op.create_check_constraint(
            f"{table}_{column}_check", table, f"{column} IN ({_in_list((*kept, *removed))})"
        )
    op.create_check_constraint(
        "webhook_deliveries_check",
        "webhook_deliveries",
        DELIVERY_SHAPE.format(waiting="'PENDING', 'RETRY_WAIT'"),
    )
