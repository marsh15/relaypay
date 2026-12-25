"""Let one verified outcome resolve a recurring payment attempt reported as unknown.

Revision ID: 0043_resolve_unknown_attempts
Revises: 0042_admin_command_answers
Create Date: 2026-12-25

Attempts are insert-only evidence and held one row per provider attempt id, so an attempt first
reported as TRANSPORT_UNKNOWN could never get its outcome. The unique index now allows two rows per
provider attempt: one unknown report and one verified outcome.

Downgrade restores the old constraint. It fails if an unknown attempt has been resolved, because the
older schema has room for only one of the two rows.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0043_resolve_unknown_attempts"
down_revision: str | None = "0042_admin_command_answers"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "uq_recurring_payment_attempts_provider_attempt",
        "recurring_payment_attempts",
        ["provider_attempt_id", sa.text("(outcome = 'TRANSPORT_UNKNOWN')")],
        unique=True,
    )
    op.drop_constraint(
        "recurring_payment_attempts_provider_attempt_id_key",
        "recurring_payment_attempts",
        type_="unique",
    )


def downgrade() -> None:
    op.create_unique_constraint(
        "recurring_payment_attempts_provider_attempt_id_key",
        "recurring_payment_attempts",
        ["provider_attempt_id"],
    )
    op.drop_index(
        "uq_recurring_payment_attempts_provider_attempt", table_name="recurring_payment_attempts"
    )
