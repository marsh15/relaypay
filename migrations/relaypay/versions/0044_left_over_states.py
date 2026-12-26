"""Put right what the previous version left behind in operations and disputes.

Revision ID: 0044_left_over_states
Revises: 0043_resolve_unknown_attempts
Create Date: 2026-12-26

Operations: lookups used to stop when an operation went to review, and its next lookup was cleared.
They now go on until the provider gives a final answer, so an operation that waits for one needs a next
lookup. The other review reasons need a person and are left alone.

Disputes: a case could be drafted again after the network had accepted its answer, and a rejected
package left its case waiting for an approval. Both get the status that their records show.

Downgrade changes nothing: the previous version ignores the next lookup of an operation in review, and
these statuses mean the same to it.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0044_left_over_states"
down_revision: str | None = "0043_resolve_unknown_attempts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE provider_operations SET next_lookup_at = now() WHERE status = 'REQUIRES_REVIEW' "
        "AND review_reason IN ('PROVIDER_INDETERMINATE', 'PENDING_DEADLINE_EXCEEDED')"
    )
    op.execute(
        "UPDATE dispute_cases c SET status = 'SUBMITTED', updated_at = now() "
        "WHERE c.status <> 'SUBMITTED' AND EXISTS (SELECT 1 FROM dispute_submission_attempts a "
        "WHERE a.dispute_case_id = c.id AND a.status = 'SUCCEEDED')"
    )
    op.execute(
        "UPDATE dispute_cases c SET status = 'DRAFTED', updated_at = now() "
        "WHERE c.status = 'WAITING_FOR_APPROVAL' AND NOT EXISTS ("
        "SELECT 1 FROM dispute_package_versions p "
        "JOIN approval_requests r ON r.artifact_id = p.workflow_artifact_id "
        "WHERE p.dispute_case_id = c.id AND r.status = 'PENDING')"
    )
    # Check the changed rows now. A deferred check would stop a later migration in this transaction
    # from altering the tables.
    op.execute("SET CONSTRAINTS ALL IMMEDIATE")


def downgrade() -> None:
    pass
