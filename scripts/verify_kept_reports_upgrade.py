"""Prove that RelayPay 0042 to 0044 and commerce 0002 keep every row, both ways.

In isolated schemas at the releases before them:

1. The upgrades change no attempt and no link. Of the operations in review, only those that wait for
   the provider's answer get a next lookup, because the release before them had stopped asking.
2. An unknown attempt then takes one verified outcome, a stored command answer cannot be changed,
   and a failed payment link can be kept.
3. The RelayPay downgrade is clean while nothing uses the new room, and refused, changing nothing,
   once an attempt has been resolved. The commerce downgrade deletes exactly the failed links.
"""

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


def _add(engine: Engine, row: object) -> None:
    with Session(engine) as session, session.begin():
        session.add(row)


def _verify_relaypay() -> None:
    before, after = "0041_one_active_connector", "0044_ask_again_in_review"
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

        command.upgrade(config, after)
        assert _rows(engine, attempts) == original, "the upgrade changed an attempt"
        with engine.connect() as connection:
            asked_again = connection.scalars(
                text("SELECT review_reason FROM provider_operations WHERE next_lookup_at <= now()")
            ).all()
        assert set(asked_again) == {"PROVIDER_INDETERMINATE", "PENDING_DEADLINE_EXCEEDED"}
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
