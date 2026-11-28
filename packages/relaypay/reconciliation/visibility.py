"""Tenant-facing mismatch queries exclude historical account-wide automatic imports."""

# Old SYSTEM imports used auto:YYYY-MM-DD before the scheduler attributed rows to tenants.
# A manual import with the same reference is still visible. The audit record supplies provenance
# without altering an immutable import or its evidence.
VISIBLE_MISMATCH_SQL = """
NOT EXISTS (
    SELECT 1
    FROM reconciliation_runs AS run
    JOIN statement_imports AS statement ON statement.id = run.statement_import_id
    JOIN audit_records AS audit ON audit.target_id = statement.public_id
        AND audit.organisation_id = statement.organisation_id
        AND audit.environment_id = statement.environment_id
    WHERE run.id = reconciliation_mismatches.reconciliation_run_id
        AND statement.source_reference ~ '^auto:[0-9]{4}-[0-9]{2}-[0-9]{2}$'
        AND audit.actor_type = 'SYSTEM'
        AND audit.action = 'STATEMENT_IMPORTED'
        AND audit.target_type = 'STATEMENT_IMPORT'
)
"""
