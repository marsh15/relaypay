"""Keep the link of a failed payment, so that a repeated or early failure event is not lost.

Revision ID: 0002_failed_links
Revises: 0001_commerce
Create Date: 2026-12-25

Downgrade removes failed links, as the older code did when a payment failed.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002_failed_links"
down_revision: str | None = "0001_commerce"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "commerce_payment_links"
CONSTRAINT = "commerce_payment_links_status_check"


def _allow(statuses: str) -> None:
    op.drop_constraint(CONSTRAINT, TABLE, type_="check")
    op.create_check_constraint(CONSTRAINT, TABLE, f"status IN ({statuses})")


def upgrade() -> None:
    _allow("'LINKED', 'PAID', 'REFUNDED', 'FAILED'")


def downgrade() -> None:
    op.execute("DELETE FROM commerce_payment_links WHERE status = 'FAILED'")
    _allow("'LINKED', 'PAID', 'REFUNDED'")
