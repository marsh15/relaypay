"""Indexes for the console lists of journals, outbound webhooks and audit entries.

Revision ID: 0045_list_indexes
Revises: 0044_left_over_states
Create Date: 2026-12-29

Each list shows the newest 25 rows of an environment, but nothing kept these tables in that order, so
PostgreSQL sorted every row of the environment to find them.

created_at leads on purpose, as in 0033: an index that starts with (organisation_id, environment_id)
could be picked for the foreign-key checks into these tables, which then scan a whole tenant for each
inserted row.

ix_webhook_deliveries_recipient finds the deliveries of one event, for the evidence of a payment and
for the newest replay in the list. uq_webhook_deliveries_initial_recipient leaves replays out.

Plain CREATE INDEX, as in 0021: Alembic runs the upgrade in one transaction. Writes to the three tables
wait until it commits.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0045_list_indexes"
down_revision: str | None = "0044_left_over_states"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LISTED_TABLES = ("journals", "webhook_deliveries", "audit_records")


def upgrade() -> None:
    for table in LISTED_TABLES:
        op.create_index(
            f"ix_{table}_created_scope", table, ["created_at", "organisation_id", "environment_id"]
        )
    op.create_index("ix_webhook_deliveries_recipient", "webhook_deliveries", ["event_recipient_id"])


def downgrade() -> None:
    op.drop_index("ix_webhook_deliveries_recipient", table_name="webhook_deliveries")
    for table in reversed(LISTED_TABLES):
        op.drop_index(f"ix_{table}_created_scope", table_name=table)
