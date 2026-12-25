"""What the admin route modules share: their dependencies and the rules every command follows."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Header
from fastapi.responses import Response
from pydantic import BaseModel
from relaypay.agent_runtime.contracts import StructuredModelProvider
from relaypay.agent_runtime.workflows import resolve_admin_scope
from relaypay.config import Settings
from relaypay.demo_scenarios.service import ScenarioFaultController
from relaypay.disputes.service import DisputeNetwork
from relaypay.errors import not_found
from relaypay.event_delivery.delivery import WebhookTransport
from relaypay.idempotency import build_fingerprint
from relaypay.identity.admin_commands import run_admin_command
from relaypay.identity.security import Principal, verify_csrf
from relaypay.merchant_balances.models import MerchantAccount
from relaypay.provider_operations.service import ProviderTransport
from relaypay.subscriptions.execution import CommunicationNetwork, RecurringPaymentNetwork
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255)]


@dataclass(frozen=True, slots=True)
class AdminDeps:
    settings: Settings
    session_factory: sessionmaker[Session]
    principal: Callable[..., Principal]
    provider_transport: ProviderTransport
    fault_controller: ScenarioFaultController
    webhook_transport: WebhookTransport
    dispute_network: DisputeNetwork
    communication_network: CommunicationNetwork
    recurring_payment_network: RecurringPaymentNetwork
    settlement_model_provider: StructuredModelProvider
    risk_findings_provider: StructuredModelProvider

    def require_csrf(self, principal: Principal, csrf_token: str | None) -> None:
        with self.session_factory() as session, session.begin():
            verify_csrf(
                session,
                principal=principal,
                csrf_token=csrf_token,
                csrf_secret=self.settings.CSRF_SECRET.get_secret_value(),
            )

    def run_once(
        self,
        principal: Principal,
        environment_id: str,
        idempotency_key: str,
        route: str,
        path_params: dict[str, str],
        body: BaseModel,
        command: Callable[[Session, uuid.UUID, uuid.UUID], dict[str, object]],
    ) -> Response:
        """Answer a command, and every repeat of its key, with the same stored bytes."""
        answer, repeated = run_admin_command(
            self.session_factory,
            scope=lambda session: resolve_admin_scope(
                session,
                principal=principal,
                environment_public_id=environment_id,
                permission="workflows:write",
            ),
            idempotency_key=idempotency_key,
            key_pepper=self.settings.IDEMPOTENCY_KEY_PEPPER.get_secret_value(),
            fingerprint=build_fingerprint(
                api_version="admin-v1",
                method="POST",
                route_template=f"/environments/{{environment_id}}{route}",
                path_params={"environment_id": environment_id, **path_params},
                body=body,
            ),
            command=command,
        )
        return Response(
            content=answer,
            status_code=201,
            media_type="application/json",
            headers={"Idempotency-Replayed": "true"} if repeated else None,
        )


def resolve_merchant_account(
    session: Session,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    merchant_account_public_id: str | None,
) -> MerchantAccount:
    """The named active merchant account, or the environment's default one."""
    statement = select(MerchantAccount).where(
        MerchantAccount.organisation_id == organisation_id,
        MerchantAccount.environment_id == environment_id,
        MerchantAccount.status == "ACTIVE",
    )
    if merchant_account_public_id is None:
        statement = statement.where(MerchantAccount.is_default.is_(True))
    else:
        statement = statement.where(MerchantAccount.public_id == merchant_account_public_id)
    account = session.scalar(statement)
    if account is None:
        raise not_found("Merchant account")
    return account
