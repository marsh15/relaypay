"""Provider fee terms are set all together or not at all.

Revision ID: 0009_whole_fee_terms
Revises: 0008_statement_period_index
Create Date: 2026-12-23

The check from 0007 let a partly filled set of terms through: with a NULL column its second branch
is NULL rather than false, and PostgreSQL accepts a CHECK that is NULL. The new check rules the
NULLs out explicitly.

The upgrade refuses to run while an account holds partial terms. It cannot know the missing values,
and clearing the rest would silently change that account's later statements, so an operator has to
set all three through ``POST /control/fee-terms`` or clear them first. The API never wrote such a
row; only direct SQL could.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009_whole_fee_terms"
down_revision: str | None = "0008_statement_period_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "provider_accounts_fee_terms_check"
TABLE = "provider_accounts"


def upgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE partial_accounts text;
        BEGIN
          SELECT string_agg(public_id, ', ' ORDER BY public_id) INTO partial_accounts
            FROM provider_accounts
           WHERE num_nonnulls(fee_mdr_bps, fee_fixed_paise, fee_gst_bps) IN (1, 2);
          IF partial_accounts IS NOT NULL THEN
            RAISE EXCEPTION 'provider accounts have partial fee terms: %', partial_accounts
              USING HINT = 'Set or clear fee_mdr_bps, fee_fixed_paise and fee_gst_bps together.';
          END IF;
        END $$
        """
    )
    op.drop_constraint(NAME, TABLE, type_="check")
    op.create_check_constraint(
        NAME,
        TABLE,
        "(fee_mdr_bps IS NULL AND fee_fixed_paise IS NULL AND fee_gst_bps IS NULL) OR "
        "(fee_mdr_bps IS NOT NULL AND fee_fixed_paise IS NOT NULL AND fee_gst_bps IS NOT NULL "
        "AND fee_mdr_bps BETWEEN 0 AND 10000 AND fee_fixed_paise >= 0 "
        "AND fee_gst_bps BETWEEN 0 AND 10000)",
    )


def downgrade() -> None:
    op.drop_constraint(NAME, TABLE, type_="check")
    op.create_check_constraint(
        NAME,
        TABLE,
        "(fee_mdr_bps IS NULL AND fee_fixed_paise IS NULL AND fee_gst_bps IS NULL) OR "
        "(fee_mdr_bps BETWEEN 0 AND 10000 AND fee_fixed_paise >= 0 "
        "AND fee_gst_bps BETWEEN 0 AND 10000)",
    )
