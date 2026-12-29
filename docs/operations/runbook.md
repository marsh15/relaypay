# Operations runbook

This runbook covers the sandbox as built at M17. It describes what the code does and which
endpoints and commands an operator can use. Data is synthetic. Nothing here is a production
procedure, and no metric, SLO or latency target is stated because none is measured here.

Read operation state from the evidence endpoint, `GET /api/v1/payment_intents/{id}/evidence`
(session), which lists provider operations, attempts, and operation history. Route references are in
[the API reference](../api/reference.md), where `{E}` is
`/api/admin/v1/environments/{environment_id}`.

## PSP inbox

Inbound PSP webhooks are stored in `psp_events` (migration 0026) and applied by the poller task
`apply_psp_events`, on a one-second minimum cadence, up to 50 events per tick. No HTTP endpoint or admin screen reads
`psp_events` at this checkout, so inspect it with read-only SQL against the `relaypay` database.

| Status | Set when | Outcome code | What an operator does |
| --- | --- | --- | --- |
| `PENDING` | Accepted and matched to one operation | none | Nothing. The poller leases it on the next tick. A long-lived `PENDING` row means the poller is not running. |
| `PROCESSING` | Leased by the poller | none | Nothing. A lease lapses after 30 seconds and the event is re-leased. |
| `APPLIED` | Recorded as a `WEBHOOK` provider attempt and finalized | none | Nothing. |
| `IGNORED` | The ordering decision says duplicate or stale | `DUPLICATE` or `STALE` | Nothing. A duplicate or stale report changes no operation. `ORDERING_DECISION_UNAVAILABLE` marks an event stored before the ordering rule existed; polling resolved its operation. |
| `REVIEW` | The envelope is invalid, or its identity does not match the operation | `INVALID_EVIDENCE` or `MISMATCHED_EVIDENCE` | Investigate, as described under [REQUIRES_REVIEW](#operations-in-requires_review). The operation is also moved to `REQUIRES_REVIEW` with the same reason. |
| `REVIEW` | The event contradicts a finished operation | `CONTRADICTS_TERMINAL_STATE` | See [contradicted results](#contradicted-results). |
| `REVIEW` | The event is about a request RelayPay has not sent yet | `OPERATION_NOT_SENT` | Find out why the provider reports it. The operation is unaffected and is sent as usual. |
| `UNMATCHED` | No operation has that stable key at ingest, or more than one does | none | Nothing automatic. The applier never claims or re-matches `UNMATCHED` rows. Keep the row for reconciliation, and find out which provider effect it describes. |
| `DEAD_LETTER` | Claimed five times without finishing | `ATTEMPTS_EXHAUSTED` | Find the cause in the logs (`psp_event_apply_failed`, with the event id). Repeated finalize failures move the operation to `REQUIRES_REVIEW` with reason `APPLY_FAILURE` after three attempts. |

The `REVIEW`, `UNMATCHED`, and `DEAD_LETTER` rows are never deleted. The raw bytes and their digest
are frozen by a trigger that migration 0026 creates with the function from migration 0018.

## Operations in REQUIRES_REVIEW

An operation moves to `REQUIRES_REVIEW` with one of these reasons:

- `PROVIDER_INDETERMINATE`: five lookups have produced no verified answer, which takes about 20
  seconds when the provider is unreachable. Webhook evidence does not count toward this limit.
  RelayPay keeps asking, less and less often (at most 15 minutes apart), and the first final answer
  settles the operation. Many of these at once mean that the provider is down: fix that, not the
  operations.
- `PENDING_DEADLINE_EXCEEDED`: the provider said an authorization waits for the customer (UPI
  collect), and the customer did not answer within `PROVIDER_PENDING_DEADLINE_SECONDS` (15 minutes).
  Until then its "still pending" lookups cost nothing against the five-lookup limit. The payment
  stays `requires_action`, and RelayPay keeps asking as above, so a late answer still settles it. It
  cannot be voided: a void needs a succeeded authorization and returns
  `409 VOID_REQUIRES_SUCCEEDED_AUTHORIZATION`.
- `APPLY_FAILURE`: three finalize attempts for a PSP webhook failed.
- `INVALID_EVIDENCE` or `MISMATCHED_EVIDENCE`: a PSP webhook was invalid or named a different
  identity.
- A signed "not found" for a different identity, from the provider or bank. It goes to review rather
  than counting as absence ([ADR-011](../adr/011-signed-not-found-is-proof-of-absence.md)).

Procedure:

1. List the queue with `GET {E}/operations/provider-operations?status=REQUIRES_REVIEW`, or open the
   review queue in the console. Read an operation and its history with the evidence endpoint.
2. The first two reasons need nothing while the provider is reachable. To get the answer now, or for
   any other reason, press *Retry status lookup*, or call
   `POST /api/v1/operations/{operation_id}/retry_lookup` (session, CSRF, administrator or analyst). The request needs the operation to be in review, and it needs a
   recorded send. The lookup never resends the mutation. Otherwise the endpoint returns
   `409 OPERATION_NOT_IN_REVIEW` or `409 LOOKUP_NOT_AVAILABLE`.
3. The operation changes state only through the finalizer, and only on a verified provider answer.
   If the answer is still unverified, it stays in review.

This runbook does not describe a manual override, and the API reference documents none for
operations. Do not edit rows to clear a review.

An `APPLY_FAILURE` caused by the database being unavailable does not happen: only failures of the
operation itself count toward the three attempts.

## Contradicted results

A finished operation or payout never changes. If signed evidence later says the opposite (a payment
recorded as failed was charged, or a failed payout was paid), RelayPay keeps the evidence and writes an
audit entry, `PROVIDER_EVIDENCE_CONTRADICTS_RESULT` or `BANK_EVIDENCE_CONTRADICTS_RESULT`, that names
the operation or payout. `relaypay_contradictions_total{source}` counts them; any increase needs a
person. RelayPay then refuses what would pay twice: retrying that payout answers
`409 PAYOUT_ALREADY_PAID`, and the failed refund still counts against the captured amount.

Subscription recovery writes `RECOVERY_ANSWER_CONTRADICTS_RESULT` when a charge or message it had
settled as never sent took effect after all, and `INVOICE_PAID_TWICE` when a second attempt for a paid
invoice succeeds. Refund the second payment with the recurring-payment provider.

1. Open the review queue in the console, or list them with `GET {E}/operations/contradictions?status=OPEN`, and
   read the evidence the entry points to.
2. Confirm with the provider's or bank's own records. A statement import of that day shows a
   `STATUS_MISMATCH` for a provider operation.
3. Settle the difference with the counterparty: a refund, or recovering a second payment. RelayPay posts no
   correcting journal ([limitations](../limitations.md)).
4. Write down what was done. *Record what was done* in the review queue, or `POST {E}/contradictions/{id}/resolve` with a
   note (administrator or analyst), closes the entry and keeps both; the note cannot be changed later. If a
   statement also shows a mismatch, close that with its own note.
5. Find the cause. The usual ones are a counterparty that answered "not found" for something it had
   accepted, or a grace period shorter than its consistency window
   ([ADR-011](../adr/011-signed-not-found-is-proof-of-absence.md)).

## Payouts in REQUIRES_REVIEW

A payout waits there while the bank's answer is unknown. It keeps its reservation, and the poller looks
it up again after as long as it has already waited, from one second to one minute. Nobody has to act on
it. It ends `SUCCEEDED` or `FAILED` when the bank gives a signed answer. Only a failed payout can be
retried, by an administrator: *Retry payout* on the payout in the console, or `POST {E}/payouts/{id}/attempts`.
Read `failureCode` first. `BENEFICIARY_REJECTED` will be rejected again until the beneficiary's account is right.

## A leaked API key

1. Find the key. `GET {E}/operations/api-keys`, or *Operations → API keys* in the console, lists every key's
   versions with their public prefix (the part before the dot) and last use. The prefix is safe to search for.
2. If its merchant can switch at once, revoke it: *Revoke key* in the console, or
   `POST {E}/api-keys/{id}/revoke`. Every version stops working with the next request.
3. If payments must go on meanwhile, rotate it: `POST {E}/api-keys/{id}/rotate` returns the new secret once. Give
   it to the merchant, then `POST {E}/api-keys/{id}/versions/{n}/activate`, which revokes the old version. The
   leaked secret works until then.
4. Find out what it did. RelayPay does not record which key sent a request, so read the environment's
   payments and refunds since the leak and let the merchant compare them with their own orders. `lastUsedAt`
   says when the key was last used.

## Merchant webhook dead letters

`GET {E}/operations/dead-letters`, or *Operations → Dead letters* in the console, lists them with the event, its
payment or payout, the last failure (`lastErrorCode`) and how the newest replay went (`replayStatus`). Read one
with all its attempts at `GET /api/v1/webhook_deliveries/{id}` (session). A delivery goes to `DEAD_LETTER` for
one of these reasons:

- a permanent status (any non-`2xx` that is not `408`, `429`, or `5xx`, including `3xx`);
- eight attempts without a `2xx`;
- an unreadable endpoint secret (`WEBHOOK_SECRET_UNREADABLE`), which dead-letters immediately;
- an endpoint that has been disabled (`WEBHOOK_ENDPOINT_DISABLED`), also immediately and without a
  request; a replay is refused until it is active again;
- a destination other than `{RECEIVER_BASE_URL}/webhooks/relaypay`. The transport refuses it, the
  refusal is recorded as `WEBHOOK_TRANSPORT_ERROR`, and it is retried first.

After the cause is fixed, `POST /api/v1/webhook_deliveries/{id}/replay` (session, CSRF, and
organisation admin) creates a new delivery of the same stored event bytes. A replay does not change
those bytes.

## Provider push dead letters (simulator only)

The provider simulator pushes webhooks only when `PROVIDER_WEBHOOK_URL` is set. `compose.yaml` sets it
and `compose.production.yaml` inherits it, so production containers push too. A failed push is retried
at `min(2^n, 60)` seconds, and after eight failed sends its row in the provider database's
`provider_webhook_outbox` table becomes `DEAD`. There is no endpoint for it. The operation still
resolves through lookups, because polling remains the guarantee.

## Redpanda and the outbox

Redpanda is a startup dependency of the poller, and the outbox publish step uses it when an event is due:

- Compose starts the `poller` service only after the Redpanda healthcheck passes (`depends_on`).
- `apps/worker/poller.py` runs the scheduled batches first, then the publish step. It keeps one Kafka
  producer from tick to tick. Without one, it first asks PostgreSQL whether an event is due and builds
  a producer only then, before it claims the event. The constructor auto-detects the broker version.
- With the broker down and an event due, construction fails, the tick logs
  `postgres_poller_iteration_failed`, counts one
  `relaypay_worker_failures_total{task="publish_business_events"}`, and claims nothing. The rows stay
  unpublished, with their `publish_attempts` and order unchanged, and are sent once the broker is back.
- With the broker down and no event due, nothing fails and nothing is reported. To check the broker
  itself, run `docker compose exec redpanda rpk cluster info`.
- A kept producer that has lost its connection is dropped before anything is claimed. After any failed
  publish it is closed too, and the next tick with a due event builds a new one. A broker that hangs
  without closing the connection is noticed only by sending: that one event is retried after its
  backoff, and the tick takes up to 20 seconds (5 for metadata, 10 for the acknowledgement, 5 to close).
- The batches are not gated on the broker. An ordinary batch failure is logged as
  `postgres_poller_task_failed` and later tasks still run. Each attempted task advances only its
  own deadline, so skipped hourly forecasts and five-second expiry scans are not postponed by
  one-second ticks. The outbox step runs after the batches; its failure leaves those deadlines
  intact. Injected process crashes still escape immediately.

`tests/unit/test_poller_scheduling.py` exercises cadence, batch failure isolation, a simulated
publisher-construction outage, the kept producer and its replacement, and injected crashes.
`tests/integration/test_m10_agent_runtime.py` checks that a dead broker claims nothing. A live broker-stop drill is recorded in
[evidence/2026-12-13.md](../evidence/2026-12-13.md). Nothing in
this repository consumes the stream, and financial correctness does not depend on it.

## Inbound connector event backlog

Accepted events from `POST /api/inbound/v1/connectors/{connector_id}/events` are processed by the
poller task `process_inbound_webhooks`, on a two-second cadence. Each run claims at most 25 events.
The rest stay queued for a later run, so a steady stream cannot hold one run in the claim loop and
starve the tasks scheduled after it. A backlog that does not drain means the poller is not running
or is falling behind; check its logs.

## Reconciliation runs that failed

`GET {E}/reconciliation-runs` lists every run with its status, counts and `errorCode`
([shape](../api/reference.md#reconciliation-runs)). No open mismatches means nothing while a run is
`PENDING` or `FAILED`, so read the run first.

A database outage does not fail a run: it stays `RUNNING` and resumes after its 30-second lease. Any
other error marks it `FAILED` with `RECONCILIATION_FAILED`, and nothing tries it again.

1. Find the cause in the poller log: `reconciliation run <uuid> failed`, with the traceback.
2. Once it is fixed, *Retry run* in the console, or `POST {E}/reconciliation-runs/{id}/retry` (session,
   CSRF, administrator or analyst).
3. Do not import the statement again. The rows are stored, and the same reference only returns the
   existing run. This also holds for a daily import (`auto-scoped:<date>`).

## Subscription recovery after a stop

When the poller comes back, each open recovery case sends at most one overdue charge and one overdue
message. The later ones move by the policy's gaps, which `scheduledFor` in
`GET {E}/recovery-cases/{id}` then shows. An action that no longer fits the 14-day window is
`CANCELLED` with `responseCode` `POLICY_EXPIRED`. There is nothing to restart by hand.

## Chaos runs

`make chaos` runs `scripts.chaos.run --mode ci --seeds 20 --ops 1000`. `make chaos-full` runs
`--mode full --seeds 200 --ops 10000`, which is manual only.

- The summary is written to `output/chaos/summary-ci-<UTC timestamp>.json`.
- Each seed reports `invariants: N violations`. A seed with violations is dumped to
  `output/chaos/seed-<n>.json`; the `violations` list names the invariant code and the offending row.
  Reproduce it with the `repro seed` line the run prints.
- Exit status is `1` when any seed has a violation or a harness failure, such as an unexpected
  exception, an operation or payout without a final answer at the end, or a broken provider
  exactly-once check. Otherwise it is `0`.
- The full mode refuses to start when the API or the poller runs without crash points. Start the
  stack with `-f compose.yaml -f compose.proof.yaml -f compose.chaos.yaml`.
- A failing seed writes `output/chaos/seed-<N>.json`. It holds the seed's summary, its failure
  messages (at most 25), any violations, the operation schedule, and the operation log. The run
  prints a repro line: `uv run python -m scripts.chaos.run --mode ci --seeds-list <N> --ops 1000`.

To read a dump, start with `failures`. Then find the first failing step in `log`, and look up that
step's operation in `schedule`.
