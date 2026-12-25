"""Connector versions: create, verify and activate."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header
from pydantic import Field
from relaypay.connectors.adapters import (
    BankConnectorAdapter,
    CommerceConnectorAdapter,
    PaymentConnectorAdapter,
)
from relaypay.connectors.protocols import ConnectorAdapter
from relaypay.connectors.service import (
    activate_connector_version,
    connector_kind_of_version,
    create_connector_version,
    verify_connector_version,
)
from relaypay.contracts import StrictRequest
from relaypay.errors import RelayPayError
from relaypay.identity.security import Principal

from apps.api.routes.admin.common import AdminDeps


class ConnectorVersionCreate(StrictRequest):
    reference: str = Field(min_length=1, max_length=128)
    kind: Literal["PAYMENT", "BANK", "COMMERCE"]
    base_url: str = Field(alias="baseUrl", min_length=1, max_length=512)
    capabilities: list[str] = Field(min_length=1, max_length=16)
    timeout_ms: int = Field(alias="timeoutMs", ge=100, le=30000)
    credential_name: str = Field(
        default="api_secret", alias="credentialName", min_length=1, max_length=64
    )


class ConnectorVerify(StrictRequest):
    kind: Literal["PAYMENT", "BANK", "COMMERCE"]


def add_routes(router: APIRouter, deps: AdminDeps) -> None:
    PrincipalDep = Annotated[Principal, Depends(deps.principal)]
    session_factory = deps.session_factory
    settings = deps.settings
    require_csrf = deps.require_csrf

    @router.post(
        "/admin/v1/environments/{environment_id}/connector-versions",
        status_code=201,
    )
    def post_connector_version(
        environment_id: str,
        payload: ConnectorVersionCreate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            issued = create_connector_version(
                session,
                principal=principal,
                environment_public_id=environment_id,
                reference=payload.reference,
                kind=payload.kind,
                base_url=payload.base_url,
                capabilities=payload.capabilities,
                timeout_ms=payload.timeout_ms,
                encryption_key=settings.CONNECTOR_CREDENTIAL_ENCRYPTION_KEY.get_secret_value(),
                credential_name=payload.credential_name,
            )
        return {
            "connectorId": issued.connector_public_id,
            "versionId": issued.version_public_id,
            "version": issued.version,
            "credential": issued.credential,
        }

    @router.post(
        "/admin/v1/environments/{environment_id}/connector-versions/{version_id}/verify",
        status_code=204,
    )
    def post_connector_verify(
        environment_id: str,
        version_id: str,
        payload: ConnectorVerify,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> None:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            kind = connector_kind_of_version(
                session,
                principal=principal,
                environment_public_id=environment_id,
                version_public_id=version_id,
            )
        if payload.kind != kind:
            # Otherwise the health of one service would vouch for a connector to another.
            raise RelayPayError(
                code="CONNECTOR_KIND_MISMATCH",
                message="The connector is of a different kind",
                http_status=409,
            )
        adapter: ConnectorAdapter
        if payload.kind == "PAYMENT":
            adapter = PaymentConnectorAdapter(
                base_url=settings.PROVIDER_BASE_URL,
                signing_secret=settings.PROVIDER_SIGNING_SECRET.get_secret_value(),
                timeout_seconds=2,
            )
        elif payload.kind == "BANK":
            adapter = BankConnectorAdapter(
                base_url=settings.BANK_BASE_URL,
                signing_secret=settings.BANK_SIGNING_SECRET.get_secret_value(),
                timeout_seconds=2,
            )
        else:
            adapter = CommerceConnectorAdapter(
                base_url=settings.COMMERCE_BASE_URL,
                signing_secret=settings.COMMERCE_CONTROL_SECRET.get_secret_value(),
                timeout_seconds=2,
            )
        verify_connector_version(
            session_factory,
            principal=principal,
            environment_public_id=environment_id,
            version_public_id=version_id,
            adapter=adapter,
        )

    @router.post(
        "/admin/v1/environments/{environment_id}/connector-versions/{version_id}/activate",
        status_code=204,
    )
    def post_connector_activate(
        environment_id: str,
        version_id: str,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> None:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            activate_connector_version(
                session,
                principal=principal,
                environment_public_id=environment_id,
                version_public_id=version_id,
            )
