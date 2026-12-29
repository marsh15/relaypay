import csv
import hashlib
import io
import json
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import TypedDict

import pytest
from relaypay.errors import RelayPayError
from relaypay.idempotency import canonical_json_bytes
from relaypay.identity.models import (
    AuditRecord,
)
from relaypay.identity.security import Principal
from relaypay.ids import new_public_id, new_uuid
from relaypay.payments.models import Authorization, Capture, Customer, PaymentIntent
from relaypay.provider_operations.models import ProviderOperation
from relaypay.reconciliation.models import (
    MismatchEvidenceVersion,
    MismatchWorkflowHistory,
    ReconciliationMatch,
    ReconciliationMismatch,
    ReconciliationRun,
)
from relaypay.reconciliation.service import (
    claim_reconciliation_run,
    import_statement,
    parse_statement,
    process_reconciliation_claim,
    run_reconciliation_batch,
)
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from tests.support.db import (
    relaypay_factory,
)
from tests.support.operator_http import admin_client, console_user
from tests.support.world import World, build_world

pytestmark = pytest.mark.integration


class ImportArguments(TypedDict):
    principal: Principal
    environment_public_id: str
    provider: str
    source_reference: str
    source_format: str
    period_start: datetime
    period_end: datetime
    raw_bytes: bytes


@pytest.fixture(scope="module")
def factory() -> Iterator[sessionmaker[Session]]:
    with relaypay_factory("m2-reconciliation-test") as session_factory:
        yield session_factory


def _statement(occurred_at: datetime, *, amount: int = 100_000) -> bytes:
    return json.dumps(
        {
            "items": [
                {
                    "amount": amount,
                    "currency": "INR",
                    "occurredAt": occurred_at.isoformat(),
                    "operationKind": "CAPTURE",
                    "providerItemId": f"provider_{uuid.uuid4().hex}",
                    "stableKey": f"capture:pay_{uuid.uuid4().hex}",
                    "status": "SUCCEEDED",
                }
            ]
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode()


def test_a_statement_import_is_audited_and_its_items_are_immutable(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="m2-import")
    now = datetime.now(UTC)
    raw_bytes = _statement(now)
    source_reference = f"provider_daily_{uuid.uuid4().hex}"
    arguments = ImportArguments(
        principal=world.admin_principal,
        environment_public_id=world.environment_public_id,
        provider="PAYMENT_PROVIDER",
        source_reference=source_reference,
        source_format="JSON",
        period_start=now - timedelta(hours=1),
        period_end=now + timedelta(hours=1),
        raw_bytes=raw_bytes,
    )
    with factory() as session, session.begin():
        first = import_statement(session, **arguments)
        assert first.created
        assert first.reconciliation_run.status == "PENDING"
        first_import_id = first.statement_import.id

    with factory() as session, session.begin():
        audit = session.scalar(
            select(AuditRecord).where(
                AuditRecord.action == "STATEMENT_IMPORTED",
                AuditRecord.target_id == first.statement_import.public_id,
            )
        )
        assert audit is not None
        assert audit.details["sha256"] == hashlib.sha256(raw_bytes).hexdigest()

    with pytest.raises(DBAPIError), factory() as session, session.begin():
        session.execute(
            text("UPDATE statement_items SET amount = amount + 1 WHERE statement_import_id = :id"),
            {"id": first_import_id},
        )


@pytest.mark.parametrize("amount", [" 12", "+12", "1_000", "١٢", "012"])
def test_statement_parser_rejects_noncanonical_amounts(amount: str) -> None:
    row = json.loads(_statement(datetime.now(UTC)))
    row["items"][0]["amount"] = amount
    with pytest.raises(RelayPayError) as raised:
        parse_statement(json.dumps(row).encode(), "JSON")
    assert raised.value.code == "INVALID_STATEMENT"
    assert raised.value.message == "Statement field amount is invalid"


def test_statement_parser_preserves_canonical_amount_behavior() -> None:
    row = json.loads(_statement(datetime.now(UTC)))
    row["items"][0]["amount"] = "12"
    assert parse_statement(json.dumps(row).encode(), "JSON")[0].amount == 12
    row["items"][0]["amount"] = "0"
    with pytest.raises(RelayPayError) as raised:
        parse_statement(json.dumps(row).encode(), "JSON")
    assert raised.value.code == "INVALID_STATEMENT"
    assert raised.value.message == "Statement field amount must be positive"


def test_statement_parser_accepts_csv_and_rejects_duplicate_items() -> None:
    occurred_at = datetime.now(UTC)
    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output,
        fieldnames=[
            "providerItemId",
            "stableKey",
            "operationKind",
            "amount",
            "currency",
            "status",
            "occurredAt",
        ],
    )
    writer.writeheader()
    writer.writerow(
        {
            "providerItemId": "provider_item_1",
            "stableKey": "capture:payment_1",
            "operationKind": "CAPTURE",
            "amount": "100000",
            "currency": "INR",
            "status": "SUCCEEDED",
            "occurredAt": occurred_at.isoformat(),
        }
    )
    parsed = parse_statement(output.getvalue().encode(), "CSV")
    assert len(parsed) == 1
    assert parsed[0].amount == 100_000

    duplicated = json.dumps(
        {
            "items": [
                {
                    "providerItemId": "duplicate",
                    "stableKey": f"capture:{index}",
                    "operationKind": "CAPTURE",
                    "amount": 1,
                    "currency": "INR",
                    "status": "SUCCEEDED",
                    "occurredAt": occurred_at.isoformat(),
                }
                for index in range(2)
            ]
        }
    ).encode()
    with pytest.raises(RelayPayError) as error:
        parse_statement(duplicated, "JSON")
    assert error.value.code == "INVALID_STATEMENT"


def test_concurrent_statement_source_replay_creates_one_import_and_run(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="m2-concurrent")
    now = datetime.now(UTC)
    arguments = ImportArguments(
        principal=world.admin_principal,
        environment_public_id=world.environment_public_id,
        provider="PAYMENT_PROVIDER",
        source_reference=f"concurrent-replay-{uuid.uuid4().hex}",
        source_format="JSON",
        period_start=now - timedelta(minutes=1),
        period_end=now + timedelta(minutes=1),
        raw_bytes=_statement(now),
    )

    def execute_import() -> tuple[bool, uuid.UUID, uuid.UUID]:
        with factory() as session, session.begin():
            result = import_statement(session, **arguments)
            return result.created, result.statement_import.id, result.reconciliation_run.id

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: execute_import(), range(2)))
    assert {created for created, _, _ in results} == {False, True}
    assert len({statement_id for _, statement_id, _ in results}) == 1
    assert len({run_id for _, _, run_id in results}) == 1


