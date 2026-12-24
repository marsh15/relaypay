import hashlib
import hmac
import json
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from relaypay.body_limit import DEFAULT_MAX_BODY_BYTES
from relaypay.config import Settings
from relaypay.database import build_engine, build_session_factory
from relaypay.mock_provider.models import (
    ProviderAccount,
    ProviderEffect,
    ProviderStatementExport,
    ProviderStatementItem,
)
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from apps.provider.main import create_app

pytestmark = pytest.mark.integration


@pytest.fixture
def settings() -> Settings:
    return Settings(
        APP_ENV="test",
        RELAYPAY_DATABASE_URL="postgresql+psycopg://relaypay_app:relaypay_app_dev@localhost:55432/relaypay",
        PROVIDER_DATABASE_URL="postgresql+psycopg://provider_app:provider_app_dev@localhost:55432/provider",
        RECEIVER_DATABASE_URL="postgresql+psycopg://receiver_app:receiver_app_dev@localhost:55432/relaypay",
        SESSION_SECRET="mock-provider-session-secret-at-least-32-bytes",
        CSRF_SECRET="mock-provider-csrf-secret-at-least-32-bytes",
        API_KEY_PEPPER="mock-provider-api-key-pepper-at-least-32-bytes",
        IDEMPOTENCY_KEY_PEPPER="mock-provider-idempotency",
        WEBHOOK_SECRET_ENCRYPTION_KEY="unused-in-provider-tests",
        PROVIDER_ACCOUNT_ID=f"acct_test_{uuid.uuid4().hex}",
        PROVIDER_SIGNING_SECRET="provider-signing-secret-for-tests",
        PROVIDER_CONTROL_SECRET="provider-control-secret-for-tests",
        RECEIVER_WEBHOOK_SECRET="receiver-webhook-test",
    )


@pytest.fixture
def provider_account(settings: Settings) -> str:
    engine = build_engine(
        settings.PROVIDER_DATABASE_URL.get_secret_value(), application_name="provider-test-seed"
    )
    factory = build_session_factory(engine)
    with factory() as session, session.begin():
        session.add(
            ProviderAccount(
                public_id=settings.PROVIDER_ACCOUNT_ID,
                name="Provider integration account",
                signing_secret_digest=hashlib.sha256(
                    settings.PROVIDER_SIGNING_SECRET.get_secret_value().encode("utf-8")
                ).digest(),
            )
        )
    engine.dispose()
    return settings.PROVIDER_ACCOUNT_ID


@pytest.fixture
def client(settings: Settings, provider_account: str) -> Iterator[TestClient]:
    del provider_account
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def _command(account_id: str, stable_key: str) -> dict[str, object]:
    return {
        "accountId": account_id,
        "stableKey": stable_key,
        "operationKind": "CAPTURE",
        "reference": f"cap_{uuid.uuid4().hex}",
        "amount": 100_000,
        "currency": "INR",
    }


def test_stable_provider_key_creates_one_effect_and_rejects_contradiction(
    client: TestClient, settings: Settings, provider_account: str
) -> None:
    stable_key = f"capture:pay_{uuid.uuid4().hex}"
    command = _command(provider_account, stable_key)
    first = client.post("/v1/effects", json=command)
    replay = client.post("/v1/effects", json=command)
    assert first.status_code == replay.status_code == 200
    assert first.content == replay.content
    expected_signature = hmac.new(
        settings.PROVIDER_SIGNING_SECRET.get_secret_value().encode("utf-8"),
        first.content,
        hashlib.sha256,
    ).hexdigest()
    assert first.headers["X-Provider-Signature"] == expected_signature

    contradictory = dict(command)
    contradictory["amount"] = 100_001
    conflict = client.post("/v1/effects", json=contradictory)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "PROVIDER_KEY_CONFLICT"

    engine = build_engine(
        settings.PROVIDER_DATABASE_URL.get_secret_value(), application_name="provider-count-test"
    )
    factory = build_session_factory(engine)
    with factory() as session, session.begin():
        assert (
            session.scalar(
                select(func.count())
                .select_from(ProviderEffect)
                .where(ProviderEffect.stable_key == stable_key)
            )
            == 1
        )
    engine.dispose()


def test_lost_response_still_persists_one_lookupable_effect(
    client: TestClient, settings: Settings, provider_account: str
) -> None:
    stable_key = f"capture:pay_{uuid.uuid4().hex}"
    configured = client.post(
        "/control/faults",
        headers={"X-Provider-Control": settings.PROVIDER_CONTROL_SECRET.get_secret_value()},
        json={
            "accountId": provider_account,
            "stableKey": stable_key,
            "faultType": "LOSE_RESPONSE",
        },
    )
    assert configured.status_code == 204

    mutation = client.post("/v1/effects", json=_command(provider_account, stable_key))
    assert mutation.status_code == 599
    assert mutation.content == b""

    lookup = client.get(f"/v1/effects/{stable_key}", params={"account_id": provider_account})
    assert lookup.status_code == 200


def test_slow_provider_fault_is_bounded_and_commits_effect_before_response(
    client: TestClient, settings: Settings, provider_account: str
) -> None:
    stable_key = f"slow:pay_{uuid.uuid4().hex}"
    configured = client.post(
        "/control/faults",
        json={
            "accountId": provider_account,
            "stableKey": stable_key,
            "faultType": "SLOW_RESPONSE",
        },
        headers={"X-Provider-Control": settings.PROVIDER_CONTROL_SECRET.get_secret_value()},
    )
    assert configured.status_code == 204
    started = time.perf_counter()
    response = client.post("/v1/effects", json=_command(provider_account, stable_key))
    elapsed = time.perf_counter() - started
    assert response.status_code == 200
    assert 2.9 <= elapsed < 5
    lookup = client.get(
        f"/v1/effects/{stable_key}",
        params={"account_id": provider_account},
    )
    assert lookup.status_code == 200

    assert lookup.json()["outcome"] == "SUCCEEDED"
    assert "X-Provider-Signature" in lookup.headers


