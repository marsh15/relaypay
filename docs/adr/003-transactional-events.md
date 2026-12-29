# ADR-003: Transactional events and leased delivery

Status: accepted

## Decision

The shared finalizer stores canonical immutable event bytes and snapshots active endpoint-version
recipients in the same local transaction as the resource outcome. PostgreSQL materializes delivery
rows, workers claim them with expiring tokens, and every attempt signs timestamp plus stored bytes.

## Consequences

There is no state/event split-brain and endpoint edits cannot rewrite history. Delivery is
at-least-once, so the bundled receiver deduplicates event ID plus digest. Redis loss affects latency,
not durable progress.

**Amended 2026-12-23.** There is no Redis in this checkout; delivery rows and their leases are in
PostgreSQL.

**Amended 2026-12-29.** The transaction that stores an event and its recipients now also stores each
recipient's first `PENDING` delivery. Before, the poller created that row by comparing all recipients
with all deliveries every second, which took longer with every event ever sent. The comparison stays
as a sweep, at start and once a minute, for recipients that an older version of the code stored
without a delivery. It checks every recipient and keeps no position in the list: transactions commit
out of order, so a remembered position could pass a recipient that is not visible yet and lose its
webhook. The cost is one more insert per recipient in the finalizer's transaction. A partial unique
index still allows only one first delivery per recipient; replays are separate rows.
