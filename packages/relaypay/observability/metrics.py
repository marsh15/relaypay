from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from typing import ParamSpec, TypeVar

from fastapi import FastAPI, Request, Response
from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    start_http_server,
)

from relaypay.config import Settings

P = ParamSpec("P")
R = TypeVar("R")

# Finite label values for request-derived dimensions. Client-chosen paths and method
# tokens must never become label values, or every probe mints a new Prometheus series.
UNMATCHED_ROUTE = "unmatched"
OTHER_METHOD = "OTHER"
_STANDARD_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"}
)


def http_method_label(method: str) -> str:
    return method if method in _STANDARD_METHODS else OTHER_METHOD


def http_route_label(request: Request) -> str:
    """Route template for a matched request, otherwise the single unmatched sentinel."""
    route = getattr(request.scope.get("route"), "path", None)
    return route if isinstance(route, str) else UNMATCHED_ROUTE


class OperationsMetrics:
    """Low-cardinality metrics shared by API and worker instrumentation."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry(auto_describe=True)
        self.http_requests = Counter(
            "relaypay_http_requests",
            "HTTP requests completed.",
            ("service", "method", "route", "status_class"),
            registry=self.registry,
        )
        self.http_latency = Histogram(
            "relaypay_http_request_duration_seconds",
            "HTTP request latency.",
            ("service", "method", "route"),
            buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
            registry=self.registry,
        )
        self.payments = Counter(
            "relaypay_payments_processed",
            "Payment operations processed.",
            ("kind", "outcome"),
            registry=self.registry,
        )
        self.payouts = Counter(
            "relaypay_payouts_processed",
            "Payout attempts processed.",
            ("outcome",),
            registry=self.registry,
        )
        self.webhooks = Counter(
            "relaypay_webhook_deliveries",
            "Webhook deliveries processed.",
            ("outcome",),
            registry=self.registry,
        )
        self.portfolio_completion = Gauge(
            "relaypay_portfolio_completion_rate",
            "Cross-workflow completion rate (raw or approval-adjusted).",
            ("kind",),
            registry=self.registry,
        )
        self.portfolio_recovery_rate = Gauge(
            "relaypay_portfolio_recovery_rate",
            "Recovered recovery cases over eligible cases.",
            registry=self.registry,
        )
        self.portfolio_handling_reduction = Gauge(
            "relaypay_portfolio_handling_time_reduction",
            "Synthetic handling-time reduction versus the versioned manual baseline.",
            registry=self.registry,
        )
        self.portfolio_model_cost = Gauge(
            "relaypay_portfolio_model_cost_usd_micros",
            "Model USD micros per completed workflow.",
            registry=self.registry,
        )
        self.portfolio_analyst_interventions = Gauge(
            "relaypay_portfolio_analyst_intervention_rate",
            "Analyst edits, cancellations, or rerouting over completed workflows.",
            registry=self.registry,
        )
        self.portfolio_invalid_actions = Gauge(
            "relaypay_portfolio_invalid_action_rate",
            "Policy-blocked or suppressed actions over proposed actions.",
            registry=self.registry,
        )
        self.mismatches = Gauge(
            "relaypay_reconciliation_mismatches",
            "Current reconciliation mismatch count.",
            ("status",),
            registry=self.registry,
        )
        self.claim_depth = Gauge(
            "relaypay_claim_depth",
            "Current claimable work depth.",
            ("queue",),
            registry=self.registry,
        )
        self.worker_latency = Histogram(
            "relaypay_worker_processing_seconds",
            "Worker task processing latency.",
            ("task",),
            buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
            registry=self.registry,
        )
        self.rate_limit_decisions = Counter(
            "relaypay_api_rate_limit_decisions",
            "Per-API-key rate limit decisions (allowed, limited, failed_open).",
            ("outcome",),
            registry=self.registry,
        )
        self.recoveries = Counter(
            "relaypay_recoveries",
            "Recovery and expired-lease reclaim operations.",
            ("kind",),
            registry=self.registry,
        )
        self.contradictions = Counter(
            "relaypay_contradictions",
            "Provider, bank or recovery answers that contradict a finished result.",
            ("source",),
            registry=self.registry,
        )
        # A series that first appears at 1 has not increased, so an alert would miss the first one.
        for source in ("provider", "bank", "recovery"):
            self.contradictions.labels(source)
        self.worker_failures = Counter(
            "relaypay_worker_failures",
            "Worker tasks that ended with an error; the task runs again when it is next due.",
            ("task",),
            registry=self.registry,
        )
        self.poller_last_round = Gauge(
            "relaypay_poller_last_round_timestamp_seconds",
            "When the poller last finished a round of its tasks, in Unix time.",
            registry=self.registry,
        )
        self.circuit_state = Gauge(
            "relaypay_connector_circuit_state",
            "Connector circuit state as a one-hot gauge.",
            ("connector", "state"),
            registry=self.registry,
        )

    def observe_http(
        self,
        *,
        service: str,
        method: str,
        route: str,
        status_code: int,
        duration_seconds: float,
    ) -> None:
        method = http_method_label(method)
        status_class = f"{status_code // 100}xx"
        self.http_requests.labels(service, method, route, status_class).inc()
        self.http_latency.labels(service, method, route).observe(duration_seconds)

    @contextmanager
    def worker_timer(self, task: str) -> Iterator[None]:
        started = time.monotonic()
        try:
            yield
        except Exception:
            self.worker_failures.labels(task).inc()
            raise
        finally:
            self.worker_latency.labels(task).observe(time.monotonic() - started)

    def render(self) -> bytes:
        return generate_latest(self.registry)


_metrics: OperationsMetrics | None = None
_metrics_lock = threading.Lock()


def operations_metrics() -> OperationsMetrics:
    global _metrics
    with _metrics_lock:
        if _metrics is None:
            _metrics = OperationsMetrics()
        return _metrics


def observe_worker_task(task: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorate(function: Callable[P, R]) -> Callable[P, R]:
        @wraps(function)
        def measured(*args: P.args, **kwargs: P.kwargs) -> R:
            with operations_metrics().worker_timer(task):
                return function(*args, **kwargs)

        return measured

    return decorate


def install_asgi_metrics(app: FastAPI, settings: Settings, *, service: str) -> None:
    metrics = operations_metrics()

    @app.middleware("http")
    async def observe(request: Request, call_next):  # type: ignore[no-untyped-def]
        started = time.monotonic()
        status_code = 500  # what the client gets when the handler raises
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            metrics.observe_http(
                service=service,
                method=request.method,
                route=http_route_label(request),
                status_code=status_code,
                duration_seconds=time.monotonic() - started,
            )

    @app.get("/metrics", include_in_schema=False)
    def prometheus_metrics() -> Response:
        if not settings.OBSERVABILITY_ENABLED:
            return Response(status_code=404)
        return Response(
            content=metrics.render(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )


def start_worker_metrics_server(port: int) -> None:
    start_http_server(port, registry=operations_metrics().registry)
