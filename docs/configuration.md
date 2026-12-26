# Configuration

RelayPay is configured entirely through environment variables. `packages/relaypay/config.py`
(`Settings`, pydantic-settings) reads them from the process environment and, for host-run code,
from `.env`. Unknown variables are ignored. Copy `.env.example` to `.env` for local use and
`.env.production.example` to `.env.production` for the production overlay; both contain
placeholders only. Never commit the filled-in files.

Containers do **not** read `.env` (`.dockerignore` excludes it, and no service uses `env_file`).
They receive only the variables named in `compose.yaml`: the shared `x-app-environment` block plus a
few per service (database URLs, `FORWARDED_ALLOW_IPS`, `INTERNAL_API_BASE_URL`, the Caddy domain).
Values come from the Compose project environment, so a variable that `compose.yaml` does not name
cannot be set for containers without editing it.

## Settings

"Secret" means the value is a credential or key. Required settings have no default and make the
process fail at start-up when absent.

### General

| Variable | Default | Purpose |
| --- | --- | --- |
| `APP_ENV` | `development` | `development`, `test`, or `production`. Production requires an HTTPS `PUBLIC_BASE_URL`, sets `Secure` on the session cookie, and rejects development or placeholder values for the secrets listed below |
| `PUBLIC_BASE_URL` | `http://localhost:8000` | Public origin of the deployment. Validated as HTTPS in production |
| `LOG_LEVEL` | `INFO` | Lowest level of the API's and the poller's own log lines: `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`. Libraries log from `WARNING` |
| `SESSION_COOKIE_NAME` | `relaypay_session` | Admin session cookie name |

### Databases

| Variable | Default | Secret | Purpose |
| --- | --- | :---: | --- |
| `RELAYPAY_DATABASE_URL` | required | yes | App connection for the `relaypay` database |
| `RELAYPAY_MIGRATION_DATABASE_URL` | none | yes | Owner connection for Alembic and `make reset`; reset falls back to the app URL |
| `PROVIDER_DATABASE_URL`, `PROVIDER_MIGRATION_DATABASE_URL` | required, none | yes | Provider simulator database |
| `BANK_DATABASE_URL`, `BANK_MIGRATION_DATABASE_URL` | local development DSN, none | yes | Bank simulator database |
| `COMMERCE_DATABASE_URL`, `COMMERCE_MIGRATION_DATABASE_URL` | local development DSN, none | yes | Commerce simulator database |
| `RECEIVER_DATABASE_URL` | required | yes | `receiver_app` connection to the `relaypay` database; also used by the receiver Alembic tree |

Use the `postgresql+psycopg://` scheme. The development DSNs point at `localhost:55432`.

### Credentials and keys

| Variable | Minimum | Purpose |
| --- | --- | --- |
| `SESSION_SECRET` | 32 chars | HMAC key for session token digests |
| `CSRF_SECRET` | 32 chars | HMAC key for CSRF tokens |
| `API_KEY_PEPPER` | 32 chars | Pepper for API key digests; also derives the pagination cursor key |
| `IDEMPOTENCY_KEY_PEPPER` | 16 chars | Pepper for the idempotency key digests of merchant commands, settlement runs, payouts, settlement policies and forecasts, fee schedules and risk annotations. After it changes, an old key counts as new |
| `WEBHOOK_SECRET_ENCRYPTION_KEY` | required | Key material for AES-256-GCM encryption of webhook endpoint secrets (SHA-256 derived, so any string works; it is **not** a Fernet key even though the example value contains the word "fernet") |
| `CONNECTOR_CREDENTIAL_ENCRYPTION_KEY` | dev default | Encrypts connector credentials |
| `DISPUTE_PACKAGE_SIGNING_SECRET` | dev default | Signs dispute packages |

All of these are secrets. Changing a pepper invalidates every stored digest (API keys, idempotency
keys, cursors); rotating an encryption key without re-encrypting makes stored secrets unreadable.

### Counterparty services

