"""Helpers shared by every place that checks a caller-supplied signature or secret.

``hmac.compare_digest`` raises ``TypeError`` when either ``str`` argument holds a
non-ASCII character, so a forged header such as ``X-Provider-Signature: v1=é`` would
surface as an unhandled 500 instead of the intended 401. Comparing UTF-8 bytes keeps
the comparison constant-time and makes every input either equal or not equal.
"""

from __future__ import annotations

import hmac
from datetime import UTC, datetime

# Unix seconds up to year 9999 fit in 12 digits; anything longer is not a real timestamp.
_MAX_TIMESTAMP_DIGITS = 12


def _as_bytes(value: str | bytes) -> bytes:
    if isinstance(value, bytes):
        return value
    return value.encode("utf-8", "surrogatepass")


def constant_time_equal(supplied: str | bytes, expected: str | bytes) -> bool:
    """Compare two secrets or signatures in constant time without raising on any input."""
    return hmac.compare_digest(_as_bytes(supplied), _as_bytes(expected))


def parse_signed_timestamp(text: str) -> datetime | None:
    """Parse a signed Unix-seconds header strictly, returning ``None`` when it is invalid.

    Only plain ASCII digits are accepted, so ``"+N"``, ``" N "`` and ``"N_N"`` (all valid
    for ``int()``) are rejected, and values ``datetime`` cannot represent, which raise
    ``OverflowError`` or ``OSError`` depending on the platform, never escape as a 500.
    """
    if not text or len(text) > _MAX_TIMESTAMP_DIGITS or not (text.isascii() and text.isdigit()):
        return None
    try:
        return datetime.fromtimestamp(int(text), tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None
