# Operations telemetry and measured evidence

RelayPay telemetry is off by default. Set `OBSERVABILITY_ENABLED=true` and enable the Compose
`observability` profile to run the OpenTelemetry Collector, Prometheus, and provisioned Grafana
dashboard.

The API exposes `/metrics` only while observability is enabled. Metric labels and request logs use
the matched route template. A request that matches no route is recorded as `unmatched`, and a
non-standard method token as `OTHER`, so the API persists or logs no raw unmatched path and no
non-standard method. Request logs store only request ID, tenant/environment IDs when known, method,
route template, status, duration, and timestamp. Authorization headers, API keys,
cookies, arbitrary headers, and bodies are never persisted. `REQUEST_LOG_RETENTION` bounds raw
metadata rows; hourly rollups remain durable.

OpenTelemetry uses OTLP/HTTP and batched span export. The API, the provider, bank and commerce
simulators, the receiver and the poller each publish an explicit service name (the poller calls
`configure_tracing` at start-up). The dispute, recovery and merchant-site simulators are not traced. The
bundled collector has a traces pipeline only and exports to its `debug` exporter; there is no
persistent trace backend, and no metrics or logs pipeline.

Prometheus (`infra/observability/prometheus.yaml`) scrapes `api:8000`, and `provider`, `receiver`,
`bank`, and `commerce` on their service ports. It does not scrape the dispute, recovery, or
merchant-site simulators. Its `relaypay-worker` job scrapes the poller at `poller:9100` (the port
is `PROMETHEUS_WORKER_PORT`, default 9100; before the v1.0.1 scheduler consolidation the target was
the removed `worker` service). The Grafana dashboard "RelayPay Operations Evidence" is provisioned
read-only with anonymous viewer access.

## What to watch

No alert rules are shipped, because the bundled Prometheus has nobody to notify. These three
expressions each mean that a person has to look:

| Expression | Meaning |
| --- | --- |
| `increase(relaypay_contradictions_total[1h]) > 0` | An answer from the provider, the bank or the recovery network contradicts a finished result ([runbook](runbook.md#contradicted-results)) |
| `increase(relaypay_worker_failures_total[10m]) > 0` | A poller task ended with an error. The log line `postgres_poller_task_failed task=<name>` has the traceback, and the task runs again when it is next due. `publish_business_events` means that [the broker is down](runbook.md#redpanda-and-the-outbox); its log line is `postgres_poller_iteration_failed`. A broker that is down while no event waits is not reported |
| `up{job="relaypay-worker"} == 0 or time() - relaypay_poller_last_round_timestamp_seconds{job="relaypay-worker"} > 180` | The poller has stopped, or has not finished a round of its tasks for three minutes, so nothing is looked up, paid out or delivered. It also holds from the start of the poller until its first round ends |

Compose checks the last one as the poller's health check (`apps/worker/health.py`), so
`docker compose ps` shows a poller that hangs as `unhealthy`.

The API and the poller write their log lines to standard error from `LOG_LEVEL` up. The API writes one
line per request, except for successful health checks and scrapes: the time, then a JSON object with the
request ID, method, route template, status and duration.
Every audit entry is also logged, with its ids and without its details.

`/metrics` on the API and the poller port are unauthenticated and expose route shapes, latencies,
and counters. Keep them on an internal network ([limitations](../limitations.md)).

The canonical gate produces:

- `performance.json`: request count, throughput and p50/p95/p99 latency of `/health/live`, which
  measures the HTTP stack without the database;
- `failure-report.json`: how long the test of each named failure took: a crashed worker, a crash after
  the answer was stored, a sender that wakes up late, a provider outage, a slow provider, an exhausted
  retry budget and a broker outage;
- `query-plans.json`: PostgreSQL before/after index plans over 5,000 rollback-only rows;
- `metrics.txt` and `otel-collector.log`: scrape and trace-receipt proof.

These are measured development/CI observations. RelayPay defines no production SLO from them.
The workload is intentionally bounded and contains synthetic data only.