def _add_authorization(
    session: Session,
    *,
    world: World,
    customer: Customer,
    stable_key: str,
    amount: int = 100_000,
) -> tuple[ProviderOperation, Authorization, PaymentIntent]:
    payment = PaymentIntent(
        public_id=new_public_id("pay"),
        organisation_id=world.organisation_id,
        environment_id=world.environment_id,
        customer_id=customer.id,
        merchant_reference=f"m2-payment-{uuid.uuid4().hex}",
        amount=amount,
        currency="INR",
    )
    session.add(payment)
    session.flush([payment])
    operation_id = new_uuid()
    authorization_id = new_uuid()
    response = canonical_json_bytes({"status": "SUCCEEDED"})
    operation = ProviderOperation(
        id=operation_id,
        public_id=new_public_id("op"),
        organisation_id=world.organisation_id,
        environment_id=world.environment_id,
        payment_intent_id=payment.id,
        resource_type="AUTHORIZATION",
        resource_id=authorization_id,
        kind="AUTHORIZE",
        stable_provider_key=stable_key,
        status="SUCCEEDED",
        attempt_count=1,
        apply_failure_count=0,
        provider_request_bytes=b"{}",
        provider_request_sha256=hashlib.sha256(b"{}").digest(),
        last_sent_at=datetime.now(UTC),
        terminal_http_status=200,
        terminal_response_headers={"Content-Type": "application/json"},
        terminal_response_bytes=response,
        terminal_response_sha256=hashlib.sha256(response).digest(),
        finalized_at=datetime.now(UTC),
    )
    authorization = Authorization(
        id=authorization_id,
        public_id=new_public_id("auth"),
        organisation_id=world.organisation_id,
        environment_id=world.environment_id,
        payment_intent_id=payment.id,
        provider_operation_id=operation.id,
        amount=amount,
        currency="INR",
        status="SUCCEEDED",
        authorized_at=datetime.now(UTC),
    )
    session.add_all([operation, authorization])
    session.flush([operation, authorization])
    return operation, authorization, payment


def _statement_item(
    *,
    stable_key: str,
    occurred_at: datetime,
    operation_kind: str = "AUTHORIZE",
    amount: int = 100_000,
    currency: str = "INR",
    status: str = "SUCCEEDED",
) -> dict[str, object]:
    return {
        "providerItemId": f"provider_{uuid.uuid4().hex}",
        "stableKey": stable_key,
        "operationKind": operation_kind,
        "amount": amount,
        "currency": currency,
        "status": status,
        "occurredAt": occurred_at.isoformat(),
    }


