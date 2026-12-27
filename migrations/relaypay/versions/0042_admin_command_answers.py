"""Store the answer of an administrator's command with its Idempotency-Key.

Revision ID: 0042_admin_command_answers
Revises: 0041_one_active_connector
Create Date: 2026-12-25

Settlement policies, settlement forecasts and risk annotations required an Idempotency-Key and
discarded it, so a late retry of an old settlement policy made that policy active again. Their
answers are now stored with the key and returned to every repeat. Merchant commands keep using
``idempotency_records``. Downgrade drops the table: later repeats then run again, as before.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0042_admin_command_answers"
down_revision: str | None = "0041_one_active_connector"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "admin_command_answers"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.Column("environment_id", sa.Uuid(), nullable=False),
        sa.Column("key_digest", sa.LargeBinary(), nullable=False),
        sa.Column("fingerprint_sha256", sa.LargeBinary(), nullable=False),
        sa.Column("response_bytes", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["organisation_id", "environment_id"],
            ["environments.organisation_id", "environments.id"],
        ),
        sa.UniqueConstraint("organisation_id", "environment_id", "key_digest"),
        sa.CheckConstraint("octet_length(key_digest) = 32"),
        sa.CheckConstraint("octet_length(fingerprint_sha256) = 32"),
    )
    op.execute(
        f"CREATE TRIGGER {TABLE}_immutable BEFORE UPDATE OR DELETE ON {TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION relaypay_prevent_evidence_mutation()"
    )


def downgrade() -> None:
    op.drop_table(TABLE)
