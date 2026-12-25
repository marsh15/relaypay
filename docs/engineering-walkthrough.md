# Engineering walkthrough

A guided read of the code for someone who will maintain it. The reference documents hold the
detail; this one says where to start, what each step protects, and what to be careful with.

## 1. How the system starts

`compose.yaml` runs one Python image with a different command per service. `migrate` upgrades the
five Alembic trees and runs `scripts/seed.py`. The API and the poller wait for it; the simulators and
the receiver only need PostgreSQL, or nothing.

- **API:** `apps/api/asgi.py` calls `create_app` in `apps/api/main.py`. It builds one engine and
  session factory, installs the body cap and optional edge signature check, and mounts the merchant
  routes (`apps/api/routes/payments.py`, `payments_v2.py`), the operator routes (the `admin/`
  package, one module per area) and the inbound webhook routes (`inbound.py`).
- **Poller:** `apps/worker/poller.py::main` loops over `poll_once`. Each task in
  `SCHEDULE_SECONDS` scans PostgreSQL for due work, and one task's failure is logged without stopping
  the others.
- **Settings:** `packages/relaypay/config.py::Settings`. In production it refuses development
  secrets and unedited placeholders, so a misconfigured service stops at startup.

## 2. The most important path: a capture whose response is lost

1. `payments/service.py::initiate_capture` locks the payment, checks the authorization, works out
   the fee split, and inserts a `ProviderOperation`, a `Capture` and an `IdempotencyRecord` in one
   transaction. The operation has a stable key, `capture:{payment id}`.
2. `provider_operations/service.py::dispatch_operation` commits a `SENT` attempt, checks that it is
   still within 30 seconds of that commit, then makes the HTTP call outside any transaction. From this
   commit on, the capture is never sent again.
3. The response is lost. The attempt is recorded as ambiguous and the merchant gets `202`.
4. `provider_operations/recovery.py::run_recovery_batch` claims the operation with a lease and
   asks the provider about the stable key. It only looks up.
5. `provider_operations/service.py::record_lookup_observation` stores the signed answer as evidence
   and decides: finalize, keep polling, or hand over to an operator.
6. `provider_operations/finalizer.py::finalize_verified_attempt` locks the payment, operation,
   resource and idempotency rows in that order. It writes the capture result, the payment status, the
   ledger journal, the merchant event and the exact response bytes for every attached key, in one
   transaction.
7. `event_delivery/materializer.py` turns the event into deliveries, and
   `event_delivery/delivery.py` signs and sends them.

`make demo` runs this path in one process. The Scenario Lab in the console runs it against the
full stack.

## 3. Where the business rules live

| Question | Read |
| --- | --- |
| Which payment status changes are legal? | `payments/transitions.py::ALLOWED`, enforced again by the trigger in migrations 0019 and 0039 |
| What does a provider answer mean? | `provider_operations/validation.py`, then `record_lookup_observation` |
| What does a pushed webhook mean? | `psp/ordering.py::decide`, applied by `psp/applier.py` |
| How is a capture split? | `fees/calculator.py::compute_capture_fee`, called through `fees/service.py::capture_fee` |
| Where does a refund take its money from? | `ledger/service.py::_refund_sources`: pending, then unreserved available, then the receivable |
| How much can a merchant be paid out? | `merchant_balances/service.py::derive_balances`: available, less reservations and the receivable |
| What must always be true? | `proof/invariants.py::check_invariants` |

## 4. How money is stored

Amounts are integer paise. Journals and postings are append-only, and a deferred trigger rejects an
unbalanced journal at commit. A merchant account's running total is kept by a trigger in the same
statement as the posting ([ADR-014](adr/014-trigger-maintained-account-balances.md)). A payout
reservation is not a posting: it is a row that reduces what can be paid, and only a verified bank
success posts a journal.

## 5. How failures are handled

| Failure | What happens |
| --- | --- |
| Process dies before the send is committed | The poller finds the unsent operation and sends it once |
| Process dies after the send is committed | Lookup only. A signed "not found" after the grace period fails the operation ([ADR-011](adr/011-signed-not-found-is-proof-of-absence.md)) |
| Process is suspended after the send is committed | It does not send any more, because the operation may already have been failed |
| Signed evidence contradicts a finished operation | The evidence is kept, an audit entry and a metric report it, and nothing changes by itself |
| Provider is unreachable | After five lookups the operation is shown in the review queue. The lookups go on, so it settles itself when the provider returns |
| Provider answers cannot be verified | `REQUIRES_REVIEW`; an administrator or an analyst can trigger one more lookup |
| Provider or bank accepts requests and never answers | Each batch stops after 3 seconds of a round, so webhooks and the other tasks keep running |
| A transaction holds a row lock and never ends | The poller gives up after 5 seconds and does its other work; PostgreSQL ends a transaction that is idle for a minute |
| Two workers claim the same row | `FOR UPDATE SKIP LOCKED`, a lease token, and a finalizer that does nothing on a finished operation |
| One tenant's row always fails | It is logged, moved to the back of the queue, and the batch continues |
| Database deadlock or dropped connection | `database.py` classifies it as transient, and leased work resumes when the lease lapses |

Finished operations, payouts and recovery cases are frozen by triggers (migration 0040), so a missed
check in Python cannot reopen them.

## 6. Decisions worth understanding

- **Look up, never resend.** A resend needs the provider's idempotency to be perfect. A lookup needs
  only a signed answer ([ADR-002](adr/002-status-only-recovery.md)).
- **PostgreSQL is the only authority.** There is no broker in the money path. Redpanda receives
  derived events and can be down without affecting payments.
- **One finalizer.** The request, the poller, the webhook and the administrator all end in the same
  function, so there is one place to check for a double posting.
- **Webhooks are evidence.** A signed push can finish an operation sooner, but polling is the
  guarantee ([ADR-012](adr/012-webhooks-are-evidence-not-a-money-path.md)).
- **Database constraints repeat the important rules.** Balance, coverage, status and immutability
  checks exist in SQL as well as in Python, because either can be wrong.
- **Prefer a missed action to a repeated one.** Subscription recovery holds back later retries while
  one is unresolved ([ADR-007](adr/007-terminal-subscription-recovery.md)).

The rejected alternatives are recorded in each ADR.

## 7. Changing it safely

- **A new provider operation** needs a stable key, a `SENT` attempt committed before HTTP, a branch in
  the finalizer, an invariant, and a crash test. Copy the void path; it is the smallest.
- **A new background task** goes in `SCHEDULE_SECONDS` and `_RUNNERS`. Claim with a lease, bound the
  batch, isolate each item, and move a failing item to the back.
- **A new migration** follows [CONTRIBUTING.md](../CONTRIBUTING.md#changing-the-schema). Check the
  immutability triggers before adding a backfill, and run every `verify_*_upgrade` script.
- **A new API field** must be additive in v1. Regenerate the contract and the SDK (`make api-generate`).
- **A new administrator command** that takes an `Idempotency-Key` goes through
  `identity/admin_commands.py::run_admin_command`, which stores the answer with the key.
- **Before calling it done,** run what CI runs, including `make chaos` after your last edit.

## 8. Limits

[limitations.md](limitations.md) is the full list. The ones that shape the code most: every
counterparty is a simulator, one capture per payment, one poller by convention, no row-level
security, and synthetic data only.