def test_leased_reconciliation_is_deterministic_and_covers_seeded_mismatches(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="m2-mismatches")
    now = datetime.now(UTC)
    with factory() as session, session.begin():
        customer = Customer(
            public_id=new_public_id("cus"),
            organisation_id=world.organisation_id,
            environment_id=world.environment_id,
            merchant_customer_reference=f"m2-customer-{uuid.uuid4().hex}",
            display_name="Synthetic M2 customer",
        )
        session.add(customer)
        session.flush([customer])
        exact, exact_authorization, exact_payment = _add_authorization(
            session,
            world=world,
            customer=customer,
            stable_key=f"authorize:exact:{uuid.uuid4().hex}",
        )
        amount_mismatch, _, _ = _add_authorization(
            session,
            world=world,
            customer=customer,
            stable_key=f"authorize:amount:{uuid.uuid4().hex}",
        )
        currency_mismatch, _, _ = _add_authorization(
            session,
            world=world,
            customer=customer,
            stable_key=f"authorize:currency:{uuid.uuid4().hex}",
        )
        status_mismatch, _, _ = _add_authorization(
            session,
            world=world,
            customer=customer,
            stable_key=f"authorize:status:{uuid.uuid4().hex}",
        )
        duplicate, _, _ = _add_authorization(
            session,
            world=world,
            customer=customer,
            stable_key=f"authorize:duplicate:{uuid.uuid4().hex}",
        )
        _add_authorization(
            session,
            world=world,
            customer=customer,
            stable_key=f"authorize:missing-provider:{uuid.uuid4().hex}",
        )
        capture_id = new_uuid()
        capture_operation = ProviderOperation(
            id=new_uuid(),
            public_id=new_public_id("op"),
            organisation_id=world.organisation_id,
            environment_id=world.environment_id,
            payment_intent_id=exact_payment.id,
            resource_type="CAPTURE",
            resource_id=capture_id,
            kind="CAPTURE",
            stable_provider_key=f"capture:missing-journal:{uuid.uuid4().hex}",
            status="PROCESSING",
            attempt_count=0,
            apply_failure_count=0,
        )
        capture = Capture(
            id=capture_id,
            public_id=new_public_id("cap"),
            organisation_id=world.organisation_id,
            environment_id=world.environment_id,
            payment_intent_id=exact_payment.id,
            authorization_id=exact_authorization.id,
            provider_operation_id=capture_operation.id,
            amount=100_000,
            currency="INR",
            status="PROCESSING",
        )
        session.add_all([capture_operation, capture])

    items = [
        _statement_item(stable_key=exact.stable_provider_key, occurred_at=now),
        _statement_item(
            stable_key=amount_mismatch.stable_provider_key, occurred_at=now, amount=100_001
        ),
        _statement_item(
            stable_key=currency_mismatch.stable_provider_key, occurred_at=now, currency="USD"
        ),
        _statement_item(
            stable_key=status_mismatch.stable_provider_key, occurred_at=now, status="DECLINED"
        ),
        _statement_item(stable_key=duplicate.stable_provider_key, occurred_at=now),
        _statement_item(stable_key=duplicate.stable_provider_key, occurred_at=now),
        _statement_item(stable_key=f"authorize:absent:{uuid.uuid4().hex}", occurred_at=now),
        _statement_item(
            stable_key=capture_operation.stable_provider_key,
            occurred_at=now,
            operation_kind="CAPTURE",
            status="SUCCEEDED",
        ),
    ]
    raw_bytes = json.dumps({"items": items}, separators=(",", ":"), sort_keys=True).encode()
    import_arguments = ImportArguments(
        principal=world.admin_principal,
        environment_public_id=world.environment_public_id,
        provider="PAYMENT_PROVIDER",
        source_reference=f"seeded-mismatches-{uuid.uuid4().hex}",
        source_format="JSON",
        period_start=now - timedelta(minutes=1),
        period_end=now + timedelta(minutes=1),
        raw_bytes=raw_bytes,
    )
    with factory() as session, session.begin():
        imported = import_statement(session, **import_arguments)
        run_id = imported.reconciliation_run.id

    claim = claim_reconciliation_run(factory, run_id=run_id)
    assert claim is not None
    assert process_reconciliation_claim(factory, claim)

    with factory() as session, session.begin():
        run = session.get(ReconciliationRun, run_id)
        assert run is not None
        assert run.status == "COMPLETED"
        mismatch_types = set(
            session.scalars(
                select(ReconciliationMismatch.mismatch_type).where(
                    ReconciliationMismatch.reconciliation_run_id == run_id
                )
            )
        )
        assert mismatch_types == {
            "MISSING_INTERNAL_TRANSACTION",
            "MISSING_PROVIDER_TRANSACTION",
            "AMOUNT_MISMATCH",
            "CURRENCY_MISMATCH",
            "STATUS_MISMATCH",
            "DUPLICATE_PROVIDER_EFFECT",
            "MISSING_INTERNAL_JOURNAL",
        }
        match_count = session.scalar(
            select(func.count())
            .select_from(ReconciliationMatch)
            .where(ReconciliationMatch.reconciliation_run_id == run_id)
        )
        mismatch_count = session.scalar(
            select(func.count())
            .select_from(ReconciliationMismatch)
            .where(ReconciliationMismatch.reconciliation_run_id == run_id)
        )
        evidence_count = session.scalar(
            select(func.count())
            .select_from(MismatchEvidenceVersion)
            .join(
                ReconciliationMismatch,
                ReconciliationMismatch.id == MismatchEvidenceVersion.reconciliation_mismatch_id,
            )
            .where(ReconciliationMismatch.reconciliation_run_id == run_id)
        )
        history_count = session.scalar(
            select(func.count())
            .select_from(MismatchWorkflowHistory)
            .join(
                ReconciliationMismatch,
                ReconciliationMismatch.id == MismatchWorkflowHistory.reconciliation_mismatch_id,
            )
            .where(ReconciliationMismatch.reconciliation_run_id == run_id)
        )
        assert match_count == 1
        assert mismatch_count == evidence_count == history_count == 9

    with factory() as session, session.begin():
        replay = import_statement(session, **import_arguments)
        assert not replay.created
        assert replay.reconciliation_run.id == run_id
    assert claim_reconciliation_run(factory, run_id=run_id) is None
    with factory() as session, session.begin():
        assert (
            session.scalar(
                select(func.count())
                .select_from(ReconciliationMismatch)
                .where(ReconciliationMismatch.reconciliation_run_id == run_id)
            )
            == mismatch_count
        )


