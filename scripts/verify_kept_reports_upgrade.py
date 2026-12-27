"""Prove that RelayPay 0042 to 0044 and commerce 0002 keep every row, both ways.

In isolated schemas at the releases before them:

1. The upgrades change no attempt and no link. Of the operations in review, only those that wait for
   the provider's answer get a next lookup, because the release before them had stopped asking. Of a
   dispute, the package that was sent counts, and a rejected one is back with whoever drafts.
2. An unknown attempt then takes one verified outcome, a stored command answer cannot be changed,
   and a failed payment link can be kept.
3. The RelayPay downgrade is clean while nothing uses the new room, and refused, changing nothing,
   once an attempt has been resolved. The commerce downgrade deletes exactly the failed links.
"""

import hashlib
import os
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from relaypay.agent_runtime.models import ApprovalRequest, WorkflowRun
from relaypay.disputes.models import DisputeCase, DisputePackageVersion, DisputeSubmissionAttempt
from relaypay.identity.models import AdminCommandAnswer
from relaypay.mock_commerce.models import CommerceAccount, CommerceOrder, CommercePaymentLink
from relaypay.provider_operations.models import ProviderOperation
from relaypay.subscriptions.models import RecurringPaymentAttempt
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from scripts.verify_m2_upgrade import (
    RELAYPAY_CONFIG_PATH,
    ROOT,
    _base_url,
    _configuration,
    _create_schema,
    _drop_schema,
    _schema_url,
)

COMMERCE_CONFIG_PATH = ROOT / "migrations" / "commerce" / "alembic.ini"


@contextmanager
def _isolated(config_path: Path, key: str) -> Iterator[tuple[Config, Engine]]:
    base, schema = _base_url(config_path, key), f"kept_reports_{uuid.uuid4().hex}"
    url = _schema_url(base, schema)
    _create_schema(base, schema)
    engine = create_engine(url)
    try:
        with patch.dict(os.environ, {key: url}):
            yield _configuration(config_path, url), engine
    finally:
        engine.dispose()
        _drop_schema(base, schema)


def _rows(engine: Engine, table: str) -> list[object]:
    with engine.connect() as connection:
        query = f"SELECT to_jsonb(t) FROM {table} t ORDER BY t.id"  # noqa: S608
        return [row[0] for row in connection.execute(text(query))]


def _version(engine: Engine) -> str:
    with engine.connect() as connection:
        return str(connection.scalar(text("SELECT version_num FROM alembic_version")))


def _refused(work: Callable[[], object], error: type[DBAPIError]) -> DBAPIError:
    try:
        work()
    except error as refused:
        return refused
    raise AssertionError("the database accepted what it must refuse")


def _attempt(provider_attempt_id: str, number: int, outcome: str) -> RecurringPaymentAttempt:
    return RecurringPaymentAttempt(
        public_id=f"rpa_{uuid.uuid4().hex}",
        organisation_id=uuid.uuid4(),
        environment_id=uuid.uuid4(),
        invoice_id=uuid.uuid4(),
        attempt_number=number,
        provider_attempt_id=provider_attempt_id,
        provider_code="TRANSPORT_UNKNOWN",
        outcome=outcome,
        evidence={},
        evidence_sha256=bytes(32),
        occurred_at=datetime.now(UTC),
    )


def _in_review(reason: str) -> ProviderOperation:
    """An operation in review as the previous release left it: sent, and with no next lookup."""
    return ProviderOperation(
        public_id=f"op_{uuid.uuid4().hex}",
        organisation_id=uuid.uuid4(),
        environment_id=uuid.uuid4(),
        payment_intent_id=uuid.uuid4(),
        resource_type="CAPTURE",
        resource_id=uuid.uuid4(),
        kind="CAPTURE",
        stable_provider_key=f"capture:{uuid.uuid4().hex}",
        status="REQUIRES_REVIEW",
        review_reason=reason,
        provider_request_bytes=b"{}",
        provider_request_sha256=bytes(32),
        attempt_count=6,
        last_sent_at=datetime.now(UTC),
    )


