"""Allow only one ACTIVE version per connector.

Revision ID: 0041_one_active_connector
Revises: 0040_terminal_state_guards
Create Date: 2026-12-23

Two activations of different versions of one connector could interleave, each revoke the version
that was current before both, and leave two ACTIVE. The application now locks the connector row
first; this partial unique index keeps the rule even if a later writer forgets to.

Where a connector already has several ACTIVE versions, the highest version stays ACTIVE and the
others are revoked, as a later activation would have done. Downgrade drops the index only: the
revoked versions stay revoked.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0041_one_active_connector"
down_revision: str | None = "0040_terminal_state_guards"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE connector_versions AS older
        SET status = 'REVOKED', revoked_at = now()
        WHERE older.status = 'ACTIVE' AND EXISTS (
          SELECT 1 FROM connector_versions AS newer
          WHERE newer.connector_id = older.connector_id
            AND newer.status = 'ACTIVE'
            AND newer.version > older.version
        )
        """
    )
    op.create_index(
        "uq_connector_versions_active",
        "connector_versions",
        ["connector_id"],
        unique=True,
        postgresql_where=sa.text("status = 'ACTIVE'"),
    )


def downgrade() -> None:
    op.drop_index("uq_connector_versions_active", table_name="connector_versions")
