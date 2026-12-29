"""Settings and signed headers for the boundary that only accepts requests from the edge."""

import hashlib
import time

from relaypay.config import Settings
from relaypay.edge.origin import sign_origin_request

_SECRET = "edge-test-secret"


def edge_settings() -> Settings:
    return Settings(
        RELAYPAY_DATABASE_URL="postgresql://unused",
        PROVIDER_DATABASE_URL="postgresql://unused",
        RECEIVER_DATABASE_URL="postgresql://unused",
        SESSION_SECRET="s" * 32,
        CSRF_SECRET="c" * 32,
        API_KEY_PEPPER="a" * 32,
        IDEMPOTENCY_KEY_PEPPER="i" * 32,
        WEBHOOK_SECRET_ENCRYPTION_KEY="unused",
        PROVIDER_SIGNING_SECRET="p" * 16,
        PROVIDER_CONTROL_SECRET="q" * 16,
        RECEIVER_WEBHOOK_SECRET="r" * 16,
        EDGE_ORIGIN_SIGNATURE_REQUIRED=True,
        EDGE_ORIGIN_SIGNING_SECRET=_SECRET,
    )


def signed_edge_headers(target: str, body: bytes = b"{}") -> dict[str, str]:
    values = {
        "timestamp": str(int(time.time())),
        "nonce": "1" * 32,
        "body_sha256": hashlib.sha256(body).hexdigest(),
        "traceparent": "00-" + "2" * 32 + "-" + "3" * 16 + "-01",
    }
    return {
        "x-relaypay-edge-key-id": "v1",
        "x-relaypay-edge-timestamp": values["timestamp"],
        "x-relaypay-edge-nonce": values["nonce"],
        "x-relaypay-edge-body-sha256": values["body_sha256"],
        "x-relaypay-edge-signature": sign_origin_request(
            secret=_SECRET, method="POST", target=target, **values
        ),
        "traceparent": values["traceparent"],
    }
