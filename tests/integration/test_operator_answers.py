"""What an operator can find out from the API, and that it names people, payments and amounts."""

import io
import json
import uuid
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from relaypay.disputes.network import DeterministicDisputeNetwork
from relaypay.event_delivery.crypto import encrypt_webhook_secret
from relaypay.event_delivery.delivery import DeliveryResponse, claim_delivery, deliver_claim
<<<<<<< dd48899c68cc8ac550f628961c59f53bfa5c8a51
from relaypay.event_delivery.models import WebhookEndpoint, WebhookEndpointVersion
||||||| 10b63f1
from relaypay.event_delivery.materializer import materialize_deliveries
from relaypay.event_delivery.models import WebhookEndpoint, WebhookEndpointVersion
=======
from relaypay.event_delivery.materializer import materialize_deliveries
from relaypay.event_delivery.models import (
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEndpointVersion,
)
>>>>>>> origin/perf/n1-list-indexes
from relaypay.identity.models import Environment
from relaypay.identity.service import append_system_audit
from relaypay.ids import new_public_id
from relaypay.operations.service import resolve_contradiction
from relaypay.payments.models import PaymentIntent
from relaypay.provider_operations.models import ProviderAttempt, ProviderOperation
from relaypay.provider_operations.service_types import ProviderObservation
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider, Outcome
from tests.support.operator_http import admin_client, console_user
from tests.support.overlap import overlapping
from tests.support.world import (
    World,
    authorize,
    build_world,
    capture,
    create_payment,
    dispatch,
    fund_available,
    make_beneficiary,
    paid_payment,
    recover,
    refund,
    request_payout,
    void,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("operator-answers") as session_factory:
        yield session_factory


@pytest.fixture
def world(factory: sessionmaker[Session]) -> World:
    return build_world(factory, label="answers")


@pytest.fixture
def analyst(factory: sessionmaker[Session], world: World) -> Iterator[TestClient]:
    with admin_client(console_user(factory, world, role="OPERATIONS_ANALYST")) as client:
        yield client


def _base(world: World) -> str:
    return f"/api/admin/v1/environments/{world.environment_public_id}"


def _list(client: TestClient, world: World, resource: str, **query: str) -> list[dict[str, Any]]:
    answer = client.get(f"{_base(world)}/operations/{resource}", params=query)
    assert answer.status_code == 200, answer.text
    return answer.json()["data"]  # type: ignore[no-any-return]


def _reference(factory: sessionmaker[Session], payment: str) -> str:
    with factory() as session, session.begin():
        return session.scalars(
            select(PaymentIntent.merchant_reference).where(PaymentIntent.public_id == payment)
        ).one()


def test_the_payment_list_shows_what_was_captured_and_what_is_unknown(
    factory: sessionmaker[Session], world: World, analyst: TestClient
) -> None:
    provider = FakeProvider()
    part = create_payment(factory, world, amount=100_000)
    authorize(factory, world, part, provider)
    dispatch(factory, world, capture(factory, world, part, amount=60_000), provider)
    unknown = create_payment(factory, world, amount=54_321)
    authorize(factory, world, unknown, provider)
    lost = FakeProvider(default=Outcome.LOSE_RESPONSE)
    dispatch(factory, world, capture(factory, world, unknown), lost)

    rows = {row["id"]: row for row in _list(analyst, world, "payments")}
    assert (rows[part]["amount"], rows[part]["capturedAmount"]) == (100_000, 60_000)
    assert rows[part]["unverified"] is None
    # The customer may have been charged, which "authorised" alone would hide.
    assert (rows[unknown]["status"], rows[unknown]["unverified"]) == ("authorised", "CAPTURE")
    assert rows[unknown]["capturedAmount"] is None


def test_a_payment_is_found_by_the_reference_the_merchant_knows(
    factory: sessionmaker[Session], world: World, analyst: TestClient
) -> None:
    wanted, _ = create_payment(factory, world), create_payment(factory, world)
    reference = _reference(factory, wanted)
    found = _list(analyst, world, "payments", merchantReference=reference)
    assert [row["id"] for row in found] == [wanted]


def test_every_record_of_a_payment_leads_to_it(
    factory: sessionmaker[Session], world: World, analyst: TestClient
) -> None:
    provider = FakeProvider()
    refunded = paid_payment(factory, world, provider).payment_id
    refund(factory, world, refunded, 40_000, provider)
    released = create_payment(factory, world)
    authorize(factory, world, released, provider)
    void(factory, world, released, provider)

    prefixes = set()
    for payment in (refunded, released):
        evidence = analyst.get(f"/api/v1/payment_intents/{payment}/evidence").json()
        for part in ("resources", "providerOperations", "events"):
            for item in evidence[part]:
                answer = analyst.get(f"{_base(world)}/records/{item['id']}")
                assert answer.json() == {"id": item["id"], "paymentIntentId": payment}
                prefixes.add(item["id"].partition("_")[0])
    assert prefixes == {"op", "auth", "cap", "vod", "ref", "evt"}
    unknown = analyst.get(f"{_base(world)}/records/ref_{'0' * 32}")
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, "RESOURCE_NOT_FOUND")


