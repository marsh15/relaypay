# RelayPay API error catalog

Every error from `apps/api` uses `{"error": {"code", "message", "details"}}` (`details` is `null` when
empty), whether a route, the framework or an unexpected failure caused it. Treat `code` as stable and
`message` as human-readable. The `X-Request-ID` response header is safe to record for support. The Python
SDK raises `RelayPayAPIError` with that request id, and reports code `UNEXPECTED_RESPONSE` for a body that
does not match the envelope. When no response arrives at all it raises
[`RelayPayConnectionError`](python-sdk.md#when-no-response-arrives).

The simulator services are internal and use other shapes: the provider and bank omit `details`,
the receiver uses `INVALID_WEBHOOK` (401) and `EVENT_CONTRADICTION` (409), and the dispute,
recovery, and merchant-site simulators return FastAPI's `{"detail": ...}`.

Mutation retries are safe only when the caller reuses the original `Idempotency-Key`. RelayPay
stores terminal response bytes and returns them unchanged on a valid replay.

## Request size

Some services cap the raw request body while it is read. A declared `Content-Length` over the cap is
refused before any body byte is read. Otherwise the bytes that arrive are counted, and reading stops
at the chunk that crosses the cap, so a missing, wrong, or chunked `Content-Length` cannot bypass
the cap. A cap bounds one request; it does not limit request rate, concurrency, or total memory.

| Service | Cap | Notes |
| --- | ---: | --- |
| `apps/api`, console backend proxy | 2 MiB | Two routes differ: the [reconciliation preview](reference.md#admin-api-apiadminv1) takes 5 MiB plus 64 KiB, and on the API the [streamed statement import](reference.md#streamed-statement-import) takes 512 MiB. A multipart statement file is capped at 1 MiB |
| `apps/receiver`, `apps/provider`, `apps/bank`, `apps/commerce`, `apps/communication_network` | 2 MiB | |
| `apps/dispute_network` | 20 MiB | Packages are raw zips bounded by `MAX_PACKAGE_BYTES`, so a smaller cap would reject valid submissions |
| Edge Worker, `/api/v1` and webhook ingress | 1 MiB | Cap unchanged. The body is read with a bounded reader, so an oversize body is no longer buffered in full before the check |

The merchant-site simulator only serves reads and has no body cap.

| Code | HTTP | Meaning | Retry guidance |
| --- | ---: | --- | --- |
| `REQUEST_BODY_TOO_LARGE` | 413 | Body over the service cap, refused before the route runs. `details.maxBytes` is the cap. Every service with a cap returns this envelope, including those that otherwise use their own error shapes | Send a smaller body |
| `EDGE_BODY_TOO_LARGE` | 413 | Body over the edge cap | Send a smaller body |
| `REQUEST_BODY_INCOMPLETE` | 400 | The connection closed before the body finished. Nothing was processed | Resend with the same `Idempotency-Key` |

Error bodies never echo request bytes. The 413 is a service-wide response, so it is not listed in
each route's OpenAPI responses.

## Request and authentication

| Code | HTTP | Meaning | Retry guidance |
| --- | ---: | --- | --- |
| `UNAUTHENTICATED` | 401 | Missing, invalid, expired, or revoked API key or session | Obtain a valid credential |
| `INVALID_CREDENTIALS` | 401 | Wrong email or password at login | Do not retry unchanged |
| `ORGANISATION_CONTEXT_REQUIRED` | 409 | The user has several organisations and no `organisationId` was sent | Resend with `organisationId` |
| `FORBIDDEN` | 403 | Valid credential without the required scope or role | Request the permission |
| `ADMIN_SESSION_REQUIRED` | 403 | An admin route was called with an API key | Use a session |
| `CSRF_INVALID` | 403 | Missing or wrong `X-CSRF-Token` on a session write | Re-read `/api/session/me` |
| `RESOURCE_NOT_FOUND` | 404 | Absent, or outside the caller's organisation or environment | Do not retry unchanged |
| `NOT_FOUND` | 404 | No such route, no such payment on the evidence route, or `/metrics` while it is disabled | Do not retry unchanged |
| `METHOD_NOT_ALLOWED` | 405 | The route exists but not for this method; `Allow` names the ones it has | Correct the request |
| `MALFORMED_REQUEST` | 400 | The body could not be read as what its `Content-Type` says | Correct the request |
| `INTERNAL_ERROR` | 500 | An unexpected failure. The response says nothing about its cause; the API log has it under the same `X-Request-ID` | Repeat a command only with its original `Idempotency-Key` |
| `VALIDATION_ERROR` | 422 | Request failed strict schema validation; `details.errors` lists the fields | Correct the request |
| `INVALID_CURSOR` | 400 | Cursor is malformed, tampered, or bound to different filters | Restart pagination |
| `RATE_LIMITED` | 429 | The login limiter (10 per 60 s per client address, per process), or a merchant API key over its GCRA budget | Honor `Retry-After` |
| `LOGIN_BUSY` | 503 | Three password checks are already running in this API process | Honor `Retry-After` |
| `DEPENDENCY_UNAVAILABLE` | 503 | Returned only by `GET /health/ready` when the database check fails; carries `Retry-After: 5` | Poll again |
| `EDGE_ORIGIN_SIGNATURE_INVALID` | 401 | Edge signature missing or invalid while `EDGE_ORIGIN_SIGNATURE_REQUIRED=true` | Send through the edge Worker |

Merchant API keys are limited per key (`API_RATE_LIMIT_RPS`, `API_RATE_LIMIT_BURST`, or the key's own
`rate_limit_rps` and `rate_limit_burst`). A rested key may send `burst` requests at once and is then
held to `rps`. A refused request spends nothing, and `Retry-After` is whole seconds. If the limiter's
database errors the request is served and `relaypay_api_rate_limit_decisions{outcome="failed_open"}`
counts it.

## Idempotency and commands

| Code | HTTP | Meaning | Retry guidance |
| --- | ---: | --- | --- |
| `IDEMPOTENCY_KEY_REQUIRED` | 400 | A merchant financial command omitted its key | Retry with a new key |
| `IDEMPOTENCY_KEY_INVALID` | 400 | Key longer than 255 characters | Use a shorter key |
| `IDEMPOTENCY_KEY_REUSED` | 409 | The key is bound to a different canonical request | Use a new key |
| `COMMAND_CONFLICT` | 409 | A concurrent command won the race | Re-read the resource, then retry with the same key |
| `MERCHANT_REFERENCE_CONFLICT` | 409 | Duplicate payment `merchant_reference` | Use a unique reference |
| `MERCHANT_CUSTOMER_REFERENCE_CONFLICT` | 409 | Duplicate `merchant_customer_reference`; `details.customerId` is the customer that has it | Use that customer, or a unique reference |
| `MERCHANT_REFUND_REFERENCE_CONFLICT` | 409 | Duplicate `merchant_refund_reference`; `details.refundId` is the refund that has it | Read that refund, or use a unique reference |
| `AUTHORIZATION_ALREADY_EXISTS` | 409 | The payment is authorized with a different hold (`details.holdSeconds`) | Re-read the payment |
| `CAPTURE_REQUIRES_SUCCEEDED_AUTHORIZATION` | 409 | Capture before a succeeded authorization | Wait for the authorization |
| `REFUND_REQUIRES_SUCCEEDED_CAPTURE` | 409 | Refund before a succeeded capture | Wait for the capture |
| `REFUND_AMOUNT_EXCEEDS_AVAILABLE` | 409 | Refund larger than capture minus existing refunds, including a failed one the provider later signed as paid | Lower the amount |
| `PAYMENT_AMOUNT_TOO_LARGE` | 422 | Payment amount above the supported maximum | Send at most 1,000,000,000,000 paise (`details.maximumAmount`) |
| `CAPTURE_AMOUNT_EXCEEDS_AUTHORIZED` | 422 | Capture larger than the authorized amount, or not positive | Lower the amount |
| `CAPTURE_AMOUNT_BELOW_FEES` | 422 | Capture too small to cover its fee and GST | Capture a larger amount |
| `CAPTURE_ALREADY_EXISTS` | 409 | The payment already has a capture for a different amount | Re-read the payment |
| `VOID_IN_PROGRESS` | 409 | Capture while the authorization is being or has been voided | Re-read the payment |
| `PAYMENT_NOT_CAPTURABLE` | 409 | Capture of a cancelled, expired or failed payment | Do not retry unchanged |
| `AUTHORIZATION_EXPIRED` | 409 | Capture after the authorization hold lapsed | Do not retry unchanged |
| `VOID_REQUIRES_SUCCEEDED_AUTHORIZATION` | 409 | Void before a succeeded authorization | Wait for the authorization |
| `PAYMENT_NOT_VOIDABLE` | 409 | Void of a payment that is not authorised and uncaptured | Do not retry unchanged |
| `PAYMENT_STATE_STALE`, `ILLEGAL_PAYMENT_TRANSITION` | 409 | A payment status change was refused: it was based on an old state, or is not an allowed transition | Re-read the payment |

On admin routes that take an `Idempotency-Key`, a missing key is `VALIDATION_ERROR` (422).

## Operations, deliveries, and inbound events

| Code | HTTP | Meaning |
| --- | ---: | --- |
| `LOOKUP_IN_PROGRESS` | 409 | A status lookup for the operation is already in progress |
| `LOOKUP_NOT_AVAILABLE` | 409 | Lookup requested before the first send was recorded |
| `OPERATION_NOT_IN_REVIEW` | 409 | `retry_lookup` is available only for operations in `REQUIRES_REVIEW` |
| `OPERATION_TERMINAL` | 409 | A terminal operation needs no lookup |
| `RESOURCE_NOT_SUPPORTED` | 404 | Resource name not on the generic admin list allowlist |
| `DELIVERY_NOT_TERMINAL` | 409 | Replay of a delivery that is not `DELIVERED` or `DEAD_LETTER` |
| `INVALID_WEBHOOK_TIMESTAMP`, `WEBHOOK_REPLAY_WINDOW_EXCEEDED`, `INVALID_WEBHOOK_SIGNATURE` | 401 | Inbound event failed authentication. (The Razorpay adapter, which no route calls, raises the first as 400) |
| `INVALID_WEBHOOK_EVENT_ID` | 400 | Inbound event id header is missing or longer than 128 characters |
| `INVALID_PROVIDER_ATTEMPT_ID` | 422 | A reported recurring payment attempt id starts with `recovery:`, which is reserved for the recovery executor's own retries |
| `WEBHOOK_EVENT_CONFLICT` | 409 | Same provider event id with different bytes |
| `EVENT_CONTAINS_PII` | 422 | The evidence sent with a dispute or a recurring payment attempt has a field whose name or value looks like personal data |
| `EVENT_DIGEST_MISMATCH`, `EVENT_EVIDENCE_TOO_DEEP`, `UNSUPPORTED_EVENT` | 422 | Business-event intake (dispute and recurring-payment failure) rejected the evidence |
| `EVENT_REPLAY_CONFLICT` | 409 | Event ID is already bound to a different organisation, environment, or payload digest. A replay whose event has no matching dispute case or recurring attempt in the caller's scope also returns this |
| `EVENT_TOO_LARGE` | 413 | Evidence over the size bound |
| `INVALID_KEY_VERSION` | 409 | Pending API key version not found at activation |
| `PSP_WEBHOOK_HEADERS_MISSING` | 401 | Inbound PSP webhook lacks a required header |
| `INVALID_PSP_EVENT`, `PSP_EVENT_ID_MISMATCH` | 400 | PSP webhook body is invalid, or its event id differs from the header |
| `PSP_EVENT_CONFLICT` | 409 | Same PSP event id with different bytes |
| `PSP_PROVIDER_UNSUPPORTED` | 404 | No webhook adapter is routed for that provider |
| `PSP_EVENT_UNSUPPORTED`, `SETTLEMENT_ROW_INVALID` | 400 | Raised by the Razorpay and Cashfree adapters, which no route calls |
| `WEBHOOK_ENDPOINT_DISABLED` | 409 | Replay refused because the delivery's endpoint is disabled. A delivery already queued for it is dead-lettered with the same code |
| `UNSUPPORTED_PROVIDER_CODE` | 422 | A reported recurring payment attempt uses a provider code RelayPay cannot classify, or one that contradicts its outcome: `VERIFIED_FAILED` with `TRANSPORT_UNKNOWN`, or `VERIFIED_SUCCEEDED` with a failure code |

## Domain codes

Admin workflows return these. All are `409` unless noted.

| Area | Codes |
| --- | --- |
| Tenancy | `LAST_ORGANISATION_ADMIN` |
| Balances and payouts | `INSUFFICIENT_PAYOUT_BALANCE`, `PAYOUT_IN_PROGRESS`, `PAYOUT_RETRY_NOT_ALLOWED`, `PAYOUT_ALREADY_PAID` (the bank has signed that it paid this failed payout), `SETTLEMENT_IN_PROGRESS`, `DEFAULT_MERCHANT_ACCOUNT_EXISTS`, `MERCHANT_ACCOUNT_REFERENCE_CONFLICT`, `BENEFICIARY_REFERENCE_CONFLICT`; 422: `FEE_SCHEDULE_IN_THE_PAST` (`effectiveFrom` is earlier than the request) |
| Reconciliation | `STATEMENT_SOURCE_CONFLICT` (a known source reference with other bytes or another period), `INVALID_MISMATCH_TRANSITION`, `RECONCILIATION_RUN_NOT_FAILED`; 422: `INVALID_RECONCILIATION_INPUT` (preview upload), `INVALID_STATEMENT`, `INVALID_STATEMENT_PERIOD`, `INVALID_WORKFLOW_NOTE`, `INVALID_WORKFLOW_STATUS` |
| Connectors | `CONNECTOR_REFERENCE_CONFLICT`, `CONNECTOR_KIND_MISMATCH`, `CONNECTOR_VERIFICATION_FAILED`, `CONNECTOR_VERSION_NOT_PENDING`, `CONNECTOR_VERSION_NOT_VERIFIED`; 422: `CONNECTOR_CAPABILITIES_TOO_LONG` |
| Approvals | 403: `MAKER_CHECKER_REQUIRED`, `SESSION_USER_REQUIRED` |
| Disputes | `DISPUTE_ALREADY_SUBMITTED`, `DISPUTE_PACKAGE_ALREADY_DECIDED`, `PACKAGE_NOT_APPROVED`, `PACKAGE_INVALIDATED_BEFORE_SUBMISSION`, `DISPUTE_REFERENCE_REUSED` (the network's id is already recorded with other details, and a recorded dispute cannot be changed); 422: `INVALID_CITATION`, `DISPUTE_AMOUNT_EXCEEDS_CAPTURED` (`details.capturedAmount`), `DISPUTE_EVIDENCE_NOT_ASKED` (`details.accepted` lists the fields the reason asks for) |
| Contradicted results | `CONTRADICTION_ALREADY_RESOLVED` |
| Subscription recovery | `AMBIGUOUS_RECURRING_PAYMENT`, `COMMUNICATION_EVIDENCE_MISSING`, `INVOICE_SOURCE_CONFLICT`, `RECOVERY_ACTION_NOT_DUE`, `RECOVERY_ACTION_TYPE_MISMATCH`, `RECOVERY_CASE_TERMINAL`, `RECOVERY_NOT_REQUIRED`, `RECOVERY_PAYMENT_UNRESOLVED` (an earlier charge of the invoice has no known outcome), `RECOVERY_POLICY_EXPIRED`, `RECURRING_ATTEMPT_CONFLICT`, `SUBSCRIPTION_SOURCE_CONFLICT` |
| Settlement questions | `SETTLEMENT_QUESTION_CONCURRENT`, `SETTLEMENT_QUESTION_KEY_REUSED`; 422: `SETTLEMENT_POLICY_INVALID`, `SETTLEMENT_QUESTION_INVALID`, `MODEL_BUDGET_EXHAUSTED` (the answer needed more model tokens than one question may use), and the `SETTLEMENT_NARRATIVE_*` validation codes (`CITATION_UNKNOWN`, `CROSS_RECORD_REFERENCE`, `MISSING_CITATION`, `NUMBER_MISMATCH`, `UNSUPPORTED_CLAIM`); 502: `SETTLEMENT_CLASSIFICATION_INVALID`, `SETTLEMENT_NARRATIVE_INVALID`; 500: `SETTLEMENT_NARRATIVE_MISSING` |
| Risk review | `RISK_ESCALATION_CLOSED`; 422: `RISK_ANNOTATION_INVALID`; 502: `RISK_FINDINGS_INVALID`; 503: `SITE_SNAPSHOT_UNAVAILABLE`; 404: `SITE_SNAPSHOT_UNKNOWN` |
| Internal | 500: `LEDGER_ACCOUNT_MISSING` (a merchant account has lost one of its ledger accounts; environment-wide accounts are created on first use) |
| Edge Worker (optional) | 400: `EDGE_REPLAY_KEY_REQUIRED`, `EDGE_WEBHOOK_SHAPE_INVALID`; 401: `EDGE_API_KEY_PREFIX_INVALID`, `EDGE_REPLAY_WINDOW_EXCEEDED`; 404: `EDGE_ROUTE_NOT_FOUND`; `EDGE_REPLAY_DETECTED` (409); 413: `EDGE_BODY_TOO_LARGE`; 415: `EDGE_CONTENT_TYPE_INVALID`; 429: `EDGE_RATE_LIMITED`; 500: `EDGE_ARCHIVE_INTEGRITY_FAILED`; 503: `EDGE_ORIGIN_UNAVAILABLE`, `EDGE_WEBHOOK_UNAVAILABLE`, `EDGE_CONFIGURATION_INVALID` |

`RECURRING_ATTEMPT_CONFLICT` means a provider attempt ID is already recorded for a different
invoice, organisation, environment, provider code, outcome, or evidence digest. An attempt reported
as `TRANSPORT_UNKNOWN` accepts one verified outcome under the same ID. `RECOVERY_NOT_REQUIRED` also
refuses `VERIFIED_SUCCEEDED` for an attempt that was never reported as unknown.

The simulators add `PROVIDER_ACCOUNT_NOT_FOUND`, `PROVIDER_EFFECT_NOT_FOUND`,
`PROVIDER_EFFECT_CONFLICT`, `PROVIDER_KEY_CONFLICT`, `BANK_ACCOUNT_NOT_FOUND`,
`BANK_EFFECT_NOT_FOUND`, `BANK_KEY_CONFLICT`, `INVALID_FEE_TERMS`,
`COMMERCE_ACCOUNT_NOT_FOUND`, `COMMERCE_ORDER_NOT_FOUND`, `COMMERCE_ORDER_CONFLICT`,
`COMMERCE_TOTAL_MISMATCH`, `COMMERCE_PAYMENT_LINK_NOT_FOUND`, and `COMMERCE_EVENT_UNSUPPORTED` on
their own endpoints. `BENEFICIARY_REJECTED` is not an error: it is the `declineCode` in the bank's
signed `200` answer, and becomes the payout's `failureCode`.

Provider-attempt classifications such as `AMBIGUOUS_HTTP_5XX`, `AMBIGUOUS_TRANSPORT`,
`INVALID_SIGNATURE`, `INVALID_SCHEMA`, and `MISMATCHED_EVIDENCE` are stored on attempts and shown
in payment evidence; they are not HTTP error codes. Neither are the connector health
classifications `CONNECTOR_OUTCOME_AMBIGUOUS`, `CONNECTOR_RATE_LIMITED`,
`CONNECTOR_REQUEST_REJECTED`, and `UNTRUSTED_HEALTH`, nor `RECONCILIATION_FAILED`, the `errorCode` of
a failed reconciliation run.

Response headers worth knowing: `Idempotency-Replayed: true` on a stored replay,
`Inbound-Replayed: true` on a repeated inbound event, and `Retry-After` on `RATE_LIMITED`,
`LOGIN_BUSY` and `DEPENDENCY_UNAVAILABLE`. The SDK's `retry_guidance()` treats 429, 502, 503, 504 and
no response at all as transient; it does not classify `COMMAND_CONFLICT` as retryable.
