from enum import StrEnum

class PaymentIntentSummaryV2Status(StrEnum):
    AUTHORISED = "authorised"
    CANCELLED = "cancelled"
    CAPTURED = "captured"
    CREATED = "created"
    EXPIRED = "expired"
    FAILED = "failed"
    PARTIALLY_REFUNDED = "partially_refunded"
    REFUNDED = "refunded"
    REQUIRES_ACTION = "requires_action"

    def __str__(self) -> str:
        return str(self.value)
