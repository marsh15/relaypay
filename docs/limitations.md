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
  or chargeback processing. An administrator sets a synthetic fee schedule per merchant account; without
  one, fees and GST are zero, as in the seeded demo. The fee calculation,
  `packages/relaypay/fees/calculator.py::compute_capture_fee`, is integer-paise only.
- Every counterparty is a local simulator: one deterministic mock provider, one mock bank, one mock
  commerce store, in-memory dispute and recovery networks, static merchant-site snapshots, and one
  exact allowlisted bundled receiver. The dispute network keeps submissions in memory, so a restart
  loses the lookup truth for earlier submissions.
- The "model" roles (settlement intent classification and narrative, risk findings, dispute
  drafting) are deterministic in-process code. A model finding's `sourcePath` is not checked
  against where its quote occurs; a finding attributed to `html` is LOW confidence and never
  hard-stops alone (ADR-009). No external LLM is called by the application, token
  counts are estimated as `len(prompt)/4`, and every provider is priced at zero in
  `model_invocations`. The provider fallback router and PII-tokenizing prompt handling are tested
  but have no vendor transport. `scripts/compare_live_providers.py` is the only code that calls
  external model APIs; it needs vendor keys, is inert without them, and never runs in CI.
- One capture per payment, of up to the authorized amount; the remainder is released (partial
  capture, M16). Bounded evidence sizes are deliberate demonstration constraints.
- A declined capture fails the payment for good. The payment can be neither captured again nor voided,
  so the customer's hold stays until the provider lets it lapse (`AUTH_HOLD_SECONDS`, 7 days by
  default). Ordering again means a new payment.
- RelayPay cannot recall a request it has made. A process suspended between its last clock check and
  the call itself, for longer than the not-found grace period, could still send a request whose
  operation has been failed. The evidence is then kept and reported, not corrected
  ([ADR-011](adr/011-signed-not-found-is-proof-of-absence.md)).
- Reconciliation accepts statements from the synthetic payment provider only; there are no
  connector-specific statement formats. The multipart import is bounded (1 MiB, 10,000 items). The
  streamed CSV import has no memory bound beyond the 512 MiB and 10 million item caps and was
  measured at one million rows only (see the M18 evidence). The provider simulator's export carries
  `feeAmount` and `taxAmount` only after `POST /control/fee-terms` sets terms for its account (off by
  default; refunds and voids carry none), so without that the daily import cannot produce
  `FEE_MISMATCH` or `TAX_MISMATCH`. The
  optional daily import (`AUTO_STATEMENT_IMPORT_ENABLED`, off by default) assigns each account-wide
  statement row to its environment using RelayPay's operation keys. Unmatched and ambiguous keys
  are excluded. Historical account-wide imports and their evidence are retained in storage, with
  their mismatches excluded from tenant-facing reads and actions. Mismatch resolution records
  notes and can link an existing compensating journal. Payment, provider, and ledger outcomes
  stay unchanged. There is no path that posts a `COMPENSATION` journal. A reconciliation run that
  failed is not matched again on its own, including one from the daily import, whose day then counts
  as imported. An administrator or an analyst retries it in the console or with
  `POST /reconciliation-runs/{id}/retry`.
- A settlement question is answered once per merchant, calendar date in the policy timezone and
  normalized text. Asking the same text again on the same date replays the first answer, even when
  captures or refunds have landed since; the next date answers it afresh. Changing the wording, or
  waiting for the next date, is the only way to get a fresh answer within a day. That includes a
  question that failed, for example with `MODEL_BUDGET_EXHAUSTED`. An answer cites at
  most 100 records and sets `citationsTruncated` when it left some out; its totals still cover all of
  them.
