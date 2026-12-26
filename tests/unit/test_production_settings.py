"""Production settings refuse development secrets and unedited example placeholders."""

import secrets

import pytest
from pydantic import ValidationError
from relaypay.config import Settings

SECRET_FIELDS = (
    "SESSION_SECRET",
    "CSRF_SECRET",
    "API_KEY_PEPPER",
    "IDEMPOTENCY_KEY_PEPPER",
    "WEBHOOK_SECRET_ENCRYPTION_KEY",
    "PROVIDER_SIGNING_SECRET",
    "PROVIDER_CONTROL_SECRET",
    "PROVIDER_WEBHOOK_SECRET",
    "BANK_SIGNING_SECRET",
    "BANK_CONTROL_SECRET",
    "COMMERCE_CONTROL_SECRET",
    "CONNECTOR_CREDENTIAL_ENCRYPTION_KEY",
    "DISPUTE_PACKAGE_SIGNING_SECRET",
    "RECEIVER_WEBHOOK_SECRET",
)


def _production(**overrides: str) -> Settings:
    values: dict[str, str] = {
        "APP_ENV": "production",
        "PUBLIC_BASE_URL": "https://relaypay.example",
        "RELAYPAY_DATABASE_URL": "postgresql+psycopg://app:pw@db:5432/relaypay",
        "PROVIDER_DATABASE_URL": "postgresql+psycopg://app:pw@db:5432/provider",
        "RECEIVER_DATABASE_URL": "postgresql+psycopg://app:pw@db:5432/relaypay",
    }
    values.update({field: secrets.token_urlsafe(32) for field in SECRET_FIELDS})
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def test_production_accepts_generated_secrets() -> None:
    assert _production().APP_ENV == "production"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("SESSION_SECRET", "dev-session-secret-change-me-32-bytes"),
        ("CSRF_SECRET", "dev-csrf-secret-change-me-32-bytes"),
        ("API_KEY_PEPPER", "dev-api-key-pepper-change-me-32-bytes"),
        ("IDEMPOTENCY_KEY_PEPPER", "dev-idempotency-pepper-change-me"),
        ("WEBHOOK_SECRET_ENCRYPTION_KEY", "dev-only-generate-a-fernet-key"),
        ("SESSION_SECRET", "GENERATE_AT_LEAST_32_RANDOM_CHARACTERS"),
        ("WEBHOOK_SECRET_ENCRYPTION_KEY", "GENERATE_A_LONG_RANDOM_VALUE"),
        ("CONNECTOR_CREDENTIAL_ENCRYPTION_KEY", "k"),
    ],
)
def test_production_refuses_unreplaced_secrets(field: str, value: str) -> None:
    with pytest.raises(ValidationError, match=field):
        _production(**{field: value})


def test_the_edge_secret_matters_only_when_edge_signatures_are_enforced() -> None:
    assert not _production().EDGE_ORIGIN_SIGNATURE_REQUIRED
    for weak in ("dev-edge-origin-signing-secret-change-me", "short"):
        with pytest.raises(ValidationError, match="EDGE_ORIGIN_SIGNING_SECRET"):
            _production(EDGE_ORIGIN_SIGNATURE_REQUIRED="true", EDGE_ORIGIN_SIGNING_SECRET=weak)


def test_development_keeps_its_example_secrets() -> None:
    settings = _production(
        APP_ENV="development",
        SESSION_SECRET="dev-session-secret-change-me-32-bytes",
        WEBHOOK_SECRET_ENCRYPTION_KEY="dev-only-generate-a-fernet-key",
    )
    assert settings.APP_ENV == "development"


def test_a_rejected_secret_is_not_printed() -> None:
    """The error ends up in the container log, again at every restart."""
    with pytest.raises(ValidationError) as refused:
        _production(SESSION_SECRET="too-short-but-real")
    assert "SESSION_SECRET" in str(refused.value)
    assert "too-short-but-real" not in str(refused.value)