@pytest.mark.parametrize(
    ("resource", "query"),
    [("journals", {"merchantReference": "order-1"}), ("payments", {"merchantRef": "order-1"})],
)
def test_a_filter_that_would_be_ignored_is_refused(
    world: World, analyst: TestClient, resource: str, query: dict[str, str]
) -> None:
    refused = analyst.get(f"{_base(world)}/operations/{resource}", params=query)
    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "VALIDATION_ERROR")
    [problem] = refused.json()["error"]["details"]["errors"]
    assert problem["loc"] == ["query", *query]


def test_a_journal_names_the_payment_or_payout_that_it_books(
    factory: sessionmaker[Session], world: World, analyst: TestClient
) -> None:
    provider = FakeProvider()
    paid = paid_payment(factory, world, provider, amount=50_000)
    dispatch(factory, world, refund(factory, world, paid.payment_id, 20_000), provider)
    reference = _reference(factory, paid.payment_id)

    journals = _list(analyst, world, "journals")
    assert [
        (row["journalType"], row["amount"], row["paymentIntentId"], row["merchantReference"])
        for row in journals
    ] == [
        ("REFUND", 20_000, paid.payment_id, reference),
        ("CAPTURE", 50_000, paid.payment_id, reference),
    ]
    detail = analyst.get(f"{_base(world)}/journals/{journals[0]['id']}").json()
    assert (detail["paymentIntentId"], detail["payoutId"]) == (paid.payment_id, None)


def test_the_audit_log_says_who_did_it(
    factory: sessionmaker[Session], world: World, analyst: TestClient
) -> None:
    fund_available(factory, world, FakeProvider(), 100_000)
    request_payout(factory, world, make_beneficiary(factory, world), 10_000)
    people = {
        row["action"]: (row["actorType"], row["actorName"], row["scope"])
        for row in _list(analyst, world, "audit-logs")
    }
    assert people["PAYOUT_CREATED"] == ("USER", "answers admin", "ENVIRONMENT")
    assert people["SESSION_LOGIN"] == ("USER", "OPERATIONS_ANALYST", "ORGANISATION")


class _Unavailable:
    def send(self, **_: object) -> DeliveryResponse:
        return DeliveryResponse(404)  # refused for good


def test_a_dead_letter_names_its_payment_event_and_cause_and_shows_its_replay(
    factory: sessionmaker[Session], world: World, analyst: TestClient
) -> None:
    scope = {"organisation_id": world.organisation_id, "environment_id": world.environment_id}
    with factory() as session, session.begin():
        endpoint = WebhookEndpoint(
            public_id=new_public_id("wh"), name="Bundled receiver", status="ACTIVE", **scope
        )
        session.add(endpoint)
        session.flush()
        session.add(
            WebhookEndpointVersion(
                public_id=new_public_id("whv"),
                webhook_endpoint_id=endpoint.id,
                version=1,
                url="http://receiver:8002/webhooks/relaypay",
                encrypted_secret=encrypt_webhook_secret("webhook-secret", "encryption-key"),
                subscribed_event_types=["payment.authorized.v1"],
                active_from=datetime.now(UTC),
                **scope,
            )
        )
    payment = create_payment(factory, world)
    authorize(factory, world, payment, FakeProvider())
    claim = claim_delivery(factory, organisation_id=world.organisation_id)
    assert claim is not None
    deliver_claim(factory, claim, encryption_key="encryption-key", transport=_Unavailable())

    [letter] = _list(analyst, world, "dead-letters")
    assert (letter["eventType"], letter["paymentIntentId"]) == ("payment.authorized.v1", payment)
    assert letter["lastErrorCode"] == "HTTP_404"
    assert letter["replayStatus"] is None
    found = analyst.get(f"{_base(world)}/records/{letter['id']}")
    assert found.json() == {"id": letter["id"], "paymentIntentId": payment}

    with admin_client(console_user(factory, world, role="ORGANISATION_ADMIN")) as admin:
        replay = admin.post(f"/api/v1/webhook_deliveries/{letter['id']}/replay")
    assert replay.status_code == 202, replay.text
    assert _list(analyst, world, "dead-letters")[0]["replayStatus"] == "PENDING"


