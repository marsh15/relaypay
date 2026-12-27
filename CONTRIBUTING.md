# Contributing

RelayPay is synthetic-data software. Do not add real card, bank, identity, or customer data to
code, fixtures, tests, or documentation, and do not commit filled-in `.env` files or real
credentials.

## Set up

Follow [Development and testing](README.md#development-and-testing) in the README: Python 3.12 with `uv`,
Node.js 24, and Docker for PostgreSQL and Redpanda.

```bash
cp .env.example .env  # on a fresh checkout
uv sync --frozen
npm ci --ignore-scripts --prefix apps/console
npm ci --ignore-scripts --prefix apps/edge
docker compose up -d --wait postgres redpanda
make migrate && make seed
make check          # needs PostgreSQL and Redpanda; the Playwright journeys need the full stack
```

`make check` is the local approximation of the CI job in `.github/workflows/ci.yml`. CI is the
authority: it also replays the per-milestone upgrade scripts (`scripts/verify_*_upgrade.py`),
runs the evaluation suite, and measures performance evidence.

## Conventions

- **Python.** `ruff` (line length 100; rules E, F, I, B, UP, RUF, SIM, S) and strict `mypy` over
  `packages`, `apps`, and `scripts`. Code in `packages/relaypay` is organised by domain
  (`payments`, `ledger`, `event_delivery`, and so on), most with `models.py` and `service.py`.
- **Tests.** `tests/unit` needs no services, except `test_payout_locking_spec.py`, which needs
  PostgreSQL; `tests/integration` needs PostgreSQL, and the agent runtime tests also need Redpanda. The markers are listed in
  `pyproject.toml`; `make test` leaves out `core_spec` (`make core-spec`) and `live_psp`. Add a test for every
  behavior change and for every race or recovery path you touch.
- **Test databases.** On your machine every pytest run gets its own migrated, seeded copies of the
  Compose databases and drops them at the end, so the shared ones stay small and keep your demo data.
  The first run after a migration, seed or package change rebuilds the template. For a faster run use
  `uv run pytest -n 4 --dist loadgroup`. `RELAYPAY_TEST_FRESH_DB=0` uses the shared databases, as CI
  does. See `tests/support/fresh_databases.py`.
- **Console and edge.** `npm run lint`, `typecheck`, and `build` in `apps/console`;
  `make edge-check` for the Worker.
- **Commits.** No message format is enforced. History uses short imperative subjects.

## Invariants to preserve

These rules carry the system's correctness; changes that bend them need an ADR.

1. **Send-before-HTTP, lookup-only after.** A provider, bank, or network mutation commits its
   operation and `SENT` attempt before any HTTP, and is never resent for the same stable key.
   Recovery only looks up.
2. **No network I/O inside a transaction that holds locks.** Claim in one short transaction,
   call out, finalize in another with the lease token.
3. **One finalizer.** Terminal state, ledger journal, event, and every idempotency key's stored
   response are written in one transaction.
4. **Immutable evidence.** Do not add code that updates or deletes journals, postings, events,
   statements, or attempts. New evidence tables should get the same `BEFORE UPDATE OR DELETE`
   triggers as the older ones (the tables from migrations 0012 to 0017 had none until 0018; see
   [database](docs/database.md#immutability)).
5. **Tenant scoping.** Every query filters by organisation and environment, tables use composite
   foreign keys, and foreign identifiers return `404`.
6. **Idempotency is route-aware.** The fingerprint covers version, method, route template, path
   parameters, and body.

## Changing the schema

1. Add an Alembic revision to the tree that owns the database (`migrations/relaypay`,
   `provider`, `bank`, `commerce`, or `receiver`). Use the next `NNNN_name` revision id and keep
   the chain linear.
2. Run `uv run alembic -c migrations/<tree>/alembic.ini check`; it must report no drift. Test an
   upgrade from the previous release against existing rows, as the `verify_m*_upgrade` scripts do.
3. Update [docs/database.md](docs/database.md).

## Changing the API

- `/api/v1` is frozen in `contracts/openapi/api-v1-frozen.json`. Never regenerate that file. `make
  api-contract` compares the current contract with the code, and v1 with the frozen file, following
  shared schemas.
- After an intentional change, run `make api-generate`. It rewrites the current contract and the
  generated SDK under `packages/relaypay_sdk/_generated`; `make api-contract` and `make sdk-drift`
  then check both.
- Update [docs/api/reference.md](docs/api/reference.md) and the
  [error catalog](docs/api/error-catalog.md) for new routes and error codes.

## Documentation

Documentation changes with the code in the same pull request. Prefer the real command, path, or
setting over a description of it, and verify claims against the source. Record a design decision
as an ADR in `docs/adr/` (add it to the index), use the terms in [CONTEXT.md](CONTEXT.md), and
leave historical records (`docs/releases`, `docs/evidence`, `docs/migrations`, `docs/history`) as written.

The architecture diagram is `docs/diagrams/architecture.excalidraw`; open it in Excalidraw, edit
it, and export the SVG over `docs/diagrams/architecture.svg`.
