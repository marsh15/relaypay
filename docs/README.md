# Documentation index

## Current reference

| Document | Contents |
| --- | --- |
| [architecture.md](architecture.md) | Components, ports, poller schedule, the lost-response flow, data ownership, concurrency rules, outbox and model boundaries |
| [engineering-walkthrough.md](engineering-walkthrough.md) | A guided read of the code: the main path, where the rules live, and how to change it safely |
| [diagrams/](diagrams/) | `architecture.svg` (rendered) and `architecture.excalidraw` (editable source) |
| [database.md](database.md) | Databases and roles, migration chains, tables by domain, ledger, constraints, immutability, seed and reset |
| [api/reference.md](api/reference.md) | Routes, authentication, idempotency, pagination, webhooks, simulator endpoints |
| [api/error-catalog.md](api/error-catalog.md) | Error envelope and codes |
| [api/python-sdk.md](api/python-sdk.md) | SDK facade, examples, and their local overrides |
| [configuration.md](configuration.md) | Every environment variable, defaults, production validation, known gaps |
| [deployment.md](deployment.md) | Single-host Ubuntu sandbox: configure, start, back up, reset |
| [operations/runbook.md](operations/runbook.md) | Operator procedures for PSP inbox statuses, review, webhook dead letters, the outbox, and chaos runs |
| [operations/observability.md](operations/observability.md) | Opt-in metrics, traces, dashboard, and what they do and do not cover |
| [operations/resilience-proofs.md](operations/resilience-proofs.md) | Requirement-to-test map for the failure properties, and what is not yet proven |
| [operations/cloudflare-edge.md](operations/cloudflare-edge.md) | The optional Cloudflare Worker (source and local proof only) |
| [../packages/relaypay_reconcile/README.md](../packages/relaypay_reconcile/README.md) | Standalone, offline settlement/order reconciliation, formats and exact exception definitions |
| [../loadtest/README.md](../loadtest/README.md) | Reproducible synthetic HTTP workloads, machine context and measurement limits |
| [rca/](rca/README.md) | Six root-cause analyses for defects the v2.0 proof harness and scale measurements found |
| [threat-model.md](threat-model.md) | Trust boundaries, controls, and residual risk |
| [limitations.md](limitations.md) | Sandbox scope, deployment assumptions, and verification boundaries |
| [adr/](adr/README.md) | Architecture decision records (ADR-001 to ADR-014) |
| [../CONTEXT.md](../CONTEXT.md) | Domain glossary |
| [../CONTRIBUTING.md](../CONTRIBUTING.md) | Conventions, invariants, schema and API change procedures |

## Release history

[v2.0.0 release notes](releases/v2.0.0.md) summarize the changes and link to their evidence.
[Unreleased changes](releases/unreleased.md) lists what has changed since, and how to upgrade.

| Directory | Contents |
| --- | --- |
| [releases/](releases/) | Release notes, `v0.1.0` to `v1.0.1`, v2.0 milestone notes, and the v2.0.0 release |
| [migrations/](migrations/) | Upgrade guides for each release that needs one |
| [evidence/](evidence/) | Release and milestone measurements, including [M18 reconciliation](evidence/v2.0.0-m18.md) and [M19 query plans](evidence/v2.0.0-m19-plans.md) |
| [evidence/2026-10-31.md](evidence/2026-10-31.md) | October 31 measurements and recovery recording at the revision identified in the report |
| [test-evidence.md](test-evidence.md) | Current release verification and the process-restart sweep |

## Historical records

The [archive](history/README.md) contains earlier briefs, implementation plans, handoffs, and
verification logs.