def test_a_person_records_what_was_done_about_a_contradicted_result(
    factory: sessionmaker[Session], world: World, analyst: TestClient
) -> None:
    with factory() as session, session.begin():
        append_system_audit(
            session,
            organisation_id=world.organisation_id,
            environment_id=world.environment_id,
            action="INVOICE_PAID_TWICE",
            target_type="SUBSCRIPTION_INVOICE",
            target_id="inv_x",
            details={"amount": 12_500},
        )
    [entry] = _list(analyst, world, "contradictions", status="OPEN")
    resolve = f"{_base(world)}/contradictions/{entry['id']}/resolve"

    assert analyst.post(resolve, json={"note": "  Refunded at the provider "}).status_code == 204

    assert _list(analyst, world, "contradictions", status="OPEN") == []
    [resolved] = _list(analyst, world, "contradictions", status="RESOLVED")
    assert (resolved["id"], resolved["details"]) == (entry["id"], {"amount": 12_500})
    assert (resolved["resolutionNote"], resolved["resolvedBy"]) == (
        "Refunded at the provider",
        "OPERATIONS_ANALYST",
    )
    again = analyst.post(resolve, json={"note": "Again"})
    assert again.json()["error"]["code"] == "CONTRADICTION_ALREADY_RESOLVED"
    other = f"{_base(world)}/contradictions/aud_{'0' * 32}/resolve"
    assert analyst.post(other, json={"note": "Nothing"}).status_code == 404


@pytest.mark.parametrize("outsider", ["another organisation", "another environment"])
def test_what_belongs_to_another_place_is_not_found(
    factory: sessionmaker[Session], world: World, analyst: TestClient, outsider: str
) -> None:
    payment = paid_payment(factory, world, FakeProvider())
    with factory() as session, session.begin():
        append_system_audit(
            session,
            organisation_id=world.organisation_id,
            environment_id=world.environment_id,
            action="INVOICE_PAID_TWICE",
            target_type="SUBSCRIPTION_INVOICE",
            target_id="inv_x",
            details={},
        )
        elsewhere = session.scalars(
            select(Environment.public_id).where(
                Environment.organisation_id == world.organisation_id,
                Environment.environment_type == "LIVE_LIKE",
            )
        ).one()
    [entry] = _list(analyst, world, "contradictions")
    member = world
    if outsider == "another organisation":
        member = build_world(factory, label="outsider")
        elsewhere = member.environment_public_id

    base = f"/api/admin/v1/environments/{elsewhere}"
    with admin_client(console_user(factory, member, role="OPERATIONS_ANALYST")) as person:
        answers = [
            person.get(f"{base}/records/{payment.capture_operation_id}"),
            person.post(f"{base}/contradictions/{entry['id']}/resolve", json={"note": "Not mine"}),
            person.post(f"{base}/disputes", json=_dispute(payment.payment_id)),
        ]

    assert [answer.json()["error"]["code"] for answer in answers] == ["RESOURCE_NOT_FOUND"] * 3
    assert _list(analyst, world, "contradictions", status="OPEN") == [entry]


def test_two_people_cannot_both_resolve_one_contradicted_result(
    factory: sessionmaker[Session], world: World, analyst: TestClient
) -> None:
    with factory() as session, session.begin():
        append_system_audit(
            session,
            organisation_id=world.organisation_id,
            environment_id=world.environment_id,
            action="INVOICE_PAID_TWICE",
            target_type="SUBSCRIPTION_INVOICE",
            target_id="inv_x",
            details={},
        )
    [entry] = _list(analyst, world, "contradictions", status="OPEN")

    def first(session: Session) -> None:
        resolve_contradiction(
            session,
            principal=world.admin_principal,
            environment_public_id=world.environment_public_id,
            contradiction_id=entry["id"],
            note="Refunded at the provider",
        )

    resolve = f"{_base(world)}/contradictions/{entry['id']}/resolve"
    second = overlapping(
        factory, "relaypay-api", first, lambda: analyst.post(resolve, json={"note": "Nothing done"})
    )

    assert second.json()["error"]["code"] == "CONTRADICTION_ALREADY_RESOLVED"
    [resolved] = _list(analyst, world, "contradictions", status="RESOLVED")
    assert resolved["resolutionNote"] == "Refunded at the provider"


