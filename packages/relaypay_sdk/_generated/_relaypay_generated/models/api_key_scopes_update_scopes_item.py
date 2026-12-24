from enum import StrEnum

class APIKeyScopesUpdateScopesItem(StrEnum):
    CUSTOMERSWRITE = "customers:write"
    PAYMENTSREAD = "payments:read"
    PAYMENTSWRITE = "payments:write"

    def __str__(self) -> str:
        return str(self.value)
