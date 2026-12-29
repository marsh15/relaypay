# Resilience proofs

Each resilience property below is mapped to an executable test in the canonical suite, and the
suite runs in the CI release gate. The 20 money invariants are evaluated by
`packages/relaypay/proof/invariants.py` on every chaos seed and by `tests/unit/test_invariants_spec.py`.
The checker was written by Claude at the maintainer's request; see
[PROVENANCE.md](../../PROVENANCE.md). Its first run on real chaos data found a double-finalization bug
(a waiting finalizer reused a stale operation status), now fixed and covered by
`tests/integration/test_finalizer_locked_read.py`.

| Requirement | Proof (test files) | Mechanism exercised |
| --- | --- | --- |
| No task-queue dependency | `tests/unit/test_poller_tasks.py`, `tests/unit/test_poller_scheduling.py` | there is no task queue or Redis to lose: one poller runs every batch with the configured limits, a failed batch does not hold back the others, and PostgreSQL is the authority for operation state, leases, and delivery progress. Redpanda carries only the derived outbox stream |
| Worker crash | `tests/integration/test_week3_provider_recovery.py` | a crashed poller restarts and reclaims leased work: claims carry lease tokens with expiry under `SKIP LOCKED`, and expired leases are re-issued |
| Counterparty outage | `tests/integration/test_provider_outage.py` | payments sent while the provider is unreachable settle themselves when it returns; a provider or bank that never answers gets a bounded share of each poller round; a held row lock stops one item, not the schedule |
| Redpanda loss | `tests/integration/test_m10_agent_runtime.py` | an event that a broker outage kept back stays in the outbox, without a lease, and is published once after it |
| Consumer dedupe | `tests/integration/test_recurring_intake_replay_identity.py` | `record_consumption`/`consumed_business_events` make redelivery idempotent: a repeated event returns the first result, and a changed payload under the same event id is refused. The caller is the recurring-payment intake; no consumer of the stream exists in this repository |
| DB lease reclaim | `tests/integration/test_week3_provider_recovery.py` | expired `lookup_lease_expires_at` is reclaimed with a fresh lease token under `SKIP LOCKED` |
| Provider outage + fallback | `tests/unit/test_agent_runtime.py` | `ProviderRouter` fails over only on `RetryableProviderError` |
| Fallback exhaustion | `tests/unit/test_provider_router.py` | all providers failing raises `all configured model providers failed`; empty router rejected |
| Terminal errors never fall back | `tests/unit/test_provider_router.py` | schema-violating responses halt instead of rerouting to another vendor |
| DLQ replay | `tests/integration/test_week4_delivery.py` | retry budget exhausts into the dead-letter queue without mutating event bytes |
| Merchant webhook retry schedule | `tests/unit/test_webhook_backoff.py` | jittered delay within the doubling ceiling, reproducible per delivery and attempt, capped, and the full schedule rides out minutes of receiver failure |
| Approval waiting / maker-checker | `tests/integration/test_m11_disputes.py` | artifact edits invalidate the pending approval; ambiguous submit produces exactly one effect |
| PII redaction | `tests/unit/test_agent_runtime.py`, `tests/unit/test_subscription_intake.py`, `packages/relaypay/subscriptions/intake.py` (`assert_pii_free_evidence`) | PII tokenized before prompts; evidence containing PII rejected with `EVENT_CONTAINS_PII` |
| Prompt injection | `tests/unit/test_agent_runtime.py`, `tests/unit/test_settlement_classification.py`, `tests/integration/test_m14_risk_review.py` | untrusted-evidence delimiters cannot be closed by content; deterministic checks quote verbatim snapshot text only |
| Tenant / environment isolation | `tests/integration/test_tenant_and_role_boundaries.py`, `tests/integration/test_m14_risk_review.py` | composite tenant keys, `404` for foreign IDs, scope predicates on every read |
| Cross-workflow adversarial suite | `tests/fixtures/evaluations/v1/adversarial-v1.json` via `scripts/run_evaluations.py` | 20 adversarial cases (prompt injection, cross-tenant access, PII, permission escalation, duplicate effects) with zero violations, asserted in CI |

## v2.0 proof harness (M15, extended in M16 and M17)

The CI `proof-gate` job runs `pytest -m "(proof or chaos) and not core_spec"` and `make chaos`.
The specification tests for the four core modules run in `core-spec-gate`.

