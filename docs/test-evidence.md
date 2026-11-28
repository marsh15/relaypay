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

## v0.1.0 release-candidate evidence

Measured at `2026-07-18T11:45:48Z` (`2026-07-18T17:15:48+05:30`) on tested implementation
commit `31b39eb4b318e48af0d3ccefef020324db689eb7`. The evidence-only documentation commit that
contains this record does not change the tested runtime.

- Clean state: `docker compose --env-file .env.example down --volumes --remove-orphans` removed
  only the `relaypay` project containers, network, and `relaypay_postgres_data` volume. Empty
  PostgreSQL and Redis services then became healthy; all three migration histories applied and the
  two synthetic organisations seeded successfully.
- Backend: Ruff lint passed, Ruff reported `95 files already formatted`, strict mypy reported
  `Success: no issues found in 67 source files`, and pytest reported `64 passed in 36.55s`.
- Database: RelayPay, provider, and receiver Alembic drift checks each reported
  `No new upgrade operations detected`.
- Console: ESLint, TypeScript, and the production Next.js build passed. The registry-backed
  `npm audit --omit=dev --audit-level=high` reported `found 0 vulnerabilities`.
- Compose: the development configuration and the combined base plus production overlay both
  validated successfully.
- Lost-response CLI: one provider effect, capture, balanced journal, event, recipient, delivery,
  and receiver row were measured; two compatible idempotency records had stable replay bytes.
- Browser: the single Playwright proof journey, including axe analysis, passed in `8.8s`.
- Video: `scripts/video/build_release_video.sh` reran the proof in `8.6s` and created an untracked
  1440×900 H.264 MP4 at `output/release-video/relaypay-v0.1.0-proof.mp4`; measured duration was
  `14.766667` seconds and size was `518163` bytes. The MP4 is a release attachment, not Git input.
- Publication safety: the tracked-file scan found no private-key blocks or common GitHub, OpenAI,
  or AWS credential patterns. The repository warning continues to prohibit real data.

Tooling: Python test runtime `3.12.12`, uv `0.10.4`, Node.js `25.6.1`, npm `11.9.0`, Docker
`29.5.2`, Docker Compose `5.1.3`, and ffmpeg `8.0.1`.

## Final publication evidence

M0 was published at `2026-07-18T12:36:54Z` after the corrected clean-environment proof passed
on both the release-fix branch and merged `main`:

