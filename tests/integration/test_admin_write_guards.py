"""Who may use each route that changes something, and what every such request must carry.

The records named here do not exist, so a role that may use a route gets past the permission check
and is told that the record was not found. Only a refusal answers 403.
"""

import re
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from apps.api.main import create_app
from apps.api.routes.seller_reconciliation import PREVIEW_ROUTE
from tests.support.db import relaypay_factory, require_postgres
from tests.support.operator_http import admin_client, api_settings, console_user
from tests.support.world import World, build_world

pytestmark = pytest.mark.integration

ADMIN = {"ORGANISATION_ADMIN"}
ANALYST = ADMIN | {"OPERATIONS_ANALYST"}
APPROVER = ADMIN | {"APPROVER"}
EVERYONE = ANALYST | APPROVER | {"DEVELOPER", "VIEWER"}
PLATFORM: set[str] = set()  # a platform administrator, which no organisation role is

E = "/api/admin/v1/environments/{environment_id}"
NOW, LATER, NONE = "2026-12-25T00:00:00Z", "2026-12-26T00:00:00Z", "0" * 32


def _body(**fields: object) -> dict[str, Any]:
    return {"json": fields}


# Every session route that writes: who may use it, and the smallest request it accepts.
WRITES: dict[str, tuple[set[str], dict[str, Any]]] = {
    "PUT /api/admin/v1/memberships": (ADMIN, _body(email="nobody@example.test", role="VIEWER")),
    "POST /api/admin/v1/organisations": (PLATFORM, _body(name="O")),
    "POST /api/demo/scenarios": (ADMIN, _body(scenarioType="LOST_CAPTURE_RESPONSE")),
    "POST /api/v1/operations/{operation_id}/retry_lookup": (ANALYST, _body()),
    "POST /api/v1/webhook_deliveries/{delivery_id}/replay": (ADMIN, {}),
    f"POST {E}/api-keys": (ADMIN, _body(name="Key", scopes=["payments:read"])),
    f"POST {E}/api-keys/{{key_id}}/revoke": (ADMIN, {}),
    f"POST {E}/api-keys/{{key_id}}/rotate": (ADMIN, {}),
    f"PATCH {E}/api-keys/{{key_id}}/scopes": (ADMIN, _body(scopes=["payments:read"])),
    f"POST {E}/api-keys/{{key_id}}/versions/{{version}}/activate": (ADMIN, {}),
    f"POST {E}/approval-requests/{{request_id}}/decisions": (APPROVER, _body(decision="APPROVED")),
    f"POST {E}/beneficiaries": (
        ADMIN,
        _body(reference="b", displayName="B", bankAccountReference="SYNTH1"),
    ),
    f"POST {E}/connector-versions": (
        ADMIN,
        _body(
            reference="c",
            kind="BANK",
            baseUrl="http://localhost:8003",
            capabilities=["TRANSFERS"],
            timeoutMs=1000,
        ),
    ),
    f"POST {E}/connector-versions/{{version_id}}/activate": (ADMIN, {}),
    f"POST {E}/connector-versions/{{version_id}}/verify": (ADMIN, _body(kind="BANK")),
    f"POST {E}/contradictions/{{contradiction_id}}/resolve": (ANALYST, _body(note="n")),
    f"POST {E}/dispute-packages/{{package_id}}/submit": (ANALYST, {}),
    f"POST {E}/disputes": (
        ANALYST,
        _body(
            paymentIntentId=f"pay_{NONE}",
            networkDisputeId="d",
            reasonCode="FRAUD",
            amount=100,
            dueAt=LATER,
        ),
    ),
    f"POST {E}/disputes/{{case_id}}/agent-drafts": (ANALYST, {}),
    f"POST {E}/disputes/{{case_id}}/drafts": (
        ANALYST,
        _body(
            classification="GOODS_NOT_RECEIVED",
            confidence="LOW",
            citations=[
                {
                    "recordType": "CAPTURE",
                    "recordId": "cap_x",
                    "fieldPaths": ["amount"],
                    "snapshotSha256": "0" * 64,
                }
            ],
            missingEvidence=[],
            responseText="A response of enough length to be a response.",
        ),
    ),
    f"POST {E}/disputes/{{case_id}}/packages": (ANALYST, {}),
    f"POST {E}/merchant-accounts": (ADMIN, _body(reference="m", name="M")),
    f"POST {E}/merchant-accounts/{{account_id}}/settlement-forecasts": (ANALYST, {}),
    f"POST {E}/merchant-accounts/{{merchant_account_id}}/fee-schedules": (
        ADMIN,
        _body(mdrBps=100),
    ),
    f"POST {E}/merchant-accounts/{{merchant_account_id}}/settlements": (ADMIN, _body()),
    f"POST {E}/payouts": (
        ADMIN,
        _body(merchantAccountId="mac_x", beneficiaryId="ben_x", amount=100, currency="INR"),
    ),
    f"POST {E}/payouts/{{payout_id}}/attempts": (ADMIN, _body()),
    f"POST {E}/reconciliation-mismatches/{{mismatch_id}}/acknowledge": (ANALYST, _body(note="n")),
    f"POST {E}/reconciliation-mismatches/{{mismatch_id}}/evidence-versions": (ANALYST, {}),
    f"POST {E}/reconciliation-mismatches/{{mismatch_id}}/resolve": (ANALYST, _body(note="n")),
    f"POST {E}/reconciliation-runs/{{run_id}}/retry": (ANALYST, {}),
    f"POST {E}/recovery-actions/{{action_id}}/execute": (ANALYST, {}),
    f"POST {E}/recovery-cases/{{case_id}}/opt-outs": (ANALYST, _body(sourceEventId=f"bev_{NONE}")),
    f"POST {E}/risk-reviews": (ANALYST, _body(siteRef="COMPLETE_CLEAN")),
    f"POST {E}/risk-reviews/{{review_id}}/annotations": (ANALYST, _body(note="n")),
    f"POST {E}/risk-reviews/{{review_id}}/escalation/disposition": (
        APPROVER,
        _body(disposition="CLOSE_NO_ACTION", note="n"),
    ),
    f"POST {E}/settlement-policies": (
        ANALYST,
        _body(
            merchantAccountId="mac_x",
            timezone="Asia/Kolkata",
            cutoffHour=9,
            cutoffMinute=0,
            settlementDelayDays=1,
            weekendHandling="SKIP",
        ),
    ),
    f"POST {E}/settlement-questions": (EVERYONE, _body(question="Which payments are unsettled?")),
    f"POST {E}/statement-imports": (
        ADMIN,
        {
            "data": {
                "provider": "PAYMENT_PROVIDER",
                "sourceReference": "s",
                "sourceFormat": "JSON",
                "periodStart": NOW,
                "periodEnd": LATER,
            },
            "files": {"statement": ("s.json", b"{}", "application/json")},
        },
    ),
    f"POST {E}/statement-imports/stream": (
        ADMIN,
        {
            "params": {"sourceReference": "s", "periodStart": NOW, "periodEnd": LATER},
            "content": b"x",
        },
    ),
    f"POST {E}/subscription-invoices/{{invoice_id}}/failures": (
        ANALYST,
        _body(
            subscriptionId=f"sub_{NONE}",
            providerAttemptId="a",
            providerCode="INSUFFICIENT_FUNDS",
            outcome="VERIFIED_FAILED",
            evidence={},
        ),
    ),
    f"POST {E}/subscriptions": (
        ANALYST,
        _body(
            customerId=f"cus_{NONE}",
            externalId="s",
            planReference="p",
            amount=100,
            consent={"channels": ["EMAIL"], "displayName": "D"},
        ),
    ),
    f"POST {E}/subscriptions/{{subscription_id}}/invoices": (
        ANALYST,
        _body(externalId="i", dueAt=NOW),
    ),
}
# These change nothing that a role should decide about, but still need the token.
TOKEN_ONLY = {"POST /api/session/logout", f"POST /api{PREVIEW_ROUTE}"}
# Signing in creates the token; the rest of the API is used with API keys or signatures.
NOT_A_SESSION = re.compile(
    r"POST /api/(session/login|v1/customers|v1/payment_intents|v2/payment_intents|inbound)"
)


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("admin-write-guards") as session_factory:
        yield session_factory