- The console settles an account, retries a failed payout, sets fees and revokes API keys. Creating a payout,
  a beneficiary, a merchant account, an API key or a connector is done
  [through the API](api/reference.md#working-from-a-script), and so are a key's rotation and scopes and the
  organisation's memberships. No route creates a user or changes a password: `make seed` creates the demo
  accounts, and `scripts.bootstrap_platform_admin` creates the administrator of a hosted sandbox.
- The synthetic bank is a deterministic test boundary, not a real transfer rail.
- A ledger settlement run has no cutoff or business calendar. An admin starts it per merchant,
  and it moves every succeeded, unsettled capture, net of fees, GST and refunds, out of pending.
  It first clears any merchant receivable and credits the rest to available. Timestamps are
  stored in UTC. Only settlement intelligence applies a cutoff, T+N delay and weekend rule, by
  default 17:00 Asia/Kolkata (ADR 008).
- Connector and commerce integrations are synthetic. A version health check records connector
  circuit state for operator visibility. It calls the platform's configured simulator for the
  connector's kind, never the version's own base URL, credential or timeout, so a verified version
  proves nothing about its address. Payment and payout dispatch use their own simulator clients.
  Commerce covers orders and refunds and excludes inventory, fulfillment, and taxes.
- RelayPay receives no disputes from a card network. An operator records one, in the console or through the
  API, with what the merchant knows; `make portfolio-demo` creates one too. Operators then draft, approve and
  submit the package in the console. Re-submitting a package looks up ambiguous submissions. If the
  network still reports "never received" 15 minutes after the send, the attempt fails and the case
  goes to review. Nothing is resent automatically.
  The recovery demo creates recurring-payment failures through an admin route.
- The recovery network's "not found" is unsigned and held in memory, so a payment retry that never
  reached it holds back the case's later retries until the case closes (ADR-007).
- While an attempt the merchant reported as `TRANSPORT_UNKNOWN` has no verified outcome, recovery does
  not charge that invoice. If nobody ever reports the outcome, the case ends as `POLICY_EXPIRED`
  without a retry.
- Recovery sends at most one overdue charge and one overdue message per case at a time. After a stop
  the later ones move so that the policy's gaps count from the late send, and one that would fall
  after the recovery window is cancelled as `POLICY_EXPIRED`. A long stop therefore means fewer
  attempts, never a burst.
- An opt-out ends one recovery case, not contact with the customer. If a later invoice is declined, a
  new case writes to the customer on the channels the subscription was recorded with. That consent
  cannot be changed: a subscription sent again with other channels answers `409`
  `SUBSCRIPTION_SOURCE_CONFLICT`.

## Events and messaging

- The business-event outbox publishes to an extension point in Redpanda. Consumers run outside
  the sandbox. Publication failures retry with backoff indefinitely.
- Redpanda is a startup dependency of the poller, not an optional integration. Compose's
  `depends_on` starts the `poller` service only after Redpanda's healthcheck passes. At run time the
  outbox publish step is the last step of each poller tick. It keeps one Kafka producer and builds a new
  one only when an event is due. With the broker unreachable that construction fails before anything is
  claimed, so the outbox rows wait. While no event is due, an unreachable broker is not noticed or
  reported.
  Financial tasks such as `recover_provider_operations` run earlier in the same tick and do not wait
  for the broker. Ordinary batch errors are isolated and logged per task; a failure in the final
  outbox publish step does not postpone other tasks' deadlines. A simulated publisher outage is
  covered by scheduler unit tests, and a live broker-stop drill on 2026-12-13 observed the same
  behaviour ([evidence](evidence/2026-12-13.md)).
  See the [runbook](operations/runbook.md#redpanda-and-the-outbox).
- Redpanda runs in `dev-container` mode with no data volume, in the production overlay as well.
- Merchant webhooks support seven event types (see the API reference) to one bundled receiver. The
  bundled demo endpoint subscribes to all seven. Merchant events describe successful voids and refunds.
- Merchant webhook delivery is at least once and unordered. Each delivery retries on its own
  jittered backoff, so a retried event can arrive after a later one, and an expired lease is
  claimed and sent again. Receivers should deduplicate by `X-RelayPay-Event-Id` and order by the
  payload's `occurredAt` or the resource's current state. After eight attempts, or at once on a
  4xx other than 408 or 429, a delivery moves to `DEAD_LETTER`; an organization admin can replay
  it.
- Inbound PSP webhooks are accepted only from the provider simulator (`SIMULATOR`). The Razorpay and
  Cashfree adapters are parsers and verifiers. They are not routed into the inbox, and they have no
  per-provider secrets in configuration.
- PSP webhook ordering (`psp/ordering.py::decide`) decides per operation from its current state and
  the event ids already applied. Polling remains the guarantee; a webhook is evidence, never a
  second money path. Adapters are not routed into the inbox, so only the simulator's pushes arrive.
- The chaos harness covers duplicated and out-of-order signed PSP events through its webhook
  storm. Transport drop and delay are covered separately by the provider webhook integration tests.

## Security and exposure

- The console and edge lockfiles use TypeScript ESLint 8.74.0 with minimatch 11.0.12. The
  2026-11-26 lockfile audits reported zero known vulnerabilities in both workspaces.
- Every Python container receives every secret, including the internet-facing receiver and the
  simulators, because Compose and the production overlay share one environment block. The API,
  poller, receiver and the provider, bank and commerce simulators also share one settings class
  that validates all production secrets at startup, so per-service secrets would need
  per-service settings. A compromised container therefore exposes all of them.
- CI actions are pinned to commit SHAs, with the release tag in a comment; nothing updates the
  pins automatically. Container images and Dockerfile base images are pinned to exact version
  tags, not digests, so a re-pushed tag would change what is pulled.
- Local Compose seeds two demo organisations with public development passwords. The production
  overlay requires private operator provisioning and disables existing demo identities and their
  original organisations.
- Nothing records which API key sent a request. A key shows when each of its versions was last used, and the
  request log has the organisation and the environment. The audit log covers operators' commands; a
  payment's own history covers the merchant's.
- Login rate limits are per API process. At most three password checks run at once, because each
  one holds 64 MiB; a sign-in that waits more than two seconds gets `503 LOGIN_BUSY`. The production overlay trusts the forwarded client
  address only from its dedicated Caddy ingress address. Development console users share the
  proxy's login budget.
- Merchant API-key routes are limited per key by a GCRA limiter in PostgreSQL (UNLOGGED table, so
  a database crash resets every budget). It fails open if the database errors, because a broken
  limiter must not take the payment API down, and it counts only requests that authenticated. The
  limit is on API keys only: session (admin) routes use the older per-process login limiter. The
  optional edge Worker adds its own per-key-prefix per-minute window when it fronts the API.
- Request body caps are per service: 2 MiB by default for the API, receiver, and console proxy,
  20 MiB for the dispute network, and 1 MiB at the edge. The console reconciliation preview
  allows 5 MiB of files plus 64 KiB of multipart overhead. The streamed provider statement route
  has its own 512 MiB cap. Each limit bounds the bytes one request can make its service read.
  The provider, bank, commerce, and recovery-network simulators use the same 2 MiB default. The
  merchant-site simulator serves only reads and has no cap.
- A native COPY-only dummy-context build verified representative nested `.dockerignore`
  exclusions and template retention. It did not inspect real credentials or establish the contents
  of a deployed application image.
- The API's `/metrics` endpoint and the poller's metrics port are unauthenticated. They expose
  route shapes, latencies, and counters, including connector IDs on one gauge. The API's scrape
  endpoint is off by default and stays on the internal API connection in production. Each scrape
  runs six counts and one connector query on the API's shared database pool. The portfolio
  analytics gauges hold the values of the organisation and environment that last refreshed them, so
  anyone who can read the scrape sees those values.
- The simulators' business endpoints are unauthenticated and rely on network isolation.
  The migration job owns database migrations. Long-running services receive their required app
  database connections.
- Tenant isolation is enforced by query predicates and composite foreign keys; there is no
  row-level security.
- Immutability is enforced by database triggers for the tables created through migration 0011,
  the provider database, and (migration 0018) 24 of the 39 tables added in migrations 0012 to
  0017: 17 reject any `UPDATE` or `DELETE`, and 7 versioned or lifecycle-bearing tables freeze
  every column except their status or replay columns and reject `DELETE`. The other 15 are
  mutable workflow state (leased outbox and workflow rows, status machines such as disputes,
  subscriptions, recovery cases and risk reviews, the hourly usage rollups, and request logs
  that are pruned by retention), so only application code constrains them, except that migration
  0040 freezes finished recovery cases and scheduled recovery actions. The bank and
  commerce databases have no triggers either. A privileged connection can still update the
  unprotected tables. `TRUNCATE` bypasses every row trigger, which the reset relies on.
- The optional edge origin boundary (opt-in via `EDGE_ORIGIN_SIGNATURE_REQUIRED`) verifies the
  HMAC, timestamp window, and nonce format of each request, but the origin keeps no replay
  store: a captured signed request can be replayed within the timestamp window unless the origin is
  reachable only through the edge worker, which does track replay keys. Production deployments must
  network-restrict the origin to the worker. Compose does not forward the `EDGE_*` variables to
  containers, and the Worker has no dead-letter queue and never prunes its replay and rate state.
  A queued webhook the origin keeps failing with a timeout, rate limit, or 5xx is dropped after three
  delivery retries (`max_retries` in `wrangler.jsonc`). A permanent 4xx origin rejection is
  acknowledged at once and counted as `origin_rejected`.
- Turning on `EDGE_ORIGIN_SIGNATURE_REQUIRED` guards every path under `/api/v1`,
  `/api/v2` and `/api/inbound/v1`, whatever its authentication. Requests that do not pass through the Worker are
  then rejected with `401 EDGE_ORIGIN_SIGNATURE_INVALID`. That includes console session calls
  under `/api/v1`, such as webhook delivery replay and retry lookup, and the provider simulator's
  direct push to `/api/inbound/v1/psp/SIMULATOR`. The flag is off in every shipped configuration.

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
- The portfolio demo runs locally and includes a recorded walkthrough.
- Portfolio analytics aggregates are organisation+environment scoped queries computed on demand;
  there is no warehouse, materialized view, incremental rollup, or long-term metric history beyond
  the current Prometheus gauge values.
- Handling-time baselines and analytics shapes are versioned constants in code, not operator
  configuration; changing them is a code change, not a setting. The settlement and risk "model"
  providers are likewise fixed in `build_admin_router`.
- The versioned evaluation fixtures pin current deterministic behaviour; regenerating them is a
  deliberate, reviewed change (via the checked-in generator), not an automated step.

## Verification

- The 20 money invariants are evaluated by `packages/relaypay/proof/invariants.py` on every chaos
  seed and by the specification tests. A clean run is evidence for the schedules and seeds it
  covered. On 2026-12-26, 20 seeds of 1,000 operations each reported zero violations.
  See [release test evidence](test-evidence.md) and [resilience proofs](operations/resilience-proofs.md).
- The 2026-11-03 source audit ([report](security/audits/2026-11-03/REPORT.md)) reviewed commit
  `41f3774` plus a pre-existing working-tree edit. It retained 0 confirmed vulnerabilities, 24
  needs-validation records, and 1 rejected claim across 151 coverage units (119 covered, 31 linked
  to candidate records, 1 blocked). The needs-validation records are unresolved conditional risks,
  not confirmed findings, and carry no severity until their actor, deployment, runtime, or impact
  prerequisites are established. The blocked unit concerns effective Caddy and Uvicorn
  forwarded-header behavior; a local ingress fixture on 2026-12-13 showed spoofed forwarding
  headers do not select the login limiter key ([evidence](evidence/2026-12-13.md)), and an
  operator's own topology still needs its own check. On 2026-12-13 every record was re-checked:
  12 fixed, 4 mitigated, 6 accepted and documented, and 2 depend only on deployment
  ([status](security/audits/2026-11-03/NEEDS-VALIDATION.md#status-on-2026-12-13)). The
  audit is not a guarantee of security or proof that a deployment is safe, and it does not cover
  changes made after its snapshot.
- The 2026-12-19 source audit ([report](security/audits/2026-12-19/REPORT.md)) reviewed commit
  `b7c8002`. It is a partial pass. Coverage stopped early with five deferred units and no
  final-clean critic, and two candidates were withdrawn unresolved after the final review. It
  retained 9 confirmed findings (3 medium, 6 low), all fixed on `main`, 15 needs-validation
  records and 2 rejected claims across 185 coverage units. The needs-validation records carry no
  severity ([details](security/audits/2026-12-19/NEEDS-VALIDATION.md)). As with the earlier audit,
  it is not a guarantee of security and does not cover later changes.
