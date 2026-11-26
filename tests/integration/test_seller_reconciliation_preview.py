import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from relaypay.config import Settings
from relaypay.identity.models import User
from relaypay.observability.models import RequestLog
from relaypay.reconciliation.models import ReconciliationRun, StatementImport
from sqlalchemy import func, select

from apps.api.main import create_app
from apps.api.routes.seller_reconciliation import MAX_UPLOAD_BYTES, PREVIEW_PATH
from tests.support.db import relaypay_database_url, relaypay_factory
from tests.support.world import build_world

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples" / "reconcile"


@pytest.mark.integration
def test_preview_requires_session_and_csrf_and_leaves_no_database_records() -> None:
    settings = Settings(
        _env_file=ROOT / ".env.example",
        APP_ENV="test",
        RELAYPAY_DATABASE_URL=relaypay_database_url(),
    )
    files = {
        "settlement": ("settlement.csv", (EXAMPLES / "settlement.csv").read_bytes()),
        "orders": ("orders.csv", (EXAMPLES / "orders.csv").read_bytes()),
        "mapping": ("mapping.json", (EXAMPLES / "mapping.example.json").read_bytes()),
    }
    with relaypay_factory("seller-reconciliation-tests") as factory:
        world = build_world(factory, label="seller-reconciliation-preview")

        def counts() -> tuple[int | None, ...]:
            with factory() as session, session.begin():
                return tuple(
                    session.scalar(
                        select(func.count())
                        .select_from(model)
                        .where(model.organisation_id == world.organisation_id)
                    )
                    for model in (StatementImport, ReconciliationRun, RequestLog)
                )

        with factory() as session, session.begin():
            user = session.get(User, world.admin_principal.user_id)
            assert user is not None
            email = user.email_normalized

        with TestClient(create_app(settings)) as client:
            assert client.post(PREVIEW_PATH, files=files).status_code == 401
            login = client.post(
                "/api/session/login",
                json={"email": email, "password": "Synthetic-World-Admin-Password!"},
            )
            assert login.status_code == 200, login.text
            before = counts()
            rejected = client.post(PREVIEW_PATH, files=files)
            assert rejected.status_code == 403
            assert rejected.json()["error"]["code"] == "CSRF_INVALID"

            headers = {"X-CSRF-Token": login.json()["csrfToken"]}
            malformed = client.post(
                PREVIEW_PATH, headers=headers, files={**files, "orders": ("invalid.csv", b"\xff")}
            )
            assert malformed.status_code == 422
            assert malformed.json()["error"]["code"] == "INVALID_RECONCILIATION_INPUT"

            too_large = client.post(
                PREVIEW_PATH,
                headers=headers,
                files={**files, "orders": ("large.csv", b"a" * MAX_UPLOAD_BYTES)},
            )
            assert too_large.status_code == 413
            assert too_large.json()["error"]["details"] == {"maxBytes": MAX_UPLOAD_BYTES}

            response = client.post(PREVIEW_PATH, headers=headers, files=files)
            assert response.status_code == 200, response.text
            assert response.headers["Cache-Control"] == "no-store"
            result = response.json()
            assert result["total"] == 9
            assert [
                [row["exception"], row["reference"], row["side"]] for row in result["findings"]
            ] == json.loads((EXAMPLES / "expected_findings.json").read_bytes())
            assert result["findings"][0]["expected_paise"] == "10000"
            assert counts() == before