@pytest.fixture
def world(factory: sessionmaker[Session]) -> World:
    return build_world(factory, label="write-guards")


def _send(client: TestClient, world: World, route: str, request: dict[str, Any]) -> Any:
    method, path = route.split(" ")
    path = path.replace("{environment_id}", world.environment_public_id)
    path = path.replace("{version}", "1")
    path = re.sub(r"\{\w+\}", f"none_{NONE}", path)
    return client.request(method, path, headers={"Idempotency-Key": uuid.uuid4().hex}, **request)


def test_the_list_above_names_every_write_route() -> None:
    documented = {
        f"{method.upper()} {path}"
        for path, operations in create_app(api_settings()).openapi()["paths"].items()
        for method in operations
        if method != "get"
    }
    ours = {route for route in documented if not NOT_A_SESSION.match(route)}
    assert ours == (set(WRITES) | TOKEN_ONLY) - {f"POST /api{PREVIEW_ROUTE}"}


def test_no_write_is_accepted_without_the_csrf_token(
    factory: sessionmaker[Session], world: World
) -> None:
    requests: dict[str, dict[str, Any]] = {route: request for route, (_, request) in WRITES.items()}
    requests |= {route: {} for route in TOKEN_ONLY}
    with admin_client(console_user(factory, world, role="ORGANISATION_ADMIN")) as client:
        del client.headers["X-CSRF-Token"]
        for route, request in requests.items():
            refused = _send(client, world, route, request)
            assert refused.status_code == 403, f"{route}: {refused.text}"
            assert refused.json()["error"]["code"] == "CSRF_INVALID", route


@pytest.mark.parametrize("role", sorted(EVERYONE))
def test_each_role_may_write_only_what_is_its_own(
    factory: sessionmaker[Session], world: World, role: str
) -> None:
    # The demo scenario calls the provider simulator, which must not be one that is running here.
    nowhere = {"PROVIDER_BASE_URL": "http://127.0.0.1:9"}
    with admin_client(console_user(factory, world, role=role), **nowhere) as client:
        answers = {
            route: _send(client, world, route, request) for route, (_, request) in WRITES.items()
        }
    # Such a request was refused for its form, before anyone looked at the role.
    assert [route for route, answer in answers.items() if "VALIDATION_ERROR" in answer.text] == []
    allowed = {route for route, answer in answers.items() if answer.status_code != 403}
    assert allowed == {route for route, (roles, _) in WRITES.items() if role in roles}
