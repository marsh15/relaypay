from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Validated process configuration; secret values stay wrapped and out of repr/logs."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
    )

    APP_ENV: Literal["development", "test", "production"] = "development"
    LOG_LEVEL: str = "INFO"
    PUBLIC_BASE_URL: str = "http://localhost:8000"
    RELAYPAY_DATABASE_URL: SecretStr
    RELAYPAY_MIGRATION_DATABASE_URL: SecretStr | None = None
    PROVIDER_DATABASE_URL: SecretStr
    PROVIDER_MIGRATION_DATABASE_URL: SecretStr | None = None
    BANK_DATABASE_URL: SecretStr = SecretStr(
        "postgresql+psycopg://bank_app:bank_app_dev@localhost:55432/bank"
    )
    BANK_MIGRATION_DATABASE_URL: SecretStr | None = None
    RECEIVER_DATABASE_URL: SecretStr
    REDPANDA_BROKERS: str = "localhost:19092"
    SESSION_COOKIE_NAME: str = "relaypay_session"
    SESSION_SECRET: SecretStr = Field(min_length=32)
    CSRF_SECRET: SecretStr = Field(min_length=32)
    API_KEY_PEPPER: SecretStr = Field(min_length=32)
    IDEMPOTENCY_KEY_PEPPER: SecretStr = Field(min_length=16)
    WEBHOOK_SECRET_ENCRYPTION_KEY: SecretStr
    PROVIDER_BASE_URL: str = "http://localhost:8001"
    PROVIDER_ACCOUNT_ID: str = "acct_relaypay_demo"
    PROVIDER_SIGNING_SECRET: SecretStr = Field(min_length=16)
    PROVIDER_CONTROL_SECRET: SecretStr = Field(min_length=16)
    # Signs the provider's webhook envelopes; separate from PROVIDER_SIGNING_SECRET, which signs
    # API responses, as real PSPs do (M17).
    PROVIDER_WEBHOOK_SECRET: SecretStr = Field(
        default=SecretStr("dev-provider-webhook-secret-change-me"), min_length=16
    )
    PSP_WEBHOOK_REPLAY_SECONDS: int = Field(default=300, ge=30)
    # Import the previous UTC day's provider statement, scoped by each effect's known owner.
    AUTO_STATEMENT_IMPORT_ENABLED: bool = False
    # Per API key GCRA limit; an api_keys row may override both. Fails open if Postgres errors.
    API_RATE_LIMIT_ENABLED: bool = True
    API_RATE_LIMIT_RPS: int = Field(default=100, ge=1)
    API_RATE_LIMIT_BURST: int = Field(default=200, ge=1)
    # Where the provider simulator pushes its signed webhooks; unset disables the push.
    PROVIDER_WEBHOOK_URL: str | None = None
    PROVIDER_WEBHOOK_PUSH_SECONDS: float = Field(default=0.5, gt=0)
    BANK_BASE_URL: str = "http://localhost:8003"
    BANK_ACCOUNT_ID: str = "bank_relaypay_demo"
    BANK_SIGNING_SECRET: SecretStr = SecretStr("dev-bank-signing-secret-change-me")
    BANK_CONTROL_SECRET: SecretStr = SecretStr("dev-bank-control-secret-change-me")
    COMMERCE_DATABASE_URL: SecretStr = SecretStr(
        "postgresql+psycopg://commerce_app:commerce_app_dev@localhost:55432/commerce"
    )
    COMMERCE_MIGRATION_DATABASE_URL: SecretStr | None = None
    COMMERCE_BASE_URL: str = "http://localhost:8004"
    COMMERCE_ACCOUNT_ID: str = "commerce_relaypay_demo"
    COMMERCE_CONTROL_SECRET: SecretStr = SecretStr("dev-commerce-control-secret-change-me")
    CONNECTOR_CREDENTIAL_ENCRYPTION_KEY: SecretStr = SecretStr(
        "dev-connector-credential-encryption-key"
    )
    DISPUTE_PACKAGE_SIGNING_SECRET: SecretStr = SecretStr(
        "dev-dispute-package-signing-secret-change-me"
    )
    DISPUTE_NETWORK_BASE_URL: str = "http://localhost:8005"
    RECOVERY_NETWORK_BASE_URL: str = "http://localhost:8006"
    RISK_SITE_BASE_URL: str = "http://localhost:8007"
    INBOUND_WEBHOOK_REPLAY_SECONDS: int = 300
    # F4 (ADR-011): a signed provider/bank "not found" this long after the recorded send is proof
    # the effect never happened, so the operation fails instead of waiting for review.
    PROVIDER_NOT_FOUND_GRACE_SECONDS: int = Field(default=600, ge=0)
    # How long a pending authorization that waits for the customer (UPI collect) may stay pending
    # before it goes to review as PENDING_DEADLINE_EXCEEDED.
    PROVIDER_PENDING_DEADLINE_SECONDS: int = Field(default=900, ge=1)
    # How long a succeeded authorization holds funds before it expires uncaptured (M16).
    AUTH_HOLD_SECONDS: int = Field(default=604_800, ge=60)
    RECEIVER_BASE_URL: str = "http://localhost:8002"
    RECEIVER_WEBHOOK_SECRET: SecretStr = Field(min_length=16)
    OBSERVABILITY_ENABLED: bool = False
    OTEL_EXPORTER_OTLP_ENDPOINT: str = "http://otel-collector:4318"
    PROMETHEUS_WORKER_PORT: int = Field(default=9100, ge=1024, le=65_535)
    REQUEST_LOG_RETENTION: int = Field(default=10_000, ge=100, le=1_000_000)
    EDGE_ORIGIN_SIGNATURE_REQUIRED: bool = False
    EDGE_ORIGIN_SIGNING_SECRET: SecretStr = SecretStr("dev-edge-origin-signing-secret-change-me")
    EDGE_ORIGIN_REPLAY_SECONDS: int = Field(default=300, ge=30, le=900)

    @model_validator(mode="after")
    def require_https_in_production(self) -> Self:
        if self.APP_ENV == "production" and not self.PUBLIC_BASE_URL.startswith("https://"):
            raise ValueError("PUBLIC_BASE_URL must use HTTPS in production")
        if (
            self.EDGE_ORIGIN_SIGNATURE_REQUIRED
            and self.EDGE_ORIGIN_SIGNING_SECRET.get_secret_value()
            == "dev-edge-origin-signing-secret-change-me"
        ):
            raise ValueError("EDGE_ORIGIN_SIGNING_SECRET must be replaced when enforcement is on")
        if self.APP_ENV == "production":
            self._reject_unreplaced_secrets()
            dev_default_secrets = {
                "PROVIDER_SIGNING_SECRET": "dev-provider-signing-secret-change-me",
                "PROVIDER_CONTROL_SECRET": "dev-provider-control-secret-change-me",
                "PROVIDER_WEBHOOK_SECRET": "dev-provider-webhook-secret-change-me",
                "BANK_SIGNING_SECRET": "dev-bank-signing-secret-change-me",
                "BANK_CONTROL_SECRET": "dev-bank-control-secret-change-me",
                "COMMERCE_CONTROL_SECRET": "dev-commerce-control-secret-change-me",
                "CONNECTOR_CREDENTIAL_ENCRYPTION_KEY": "dev-connector-credential-encryption-key",
                "DISPUTE_PACKAGE_SIGNING_SECRET": "dev-dispute-package-signing-secret-change-me",
                "RECEIVER_WEBHOOK_SECRET": "dev-receiver-secret-change-me",
            }
            for field, dev_value in dev_default_secrets.items():
                if getattr(self, field).get_secret_value() == dev_value:
                    raise ValueError(f"{field} must be replaced in production")
        return self

    def _reject_unreplaced_secrets(self) -> None:
        """Refuse development values and unedited .env.production.example placeholders."""

        for field in _PRODUCTION_SECRET_FIELDS:
            value = getattr(self, field).get_secret_value()
            if value.startswith(("dev-", "dev_", "GENERATE_")):
                raise ValueError(f"{field} must be replaced in production")
            if len(value) < _PRODUCTION_SECRET_MIN_LENGTH:
                raise ValueError(
                    f"{field} must be at least {_PRODUCTION_SECRET_MIN_LENGTH} characters"
                    " in production"
                )


# Every signing, encryption and pepper secret; database URLs carry their own credentials.
_PRODUCTION_SECRET_FIELDS = (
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
    "EDGE_ORIGIN_SIGNING_SECRET",
)
_PRODUCTION_SECRET_MIN_LENGTH = 16


@lru_cache
def get_settings() -> Settings:
    return Settings()
