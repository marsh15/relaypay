"""The Scenario Lab's lost-response scenario."""

from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header
from pydantic import Field
from relaypay.contracts import StrictRequest
from relaypay.demo_scenarios.service import (
    read_scenario_run,
    run_lost_capture_scenario,
)
from relaypay.identity.security import Principal
from relaypay.identity.service import (
    require_organisation_admin,
)

from apps.api.routes.admin.common import AdminDeps


class ScenarioCreate(StrictRequest):
    scenario_type: Literal["LOST_CAPTURE_RESPONSE"] = Field(alias="scenarioType")


def add_routes(router: APIRouter, deps: AdminDeps) -> None:
    PrincipalDep = Annotated[Principal, Depends(deps.principal)]
    session_factory = deps.session_factory
    settings = deps.settings
    require_csrf = deps.require_csrf
    provider_transport = deps.provider_transport
    fault_controller = deps.fault_controller
    webhook_transport = deps.webhook_transport

    @router.post("/demo/scenarios", status_code=201)
    def create_scenario(
        payload: ScenarioCreate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        require_organisation_admin(principal)
        result = run_lost_capture_scenario(
            session_factory,
            organisation_id=principal.organisation_id,
            settings=settings,
            provider_transport=provider_transport,
            fault_controller=fault_controller,
            webhook_transport=webhook_transport,
        )
        return asdict(result)

    @router.get("/demo/scenarios/{scenario_run_id}")
    def get_scenario(scenario_run_id: str, principal: PrincipalDep) -> dict[str, object]:
        return asdict(
            read_scenario_run(
                session_factory,
                organisation_id=principal.organisation_id,
                scenario_run_id=scenario_run_id,
            )
        )
