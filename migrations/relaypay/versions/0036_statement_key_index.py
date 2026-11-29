"""Index provider keys for account-wide statement ownership lookups."""

from alembic import op

revision = "0036_statement_key_index"
down_revision = "0035_ledger_account_balances"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_provider_operations_statement_key", "provider_operations", ["stable_provider_key"]
    )


def downgrade() -> None:
    op.drop_index("ix_provider_operations_statement_key", table_name="provider_operations")