def _add(engine: Engine, *rows: object) -> None:
    with Session(engine) as session, session.begin():
        session.add_all(rows)


# Disputes as the previous release left them, and what the upgrade makes of each: the status of the
# case, then for each package its status, that of its approval request and that of its submission.
_Package = tuple[str, str, str | None]
_DISPUTES: dict[str, tuple[tuple[str, list[_Package]], tuple[str, list[_Package]]]] = {
    "drafted again after the answer": (
        ("DRAFTED", [("SUBMITTED", "INVALIDATED", "SUCCEEDED")]),
        ("SUBMITTED", [("SUBMITTED", "APPROVED", "SUCCEEDED")]),
    ),
    "packaged again after the answer": (
        (
            "WAITING_FOR_APPROVAL",
            [("SUBMITTED", "INVALIDATED", "SUCCEEDED"), ("FROZEN", "PENDING", None)],
        ),
        (
            "SUBMITTED",
            [("SUBMITTED", "APPROVED", "SUCCEEDED"), ("INVALIDATED", "INVALIDATED", None)],
        ),
    ),
    "drafted again, answer unknown": (
        ("DRAFTED", [("INVALIDATED", "INVALIDATED", "SENT")]),
        ("SUBMITTING", [("APPROVED", "APPROVED", "SENT")]),
    ),
    "approved again, answer unknown": (
        ("APPROVED", [("INVALIDATED", "INVALIDATED", "AMBIGUOUS"), ("APPROVED", "APPROVED", None)]),
        (
            "SUBMITTING",
            [("APPROVED", "APPROVED", "AMBIGUOUS"), ("INVALIDATED", "INVALIDATED", None)],
        ),
    ),
    "then rejected, answer unknown": (
        (
            "WAITING_FOR_APPROVAL",
            [("INVALIDATED", "INVALIDATED", "SENT"), ("FROZEN", "REJECTED", None)],
        ),
        ("SUBMITTING", [("APPROVED", "APPROVED", "SENT"), ("INVALIDATED", "REJECTED", None)]),
    ),
    "two answers sent, one accepted": (
        (
            "SUBMITTING",
            [("SUBMITTED", "INVALIDATED", "SUCCEEDED"), ("APPROVED", "APPROVED", "SENT")],
        ),
        ("SUBMITTED", [("SUBMITTED", "APPROVED", "SUCCEEDED"), ("APPROVED", "APPROVED", "SENT")]),
    ),
    "drafted again after a refusal": (
        ("DRAFTED", [("INVALIDATED", "INVALIDATED", "FAILED")]),
        ("DRAFTED", [("INVALIDATED", "INVALIDATED", "FAILED")]),
    ),
    "rejected": (
        ("WAITING_FOR_APPROVAL", [("FROZEN", "REJECTED", None)]),
        ("DRAFTED", [("FROZEN", "REJECTED", None)]),
    ),
    "waiting": (
        ("WAITING_FOR_APPROVAL", [("FROZEN", "PENDING", None)]),
        ("WAITING_FOR_APPROVAL", [("FROZEN", "PENDING", None)]),
    ),
}


