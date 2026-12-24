"""Inbound webhook admission waits on a database lock, so it must not run on the event loop."""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from apps.api.routes import inbound, inbound_psp


def test_connector_webhook_admission_runs_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    def accept(factory: object, **arguments: Any) -> tuple[None, bool]:
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        seen.append({"factory": factory, **arguments})
        return None, len(seen) > 1

    monkeypatch.setattr(inbound, "accept_inbound_webhook", accept)
    settings: Any = SimpleNamespace(
        COMMERCE_CONTROL_SECRET=SecretStr("synthetic"), INBOUND_WEBHOOK_REPLAY_SECONDS=300
    )
    factory: Any = object()
    app = FastAPI()
    app.include_router(inbound.build_inbound_router(settings=settings, session_factory=factory))
    with TestClient(app) as client:
        responses = [
            client.post(
                "/api/inbound/v1/connectors/con_1/events",
                content=b"{}",
                headers={
                    "X-Provider-Event-ID": "evt_1",
                    "X-Provider-Timestamp": "1",
                    "X-Provider-Signature": "v1=00",
                },
            )
            for _ in range(2)
        ]
    assert [item.status_code for item in responses] == [202, 200]
    assert seen[0]["factory"] is factory
    assert (seen[0]["connector_public_id"], seen[0]["body"]) == ("con_1", b"{}")


def test_psp_event_admission_runs_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    def accept(_: object, **arguments: Any) -> tuple[Any, bool]:
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        assert (arguments["provider"], arguments["body"]) == ("SIMULATOR", b"{}")
        return SimpleNamespace(public_id="pev_1", status="PENDING"), False

    monkeypatch.setattr(inbound_psp, "accept_psp_event", accept)
    settings: Any = SimpleNamespace(
        PROVIDER_WEBHOOK_SECRET=SecretStr("synthetic"), PSP_WEBHOOK_REPLAY_SECONDS=300
    )
    factory: Any = object()
    app = FastAPI()
    app.include_router(
        inbound_psp.build_inbound_psp_router(settings=settings, session_factory=factory)
    )
    with TestClient(app) as client:
        response = client.post("/api/inbound/v1/psp/simulator", content=b"{}")
    assert response.json() == {"id": "pev_1", "replayed": False, "status": "PENDING"}
