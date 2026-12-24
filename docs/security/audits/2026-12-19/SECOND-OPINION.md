# Codex second opinion: comparison with the audit

Provider: Codex CLI 0.179, model `gpt-6.3-astra`, reasoning effort high, read-only sandbox, run
from the read-only snapshot of `b7c8002` on December 22, 2026 (exit 0, valid schema output).
Scope: product code and build/CI configuration changed between `41f3774` and `b7c8002`.
Codex's own verdict: "patch is incorrect", confidence 0.97. It describes its review as partial:
it found functional, data-integrity, performance and maintainability defects. It said it could
not do the requested vulnerability discovery. It ran no tests.

Codex priority: 3 high, 2 medium, 1 low. "Checked" means the parent re-read the cited code on
`main` at `2d46ae4`.

## Already covered by the audit

| # | Codex finding | Audit record | State on main |
| --- | --- | --- | --- |
| 5 | Large reconciliation runs monopolise the poller (P2) | Confirmed medium `relaypay/worker-poller-unbounded-reconciliation-run-per-tick` | Fixed in 6f9c3fc and 7efc948 |
| 7 | Fee terms larger than a small capture break statement exports (P2) | Confirmed low `mock_provider/statement-fee-valueerror-truncates-account-export` | Fixed in 22f9cc6 |
| 6 | A transient error marks a chunked run FAILED instead of resuming (P2) | Hardening note (reconciliation) | Fixed 2026-12-22 (`test_a_transient_error_resumes_the_run_and_a_permanent_one_fails_it`) |
| 13 | A manual import with the scheduler's source reference suppresses the daily import (P2) | Hardening note (reserve the auto: prefixes) | Fixed 2026-12-23: manual imports refuse both reserved prefixes |
| 15 | Quadratic payment lookup in the invariant checker (P1) | Hardening note (proof/invariants) | Fixed 2026-12-23 |

## New, checked against current main

| # | Codex finding | Parent check |
| --- | --- | --- |
| 1 | Settlement forecast double-counts the fee retained by a refund (P3) | Holds. `expected_arrival_tomorrow` subtracts each refund's full amount and also offsets the receivable that the same refund created. Settlement subtracts only what each refund took from pending. Example: a 900-net capture refunded 1,000 plus a 900-net capture forecasts 700, while settlement credits 800. Codex's own numbers (800 against 900) differ, but the defect is the same. Advisory forecast; no money moves on it. **Fixed 2026-12-23**: the forecast subtracts what each refund took from pending. |
| 2 | The recovery expiry sweep cancels payment actions whose outcome is unknown (P3) | Holds. `expire_recovery_cases` (added in fe05df6, December 15) terminates any open case past its window. `terminate_case` cancels EXECUTING and AMBIGUOUS actions, and `_prepare_action` refuses a lookup after expiry. A payment whose response was lost is never looked up, so the customer may have been charged while the invoice stays unpaid. **Fixed 2026-12-22**: see the ADR-007 amendment. |
| 3 | The first dispatch ignores the configured pending deadline (P2) | Holds. `_complete_mutation` always arms `DEFAULT_PENDING_DEADLINE_SECONDS` (900), and `_arm_pending_deadline` never replaces a deadline once set. **Fixed 2026-12-22**: the API passes the configured value. |
| 4 | The streamed import route declares no request body and no 201 (P2) | Holds. `contracts/openapi/v2.0.0.json` lists only 200 and 422 and no requestBody, so the generated SDK function cannot send the CSV. **Fixed 2026-12-23**: the route declares its body and responses, and the SDK takes a file. |
| 8 | A fee-bearing JSON provider export cannot be imported as a JSON statement (P2) | Holds when fee terms are configured: the export adds feeAmount and taxAmount, and `_parse_row` requires exactly the seven original fields. **Fixed 2026-12-23**: the JSON import accepts both fee fields. |
| 9 | A settlement question asked after cutoff can replay yesterday's "tomorrow" (P2) | Holds in the code: the digest uses `business_date_of` (rolls at cutoff) while the answer uses the local calendar date. **Fixed 2026-12-23**: question and answer use the same local date. |
| 10 | `_chain_order` reorders history across different timestamps (P2) | Holds: it walks from-status to to-status over all rows regardless of `created_at`, so an out-of-order history can look valid to the checker. Proof tooling only. **Fixed 2026-12-23**: only rows with one timestamp are reordered. |
| 14 | Concurrent lookups can settle one pending simulator effect twice (P2) | Holds: `lookup_effect` reads the effect without a lock before `_settle_if_due`. Simulator only. **Fixed 2026-12-23**: the effect is locked and read again. |
| 16 | Quoted empty identifiers pass streamed CSV validation (P1) | Holds: `_VALIDATE` rejects NULL and >128 but not length 0. **Fixed 2026-12-23**: empty identifiers are rejected. |
| 17 | The provider fee-terms CHECK accepts partial terms (P1) | Holds: `NULL >= 0` is UNKNOWN, so a row with an MDR and null fixed fee passes. The HTTP route checks completeness. **Fixed 2026-12-23**: provider migration 0009. |
| 18 | Record jump drops the selected environment on journal links (P1) | Holds: the jrn_ route has no `?environment=` and the journal page reads it. **Fixed 2026-12-23**: every console link keeps the environment. |
| 19 | Identity matching keeps ASCII tokens only (P1) | Holds: `_name_tokens` uses `[0-9a-z]+`, so all-Devanagari names produce no tokens and read as inconsistent (fails closed into review). **Fixed 2026-12-23**: names are tokenized in any script. |

## Not checked in depth

| # | Codex finding | Note |
| --- | --- | --- |
| 11 | Invariant 9 counts journal claims from failed resources (P2) | Confirmed and **fixed 2026-12-23**: only succeeded resources claim a journal. |
| 12 | Streamed import spool writes run on the event loop (P2) | Confirmed and **fixed 2026-12-23**: hashing and disk writes run in a worker thread. |
| 20 | Console caption says one forecast snapshot per business date (P1) | Confirmed and **fixed 2026-12-23**: the table shows the merchant account and sequence. |

## Agreement and disagreement

Both reviews independently found the reconciliation per-tick stall and the fee-exceeds-capture
export failure. Codex found no trust-boundary vulnerability, and the audit's other 7 confirmed
findings are not in its output. Its scope was the diff since the previous audit, without the
coverage ledger. Agreement here is not proof.