def _dispute(name: str, case_status: str, packages: list[_Package]) -> list[object]:
    scope = {"organisation_id": uuid.uuid4(), "environment_id": uuid.uuid4()}
    case_id, run_id = uuid.uuid4(), uuid.uuid4()
    digest = hashlib.sha256(name.encode()).digest()
    answered = any(attempt == "SUCCEEDED" for *_, attempt in packages)
    rows: list[object] = [
        WorkflowRun(
            id=run_id,
            public_id=name,
            workflow_definition_id=uuid.uuid4(),
            route="EVENT:dispute.created.v1",
            idempotency_digest=digest,
            status="RUNNING",
            token_budget=0,
            cost_budget_usd_micros=0,
            tokens_used=0,
            cost_used_usd_micros=0,
            **scope,
        ),
        DisputeCase(
            id=case_id,
            public_id=name,
            payment_intent_id=uuid.uuid4(),
            network_dispute_id=name,
            reason_code="OTHER",
            amount=1,
            currency="INR",
            due_at=datetime.now(UTC),
            source_snapshot={},
            source_sha256=digest,
            status=case_status,
            workflow_run_id=run_id,
            submitted_at=datetime.now(UTC) if answered else None,
            **scope,
        ),
    ]
    for version, (package_status, request_status, attempt_status) in enumerate(packages, start=1):
        package_id, artifact_id, key = uuid.uuid4(), uuid.uuid4(), f"{name} {version}"
        digest = hashlib.sha256(key.encode()).digest()
        rows += [
            DisputePackageVersion(
                id=package_id,
                public_id=key,
                dispute_case_id=case_id,
                draft_version_id=uuid.uuid4(),
                workflow_artifact_id=artifact_id,
                version=version,
                manifest={},
                package_bytes=b"",
                package_sha256=digest,
                byte_length=0,
                status=package_status,
                **scope,
            ),
            ApprovalRequest(
                public_id=key,
                workflow_run_id=uuid.uuid4(),
                artifact_id=artifact_id,
                artifact_sha256=digest,
                maker_user_id=uuid.uuid4(),
                status=request_status,
                **scope,
            ),
        ]
        if attempt_status is not None:
            rows.append(
                DisputeSubmissionAttempt(
                    public_id=key,
                    dispute_case_id=case_id,
                    package_version_id=package_id,
                    attempt_number=version,
                    stable_key=key,
                    request_sha256=digest,
                    status=attempt_status,
                    sent_at=datetime.now(UTC),
                    **scope,
                )
            )
    return rows


def _stored_disputes(engine: Engine) -> dict[str, tuple[str, list[_Package]]]:
    stored: dict[str, tuple[str, list[_Package]]] = {}
    with engine.connect() as connection:
        for name, case_status, *package in connection.execute(
            text(
                "SELECT c.public_id, c.status, p.status, r.status, a.status FROM dispute_cases c "
                "JOIN dispute_package_versions p ON p.dispute_case_id = c.id "
                "JOIN approval_requests r ON r.artifact_id = p.workflow_artifact_id "
                "LEFT JOIN dispute_submission_attempts a ON a.package_version_id = p.id "
                "ORDER BY p.version"
            )
        ):
            stored.setdefault(name, (case_status, []))[1].append(tuple(package))
    return stored


def _verify_relaypay() -> None:
    before, after = "0041_one_active_connector", "0044_left_over_states"
    attempts, answers = "recurring_payment_attempts", "admin_command_answers"
    with _isolated(RELAYPAY_CONFIG_PATH, "RELAYPAY_MIGRATION_DATABASE_URL") as (config, engine):
        command.upgrade(config, before)
        _without_foreign_keys(engine, attempts)
        for name in ("first", "second"):
            _add(engine, _attempt(name, 1, "TRANSPORT_UNKNOWN"))
        original = _rows(engine, attempts)
        _refused(lambda: _add(engine, _attempt("first", 2, "VERIFIED_FAILED")), IntegrityError)
        _without_foreign_keys(engine, "provider_operations")
        # Nor do these need the resource that a trigger looks for.
        _run(engine, "ALTER TABLE provider_operations DISABLE TRIGGER USER")
        for reason in ("PROVIDER_INDETERMINATE", "PENDING_DEADLINE_EXCEEDED", "INVALID_EVIDENCE"):
            _add(engine, _in_review(reason))
        for table in ("dispute_cases", "dispute_package_versions", "dispute_submission_attempts"):
            _without_foreign_keys(engine, table)
        for table in ("approval_requests", "workflow_runs"):
            _without_foreign_keys(engine, table)
        for name, (left_over, _) in _DISPUTES.items():
            _add(engine, *_dispute(name, *left_over))

        command.upgrade(config, after)
        assert _rows(engine, attempts) == original, "the upgrade changed an attempt"
        with engine.connect() as connection:
            asked_again = connection.scalars(
                text("SELECT review_reason FROM provider_operations WHERE next_lookup_at <= now()")
            ).all()
        assert set(asked_again) == {"PROVIDER_INDETERMINATE", "PENDING_DEADLINE_EXCEEDED"}
        repaired = {name: after_it for name, (_, after_it) in _DISPUTES.items()}
        assert _stored_disputes(engine) == repaired
        with engine.connect() as connection:
            closed = connection.execute(
                text(
                    "SELECT c.public_id, r.completed_at = c.submitted_at FROM dispute_cases c "
                    "JOIN workflow_runs r ON r.id = c.workflow_run_id WHERE r.status <> 'RUNNING'"
                )
            )
            submitted = [name for name, (case, _) in repaired.items() if case == "SUBMITTED"]
            assert dict(closed.tuples().all()) == dict.fromkeys(submitted, True)
        command.downgrade(config, before)
        assert _rows(engine, attempts) == original, "the downgrade changed an attempt"

        command.upgrade(config, after)
        _add(engine, _attempt("first", 2, "VERIFIED_FAILED"))
        _refused(lambda: _add(engine, _attempt("first", 3, "VERIFIED_SUCCEEDED")), IntegrityError)
        resolved = _rows(engine, attempts)
        _refused(lambda: command.downgrade(config, before), IntegrityError)
        assert _version(engine) == after, "a refused downgrade changed the schema"
        assert _rows(engine, attempts) == resolved, "a refused downgrade lost an attempt"

        _without_foreign_keys(engine, answers)
        _add(
            engine,
            AdminCommandAnswer(
                organisation_id=uuid.uuid4(),
                environment_id=uuid.uuid4(),
                key_digest=bytes(32),
                fingerprint_sha256=bytes(32),
                response_bytes=b"{}",
            ),
        )
        for change in (f"UPDATE {answers} SET response_bytes = ''", f"DELETE FROM {answers}"):  # noqa: S608
            refused = _refused(partial(_run, engine, change), DBAPIError)
            assert getattr(refused.orig, "sqlstate", None) == "55000"


