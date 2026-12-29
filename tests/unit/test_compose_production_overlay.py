import functools
import ipaddress
import json
import os
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import pytest
from relaypay.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
OBSERVABILITY_SERVICES = {"otel-collector", "prometheus", "grafana"}
LOOPBACK_PORTS = {
    "otel-collector": {"4317", "4318"},
    "prometheus": {"9090"},
    "grafana": {"3001"},
}


@functools.cache  # The result is shared: no test may change it.
def _render_production_config(*profile_args: str, production: bool = True) -> dict[str, Any]:
    standalone = shutil.which("docker-compose")
    docker = shutil.which("docker")
    if standalone is None and docker is None:
        pytest.skip("docker CLI not available; native Compose rendering needs it")
    # Shell-level COMPOSE_* variables (COMPOSE_PROFILES, COMPOSE_FILE) would change the graph.
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR") if key in os.environ}
    # Fixed argv; the Compose files are repository-controlled.
    command = [standalone] if standalone else [docker, "compose"]
    with tempfile.TemporaryDirectory(prefix="relaypay-compose-check-") as home:
        env["HOME"] = home
        env["DOCKER_CONFIG"] = home
        result = subprocess.run(  # noqa: S603
            [
                *command,
                "--env-file",
                ".env.production.example" if production else ".env.example",
                "-f",
                "compose.yaml",
                *(["-f", "compose.production.yaml"] if production else []),
                *profile_args,
                "config",
                "--format",
                "json",
            ],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    assert result.returncode == 0, result.stderr
    config: dict[str, Any] = json.loads(result.stdout)
    return config


def test_observability_services_stay_absent_without_their_profile() -> None:
    config = _render_production_config()

    assert OBSERVABILITY_SERVICES.isdisjoint(config["services"])


def test_observability_ports_bind_only_to_loopback_when_profile_enabled() -> None:
    services = _render_production_config("--profile", "observability")["services"]

    for name, expected_ports in LOOPBACK_PORTS.items():
        ports = services[name]["ports"]
        assert {str(port["published"]) for port in ports} == expected_ports, name
        assert {port.get("host_ip") for port in ports} == {"127.0.0.1"}, name


def test_only_caddy_publishes_on_all_interfaces() -> None:
    config = _render_production_config("--profile", "observability", "--profile", "edge")
    services = config["services"]

    for name, service in services.items():
        if name == "caddy":
            continue
        for port in service.get("ports", []):
            assert port.get("host_ip") == "127.0.0.1", (name, port)
    assert {str(port["published"]) for port in services["caddy"]["ports"]} == {"80", "443"}


def test_internal_telemetry_path_still_targets_the_collector_service() -> None:
    services = _render_production_config("--profile", "observability")["services"]

    assert (
        services["api"]["environment"]["OTEL_EXPORTER_OTLP_ENDPOINT"]
        == "http://otel-collector:4318"
    )
    assert services["grafana"]["depends_on"]["prometheus"]["condition"] == "service_started"


@pytest.mark.parametrize("production", [True, False])
def test_database_credentials_are_scoped_to_their_services(production: bool) -> None:
    services = _render_production_config(production=production)["services"]
    expected = {
        "api": {"RELAYPAY"},
        "bank": {"BANK"},
        "commerce": {"COMMERCE"},
        "provider": {"PROVIDER"},
        "receiver": {"RECEIVER"},
        "poller": {"RELAYPAY", "COMMERCE"},
        "migrate": {
            "RELAYPAY",
            "PROVIDER",
            "COMMERCE",
            "BANK",
            "RECEIVER",
            "RELAYPAY_MIGRATION",
            "PROVIDER_MIGRATION",
            "BANK_MIGRATION",
            "COMMERCE_MIGRATION",
        },
    }
    for name, service in services.items():
        roles = {
            key.removesuffix("_DATABASE_URL")
            for key, value in service.get("environment", {}).items()
            if key.endswith("_DATABASE_URL") and value
        }
        assert roles == expected.get(name, set()), name


def test_api_trusts_only_caddys_address_on_the_ingress_network() -> None:
    services = _render_production_config("--profile", "edge")["services"]
    caddy_ip = services["caddy"]["networks"]["ingress"]["ipv4_address"]
    assert services["api"]["environment"]["FORWARDED_ALLOW_IPS"] == caddy_ip
    assert set(services["caddy"]["networks"]) == {"ingress"}


def test_dynamic_ingress_addresses_cannot_take_caddys_address() -> None:
    config = _render_production_config("--profile", "edge")
    caddy_ip = ipaddress.ip_address(
        config["services"]["caddy"]["networks"]["ingress"]["ipv4_address"]
    )
    (pool,) = config["networks"]["ingress"]["ipam"]["config"]
    assert caddy_ip in ipaddress.ip_network(pool["subnet"])
    # Docker does not reserve static addresses, so the API, console, or receiver could
    # otherwise be assigned Caddy's address first and stop Caddy from starting.
    assert caddy_ip not in ipaddress.ip_network(pool["ip_range"])


@pytest.mark.parametrize("service", ["migrate", "api", "poller", "receiver", "provider"])
def test_edited_production_example_starts_every_python_service(service: str) -> None:
    """Every setting production validation demands must reach the container's environment."""
    environment = _render_production_config()["services"][service]["environment"]
    values = {
        key: secrets.token_urlsafe(32) if str(value).startswith("GENERATE_") else value
        for key, value in environment.items()
        if key in Settings.model_fields and value not in (None, "")
    }
    for name in ("RELAYPAY", "PROVIDER", "RECEIVER"):
        values.setdefault(f"{name}_DATABASE_URL", "postgresql+psycopg://app:pw@db:5432/app")

    assert Settings(_env_file=None, **values).APP_ENV == "production"  # type: ignore[arg-type]