| Variable | Default | Secret | Purpose |
| --- | --- | :---: | --- |
| `PROVIDER_BASE_URL`, `PROVIDER_ACCOUNT_ID` | `http://localhost:8001`, `acct_relaypay_demo` | no | Where RelayPay calls the provider and which account it uses |
| `PROVIDER_SIGNING_SECRET` | required, 16+ chars | yes | Verifies provider response signatures |
| `PROVIDER_CONTROL_SECRET` | required, 16+ chars | yes | Authorizes provider `/control/*` calls |
| `PROVIDER_WEBHOOK_SECRET` | default `dev-provider-webhook-secret-change-me`, 16+ chars | yes | Signs the provider simulator's pushed webhooks and verifies inbound PSP webhooks. Separate from `PROVIDER_SIGNING_SECRET`. Production rejects the development default |
| `AUTO_STATEMENT_IMPORT_ENABLED` | `false` | no | Streams a recent UTC day's provider effects and imports them by known owner, one day per hourly run. It imports the previous day, and first catches up any of the last 7 days that an environment with activity missed. Turning it on therefore backfills up to 7 days. Effects whose RelayPay operations predate the statement are included. Rows without a single known owner are excluded. Locally active environments still get a run when a provider transaction is missing |
| `API_RATE_LIMIT_ENABLED` | `true` | no | Per-API-key GCRA limiter on `/api/v1` and `/api/v2`. Fails open if PostgreSQL errors |
| `API_RATE_LIMIT_RPS`, `API_RATE_LIMIT_BURST` | `100`, `200` (each at least 1) | no | Sustained rate and burst for a key with no limits of its own. `api_keys.rate_limit_rps` and `rate_limit_burst` override them per key |
| `PSP_WEBHOOK_REPLAY_SECONDS` | `300`, minimum 30 | no | Replay window for inbound PSP webhooks (`/api/inbound/v1/psp/{provider}`) |
| `PROVIDER_WEBHOOK_URL` | unset | no | Where the provider simulator pushes its webhooks. Unset disables the push. Compose sets it to `http://api:8000/api/inbound/v1/psp/SIMULATOR` for every service, and the production overlay inherits it, so production containers push too. An empty value in the env file still selects that default; turning the push off means removing the line from `compose.yaml` |
| `PROVIDER_WEBHOOK_PUSH_SECONDS` | `0.5`, greater than 0 | no | Interval between push batches |
| `BANK_BASE_URL`, `BANK_ACCOUNT_ID` | `http://localhost:8003`, `bank_relaypay_demo` | no | Bank simulator |
| `BANK_SIGNING_SECRET`, `BANK_CONTROL_SECRET` | dev defaults | yes | Bank response signature and control |
| `COMMERCE_BASE_URL`, `COMMERCE_ACCOUNT_ID` | `http://localhost:8004`, `commerce_relaypay_demo` | no | Commerce simulator |
| `COMMERCE_CONTROL_SECRET` | dev default | yes | Commerce control calls; also the HMAC key for inbound connector events |
| `DISPUTE_NETWORK_BASE_URL` | `http://localhost:8005` | no | Dispute network simulator |
| `RECOVERY_NETWORK_BASE_URL` | `http://localhost:8006` | no | Message and retry simulator |
| `RISK_SITE_BASE_URL` | `http://localhost:8007` | no | Site-snapshot simulator |
| `RECEIVER_BASE_URL` | `http://localhost:8002` | no | The only webhook destination; deliveries go to `{RECEIVER_BASE_URL}/webhooks/relaypay` |
| `RECEIVER_WEBHOOK_SECRET` | required, 16+ chars | yes | Signing secret of the bundled receiver endpoint |
| `INBOUND_WEBHOOK_REPLAY_SECONDS` | `300` | no | Replay window for inbound connector events |
| `PROVIDER_PENDING_DEADLINE_SECONDS` | `900`, at least 1 | no | How long an authorization the provider reports as waiting for the customer (UPI collect, `nextAction`) may stay pending before the operation goes to review as `PENDING_DEADLINE_EXCEEDED`. Its pending lookups do not count toward the five-lookup review limit meanwhile |
| `PROVIDER_NOT_FOUND_GRACE_SECONDS` | `600` | no | Seconds after a recorded send before a signed provider or bank "not found" fails the operation. At least 60, so that no request can still be on its way ([ADR-011](adr/011-signed-not-found-is-proof-of-absence.md)) |
| `AUTH_HOLD_SECONDS` | `604800` | no | How long a succeeded authorization holds funds before an uncaptured payment expires (minimum 60) |
| `REDPANDA_BROKERS` | `127.0.0.1:19092` | no | Outbox publish target (`redpanda:9092` in Compose). Not `localhost`: where that resolves to IPv6 first, the Kafka client fails because Compose publishes the port on IPv4 only |

