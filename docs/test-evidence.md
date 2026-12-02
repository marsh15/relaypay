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
