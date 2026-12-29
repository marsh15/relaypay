"""Dispute drafting, packaging, approval and submission when requests repeat or overlap."""

import hashlib
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

import pytest
from relaypay import send_window
from relaypay.agent_runtime.models import ApprovalRequest, WorkflowDefinition, WorkflowRun
from relaypay.agent_runtime.workflows import decide_approval
from relaypay.analytics.service import (
    Ratio,
    analyst_interventions,
    dispute_completion,
    evidence_precision,
    handling_time,
)
from relaypay.disputes.evidence import draft_from_allowlisted_evidence
from relaypay.disputes.models import (
    DisputeCase,
    DisputeDraftVersion,
    DisputePackageVersion,
    DisputeSubmissionAttempt,
)
from relaypay.disputes.network import DeterministicDisputeNetwork
from relaypay.disputes.service import (
    SUBMISSION_NOT_FOUND_GRACE,
    NetworkObservation,
    _withdraw_package,
    create_draft,
    freeze_draft,
    latest_draft_for_admin,
    lock_case_for_approval,
    mark_package_approved,
    open_case,
    submit_approved_package,
)
from relaypay.errors import RelayPayError
from relaypay.identity.models import AuditRecord
from relaypay.identity.security import Principal
from relaypay.ids import new_public_id, new_uuid
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from tests.support.db import relaypay_factory, require_postgres
from tests.support.operator_http import admin_client, console_user
from tests.support.overlap import overlapping
from tests.support.world import World, build_world, create_payment

pytestmark = [pytest.mark.integration, pytest.mark.concurrency]

APPLICATION = "operator-dispute-workflow"
SECRET = b"synthetic-dispute-signing-secret"


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory(APPLICATION, pool_size=8) as session_factory:
        yield session_factory


@dataclass(frozen=True, slots=True)
class Dispute:
    world: World
    case_id: uuid.UUID
    case_public_id: str


@pytest.fixture
def dispute(factory: sessionmaker[Session]) -> Dispute:
    world = build_world(factory, label="dispute")
    payment_id = create_payment(factory, world)
    scope = {"organisation_id": world.organisation_id, "environment_id": world.environment_id}
    with factory() as session, session.begin():
        definition = WorkflowDefinition(
            id=new_uuid(),
            public_id=new_public_id("wdf"),
            name="dispute-response",
            version=1,
            definition_sha256=hashlib.sha256(b"steps").digest(),
            definition={"steps": []},
            status="ACTIVE",
            **scope,
        )
        run = WorkflowRun(
            id=new_uuid(),
            public_id=new_public_id("wfr"),
            workflow_definition_id=definition.id,
            route="EVENT:dispute.created.v1",
            idempotency_digest=hashlib.sha256(new_uuid().bytes).digest(),
            status="RUNNING",
            token_budget=10_000,
            cost_budget_usd_micros=100_000,
            tokens_used=0,
            cost_used_usd_micros=0,
            **scope,
        )
        session.add_all([definition, run])
        session.flush()
        case = open_case(
            session,
            payment_public_id=payment_id,
            workflow_run_id=run.id,
            network_dispute_id=f"network-{new_uuid().hex}",
            reason_code="PRODUCT_NOT_RECEIVED",
            amount=10_000,
            due_at=datetime.now(UTC) + timedelta(days=7),
            source_snapshot={"paymentId": payment_id, "deliveryStatus": "DELIVERED"},
            **scope,
        )
        session.flush()
        _draft(session, case)
        return Dispute(world, case.id, case.public_id)


def _draft(session: Session, case: DisputeCase) -> DisputeDraftVersion:
    return create_draft(
        session,
        case=case,
        draft=draft_from_allowlisted_evidence(case),
        author_type="AGENT",
        author_user_id=None,
    )


def _redraft(factory: sessionmaker[Session], dispute: Dispute) -> int:
    with factory() as session, session.begin():
        return _draft(session, session.get_one(DisputeCase, dispute.case_id)).version