`make chaos` fails on any invariant violation and on harness failures: unexpected exceptions,
operations or payouts without a final answer at the end, or a broken provider exactly-once check. See
[the runbook](runbook.md#chaos-runs) for how to read a failing seed.

| Requirement | Proof (test files) | Mechanism exercised |
| --- | --- | --- |
| Generated operation sequences keep money consistent | `tests/integration/test_stateful_payments.py` | Hypothesis state machine over create, authorize, capture, refund, replay, key reuse, recovery and pending resolution, with lost, declined and pending provider outcomes; journals balance, refunds ≤ captured, and one provider mutation per stable key after every step. The chaos harness and `test_invariants_spec.py` evaluate the invariant checker separately |
| Refunds never exceed captured, sequentially or concurrently | `tests/integration/test_stateful_payments.py` (sequentially), `tests/integration/test_property_refunds.py` (concurrently) | the state machine predicts every accepted and refused refund; random partial-refund lists from 8 concurrent workers, exact `REFUND_AMOUNT_EXCEEDS_AVAILABLE` rejections |
| No payout overdraft under contention | `tests/integration/test_payout_500_way.py` | 500 concurrent reservations against a balance that fits exactly 250 (with `compose.proof.yaml`) |
| Refund cannot spend reserved payout funds (F1) | `tests/integration/test_f1_refund_vs_reserved_payout.py`, `tests/integration/test_payout_overdraft_guard.py` | closed in M16. Refunds draw only on AVAILABLE not reserved for payouts (`419ab3f`). Migration 0020's deferred trigger rejects any reservation or AVAILABLE debit that would overdraw at commit (`5cd01a4`) |
| Duplicate HTTP requests are applied once | `tests/integration/test_http_duplicate_requests.py` | 50 concurrent identical POSTs through a real uvicorn server: one row, byte-identical bodies, and exactly one provider mutation for capture |
| A sender that wakes up late sends nothing | `tests/integration/test_late_send.py` | the process sleeps past the not-found grace period between recording a send and making it: no capture is charged, no refund and no payout is paid beside its replacement; a bank payment that contradicts a failed payout is kept, reported, and breaks an invariant |
| The books agree with the provider and the bank | `make chaos`, `tests/unit/test_invariants_spec.py` | invariants 17 to 20: every finished operation matches the provider's outcome, kind and amount; every finished payout was transferred exactly once or never; no finished payout holds a reservation; every refund, payout and settlement journal moves the amount it books |
| Crash at any protocol step converges | `tests/integration/test_chaos_ci.py`, `make chaos` | seeded schedules with crash points after send preparation, after the provider response, after finalizer commit, around payout bank sends and between poller tasks; quiesce, then snapshot, then `check_invariants` on every seed |
| Evidence tables from 0012–0017 are immutable | `tests/integration/test_m15_immutability.py`, `scripts/verify_m15_upgrade.py` | full-row and column-scoped triggers (SQLSTATE 55000), with checksums preserved across upgrade |
| Finished operations, payouts and recovery cases cannot be reopened | `tests/integration/test_terminal_state_guards.py` | plain SQL that skips every application check is refused by the 0040 triggers (SQLSTATE 55000); a failed payout can still be retried |

## PSP webhooks and provider chaos (M17)

These cover the inbound PSP inbox, the applier, and the provider simulator's chaos and push. The
ordering decision applies, ignores or reviews each event by operation state. See
[ADR-012](../adr/012-webhooks-are-evidence-not-a-money-path.md).

| Requirement | Proof (test files) | Mechanism exercised |
| --- | --- | --- |
| Signed PSP webhooks are stored once; redelivery replays and conflicting bytes are refused | `tests/integration/test_psp_inbox.py` | verified events matched to their operation; unknown stable key kept as `UNMATCHED`; unauthenticated input refused before parsing; stale and body-id-mismatched events refused; concurrent duplicate deliveries store one row; the HTTP route accepts and replays |
| Raw inbox bytes never change; only the lifecycle moves | `tests/integration/test_psp_inbox.py` | column-scoped immutability on `psp_events` |
| Applied webhooks finalize only through the one finalizer | `tests/integration/test_psp_applier.py` | a verified event is recorded as a `WEBHOOK` provider attempt and finalized by the finalizer; a crash after recording resumes without a second attempt, and a crash before the operation is marked for review loses nothing |
| An unavailable ordering decision changes nothing | `tests/integration/test_psp_applier.py` | an injected decider that raises leaves the operation and its attempts untouched; the event is retried when its lease lapses |
| Mismatched evidence goes to review; repeated failures dead-letter | `tests/integration/test_psp_applier.py` | an identity mismatch moves the operation to `REQUIRES_REVIEW`; an event that keeps failing is dead-lettered, and one failing event does not stall the batch |
| Provider chaos is seeded and replayable | `tests/unit/test_provider_chaos.py`, `tests/integration/test_provider_chaos_webhooks.py` | each decision is a pure function of seed, stable key and aspect; pending takes precedence over decline; one-shot directives win over the profile; the same seed replays the same outcomes |
| Provider push delivers each event at least once, with drop, duplicate and delay | `tests/integration/test_provider_chaos_webhooks.py` | signed events RelayPay accepts; duplicates are sent twice with the same bytes; dropped events are kept but never sent; failed pushes back off and then dead-letter |

## Full process-restart sweep

The [December 10, 2026 GitHub Actions run](https://github.com/marsh15/relaypay/actions/runs/48487243894)
passed on commit `7be1be9`. Ten independent Compose stacks ran all 200 seeds at 10,000 operations
per seed. Their artifacts recorded all 5,660 planned process faults as verified, evaluated every
seed's invariants, and reported zero violations. The
[November 28 run](https://github.com/marsh15/relaypay/actions/runs/46121597771) on `82ec259`
reported the same result.

Two things have changed since, and the sweep has not run with them yet. The checker had 16
invariants then; 17 to 20 came later. And the containers ran without the crash points of `compose.chaos.yaml`, so processes were killed at
random moments but never at a protocol step. The workflow now adds that file, and the sweep refuses
to start without it. `make chaos` covers both, in one process.

`make chaos-full` runs the sweep locally, against a stack started as the
[runbook](runbook.md#chaos-runs) says. GitHub's manual `chaos_full` workflow distributes the
seeds across ten shards. Each shard requires every planned fault to change the container start
time, the affected service to recover, and every seed to reach invariant evaluation.

## Not yet proven

- **Provider webhook transport faults in the chaos harness.** The harness sends its signed webhook
  storm three times in shuffled order. The provider transport's drop and delay behavior is tested
  by `test_provider_chaos_webhooks.py`.
