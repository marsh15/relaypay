# Release test evidence

The release gate is encoded in [CI](../.github/workflows/ci.yml) and runs from empty PostgreSQL
databases. It installs locked dependencies, applies all five Alembic histories, seeds both tenants,
runs backend lint/type/tests, builds and audits the console, starts the complete service graph, and
runs the Playwright console journeys for lost-response recovery, operations, disputes,
subscription recovery, payments, ledger, seller reconciliation, risk, and settlement. The
journeys include axe accessibility checks.

Later sections are dated records of past release runs. They are not updated when the gate
changes; the gate itself is `.github/workflows/ci.yml`.

## Required local evidence

```bash
make lint
make typecheck
make test
make console-check
make console-e2e
uv run alembic -c migrations/relaypay/alembic.ini check
uv run alembic -c migrations/provider/alembic.ini check
uv run alembic -c migrations/receiver/alembic.ini check
uv run alembic -c migrations/bank/alembic.ini check
uv run alembic -c migrations/commerce/alembic.ini check
```

The backend suite covers idempotency/key reuse, creation/singleton/refund races, provider outcome
classification, `SENT`-before-HTTP, lookup-only recovery, lease reclamation, shared finalization,
ledger invariants/immutability, event bytes/recipient snapshots, delivery retry/deduplication,
tenant/session/scope/CSRF/redaction/rate-limit boundaries, and the durable scenario API.

The browser test covers safe login redirect, deterministic scenario execution, all proof
assertions, payment evidence, capture-key byte identity, balanced ledger, acknowledged delivery,
and automated WCAG rule scanning. A separate browser journey checks all nine findings from the
seller reconciliation sample at desktop and 320px widths.

## December 19, 2026 security audit fixes

The [remediation report](evidence/2026-12-19.md) covers the later reconciliation worker
change, the second local CI run and the outstanding review records.

A full security audit of `b7c8002` (sandboxed, source-first, with local bounded checks) led to
15 fixes. Each has a regression test that fails on the previous code. The fixes:

- Merchant command replay no longer finalizes a provider operation held in `REQUIRES_REVIEW`.
- An opt-out replay is accepted only for the same recovery case and channel.
- A late failure event no longer turns a `PAID` invoice into `FAILED`.
- A risk escalation is re-read under a row lock before it is disposed.
- `X-Request-ID` is no longer globally unique in `request_logs` (migration 0038). A caller could
  otherwise pre-claim another request's id and drop its log and usage record.
- A streamed statement import checks the organisation-admin role before reading the body.
- A deeply nested statement returns 422 instead of crashing the parser.
- PSP and connector inbound events refuse event ids over 128 characters and malformed timestamps.
- Signature comparisons no longer raise on non-ASCII input.
- Production settings refuse placeholder and short secrets.
- The proof snapshot reads each capture's fee and GST.
- A capture too small for its fee no longer breaks the shared provider statement. The streamed
  statement ends with a row-count marker, and the daily import refuses a stream without it.
- Payout attempts the bank keeps answering ambiguously no longer hold the front of the shared
  dispatch batch.
- One failing subscription recovery action no longer stops the batch for every tenant, and
  reported attempt ids cannot take the `recovery:` keys the executor uses.
- An organisation admin can no longer enrol a user who belongs to another organisation.

The CI jobs were reproduced locally on the working tree, each on a fresh throwaway Compose project
on an alternate port:

- **proof-gate**: 10 passed. `make chaos` ran 20 seeds of 1,000 operations with 787 crashes and
  1,467 faults, and reported 0 invariant violations.
- **core-spec-gate**: `make core-spec` 115 passed.
- **release-gate**: everything passed:
  - all 17 upgrade proofs, plus the new 0038 upgrade and rollback check
  - `alembic check` on all five trees
  - lint, format, typecheck, API contract, and SDK drift and example
  - the backend suite (996 passed, 1 skipped)
  - the merchant balance demo and the load check
  - the M10 to M14 gates, the evaluations and the M7 failure report
  - the edge checks, including a clean `npm audit` after the lockfile updates

  The console checks and journeys were not re-run locally. No console source changed; its lockfile
  only moved `semver` to patched releases, and GitHub CI runs the console jobs.

