from enum import StrEnum

class RefundViewStatus(StrEnum):
    FAILED = "FAILED"
    PROCESSING = "PROCESSING"
    REQUIRES_REVIEW = "REQUIRES_REVIEW"
    SUCCEEDED = "SUCCEEDED"

    def __str__(self) -> str:
        return str(self.value)