def test_expired_reconciliation_lease_is_reclaimed_and_stale_claim_is_rejected(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="m2-lease")
    now = datetime.now(UTC)
    with factory() as session, session.begin():
        imported = import_statement(
            session,
            principal=world.admin_principal,
            environment_public_id=world.environment_public_id,
            provider="PAYMENT_PROVIDER",
            source_reference=f"lease-reclaim-{uuid.uuid4().hex}",
            source_format="JSON",
            period_start=now - timedelta(minutes=1),
            period_end=now + timedelta(minutes=1),
            raw_bytes=b'{"items":[]}',
        )
        run_id = imported.reconciliation_run.id
    stale = claim_reconciliation_run(factory, run_id=run_id, lease_seconds=-1)
    assert stale is not None
    reclaimed = claim_reconciliation_run(factory, run_id=run_id)
    assert reclaimed is not None
    assert reclaimed.lease_token != stale.lease_token
    assert not process_reconciliation_claim(factory, stale)
    assert process_reconciliation_claim(factory, reclaimed)
    with factory() as session, session.begin():
        run = session.get(ReconciliationRun, run_id)
        assert run is not None
        assert run.status == "COMPLETED"
        assert run.attempt_count == 2


def test_statement_import_http_contract_enforces_csrf_replay_and_conflict(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="m2-http")
    now = datetime.now(UTC)
    raw_bytes = _statement(now)
    source_reference = f"http-import-{uuid.uuid4().hex}"
    form = {
        "provider": "PAYMENT_PROVIDER",
        "sourceReference": source_reference,
        "sourceFormat": "JSON",
        "periodStart": (now - timedelta(minutes=1)).isoformat(),
        "periodEnd": (now + timedelta(minutes=1)).isoformat(),
    }
    path = f"/api/admin/v1/environments/{world.environment_public_id}/statement-imports"
    with admin_client(console_user(factory, world, role="ORGANISATION_ADMIN")) as client:
        first = client.post(
            path,
            data=form,
            files={"statement": ("statement.json", raw_bytes, "application/json")},
        )
        replay = client.post(
            path,
            data=form,
            files={"statement": ("statement.json", raw_bytes, "application/json")},
        )
        assert first.status_code == 201, first.text
        assert replay.status_code == 200, replay.text
        assert first.json() == replay.json()
        conflict = client.post(
            path,
            data=form,
            files={"statement": ("statement.json", _statement(now, amount=1), "application/json")},
        )
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "STATEMENT_SOURCE_CONFLICT"
        del client.headers["X-CSRF-Token"]
        missing_csrf = client.post(
            path,
            data=form | {"sourceReference": f"no-csrf-{uuid.uuid4().hex}"},
            files={"statement": ("statement.json", raw_bytes, "application/json")},
        )
        assert missing_csrf.status_code == 403
        assert missing_csrf.json()["error"]["code"] == "CSRF_INVALID"


