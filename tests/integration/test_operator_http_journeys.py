"""Every operator workflow through HTTP, as the console and scripts call it.

The services have their own tests, but a request model or handler that refuses all input passes
those: the subscription invoice route rejected every JSON date from v0.12 until December 2026.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from relaypay.disputes.network import DeterministicDisputeNetwork
from relaypay.identity.models import User
from relaypay.risk_review.snapshot import DeterministicSiteSnapshotSource
from relaypay.subscriptions.network import (
    DeterministicCommunicationNetwork,
    DeterministicRecurringPaymentNetwork,
)
from relaypay.subscriptions.service import create_invoice, create_subscription
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from tests.integration.test_operator_dispute_workflow import Dispute, dispute
from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider
from tests.support.operator_http import admin_client, console_user
from tests.support.overlap import overlapping
from tests.support.world import World, authorize, build_world, create_payment, paid_payment

pytestmark = pytest.mark.integration

__all__ = ["dispute"]  # a fixture, used by name


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("operator-http-journeys") as session_factory:
        yield session_factory


@pytest.fixture(autouse=True)
def local_networks(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, network in (
        ("HTTPDisputeNetwork", DeterministicDisputeNetwork()),
        ("HTTPCommunicationNetwork", DeterministicCommunicationNetwork()),
        ("HTTPRecurringPaymentNetwork", DeterministicRecurringPaymentNetwork()),
    ):
        monkeypatch.setattr(f"apps.api.main.{name}", lambda _url, network=network: network)
    monkeypatch.setattr(
        "apps.api.routes.admin.risk.HTTPSiteSnapshotSource",
        lambda _url: DeterministicSiteSnapshotSource(),
    )


class Operator:
    """A signed-in client that expects each call to succeed."""

    def __init__(self, client: TestClient, world: World) -> None:
        self.client = client
        self.base = f"/api/admin/v1/environments/{world.environment_public_id}"

    def __call__(self, method: str, path: str, body: Any = None, key: str | None = None) -> Any:
        url = path if path.startswith("/api/") else self.base + path
        headers = {"Idempotency-Key": key or uuid.uuid4().hex}  # the console sends one every time
        response: httpx.Response = self.client.request(method, url, json=body, headers=headers)
        assert response.is_success, f"{method} {path}: {response.status_code} {response.text}"
        return response.json() if response.content else None


@pytest.fixture
def world(factory: sessionmaker[Session]) -> World:
    return build_world(factory, label="http-journey")


@pytest.fixture
def admin(factory: sessionmaker[Session], world: World) -> Iterator[Operator]:
    with admin_client(console_user(factory, world, role="ORGANISATION_ADMIN")) as client:
        yield Operator(client, world)


def test_subscription_recovery_from_invoice_to_opt_out(admin: Operator, world: World) -> None:
    subscription = admin(
        "POST",
        "/subscriptions",
        {
            "customerId": world.customer_public_id,
            "externalId": f"sub-{uuid.uuid4().hex}",
            "planReference": "plan",
            "amount": 10_000,
            "consent": {"channels": ["EMAIL"], "displayName": "Synthetic"},
        },
    )
    assert admin("GET", "/subscriptions")[0]["id"] == subscription["id"]
    invoice = admin(
        "POST",
        f"/subscriptions/{subscription['id']}/invoices",
        {"externalId": f"inv-{uuid.uuid4().hex}", "dueAt": datetime.now(UTC).isoformat()},
    )
    admin(
        "POST",
        f"/subscription-invoices/{invoice['id']}/failures",
        {
            "subscriptionId": subscription["id"],
            "providerAttemptId": uuid.uuid4().hex,
            "providerCode": "INSUFFICIENT_FUNDS",
            "outcome": "VERIFIED_FAILED",
            "evidence": {"source": "test"},
        },
    )
    listed = admin("GET", "/recovery-cases")[0]
    case_id = listed["id"]
    case = admin("GET", f"/recovery-cases/{case_id}")
    # Whose payment failed, for how much and why.
    assert (listed["customer"], listed["amount"]) == (case["customer"], 10_000)
    assert case["customer"]["id"] == world.customer_public_id
    assert case["failedAttempt"]["code"] == "INSUFFICIENT_FUNDS"
    message = next(item for item in case["actions"] if item["due"])
    assert admin("POST", f"/recovery-actions/{message['id']}/execute")["status"] == "EXECUTED"
    admin(
        "POST",
        f"/recovery-cases/{case_id}/opt-outs",
        {"sourceEventId": f"bev_{uuid.uuid4().hex}", "channel": "ALL"},
    )
    assert admin("GET", f"/recovery-cases/{case_id}")["terminationReason"] == "CUSTOMER_OPT_OUT"
    assert _audited(admin, case_id) == ["RECOVERY_OPT_OUT_RECORDED", "RECOVERY_ACTION_REQUESTED"]
    assert admin("GET", "/workflow-runs")
    run = admin("GET", f"/workflow-runs/{admin('GET', '/workflow-runs')[0]['id']}")
    assert run["source"] == {"type": "RECOVERY_CASE", "id": case_id}


def _audited(admin: Operator, target_id: str) -> list[str]:
    entries = admin("GET", "/operations/audit-logs?limit=100")["data"]
    return [item["action"] for item in entries if item["targetId"] == target_id]


def test_what_leads_to_a_recovery_charge_names_who_started_it(
    factory: sessionmaker[Session], world: World
) -> None:
    """A day after these three requests the worker charges the customer by itself."""

    def twice(path: str, body: dict[str, Any]) -> Any:
        key = uuid.uuid4().hex
        first = analyst("POST", path, body, key)
        assert analyst("POST", path, body, key) == first
        return first

    with admin_client(console_user(factory, world, role="OPERATIONS_ANALYST")) as client:
        analyst = Operator(client, world)
        subscription = twice(
            "/subscriptions",
            {
                "customerId": world.customer_public_id,
                "externalId": uuid.uuid4().hex,
                "planReference": "plan",
                "amount": 10_000,
                "consent": {"channels": ["EMAIL"], "displayName": "Synthetic"},
            },
        )["id"]
        invoice = twice(
            f"/subscriptions/{subscription}/invoices",
            {"externalId": uuid.uuid4().hex, "dueAt": datetime.now(UTC).isoformat()},
        )["id"]
        report = twice(
            f"/subscription-invoices/{invoice}/failures",
            {
                "subscriptionId": subscription,
                "providerAttemptId": uuid.uuid4().hex,
                "providerCode": "INSUFFICIENT_FUNDS",
                "outcome": "VERIFIED_FAILED",
                "evidence": {"source": "test"},
            },
        )
        entries = analyst("GET", "/operations/audit-logs?limit=100")["data"]

    recorded = [entry for entry in entries if entry["targetId"] in (subscription, invoice)]
    assert {entry["actorName"] for entry in recorded} == {"OPERATIONS_ANALYST"}
    assert [(entry["action"], entry["targetId"]) for entry in recorded] == [
        ("RECURRING_PAYMENT_REPORTED", invoice),
        ("SUBSCRIPTION_INVOICE_CREATED", invoice),
        ("SUBSCRIPTION_CREATED", subscription),
    ]
    assert [entry["details"] for entry in recorded] == [
        {
            "attemptId": report["attemptId"],
            "outcome": "VERIFIED_FAILED",
            "recoveryCaseId": report["caseId"],
        },
        {"subscriptionId": subscription, "amount": 10_000},
        {"customerId": world.customer_public_id, "amount": 10_000},
    ]


def test_equal_requests_at_the_same_moment_make_one_subscription_and_one_invoice(
    factory: sessionmaker[Session], admin: Operator, world: World
) -> None:
    consent = {"channels": ["EMAIL"], "displayName": "Synthetic"}
    terms = {"externalId": uuid.uuid4().hex, "planReference": "plan", "amount": 10_000}
    due_at = datetime.now(UTC)
    stored: dict[str, Any] = {}

    def subscribe(session: Session) -> None:
        stored["subscription"] = create_subscription(
            session,
            organisation_id=world.organisation_id,
            environment_id=world.environment_id,
            customer_public_id=world.customer_public_id,
            external_id=str(terms["externalId"]),
            plan_reference="plan",
            amount=10_000,
            consent=consent,
        )

    def invoice(session: Session) -> None:
        stored["invoice"] = create_invoice(
            session, subscription=stored["subscription"], external_id="march", due_at=due_at
        )

    body = {"customerId": world.customer_public_id, "consent": consent, **terms}
    second = overlapping(
        factory, "relaypay-api", subscribe, lambda: admin("POST", "/subscriptions", body)
    )
    assert second["id"] == stored["subscription"].public_id
    path = f"/subscriptions/{second['id']}/invoices"
    march = {"externalId": "march", "dueAt": due_at.isoformat()}
    second = overlapping(factory, "relaypay-api", invoice, lambda: admin("POST", path, march))
    assert second["id"] == stored["invoice"].public_id


def test_a_question_that_starts_the_standard_policy_names_who_asked(
    factory: sessionmaker[Session], world: World
) -> None:
    with admin_client(console_user(factory, world, role="VIEWER")) as client:
        viewer = Operator(client, world)
        for question in ("What is the weather like?", "And tomorrow?"):
            viewer("POST", "/settlement-questions", {"question": question})
        [policy] = viewer("GET", "/settlement-policies")
        entries = viewer("GET", "/operations/audit-logs?limit=100")["data"]
    [started] = [entry for entry in entries if entry["targetId"] == policy["id"]]
    assert (started["action"], started["actorName"], started["details"]) == (
        "SETTLEMENT_POLICY_ACTIVATED",
        "VIEWER",
        {"merchantAccountId": world.merchant_public_id, "version": 1},
    )


def test_a_step_that_the_finished_run_did_not_need_is_skipped(admin: Operator) -> None:
    question = admin("POST", "/settlement-questions", {"question": "What is the weather like?"})
    assert question["status"] == "CLARIFICATION"
    run = admin("GET", f"/workflow-runs/{admin('GET', '/workflow-runs')[0]['id']}")
    assert run["source"] == {"type": "SETTLEMENT_QUESTION", "id": question["id"]}
    assert [step["status"] for step in run["steps"]] == ["SUCCEEDED", "SKIPPED"]


def test_merchant_money_from_account_to_payout(
    factory: sessionmaker[Session], admin: Operator, world: World
) -> None:
    paid_payment(factory, world, FakeProvider(), amount=100_000)
    account = f"/merchant-accounts/{world.merchant_public_id}"
    admin("POST", "/merchant-accounts", {"reference": uuid.uuid4().hex, "name": "Second"})
    assert len(admin("GET", "/merchant-accounts")) == 2
    policy = {
        "merchantAccountId": world.merchant_public_id,
        "timezone": "Asia/Kolkata",
        "cutoffHour": 17,
        "cutoffMinute": 0,
        "settlementDelayDays": 1,
        "weekendHandling": "SKIP",
    }
    admin("POST", "/settlement-policies", policy)
    assert admin("GET", "/settlement-policies")
    forecast = admin("POST", f"{account}/settlement-forecasts")
    assert admin("GET", f"/settlement-forecasts/{forecast['id']}")["id"] == forecast["id"]
    assert admin("POST", f"{account}/settlements", {})["settledAmount"] == 100_000
    assert admin("GET", f"{account}/balances")["payoutEligible"] == 100_000
    assert [item["type"] for item in admin("GET", f"{account}/balance-transactions")] == [
        "SETTLEMENT",
        "CAPTURE",
    ]
    beneficiary = admin(
        "POST",
        "/beneficiaries",
        {"reference": "b", "displayName": "B", "bankAccountReference": uuid.uuid4().hex},
    )
    assert admin("GET", "/beneficiaries")[0]["id"] == beneficiary["id"]
    payout = admin(
        "POST",
        "/payouts",
        {
            "merchantAccountId": world.merchant_public_id,
            "beneficiaryId": beneficiary["id"],
            "amount": 60_000,
            "currency": "INR",
        },
    )
    assert admin("GET", "/payouts")[0]["id"] == payout["id"]
    refused = admin.client.post(
        f"{admin.base}/payouts/{payout['id']}/attempts",
        json={},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert refused.json()["error"]["code"] == "PAYOUT_RETRY_NOT_ALLOWED"  # it has not failed
    assert admin("GET", "/analytics/portfolio")


def test_dispute_from_draft_to_submission_needs_a_second_person(
    factory: sessionmaker[Session], dispute: Dispute
) -> None:
    world, case = dispute.world, f"/disputes/{dispute.case_public_id}"
    with (
        admin_client(console_user(factory, world, role="OPERATIONS_ANALYST")) as maker_client,
        admin_client(console_user(factory, world, role="APPROVER")) as checker_client,
    ):
        maker, checker = Operator(maker_client, world), Operator(checker_client, world)
        admin_draft = maker("POST", f"{case}/agent-drafts")
        assert admin_draft
        draft = maker("GET", case)["drafts"][0]
        maker(
            "POST",
            f"{case}/drafts",
            {
                "classification": draft["classification"],
                "confidence": draft["confidence"],
                "missingEvidence": draft["missingEvidence"],
                "responseText": "Reviewed response",
                "citations": draft["selectedEvidence"],
            },
        )
        package = maker("POST", f"{case}/packages")
        assert maker("GET", case)["packages"][0]["makerIsCurrentUser"] is True
        seen = checker("GET", case)["packages"][0]
        assert seen["makerIsCurrentUser"] is False
        checker(
            "POST",
            f"/approval-requests/{seen['approvalRequestId']}/decisions",
            {"decision": "APPROVED", "note": None},
        )
        download = maker.client.get(f"{maker.base}/dispute-packages/{package['id']}/download")
        assert download.content.startswith(b"PK")
        assert maker("POST", f"/dispute-packages/{package['id']}/submit")["status"] == "SUCCEEDED"
        assert checker("GET", case)["status"] == "SUBMITTED"
        run_id = maker("GET", "/workflow-runs")[0]["id"]
        assert maker("GET", f"/workflow-runs/{run_id}")["id"] == run_id


def test_risk_review_escalation_is_dispositioned(admin: Operator) -> None:
    review = admin("POST", "/risk-reviews", {"siteRef": "PROHIBITED_CATEGORY"})
    path = f"/risk-reviews/{review['id']}"
    admin("POST", f"{path}/annotations", {"note": "Looked at it"})
    admin(
        "POST",
        f"{path}/escalation/disposition",
        {"disposition": "REJECT_ONBOARDING", "note": "Prohibited"},
    )
    stored = admin("GET", path)
    assert stored["escalation"]["disposition"] == "REJECT_ONBOARDING"
    assert stored["escalation"]["dispositionedBy"] == "ORGANISATION_ADMIN"
    [annotation] = stored["annotations"]
    assert (annotation["note"], annotation["author"]) == ("Looked at it", "ORGANISATION_ADMIN")
    assert _audited(admin, review["id"]) == [
        "RISK_ESCALATION_DISPOSITIONED",
        "RISK_REVIEW_ANNOTATED",
    ]


def test_tenancy_keys_and_connectors(
    factory: sessionmaker[Session], admin: Operator, world: World
) -> None:
    colleague = console_user(factory, world, role="VIEWER")
    admin("PUT", "/api/admin/v1/memberships", {"email": colleague, "role": "DEVELOPER"})
    assert len(admin("GET", "/api/admin/v1/memberships")) == 3
    issued = admin("POST", "/api-keys", {"name": "Key", "scopes": ["payments:read"]})
    key = f"/api-keys/{issued['id']}"
    rotated = admin("POST", f"{key}/rotate")
    admin("POST", f"{key}/versions/{rotated['version']}/activate")
    admin("PATCH", f"{key}/scopes", {"scopes": ["payments:read", "payments:write"]})
    admin("POST", f"{key}/revoke")
    connector = admin(
        "POST",
        "/connector-versions",
        {
            "reference": uuid.uuid4().hex,
            "kind": "PAYMENT",
            "baseUrl": "http://provider.test",
            "capabilities": ["payments.effects"],
            "timeoutMs": 1_000,
        },
    )
    assert connector["version"] == 1

    with factory() as session, session.begin():
        session.execute(
            update(User)
            .where(User.id == world.admin_principal.user_id)
            .values(platform_role="PLATFORM_ADMIN")
        )
        platform = session.get_one(User, world.admin_principal.user_id)
        platform.password_hash = session.get_one(User, _user_id(session, colleague)).password_hash
        email = platform.email_normalized
    with admin_client(email) as client:
        created = Operator(client, world)("POST", "/api/admin/v1/organisations", {"name": "New"})
    assert created["id"].startswith("org_")


def test_a_merchant_reads_refunds_and_an_administrator_looks_up(
    factory: sessionmaker[Session], admin: Operator, world: World
) -> None:
    merchant = {"Authorization": f"Bearer {world.api_key}", "Idempotency-Key": uuid.uuid4().hex}
    provider = FakeProvider()
    flow = paid_payment(factory, world, provider, amount=50_000)
    api = TestClient(admin.client.app)
    refund = api.post(
        f"/api/v1/payment_intents/{flow.payment_id}/refunds",
        headers=merchant,
        json={"amount": 20_000},
    )
    assert refund.status_code in {200, 202}, refund.text
    operation = api.get(
        f"/api/v1/operations/{flow.capture_operation_id}",
        headers={"Authorization": merchant["Authorization"]},
    )
    assert operation.status_code == 200, operation.text

    waiting = authorize(factory, world, create_payment(factory, world))
    refused = admin.client.post(f"/api/v1/operations/{waiting}/retry_lookup", json={})
    assert refused.json()["error"]["code"] in {"LOOKUP_NOT_AVAILABLE", "OPERATION_NOT_IN_REVIEW"}


def _user_id(session: Session, email: str) -> uuid.UUID:
    return session.query(User.id).filter(User.email_normalized == email).one()[0]