def _freeze(session: Session, dispute: Dispute) -> tuple[DisputePackageVersion, ApprovalRequest]:
    case, draft = latest_draft_for_admin(
        session,
        principal=replace(dispute.world.admin_principal, scopes=frozenset({"workflows:write"})),
        environment_public_id=dispute.world.environment_public_id,
        case_public_id=dispute.case_public_id,
    )
    maker = dispute.world.admin_principal.user_id
    assert maker is not None
    return freeze_draft(
        session,
        case=case,
        draft=draft,
        response_html=draft.response_text.encode(),
        attachments=(),
        signing_secret=SECRET,
        maker_user_id=maker,
    )


def _approver(dispute: Dispute) -> Principal:
    return Principal(
        kind="SESSION",
        organisation_id=dispute.world.organisation_id,
        organisation_public_id=dispute.world.organisation_public_id,
        environment_id=None,
        environment_public_id=None,
        display_name="Independent approver",
        scopes=frozenset({"approvals:write"}),
        membership_role="APPROVER",
        user_id=new_uuid(),
    )


def _decide(
    factory: sessionmaker[Session], dispute: Dispute, request_id: str, package_id: str
) -> None:
    environment = dispute.world.environment_public_id
    approver = _approver(dispute)
    with factory() as session, session.begin():
        lock_case_for_approval(
            session,
            principal=approver,
            environment_public_id=environment,
            request_public_id=request_id,
        )
        decision = decide_approval(
            session,
            principal=approver,
            environment_public_id=environment,
            request_public_id=request_id,
            decision="APPROVED",
            note=None,
        )
        approval = session.get_one(ApprovalRequest, decision.approval_request_id)
        mark_package_approved(session, package_public_id=package_id, approval=approval)


def _approved_package(factory: sessionmaker[Session], dispute: Dispute) -> str:
    with factory() as session, session.begin():
        package, approval = _freeze(session, dispute)
        package_id, request_id = package.public_id, approval.public_id
    _decide(factory, dispute, request_id, package_id)
    return package_id


def _case_status(factory: sessionmaker[Session], dispute: Dispute) -> str:
    with factory() as session, session.begin():
        return session.get_one(DisputeCase, dispute.case_id).status


class _RefusingNetwork(DeterministicDisputeNetwork):
    def submit(self, *, stable_key: str, package_bytes: bytes) -> NetworkObservation:
        return NetworkObservation("FAILED", "REJECTED", b"{}")


class _CrashBeforeSend(DeterministicDisputeNetwork):
    """The process dies after the SENT attempt commits and before the request leaves."""

    def submit(self, *, stable_key: str, package_bytes: bytes) -> NetworkObservation:
        raise RuntimeError("process killed")


def test_a_corrected_package_is_submitted_as_the_next_attempt(
    factory: sessionmaker[Session], dispute: Dispute
) -> None:
    first = submit_approved_package(
        factory,
        package_public_id=_approved_package(factory, dispute),
        network=_RefusingNetwork(),
    )
    assert (first.status, first.attempt_number) == ("FAILED", 1)
    assert _case_status(factory, dispute) == "REQUIRES_REVIEW"

    assert _redraft(factory, dispute) == 2
    second = submit_approved_package(
        factory,
        package_public_id=_approved_package(factory, dispute),
        network=DeterministicDisputeNetwork(),
    )
    assert (second.status, second.attempt_number) == ("SUCCEEDED", 2)
    assert _case_status(factory, dispute) == "SUBMITTED"