- Fix PR: [#1](https://github.com/marsh15/relaypay/pull/1), with release gate
  [29644434857](https://github.com/marsh15/relaypay/actions/runs/29644434857) passing in
  `2m36s`.
- Canonical `main` gate:
  [29644539940](https://github.com/marsh15/relaypay/actions/runs/29644539940) passed in `3m01s`
  on commit `d99bfee3bbe4a829a5d59bada70f7ca152123c6a`.
- Annotated tag `v0.1.0` has tag-object SHA
  `283b406be9f3f4890472e00da429055c5e9c6362` and resolves to that green `main` commit.
- Public release: [RelayPay v0.1.0 — Proven baseline](https://github.com/marsh15/relaypay/releases/tag/v0.1.0).
- Release asset: `relaypay-v0.1.0-proof.mp4`, `518163` bytes, SHA-256
  `42a6d2d66fa77f7f6b5789d6322d87f2d9913dc55f9f18d3734e7ea1fdbc6166`.
- GitHub reports the repository as public with the MIT license. The release is final, not a draft
  or prerelease, and retains the synthetic-data warning in its notes.

## v0.2.0 release-candidate evidence

Measured at `2026-07-22T05:03:53Z` (`2026-07-22T10:33:53+05:30`) on clean implementation
commit `2db5f29772c43aa95109b2e12ae5db329457f1b3`. This documentation update records the
results without changing the tested runtime.

- Upgrade: `scripts.verify_m1_upgrade` created a representative v0.1 fixture at
  `0005_scenarios`, upgraded it to `0006_identity_environments`, verified all legacy tenant rows
  were assigned to TEST while LIVE_LIKE remained empty, checked membership and API-key-version
  backfills, and confirmed SHA-256 digests across all eight immutable evidence tables were
  unchanged.
- Isolation: focused M1 integration tests proved reusable TEST/LIVE_LIKE business references,
  composite-FK rejection of a cross-environment payment/customer link, global membership roles,
  platform bootstrap idempotency, environment-scoped versioned key rotation/activation/revocation,
  cross-boundary `404`, permission denial, and transactional audit actions.
- Backend: Ruff reported `101 files left unchanged` and lint passed; strict mypy reported
  `Success: no issues found in 71 source files`; pytest reported `67 passed in 10.26s`.
- Database: RelayPay, provider, and receiver Alembic drift checks each reported
  `No new upgrade operations detected`. The seed command created both synthetic organisations
  through the canonical environment auto-provisioning path.
- Console: the locked install used Next.js `16.2.11` and the patched sharp `0.35.3` override.
  ESLint, TypeScript, and the production build passed; the registry-backed production audit
  reported `found 0 vulnerabilities`.
- Compose: both development and combined production-overlay configurations validated. The clean
  service graph rebuilt from an empty RelayPay volume and all requested services became healthy.
  A stalled GHCR base-image layer was retried once as a registry-only operation and then
  downloaded successfully; no application or compilation stage failed.
- Browser: the single Playwright lost-response journey, including axe analysis, passed in
  `10.9s` (`5.6s` test body) against the clean container graph.
- Lost-response CLI: exactly one provider effect, capture, balanced journal, event, recipient,
  delivery, and receiver row were measured; two idempotency records retained stable replay bytes.
  The measured terminal response SHA-256 was
  `978bc6a175bf1689e83b1b850505634d237ac1d60beccf5ce7e391fe55fc64f2`.

Tooling: Python test runtime `3.12.12`, uv `0.10.4`, Node.js `26.4.0`, npm `11.17.0`, Docker
`29.5.2`, and Docker Compose `5.1.3`.

## v0.2.0 final publication evidence

M1 was published at `2026-07-22T05:13:37Z` after both required GitHub release gates passed:

- M1 PR: [#3](https://github.com/marsh15/relaypay/pull/3), with release gate
  [29892833055](https://github.com/marsh15/relaypay/actions/runs/29892833055) passing in
  `2m45s` on head commit `76c73ac9fbe446344afb28af2031bf031af68de0`.
- Canonical `main` gate:
  [29892993497](https://github.com/marsh15/relaypay/actions/runs/29892993497) passed in `2m51s`
  on merge commit `addb342d93a3b2e25ee4e9d3724d66f0c4fe0fd9`.
- Annotated tag `v0.2.0` has tag-object SHA
  `6f41ccbe011ce1dac50585d36c4bfb0617f2221c` and resolves to that green `main` commit.
- Public release: [RelayPay v0.2.0 — Identity and environment isolation](https://github.com/marsh15/relaypay/releases/tag/v0.2.0).
- M1 does not generate a milestone binary, so the verified release asset list is intentionally
  empty and no artifact digest applies. Generated binaries remain excluded from Git.
- GitHub reports the repository as public with the MIT license. The release is final, not a draft
  or prerelease, and retains the synthetic-data and no-hosting warning.

## Historical blocked rerun (not passing evidence)

The full application image rebuild contacted Docker Hub and GHCR twice. Both attempts timed out
while loading base-image metadata for `ghcr.io/astral-sh/uv:0.10.4`; no compile or application
step failed. The service graph was therefore run directly from the same checkout against the
clean Compose PostgreSQL/Redis state for the CLI, browser, axe, and video results above. CI remains
the canonical clean image-build gate, and publication must not proceed unless that remote gate is
green.

The later canonical GitHub runs listed above resolved this publication gate. The local timeout
remains documented as historical evidence and is not represented as a successful local image run.

## v0.3.0 release-candidate evidence

Measured at `2026-07-22T06:09:10Z` (`2026-07-22T11:39:10+05:30`) on clean implementation
commit `4d056a8e719ec65890fe821d120ab74cfcc74067`. This evidence-only update does not change
the tested runtime.

- Upgrade compatibility: the permanent `scripts.verify_m1_upgrade` proof passed from the v0.1
  schema through head with deterministic TEST/LIVE_LIKE backfill and unchanged immutable
  evidence. `scripts.verify_m2_upgrade` then upgraded representative v0.2 RelayPay and provider
  fixtures in disposable schemas, verified every pre-existing table digest was unchanged, and
  confirmed all nine new statement/reconciliation tables started empty.
- Reconciliation contract: seven focused HTTP/domain integration tests covered bounded JSON and
  CSV parsing, exact raw digests, CSRF and role denial, concurrent source replay serialization,
  `STATEMENT_SOURCE_CONFLICT`, immutable rows, all seven mismatch types, exact matches,
  `SKIP LOCKED` lease reclaim, stale-token rejection, run/item/mismatch deduplication, immutable
  evidence refresh, and `OPEN → ACKNOWLEDGED → RESOLVED` history.
- Backend: Ruff lint passed and formatting reported `110 files already formatted`; strict mypy
  reported `Success: no issues found in 76 source files`; pytest reported `76 passed in 11.57s`.
- Database: RelayPay, provider, and receiver drift checks each reported
  `No new upgrade operations detected` after the fresh migration and seed sequence.
- Console: ESLint, strict TypeScript, and the Next.js `16.2.11` production build passed. The
  production dependency audit reported `found 0 vulnerabilities`.
- Compose: configuration validation passed. Images rebuilt with RelayPay `0.3.0`; fresh
  PostgreSQL/Redis state migrated and seeded inside Compose, and provider, receiver, API, and
  console became healthy.
- Browser: the single Playwright lost-response journey, including axe analysis, passed in `5.9s`
  (`4.8s` test body) on the final clean container-seeded graph.
- Reconciliation demo: the provider exported two exact items; the API imported immutable bytes
  with SHA-256 `5975ac49ff866f20cc6c28b60907cb4cfa2a48b506846d419899fd9796ce7c48`;
  the leased worker completed the run with zero mismatches in the seeded TEST environment.
- Permanent CLI: exactly one provider effect, capture, balanced journal, event, recipient,
  delivery, and receiver row were measured; two idempotency records retained stable replay bytes.
- Publication safety: the tracked-file credential-pattern scan returned no matches. The MIT
  license and synthetic-data/no-hosting warnings remain present.

Tooling: Python `3.12.12`, uv `0.10.4`, Node.js `26.4.0`, npm `11.17.0`, Docker `29.5.2`, and
Docker Compose `5.1.3`.

## v0.3.0 invalid local browser setup (not passing evidence)

The first local Playwright attempt reused a host-seeded volume whose webhook endpoint was
`localhost:8002`; inside Compose, the enforced allowlist is `receiver:8002`. PostgreSQL recorded
three `WEBHOOK_TRANSPORT_ERROR` attempts and the scenario correctly entered `NEEDS_INSPECTION`.
No application assertion was represented as passing. The volume was discarded, the release
surface was recreated from empty state using container-native migration/seed configuration, and
the Playwright/axe rerun above passed. CI repeats that clean-volume sequence and remains canonical.

## v0.3.0 final publication evidence

M2 was published at `2026-07-22T06:18:21Z` after both the pull-request and merged-`main`
empty-database gates passed:

- Release PR: [#5](https://github.com/marsh15/relaypay/pull/5), with release gate
  [29895985434](https://github.com/marsh15/relaypay/actions/runs/29895985434) passing in
  `2m41s`.
- Canonical `main` gate:
  [29896155076](https://github.com/marsh15/relaypay/actions/runs/29896155076) passed in `2m52s`
  on merge commit `f9572667d3b37946e2ebd5099ce86faa6d2ea155`.
- Annotated tag `v0.3.0` has tag-object SHA
  `8459f8b83f9a321be1c8f99660a8eb356f6d03f8` and resolves to that exact green `main`
  commit.
- Public release: [RelayPay v0.3.0 — Immutable reconciliation evidence](https://github.com/marsh15/relaypay/releases/tag/v0.3.0).
- The release is final, not a draft or prerelease. GitHub reports the repository as public with
  the MIT license, and the public notes retain the synthetic-data and no-hosting warning.
- M2 intentionally has no generated binary attachment. GitHub reports an empty asset list; the
  checked-in release-note source has SHA-256
  `18b734c89d1806b20c02bdad87c844f6b89f5bf76d01b37756bd135288d912a0`.

## v0.4.0 release-candidate evidence

Measured at `2026-07-29T16:26:18Z` (`2026-07-29T21:56:18+05:30`) on clean implementation
commit `abd481c23811d191ba9aae958f0e19d2a3edf009`. This evidence-only update does not change
the tested runtime.

- Upgrade compatibility: `scripts.verify_m3_upgrade` built a representative v0.3 database,
  upgraded it to `0009_merchant_balances`, and proved byte-for-byte stability for the old journal,
  postings, and event evidence. It measured one deterministic 100-unit opening transfer, one
  default merchant, four merchant ledger templates, and automatic default provisioning for a new
  environment.
- Financial invariants: the five focused merchant-balance tests covered capture to pending,
  deterministic settlement to available, exact replay, concurrent settlement exclusion,
  refund-after-payout receivables, later settlement offset, posting-derived reconstruction,
  immutable balance transactions, CSRF, account isolation, and API replay.
- Backend: Ruff lint passed and formatting reported `118 files already formatted`; strict mypy
  reported `Success: no issues found in 82 source files`; pytest reported `81 passed in 12.28s`.
- Database: fresh RelayPay, provider, and receiver migrations applied from empty PostgreSQL state.
  All three Alembic drift checks reported `No new upgrade operations detected`.
- Console: the locked install, ESLint, strict TypeScript, and Next.js `16.2.11` production build
  passed. The production-only offline audit reported `found 0 vulnerabilities`; the canonical
  registry-backed audit remains mandatory in GitHub Actions.
- Compose: both default and collision-safe host-port configurations validated. Images rebuilt
  with RelayPay `0.4.0`; a new PostgreSQL volume migrated and seeded inside Compose; provider,
  receiver, API, and console all became healthy.
- Browser: the permanent Playwright lost-response journey, including axe analysis, passed in
  `8.3s` (`6.5s` test body) against the exact clean container graph.
- Merchant-balance demo: exactly one provider effect, capture, journal, event, recipient,
  delivery, and receiver row were measured. Pending moved from `125000` to zero, available moved
  to `125000`, and merchant receivable remained zero after deterministic settlement.
- Compatibility: `/api/v1` payment response bytes and the permanent lost-response proof remain
  unchanged. All new settlement APIs are additive admin surfaces, and no network I/O occurs
  inside financial transactions.

Tooling: Python `3.12.12`, uv `0.10.4`, Node.js `26.4.0`, npm `11.17.0`, Docker `29.6.2`, and
Docker Compose `5.3.1`.

## v0.4.0 invalid local gate attempts (not passing evidence)

The first clean Compose start could not bind host port `8000` because an unrelated
`python -m http.server` process already owned it; the console port was likewise occupied by an
unrelated project. No service failure was represented as passing. Compose gained opt-in host-port
overrides, the same images started on `18000` and `13000`, and every requested service became
healthy.

The first Playwright launch was blocked by the local process sandbox before a browser page opened
(`MachPortRendezvousServer: Permission denied`). It was rerun unchanged with the required macOS
process permission against the same clean stack and passed as recorded above.

The first PR gate, GitHub Actions run
[30470963237](https://github.com/marsh15/relaypay/actions/runs/30470963237), stopped in the
permanent M1 upgrade proof. That proof counted M3's new LIVE_LIKE ledger templates and opening
journal as if they were v0.1 rows. No later step ran and the result is not passing evidence.
Commit `32985c3` corrected the proof boundary: the M1 check snapshots exact legacy IDs and bytes,
the M2 check ends at its `0008_statement_currency` milestone boundary, and the separate M3 check
owns `0008→head`. Fresh/disposable local reruns of all three upgrade proofs then passed.

The second PR gate,
[30471574423](https://github.com/marsh15/relaypay/actions/runs/30471574423), confirmed all three
upgrade proofs and the complete backend gate, then stopped at the registry-backed production
audit. Two new high-severity PostCSS source-map disclosure advisories covered the locked
`8.5.10`. Commit `1daa959` applied the minimum patched `8.5.18` override. A clean install, lint,
typecheck, production build, and production-only offline audit then passed locally; the live
registry result remains gated by the next GitHub run.

## v0.4.0 final publication evidence

M3 was published at `2026-07-29T16:51:45Z` after both required empty-database release gates
passed:

- M3 PR: [#7](https://github.com/marsh15/relaypay/pull/7), with release gate
  [30472083493](https://github.com/marsh15/relaypay/actions/runs/30472083493) passing in
  `3m09s` on head commit `a2586883e128c1878e48b35b4fe9b30c896c8b0c`.
- Canonical `main` gate:
  [30472361535](https://github.com/marsh15/relaypay/actions/runs/30472361535) passed in `3m04s`
  on merge commit `35a3e79610e2121103d15c4ba7e664c47a9f9713`.
- Annotated tag `v0.4.0` has tag-object SHA
  `0ddcf22634ad649af0584d0c1682999482c4e909` and resolves to that exact green `main`
  commit.
- Public release: [RelayPay v0.4.0 — Ledger-backed merchant balances](https://github.com/marsh15/relaypay/releases/tag/v0.4.0).
- The release is final, not a draft or prerelease. GitHub reports the repository as public with
  the MIT license, and the notes retain the synthetic-data and no-hosting warning.
- M3 intentionally has no generated binary attachment. GitHub reports an empty asset list; the
  tag-pinned checked-in release-note source has SHA-256
  `a3c3322643ca4a44324d8e4971930d194f1592c5e7f292d82bd8e4437ebc6a25`.
## v0.5.0 release evidence

- M4 pull request: [#9](https://github.com/marsh15/relaypay/pull/9).
- Passing PR release gate: [run 30475790231](https://github.com/marsh15/relaypay/actions/runs/30475790231),
  completed in 3m19s.
- Passing canonical `main` release gate:
  [run 30476082141](https://github.com/marsh15/relaypay/actions/runs/30476082141), completed
  in 2m53s on exact merge commit `1a75f4d14d07f7b66fab2824df570e697777f0e3`.
- Annotated tag object: `a89c1656d0bc7c7a3612cdc7b4f109811aa3e1ca`; dereferenced commit:
  `1a75f4d14d07f7b66fab2824df570e697777f0e3`.
- Public final release:
  [v0.5.0](https://github.com/marsh15/relaypay/releases/tag/v0.5.0).
- Corrected release-notes SHA-256:
  `78070e3212d0f3ffa641a6d789fdbcd5373d0786ac3c10c0797c169c7be4546d`.
- No generated binary belongs to M4, so the release intentionally has no binary assets.
- Verification confirmed the synthetic-data/no-hosting warning and repository MIT license.
- The first PR gate, run `30475533458`, failed because the permanent M3 proof advanced through
  future M4 DDL. The fix pins that proof to its `0009_merchant_balances` release boundary; the
  independent M4 upgrade proof remains responsible for `0010_payouts`.
## v0.6.0 release evidence

- M5 pull request: [#11](https://github.com/marsh15/relaypay/pull/11).
- Passing PR gate: [run 30546524532](https://github.com/marsh15/relaypay/actions/runs/30546524532),
  completed in 3m21s.
- Passing canonical main gate:
  [run 30546815526](https://github.com/marsh15/relaypay/actions/runs/30546815526) on exact
  merge commit `cd3c9384b18f211a434b7df0dd7bcc3b83bac86e`.
- Annotated tag object: `d8085ee2b89e48c911ace1fde4986233650436cb`; dereferenced commit:
  `cd3c9384b18f211a434b7df0dd7bcc3b83bac86e`.
- Public final release:
  [v0.6.0](https://github.com/marsh15/relaypay/releases/tag/v0.6.0).
- Release-notes SHA-256:
  `743eb6670682532277f3b2a9e28a7ee2309f91129ec5e9f360556e11895ad294`.
- No generated binary belongs to M5, so the release intentionally has no binary assets.
- Local measured gate: Ruff and strict mypy passed, 87 backend tests passed, five migration
  graphs were drift-free, console lint/type/build passed, and `make connector-demo` synchronized
  one synthetic commerce order to `PAID`.

## v0.7.0 release evidence

Measured at `2026-07-30T14:33:37Z` (`2026-07-30T20:03:37+05:30`) for implementation commit
`e425b7fa240f4ef93dd182958a103915248ad4f1`, merged as
`f3d3410b2d98c0fb7f71a9ac5f3c402bbff2532f`.

- API contract: the committed v0.6 baseline and v0.7 OpenAPI documents regenerated without
  drift. The compatibility gate reported `Frozen /api/v1 compatibility: PASS`.
- Pagination and SDK: signed `(createdAt,id)` cursors are opaque, URL-safe, tenant-isolated, and
  filter-bound. The pinned `openapi-python-client==0.29.0` output regenerated byte-for-byte; the
  exact-byte webhook example passed.
- Upgrade compatibility: `scripts.verify_m6_upgrade` created a disposable v0.6 schema, reapplied
  head, and proved every application table and row count unchanged.
- Backend: Ruff passed; formatting reported `168 files already formatted`; strict mypy reported
  `Success: no issues found in 119 source files`; pytest reported `97 passed in 38.64s`.
- Database: RelayPay, provider, receiver, bank, and commerce Alembic drift checks each reported
  `No new upgrade operations detected`.
- Console: ESLint, strict TypeScript, and the Next.js `16.2.11` production build passed. The
  registry-backed production audit reported `found 0 vulnerabilities`.
- Compose: development and combined production graphs validated from `.env.example`.
- Local clean-image attempt: Docker Desktop failed during BuildKit extraction/commit with
  storage I/O error 5. Its VM log reported ext4 unwritten-extent conversion failures and
  potential data loss, after which the daemon stopped. This infrastructure failure is not
  represented as passing local image or browser evidence.
- Canonical CI: both GitHub Actions gates started with empty databases and passed image build plus
  the permanent Playwright/axe lost-response journey, resolving the publication gate without
  relying on the damaged local Docker VM.
- Release PR: [#13](https://github.com/marsh15/relaypay/pull/13), with release gate
  [30551370813](https://github.com/marsh15/relaypay/actions/runs/30551370813) passing in
  `3m27s`.
- Canonical `main` gate:
  [30551688242](https://github.com/marsh15/relaypay/actions/runs/30551688242) passed in `6m02s`
  on merge commit `f3d3410b2d98c0fb7f71a9ac5f3c402bbff2532f`.
- Annotated tag `v0.7.0` has tag-object SHA
  `b0a306bc86679b8ffc74d234ee194d29a06eb702` and resolves to that exact green `main`
  commit.
- Public final release:
  [v0.7.0](https://github.com/marsh15/relaypay/releases/tag/v0.7.0).
- GitHub reports the release as final with an empty asset list and the public repository as MIT
  licensed. The notes retain the synthetic-data and no-hosting warnings.
- The checked-in release-note source has SHA-256
  `bcfc55edc3b56a82751fd311c85c0831560cae6af070cd89e23bdbe8ca7c20c8`.

Tooling: Python `3.12.12`, uv `0.10.4`, Node.js `26.4.0`, npm `11.17.0`, Docker CLI `29.6.2`,
and Docker Compose `5.3.1`.

## v0.8.0 measured release-candidate evidence

- Pull request: [#15](https://github.com/marsh15/relaypay/pull/15).
- Passing release gate: [run 30700821255](https://github.com/marsh15/relaypay/actions/runs/30700821255),
  completed on exact head commit `31068be884170b23dd14a24914b0343b2e8196ef`.
- The clean CI graph passed all five upgrade histories, the complete backend suite, API and SDK
  drift checks, console lint/type/build/audit, Compose validation, Playwright/axe, failure
  fixtures, observability health, bounded performance, and PostgreSQL query-plan checks.
- Bounded `/health/live` workload: 200 requests at concurrency 8, zero failures, p50 `9.001 ms`,
  p95 `23.449 ms`, p99 `118.655 ms`, and `593.631 requests/second`. These are CI observations,
  not production SLOs.
- The indexed request-log query returned the newest 100 of 5,000 synthetic rows using
  `ix_request_logs_created`; measured execution changed from `1.373 ms` before the index to
  `0.062 ms` after it. The proof transaction was rolled back.
- Failure fixtures passed for Redis loss, queue-notification loss, worker shutdown,
  commit-then-crash recovery, bounded slow-provider response, and retry exhaustion.
- CI artifact `relaypay-m7-measured-evidence` has archive digest
  `sha256:6bdd6a04298ec2fb6fb2635d7dce5902ac5a4c687c71bad07c4d32e8c82e9e5e`.
  Its component SHA-256 values are recorded in [the v0.8 evidence manifest](evidence/v0.8.0.md).

## v0.8.0 final publication evidence

- M7 pull request: [#15](https://github.com/marsh15/relaypay/pull/15).
- Passing integrated PR gate:
  [run 30701079126](https://github.com/marsh15/relaypay/actions/runs/30701079126), completed in
  `3m59s`.
- Passing canonical `main` gate:
  [run 30701236294](https://github.com/marsh15/relaypay/actions/runs/30701236294), completed in
  `4m28s` on exact merge commit `67d66abee91dedc1349d870ea69af4fe90a35e37`.
- Annotated tag object: `8017d1f5bf85b98f659f0cf66d2b0d2fd1226ab3`; dereferenced commit:
  `67d66abee91dedc1349d870ea69af4fe90a35e37`.
- Public final release:
  [v0.8.0](https://github.com/marsh15/relaypay/releases/tag/v0.8.0).
- Release-notes SHA-256:
  `aa138a88093839e1a3761cfcf3e257780cb07574fe206c324084c4980261555e`.
- GitHub reports the repository as public and MIT-licensed, the release as final rather than a
  draft or prerelease, and an empty asset list. The notes retain the synthetic-data and
  no-hosting warning.

## v0.11.0 final publication evidence

- Release PR: [#21](https://github.com/marsh15/relaypay/pull/21).
- Passing integrated PR gate:
  [run 30940589393](https://github.com/marsh15/relaypay/actions/runs/30940589393), completed in
  `4m32s` on exact head `49544d1450d0decb0b5157446f4ccd9bb798d0ce`.
- Passing canonical `main` gate:
  [run 30940962122](https://github.com/marsh15/relaypay/actions/runs/30940962122), completed in
  `4m40s` on exact merge commit `2252f320c12ac938a4bb74ac78d318be6ebe3a23`.
- Annotated tag object: `3baf27d0ad19b265d1571758e8cbbe4d40a418e1`; dereferenced commit:
  `2252f320c12ac938a4bb74ac78d318be6ebe3a23`.
- Public final release: [v0.11.0](https://github.com/marsh15/relaypay/releases/tag/v0.11.0).
- Release-notes SHA-256:
  `832fb08141a5bd2e5fe7a77025498661daa869f3cc9c4e38ae25b3fe655c76ae`.
- GitHub reports a public MIT repository and a final release with an intentionally empty asset
  list. The notes retain synthetic-data, no-real-money, and no-hosting warnings.