### Observability and edge

| Variable | Default | Purpose |
| --- | --- | --- |
| `OBSERVABILITY_ENABLED` | `false` | Enables `/metrics` and OpenTelemetry tracing |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://otel-collector:4318` | OTLP/HTTP endpoint |
| `PROMETHEUS_WORKER_PORT` | `9100` | Poller metrics port (1024 to 65535) |
| `REQUEST_LOG_RETENTION` | `10000` | Approximate cap on raw request-log rows (100 to 1,000,000), enforced by probabilistic pruning |
| `EDGE_ORIGIN_SIGNATURE_REQUIRED` | `false` | Require the edge HMAC on `/api/v1*`, `/api/v2*` and `/api/inbound/v1*` |
| `EDGE_ORIGIN_SIGNING_SECRET` | dev default | Secret shared with the Worker's `ORIGIN_SIGNING_SECRET`; used only while enforcement is on. Start-up then rejects the default, and in production any placeholder or a value under 16 characters |
| `EDGE_ORIGIN_REPLAY_SECONDS` | `300` | Timestamp window, 30 to 900 |

## Production validation

With `APP_ENV=production`, start-up fails if `PUBLIC_BASE_URL` is not HTTPS, or if any signing,
encryption or pepper secret (`SESSION_SECRET`, `CSRF_SECRET`, `API_KEY_PEPPER`,
`IDEMPOTENCY_KEY_PEPPER`, `WEBHOOK_SECRET_ENCRYPTION_KEY`, `PROVIDER_SIGNING_SECRET`,
`PROVIDER_CONTROL_SECRET`, `PROVIDER_WEBHOOK_SECRET`, `BANK_SIGNING_SECRET`, `BANK_CONTROL_SECRET`,
`COMMERCE_CONTROL_SECRET`, `CONNECTOR_CREDENTIAL_ENCRYPTION_KEY`, `DISPUTE_PACKAGE_SIGNING_SECRET`,
`RECEIVER_WEBHOOK_SECRET`, and `EDGE_ORIGIN_SIGNING_SECRET` when edge signatures are enforced) still starts with `dev-`, `dev_` or the
`GENERATE_` placeholder from `.env.production.example`, or is shorter than 16 characters.
`compose.production.yaml` also requires every secret with `${VAR:?}`.

## Variables outside `Settings`