def test_a_submission_lost_before_sending_goes_to_review_after_the_grace_period(
    factory: sessionmaker[Session], dispute: Dispute
) -> None:
    package_id = _approved_package(factory, dispute)
    sent_at = datetime.now(UTC)
    with pytest.raises(RuntimeError, match="process killed"):
        submit_approved_package(
            factory, package_public_id=package_id, network=_CrashBeforeSend(), now=sent_at
        )
    assert _case_status(factory, dispute) == "SUBMITTING"

    network = DeterministicDisputeNetwork()

    class Unreachable(DeterministicDisputeNetwork):
        def lookup(self, *, stable_key: str) -> NetworkObservation:
            raise TimeoutError("synthetic outage")

    def ask(
        elapsed: timedelta, using: DeterministicDisputeNetwork = network
    ) -> DisputeSubmissionAttempt:
        return submit_approved_package(
            factory, package_public_id=package_id, network=using, now=sent_at + elapsed
        )

    assert ask(SUBMISSION_NOT_FOUND_GRACE - timedelta(seconds=1)).status == "AMBIGUOUS"
    # No answer is not the network saying it never received the package.
    assert ask(SUBMISSION_NOT_FOUND_GRACE, Unreachable()).status == "AMBIGUOUS"
    assert _case_status(factory, dispute) == "SUBMITTING"

    lost = ask(SUBMISSION_NOT_FOUND_GRACE)
    assert (lost.status, lost.response_code) == ("FAILED", "NOT_FOUND")
    assert _case_status(factory, dispute) == "REQUIRES_REVIEW"
    assert ask(SUBMISSION_NOT_FOUND_GRACE * 2).status == "FAILED"
    assert network.effect_count == 0  # looked up only, never sent again


