# ADR 005: PostgreSQL-authoritative agent runtime

Status: Accepted

## Context

Agent workflows cross Kafka, Celery, model providers, and allowlisted read tools. Each dependency can
lose, duplicate, delay, or ambiguously acknowledge work. Financial and approval truth cannot depend
on any of them.

## Decision

PostgreSQL is authoritative for business-event outbox rows, consumed-event deduplication, immutable
workflow/prompt/pricing versions, runs, reclaimable step leases, approvals, artifacts, traces, budgets,
and dead letters. Redpanda is a derived at-least-once stream. Celery is dispatch only. Network I/O is
performed only after the transaction that claims work commits; completion uses a new transaction and
the exact lease token.

Models receive delimited, tokenized evidence and may call only versioned tenant-scoped read tools.
Refusals, policy failures, and invalid schemas are terminal; only transport, rate-limit, timeout, and
provider 5xx failures may route OpenAI to Claude to Gemini. Artifact and model budgets fail closed.

## Consequences

Broker and worker recovery is deterministic and independently testable. Duplicate delivery is safe.
PostgreSQL bears additional bounded evidence storage, and every future agent must use these common
leases, approval hashes, tool boundaries, and trace records rather than inventing another authority.

## Amendment (v1.0.1)

Celery was removed in v1.0.1: the single poller (`apps/worker/poller.py`) now claims every
background batch, including outbox publication, under database leases, so "Celery is dispatch only"
no longer applies. Also as of 1.0.1: the leased step engine is a test-only prototype (`tests/support/workflow_step_prototype.py`), not product code;
all model roles are served by deterministic in-process providers; the OpenAI, Claude, Gemini
fallback order exists only in `scripts/compare_live_providers.py`; and `ModelInvocation` rows are
written only by settlement intelligence, at zero price. The decision about authority and leases
stands. See [architecture](../architecture.md).
