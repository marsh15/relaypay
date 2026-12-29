from collections.abc import Iterator
from dataclasses import replace

import httpx
import pytest
from relaypay.agent_runtime.models import ApprovalRequest
from relaypay.agent_runtime.workflows import decide_approval
from relaypay.disputes.models import DisputeCase, DisputeDraftVersion, DisputePackageVersion
from relaypay.disputes.network import DeterministicDisputeNetwork
from relaypay.disputes.package import PackageFile
from relaypay.disputes.service import (
    Citation,
    NetworkObservation,
    StructuredDisputeDraft,
    create_draft,
    freeze_draft,
    mark_package_approved,
    submit_approved_package,
)
from relaypay.errors import RelayPayError
from relaypay.ids import new_uuid
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tests.integration.test_operator_dispute_workflow import Dispute, dispute
from tests.support.db import relaypay_factory, require_postgres

__all__ = ["dispute"]  # a fixture

pytestmark = pytest.mark.integration


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("m11-dispute-proof") as session_factory:
        yield session_factory


class _HttpxLossNetwork(DeterministicDisputeNetwork):
    """Loses the first response the way the HTTP client reports it."""

    def submit(self, *, stable_key: str, package_bytes: bytes) -> NetworkObservation:
        try:
            return super().submit(stable_key=stable_key, package_bytes=package_bytes)
        except TimeoutError as error:
            raise httpx.ConnectError("synthetic connection loss") from error


def test_dispute_edit_invalidates_approval_and_ambiguous_submit_has_one_effect(
    factory: sessionmaker[Session], dispute: Dispute
) -> None:
    world = dispute.world
    maker_user_id = world.admin_principal.user_id
    assert maker_user_id is not None
    with factory() as session, session.begin():
        case = session.get_one(DisputeCase, dispute.case_id)

        def draft(text: str, *fields: str) -> StructuredDisputeDraft:
            citation = Citation(
                recordType="dispute_case_snapshot",
                recordId=case.public_id,
                fieldPaths=list(fields),
                snapshotSha256=case.source_sha256.hex(),
            )
            return StructuredDisputeDraft(
                classification="CONTEST",
                confidence="HIGH",
                missingEvidence=[],
                responseText=text,
                citations=[citation],
            )

        with pytest.raises(RelayPayError) as invalid_citation:
            create_draft(
                session,
                case=case,
                draft=draft("A fabricated citation must be rejected.", "fabricatedField"),
                author_type="AGENT",
                author_user_id=None,
            )
        assert invalid_citation.value.code == "INVALID_CITATION"

        def add_draft(text: str) -> DisputeDraftVersion:
            version = create_draft(
                session,
                case=case,
                draft=draft(text, "paymentId", "deliveryStatus"),
                author_type="ANALYST",
                author_user_id=maker_user_id,
            )
            session.flush()
            return version

        def freeze(version: DisputeDraftVersion) -> tuple[DisputePackageVersion, ApprovalRequest]:
            frozen = freeze_draft(
                session,
                case=case,
                draft=version,
                response_html=version.response_text.encode(),
                attachments=(PackageFile("delivery.txt", "text/plain", b"delivered"),),
                signing_secret=b"synthetic-dispute-signing-secret",
                maker_user_id=maker_user_id,
            )
            session.flush()
            return frozen

        old_package, old_approval = freeze(add_draft("The delivery evidence confirms fulfilment."))
        revision = add_draft("An analyst revised the response.")
        assert old_package.status == "INVALIDATED"
        assert old_approval.status == "INVALIDATED"
        package, approval = freeze(revision)
        frozen_bytes = package.package_bytes

        maker = replace(
            world.admin_principal,
            membership_role="APPROVER",
            scopes=frozenset({"approvals:write"}),
        )
        with pytest.raises(RelayPayError) as self_approval:
            decide_approval(
                session,
                principal=maker,
                environment_public_id=world.environment_public_id,
                request_public_id=approval.public_id,
                decision="APPROVED",
                note=None,
            )
        assert self_approval.value.code == "MAKER_CHECKER_REQUIRED"
        decide_approval(
            session,
            principal=replace(maker, user_id=new_uuid()),
            environment_public_id=world.environment_public_id,
            request_public_id=approval.public_id,
            decision="APPROVED",
            note="Exact package reviewed",
        )
        mark_package_approved(session, package_public_id=package.public_id, approval=approval)
        package_public_id = package.public_id

    network = _HttpxLossNetwork(lose_first_response=True)
    first = submit_approved_package(factory, package_public_id=package_public_id, network=network)
    assert first.status == "AMBIGUOUS"
    second = submit_approved_package(factory, package_public_id=package_public_id, network=network)
    assert second.status == "SUCCEEDED"
    assert network.effect_count == 1
    with factory() as session, session.begin():
        persisted = session.scalar(
            select(DisputePackageVersion).where(
                DisputePackageVersion.public_id == package_public_id
            )
        )
        assert persisted is not None and persisted.package_bytes == frozen_bytes
        assert persisted.status == "SUBMITTED"
        assert session.get_one(DisputeCase, dispute.case_id).status == "SUBMITTED"
