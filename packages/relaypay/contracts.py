import math
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

PositivePaise = Annotated[int, Field(strict=True, gt=0, le=9_223_372_036_854_775_807)]
Currency = Literal["INR"]


def _storable(value: Any) -> bool:
    """Whether PostgreSQL can hold the value: no NUL, unpaired surrogate, NaN or infinity."""
    if isinstance(value, str):
        return not any(char == "\x00" or "\ud800" <= char <= "\udfff" for char in value)
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(_storable(key) and _storable(item) for key, item in value.items())
    return not isinstance(value, list) or all(_storable(item) for item in value)


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    @field_validator("*")
    @classmethod
    def _reject_unstorable(cls, value: Any) -> Any:
        """Refuse here what would otherwise fail as a server error at insert."""
        if not _storable(value):
            raise ValueError("The value contains characters or numbers that cannot be stored")
        return value


class CustomerCreate(StrictRequest):
    merchant_customer_reference: Annotated[str, Field(min_length=1, max_length=128)]
    display_name: Annotated[str, Field(min_length=1, max_length=128)] | None = None


class PaymentIntentCreate(StrictRequest):
    customer_id: Annotated[str, Field(pattern=r"^cus_[0-9a-f]{32}$")]
    merchant_reference: Annotated[str, Field(min_length=1, max_length=128)]
    amount: PositivePaise
    currency: Currency = "INR"


class EmptyCommand(StrictRequest):
    pass


class AuthorizeCommandV2(StrictRequest):
    """/api/v2 authorize: optionally hold funds for a custom period (default AUTH_HOLD_SECONDS)."""

    hold_seconds: Annotated[int, Field(strict=True, ge=60, le=2_592_000)] | None = None


class CaptureCommandV2(StrictRequest):
    """/api/v2 capture: optionally capture less than the authorization (the rest is released)."""

    amount: PositivePaise | None = None


class RefundCreate(StrictRequest):
    amount: PositivePaise
    currency: Currency = "INR"
    merchant_refund_reference: Annotated[str, Field(min_length=1, max_length=128)] | None = None


class PaymentIntentSummary(BaseModel):
    id: str
    merchantReference: str
    amount: int
    currency: Currency
    authorizationStatus: str | None
    captureStatus: str | None
    createdAt: str


class PaymentIntentPage(BaseModel):
    data: list[PaymentIntentSummary]
    nextCursor: str | None


# ----- responses, as the merchant API really sends them -------------------------------------

PaymentStatus = Literal[
    "created",
    "requires_action",
    "authorised",
    "captured",
    "partially_refunded",
    "refunded",
    "failed",
    "expired",
    "cancelled",
]


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any] | None


class ErrorResponse(BaseModel):
    """The body of every refused request."""

    error: ErrorDetail


class CreatedCustomer(BaseModel):
    id: str
    merchantCustomerReference: str
    displayName: str | None


class CreatedPaymentIntent(BaseModel):
    id: str
    customerId: str
    merchantReference: str
    amount: int
    currency: Currency
    status: Literal["REQUIRES_AUTHORIZATION"]


class OperationAccepted(BaseModel):
    """The command is recorded and the provider has not given its final answer yet."""

    operationId: str
    resourceId: str
    status: Literal["PROCESSING", "REQUIRES_REVIEW"]
    reviewReason: str | None


class OperationResult(BaseModel):
    """The final outcome. Repeating the request returns exactly these bytes."""

    operationId: str
    paymentIntentId: str
    resourceId: str
    status: Literal["SUCCEEDED", "FAILED"]
    amount: int
    currency: Currency
    failureCode: str | None


class PaymentIntentBalances(BaseModel):
    capturedAmount: int
    reservedOrRefundedAmount: int
    refundableAmount: int


class PaymentIntentView(PaymentIntentBalances):
    id: str
    merchantReference: str
    amount: int
    currency: Currency
    authorizationStatus: str | None
    captureStatus: str | None


class AuthorizationView(BaseModel):
    id: str
    status: str
    amount: int
    holdSeconds: int
    expiresAt: str | None
    nextAction: dict[str, Any] | None = None


class CaptureView(BaseModel):
    id: str
    status: str
    amount: int
    feeAmount: int
    gstAmount: int
    netAmount: int


class VoidView(BaseModel):
    id: str
    status: str


class PaymentIntentViewV2(PaymentIntentBalances):
    id: str
    merchantReference: str
    amount: int
    currency: Currency
    status: PaymentStatus
    statusVersion: int
    authorization: AuthorizationView | None
    capture: CaptureView | None
    void: VoidView | None


class PaymentIntentSummaryV2(BaseModel):
    id: str
    merchantReference: str
    customerId: str
    amount: int
    currency: Currency
    status: PaymentStatus
    createdAt: str


class PaymentIntentPageV2(BaseModel):
    data: list[PaymentIntentSummaryV2]
    nextCursor: str | None


class CustomerView(CreatedCustomer):
    createdAt: str


class CustomerPage(BaseModel):
    data: list[CustomerView]
    nextCursor: str | None


class RefundView(BaseModel):
    id: str
    paymentIntentId: str
    merchantRefundReference: str | None
    operationId: str
    amount: int
    currency: Currency
    status: Literal["PROCESSING", "REQUIRES_REVIEW", "SUCCEEDED", "FAILED"]
    failureCode: str | None
    createdAt: str
    refundedAt: str | None


class RefundPage(BaseModel):
    data: list[RefundView]
    nextCursor: str | None