| Variable | Used by | Notes |
| --- | --- | --- |
| `API_HOST_PORT`, `CONSOLE_HOST_PORT` | `compose.yaml` | Host ports for the API (default 8000) and console (default 3000) |
| `POSTGRES_HOST_PORT` | `compose.yaml`, `tests/support/db.py` | Host port for PostgreSQL (default 55432). The tests follow it; processes you run on the host still use the addresses in `.env` |
| `POSTGRES_PASSWORD` and `*_DB_PASSWORD` | Compose, `infra/postgres/init` | Passwords for the superuser and the migrator and app roles (`RELAYPAY_`, `PROVIDER_`, `BANK_`, `COMMERCE_`, plus `RECEIVER_APP_`) |
| `CADDY_DOMAIN`, `CADDY_ACME_EMAIL` | Caddy | Required by the production overlay |
| `CADDY_PROXY_SUBNET`, `CADDY_PROXY_IP`, `CADDY_PROXY_IP_RANGE` | Production Compose | Ingress subnet, Caddy address, and the range for other services' dynamic addresses, default `172.29.241.0/24`, `172.29.241.2`, and `172.29.241.128/25`. Keep the Caddy address outside the range. Uvicorn accepts forwarded client addresses only from the configured Caddy address |
| `INTERNAL_API_BASE_URL` | Console | Where server components and the `/backend/*` proxy reach the API (default `http://localhost:8000`; Compose sets `http://api:8000`) |
| `SANDBOX_RESET_CONFIRM`, `ALLOW_SANDBOX_RESET` | `scripts/reset_sandbox.py` | Must be `RESET_SYNTHETIC_RELAYPAY`; production also needs `true` |
| `RELAYPAY_BOOTSTRAP_ADMIN_EMAIL`, `_PASSWORD`, `_NAME` | `scripts/bootstrap_platform_admin.py` | Creates a `PLATFORM_ADMIN` or promotes an active user after verifying their current password |
| `RELAYPAY_DEMO_EMAIL`, `RELAYPAY_DEMO_PASSWORD`, `RELAYPAY_API_BASE_URL` | `scripts/reconciliation_demo.py` | Console-login credentials for the demo |
| `RELAYPAY_TEST_API_KEY`, `RELAYPAY_BASE_URL` | `examples/python` | See the [SDK guide](api/python-sdk.md) |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` | `scripts/compare_live_providers.py` | Release-only comparison; inert without keys; never run in CI |
| `PLAYWRIGHT_BASE_URL`, `PLAYWRIGHT_CHANNEL`, `CI` | Console e2e | |
| `ORIGIN_SIGNING_SECRET` | Edge Worker | Set in `apps/edge/.dev.vars` locally; see [cloudflare-edge](operations/cloudflare-edge.md) |
| `RELAYPAY_CRASH_POINTS`, `RELAYPAY_CRASH_SEED`, `RELAYPAY_CRASH_MODE` | `relaypay.proof.crashpoints`, `compose.chaos.yaml` | Crash injection for chaos runs; inert when `APP_ENV=production` |
| `HYPOTHESIS_PROFILE` | `tests/conftest.py` | Hypothesis profile; default `ci` |
| `PAYOUT_RACE_N` | `tests/integration/test_payout_500_way.py` | Overrides the size of the payout race; an even number of at least 2 |
| `RAZORPAY_TEST_KEY_ID`, `RAZORPAY_TEST_KEY_SECRET`, `CASHFREE_TEST_CLIENT_ID`, `CASHFREE_TEST_CLIENT_SECRET`, `CASHFREE_TEST_ORDER_ID` | `scripts/live_psp_smoke.py` | Optional read-only sandbox checks; skipped without them and in CI |
| `RELAYPAY_SCALE_TRACE` | `scripts/reconcile_scale_proof.py` | Set to trace the SQL statements of the reconciliation scale proof |
| `LOAD_BASE_URL` | `compose.load.yaml`, `loadtest/k6` | API origin the load test calls; default `http://api:8000` |

## Gaps to know about

- Compose does not forward `SESSION_COOKIE_NAME`, `INBOUND_WEBHOOK_REPLAY_SECONDS`,
  `PSP_WEBHOOK_REPLAY_SECONDS`, `PROVIDER_WEBHOOK_PUSH_SECONDS`, `API_RATE_LIMIT_*`, `REQUEST_LOG_RETENTION`,
  `PROMETHEUS_WORKER_PORT`, `AUTH_HOLD_SECONDS`, `PROVIDER_NOT_FOUND_GRACE_SECONDS`,
  `PROVIDER_PENDING_DEADLINE_SECONDS`, or any `EDGE_*` variable to containers. They take effect only for
  processes you run on the host.
- `.env.example` lists the timing settings as comments, because their defaults suit a local stack.
- `.env.production.example` includes `APP_ENV`, `OTEL_EXPORTER_OTLP_ENDPOINT`,
  `PROMETHEUS_WORKER_PORT`, and `REQUEST_LOG_RETENTION`, none of which changes container behavior
  (the overlay fixes `APP_ENV`, and the others are not forwarded). `OBSERVABILITY_ENABLED` does.
