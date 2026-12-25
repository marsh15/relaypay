"""Look up the operations again that the previous version left in review without an answer.

Revision ID: 0044_ask_again_in_review
Revises: 0043_resolve_unknown_attempts
Create Date: 2026-12-25

Lookups used to stop when an operation went to review, and its next lookup was cleared. They now go on
until the provider gives a final answer, so an operation that waits for one needs a next lookup. The
other review reasons need a person and are left alone.

Downgrade changes nothing: the previous version ignores the next lookup of an operation in review.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0044_ask_again_in_review"
down_revision: str | None = "0043_resolve_unknown_attempts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE provider_operations SET next_lookup_at = now() WHERE status = 'REQUIRES_REVIEW' "
        "AND review_reason IN ('PROVIDER_INDETERMINATE', 'PENDING_DEADLINE_EXCEEDED')"
    )
    # Check the changed rows now. A deferred check would stop a later migration in this transaction
    # from altering the table.
    op.execute("SET CONSTRAINTS ALL IMMEDIATE")


def downgrade() -> None:
    pass
