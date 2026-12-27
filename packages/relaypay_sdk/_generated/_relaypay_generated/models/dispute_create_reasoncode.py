from enum import StrEnum

class DisputeCreateReasoncode(StrEnum):
    CREDIT_NOT_PROCESSED = "CREDIT_NOT_PROCESSED"
    DUPLICATE = "DUPLICATE"
    FRAUD = "FRAUD"
    NOT_AS_DESCRIBED = "NOT_AS_DESCRIBED"
    OTHER = "OTHER"
    PRODUCT_NOT_RECEIVED = "PRODUCT_NOT_RECEIVED"

    def __str__(self) -> str:
        return str(self.value)
