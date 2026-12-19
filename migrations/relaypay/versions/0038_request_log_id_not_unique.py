"""Stop treating the caller-chosen X-Request-ID as a unique key in request_logs.

The id is supplied by the caller, so a global UNIQUE constraint let any caller pre-register
another tenant's ids and make that tenant's request records and usage counts roll back.
Keep a plain index for correlation lookups.
"""

from alembic import op

revision = "0038_request_log_id_not_unique"
down_revision = "0037_inbound_signed_bytes_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("request_logs_request_id_key", "request_logs", type_="unique")
    op.create_index("ix_request_logs_request_id", "request_logs", ["request_id"])


def downgrade() -> None:
    # Let PostgreSQL refuse duplicate IDs before dropping the correlation index.
    op.create_unique_constraint("request_logs_request_id_key", "request_logs", ["request_id"])
    op.drop_index("ix_request_logs_request_id", table_name="request_logs")
