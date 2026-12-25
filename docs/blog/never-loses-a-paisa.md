# Recovering a payment when the provider response disappears

The customer has paid. The provider committed the capture. The HTTP connection closed before
RelayPay received the response. The merchant retried with a new idempotency key and still needed
one answer about one payment. RelayPay makes that failure reproducible with two local services and
a synthetic INR payment.

## Keep the provider attempt durable

Before the outbound call, RelayPay stores the operation, its stable provider key, and a committed
`SENT` attempt. After a timeout or restart, the poller uses that same key to ask the provider what
happened. A signed provider webhook gives the system another way to obtain evidence. Both paths
validate the evidence and converge on the same finalizer. The processor can also distinguish an
operation committed locally before dispatch from one whose provider outcome is ambiguous.
[Recovery decision](../adr/002-status-only-recovery.md) ·
[Undispatched operation RCA](../rca/003-undispatched-operation-never-recovered.md)

## Commit the money and its evidence together

The finalizer locks and refreshes the operation before applying a confirmed outcome. A competing
worker sees the terminal state and returns its stored result. The winner writes payment state,
balanced ledger postings, a merchant event, and the response bytes for all attached capture keys
in one transaction. Webhook delivery happens afterward, so a receiver failure can retry
independently while the merchant can still retrieve the settled outcome.
[Architecture and sequence diagram](../architecture.md) ·
[Watch the lost-response walkthrough](../evidence/assets/relaypay-recovery-2026-10-31.mp4)

## Make failures measurable

The chaos harness inspects the resulting state across the API database and synthetic counterparties.
Its 20 invariants cover journal balance and amounts, capture and refund limits, payout coverage and
reservations, idempotency bytes, agreement between stored balances and postings, and agreement
between RelayPay's results and what the provider and the bank did. On the November 28 tested
revision, which had 16 of them, the full sweep scheduled two million operations across 200 seeds and verified
5,660 API, poller, and PostgreSQL process failures. Every seed quiesced and the checker reported
zero violations. Those results describe the schedules exercised by that run.
[Release verification](../test-evidence.md#november-28-2026-release-verification)

The checks exposed concrete bugs. One refund path could debit available funds already reserved for
a payout. A bank transfer could succeed while the payout stayed `SENT` after a crash. The fixes put
payout coverage at the database boundary and taught recovery to reclaim sent attempts for a
status lookup. Each failure has a regression test alongside its root-cause analysis.
[Reserved funds RCA](../rca/001-refund-spent-reserved-payout-funds.md) ·
[Bank response loss RCA](../rca/002-sent-payout-stuck-after-bank-paid.md)

## See it in the console

Start the [local sandbox](../../README.md#quick-start), run the lost-response scenario, and open
its payment evidence. The capture keys have matching terminal response digests. The ledger shows
equal debits and credits, and the webhook shows an acknowledged delivery. The
[failure-proof guide](../operations/resilience-proofs.md) maps those visible results back to the
test suite and the invariants.
