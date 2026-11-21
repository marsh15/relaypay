# Limitations and non-goals

## Scope

- Concurrent postings to one merchant ledger account run one at a time from the posting to the
  commit. The trigger that keeps the account's stored running total (ADR-014; it made the balance
  read 0.15 ms where the ledger sum took 105 to 320 ms at one million postings) locks the
  account's row for that long. Measured with 16 threads on one machine, capture-shaped postings to
  one merchant fell from 961 to 182 per second when each transaction spent 2 ms after its posting,
  and from 1,099 to 590 with none; different merchants are unaffected
  ([evidence](evidence/v2.0.0-m19-plans.md#what-it-costs-on-the-write-side)). Platform accounts
  (provider clearing, fee, GST) keep no stored total and are still summed when read; no money path
  reads them. The payout-coverage trigger (0020) still sums the merchant's AVAILABLE postings at
  each commit that debits AVAILABLE or reserves a payout, deliberately against the ledger rather
  than the stored total, so that check stays linear in those postings.
- UPI collect exists only as a simulator flow (the `UPI_COLLECT` fault in the provider simulator
  settles three seconds after the request). The customer's approval is simulated, and `nextAction`
  carries a placeholder VPA.
- Synthetic INR data only; no card, bank, UPI, KYC, PII, real settlement, real fee schedule, dispute,
  or chargeback processing. The schema and finalizer carry synthetic per-merchant fee schedules and
  the platform fee and GST fields (D7). The fee calculation,
  `packages/relaypay/fees/calculator.py::compute_capture_fee`, is integer-paise only; the schedules
  it reads are synthetic.
- Every counterparty is a local simulator: one deterministic mock provider, one mock bank, one mock
  commerce store, in-memory dispute and recovery networks, static merchant-site snapshots, and one
  exact allowlisted bundled receiver. The dispute network keeps submissions in memory, so a restart
  loses the lookup truth for earlier submissions.
- The "model" roles (settlement intent classification and narrative, risk findings, dispute
  drafting) are deterministic in-process code. No external LLM is called by the application, token
  counts are estimated as `len(prompt)/4`, and every provider is priced at zero in
  `model_invocations`. The provider fallback router and PII-tokenizing prompt handling are tested
  but have no vendor transport. `scripts/compare_live_providers.py` is the only code that calls
  external model APIs; it needs vendor keys, is inert without them, and never runs in CI.
- The leased workflow-step engine in `agent_runtime/workflows.py` is covered by tests but is not
  called by the API or poller as of 1.0.1. Production workflows run in their own domain services.
  `ToolInvocation` rows are never written.
- One capture per payment, of up to the authorized amount; the remainder is released (partial
  capture, M16). Bounded evidence sizes are deliberate demonstration constraints.
- Reconciliation accepts statements from the synthetic payment provider only; there are no
  connector-specific statement formats. The multipart import is bounded (1 MiB, 10,000 items). The
  streamed CSV import has no memory bound beyond the 512 MiB and 10 million item caps and was
  measured at one million rows only (see the M18 evidence). The provider simulator's export carries
  `feeAmount` and `taxAmount` only after `POST /control/fee-terms` sets terms for its account (off by
  default; refunds and voids carry none), so without that the daily import cannot produce
  `FEE_MISMATCH` or `TAX_MISMATCH`. The
  optional daily import (`AUTO_STATEMENT_IMPORT_ENABLED`, off by default) imports the provider's
  one shared account statement into every active environment, so with several tenants each sees
  the others' items as `MISSING_INTERNAL_TRANSACTION`. Mismatch resolution records operator notes and may
  link an existing compensating journal, but it never creates or changes payment, provider, or
  ledger outcomes. No code path posts a `COMPENSATION` journal.
- Merchant settlement and payout administration are API-first. The synthetic bank is a
  deterministic test boundary, not a real transfer rail.
- Connector and commerce integrations are deterministic synthetic boundaries. Commerce excludes
  inventory, fulfillment, taxes, distributed sagas, and real merchant credentials. Connector
  circuit state exists but is recorded only by tests; traffic is not gated on it, and adapters are
  used only for health verification.
- Disputes can be opened only by scripts or the unused intake function; there is no API route to
  create one. Ambiguous dispute submissions are recovered only when an operator re-submits the
  package, not by the poller. The recurring-payment failure path is created in-process by an admin
  route rather than read from the event stream.

## Events and messaging

- Business-event outbox rows are published to Redpanda and never consumed in this repository.
  Publication failures retry forever with backoff and have no dead-letter state. Topic names double
  the version suffix for event types that already end in `.v1`.
- Redpanda is a startup dependency of the poller, not an optional integration. Compose's
  `depends_on` starts the `poller` service only after Redpanda's healthcheck passes. At run time the
  outbox publish step is the last step of each poller tick. It builds a Kafka producer, and with the
  broker unreachable that construction fails, so the publish step is skipped and the outbox rows wait.
  Financial tasks such as `recover_provider_operations` run earlier in the same tick and do not wait
  for the broker. Ordinary batch errors are isolated and logged per task; a failure in the final
  outbox publish step does not postpone other tasks' deadlines. A simulated publisher outage is
  covered by scheduler unit tests; a live broker-stop recovery drill is not recorded here.
  See the [runbook](operations/runbook.md#redpanda-and-the-outbox).
- Redpanda runs in `dev-container` mode with no data volume, in the production overlay as well.
- Merchant webhooks support seven event types (see the API reference) to one bundled receiver. The
  seeded demo endpoints still subscribe only to the original three. A declined void or refund
  emits no event.
- Inbound PSP webhooks are accepted only from the provider simulator (`SIMULATOR`). The Razorpay and
  Cashfree adapters are parsers and verifiers. They are not routed into the inbox, and they have no
  per-provider secrets in configuration.
- PSP webhook ordering (`psp/ordering.py::decide`) decides per operation from its current state and
  the event ids already applied. Polling remains the guarantee; a webhook is evidence, never a
  second money path. Adapters are not routed into the inbox, so only the simulator's pushes arrive.
- Provider webhook chaos (drop, duplicate, delay) is not in the chaos harness, and the harness does
  not replay webhooks.

## Security and exposure

- On 2026-11-22, the console and edge lockfiles each report seven moderate findings through the
  development-only ESLint/TypeScript `minimatch` dependency chain. Production-only npm audits report
  zero vulnerabilities, and the configured high-severity audit gates pass. These tooling updates are
  deferred from the bounded v1 demo finish; recheck by 2026-12-06 or before the next release,
  whichever comes first. Next.js itself is pinned to 16.4.6 to clear the security-blocked build.
- The compose stack seeds two demo organisations with fixed, public development passwords on every
  `up`, including with the production overlay. Remove or rotate them before exposing a host.
- In-process login rate limiting is per API process; a distributed limiter is required before
  horizontal public deployment. The limiter keys on the ingress-supplied `X-Forwarded-For` chain
  when present (so users behind the console proxy or Caddy do not share one budget); that header
  is only as trustworthy as the ingress that sets it, and a hostile direct-to-API client can
  spoof it to rotate keys. The sandbox assumes the API port is not directly exposed.
- Merchant API-key routes are limited per key by a GCRA limiter in PostgreSQL (UNLOGGED table, so
  a database crash resets every budget). It fails open if the database errors, because a broken
  limiter must not take the payment API down, and it counts only requests that authenticated. The
  limit is on API keys only: session (admin) routes use the older per-process login limiter. The
  optional edge Worker adds its own per-key-prefix per-minute window when it fronts the API.
- Request body caps are per service: 2 MiB for the API, receiver, and console proxy, 20 MiB for the
  dispute network, and 1 MiB at the edge. Each bounds the bytes one request can make its service
  read. They are not a rate limit, a concurrency limit, or an availability guarantee. The provider,
  bank, commerce, recovery-network, and merchant-site services have no cap in this checkout.
- A native COPY-only dummy-context build verified representative nested `.dockerignore`
  exclusions and template retention. It did not inspect real credentials or establish the contents
  of a deployed application image.
- The API's `/metrics` endpoint and the poller's metrics port are unauthenticated by design
  (CI and the local Prometheus scrape them directly). They expose route shapes, latencies, and
  counters (including connector ids on one gauge), but no secrets or personal data, so the sandbox
  keeps them network-internal; any real deployment must put them behind an authenticated scraper
  or network boundary.
- The simulators' business endpoints are unauthenticated and rely on network isolation. Compose
  passes every database URL, including migrator URLs, to every Python container; role separation
  is a database property only.
- Tenant isolation is enforced by query predicates and composite foreign keys; there is no
  row-level security.
- Immutability is enforced by database triggers for the tables created through migration 0011,
  the provider database, and (migration 0018) 24 of the 39 tables added in migrations 0012 to
  0017: 17 reject any `UPDATE` or `DELETE`, and 7 versioned or lifecycle-bearing tables freeze
  every column except their status or replay columns and reject `DELETE`. The other 15 are
  mutable workflow state (leased outbox and workflow rows, status machines such as disputes,
  subscriptions, recovery cases and risk reviews, the hourly usage rollups, and request logs
  that are pruned by retention), so only application code constrains them. The bank and
  commerce databases have no triggers either. A privileged connection can still update the
  unprotected tables. `TRUNCATE` bypasses every row trigger, which the reset relies on.
- The optional edge origin boundary (opt-in via `EDGE_ORIGIN_SIGNATURE_REQUIRED`) verifies the
  HMAC, timestamp window, and nonce format of each request, but the origin keeps no replay
  store: a captured signed request can be replayed within the timestamp window unless the origin is
  reachable only through the edge worker, which does track replay keys. Production deployments must
  network-restrict the origin to the worker. Compose does not forward the `EDGE_*` variables to
  containers, and the Worker has no dead-letter queue and never prunes its replay and rate state.

## Operations

- No multi-region operation, automatic failover, point-in-time recovery, managed KMS, WAF, or
  production observability backend. The bundled collector exports traces to its debug exporter
  only.
- The bundled Prometheus configuration does not scrape the dispute, recovery, or merchant-site
  simulators. See [observability](operations/observability.md).
- "Single scheduler" is a convention, not an enforced lock. Running several pollers is safe because
  of `SKIP LOCKED` and leases, but it is not a tested scale-out configuration. Work is polled at
  about one-second granularity.
- The Compose deployment is an optional single-host Ubuntu LTS sandbox, not a PCI-DSS or
  regulated production architecture. Caddy terminates HTTPS, but host firewalling, OS patching,
  DNS, monitoring, restore drills, and secret rotation remain operator responsibilities.
- The reset operation is coordinated but not atomic across the four databases and the receiver
  schema; application workers must be stopped, as documented.
- Repository publication, hosted deployment, and demo-video recording require owner-controlled
  external accounts and are intentionally not automated by this codebase.
- Portfolio analytics aggregates are organisation+environment scoped queries computed on demand;
  there is no warehouse, materialized view, incremental rollup, or long-term metric history beyond
  the current Prometheus gauge values.
- Handling-time baselines and analytics shapes are versioned constants in code, not operator
  configuration; changing them is a code change, not a setting. The settlement and risk "model"
  providers are likewise fixed in `build_admin_router`.
- The versioned evaluation fixtures pin current deterministic behaviour; regenerating them is a
  deliberate, reviewed change (via the checked-in generator), not an automated step.

## Verification

- The 16 money invariants are evaluated by `packages/relaypay/proof/invariants.py` on every chaos
  seed and by the specification tests. A clean run is evidence for the schedules and seeds it
  covered (6 seeds x 1,000 operations on 2026-11-04: 0 violations), not a proof for all
  interleavings. See [resilience proofs](operations/resilience-proofs.md).
- The four core decision modules (invariant checker, payout locking strategies, fee calculator, PSP
  ordering) were written by Claude at the maintainer's request, not by the maintainer, against
  specification tests that predate them. See [PROVENANCE.md](../PROVENANCE.md). The maintainer has
  not independently reviewed them line by line.
- The 2026-11-03 source audit ([report](security/audits/2026-11-03/REPORT.md)) reviewed commit
  `41f3774` plus a pre-existing working-tree edit. It retained 0 confirmed vulnerabilities, 24
  needs-validation records, and 1 rejected claim across 151 coverage units (119 covered, 31 linked
  to candidate records, 1 blocked). The needs-validation records are unresolved conditional risks,
  not confirmed findings, and carry no severity until their actor, deployment, runtime, or impact
  prerequisites are established. The blocked unit concerns effective Caddy and Uvicorn
  forwarded-header behavior and needs an owner-observed topology; no ingress fixture was run. The
  audit is not a guarantee of security or proof that a deployment is safe, and it does not cover
  changes made after its snapshot.

## Documentation and tooling inconsistencies

These are known and not changed in code; the documentation works around them.

- The API reports version `2.0.0` (`contracts/openapi/v2.0.0.json`) while v2.0 is being built
  milestone by milestone; the simulators and the edge Worker still report `1.0.1`, the last
  released project version.
- `PUBLIC_BASE_URL` defaults to port 8080, but nothing listens there; the API is on 8000. The
  setting is only validated in production.
- The example value of `WEBHOOK_SECRET_ENCRYPTION_KEY` still contains the word "fernet" (changing
  it would make existing development databases unable to decrypt their endpoint secrets); the
  key is hashed for AES-GCM, as the comment in `.env.example` says. `LOG_LEVEL` is declared and
  unused, and the `integration` pytest marker text still mentions Redis.
- `docs/vibe-coding/` and `docs/phase-2/` are frozen planning documents that still describe Celery
  and Redis and earlier milestone numbering; see [docs/README.md](README.md).
