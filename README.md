# RelayPay

RelayPay is a synthetic, INR-only payment orchestration sandbox. It demonstrates how a payment
system can recover when a provider commits a capture and the response is lost. RelayPay records
the send before calling the provider, recovers through a status lookup or verified webhook
evidence, and finalizes the payment, ledger, and merchant event in one PostgreSQL transaction.

[**RelayPay v2.0.0**](docs/releases/v2.0.0.md) includes authorization holds, partial capture,
signed provider evidence, fee and GST accounting, and resumable reconciliation.

[Watch the recovery walkthrough](docs/evidence/assets/relaypay-recovery-2026-10-31.mp4) ·
[Read the engineering case study](docs/blog/never-loses-a-paisa.md) ·
[Inspect the verification results](docs/test-evidence.md)

**Use synthetic data only.** Keep real card, bank, identity, and customer data out of the sandbox.
The default runtime uses local counterparties and deterministic workflow adapters.

[Quick start](#quick-start) · [Architecture](#architecture) · [Capabilities](#capabilities) ·
[Development and testing](#development-and-testing) · [Deployment](#deployment) ·
[Repository layout](#repository-layout)

## Lost-response walkthrough

The Scenario Lab shows the provider lookup, single capture, balanced journal, and acknowledged
merchant webhook from one run.

![Scenario Lab showing the seven verified checks for a recovered capture](docs/evidence/assets/console-scenario-lab-2026-12-25.png)

The payment record ties the lifecycle to the two capture keys and their matching response digests.

![Payment evidence showing the recovered capture and matching response digests](docs/evidence/assets/console-payment-evidence-2026-12-25.png)

## Quick start

Install Docker with Compose v2, then run the following from the repository root.

```bash
cp .env.example .env
docker compose up -d --build --wait
```

Compose starts PostgreSQL and Redpanda, applies all five Alembic trees, seeds two local demo
organisations, and starts the API, console, poller, receiver, and simulators.

1. Open the [local console](http://localhost:3000/login). Use either of the public development
   accounts below.
2. Select **Run lost-response scenario**, then **Inspect payment evidence**. The proof shows one
   provider effect, capture, balanced journal, merchant event, and acknowledged webhook. Both
   capture keys replay identical terminal response bytes.
3. Open **Reconcile** to compare the [sample seller CSVs](examples/reconcile/) with the sample
   mapping. The preview accepts up to 5 MiB of files and 50,000 rows per CSV. It reports complete
   counts and shows up to 100 findings.

| Local administrator | Development password |
| --- | --- |
| `admin@northstar.test` | `RelayPay-Northstar-2026!` |
| `admin@juniper.test` | `RelayPay-Juniper-2026!` |

Compose publishes PostgreSQL on host port 55432 and the console on 3000. Development ports bind
to `127.0.0.1` only, so other machines on your network cannot reach them. If `up` reports
`port is already allocated`, stop the other service, or choose other ports with
`POSTGRES_HOST_PORT`, `API_HOST_PORT` and `CONSOLE_HOST_PORT`.

### Call the merchant API

Fetch one of the TEST API keys from `docker compose logs migrate`. The seed command emits each
plaintext key when it first creates the corresponding demo account. On an existing database,
create a new TEST key through the [admin API](docs/api/reference.md) if you need one.

```bash
KEY=rpk_test_... # replace with one of your TEST keys

curl --fail-with-body -sS http://localhost:8000/api/v1/customers \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"merchant_customer_reference":"cust-001","display_name":"Asha"}'

curl --fail-with-body -sS http://localhost:8000/api/v1/payment_intents \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: pi-001' \
  -d '{"customer_id":"cus_<id from above>","merchant_reference":"order-001","amount":50000}'
```

Amounts are integer paise. Authorize, capture, and refund use their own idempotency keys. An
operation returns HTTP 200 once finalized and HTTP 202 while pending. See the
[HTTP API reference](docs/api/reference.md) and [Python SDK guide](docs/api/python-sdk.md).

### Run offline seller reconciliation

The [standalone CLI](packages/relaypay_reconcile/README.md) streams CSVs through local SQLite and
writes deterministic exception reports. It uses only the Python standard library and runs
offline. With Python and uv installed, run:

```bash
uv sync --frozen
uv run relaypay-reconcile --settlement examples/reconcile/settlement.csv \
  --orders examples/reconcile/orders.csv --out-dir output/reconcile
```

The checked-in sample returns exit code 1 with one finding in each of nine exception classes.
Clean inputs return 0 and malformed inputs return 2. Use the CLI for full reports or larger files.

## Architecture

![RelayPay architecture showing clients, API, poller, simulators, PostgreSQL, and Redpanda](docs/diagrams/architecture.svg)

Open the [editable Excalidraw source](docs/diagrams/architecture.excalidraw) in
[Excalidraw](https://excalidraw.com). The [architecture reference](docs/architecture.md) has the
lost-response sequence and background job schedule.

| Component | Responsibility |
| --- | --- |
| FastAPI and Next.js console | Merchant API at `/api/v1` and `/api/v2`, session-based operator API at `/api/admin/v1` and `/api/session`, and signed events at `/api/inbound/v1`. The console also offers synthetic investigation and evidence views. |
| Python poller | Provider lookup and PSP evidence application, authorization expiry, merchant webhook delivery, reconciliation, payouts, subscription recovery, forecasts, and event publishing. |
| PostgreSQL 17 | Authoritative payment, ledger, evidence, identity, and job state. Four databases serve RelayPay, the provider, bank, and commerce. The receiver has a dedicated schema in the RelayPay database. |
| Simulators and receiver | Local provider, bank, commerce, dispute, recovery, and merchant-site services. The reference receiver verifies and deduplicates merchant webhooks. |
| Redpanda | Kafka-compatible target for derived business events from the transactional outbox. Delivery is at least once. |
| Optional infrastructure | Caddy provides HTTPS for the hosted sandbox. OpenTelemetry, Prometheus, and Grafana are an opt-in Compose profile. The separate Cloudflare Worker has local build and test coverage. |

A mutation records a `SENT` attempt before HTTP. When its outcome is ambiguous, the worker
looks up the same provider key. Signed results are checked for account, key, kind, reference,
amount, and currency. The shared finalizer writes the payment state, journal, merchant event,
and terminal response bytes for every attached idempotency key. The poller materializes and
delivers the webhook separately. Expiring leases let restarted workers reclaim database work.
[Recovery decision](docs/adr/002-status-only-recovery.md) ·
[Database constraints](docs/database.md) · [Operator runbook](docs/operations/runbook.md)

## Capabilities

| Area | What you can run |
| --- | --- |
| Payments | Customers, payment intents and refunds that merchants can create and read back, route-aware idempotency, persisted state and history, and v2 holds, UPI collect, single partial capture, void, and expiry. |
| Ledger and payouts | Balanced, immutable journals, trigger-maintained balances, versioned fees with GST for each merchant account, settlement, reserved payouts, and status-only bank recovery. |
| Events and reconciliation | Signed PSP inbox, signed merchant webhooks with retry and replay, immutable statement imports, resumable matching runs an operator can follow and retry, and an offline seller CSV tool. |
| Connectors and identity | Versioned connector credentials, signed inbound events, commerce sync, TEST and LIVE_LIKE environments, scoped API keys, session and CSRF protection. |
| Operator workflows | Scenario Lab, a review queue for results RelayPay could not verify or later found contradicted, dispute maker-checker approval, consent-aware subscription recovery, settlement questions with evidence citations, and deterministic merchant risk review. |

## Development and testing

Use Python 3.12, uv 0.12.19 or later, and Docker with Compose v2. Console and edge builds also use Node.js
24.12 or later and npm 11.19.1. Run these commands from the repository root.

```bash
cp .env.example .env  # on a fresh checkout
uv sync --frozen
npm ci --ignore-scripts --prefix apps/console
npm ci --ignore-scripts --prefix apps/edge
docker compose up -d --wait postgres redpanda
make migrate
make seed
make test
```

The host defaults use PostgreSQL on port 55432 and Redpanda on 19092. If you change the database
addresses, export the matching Alembic migration URLs before `make migrate`.
[Configuration reference](docs/configuration.md)

| Command | What it checks or runs |
| --- | --- |
| `make demo` | Lost-response proof with the simulator and receiver in-process. Requires migrated, seeded databases. |
| `make lint format-check typecheck` | Ruff and strict mypy. |
| `make api-contract sdk-drift sdk-example` | OpenAPI compatibility, generated Python client drift, and webhook verification example. |
| `make test`, `make core-spec`, `make proof` | Python suite, core decision specifications, and property and contention tests. |
| `make portfolio-demo` | One synthetic journey through payments, settlement, recovery, disputes, risk, and portfolio analytics. Requires the running Compose stack. |
| `make evaluations` | Deterministic workflow evaluation fixtures. |
| `make console-check`, `make console-e2e` | Console lint, types, build and audit, plus Playwright and axe journeys against the running stack. |
| `make edge-check`, `make compose-check`, `make dependency-audit` | Worker tests and dry build, Compose validation, and committed dependency audits. |
| `make reconcile-check`, `make reconcile-proof` | Offline reconciliation tests and its two-million-order memory proof. |
| `make check` | Combined local checks. Run `make core-spec`, the console journeys and the chaos sweep separately. |
| `make chaos`, `make chaos-full` | Standard failure-injection sweep and the isolated process-restart sweep. See the [resilience proofs guide](docs/operations/resilience-proofs.md) before running the full sweep. |

The [CI workflow](.github/workflows/ci.yml) runs migration upgrade proofs, release checks,
core decision specifications, and property and chaos tests. See the
[process-restart sweep](docs/test-evidence.md#november-28-2026-release-verification) for the measured
operation count, verified faults, and invariant results.

## Deployment

The [deployment guide](docs/deployment.md) covers the optional single-host HTTPS sandbox, secret
configuration, administrator bootstrap, backup, and reset. Production-mode Compose skips public
demo provisioning and disables legacy demo users and their original organisations. Provision an
operator with a private credential.

The sandbox uses application-level tenant predicates and composite foreign keys. Merchant
captures are limited to one per payment, including a capture for less than the authorized amount.
The current runtime uses one poller, a local reference receiver, and ephemeral Redpanda. See the
[threat model](docs/threat-model.md) and [known limitations](docs/limitations.md) for deployment
boundaries.

For a local reset, stop application writers and run
`SANDBOX_RESET_CONFIRM=RESET_SYNTHETIC_RELAYPAY make reset`. This deletes synthetic application
data across the four databases and the receiver schema. See the
[reset procedure](docs/deployment.md#reset-and-operations) for the full command sequence.

## Repository layout

```text
apps/            FastAPI, poller, Next.js console, optional edge, simulators, receiver
packages/        RelayPay domain code, generated-client facade, offline reconciliation CLI
migrations/      Alembic trees for RelayPay, provider, bank, commerce, and receiver
contracts/       Frozen OpenAPI documents and API fixtures
infra/           PostgreSQL bootstrap, Caddy, OTLP, Prometheus, and Grafana
scripts/         Migrations, seed and reset, demos, evaluations, load and chaos runners
tests/           Unit, integration, concurrency and proof tests, fixtures
examples/        Python SDK and seller CSV examples
loadtest/        k6 workloads and measurement instructions
docs/            Architecture, API, operations, ADRs, releases, and test evidence
```

Start with the [documentation index](docs/README.md) for deeper references or
[CONTRIBUTING.md](CONTRIBUTING.md) for conventions and change requirements.
[CONTEXT.md](CONTEXT.md) defines domain terms and [PROVENANCE.md](PROVENANCE.md) records authorship.
The project uses the [MIT License](LICENSE).
