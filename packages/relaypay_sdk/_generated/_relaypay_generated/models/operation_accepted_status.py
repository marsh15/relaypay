from enum import StrEnum

class OperationAcceptedStatus(StrEnum):
    PROCESSING = "PROCESSING"
    REQUIRES_REVIEW = "REQUIRES_REVIEW"

    def __str__(self) -> str:
        return str(self.value)