# ----- disputes ------------------------------------------------------------------------------


def _dispute(payment: str, **changes: object) -> dict[str, object]:
    return {
        "paymentIntentId": payment,
        "networkDisputeId": f"network-{uuid.uuid4().hex}",
        "reasonCode": "PRODUCT_NOT_RECEIVED",
        "amount": 40_000,
        "dueAt": (datetime.now(UTC) + timedelta(days=7)).isoformat(),
        "evidence": {"deliveryStatus": "DELIVERED", "deliveryProof": "pod-778"},
        **changes,
    }


def _frozen_answer(maker: TestClient, base: str, payment: str) -> tuple[str, dict[str, str]]:
    """Record a dispute and freeze the agent's draft. Returns the case's path and its package."""
    opened = maker.post(f"{base}/disputes", json=_dispute(payment)).json()
    case = f"{base}/disputes/{opened['id']}"
    assert maker.post(f"{case}/agent-drafts").status_code == 201
    return case, maker.post(f"{case}/packages").json()


def _decide(checker: TestClient, base: str, package: dict[str, str], decision: str) -> None:
    decided = checker.post(
        f"{base}/approval-requests/{package['approvalRequestId']}/decisions",
        json={"decision": decision, "note": "Read and compared"},
    )
    assert decided.status_code == 201, decided.text


def test_a_dispute_goes_from_the_network_s_claim_to_an_answer_with_the_signed_evidence(
    factory: sessionmaker[Session],
    world: World,
    analyst: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "apps.api.main.HTTPDisputeNetwork", lambda _url: DeterministicDisputeNetwork()
    )
    paid = paid_payment(factory, world, FakeProvider(), amount=50_000)
    claim = _dispute(paid.payment_id)
    base = _base(world)
    with (
        admin_client(console_user(factory, world, role="OPERATIONS_ANALYST")) as maker,
        admin_client(console_user(factory, world, role="APPROVER")) as checker,
    ):
        recorded = maker.post(f"{base}/disputes", json=claim)
        assert recorded.status_code == 201, recorded.text
        case = f"{base}/disputes/{recorded.json()['id']}"
        repeated = maker.post(f"{base}/disputes", json=claim)
        assert (repeated.status_code, repeated.json()) == (200, recorded.json())
        later = (datetime.now(UTC) + timedelta(days=9)).isoformat()
        for change in (
            {"amount": 1},
            {"dueAt": later},
            {"evidence": {"deliveryStatus": "DELIVERED"}},
        ):
            changed = maker.post(f"{base}/disputes", json={**claim, **change})
            assert changed.json()["error"]["code"] == "DISPUTE_REFERENCE_REUSED"

        assert maker.post(f"{case}/agent-drafts").status_code == 201
        package = maker.post(f"{case}/packages").json()
        assert maker.post(f"{case}/packages").json()["id"] == package["id"]  # the same bytes
        with zipfile.ZipFile(
            io.BytesIO(checker.get(f"{base}/dispute-packages/{package['id']}/download").content)
        ) as archive:
            reply = archive.read("response.html").decode()
            evidence = json.loads(archive.read("payment-evidence.json"))
        approved = checker.post(
            f"{base}/approval-requests/{package['approvalRequestId']}/decisions",
            json={"decision": "APPROVED", "note": "Proof of delivery checked"},
        )
        assert approved.status_code == 201, approved.text
        assert maker.post(f"{base}/dispute-packages/{package['id']}/submit").status_code == 202
        view = checker.get(case).json()
        newest = maker.get(f"{base}/workflow-runs").json()[0]["id"]
        run = maker.get(f"{base}/workflow-runs/{newest}").json()

    # The run shows the package's manifest and an approval of exactly the bytes that were sent.
    assert [item["type"] for item in run["artifacts"]] == ["DISPUTE_PACKAGE_MANIFEST"]
    assert run["approvals"] == [
        {
            "id": package["approvalRequestId"],
            "artifactSha256": package["sha256"],
            "status": "APPROVED",
        }
    ]
    with factory() as session, session.begin():
        signed = session.scalars(
            select(ProviderAttempt.response_sha256).where(
                ProviderAttempt.organisation_id == world.organisation_id
            )
        ).all()
    for fact in (paid.payment_id, "₹400.00", "₹500.00", "delivery proof", "pod-778"):
        assert fact in reply
    assert [item["kind"] for item in evidence["operations"]] == ["AUTHORIZE", "CAPTURE"]
    assert {item["signedAnswerSha256"] for item in evidence["operations"]} == {
        digest.hex() for digest in signed if digest is not None
    }
    assert view["payment"]["id"] == paid.payment_id
    [draft] = view["drafts"]
    [citation] = draft["selectedEvidence"]
    assert citation["fieldPaths"] == ["paymentId", "deliveryStatus", "deliveryProof"]
    assert draft["missingEvidence"] == []
    [sent] = view["packages"]
    assert sent["draftId"] == view["drafts"][0]["id"]
    assert (sent["preparedBy"], sent["decision"]["by"]) == ("OPERATIONS_ANALYST", "APPROVER")
    assert sent["decision"]["note"] == "Proof of delivery checked"
    assert (sent["submission"]["status"], view["status"]) == ("SUCCEEDED", "SUBMITTED")
    steps = [row for row in _list(analyst, world, "audit-logs") if "DISPUTE" in row["action"]]
    assert [(row["action"], row["actorName"]) for row in reversed(steps)] == [
        ("DISPUTE_RECORDED", "OPERATIONS_ANALYST"),
        ("DISPUTE_DRAFT_CREATED", "OPERATIONS_ANALYST"),
        ("DISPUTE_PACKAGE_FROZEN", "OPERATIONS_ANALYST"),
        ("DISPUTE_PACKAGE_APPROVED", "APPROVER"),
        ("DISPUTE_PACKAGE_SUBMITTED", "OPERATIONS_ANALYST"),
    ]


