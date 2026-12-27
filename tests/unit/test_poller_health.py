"""The poller's container health check, against the metrics that a poller serves."""

import time
from collections.abc import Iterator

import pytest
from prometheus_client import start_http_server
from relaypay.observability.metrics import OperationsMetrics

from apps.worker.health import MAX_ROUND_SECONDS, main


@pytest.fixture
def poller(monkeypatch: pytest.MonkeyPatch) -> Iterator[OperationsMetrics]:
    metrics = OperationsMetrics()
    server, thread = start_http_server(0, addr="127.0.0.1", registry=metrics.registry)
    monkeypatch.setenv("PROMETHEUS_WORKER_PORT", str(server.server_port))
    yield metrics
    server.shutdown()
    server.server_close()
    thread.join()


def test_a_poller_that_finishes_its_rounds_is_healthy(poller: OperationsMetrics) -> None:
    poller.poller_last_round.set(time.time() - MAX_ROUND_SECONDS + 30)
    main()


def test_a_poller_whose_last_round_is_too_old_is_not(poller: OperationsMetrics) -> None:
    poller.poller_last_round.set(time.time() - MAX_ROUND_SECONDS - 30)
    with pytest.raises(SystemExit, match="finished its last round 2[01][0-9] seconds ago"):
        main()
