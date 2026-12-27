"""Container health check: fails when the poller has not finished a round of its tasks lately."""

import os
import time
import urllib.request

# A round normally takes seconds. Every network call and lock wait in it has a limit, and this is
# above their sum, so an older timestamp means that the loop is stuck.
MAX_ROUND_SECONDS = 180
METRIC = "relaypay_poller_last_round_timestamp_seconds "


def seconds_since_last_round(metrics: str, now: float) -> float:
    [line] = [line for line in metrics.splitlines() if line.startswith(METRIC)]
    return now - float(line.removeprefix(METRIC))


def main() -> None:
    port = os.environ.get("PROMETHEUS_WORKER_PORT", "9100")
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5) as response:
        elapsed = seconds_since_last_round(response.read().decode(), time.time())
    if elapsed > MAX_ROUND_SECONDS:
        raise SystemExit(f"the poller finished its last round {elapsed:.0f} seconds ago")


if __name__ == "__main__":
    main()
