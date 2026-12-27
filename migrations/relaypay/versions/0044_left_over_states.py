"""Put right what the previous version left behind in operations and disputes.

Revision ID: 0044_left_over_states
Revises: 0043_resolve_unknown_attempts
Create Date: 2026-12-26

Operations: lookups used to stop when an operation went to review, and its next lookup was cleared.
They now go on until the provider gives a final answer, so an operation that waits for one needs a next
lookup. The other review reasons need a person and are left alone.

Disputes: a case could be drafted again after its package had been sent, which withdrew that package,
even while nobody knew whether the network had it. The sent package counts again, what was prepared
after it is withdrawn, and the case is submitted, or waits for the network's answer. A rejected package
left its case waiting for an approval; whoever drafts gets it back. The workflow run of a submitted case
was never closed; it ended with the submission.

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
    # A failed attempt is one that the network does not have. Any other was sent, or may have been.
    op.execute(
        "UPDATE dispute_package_versions p SET status = 'INVALIDATED' "
        "WHERE p.status IN ('FROZEN', 'APPROVED') "
        "AND EXISTS (SELECT 1 FROM dispute_submission_attempts a "
        "WHERE a.dispute_case_id = p.dispute_case_id AND a.status <> 'FAILED') "
        "AND NOT EXISTS (SELECT 1 FROM dispute_submission_attempts a "
        "WHERE a.package_version_id = p.id AND a.status <> 'FAILED')"
    )
    op.execute(
        "UPDATE dispute_package_versions p SET status = 'APPROVED' "
        "WHERE p.status = 'INVALIDATED' AND EXISTS (SELECT 1 FROM dispute_submission_attempts a "
        "WHERE a.package_version_id = p.id AND a.status <> 'FAILED')"
    )
    op.execute(
        "UPDATE approval_requests r SET updated_at = now(), "
        "status = CASE p.status WHEN 'INVALIDATED' THEN 'INVALIDATED' ELSE 'APPROVED' END "
        "FROM dispute_package_versions p "
        "WHERE r.artifact_id = p.workflow_artifact_id AND r.status <> 'REJECTED' "
        "AND EXISTS (SELECT 1 FROM dispute_submission_attempts a "
        "WHERE a.dispute_case_id = p.dispute_case_id AND a.status <> 'FAILED')"
    )
    op.execute(
        "UPDATE dispute_cases c SET status = a.status, updated_at = now() FROM ("
        "SELECT dispute_case_id, CASE WHEN bool_or(status = 'SUCCEEDED') "
        "THEN 'SUBMITTED' ELSE 'SUBMITTING' END AS status FROM dispute_submission_attempts "
        "WHERE status <> 'FAILED' GROUP BY dispute_case_id) a "
        "WHERE a.dispute_case_id = c.id AND c.status <> a.status"
    )
    op.execute(
        "UPDATE dispute_cases c SET status = 'DRAFTED', updated_at = now() "
        "WHERE c.status = 'WAITING_FOR_APPROVAL' AND NOT EXISTS ("
        "SELECT 1 FROM dispute_package_versions p "
        "JOIN approval_requests r ON r.artifact_id = p.workflow_artifact_id "
        "WHERE p.dispute_case_id = c.id AND r.status = 'PENDING')"
    )
    op.execute(
        "UPDATE workflow_runs r SET status = 'SUCCEEDED', completed_at = c.submitted_at, "
        "updated_at = now() FROM dispute_cases c "
        "WHERE c.workflow_run_id = r.id AND c.status = 'SUBMITTED' AND r.completed_at IS NULL"
    )
    # Check the changed rows now. A deferred check would stop a later migration in this transaction
    # from altering the tables.
    op.execute("SET CONSTRAINTS ALL IMMEDIATE")


def downgrade() -> None:
    pass
