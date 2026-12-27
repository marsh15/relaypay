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

## December 26, 2026 audit, recovery and operator console pass

Commit `92d7cae` plus the changes of this pass ([unreleased notes](releases/unreleased.md)), before they were
committed, on macOS arm64. These are local results, not a GitHub CI run. The CI steps ran against temporary
databases on other ports: PostgreSQL 17.11 without Docker, and the pinned 17.6 image where the table says so.

| Check | Result |
| --- | --- |
| Lint, format, `mypy`, API contract, SDK drift, SDK example, console build, lint and types | Passed |
| 20 upgrade proofs, then `alembic check` on five databases | Passed |
| Unit suite | 775 passed, 1 skipped (it needs Linux) |
| Integration suite on one database (`not core_spec and not proof and not chaos and not live_psp`) | 635 passed |
| The workflow files again on that used database | 61 passed, no recovery action left ambiguous |
| Publishing to a real Redpanda, and its outage | 2 passed |
| `make evaluations`, `demo`, `portfolio-demo`, `merchant-balance-demo`, `reconciliation-demo`, `connector-demo` | Passed |
| Core specifications | 148 passed (their payout race with 200 requests) |
| Property, stateful, contention and memory proofs | 11 passed |
| 500-way payout race on PostgreSQL 17.6, all four strategies | 4 passed; each reserved exactly 250 of 500 with no errors |
| Chaos sweep, 20 seeds of 1,000 operations, all 20 invariants | 0 violations; 786 crashes, 1,467 injected faults |
| Playwright and axe journeys against host processes | 15 files, 49 passed |
| 66 console pages and states, seen by two administrators of different organisations and a viewer, at 1440 and at 390 pixels | No axe violation, no sideways scroll, no error in the browser console |
| `docker compose build`, ten Python services and the console | 11 images built |
| Development graph from those images, `up --wait`, then the same journeys | Healthy; 49 passed |
| Production overlay with generated secrets, `up --wait` | Healthy; no host port published, demo logins refused, no error logged |
| Process-restart sweep against the containers, 3 seeds of 1,000 operations, all 20 invariants | 0 failing seeds; 8 kills and database restarts, 11 further crashes inside the API and the poller |
| The three alert expressions on Prometheus 3.12.0 | Silent on a healthy system; a stopped broker and a stopped poller were reported |
| Edge Worker checks, load-test guards and Compose graphs | Passed |
| `uv audit`, `npm audit` for the console and edge | No known vulnerabilities |

One journey failed in its first run against the containers. The console was right: the test typed its next search while
the page was still changing. It also could not have failed for a broken search by operation ID. Both are corrected, and it
then passed four times in a row.

GitHub CI then found a journey that passed only on its second try, which now fails the run. Locally each file had run on its
own. In one run together they need more than the ten sign-ins a minute that the API allows, and five address checks also
matched the sign-in page, so the test waited for a button that could not appear. The journeys now wait for the limit. All
49 pass in one run with CI's settings, with the limit already reached at the start.

The chaos sweep ran before the last fixes to disputes, which it does not touch. The edge, load-test and Compose files did
not change after their checks.

Each behaviour fix in the backend has a test that failed before it. For the money rules, the invariant checker,
the administrator's permissions and the safeguards that reviewers found unguarded, the code was also broken on
purpose, one place at a time, to see that a test notices.

Two of the new tests describe outages that used to need a person. After a provider outage of some minutes, the payments
made during it settle by themselves (`test_provider_outage.py`). A sender that sleeps past the grace period no
longer charges a customer for an operation that was already recorded as failed (`test_late_send.py`).

Not verified: Caddy with a real domain and certificate, any real payment provider, the full process-restart sweep of
200 seeds of 10,000 operations with the four new invariants, and the alert for a contradicted result on a real one.

## December 24, 2026 image build and production start