def test_a_refund_while_the_answer_waits_does_not_let_two_answers_out(
    factory: sessionmaker[Session], world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A package holds the payment's evidence, so after a refund the same draft makes a new one."""
    monkeypatch.setattr(
        "apps.api.main.HTTPDisputeNetwork", lambda _url: DeterministicDisputeNetwork()
    )
    provider, base = FakeProvider(), _base(world)
    paid = paid_payment(factory, world, provider, amount=50_000)
    with (
        admin_client(console_user(factory, world, role="OPERATIONS_ANALYST")) as maker,
        admin_client(console_user(factory, world, role="APPROVER")) as checker,
    ):
        case, first = _frozen_answer(maker, base, paid.payment_id)
        _decide(checker, base, first, "APPROVED")
        refund(factory, world, paid.payment_id, 20_000, provider)
        second = maker.post(f"{case}/packages").json()

        withdrawn = maker.post(f"{base}/dispute-packages/{first['id']}/submit")
        assert withdrawn.json()["error"]["code"] == "PACKAGE_NOT_APPROVED"
        _decide(checker, base, second, "APPROVED")
        assert maker.post(f"{base}/dispute-packages/{second['id']}/submit").status_code == 202
        view = maker.get(case).json()

    assert second["id"] != first["id"]
    assert [(item["version"], item["status"]) for item in view["packages"]] == [
        (2, "SUBMITTED"),
        (1, "INVALIDATED"),
    ]


def test_of_two_answers_approved_before_the_upgrade_only_one_goes_out(
    factory: sessionmaker[Session], world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "apps.api.main.HTTPDisputeNetwork", lambda _url: DeterministicDisputeNetwork()
    )
    provider, base = FakeProvider(), _base(world)
    paid = paid_payment(factory, world, provider, amount=50_000)
    with (
        admin_client(console_user(factory, world, role="OPERATIONS_ANALYST")) as maker,
        admin_client(console_user(factory, world, role="APPROVER")) as checker,
    ):
        case, first = _frozen_answer(maker, base, paid.payment_id)
        _decide(checker, base, first, "APPROVED")
        refund(factory, world, paid.payment_id, 20_000, provider)
        with monkeypatch.context() as v2_0_0:  # it kept the earlier package approved
            v2_0_0.setattr("relaypay.disputes.service._withdraw_package", lambda *_: None)
            second = maker.post(f"{case}/packages").json()
        _decide(checker, base, second, "APPROVED")

        assert maker.post(f"{base}/dispute-packages/{first['id']}/submit").status_code == 202
        refused = maker.post(f"{base}/dispute-packages/{second['id']}/submit")

    assert refused.json()["error"]["code"] == "DISPUTE_ALREADY_SUBMITTED"


def test_a_dispute_reopened_before_the_upgrade_keeps_its_one_answer(
    factory: sessionmaker[Session], world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """v2.0.0 let anybody draft again after the answer, and set the case back to DRAFTED."""
    monkeypatch.setattr(
        "apps.api.main.HTTPDisputeNetwork", lambda _url: DeterministicDisputeNetwork()
    )
    base = _base(world)
    paid = paid_payment(factory, world, FakeProvider(), amount=50_000)
    with (
        admin_client(console_user(factory, world, role="OPERATIONS_ANALYST")) as maker,
        admin_client(console_user(factory, world, role="APPROVER")) as checker,
    ):
        case, answered = _frozen_answer(maker, base, paid.payment_id)
        _decide(checker, base, answered, "APPROVED")
        assert maker.post(f"{base}/dispute-packages/{answered['id']}/submit").status_code == 202
        draft = maker.get(case).json()["drafts"][0]
        other = {
            "classification": draft["classification"],
            "confidence": draft["confidence"],
            "missingEvidence": draft["missingEvidence"],
            "responseText": "Another answer",
            "citations": draft["selectedEvidence"],
        }
        with monkeypatch.context() as v2_0_0:
            v2_0_0.setattr("relaypay.disputes.service._require_unanswered_case", lambda *_: None)
            assert maker.post(f"{case}/drafts", json=other).status_code == 201
            second = maker.post(f"{case}/packages").json()

        decide = f"{base}/approval-requests/{second['approvalRequestId']}/decisions"
        refused = [
            maker.post(f"{case}/drafts", json=other),
            maker.post(f"{case}/packages"),
            checker.post(decide, json={"decision": "APPROVED", "note": "Read"}),
            checker.post(decide, json={"decision": "REJECTED", "note": "Read"}),
        ]
        with monkeypatch.context() as v2_0_0:
            v2_0_0.setattr("relaypay.disputes.service._require_unanswered_case", lambda *_: None)
            _decide(checker, base, second, "APPROVED")
        refused.append(maker.post(f"{base}/dispute-packages/{second['id']}/submit"))

    assert {answer.json()["error"]["code"] for answer in refused} == {"DISPUTE_ALREADY_SUBMITTED"}


def test_a_rejected_answer_goes_back_to_whoever_drafts(
    factory: sessionmaker[Session], world: World, analyst: TestClient
) -> None:
    paid, base = paid_payment(factory, world, FakeProvider()), _base(world)
    _, package = _frozen_answer(analyst, base, paid.payment_id)
    with admin_client(console_user(factory, world, role="APPROVER")) as checker:
        [waiting] = checker.get(f"{base}/disputes").json()
        _decide(checker, base, package, "REJECTED")
        [returned] = checker.get(f"{base}/disputes").json()
    assert (waiting["status"], returned["status"]) == ("WAITING_FOR_APPROVAL", "DRAFTED")


def test_the_package_quotes_the_answer_that_finished_the_charge(
    factory: sessionmaker[Session], world: World, analyst: TestClient
) -> None:
    """The poller can ask while the charge is in flight, so the last answer may be "not found"."""

    class AskedMeanwhile(FakeProvider):
        def mutate(self, request_bytes: bytes) -> ProviderObservation:
            with factory() as session, session.begin():
                sent = session.scalars(
                    select(ProviderOperation.public_id).where(
                        ProviderOperation.stable_provider_key
                        == json.loads(request_bytes)["stableKey"]
                    )
                ).one()
            recover(factory, world, sent, self)
            return super().mutate(request_bytes)

    provider = AskedMeanwhile()
    payment = create_payment(factory, world, amount=50_000)
    authorize(factory, world, payment, provider)
    charge = capture(factory, world, payment, provider)
    base = _base(world)
    _, package = _frozen_answer(analyst, base, payment)
    content = analyst.get(f"{base}/dispute-packages/{package['id']}/download").content
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        operations = json.loads(archive.read("payment-evidence.json"))["operations"]

    with factory() as session, session.begin():
        answers = {
            attempt.attempt_kind: attempt.response_sha256
            for attempt in session.scalars(
                select(ProviderAttempt)
                .join(
                    ProviderOperation, ProviderOperation.id == ProviderAttempt.provider_operation_id
                )
                .where(ProviderOperation.public_id == charge)
            )
        }
    [quoted] = [item["signedAnswerSha256"] for item in operations if item["id"] == charge]
    assert answers["LOOKUP"] is not None and answers["MUTATION"] is not None
    assert quoted == answers["MUTATION"].hex()


@pytest.mark.parametrize(
    ("changes", "status", "code"),
    [
        ({"amount": 50_001}, 422, "DISPUTE_AMOUNT_EXCEEDS_CAPTURED"),
        ({"evidence": {"refundStatus": "NONE"}}, 422, "DISPUTE_EVIDENCE_NOT_ASKED"),
        ({"evidence": {"deliveryProof": "asha@example.test"}}, 422, "EVENT_CONTAINS_PII"),
        ({"paymentIntentId": f"pay_{'0' * 32}"}, 404, "RESOURCE_NOT_FOUND"),
    ],
)
def test_a_dispute_that_cannot_be_right_is_refused(
    factory: sessionmaker[Session],
    world: World,
    analyst: TestClient,
    changes: dict[str, object],
    status: int,
    code: str,
) -> None:
    paid = paid_payment(factory, world, FakeProvider(), amount=50_000)
    refused = analyst.post(f"{_base(world)}/disputes", json=_dispute(paid.payment_id, **changes))
    assert (refused.status_code, refused.json()["error"]["code"]) == (status, code), refused.text
    assert analyst.get(f"{_base(world)}/disputes").json() == []


def test_deliveries_made_at_the_same_moment_are_listed_once_with_their_newest_replay(
    factory: sessionmaker[Session], world: World, analyst: TestClient
) -> None:
    scope = {"organisation_id": world.organisation_id, "environment_id": world.environment_id}
    with factory() as session, session.begin():
        endpoint = WebhookEndpoint(
            public_id=new_public_id("wh"), name="Receiver", status="ACTIVE", **scope
        )
        session.add(endpoint)
        session.flush()
        session.add(
            WebhookEndpointVersion(
                public_id=new_public_id("whv"),
                webhook_endpoint_id=endpoint.id,
                version=1,
                url="http://receiver:8002/webhooks/relaypay",
                encrypted_secret=encrypt_webhook_secret("webhook-secret", "encryption-key"),
                subscribed_event_types=["payment.authorized.v1"],
                active_from=datetime.now(UTC),
                **scope,
            )
        )
    for _ in range(5):
        authorize(factory, world, create_payment(factory, world), FakeProvider())
    materialize_deliveries(factory, organisation_id=world.organisation_id)
    now = datetime.now(UTC)
    with factory() as session, session.begin():
        originals = session.scalars(
            select(WebhookDelivery)
            .where(WebhookDelivery.organisation_id == world.organisation_id)
            .order_by(WebhookDelivery.id.desc())
        ).all()
        for original in originals:
            original.created_at = now - timedelta(hours=1)
            original.status, original.dead_lettered_at = "DEAD_LETTER", now
        replayed = originals[2]
        expected = [item.public_id for item in originals]
        for minutes, status in ((30, "DEAD_LETTER"), (10, "PENDING")):
            replay = WebhookDelivery(
                public_id=new_public_id("del"),
                event_recipient_id=replayed.event_recipient_id,
                replay_of_delivery_id=replayed.id,
                status=status,
                next_attempt_at=now,
                dead_lettered_at=now if status == "DEAD_LETTER" else None,
                created_at=now - timedelta(minutes=minutes),
                **scope,
            )
            session.add(replay)
            expected.insert(0, replay.public_id)

    listed: list[dict[str, Any]] = []
    after: dict[str, str] = {}
    while True:
        page = analyst.get(
            f"{_base(world)}/operations/outbound-webhooks", params={"limit": 2, **after}
        ).json()
        listed += page["data"]
        if page["nextCursor"] is None:
            break
        after = {"after": page["nextCursor"]}
    assert [item["id"] for item in listed] == expected
    assert {item["id"]: item["replayStatus"] for item in listed if item["replayStatus"]} == {
        replayed.public_id: "PENDING"
    }
