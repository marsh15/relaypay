"""Finished operations, payouts and recovery cases can no longer change.

Revision ID: 0040_terminal_state_guards
Revises: 0039_fewer_states
Create Date: 2026-12-22

Until now only ``payment_intents`` had its state machine enforced by PostgreSQL. Elsewhere a
terminal status was protected by application locks alone, so a missed check could reopen a
finished provider operation or repeat a payout.

Each trigger fires only when the row being updated is already terminal, and reuses
``relaypay_prevent_frozen_column_mutation`` from 0018: every column except the listed ones is
frozen, and a violation raises SQLSTATE 55000. Updates of unfinished rows cost nothing.

* A ``FAILED`` payout is not terminal: an admin retry returns it to PROCESSING with a new
  attempt. The old attempt stays frozen.
* A payout's stored response is written just after its status, in the same transaction.
* A closed recovery case still counts a charge or message that was already in flight (ADR-007).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0040_terminal_state_guards"
down_revision: str | None = "0039_fewer_states"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# table -> (terminal statuses, columns that may still change)
GUARDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "provider_operations": (("SUCCEEDED", "FAILED"), ("updated_at",)),
    "payouts": (
        ("SUCCEEDED",),
        ("updated_at", "response_http_status", "response_bytes", "response_sha256"),
    ),
    "payout_attempts": (("SUCCEEDED", "FAILED"), ("updated_at",)),
    "recovery_cases": (
        ("RECOVERED", "TERMINATED"),
        ("updated_at", "payment_retry_count", "message_count"),
    ),
    "scheduled_recovery_actions": (("EXECUTED", "CANCELLED"), ("updated_at",)),
}


def upgrade() -> None:
    for table, (terminal, mutable) in GUARDS.items():
        statuses = ", ".join(f"'{status}'" for status in terminal)
        columns = ", ".join(f"'{column}'" for column in mutable)
        op.execute(
            f"""
            CREATE TRIGGER {table}_terminal_frozen
              BEFORE UPDATE ON {table}
              FOR EACH ROW WHEN (OLD.status IN ({statuses}))
              EXECUTE FUNCTION relaypay_prevent_frozen_column_mutation({columns})
            """
        )


def downgrade() -> None:
    for table in reversed(GUARDS):
        op.execute(f"DROP TRIGGER {table}_terminal_frozen ON {table}")
