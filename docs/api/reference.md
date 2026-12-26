# HTTP API reference

The API is a FastAPI application (`apps/api`, port 8000). The current OpenAPI document is
[`contracts/openapi/v2.0.0.json`](../../contracts/openapi/v2.0.0.json) (`info.version` `2.0.0`).
It describes 99 operations on 89 paths and is checked against the code by `make api-contract`.
`/api/v1` is frozen in [`api-v1-frozen.json`](../../contracts/openapi/api-v1-frozen.json), which no
script regenerates. The same command fails when a v1 route disappears, when what a client must send
changes (including inside a shared schema), or when a documented success answer changes. New routes,
fields in undocumented answers and error descriptions may still be added.
[`v0.9.0.json`](../../contracts/openapi/v0.9.0.json) is the v1.0.x document, kept for history.
`/metrics` is deliberately excluded from the contract. This page summarizes the surface; the OpenAPI
document is the contract for request and response shapes. A running API serves it at `/openapi.json`.
The interactive `/docs` and `/redoc` pages are off, because they load scripts from a CDN that the API's
own security headers refuse.

All amounts are integer paise in `INR`. Every response includes `X-Request-ID` (the inbound value is
echoed, otherwise generated). Every error uses `{"error": {"code", "message", "details"}}`, including
unknown routes, unreadable bodies and unexpected failures; see the [error catalog](error-catalog.md).
Request bodies are capped per service (2 MiB on the API); see [request size](error-catalog.md#request-size).

## Authentication

| Surface | Credential | Notes |
| --- | --- | --- |
| Merchant API `/api/v1/customers`, `payment_intents*`, `operations/{id}`, and `/api/v2/*` | `Authorization: Bearer rpk_{test\|live_like}_<prefix>.<secret>` | The key is bound to one environment and carries scopes. Missing scope returns `403 FORBIDDEN`. |
| Admin API `/api/admin/v1/*`, `/api/demo/*`, evidence, retry, delivery replay | Session cookie `relaypay_session` | Bearer-only requests get `403 ADMIN_SESSION_REQUIRED`. Every write also needs `X-CSRF-Token`. |
| Inbound events `/api/inbound/v1/connectors/{id}/events` | HMAC headers | See [below](#inbound-connector-events). |
| `/health/*` | none | |
| `/metrics` | none | `404` unless `OBSERVABILITY_ENABLED=true`. Keep it network-internal. |

**API keys.** Format `rpk_test_<8 base32>.<43 url-safe chars>` (`rpk_live_like_...` for the other
environment). Only a peppered HMAC-SHA256 digest and the public prefix are stored. A key has
versions: rotation creates a `PENDING` version, activation promotes it and revokes the previous
active one, and revocation revokes all versions. The secret is returned once, at creation or
rotation. Seeded keys carry `customers:write`, `payments:read`, `payments:write`.

**Sessions.** `POST /api/session/login` takes `{email, password, organisationId?}`. Passwords are
verified with Argon2id; an unknown email costs the same verification time. A user in several
organisations must pass `organisationId` (otherwise `409 ORGANISATION_CONTEXT_REQUIRED`). The
cookie is HttpOnly, `SameSite=Lax`, path `/`, eight hours, and `Secure` when
`APP_ENV=production`. The login response and `GET /api/session/me` return a `csrfToken`, an HMAC of
the session id, to send as `X-CSRF-Token`. [Working from a script](#working-from-a-script) shows the calls. Login is limited to 10 requests per 60 seconds per
client address, per API process. The address is `request.client.host`; Uvicorn takes it from
`X-Forwarded-For` only when the request comes from a trusted proxy (`FORWARDED_ALLOW_IPS`).

**Roles and scopes** (membership role to scopes):

| Role | Scopes |
| --- | --- |
| `ORGANISATION_ADMIN` | `admin`, `members:write`, `keys:write`, `operations:write` |
| `DEVELOPER`, `VIEWER` | `technical:read`, `financial:read` |
| `OPERATIONS_ANALYST` | `technical:read`, `financial:read`, `workflows:write` |
| `APPROVER` | `technical:read`, `financial:read`, `approvals:write` |

`admin` includes every other scope. Some commands ask for the role itself:

- **An administrator or an operations analyst** asks the provider again about an operation in review
  (`retry_lookup`), works on reconciliation mismatches, retries a failed reconciliation run, and resolves a
  contradicted result. `workflows:write` also covers subscriptions and their recovery charges, settlement policies, and dispute and risk cases.
- **Only an administrator** changes API keys, members, connectors, merchant accounts, fees and beneficiaries,
  imports statements, settles, pays out, replays webhooks and runs the demo scenario.

`PLATFORM_ADMIN` (a user attribute, not a membership role) is required only to create
organisations. Cross-tenant and cross-environment identifiers return `404 RESOURCE_NOT_FOUND`. The
session-only evidence route is the exception: it finds a payment in any of the organisation's
environments and names that environment.

Since December 2026 the evidence `status` is the payment's own, so a voided, expired, failed or
partially refunded payment reads `CANCELLED`, `EXPIRED`, `FAILED` or `PARTIALLY_REFUNDED`. Before, it
read `CAPTURED`, `AUTHORIZED` or `CREATED`. A posting's `journalId` is the journal's public `jrn_` id.

## Idempotency

Financial commands on the merchant API require an `Idempotency-Key` header (1 to 255 characters):
`POST /payment_intents`, `/authorize`, `/capture`, `/refunds`. `POST /customers` does not use one: if
its response is lost, repeat it, and the `409` names the customer that exists in `details.customerId`.

- The key is hashed with `IDEMPOTENCY_KEY_PEPPER`. The request fingerprint covers API version,
  method, route template, path parameters, and canonical body. The same key with a different
  fingerprint returns `409 IDEMPOTENCY_KEY_REUSED`.
- A replay of a terminal command returns the stored status, headers, and bytes unchanged, with
  `Idempotency-Replayed: true`. A replay of a command still in flight returns the current `202`
  envelope `{operationId, resourceId, status, reviewReason}`. Before that it asks the provider again,
  so repeating a command refreshes a pending payment. Repeats made before the next scheduled lookup
  that learn nothing are not recorded and do not bring the operation closer to review.
- Several compatible keys on a capture converge on one provider operation; when it finalizes,
  every key replays identical bytes ([ADR-001](../adr/001-route-aware-idempotency.md)).
- There is no key expiry.
- Admin routes that take an `Idempotency-Key` declare it as a plain required header, so a missing
  key there is a `422 VALIDATION_ERROR`, not `400 IDEMPOTENCY_KEY_REQUIRED`. Settlement policies,
  settlement forecasts, risk annotations and fee schedules store their answer with the key: a repeat
  returns the same bytes with `Idempotency-Replayed: true` even when things have changed since, so a
  late retry never brings an old policy back.

## Pagination

List endpoints return `{"data": [...], "nextCursor": ...}`, ordered by `createdAt` then `id`
descending. Query parameters: `limit` (1 to 100, default 25), `after` (opaque cursor), and
`merchantReference` on payment intents. Cursors are HMAC-signed and bound to the filters; a
malformed, tampered, or mismatched cursor returns `400 INVALID_CURSOR`. Clients must not decode
or construct cursors. Some admin list routes cap results at 500 rows instead of paginating.

## Merchant API (`/api/v1`)

| Method and path | Scope | Idempotency-Key | Result |
| --- | --- | :---: | --- |
| `POST /customers` | `customers:write` | no | `201` `{id, merchantCustomerReference, displayName}`; duplicate reference is `409` with `details.customerId` |
| `POST /payment_intents` | `payments:write` | yes | `201` `{id, customerId, merchantReference, amount, currency, status}` |
| `GET /payment_intents` | `payments:read` | no | Page of summaries with `authorizationStatus` and `captureStatus` |
| `GET /payment_intents/{id}` | `payments:read` | no | `{id, merchantReference, amount, currency, authorizationStatus, captureStatus, capturedAmount, reservedOrRefundedAmount, refundableAmount}` |
| `POST /payment_intents/{id}/authorize` | `payments:write` | yes | `200` terminal or `202` unresolved operation envelope |
| `POST /payment_intents/{id}/capture` | `payments:write` | yes | `200` terminal or `202` unresolved; requires a succeeded authorization |
| `POST /payment_intents/{id}/refunds` | `payments:write` | yes | `200` terminal or `202` unresolved; amount may not exceed the capture minus existing refunds; a `merchant_refund_reference` already used is `409` with `details.refundId` |
| `GET /operations/{operation_id}` | `payments:read` | no | Current operation envelope |

`POST /payment_intents` takes `customer_id` (`cus_` plus 32 hex), `merchant_reference`, and
`amount`. Authorize and capture take an empty JSON object; capture is always for the full
authorized amount. Public identifiers are prefixed (`cus_`, `pay_`, `op_`, `cap_`, `ref_`,
`evt_`, `jrn_`).

Command endpoints dispatch to the provider after the transaction commits. They return `200`
with the stored terminal response when synchronous finalization succeeds, or `202` while the
outcome remains unresolved; read the operation or payment to follow recovery. Repeating a
command for an operation in `REQUIRES_REVIEW` returns its `202` envelope and changes nothing:
RelayPay's own lookups, a provider webhook or an operator's `retry_lookup` resolves it.
Operation status is one of `PROCESSING`, `SUCCEEDED`, `FAILED`, `REQUIRES_REVIEW`.

## Session API

| Method and path | Auth | Purpose |
| --- | --- | --- |
| `POST /api/session/login` | none (rate limited) | Create a session |
| `GET /api/session/me` | session | The session's user, organisation (`organisationId`, `organisationName`), organisation role and `csrfToken` (read-only) |
| `POST /api/session/logout` | session + CSRF | Revoke the session |
| `GET /api/v1/payment_intents/{id}/evidence` | session | Redacted evidence bundle: the payment's environment and status, its resources (including a void), idempotency records, provider operations and attempts, operation history, ledger, events, recipients, deliveries and delivery attempts. Each step carries its time. Capped at 100 rows per collection, except that a listed journal's postings are always complete |
| `POST /api/v1/operations/{id}/retry_lookup` | session + CSRF + org admin or analyst | One more status lookup for an operation in `REQUIRES_REVIEW`; never resends the mutation |
| `GET /api/v1/webhook_deliveries/{id}` | session | Delivery with its event, endpoint version, and up to 100 attempts |
| `POST /api/v1/webhook_deliveries/{id}/replay` | session + CSRF + org admin | New delivery from a `DELIVERED` or `DEAD_LETTER` one |
| `POST /api/demo/scenarios`, `GET /api/demo/scenarios/{id}` | session (+ CSRF, org admin for POST) | Run and read the lost-response scenario; `201` on create |

## Admin API (`/api/admin/v1`)

Session authentication; writes require CSRF. `{E}` is
`/api/admin/v1/environments/{environment_id}`. Roles are checked in the handlers and the service
layer (see `apps/api/routes/admin/`, one module per area); the table lists the permission where the handler states it.

### Working from a script

Sign in, keep the cookie, and send the token with every write. This prints an account's balances and pays
out 100 rupees from it, on the development stack (it needs `jq`):

```bash
API=http://localhost:8000 JAR=$(mktemp)
CSRF=$(curl --fail-with-body -sS -c "$JAR" $API/api/session/login -H 'Content-Type: application/json' \
  -d '{"email":"admin@northstar.test","password":"RelayPay-Northstar-2026!"}' | jq -r .csrfToken)
E=$API/api/admin/v1/environments/$(curl -sS -b "$JAR" $API/api/admin/v1/environments |
  jq -r '.[] | select(.type == "TEST").id')

ACCOUNT=$(curl -sS -b "$JAR" "$E/merchant-accounts" | jq -r '.[0].id')
curl -sS -b "$JAR" "$E/merchant-accounts/$ACCOUNT/balances"

BENEFICIARY=$(curl --fail-with-body -sS -b "$JAR" "$E/beneficiaries" \
  -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' \
  -d '{"reference":"rent","displayName":"Rent","bankAccountReference":"synthetic-4821"}' | jq -r .id)
curl --fail-with-body -sS -b "$JAR" "$E/payouts" \
  -H "X-CSRF-Token: $CSRF" -H 'Idempotency-Key: rent-january' -H 'Content-Type: application/json' \
  -d "{\"merchantAccountId\":\"$ACCOUNT\",\"beneficiaryId\":\"$BENEFICIARY\",\"amount\":10000,\"currency\":\"INR\"}"
```

The payout answers `202` while the bank's answer is awaited. Send the same key again to read how it went.
`409 INSUFFICIENT_PAYOUT_BALANCE` means that nothing is settled yet:
`POST {E}/merchant-accounts/{id}/settlements` moves captured money to the available balance.

### Routes

| Area | Routes under `{E}` unless noted | Notes |
| --- | --- | --- |
| Environments, tenancy | `GET /api/admin/v1/environments`; `POST /api/admin/v1/organisations` (platform admin); `GET`/`PUT /api/admin/v1/memberships` | `PUT` needs `ORGANISATION_ADMIN`; it can attach only a user with no organisation yet (a user who belongs to another organisation answers 404 like an unknown email; a platform admin can attach them). `409 LAST_ORGANISATION_ADMIN` when no active administrator would remain |
| API keys | `POST /api-keys`, `POST /api-keys/{id}/rotate`, `/versions/{n}/activate`, `/revoke`, `PATCH /api-keys/{id}/scopes` | `ORGANISATION_ADMIN`; audited. Scopes are `customers:write`, `payments:read` and `payments:write`; anything else is `422` |
| Generic lists | `GET /operations/{resource}` | Cursor-paginated lists over an allowlist of resources. [What each list says](#operator-lists) |
| Find a payment | `GET /records/{id}` | `{id, paymentIntentId}`: the payment that an operation (`op_`), authorization (`auth_`), capture (`cap_`), void (`vod_`), refund (`ref_`), event (`evt_`) or webhook delivery (`del_`) belongs to. Anything else, or an id of another environment, is `404` |
| Review queue | `GET /operations/provider-operations?status=REQUIRES_REVIEW` | Provider operations with their kind, amount, payment, attempts and review reason. `retry_lookup` asks the provider about one now |
| Contradicted results | `GET /operations/contradictions?status=OPEN`, `POST /contradictions/{id}/resolve` | Finished results that later evidence contradicted, newest first: `action`, `targetType`, `targetId`, `details`, `status` (`OPEN` or `RESOLVED`) and, once resolved, `resolutionNote`, `resolvedBy` and `resolvedAt`. Each needs a person ([runbook](../operations/runbook.md#contradicted-results)), who resolves it with `{note}` (1 to 1000 characters; `204`). Both the entry and the note are audit entries, so neither changes; a second resolution is `409 CONTRADICTION_ALREADY_RESOLVED` |
| Payment investigation | `GET /operations/payments?status=captured`, `?merchantReference=` | Optional filters; the cursor binds to them. Each payment shows its amount, `capturedAmount`, and `unverified`: the kind of a request whose result is not known yet (`CAPTURE`, for example), which the status alone does not show |
| Ledger investigation | `GET /operations/journals`, `GET /journals/{id}` | Journals with their amount and the payment or payout they book, and the postings of one with `debitTotal`, `creditTotal`, and `balanced` |
| Fee schedules | `GET /operations/fee-schedules`, `POST /merchant-accounts/{id}/fee-schedules` | `POST` needs `ORGANISATION_ADMIN` and an `Idempotency-Key`, is audited, and appends the account's next version: `{mdrBps, fixedPaise?, gstBps?, minFeePaise?, maxFeePaise?, effectiveFrom?}` (GST defaults to 1800, 18 %; it starts now unless `effectiveFrom` is later). Versions are never edited. Captures pay the highest version whose `effectiveFrom` has passed when they are requested, which the list marks `IN_EFFECT`; `SCHEDULED` starts later, and `REPLACED` no longer applies, or never will because a higher version starts first |
| Merchant accounts and balances | `GET`/`POST /merchant-accounts`, `GET /merchant-accounts/{id}/balances`, `/balance-transactions`, `POST /merchant-accounts/{id}/settlements` | Settlement takes an `Idempotency-Key` and moves every succeeded, unsettled capture. Accounts are listed with the default one first, then newest first; balance transactions newest first; both at most 500 |
| Payouts | `GET`/`POST /beneficiaries`, `GET`/`POST /payouts`, `POST /payouts/{id}/attempts`, `GET /operations/payouts?status=` | Create and retry take an `Idempotency-Key`. Repeating the create request answers with the payout as it is now, including a retry in progress. The plain lists are newest first, at most 500. `/operations/payouts` adds the beneficiary's name and the number of the current attempt |
| Reconciliation | `POST /statement-imports` (multipart: `provider`, `sourceReference`, `sourceFormat` CSV or JSON, `periodStart`, `periodEnd`, and the file as `statement`), `POST /statement-imports/stream` (raw CSV body, see below), `GET /reconciliation-runs[/{id}]`, `POST /reconciliation-runs/{id}/retry`, `GET /reconciliation-mismatches[/{id}]` (`?status=`, `?runId=`), `POST .../{id}/acknowledge`, `/resolve`, `/evidence-versions` | [Runs](#reconciliation-runs) show what each import led to. A mismatch names its run and statement (`runId`, `sourceReference`), its payment (`paymentIntentId`, `merchantReference`), and the two amounts, `statementAmount` and `recordedAmount`, in paise; each is `null` when that side has no such record. The multipart statement file is capped at 1 MiB and 10,000 items; mismatches are listed newest first, at most 500, and one mismatch carries its last 20 evidence versions; the whole request is capped at 2 MiB (`REQUEST_BODY_TOO_LARGE`, see [error catalog](error-catalog.md#request-size)) |
| Connectors | `POST /connector-versions`, `.../{id}/verify`, `.../{id}/activate` | Verify and activate return `204`. Verify names the connector's own `kind` and checks the health of the platform's configured service of that kind. It never calls the version's own `baseUrl`, so it says nothing about that address. An unreachable service is recorded as a failed check and answers `409` |
| Disputes | `GET`/`POST /disputes`, `GET /disputes/{id}`, `POST .../agent-drafts`, `.../drafts`, `.../packages`, `GET /dispute-packages/{id}/download`, `POST .../submit` | [Recording and answering a dispute](#disputes). Submit needs `workflows:write` and a session user. Freezing an unchanged draft again returns the pending package, or a new one that withdraws it when the payment has changed, for example after a refund |
| Subscription recovery | `GET`/`POST /subscriptions`, `POST /subscriptions/{id}/invoices`, `POST /subscription-invoices/{id}/failures`, `GET /recovery-cases[/{id}]`, `POST /recovery-actions/{id}/execute`, `POST /recovery-cases/{id}/opt-outs` | Reads need `financial:read`; writes `workflows:write`, and each is an audit entry that names who asked, because a reported failure can lead to a charge a day later. A case names its customer, plan and amount; one case also has the `failedAttempt` that opened it, the customer's `consentChannels`, and its actions. [Reporting an attempt](#recurring-payment-attempts) explains unknown outcomes |
| Settlement intelligence | `GET`/`POST /settlement-policies`, `POST /merchant-accounts/{id}/settlement-forecasts`, `GET /settlement-forecasts[/{id}]`, `GET`/`POST /settlement-questions`, `GET /settlement-questions/{id}` | Questions take an `Idempotency-Key`. A policy only changes forecasts and answers, not settlements; an account without one gets the default (17:00, T+1, weekends skipped) when a forecast or a question needs it, and the audit log names whose request that was. [Settlement answers](#why-is-todays-settlement-lower) lists the numbers |
| Risk review | `GET`/`POST /risk-reviews`, `GET /risk-reviews/{id}`, `POST .../annotations`, `POST .../escalation/disposition` | Disposition needs `approvals:write`, a note, and one of `REJECT_ONBOARDING`, `REQUEST_DOCUMENTS` and `CLOSE_NO_ACTION`. A review carries its annotations, and its escalation says who decided and why |
| Workflows and approvals | `GET /workflow-runs[/{id}]`, `POST /approval-requests/{id}/decisions` | Decisions need `approvals:write` and a different user than the maker. A run names what it worked for in `source` (`type`, `id`); a step that was not needed is `SKIPPED` |
| Analytics | `GET /analytics/portfolio` | `technical:read` |
| Reconciliation preview | `POST /api/admin/v1/reconcile/preview` | Session and CSRF. Multipart `settlement` and `orders` CSVs, optional `mapping` or `format`; 5 MiB of files, 50,000 rows per CSV. Nothing is stored; not in the OpenAPI document |

### Streamed statement import

`POST /api/admin/v1/environments/{id}/statement-imports/stream?sourceReference=...&periodStart=...&periodEnd=...`
takes the statement as the raw request body (CSV, header row first) and needs the session CSRF
header. The body is spooled to disk while it is hashed and then loaded with `COPY`, so memory does
not grow with the file; the cap is 512 MiB and 10 million items, and this one route is exempt from
the 2 MiB body cap. The header is the multipart CSV schema (`providerItemId, stableKey,
operationKind, amount, currency, status, occurredAt`), optionally followed by `feeAmount,
taxAmount`. The import is one transaction: a rejected statement leaves nothing behind, and a
rejection names the row and field but never echoes the value. It returns `201` with `{id, runId,
runStatus, algorithmVersion: 2, sha256}`, or `200` with the same body when the same
`sourceReference`, period and bytes are sent again. Different bytes or a different period under a
known reference are `409 STATEMENT_SOURCE_CONFLICT`, on both import routes.

Manual imports on both routes refuse a `sourceReference` that starts with `auto:` or `auto-scoped:`
(`422 INVALID_STATEMENT`), because the daily import uses those names to record a finished day. A JSON
statement item may carry `feeAmount` and `taxAmount`, both or neither; such a statement is matched by
algorithm 2, which is the one that compares fees.

Streamed imports are matched by algorithm 2 in chunks of 50,000 ordinals, resumable after a crash. The worker matches streamed runs in 5,000-row chunks and hands a run back once a two-second tick budget is spent, so a large import finishes over several ticks instead of holding up recovery, payouts and deliveries for every tenant. Runs take turns: the one that has waited longest since it last advanced goes next, so a small import finishes while a large one is still in progress.
It reports the algorithm-1 mismatch types plus `FEE_MISMATCH` and `TAX_MISMATCH` (the statement's
fee or tax differs from what RelayPay charged at capture) and `TIMING` (the statement time is more
than a day from when RelayPay recorded the operation). Algorithm-1 runs stay readable and keep
their own types. Evidence from both algorithms carries the two times, as `statementItem.occurredAt`
and `providerOperation.createdAt`. An operation RelayPay failed with `PROVIDER_EFFECT_NOT_FOUND` is
not reported as `MISSING_PROVIDER_TRANSACTION`: the provider signed that it never received it, so its
statement is right to leave it out.

### Reconciliation runs

`GET {E}/reconciliation-runs?limit=50` lists runs newest first (`limit` 1 to 100, `financial:read`),
and `GET {E}/reconciliation-runs/{id}` reads one:

```json
{
  "id": "rrun_...", "status": "COMPLETED", "algorithmVersion": 2,
  "statementImportId": "stmt_...", "provider": "PAYMENT_PROVIDER",
  "sourceReference": "auto-scoped:2026-12-24", "sourceFormat": "CSV",
  "periodStart": "2026-12-24T00:00:00+00:00", "periodEnd": "2026-12-25T00:00:00+00:00",
  "itemsProcessed": 120, "itemsTotal": 120, "matchedCount": 118, "mismatchCount": 3,
  "mismatchTypes": {"AMOUNT_MISMATCH": 2, "TIMING": 1},
  "errorCode": null,
  "createdAt": "...", "startedAt": "...", "completedAt": "..."
}
```

`status` is `PENDING`, `RUNNING`, `COMPLETED` or `FAILED`. A failed run has `errorCode`
`RECONCILIATION_FAILED` and the counts of the chunks it committed. `matchedCount` and `mismatchCount`
are `null` for algorithm-1 runs completed before those counts were stored. One statement item can
have several mismatches, and an operation missing from the statement adds one without an item, so the
two counts need not add up to `itemsTotal`.

`POST {E}/reconciliation-runs/{id}/retry` (administrator or analyst, CSRF, audited) queues a `FAILED` run
again and answers `202` with the run. A streamed run resumes after its last committed chunk. Any
other status is `409 RECONCILIATION_RUN_NOT_FAILED`.

### Disputes

`POST {E}/disputes` (administrator or analyst) records a dispute that the card network opened against a
captured payment:

```json
{
  "paymentIntentId": "pay_...", "networkDisputeId": "network-8841", "reasonCode": "PRODUCT_NOT_RECEIVED",
  "amount": 40000, "dueAt": "2027-01-08T18:30:00Z",
  "evidence": {"deliveryStatus": "DELIVERED", "deliveryProof": "pod-778"}
}
```

It answers `201 {id, status}`, or `200` when the same dispute is already recorded. `amount` may not exceed
what was captured, and `dueAt` needs a time zone. `evidence` is what the merchant knows, by the fields the
reason asks for. It becomes the snapshot that every draft cites, so it cannot be changed afterwards.
The same `networkDisputeId` with any other detail is `409 DISPUTE_REFERENCE_REUSED`.

| `reasonCode` | Fields of `evidence` |
| --- | --- |
| `FRAUD` | `authenticationResult`, `customerCommunication` |
| `PRODUCT_NOT_RECEIVED` | `deliveryStatus`, `deliveryProof` |
| `NOT_AS_DESCRIBED` | `invoice`, `productDescription` |
| `DUPLICATE` | `relatedPaymentId` |
| `CREDIT_NOT_PROCESSED` | `refundStatus` |
| `OTHER` | `customerCommunication` |

`GET {E}/disputes/{id}` shows the payment, the evidence, the drafts, and for each package its draft (`draftId`), when
it was frozen, by whom, how it was decided and how its submission went. `makerIsCurrentUser` says that you froze it, so
somebody else has to decide. The package is a ZIP of `response.html`, the answer with the facts it cites and
what the provider signed about the payment, and `payment-evidence.json`.

### Recurring payment attempts

`POST {E}/subscription-invoices/{id}/failures` records one attempt by its `providerAttemptId`.
`outcome` `VERIFIED_FAILED` starts recovery, once per invoice. `TRANSPORT_UNKNOWN` starts nothing and
answers `status: "LOOKUP_REQUIRED"`. Look the attempt up at the provider, then report the same
`providerAttemptId` again with `VERIFIED_FAILED` or `VERIFIED_SUCCEEDED`. The second report is stored
beside the first. A success marks the invoice paid and closes its recovery case; without a case the
answer is `status: "PAID"`. After that, a different report for the same id is
`409 RECURRING_ATTEMPT_CONFLICT`.

In `GET {E}/recovery-cases/{id}`, the `responseCode` of a `CANCELLED` action is the reason it was
cancelled: the case's own `terminationReason`, `POLICY_EXPIRED` when it no longer fitted the recovery
window, `NON_RETRYABLE_FAILURE` when a decline ended the charges, or `NOT_FOUND` when a send never
reached the network. Older rows have no reason.

### Why is today's settlement lower

The answer to this question compares what the day's settlement runs credited, after the merchant's
receivable was repaid, with the day's last forecast. `numbers.settlementDelta` is
`actualSettlement - forecastExpectedSettlement`, in paise, and these numbers explain it:

| Number | Meaning |
| --- | --- |
| `lateRefundTotal` | Taken back by refunds after the forecast |
| `lateCaptureTotal` | Settled that day from captures made after the forecast and before the cutoff |
| `afterCutoffCaptureTotal` | Settled that day from captures made after the cutoff |
| `settledBeforeForecastTotal` | Settled that day before the forecast was recorded |
| `settledEarlierTotal` | In the forecast, but already settled on an earlier day |
| `notSettledTotal` | In the forecast, but not settled by that day's runs |
| `actualReceivableOffsetTotal` | Kept back by the day's runs to repay receivable from refunds |
| `receivableOffsetDelta` | That amount less the offset the forecast expected |
| `unexplainedDelta` | Whatever is left; the narrative says so when it is not zero |

The first six also have a `...Count`. The difference is `lateCaptureTotal + afterCutoffCaptureTotal +
settledBeforeForecastTotal - lateRefundTotal - settledEarlierTotal - notSettledTotal -
receivableOffsetDelta + unexplainedDelta`. Without a forecast the baseline is zero, so
`settlementDelta` equals `actualSettlement`, and of this table only `actualReceivableOffsetTotal` is
given.

### Operator lists

`GET {E}/operations/{resource}` serves `payments`, `provider-operations`, `payouts`, `settlements`,
`beneficiaries`, `merchant-accounts`, `fee-schedules`, `journals`, `reconciliation`, `contradictions`,
`outbound-webhooks`, `dead-letters`, `inbound-webhooks`, `connectors`, `api-keys`, `audit-logs`, `usage` and
`operational-metrics`. Some rows say more than their names suggest:

- `outbound-webhooks` and `dead-letters` name the event, its payment or payout, the last failure
  (`lastErrorCode`) and how the newest replay went (`replayStatus`).
- `audit-logs` includes the organisation's own events (sign-ins, memberships), marked
  `scope: "ORGANISATION"`, and `actorName` is the person or API key that acted.
- `api-keys` lists each key's versions with their public prefix, status and last use, which traces a leaked
  prefix to its key.

The payment status filter accepts `created`, `requires_action`, `authorised`, `captured`,
`partially_refunded`, `refunded`, `failed`, `expired`, and `cancelled`. `provider-operations` and
`payouts` accept `PROCESSING`, `REQUIRES_REVIEW`, `SUCCEEDED` and `FAILED`; `fee-schedules` accepts
`IN_EFFECT`, `SCHEDULED` and `REPLACED`; `contradictions` accepts `OPEN` and `RESOLVED`. `payments`,
`payouts`, `settlements` and `fee-schedules` also accept `merchantAccountId`, and `payments` accepts an
exact `merchantReference`. An unknown status, a filter the resource does not have, or any other query
parameter returns `422 VALIDATION_ERROR`, so a misspelt filter never answers with every record. A missing or foreign environment, merchant account or journal returns
`404 RESOURCE_NOT_FOUND`. Payment and journal investigation
reads use the same session and tenant/environment scope as the existing generic lists.

## Inbound connector events

`POST /api/inbound/v1/connectors/{connector_id}/events` accepts provider-originated events for a
connector. Headers: `X-Provider-Event-ID`, `X-Provider-Timestamp` (Unix seconds), and
`X-Provider-Signature`, the hex HMAC-SHA256 of `"<timestamp>." + raw body` (an optional `v1=`
prefix is accepted) keyed with `COMMERCE_CONTROL_SECRET`. Timestamps outside
`INBOUND_WEBHOOK_REPLAY_SECONDS` (default 300) are rejected. The body cap runs first; the signature
is checked before the body is parsed. Accepted bytes are stored once and processed by the poller
([backlog](../operations/runbook.md#inbound-connector-event-backlog)). Response `202`; a
byte-identical replay returns `200` with `Inbound-Replayed: true`; the same provider event id with
different bytes returns `409 WEBHOOK_EVENT_CONFLICT`. The body names a linked payment as
`{"paymentId", "type"}`, and three types change the synthetic store: `payment.captured.v1`,
`payment.failed.v1` (frees the linked amount for another payment) and `refund.succeeded.v1`. A refund
may carry `refundedAmount`, the total refunded so far in paise; while that is below the linked amount
the order stays paid. Without it the refund counts as full. The signature does not cover
`X-Provider-Event-ID`, so the same signed timestamp and body under a different event id is also a
replay of the stored event (`200`, `Inbound-Replayed: true`). Admission requires an `ACTIVE`
connector and the shared secret; revoking one connector version does not withdraw inbound
admission. When `EDGE_ORIGIN_SIGNATURE_REQUIRED=true`
this path (like `/api/v1*`) also requires the edge origin signature.

## Inbound PSP webhooks

`POST /api/inbound/v1/psp/{provider}` receives signed webhooks from a payment provider. The path
segment is upper-cased, and only `SIMULATOR` (the provider simulator) has an adapter wired. Any
other value returns `404 PSP_PROVIDER_UNSUPPORTED` before the body is parsed. The Razorpay and
Cashfree adapters exist as code only and are not routed; see [limitations](../limitations.md).
When `EDGE_ORIGIN_SIGNATURE_REQUIRED=true`, this path also requires the edge origin signature.

| Header | Value |
| --- | --- |
| `X-Provider-Event-Id` | Provider event id; must equal the body's `eventId` |
| `X-Provider-Timestamp` | Unix seconds |
| `X-Provider-Signature` | `v1=` (the prefix is optional) plus the hex HMAC-SHA256 of `"<timestamp>." + raw body`, keyed with `PROVIDER_WEBHOOK_SECRET` |

The body is a simulator envelope, `{eventId, eventType: "effect.updated", occurredAt, effect}`, where
`effect.stableKey` names the operation. Unknown top-level fields are rejected.

The checks run in this order, after the API body cap. The body is not parsed until the signature passes.

1. All three headers present (`401 PSP_WEBHOOK_HEADERS_MISSING`), and the event id at most 128
   characters (`400 INVALID_WEBHOOK_EVENT_ID`).
2. Timestamp is plain Unix-seconds digits (`401 INVALID_WEBHOOK_TIMESTAMP`).
3. Replay window: `|now - timestamp|` is at most `PSP_WEBHOOK_REPLAY_SECONDS` (default 300, minimum
   30). The window is symmetric, so a timestamp in the future is refused too
   (`401 WEBHOOK_REPLAY_WINDOW_EXCEEDED`).
4. Signature, compared in constant time (`401 INVALID_WEBHOOK_SIGNATURE`).
5. Envelope valid, with a printable `effect.stableKey` of at most 128 characters
   (`400 INVALID_PSP_EVENT`), and body `eventId` equal to the header
   (`400 PSP_EVENT_ID_MISMATCH`).
6. Dedupe on `(provider, provider_event_id)`. The same bytes are a replay. Different bytes are a
   conflict (`409 PSP_EVENT_CONFLICT`).

The replay window also applies to redeliveries. A byte-identical redelivery whose timestamp is
outside the window is refused with `401`, even though its event is already stored.

Response `200 {"id", "replayed", "status"}`. `id` is the `pev_` public id. `replayed` is `false` for a
new event, and `true` for a redelivery, in which case `status` is the stored row's status. A new
event's `status` is `PENDING` when its stable key matches exactly one provider operation, and
`UNMATCHED` otherwise. Acceptance changes no operation. The poller applies stored events every second
(`apply_psp_events`). See the [runbook](../operations/runbook.md#psp-inbox) for each status.

## Merchant webhooks (RelayPay to the receiver)

Events are created once, in the transaction that makes the fact true:

| Type | When | `data` |
| --- | --- | --- |
| `payment.authorized.v1`, `payment.captured.v1`, `refund.succeeded.v1` | the operation finalizes successfully | `amount, currency, operationId, paymentIntentId, resourceId` |
| `payment.cancelled.v1` | a void succeeds | the same fields |
| `payment.failed.v1` | an authorization or capture is verifiably declined | the same fields plus `failureCode` |
| `payment.expired.v1` | an authorization hold lapses without a capture (local; no provider operation) | `amount, currency, paymentIntentId` |
| `payout.succeeded.v1` | the bank verifiably paid a payout | `amount, currency, payoutId` |

A declined void or refund changes nothing the merchant can see, so it emits no event. The body is
canonical JSON: `{id, type, schemaVersion: 1, occurredAt, data}`. An endpoint receives only the
types it subscribed to.

Delivery is a `POST` to `{RECEIVER_BASE_URL}/webhooks/relaypay` (the only URL the transport will
call; redirects are not followed) with:

| Header | Value |
| --- | --- |
| `X-RelayPay-Event-Id` | `evt_...` |
| `X-RelayPay-Timestamp` | Unix seconds |
| `X-RelayPay-Signature` | `v1=` plus hex HMAC-SHA256 of `"<timestamp>." + exact event bytes`, keyed with the endpoint version's secret |

Endpoint secrets are stored AES-256-GCM encrypted. A `2xx` acknowledges; `408`, `429`, `5xx`, and
transport errors retry; any other status, including a `3xx` (redirects are not followed), is
permanent. A delivery makes at most 8 attempts in total, then goes to `DEAD_LETTER`. An unreadable
secret dead-letters immediately.

Retry *n* (after *n* failed attempts) waits a uniformly random delay in
`[0, min(3600, 5 * 2^(n-1))]` seconds (full jitter, reproducible per delivery and attempt). With 8
attempts the ceilings are 5, 10, 20, 40, 80, 160 and 320 seconds, so the 3600-second cap is never
reached. The worst-case total across the schedule is 635 seconds (about 10.6 minutes). The poller
claims due deliveries every second, up to 50 per tick, under a 30-second lease. The transport times
out after 3 seconds.

The transport calls only `{RECEIVER_BASE_URL}/webhooks/relaypay`. Any other destination is refused
before sending. The refusal is recorded as `WEBHOOK_TRANSPORT_ERROR` and retried like a transport
error.

The receiver rejects a bad or missing timestamp, a timestamp more than 300 seconds from its clock, a
bad signature, invalid JSON, and a body `id` that differs from the header, all with
`401 INVALID_WEBHOOK`. It returns `200 {received, eventId, duplicate}`, with `duplicate: true` for a
repeat of the same bytes, and `409 EVENT_CONTRADICTION` for the same event id with a different
digest. Verification code: `packages/relaypay_sdk/webhooks.py`.

## Simulator endpoints

These are internal to the compose network. Business endpoints are unauthenticated; `/control/*`
requires the matching `X-*-Control` secret header.

| Service | Endpoints |
| --- | --- |
| provider `:8001` | `POST /v1/effects`, `GET /v1/effects/{stable_key}?account_id=`, control: `POST /control/faults`, `POST /control/chaos`, `GET /control/effects/{stable_key}/proof`, `POST /control/statements`, `POST /control/statements/stream`, `POST /control/fee-terms`. The stream sends one JSON row per line and ends with `{"endOfStatement": true, "itemCount": n}`; the daily import refuses a stream without that line or with a different count, so a statement cut short by a provider error is fetched again rather than imported as whole. Faults: `LOSE_RESPONSE`, `DECLINE`, `MALFORMED`, `UNSIGNED`, `MISMATCHED`, `PENDING`, `SLOW_RESPONSE`, `UPI_COLLECT`. `POST /control/fee-terms` (`{accountId, mdrBps, fixedPaise, gstBps}`, or only `accountId` to clear) makes later statement exports carry `feeAmount` and `taxAmount` on every successful capture (null on a capture too small to bear the fee and tax), computed like RelayPay's own fee (basis points of the amount plus a fixed amount, tax on the fee, half-up); terms that differ from a merchant's schedule yield `FEE_MISMATCH` and `TAX_MISMATCH`. A chaos profile (basis points per aspect, plus `seed`) draws each decision from `sha256(seed\|stable key\|aspect)`; one-shot faults win. With `PROVIDER_WEBHOOK_URL` set, every effect pushes one signed `effect.updated` webhook; see [provider chaos and push](#provider-chaos-and-push) |
| bank `:8003` | `POST /v1/transfers`, `GET /v1/transfers/{stable_key}`, control: `POST /control/faults` (`LOSE_RESPONSE`, `DECLINE`, `PENDING`), `GET /control/signing-digest` |
| commerce `:8004` | control-secret protected: `POST /v1/orders`, `/v1/orders/{id}/payment-links`, `/v1/events/{id}`, `GET /control/credential-digest` |
| dispute network `:8005` | `POST /v1/submissions`, `GET /v1/submissions/{stable_key}` |
| recovery network `:8006` | `POST /v1/messages`, `POST /v1/payment-retries`, and `GET` lookups by stable key |
| merchant site `:8007` | `GET /v1/sites/{site_ref}/snapshot` |
| receiver `:8002` | `POST /webhooks/relaypay`, `GET /health/ready` |

### Provider chaos and push

`POST /control/chaos` (header `X-Provider-Control`, the `PROVIDER_CONTROL_SECRET`) installs a seeded
profile for one account and returns `204`. A wrong or missing secret returns `401 UNAUTHENTICATED`.
An unknown field or an out-of-range value returns `422 VALIDATION_ERROR`. Fields, in camelCase:

| Field | Range | Effect |
| --- | --- | --- |
| `accountId` | required | Provider account public id |
| `enabled` | boolean, default `true` | `false` removes the account's profile |
| `seed` | 0 to 2^62, default 0 | Seed for every draw |
| `errorBeforeBps` | 0 to 10000 | `503` before anything is committed; no effect is created |
| `errorAfterBps` | 0 to 10000 | Commits the effect, then `503` |
| `loseResponseBps` | 0 to 10000 | Commits the effect, then replies `599` with an empty body |
| `slowBps`, `slowMs` | 0 to 10000 bps; 0 to 10000 ms | When hit, sleeps `slowMs` after the commit |
| `pendingBps`, `declineBps` | 0 to 10000 | Outcome `PENDING` (takes precedence) or `DECLINED`; otherwise `SUCCEEDED` |
| `webhookDropBps`, `webhookDuplicateBps` | 0 to 10000 | The event is kept but never sent, or is sent twice |
| `webhookMaxDelayMs` | 0 to 600000 | First send delayed by `draw * webhookMaxDelayMs / 10000` ms |

Each decision is `draw(seed, stableKey, aspect)`: the first 8 bytes of
`sha256("<seed>|<stableKey>|<aspect>")`, modulo 10000. It is a hit when the draw is below the
basis-point value. Decisions apply to the first mutation of a stable key. A one-shot fault from
`/control/faults` takes precedence over the profile.

With `PROVIDER_WEBHOOK_URL` set, each effect enqueues one `effect.updated` event in the same
transaction as the effect. The pusher sends due events to that URL every `PROVIDER_WEBHOOK_PUSH_SECONDS`
(default 0.5), up to 50 per batch, with a 5-second HTTP timeout. Each request carries
`X-Provider-Event-Id`, `X-Provider-Timestamp` (Unix seconds), and `X-Provider-Signature`: `v1=` plus
the HMAC-SHA256 of `"<timestamp>." + body`, keyed with `PROVIDER_WEBHOOK_SECRET`.

Delivery is at least once. A failed send (non-2xx or transport error) waits `min(2^n, 60)` seconds
after the *n*th failure. The event becomes `DEAD` after 8 failed sends, which is 182 seconds of
cumulative waiting. The push is best effort, and polling remains the guarantee.

The dispute, recovery, and merchant-site simulators use FastAPI's default `{"detail": ...}` error
shape rather than the RelayPay envelope.

## /api/v2 (v2.0)

v2 adds the payment commands whose behaviour v2.0 changed, and reads that v1 never had. Creating
payments and refunds and reading operations are unchanged and stay on `/api/v1`. Every v2 command
takes an `Idempotency-Key`; every v2 read needs `payments:read`.
v2 fingerprints are versioned, so a key already used on a v1 route returns
`409 IDEMPOTENCY_KEY_REUSED` on v2 and never replays across versions.

The payment view shows the capture's fee, GST and net. They are computed from the merchant account's
fee schedule when the capture is requested and are zero without one. The answer to the capture
command itself carries only the operation's outcome.

| Method and path | Body | Notes |
| --- | --- | --- |
| `GET /api/v2/payment_intents/{id}` | | Persisted `status` and `statusVersion`, `authorization` (`holdSeconds`, `expiresAt`, and `nextAction` while the customer has something to do), `capture` (`amount`, `feeAmount`, `gstAmount`, `netAmount`), `void`, and the v1 refund fields |
| `GET /api/v2/payment_intents` | `?status=&merchantReference=&limit=&after=` | Page of `{id, merchantReference, customerId, amount, currency, status, createdAt}`, newest first |
| `GET /api/v2/payment_intents/{id}/refunds` | `?limit=&after=` | Page of `{id, paymentIntentId, merchantRefundReference, operationId, amount, currency, status, failureCode, createdAt, refundedAt}`, newest first |
| `GET /api/v2/customers` | `?merchantCustomerReference=&limit=&after=` | Page of `{id, merchantCustomerReference, displayName, createdAt}`, newest first |
| `GET /api/v2/customers/{id}` | | One customer |
| `POST /api/v2/payment_intents/{id}/authorize` | `{"hold_seconds"?: 60..2592000}` | Hold defaults to `AUTH_HOLD_SECONDS` (7 days); an uncaptured payment expires afterwards. Asking an already authorized payment for another hold is `409 AUTHORIZATION_ALREADY_EXISTS` |
| `POST /api/v2/payment_intents/{id}/capture` | `{"amount"?: paise}` | One capture per payment, up to the authorized amount; the remainder is released. `409 VOID_IN_PROGRESS`, `409 AUTHORIZATION_EXPIRED`, `409 PAYMENT_NOT_CAPTURABLE`, `409 CAPTURE_ALREADY_EXISTS`, `422 CAPTURE_AMOUNT_EXCEEDS_AUTHORIZED` |
| `POST /api/v2/payment_intents/{id}/void` | `{}` | Releases an authorised, uncaptured hold; the payment becomes `cancelled`. `409 VOID_REQUIRES_SUCCEEDED_AUTHORIZATION`, `409 PAYMENT_NOT_VOIDABLE` |

Payment `status` is one of `created`, `requires_action`, `authorised`, `captured`,
`partially_refunded`, `refunded`, `failed`, `expired` or `cancelled`. Transitions are enforced in
code and by a database trigger.

`requires_action` means the provider answered that the authorization waits for the customer (a UPI
collect). `authorization.nextAction` says what to do: `{type: "UPI_COLLECT", vpa, expiresAt}`. RelayPay
keeps polling, the status becomes `authorised` or `failed` when the customer answers, and
`nextAction` disappears. If nobody answers within `PROVIDER_PENDING_DEADLINE_SECONDS` the operation
goes to review (`PENDING_DEADLINE_EXCEEDED`) and the payment stays `requires_action` until the provider
gives a final answer.
