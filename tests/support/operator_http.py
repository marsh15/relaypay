"""Signed-in console sessions against the real admin API."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache

from fastapi.testclient import TestClient
from relaypay.config import Settings
from relaypay.identity.models import OrganisationMembership, User
from relaypay.identity.security import hash_password
from sqlalchemy.orm import Session, sessionmaker

from apps.api.main import create_app
from tests.support.db import provider_database_url, relaypay_database_url
from tests.support.fake_provider import ACCOUNT_ID, SIGNING_SECRET, FakeProvider
from tests.support.world import World, _api_key_pepper

PASSWORD = "Synthetic-Operator-Password!"


@cache
def _password_hash() -> str:
    return hash_password(PASSWORD)


def api_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "APP_ENV": "test",
        "LOG_LEVEL": "WARNING",  # a failing test should show its failure, not every request
        "RELAYPAY_DATABASE_URL": relaypay_database_url(),
        "PROVIDER_DATABASE_URL": provider_database_url(),
        "RECEIVER_DATABASE_URL": relaypay_database_url(),
        "SESSION_SECRET": "operator-session-secret-at-least-32-bytes",
        "CSRF_SECRET": "operator-csrf-secret-at-least-32-bytes-long",
        "API_KEY_PEPPER": _api_key_pepper(),
        "IDEMPOTENCY_KEY_PEPPER": "operator-idempotency-pepper",
        "WEBHOOK_SECRET_ENCRYPTION_KEY": "unused-in-operator-tests",
        "PROVIDER_ACCOUNT_ID": ACCOUNT_ID,
        "PROVIDER_SIGNING_SECRET": SIGNING_SECRET,
        "PROVIDER_CONTROL_SECRET": "operator-provider-control",
        "RECEIVER_WEBHOOK_SECRET": "operator-receiver-webhook",
    }
    return Settings(**{**values, **overrides})  # type: ignore[arg-type]


def console_user(factory: sessionmaker[Session], world: World, *, role: str) -> str:
    """Add an active member to the world's organisation; returns the sign-in email."""
    email = f"{role.lower()}-{uuid.uuid4().hex}@example.test"
    with factory() as session, session.begin():
        user = User(
            email_normalized=email,
            display_name=role,
            password_hash=_password_hash(),
            status="ACTIVE",
        )
        session.add(user)
        session.flush()
        session.add(
            OrganisationMembership(
                organisation_id=world.organisation_id, user_id=user.id, role=role, status="ACTIVE"
            )
        )
    return email


@contextmanager
def admin_client(email: str, **settings: object) -> Iterator[TestClient]:
    """A client signed in as ``email``, sending the CSRF token on every request."""
    app = create_app(api_settings(**settings), provider_transport=FakeProvider())
    with TestClient(app) as client:
        login = client.post("/api/session/login", json={"email": email, "password": PASSWORD})
        assert login.status_code == 200, login.text
        client.headers["X-CSRF-Token"] = login.json()["csrfToken"]
        yield client
