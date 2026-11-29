"""Index account and occurrence order for streamed provider statements."""

from alembic import op

revision = "0008_statement_period_index"
down_revision = "0007_statement_fees"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_provider_effects_statement_period",
        "provider_effects",
        ["provider_account_id", "created_at", "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_provider_effects_statement_period", table_name="provider_effects")