def _run(engine: Engine, statement: str) -> None:
    with engine.begin() as connection:
        connection.execute(text(statement))


def _without_foreign_keys(engine: Engine, table: str) -> None:
    """The rows under test need no parents; the schema is thrown away afterwards."""
    with engine.begin() as connection:
        for name in connection.scalars(
            text(
                "SELECT conname FROM pg_constraint WHERE contype = 'f' AND conrelid = :t ::regclass"
            ),
            {"t": table},
        ).all():
            connection.execute(text(f"ALTER TABLE {table} DROP CONSTRAINT {name}"))


def _verify_commerce() -> None:
    before, after, links = "0001_commerce", "0002_failed_links", "commerce_payment_links"
    with _isolated(COMMERCE_CONFIG_PATH, "COMMERCE_MIGRATION_DATABASE_URL") as (config, engine):
        command.upgrade(config, before)
        with Session(engine) as session, session.begin():
            account = CommerceAccount(public_id="acc", name="acc", signing_secret_digest=bytes(32))
            session.add(account)
            session.flush()
            order = CommerceOrder(
                public_id="ord",
                commerce_account_id=account.id,
                external_reference="ord",
                total_amount=100,
                currency="INR",
                status="OPEN",
            )
            session.add(order)
            session.flush()
            order_id = order.id

        def link(status: str) -> None:
            _add(
                engine,
                CommercePaymentLink(
                    commerce_order_id=order_id,
                    relaypay_payment_id=f"pay_{status}",
                    linked_amount=1,
                    status=status,
                ),
            )

        for status in ("LINKED", "PAID", "REFUNDED"):
            link(status)
        original = _rows(engine, links)
        _refused(lambda: link("FAILED"), IntegrityError)

        command.upgrade(config, after)
        assert _rows(engine, links) == original, "the upgrade changed a link"
        link("FAILED")
        command.downgrade(config, before)
        assert _rows(engine, links) == original, "the downgrade must delete only the failed link"
        _refused(lambda: link("FAILED"), IntegrityError)


def main() -> None:
    _verify_relaypay()
    _verify_commerce()
    print(
        "0042 to 0044 and commerce 0002: rows kept, new room used, downgrades as documented: PASS"
    )


if __name__ == "__main__":
    main()
