from typing import Any


class RelayPayError(Exception):
    """Every error this SDK raises for a request."""


class RelayPayConnectionError(RelayPayError):
    """No response arrived, so the request may or may not have taken effect.

    Repeat it with the same idempotency key: RelayPay answers with the original result if the first
    copy arrived, and does the work once if it did not.
    """


class RelayPayAPIError(RelayPayError):
    """A request the API refused or could not finish."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
        request_id: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        # Every argument goes to Exception, so that copying and pickling rebuild the error.
        super().__init__(status_code, code, message, details, request_id, retry_after)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}
        self.request_id = request_id
        self.retry_after = retry_after

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"