## December 15, 2026 codebase review fixes

A review of the whole codebase found 20 defects, now fixed. Each has a regression test that fails
on the previous code, except three concurrency fixes with no deterministic test: the approval
decision row lock, the payout retry key re-check under the payout lock, and committing a dispute
submission's evidence when its approval was invalidated mid-flight (no longer reachable, since
drafts are refused once submission begins). The defects: settlement answers crossing merchants, reporting gross instead of net, replaying
across business dates and capping refund sums at the citation limit; event endpoints selected
across environments; dispute drafts accepted after submission; recovery transport errors escaping,
executed actions failing on replay, and message-only cases never expiring; the recovery-rate
denominator dropping failed recoveries; payout retry replays racing; lenient statement amounts;
streamed-import replays; partial commerce refunds; one-sided refund typing in the reconcile CLI;
and a non-ASCII webhook signature raising instead of failing. The CI jobs were reproduced locally,
each on a fresh throwaway Compose project on an alternate port with nothing else running against
it:

- **proof-gate**: 10 passed; `make chaos` ran 20 seeds of 1,000 operations with 788 crashes and
  1,471 faults, reporting 0 invariant violations.
- **core-spec-gate**: `make core-spec` 115 passed.
- **release-gate**: all 17 upgrade proofs, `alembic check` on five trees, lint, format, typecheck,
  API contract, SDK drift and example, the backend suite (938 passed, 1 skipped), the merchant
  balance demo, the load check, the M10 to M14 gates, the evaluations, the M7 failure report and
  the edge checks all passed. The console journeys were not re-run locally; no console code
  changed.

The one finding only narrowed, not removed (identical settlement questions within one business
date still replay), is in [limitations.md](limitations.md).

## December 13, 2026 audit closure

The fixes for audit records 6, 14 and 21 to 23 (migration `0037_inbound_signed_bytes_index`) were
checked by reproducing the three CI jobs locally, each on a fresh throwaway Compose project with
nothing else running against it:

- **proof-gate** (`compose.proof.yaml`): `pytest -m "(proof or chaos) ..."` 10 passed, and
  `make chaos` ran 20 seeds of 1,000 operations with 782 crashes and 1,464 faults, reporting 0
  invariant violations.
- **core-spec-gate**: `make core-spec` 115 passed.
- **release-gate**: all 17 upgrade proofs from an empty database (`verify_m1` to `verify_m18`),
  `alembic check` on five trees, lint, format, typecheck, API contract, SDK drift and example,
  the backend suite (913 passed, 1 skipped), the merchant balance demo, the load check, the
  isolated M10 to M14 gates, the evaluations, the M7 failure report and the edge checks (21 Vitest
  tests) all passed. The console journeys were not re-run locally; no console code changed.

A first attempt ran the suite against the full development stack, where the running poller and
provider simulator consumed work the tests expected to find; three integration tests failed for
that reason and passed on the isolated run. The broker-stop and ingress drills from the same day
are in [evidence/2026-12-13.md](evidence/2026-12-13.md).

## December 2, 2026 v2.0.0 release

All 17 migration upgrade scripts ran successfully against an isolated PostgreSQL 17.6 Compose
database, including the M18 streamed reconciliation and stored-balance downgrade and re-upgrade
checks. The console and edge dependency audits returned zero vulnerabilities after refreshing
`cross-spawn` and the edge development stack’s `ws` dependency.

All 11 Playwright checks passed locally against the production console build and the Compose
API and poller. The browser recovered a lost capture response and observed one effect, one capture,
one balanced journal, one event, one acknowledged webhook, and two keys with matching terminal bytes.
The bundled demo receiver subscribed to all seven event types and kept the same endpoint versions
when the seed was re-run with the same URL. [Scenario Lab capture](evidence/assets/console-scenario-lab.png) ·
[Payment evidence capture](evidence/assets/console-payment-evidence.png)

