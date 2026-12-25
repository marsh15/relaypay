# ADR-011: A signed "not found" past a grace period is proof of absence

Status: accepted (v2.0, M16; amends ADR-002). Amended 2026-12-25: a recorded send may leave only
within 30 seconds.

## Context

ADR-002 commits `SENT` before the mutation HTTP call and never resends afterwards. The M15
chaos harness showed the cost of one case it leaves open. If the process dies between
committing `SENT` and making the HTTP call, the provider (or bank) never receives the request.
Every later lookup answers "not found", which v1 classified as a non-business 4xx. After five
indeterminate lookups the operation went to `REQUIRES_REVIEW`, and `retry_lookup` could never
clear it. That was about 130 manual reviews per 20,000 chaos operations, for requests that
provably moved no money.

## Decision

A lookup answer is **verified not-found** only when all of the following hold:

- it is HTTP 404;
- it carries a valid signature from the provider's (or bank's) signing key;
- its body is exactly `{"accountId", "outcome": "NOT_FOUND", "stableKey"}`, bound to the
  account and stable key RelayPay asked about.

An unsigned or malformed 404 is still never evidence of absence. A signed not-found for a
different identity goes to review as mismatched evidence.

A verified not-found received at least `PROVIDER_NOT_FOUND_GRACE_SECONDS` (default 600) after
the recorded send (`last_sent_at`) is proof the effect never happened:

- the operation finalizes `FAILED` with failure code `PROVIDER_EFFECT_NOT_FOUND`, recorded as
  the attempt classification `VERIFIED_NOT_FOUND_FINAL`;
- a payout attempt fails with `BANK_EFFECT_NOT_FOUND`, and its reservation is released.

Within the grace period the operation keeps polling, never later than the deadline, and these
lookups do not count toward the five-lookup review limit. The finalizer accepts only
`VERIFIED_NOT_FOUND_FINAL`, never a within-grace not-found, as terminal evidence.

The grace period is the provider's lookup-consistency window. It must exceed the longest time
between the recorded send and the request becoming visible to lookups. Two things bound that time:

- **When the request leaves.** The process can be suspended between committing `SENT` and calling
  the provider: a stopped container, a sleeping laptop, a starved host. If it woke after the grace
  period it would charge a customer whose payment had just failed, or pay a payout beside its retry.
  So the sender checks the clock first. More than 30 seconds (`relaypay/send_window.py`) after the
  recorded send it does not call the provider at all, and the outcome is left to lookups. Recovery
  charges, recovery messages and dispute submissions follow the same rule.
- **How long the request takes.** The client times out after 2 seconds per phase. A real PSP adapter
  must add that provider's documented consistency guarantee.

`Settings` therefore refuses a grace period below 60 seconds.

## Consequences

- A request that never reached the provider ends in a definitive, automatic failure instead of
  a permanent human queue. The mutation is still sent at most once, and nothing is ever resent.
  That needs an answer to a lookup, so lookups must outlast an outage. Until 2026-12-25 they
  stopped after five without an answer, about 18 seconds, and left everything sent during a longer
  outage in review. Now the operation is still shown to an operator after five, and the lookups go
  on, at most 15 minutes apart.
- An effect that exists always wins. A not-found can only follow from a provider that holds no
  effect for the stable key.
- A pause that begins after the clock check and outlasts the grace period can still send late. That
  gap is a few instructions wide, not the whole time between the commit and the call, and only the
  provider could close it, by refusing a request past a deadline it carries.
- RelayPay now trusts one more provider statement (signed absence), so a provider that loses
  effects or answers lookups inconsistently past the grace period would make RelayPay fail
  operations that actually succeeded. A finished operation never changes, but this does not pass
  unnoticed. A signed success that arrives afterwards is kept as evidence and written to the audit
  log (`PROVIDER_EVIDENCE_CONTRADICTS_RESULT`, `BANK_EVIDENCE_CONTRADICTS_RESULT`), the provider's
  statement gives a `STATUS_MISMATCH`, and invariants 17 and 18 compare every finished operation and
  payout with its counterparty. That evidence also blocks a repeat: the payout cannot be retried, and
  the refund still counts against the captured amount.
- Operations already in `REQUIRES_REVIEW` from v1 clear on the next admin `retry_lookup` once
  the provider answers with a signed not-found.