def test_provider_validation_does_not_echo_unknown_input(
    client: TestClient, provider_account: str
) -> None:
    marker = "provider-sensitive-marker"
    command = _command(provider_account, f"capture:pay_{uuid.uuid4().hex}")
    command["unknown"] = marker
    response = client.post("/v1/effects", json=command)
    assert response.status_code == 422
    assert marker not in response.text


def test_statement_export_is_an_immutable_idempotent_snapshot(
    client: TestClient, settings: Settings, provider_account: str
) -> None:
    stable_key = f"capture:pay_{uuid.uuid4().hex}"
    effect = client.post("/v1/effects", json=_command(provider_account, stable_key))
    assert effect.status_code == 200

    source_reference = f"daily_{uuid.uuid4().hex}"
    now = datetime.now(UTC)
    request = {
        "accountId": provider_account,
        "sourceReference": source_reference,
        "periodStart": (now - timedelta(days=1)).isoformat(),
        "periodEnd": (now + timedelta(days=1)).isoformat(),
    }
    headers = {"X-Provider-Control": settings.PROVIDER_CONTROL_SECRET.get_secret_value()}
    first = client.post("/control/statements", headers=headers, json=request)
    replay = client.post("/control/statements", headers=headers, json=request)

    assert first.status_code == replay.status_code == 200
    assert first.content == replay.content
    assert first.headers["X-Statement-Id"] == replay.headers["X-Statement-Id"]
    assert first.headers["X-Statement-SHA256"] == hashlib.sha256(first.content).hexdigest()
    document = json.loads(first.content)
    exported = next(item for item in document["items"] if item["stableKey"] == stable_key)
    assert exported == {
        "amount": 100_000,
        "currency": "INR",
        "occurredAt": exported["occurredAt"],
        "operationKind": "CAPTURE",
        "providerItemId": effect.json()["effectId"],
        "stableKey": stable_key,
        "status": "SUCCEEDED",
    }

    engine = build_engine(
        settings.PROVIDER_DATABASE_URL.get_secret_value(), application_name="statement-proof-test"
    )
    factory = build_session_factory(engine)
    with factory() as session, session.begin():
        export_count = session.scalar(
            select(func.count())
            .select_from(ProviderStatementExport)
            .where(ProviderStatementExport.source_reference == source_reference)
        )
        item_count = session.scalar(
            select(func.count())
            .select_from(ProviderStatementItem)
            .join(
                ProviderStatementExport,
                ProviderStatementExport.id == ProviderStatementItem.statement_export_id,
            )
            .where(ProviderStatementExport.source_reference == source_reference)
        )
        assert export_count == 1
        assert item_count == int(first.headers["X-Statement-Item-Count"])

    with pytest.raises(DBAPIError), factory() as session, session.begin():
        session.execute(
            text(
                "UPDATE provider_statement_exports SET source_reference = :replacement "
                "WHERE source_reference = :source"
            ),
            {"replacement": f"changed_{uuid.uuid4().hex}", "source": source_reference},
        )
    engine.dispose()


def test_statement_export_requires_control_authentication(
    client: TestClient, provider_account: str
) -> None:
    now = datetime.now(UTC)
    response = client.post(
        "/control/statements",
        json={
            "accountId": provider_account,
            "sourceReference": f"unauthorized_{uuid.uuid4().hex}",
            "periodStart": (now - timedelta(days=1)).isoformat(),
            "periodEnd": now.isoformat(),
        },
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"


def test_concurrent_statement_exports_replay_the_same_snapshot(
    client: TestClient, provider_account: str, settings: Settings
) -> None:
    now = datetime.now(UTC)
    payload = {
        "accountId": provider_account,
        "sourceReference": "concurrent-daily-export",
        "periodStart": (now - timedelta(days=1)).isoformat(),
        "periodEnd": now.isoformat(),
    }
    headers = {"X-Provider-Control": settings.PROVIDER_CONTROL_SECRET.get_secret_value()}
    ready = Barrier(6, timeout=10)

    def export(_: int) -> tuple[int, str, bytes]:
        ready.wait()
        response = client.post("/control/statements", headers=headers, json=payload)
        return response.status_code, response.headers.get("X-Statement-Id", ""), response.content

    with ThreadPoolExecutor(max_workers=6) as pool:
        first, *replays = list(pool.map(export, range(6)))
    assert first[0] == 200 and first[1]
    assert replays == [first] * 5


def test_amounts_beyond_the_stored_columns_are_refused(
    client: TestClient, settings: Settings, provider_account: str
) -> None:
    largest = 2**63 - 1
    command = _command(provider_account, f"capture:pay_{uuid.uuid4().hex}")
    refused = client.post("/v1/effects", json={**command, "amount": largest + 1})
    accepted = client.post("/v1/effects", json={**command, "amount": largest})
    fixed = client.post(
        "/control/fee-terms",
        headers={"X-Provider-Control": settings.PROVIDER_CONTROL_SECRET.get_secret_value()},
        json={"accountId": provider_account, "mdrBps": 0, "fixedPaise": 2**31, "gstBps": 0},
    )
    assert refused.status_code == 422, refused.text
    assert accepted.status_code == 200 and accepted.json()["amount"] == largest
    assert fixed.status_code == 422, fixed.text


def test_an_oversized_request_body_is_refused(client: TestClient) -> None:
    response = client.post("/v1/effects", content=b" " * (DEFAULT_MAX_BODY_BYTES + 1))
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "REQUEST_BODY_TOO_LARGE"