def test_a_submission_resumed_long_after_it_was_recorded_is_not_sent(
    factory: sessionmaker[Session], dispute: Dispute, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A suspended process looks up instead: the case may be in review as never received."""
    package_id = _approved_package(factory, dispute)
    network = DeterministicDisputeNetwork()
    monkeypatch.setattr(send_window, "SEND_WINDOW", timedelta(0))

    attempt = submit_approved_package(factory, package_public_id=package_id, network=network)

    assert attempt.status == "AMBIGUOUS"
    assert network.effect_count == 0


@pytest.mark.parametrize("response_lost", [False, True])
def test_a_package_withdrawn_while_it_is_sent_keeps_the_network_s_answer(
    factory: sessionmaker[Session], dispute: Dispute, response_lost: bool
) -> None:
    """v2.0.0 let anybody draft again during the call, and may still run while this one starts."""
    package_id = _approved_package(factory, dispute)

    class RedraftedMeanwhile(DeterministicDisputeNetwork):
        def submit(self, *, stable_key: str, package_bytes: bytes) -> NetworkObservation:
            with factory() as session, session.begin():
                case = session.get_one(DisputeCase, dispute.case_id)
                _withdraw_package(session, case)
                case.status = "DRAFTED"
            return super().submit(stable_key=stable_key, package_bytes=package_bytes)

    network = RedraftedMeanwhile(lose_first_response=response_lost)
    sent = submit_approved_package(factory, package_public_id=package_id, network=network)
    assert sent.status == ("AMBIGUOUS" if response_lost else "SUCCEEDED")
    asked = submit_approved_package(factory, package_public_id=package_id, network=network)

    assert (asked.status, network.effect_count) == ("SUCCEEDED", 1)
    assert _case_status(factory, dispute) == "SUBMITTED"
    with pytest.raises(RelayPayError) as refused:
        _redraft(factory, dispute)
    assert refused.value.code == "DISPUTE_ALREADY_SUBMITTED"


@pytest.mark.parametrize(
    ("first_response_lost", "status"), [(False, "SUBMITTED"), (True, "SUBMITTING")]
)
def test_a_second_package_that_never_arrived_does_not_hide_the_first(
    factory: sessionmaker[Session],
    dispute: Dispute,
    monkeypatch: pytest.MonkeyPatch,
    first_response_lost: bool,
    status: str,
) -> None:
    """Earlier versions could send two packages for one case."""
    first = _approved_package(factory, dispute)
    network = DeterministicDisputeNetwork(lose_first_response=first_response_lost)
    submit_approved_package(factory, package_public_id=first, network=network)
    sent_at = datetime.now(UTC)
    with monkeypatch.context() as earlier_version:
        earlier_version.setattr(
            "relaypay.disputes.service._require_unanswered_case", lambda *_: None
        )
        _redraft(factory, dispute)
        second = _approved_package(factory, dispute)
        with pytest.raises(RuntimeError, match="process killed"):
            submit_approved_package(
                factory, package_public_id=second, network=_CrashBeforeSend(), now=sent_at
            )

    lost = submit_approved_package(
        factory, package_public_id=second, network=network, now=sent_at + SUBMISSION_NOT_FOUND_GRACE
    )
    assert (lost.status, _case_status(factory, dispute)) == ("FAILED", status)
    submit_approved_package(factory, package_public_id=first, network=network)
    assert _case_status(factory, dispute) == "SUBMITTED"


def test_a_late_unknown_lookup_cannot_undo_a_successful_submission(
    factory: sessionmaker[Session], dispute: Dispute
) -> None:
    package_id = _approved_package(factory, dispute)
    network = DeterministicDisputeNetwork(lose_first_response=True)
    assert (
        submit_approved_package(factory, package_public_id=package_id, network=network).status
        == "AMBIGUOUS"
    )

    class SlowLookup(DeterministicDisputeNetwork):
        def lookup(self, *, stable_key: str) -> NetworkObservation:
            # Another request settles the attempt while this one waits for its answer.
            winner = submit_approved_package(factory, package_public_id=package_id, network=network)
            assert winner.status == "SUCCEEDED"
            return NetworkObservation("UNKNOWN", "NOT_FOUND", b"{}")

    late = submit_approved_package(factory, package_public_id=package_id, network=SlowLookup())
    assert late.status == "SUCCEEDED"
    with factory() as session, session.begin():
        stored = session.scalars(
            select(DisputeSubmissionAttempt).where(
                DisputeSubmissionAttempt.dispute_case_id == dispute.case_id
            )
        ).one()
        assert (stored.status, stored.response_code) == ("SUCCEEDED", "SUBMITTED")
    assert _case_status(factory, dispute) == "SUBMITTED"


def test_overlapping_drafts_get_consecutive_versions(
    factory: sessionmaker[Session], dispute: Dispute
) -> None:
    def first(session: Session) -> None:
        assert _draft(session, session.get_one(DisputeCase, dispute.case_id)).version == 2

    second = overlapping(factory, APPLICATION, first, lambda: _redraft(factory, dispute))
    assert second == 3


def test_an_approval_that_waited_out_a_new_draft_is_refused(
    factory: sessionmaker[Session], dispute: Dispute
) -> None:
    with factory() as session, session.begin():
        package, approval = _freeze(session, dispute)
        package_id, request_id = package.public_id, approval.public_id

    def edit(session: Session) -> None:
        _draft(session, session.get_one(DisputeCase, dispute.case_id))

    with pytest.raises(RelayPayError) as refused:
        overlapping(
            factory, APPLICATION, edit, lambda: _decide(factory, dispute, request_id, package_id)
        )
    assert refused.value.code == "RESOURCE_NOT_FOUND"
    assert _case_status(factory, dispute) == "DRAFTED"


def test_evidence_precision_counts_fields_not_citations(
    factory: sessionmaker[Session], dispute: Dispute
) -> None:
    # One citation names paymentId and deliveryStatus; deliveryProof is missing.
    with factory() as session, session.begin():
        ratio = evidence_precision(
            session, (dispute.world.organisation_id, dispute.world.environment_id)
        )
    assert (ratio.numerator, ratio.denominator) == (2, 3)


def test_console_freeze_replays_and_names_the_maker(
    factory: sessionmaker[Session], dispute: Dispute
) -> None:
    world = dispute.world
    maker = console_user(factory, world, role="OPERATIONS_ANALYST")
    approver = console_user(factory, world, role="APPROVER")
    base = f"/api/admin/v1/environments/{world.environment_public_id}"
    packages = f"{base}/disputes/{dispute.case_public_id}/packages"
    with admin_client(maker) as making, admin_client(approver) as approving:
        frozen = making.post(packages)
        assert frozen.status_code == 201, frozen.text
        assert frozen.json()["makerIsCurrentUser"] is True
        repeated = making.post(packages)
        assert (repeated.status_code, repeated.json()) == (201, frozen.json())

        def shown(client: object) -> object:
            detail = client.get(f"{base}/disputes/{dispute.case_public_id}")  # type: ignore[attr-defined]
            assert detail.status_code == 200, detail.text
            return detail.json()["packages"][0]["makerIsCurrentUser"]

        assert shown(making) is True
        assert shown(approving) is False
        # The case has no proof of delivery, and the draft says so to the operator who decides.
        [draft] = making.get(f"{base}/disputes/{dispute.case_public_id}").json()["drafts"]
        [citation] = draft["selectedEvidence"]
        assert citation["fieldPaths"] == ["paymentId", "deliveryStatus"]
        assert draft["missingEvidence"] == ["deliveryProof"]

        decision = approving.post(
            f"{base}/approval-requests/{frozen.json()['approvalRequestId']}/decisions",
            json={"decision": "APPROVED"},
        )
        assert decision.status_code == 201, decision.text
        decided = making.post(packages)
        assert decided.status_code == 409, decided.text
        assert decided.json()["error"]["code"] == "DISPUTE_PACKAGE_ALREADY_DECIDED"
    with factory() as session, session.begin():
        audited = session.scalar(
            select(func.count())
            .select_from(AuditRecord)
            .where(
                AuditRecord.organisation_id == world.organisation_id,
                AuditRecord.action == "DISPUTE_PACKAGE_FROZEN",
            )
        )
        assert audited == 1


def test_the_workflow_run_completes_when_the_dispute_is_submitted(
    factory: sessionmaker[Session], dispute: Dispute
) -> None:
    def run_state() -> tuple[str, bool, object]:
        with factory() as session, session.begin():
            case = session.get_one(DisputeCase, dispute.case_id)
            run = session.get_one(WorkflowRun, case.workflow_run_id)
            scope = (case.organisation_id, case.environment_id)
            kinds = handling_time(session, scope)["kinds"]
            assert isinstance(kinds, dict)
            sample = kinds.get("dispute-response", {}).get("samples", 0)
            return run.status, run.completed_at is not None, sample

    submit_approved_package(
        factory,
        package_public_id=_approved_package(factory, dispute),
        network=_RefusingNetwork(),
    )
    # A refused package goes back to the analyst, so the work is not finished yet.
    assert run_state() == ("RUNNING", False, 0)

    _redraft(factory, dispute)
    submit_approved_package(
        factory,
        package_public_id=_approved_package(factory, dispute),
        network=DeterministicDisputeNetwork(),
    )
    assert run_state() == ("SUCCEEDED", True, 1)


def test_an_analysis_never_reports_a_negative_duration(
    factory: sessionmaker[Session], dispute: Dispute
) -> None:
    """The start and the end of a run can be stamped by two clocks."""
    with factory() as session, session.begin():
        case = session.get_one(DisputeCase, dispute.case_id)
        run = session.get_one(WorkflowRun, case.workflow_run_id)
        run.status, run.completed_at = "SUCCEEDED", run.created_at - timedelta(seconds=1)
        session.flush()
        kinds = handling_time(session, (case.organisation_id, case.environment_id))["kinds"]
        assert isinstance(kinds, dict)
        assert kinds["dispute-response"]["automatedMinutes"] == 0
        assert kinds["dispute-response"]["reduction"] == 1


def test_dispute_analytics_count_submitted_packages_and_each_edited_case_once(
    factory: sessionmaker[Session], dispute: Dispute
) -> None:
    def analytics() -> tuple[Ratio, Ratio]:
        scope = (dispute.world.organisation_id, dispute.world.environment_id)
        with factory() as session, session.begin():
            return dispute_completion(session, scope), analyst_interventions(session, scope)

    with factory() as session, session.begin():
        _freeze(session, dispute)
    # A package that still waits for approval has completed nothing.
    assert analytics() == (Ratio(0, 1), Ratio(0, 1))

    for _ in range(2):
        _redraft(factory, dispute)
    submit_approved_package(
        factory,
        package_public_id=_approved_package(factory, dispute),
        network=DeterministicDisputeNetwork(),
    )
    # Two extra drafts are one case that needed an analyst, so the rate cannot pass 100%.
    assert analytics() == (Ratio(1, 1), Ratio(1, 1))
