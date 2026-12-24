from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

PositivePaise = Annotated[int, Field(strict=True, gt=0, le=9_223_372_036_854_775_807)]
Currency = Literal["INR"]


def _contains_nul(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_contains_nul(key) or _contains_nul(item) for key, item in value.items())
    return isinstance(value, list) and any(_contains_nul(item) for item in value)


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    @field_validator("*")
    @classmethod
    def _reject_nul(cls, value: Any) -> Any:
        """PostgreSQL text cannot hold NUL, so it would fail as a server error at insert."""
        if _contains_nul(value):
            raise ValueError("NUL characters are not allowed")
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