Commit `5061f82`, the merge of the December 23 pass, on macOS arm64. GitHub Actions run 51487481649
passed on that commit: release-gate, proof-gate and core-spec-gate. The checks below are local. They
close two gaps the December 23 section lists as not verified.

Both Compose runs used the freshly built images under a separate project name, with PostgreSQL and
Redpanda storage in memory and the PostgreSQL host port unpublished. Neither touched an existing
development database, so they show a fresh install and not an upgrade.

| Check | Result |
| --- | --- |
| `docker compose build`, ten Python services and the console | 11 images built |
| Development graph with `.env.example`, `up --wait` | Started; every health check passed |
| `lost-response.spec.ts` against those containers, with axe | 4 passed; the poller logged no failures |
| Production overlay with generated secrets, `up --wait` | Started; every health check passed |
| Production API readiness and console login page, from inside the network | 200 for both |
| Production API, poller and console logs | No failures |
| Production host ports and demo accounts | None published; the seed reported demo logins disabled |

Only one browser spec ran against the images; the full set of journeys ran in CI. Not verified: Caddy
with a real domain and certificate, and any real payment provider. The Caddyfile was validated with a
local `caddy:2` image, not the pinned `caddy:2.10.2-alpine`.

## December 23, 2026 completion pass

Commit `09ac1d9` plus the changes of this pass, before they were committed, on macOS arm64. These are
local results, not a GitHub CI run. The CI steps ran locally from a copy of the tree with other ports, split over
three empty PostgreSQL 17.6 databases held in memory (`max_connections=700`). The services ran as host
processes, because the shared Docker disk had no room to build images.

| Check | Result |
| --- | --- |
| Lint, format, `mypy`, API contract, SDK drift, SDK example, Compose graphs, load guards | Passed |
| 19 upgrade proofs, then `alembic check` on five databases | Passed |
| Regular suite (`not core_spec and not proof and not chaos and not live_psp`) | 1,198 passed, none skipped |
| `make evaluations`, `make portfolio-demo`, `merchant-balance-demo`, `demo`, `connector-demo` | Passed |
| Core specifications without the payout race | 112 passed |
| Property, stateful and contention proofs | 10 passed |
| Chaos sweep, 20 seeds of 1,000 operations | 0 invariant violations; 782 crashes, 1,469 injected faults |
| 500-way payout race, all four strategies | 4 passed; each reserved exactly 250 of 500 with no errors |
| Playwright and axe journeys against the running services | 24 passed; the poller logged no errors |
| Edge Worker: lint, types, tests, dry-run build, audit | 24 tests passed |
| `uv audit`, `npm audit` for the console and edge | No known vulnerabilities |

Before these changes, one full race failed when PostgreSQL closed every connection mid-run on a crowded
Docker disk. The same test passed here, so that failure is attributed to the environment.

Each backend fix has a regression test. The payment, evidence, delivery, subscription, edge and
configuration tests were also run against the old code, and failed there.

`tests/integration/test_operator_http_journeys.py` is new. It drives every operator workflow over
HTTP, after a check of the recorded request routes showed that some had never been called
successfully. Two did not work: creating a subscription invoice rejected every date, and an
organisation created through the API could not open a recovery case.

A two-person dispute (draft, freeze, reject, revise, approve, submit) was also run by hand in a
browser as an analyst and an approver. Not verified: a production-mode Compose start (its settings are
tested against the rendered configuration), the Compose images, and any real payment provider.
The first two were checked on December 24, in the section above.

## December 21, 2026 payment and accounting verification

Targeted runs against `6bcb03a` plus a new partial-capture test, on macOS arm64 with a throwaway
PostgreSQL 17.6 on port 55432 (`max_connections=700`). Integration groups ran with
`-m 'not live_psp'` and `HYPOTHESIS_PROFILE=ci`. No group failed.

