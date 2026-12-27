"""The operator API: one module per area, all under the same session, CSRF and tenant rules."""

from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Header
from relaypay.agent_runtime.contracts import StructuredModelProvider
from relaypay.config import Settings
from relaypay.demo_scenarios.service import ScenarioFaultController
from relaypay.disputes.network import DeterministicDisputeNetwork
from relaypay.disputes.service import DisputeNetwork
from relaypay.event_delivery.delivery import WebhookTransport
from relaypay.identity.security import Principal, verify_csrf
from relaypay.provider_operations.service import ProviderTransport
from relaypay.risk_review.provider import RiskFindingsFakeProvider
from relaypay.settlement_intelligence.provider import SettlementFakeProvider
from relaypay.subscriptions.execution import CommunicationNetwork, RecurringPaymentNetwork
from relaypay.subscriptions.network import (
    DeterministicCommunicationNetwork,
    DeterministicRecurringPaymentNetwork,
)
from sqlalchemy.orm import Session, sessionmaker

from apps.api.routes.admin import (
    connectors,
    demo,
    disputes,
    merchants,
    reconciliation,
    records,
    recovery,
    risk,
    settlement,
    tenancy,
    workflows,
)
from apps.api.routes.admin.common import AdminDeps

AREAS = (
    tenancy,
    records,
    merchants,
    reconciliation,
    connectors,
    workflows,
    disputes,
    recovery,
    settlement,
    risk,
    demo,
)


def build_admin_router(
    *,
    settings: Settings,
    session_factory: sessionmaker[Session],
    provider_transport: ProviderTransport,
    fault_controller: ScenarioFaultController,
    webhook_transport: WebhookTransport,
    principal_dependency: Callable[..., Principal],
    dispute_network: DisputeNetwork | None = None,
    communication_network: CommunicationNetwork | None = None,
    recurring_payment_network: RecurringPaymentNetwork | None = None,
    settlement_model_provider: StructuredModelProvider | None = None,
    risk_findings_provider: StructuredModelProvider | None = None,
) -> APIRouter:
    def writer(
        principal: Annotated[Principal, Depends(principal_dependency)],
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> Principal:
        """What a write route asks for instead of the principal, so it cannot forget the token."""
        with session_factory() as session, session.begin():
            verify_csrf(
                session,
                principal=principal,
                csrf_token=csrf_token,
                csrf_secret=settings.CSRF_SECRET.get_secret_value(),
            )
        return principal

    deps = AdminDeps(
        settings=settings,
        session_factory=session_factory,
        principal=principal_dependency,
        writer=writer,
        provider_transport=provider_transport,
        fault_controller=fault_controller,
        webhook_transport=webhook_transport,
        dispute_network=dispute_network or DeterministicDisputeNetwork(),
        communication_network=communication_network or DeterministicCommunicationNetwork(),
        recurring_payment_network=recurring_payment_network
        or DeterministicRecurringPaymentNetwork(),
        settlement_model_provider=settlement_model_provider or SettlementFakeProvider(),
        risk_findings_provider=risk_findings_provider or RiskFindingsFakeProvider(),
    )
    router = APIRouter(prefix="/api", tags=["admin"])
    for area in AREAS:
        area.add_routes(router, deps)
    return router
