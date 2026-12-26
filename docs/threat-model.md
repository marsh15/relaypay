# Threat model

## Scope and assets

The protected assets are tenant boundaries, opaque sessions and CSRF tokens, API-key material,
provider/webhook signing secrets, idempotency fingerprints and terminal bytes, financial journals,
merchant balances, settlement claims, event bytes/digests, and delivery/recovery leases. All data
is synthetic, but the sandbox preserves production-style integrity properties.

## Trust boundaries and controls

| Boundary | Principal risk | Implemented controls |
| --- | --- | --- |
| Browser → console/API | session theft, CSRF, open redirect, secret persistence | opaque HttpOnly SameSite cookies, Secure in production, CSRF on session mutations, narrow redirect allowlist, CSP/security headers, no local storage |
| Merchant API → RelayPay | tenant access, replay/key confusion, malformed money | peppered scoped API keys, route-aware idempotency fingerprint, strict DTOs, INR integer paise, tenant composite keys |
| RelayPay → provider | duplicated effect, forged/contradictory result | `SENT` commit before HTTP, unique stable key, mutation never resent, signed/schema/account/kind/amount/currency/reference validation |
| RelayPay → receiver | SSRF, tampering, duplicate consumer effect | exact configured URL allowlist, no redirects, timestamp+body HMAC, immutable event bytes/digest, receiver event-ID/digest deduplication |
| Workers → PostgreSQL | duplicate claims, stale acknowledgement | short transactions, `SKIP LOCKED`, random lease token, expiry/reclamation, shared idempotent finalizer |
| Tenant → evidence | cross-tenant records or secret leakage | organisation predicate on reads, admin-only session surface, `404` for foreign IDs, bounded collections, redacted key hints and safe error codes |
| Administrator → settlement | duplicate movement, cross-environment account, stale balance | session+CSRF, route-aware idempotency, composite tenant keys, merchant/capture row locks, unique immutable settlement item per capture |
| RelayPay → synthetic bank | duplicate transfer, forged result, ambiguous timeout | committed send evidence, one stable key per numbered attempt, lookup-only recovery, exact signed response validation, reservation retained under ambiguity |
| Provider → inbound webhook | forged payload, replay, duplicate event, processing outage | signature before parsing, bounded timestamp window, exact immutable bytes/digest, provider-event deduplication, leased attempts and dead letter |
| Connector credentials | plaintext disclosure, unsafe rotation, cross-environment use | AES-GCM ciphertext, digest-only comparison, show-once issuance, pending verification, explicit activation, composite tenant keys |
| Database roles | cross-database/schema access | distinct app/migrator roles, revoked public connect/create, isolated receiver schema, composite tenant foreign keys |

## Abuse resistance

Login and sensitive routes are rate limited with `Retry-After`. Evidence collections are capped at
100 rows. Provider control endpoints require a dedicated secret and are not routed by Caddy.
Settling, paying out, replaying a webhook, and changing fees, keys, members, connectors or beneficiaries
need an administrator's session. Every write also needs the session's CSRF token.

An operations analyst's session can take money from a customer. It can create a subscription of any amount
for an existing customer and report its charge as failed, and RelayPay charges that customer a day later. It
can also run a recovery charge that is due, and choose the settlement policy that forecasts use. The audit log
names who did each of these. Asking the provider about an operation again, working on mismatches and recording
what was done about a contradicted result cannot send a request twice or change a financial outcome.

The evidence recorded with a dispute goes to the card network, so fields and values that look like personal
data are refused.

## Residual risks

This project does not provide a WAF, managed secret store, hardware-backed keys, fraud controls,
multi-region consensus, disaster-recovery automation, audit-log export, malware scanning, or real
payment-network certification. Docker secrets and a managed database should replace environment
variables for any environment beyond a disposable portfolio sandbox. See [limitations](limitations.md).
## v0.11 agent safety additions

Agent-specific threats include cross-tenant tool arguments, prompt injection in evidence, raw PII in
streams or prompts, unbounded tool/model output, provider fallback after policy refusal, self-approval,
budget bypass, and duplicate broker effects. Controls are tenant scope injection, Pydantic-validated
read-only allowlists, PII tokens, explicit untrusted-data delimiters, byte/token/cost ceilings,
transport-only fallback, artifact-hash maker-checker constraints, PostgreSQL leases, and event dedupe.
At this checkout `ToolRegistry` (the read-only allowlist) and `ProviderRouter` (the fallback) are
tested but not wired into the application.

## v1.0.0 analytics and evaluation additions

Portfolio analytics introduce a read-only aggregation surface over existing authoritative tables:
the admin portfolio endpoint resolves the caller's scope through the same permission/tenant path as
every other admin route, returns aggregates only (no raw evidence), and emits no tenant identifiers
to Prometheus. Live-provider comparison is key-gated, release-only, PII-tokenizes question text
before any outbound call, and writes only aggregate quality/latency/cost rows to `output/v1/`; it
never runs in CI. The evaluation runner executes synthetic fixtures through real domain services in
an isolated synthetic organisation, so the adversarial suite (injection, cross-tenant access, PII,
permission escalation, duplicate effects) exercises the same production code paths without any real
data. Residual risk: analytics queries are organisation+environment-scoped but unpaginated by
design; they are bounded by the scale of a single synthetic tenant.