The [tagged v2.0.0 workflow](https://github.com/marsh15/relaypay/actions/runs/46852449309)
passed the release, core specification, and proof gates at commit `8e5e06d`. It passed 894
release tests, 115 core decision specifications, 10 proof tests, and 11 Playwright checks.
The standard chaos sweep reported zero invariant violations and zero harness failures across 20
seeds with 1,000 operations each. The workflow also passed the migration and contract checks,
dependency audits, clean-stack Compose build, and observability evidence checks.

Local `make check` passed with 903 Python tests and one Linux-only skip, and both npm audits
reported zero vulnerabilities. The local `make portfolio-demo` completed the synthetic payments, settlement, recovery, disputes,
risk, and analytics journey. The [GitHub release](https://github.com/marsh15/relaypay/releases/tag/v2.0.0)
includes the October 31 recovery video.

## November 26, 2026 local verification

The local completion pass used a fresh PostgreSQL 17.11 instance and RelayPay's synthetic role
bootstrap on macOS. All five migration chains applied and passed `alembic check`. All 17 upgrade
proofs passed in CI order, including the reconciliation and ledger balance upgrades and
downgrades covered by M18.

- The backend release suite passed 873 tests with one Linux-only skip on macOS. The 115 core
  decision specification tests and all 10 proof tests passed. The proof suite
  included the two-million-order seller reconciliation workload and the 500-way payout races.
- `make chaos` evaluated all 16 money invariants across 20 seeds and 20,000 operations. It
  recorded zero invariant violations and zero harness failures, with 782 injected crashes and
  1,466 simulated faults.
- All nine Playwright journeys passed against the production Next.js build and local RelayPay
  services. This covered the lost-response assertions, a scoped detail link through sign-in,
  and the seller upload using the checked-in synthetic CSVs and mapping.
- The lost-response CLI observed one provider effect, capture, balanced journal, event, delivered
  webhook, and receiver row. Both capture keys replayed the same terminal response bytes.
- Ruff, strict mypy, OpenAPI and SDK drift checks, console lint and build, edge checks, Compose
  configuration validation, and the deterministic evaluation suite passed. The Python, console,
  and edge lockfile audits reported zero known vulnerabilities.

The console and API Linux ARM64 images built successfully. On November 27 the built API reached
its Compose PostgreSQL database and returned HTTP 401 for an unauthenticated reconciliation preview.

## December 10, 2026 verification

Commit `7be1be9` passed the [standard GitHub gates](https://github.com/marsh15/relaypay/actions/runs/48487243988)
and the [manual full chaos sweep](https://github.com/marsh15/relaypay/actions/runs/48487243894).

- The ten full-sweep artifacts cover seeds 1 through 200 exactly once, at 10,000 scheduled
  operations per seed. All 5,660 planned process faults fired and were verified. Every seed
  evaluated its invariants, with zero violations and zero failing seeds.
- The [previous sweep](https://github.com/marsh15/relaypay/actions/runs/48460673856) on `e6c97df`
  failed one shard with zero invariant violations. A poller restart missed its readiness window,
  and the harness then skipped every later restart of the stopped poller, so seeds 85 to 91 ran
  out of drain time. Commit `7be1be9` retries the start and restarts a stopped service.
- A fresh clone followed the README quick start with new volumes. Every service became healthy.
  The README API calls returned 201, a replay returned identical bytes, a reused key returned
  409, and all eleven console Playwright journeys passed.

## November 28, 2026 release verification

Commit `82ec259` passed the [standard GitHub gates](https://github.com/marsh15/relaypay/actions/runs/46121393206)
and the [manual full chaos sweep](https://github.com/marsh15/relaypay/actions/runs/46121597771).
The standard chaos run recorded zero invariant violations over 20,000 operations.

- The ten full-sweep artifacts cover seeds 1 through 200 exactly once, at 10,000 scheduled
  operations per seed. All 5,660 planned API, poller, and PostgreSQL process faults were verified.
  All seeds quiesced and evaluated their invariants, with zero violations and zero failing seeds.
- All nine local Playwright journeys passed, including the incomplete reconciliation preview.
  The two-million-order reconciliation memory proof and the isolated three-restart smoke passed.

Earlier release-candidate and publication runs are in the [verification archive](history/test-evidence-v0.md).
