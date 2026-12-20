# RelayPay run-3 architecture summary (commit b7c8002)

## 1. Product, principals, protected resources
RelayPay is a synthetic INR payment-orchestration sandbox modelling production money-movement controls. Principals:
- **Merchant API-key holder** (`Authorization: Bearer rpk_<prefix>.<secret>`): org + environment + free-form scopes (`customers:write`, `payments:read/write`); customers, payment intents, authorize/capture/void/refund (v1 and v2 with hold and partial capture), operation reads. Key lookup by prefix, HMAC digest compare (`packages/relaypay/identity/security.py:286`).
- **Operator session** (argon2 login, 8 h HttpOnly SameSite=Lax cookie, CSRF header on mutations; roles ORGANISATION_ADMIN, DEVELOPER, OPERATIONS_ANALYST, APPROVER; PLATFORM_ADMIN provisions organisations). Admin routes in `apps/api/routes/admin.py` scope through `resolve_admin_scope` (`packages/relaypay/agent_runtime/workflows.py:23`); `admin` scope passes every permission.
- **Webhook senders**: connector inbound (`/api/inbound/v1/connectors/{id}/events`, HMAC with one global `COMMERCE_CONTROL_SECRET`, event-id and connector id outside the signature) and PSP inbound (`/api/inbound/v1/psp/SIMULATOR`, one global `PROVIDER_WEBHOOK_SECRET`, tenancy derived from the matched provider operation).
- **Simulated counterparties** (provider, bank, commerce, dispute network, recovery/communication network, merchant site, receiver): separate ASGI apps; provider/bank effect endpoints and dispute/recovery/merchant-site have no caller authentication; control endpoints use shared control secrets.
- **Edge Worker** (Cloudflare): API-key shape check, Durable-Object rate/replay keyed on the unauthenticated key prefix, R2 archive + queue for connector webhooks, signs origin requests. Origin enforcement (`EDGE_ORIGIN_SIGNATURE_REQUIRED`) defaults off and Caddy routes `/api/*` straight to the API.
Protected resources: per-tenant/per-environment/per-merchant payments, ledger journals and balances, payouts and beneficiaries, statements and reconciliation, disputes and approvals, subscription recovery, settlement answers, API keys, secrets.

## 2. Comparable baseline
Kafka-compatible eventing (Redpanda) and Razorpay/Cashfree-style webhook and settlement formats (adapters exist but are not wired to the inbox; presets unverified). Calibration only.

## 3. Stack and execution limits
Python 3.12 FastAPI/SQLAlchemy/Alembic/PostgreSQL (migrator vs app roles), Redpanda producer only, Next.js 16 console with a server-side proxy (`apps/console/app/backend/[...path]/route.ts`), TypeScript Worker (`apps/edge`). Sandboxed local checks: parent tool `tools/sandbox_run.py` runs plain Python (no pytest/hypothesis) in the prebuilt `relaypay-api` image, `--net none` or `--net db` (internal-only network, throwaway migrated `relaypay` DB at `auditdb:5432`; no provider/bank/commerce DBs, no Redpanda). No Node runtime in the sandbox (console/edge are source-only). Live PSP scripts, installs/audits, compose, chaos and dev-DB scripts are prohibited.

## 4. Entry surfaces and key source-to-sink paths
- Merchant API -> idempotency (`packages/relaypay/idempotency.py`) -> payment commands -> provider HTTP after commit -> signed results -> ledger (`packages/relaypay/ledger`) and merchant balances.
- PSP webhook / poller lookup / admin retry_lookup -> `psp/ordering.py` decide -> finalizer (the only money-moving path).
- Connector webhook -> `inbound_webhook_events` -> poller -> `mock_commerce.synchronize_event` (payment-link lookup by paymentId only).
- Statement import: multipart (1 MiB), streamed (512 MiB, COPY into stage, SQL validation, `reconciliation/scale.py`), daily provider fetch partitioned to tenants (`reconciliation/schedule.py`). Reconcile preview (`apps/api/routes/seller_reconciliation.py`, 5 MiB, in-memory SQLite, untrusted mapping JSON).
- Admin free text (dispute drafts, settlement questions, risk annotations) -> DB, audit, prompts (`delimit_untrusted`, PII tokenization) -> deterministic fake model providers; outputs schema-checked; dispute HTML escaped into a signed ZIP.
- Outbound: merchant webhooks pinned to an allowed URL without redirects; provider/bank/dispute/recovery/site HTTP with `stable_key` in URL paths.
- Body caps: ASGI middleware 2 MiB (`packages/relaypay/body_limit.py`); receiver and dispute network only among simulators.

## 5. Trust boundaries and strongest visible controls
Session cookie + CSRF + role scopes; API-key digest + scopes + GCRA limiter (fails open on DB error); per-resource org/env filters in services; HMAC on webhooks with timestamp windows and stored-bytes dedupe; signed provider/bank responses; DB roles (app role lacks DDL); console proxy path allowlist and header allowlist; edge origin HMAC (optional). Deployment facts (secrets, flag values, firewalling, Worker attachment, DB grants, Redpanda auth) are not source-visible.

## 6. Starting paths
`apps/api/main.py`, `apps/api/routes/{payments,payments_v2,admin,inbound,inbound_psp,seller_reconciliation}.py`, `packages/relaypay/{identity,payments,psp,provider_operations,ledger,merchant_balances,payouts,reconciliation,disputes,subscriptions,settlement_intelligence,risk_review,connectors,event_delivery,operations,analytics,agent_runtime,edge}`, `apps/{provider,bank,commerce,receiver,dispute_network,communication_network,merchant_site,worker,console,edge}`, `packages/relaypay_reconcile`, `packages/relaypay_sdk`, `infra/`, `.github/workflows/`, `compose*.yaml`, `Dockerfile*`.

## 7. Prior coverage
Run-2 (standard, commit 41f3774): 151 units, 0 confirmed, 24 needs_validation (since fixed, mitigated or documented in `docs/security/audits/2026-11-03/NEEDS-VALIDATION.md`), 1 rejected. Every prior unit's source changed, so all 151 are current work (`prior_covered_changed_source`, `prior_needs_validation`, `prior_blocked`); no same-source confirmed exclusions exist. 13 new units cover surfaces added since: reconcile preview, streamed and daily statement import, mismatch visibility, pagination cursors, body-limit middleware, edge bounded body, PSP adapters, SDK.

## 8. Companion selection
DATA-ISOLATION (multi-tenant/env/merchant scoping), PROTOCOLS-RPC-AND-MESSAGING (webhooks, poller, outbox), RESOURCE-EXHAUSTION (uploads, streams, limits), WEB-PROTOCOL-AND-AUTH (sessions, CSRF, API keys, forwarded headers), CLIENT-SIDE (console), CLOUD-AND-DEPLOYMENT (edge, compose, ingress), AI-AND-LLM (prompted fake providers), SUPPLY-CHAIN-AND-RELEASE (CI, images, lockfiles). Not selected: MEMORY-SAFETY-AND-BINARY (no native code), DESKTOP-MOBILE-AND-LOCAL-IPC (none present).
