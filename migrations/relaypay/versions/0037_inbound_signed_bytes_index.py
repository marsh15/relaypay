"""Index inbound connector events by their signed bytes for replay admission."""

from alembic import op

revision = "0037_inbound_signed_bytes_index"
down_revision = "0036_statement_key_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_inbound_webhook_signed_bytes",
        "inbound_webhook_events",
        ["connector_id", "signature_timestamp", "payload_sha256"],
    )


def downgrade() -> None:
    op.drop_index("ix_inbound_webhook_signed_bytes", table_name="inbound_webhook_events")