def _evidence_digests(factory: sessionmaker[Session], world: World) -> list[bytes]:
    with factory() as session, session.begin():
        return list(
            session.scalars(
                select(MismatchEvidenceVersion.evidence_sha256)
                .where(MismatchEvidenceVersion.organisation_id == world.organisation_id)
                .order_by(MismatchEvidenceVersion.version)
            )
        )


def test_an_operator_works_a_mismatch_from_evidence_to_resolution(
    factory: sessionmaker[Session],
) -> None:
    world = build_world(factory, label="mismatch-http")
    email = console_user(factory, world, role="ORGANISATION_ADMIN")
    now = datetime.now(UTC)
    base = f"/api/admin/v1/environments/{world.environment_public_id}"
    with admin_client(email) as client:
        imported = client.post(
            f"{base}/statement-imports",
            data={
                "provider": "PAYMENT_PROVIDER",
                "sourceReference": f"mismatch-{uuid.uuid4().hex}",
                "sourceFormat": "JSON",
                "periodStart": (now - timedelta(minutes=1)).isoformat(),
                "periodEnd": (now + timedelta(minutes=1)).isoformat(),
            },
            files={"statement": ("statement.json", _statement(now), "application/json")},
        )
        assert imported.status_code == 201, imported.text
        mismatches = f"{base}/reconciliation-mismatches"
        for _ in range(50):  # the batch is shared, so other tests' runs may go first
            if client.get(mismatches).json():
                break
            run_reconciliation_batch(factory)
        found = client.get(mismatches).json()[0]
        one = f"{mismatches}/{found['id']}"
        # Enough to choose what to work on without opening each one.
        assert found["statementAmount"] == 100_000 and found["recordedAmount"] is None
        [run] = client.get(f"{base}/reconciliation-runs").json()
        assert (found["runId"], found["sourceReference"]) == (
            run["id"],
            run["sourceReference"],
        )
        assert run["mismatchTypes"] == {"MISSING_INTERNAL_TRANSACTION": 1}
        assert client.get(mismatches, params={"runId": run["id"]}).json() == [found]
        assert client.get(mismatches, params={"runId": "rec_other"}).json() == []

        detail = client.get(one).json()
        assert detail["status"] == "OPEN"
        (version,) = detail["evidenceVersions"]
        assert version["version"] == 1
        assert version["evidence"]["statementItem"]["amount"] > 0
        assert version["evidence"]["internal"] is None

        first_digest = _evidence_digests(factory, world)
        assert client.post(f"{one}/evidence-versions", json={}).status_code == 201
        assert client.post(f"{one}/acknowledge", json={"note": "Seen"}).status_code == 200
        assert client.post(f"{one}/resolve", json={"note": "Done"}).status_code == 200
        again = client.post(f"{one}/acknowledge", json={"note": "Too late"})
        assert again.status_code == 409
        assert again.json()["error"]["code"] == "INVALID_MISMATCH_TRANSITION"
        detail = client.get(one).json()
        assert (detail["status"], detail["acknowledgementNote"], detail["resolutionNote"]) == (
            "RESOLVED",
            "Seen",
            "Done",
        )
        assert detail["resolvedAt"] is not None and detail["compensatingJournalId"] is None
        assert [item["version"] for item in detail["evidenceVersions"]] == [2, 1]
        # The refresh added a version and left the first one as it was.
        assert _evidence_digests(factory, world)[:1] == first_digest
        with factory() as session, session.begin():
            history = session.scalars(
                select(MismatchWorkflowHistory.to_status)
                .where(MismatchWorkflowHistory.organisation_id == world.organisation_id)
                .order_by(MismatchWorkflowHistory.created_at, MismatchWorkflowHistory.id)
            ).all()
        assert history == ["OPEN", "ACKNOWLEDGED", "RESOLVED"]

        other = build_world(factory, label="mismatch-foreign")
        foreign = one.replace(world.environment_public_id, other.environment_public_id)
        assert client.get(foreign).status_code == 404
