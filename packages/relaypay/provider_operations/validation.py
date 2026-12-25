import hashlib
import hmac
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from relaypay.provider_operations.service_types import ProviderObservation, storable_code
from relaypay.signatures import constant_time_equal

ProviderAction = Literal[
    "FINALIZE_SUCCESS",
    "FINALIZE_FAILURE",
    "LOOKUP",
    "PROCESSING",
    "REVIEW",
    "NOT_FOUND",
]


class NextAction(BaseModel):
    """What the customer is being asked to do before a pending authorization can settle."""

    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["UPI_COLLECT"]
    vpa: str
    expiresAt: str


class ProviderResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    accountId: str
    stableKey: str
    operationKind: Literal["AUTHORIZE", "CAPTURE", "REFUND", "VOID"]
    reference: str
    amount: int
    currency: Literal["INR"]
    outcome: Literal["PENDING", "SUCCEEDED", "DECLINED"]
    declineCode: str | None
    effectId: str
    nextAction: NextAction | None = None

    @model_validator(mode="after")
    def outcome_is_consistent(self) -> "ProviderResult":
        if self.nextAction is not None and (
            self.outcome != "PENDING" or self.operationKind != "AUTHORIZE"
        ):
            raise ValueError("only a pending authorization can carry a next action")
        if self.outcome == "DECLINED" and not self.declineCode:
            raise ValueError("declined result requires a business decline code")
        if self.outcome != "DECLINED" and self.declineCode is not None:
            raise ValueError("non-declined result cannot carry a decline code")
        return self


class ProviderNotFound(BaseModel):
    """Signed lookup answer that the provider holds no effect for this stable key (ADR-011)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    accountId: str
    stableKey: str
    outcome: Literal["NOT_FOUND"]


@dataclass(frozen=True, slots=True)
class ExpectedProviderResult:
    account_id: str
    stable_key: str
    operation_kind: str
    reference: str
    amount: int
    currency: str


@dataclass(frozen=True, slots=True)
class ClassifiedProviderResult:
    action: ProviderAction
    classification: str
    signature_valid: bool | None
    safe_error_code: str | None = None
    decline_code: str | None = None
    effect_id: str | None = None
    # Set only for a verified PENDING authorization that waits for the customer.
    next_action: dict[str, object] | None = None


def _signature_valid(observation: ProviderObservation, signing_secret: str) -> bool:
    supplied = next(
        (
            value
            for name, value in observation.headers.items()
            if name.lower() == "x-provider-signature"
        ),
        None,
    )
    expected = hmac.new(
        signing_secret.encode("utf-8"), observation.body, hashlib.sha256
    ).hexdigest()
    return supplied is not None and constant_time_equal(supplied, expected)


def _classify_not_found(
    observation: ProviderObservation,
    *,
    expected: "ExpectedProviderResult",
    signing_secret: str,
) -> ClassifiedProviderResult | None:
    """Trust a lookup 404 only when it is a signed not-found bound to this account and key.

    Anything else (unsigned, unparseable) returns None and keeps today's "non-business 4xx,
    keep polling" handling: an unsigned 404 is never evidence that an effect is absent.
    """
    if not observation.body or not _signature_valid(observation, signing_secret):
        return None
    try:
        answer = ProviderNotFound.model_validate_json(observation.body)
    except ValidationError:
        return None
    if (answer.accountId, answer.stableKey) != (expected.account_id, expected.stable_key):
        return ClassifiedProviderResult(
            action="REVIEW",
            classification="MISMATCHED_EVIDENCE",
            signature_valid=True,
            safe_error_code="INVALID_EVIDENCE",
        )
    return ClassifiedProviderResult(
        action="NOT_FOUND",
        classification="VERIFIED_NOT_FOUND",
        signature_valid=True,
        safe_error_code="PROVIDER_EFFECT_NOT_FOUND",
    )


def transport_error_result() -> ClassifiedProviderResult:
    return ClassifiedProviderResult(
        action="LOOKUP",
        classification="AMBIGUOUS_TRANSPORT",
        signature_valid=None,
        safe_error_code="PROVIDER_TRANSPORT_ERROR",
    )


def classify_provider_observation(
    observation: ProviderObservation,
    *,
    expected: ExpectedProviderResult,
    signing_secret: str,
    is_lookup: bool,
) -> ClassifiedProviderResult:
    if observation.status_code >= 500:
        return ClassifiedProviderResult(
            action="LOOKUP" if not is_lookup else "PROCESSING",
            classification="AMBIGUOUS_HTTP_5XX",
            signature_valid=None,
            safe_error_code="PROVIDER_HTTP_5XX",
        )
    if is_lookup and observation.status_code == 404:
        not_found = _classify_not_found(
            observation, expected=expected, signing_secret=signing_secret
        )
        if not_found is not None:
            return not_found
    if not 200 <= observation.status_code < 300:
        return ClassifiedProviderResult(
            action="LOOKUP" if not is_lookup else "PROCESSING",
            classification="NON_BUSINESS_HTTP_4XX",
            signature_valid=None,
            safe_error_code="PROVIDER_NON_BUSINESS_HTTP",
        )

    if not _signature_valid(observation, signing_secret):
        return ClassifiedProviderResult(
            action="REVIEW",
            classification="INVALID_SIGNATURE",
            signature_valid=False,
            safe_error_code="INVALID_EVIDENCE",
        )

    try:
        result = ProviderResult.model_validate_json(observation.body)
    except ValidationError:
        return ClassifiedProviderResult(
            action="REVIEW",
            classification="INVALID_SCHEMA",
            signature_valid=True,
            safe_error_code="INVALID_EVIDENCE",
        )

    actual_identity = (
        result.accountId,
        result.stableKey,
        result.operationKind,
        result.reference,
        result.amount,
        result.currency,
    )
    expected_identity = (
        expected.account_id,
        expected.stable_key,
        expected.operation_kind,
        expected.reference,
        expected.amount,
        expected.currency,
    )
    if actual_identity != expected_identity:
        return ClassifiedProviderResult(
            action="REVIEW",
            classification="MISMATCHED_EVIDENCE",
            signature_valid=True,
            safe_error_code="INVALID_EVIDENCE",
            effect_id=result.effectId,
        )

    if result.outcome == "SUCCEEDED":
        return ClassifiedProviderResult(
            action="FINALIZE_SUCCESS",
            classification="VERIFIED_SUCCESS",
            signature_valid=True,
            effect_id=result.effectId,
        )
    if result.declineCode is not None:  # set exactly when the outcome is DECLINED
        return ClassifiedProviderResult(
            action="FINALIZE_FAILURE",
            classification="VERIFIED_BUSINESS_DECLINE",
            signature_valid=True,
            decline_code=storable_code(result.declineCode),
            effect_id=result.effectId,
        )
    return ClassifiedProviderResult(
        action="PROCESSING",
        classification="VERIFIED_PENDING",
        signature_valid=True,
        effect_id=result.effectId,
        next_action=result.nextAction.model_dump() if result.nextAction else None,
    )
