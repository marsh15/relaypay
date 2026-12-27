import re
from dataclasses import dataclass
from typing import Literal

from relaypay.disputes.models import DisputeCase
from relaypay.disputes.service import Citation, StructuredDisputeDraft


@dataclass(frozen=True, slots=True)
class EvidencePlan:
    selected: tuple[str, ...]
    missing: tuple[str, ...]


REQUIRED_EVIDENCE: dict[str, tuple[str, ...]] = {
    "FRAUD": ("paymentId", "authenticationResult", "customerCommunication"),
    "PRODUCT_NOT_RECEIVED": ("paymentId", "deliveryStatus", "deliveryProof"),
    "NOT_AS_DESCRIBED": ("paymentId", "invoice", "productDescription"),
    "DUPLICATE": ("paymentId", "relatedPaymentId"),
    "CREDIT_NOT_PROCESSED": ("paymentId", "refundStatus"),
    "OTHER": ("paymentId", "customerCommunication"),
}


def plan_evidence(case: DisputeCase) -> EvidencePlan:
    required = REQUIRED_EVIDENCE[case.reason_code]
    selected = tuple(field for field in required if field in case.source_snapshot)
    missing = tuple(field for field in required if field not in case.source_snapshot)
    return EvidencePlan(selected=selected, missing=missing)


def field_words(field: str) -> str:
    """``deliveryStatus`` as a person reads it."""
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", field).lower()


def draft_from_allowlisted_evidence(case: DisputeCase) -> StructuredDisputeDraft:
    """Create a deterministic fake-model draft from the immutable, allowlisted snapshot.

    It is the merchant's reply to the network. What is missing is for the operator, who decides
    whether to send it anyway, so it is recorded beside the text and not in it.
    """
    plan = plan_evidence(case)
    confidence: Literal["LOW", "MEDIUM", "HIGH"] = (
        "HIGH" if not plan.missing else "MEDIUM" if len(plan.missing) == 1 else "LOW"
    )
    fields = plan.selected or ("$",)
    citation = Citation(
        recordType="dispute_case_snapshot",
        recordId=case.public_id,
        fieldPaths=list(fields),
        snapshotSha256=case.source_sha256.hex(),
    )
    shown = " and ".join(f"the {field_words(field)}" for field in plan.selected[1:])
    return StructuredDisputeDraft(
        classification=case.reason_code,
        confidence=confidence,
        missingEvidence=list(plan.missing),
        responseText=(
            "We contest this dispute. The payment provider confirmed the payment, as the signed "
            f"record below shows{f', and we can show {shown}' if shown else ''}."
        ),
        citations=[citation],
    )