| Area | Tests | Result |
| --- | --- | --- |
| Fee, invariant and settlement specifications (six `tests/unit` spec files) | 121 | Passed |
| Payment lifecycle: v2 API, commands, status, partial capture, expiry, void, duplicates, UPI collect | 71 | Passed |
| Ledger: balances, fees and GST, proof snapshot, locked finalizer read, immutability | 67 | Passed |
| Provider recovery: lost responses, send boundary, undispatched and signed-not-found operations, webhooks, PSP inbox and applier | 59 | Passed |
| Offline reconciliation (`tests/unit/reconcile`, `not proof`) | 151 | Passed, 1 Linux-only skip |
| Database reconciliation: imports, scale and worker budget, schedule, seller preview, statement fees | 45 | Passed |
| Balances, payouts, refund against reserved payout, payout-sent recovery, settlement intelligence | 37 | Passed |
| CI chaos, PSP ordering spec, payout locking spec | 44 | Passed |
| Refund property tests | 2 | Passed |
| 500-way payout race, all four strategies | 4 | Passed |

New test: `test_partial_capture_settlement_and_split_refunds_use_captured_gross` authorizes
100,000 paise and captures 60,025 with the real fee calculator. The fee is 1,201 and GST 216,
so 58,608 settles. Refunds of 10,000 and 50,025 then leave a merchant receivable of exactly
1,417, and the invariant checker reports no violations.

Each payout race strategy reserved exactly 250 of 500 concurrent requests, with 250 conflicts
and no errors:

| Strategy | Retries | p50 | p95 | Elapsed |
| --- | ---: | ---: | ---: | ---: |
| legacy_pessimistic | 0 | 25.8 s | 28.6 s | 33.9 s |
| pessimistic | 0 | 23.3 s | 27.0 s | 28.0 s |
| optimistic | 26,265 | 998.2 s | 1,003.8 s | 1,004.3 s |
| constraint_guard | 0 | 31.7 s | 35.8 s | 36.7 s |

The optimistic strategy stays correct under 500-way contention on one merchant, but its retries
make it about 30 times slower than locking. Production payouts use the legacy pessimistic path;
the other three strategies are benchmark alternatives that nothing in the service imports. The
figures come from one laptop run and are not a capacity benchmark.

Business workflows, on the same database:

| Area | Tests | Result |
| --- | --- | --- |
| Subscription, dispute, risk, agent runtime and webhook backoff unit specifications (12 files) | 73 | Passed |
| Subscription recovery, recurring intake replay, batch isolation | 23 | Passed |
| Disputes | 2 | Passed |
| Risk review | 10 | Passed |
| Agent runtime | 1 | Passed |
| Webhook delivery, event delivery schema, v2 merchant events | 13 | Passed |

`make evaluations` passed every deterministic threshold: 20 adversarial cases with no
violations, dispute precision 0.92 over 30 cases, 30 recovery cases with no policy violations,
30 risk cases with no disagreements or unexpected escalations, and 24 settlement cases with no
citation, numeric or schema failures. Dispute and agent-runtime integration coverage is thin
(three tests); their unit specifications and evaluations carry most of the weight.

API, access control, configuration and tooling:

| Check | Result |
| --- | --- |
| `make api-contract` | Frozen `/api/v1` compatibility passed |
| `make sdk-drift`, `make sdk-example` | No generated SDK drift; exact-byte webhook verification passed |
| `make compose-check` | All four development and production graphs valid |
| `make load-check` | Passed |
| `make dependency-audit` | No known vulnerabilities in Python, console or edge |
| `make edge-check`, `make console-check` | Passed, including lint, type checks, build and audits |
| API keys, sessions, tenant and role boundaries, identity, admin resources, rate limits | 37 passed |
| Observability, operations, connectors, demo scenarios | 17 passed |
| Stateful payments, provider simulator, support world | 13 passed |

`make console-e2e` did not run locally. Building the isolated stack failed because the host
disk was full. The browser journeys and accessibility scans ran in CI instead: GitHub Actions
run 50874494396 on commit 22428ba passed the release-gate step "Console browser journeys and
accessibility checks", along with core-spec-gate and proof-gate.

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
