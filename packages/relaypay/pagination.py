import base64
import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Select, literal, tuple_
from sqlalchemy.orm import Session

from relaypay.errors import RelayPayError
from relaypay.idempotency import canonical_json_bytes
from relaypay.signatures import constant_time_equal


@dataclass(frozen=True, slots=True)
class CursorPosition:
    created_at: datetime
    identifier: str


def derive_cursor_secret(pepper: str) -> str:
    """Domain-separate cursor MAC keys from the API-key pepper.

    Cursor signatures and API-key digests then never share an HMAC key, so a
    leaked cursor signature reveals nothing about (and cannot be replayed as)
    any other pepper-derived secret.
    """

    return hmac.new(
        pepper.encode("utf-8"), b"relaypay:pagination-cursor:v1", hashlib.sha256
    ).hexdigest()


def filter_fingerprint(filters: dict[str, object]) -> str:
    return hashlib.sha256(canonical_json_bytes(filters)).hexdigest()


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def invalid_cursor() -> RelayPayError:
    return RelayPayError(
        code="INVALID_CURSOR",
        message="The pagination cursor is invalid or incompatible with these filters",
        http_status=400,
    )


def encode_cursor(
    position: CursorPosition,
    *,
    filters: dict[str, object],
    secret: str,
) -> str:
    payload = canonical_json_bytes(
        {
            "v": 1,
            "createdAt": position.created_at.isoformat(),
            "id": position.identifier,
            "filters": filter_fingerprint(filters),
        }
    )
    signature = hmac.digest(secret.encode(), payload, "sha256")
    return f"{_b64encode(payload)}.{_b64encode(signature)}"


def decode_cursor(
    token: str,
    *,
    filters: dict[str, object],
    secret: str,
) -> CursorPosition:
    try:
        payload_token, signature_token = token.split(".", 1)
        payload = _b64decode(payload_token)
        signature = _b64decode(signature_token)
        expected = hmac.digest(secret.encode(), payload, "sha256")
        if not constant_time_equal(signature, expected):
            raise invalid_cursor()
        document: Any = json.loads(payload)
        if (
            not isinstance(document, dict)
            or document.get("v") != 1
            or document.get("filters") != filter_fingerprint(filters)
            or not isinstance(document.get("createdAt"), str)
            or not isinstance(document.get("id"), str)
        ):
            raise invalid_cursor()
        return CursorPosition(
            created_at=datetime.fromisoformat(document["createdAt"]),
            identifier=document["id"],
        )
    except RelayPayError:
        raise
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as error:
        raise invalid_cursor() from error


def newest_page[Row](
    session: Session,
    statement: Select[tuple[Row]],
    model: type[Any],
    *,
    limit: int,
    after: str | None,
    filters: dict[str, object],
    secret: str,
) -> tuple[list[Row], str | None]:
    """One page of ``model`` rows, newest first, and the cursor of the next page if there is one."""
    if after is not None:
        position = decode_cursor(after, filters=filters, secret=secret)
        try:
            identifier = uuid.UUID(position.identifier)
        except ValueError as error:
            raise invalid_cursor() from error
        statement = statement.where(
            tuple_(model.created_at, model.id)
            < tuple_(literal(position.created_at), literal(identifier))
        )
    rows: list[Any] = list(
        session.scalars(
            statement.order_by(model.created_at.desc(), model.id.desc()).limit(limit + 1)
        )
    )
    page = rows[:limit]
    if len(rows) <= limit:
        return page, None
    last = CursorPosition(page[-1].created_at, str(page[-1].id))
    return page, encode_cursor(last, filters=filters, secret=secret)
