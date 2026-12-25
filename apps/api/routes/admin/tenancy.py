"""Environments, organisations, memberships and API keys."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header
from pydantic import Field
from relaypay.contracts import StrictRequest
from relaypay.identity.security import APIKeyScope, Principal
from relaypay.identity.service import (
    activate_api_key_version,
    create_api_key,
    list_environments,
    list_memberships,
    provision_organisation,
    revoke_api_key,
    rotate_api_key,
    set_api_key_scopes,
    set_membership,
)

from apps.api.routes.admin.common import AdminDeps


class APIKeyCreate(StrictRequest):
    name: str = Field(min_length=1, max_length=128)
    scopes: list[APIKeyScope] = Field(min_length=1, max_length=32)


class OrganisationCreate(StrictRequest):
    name: str = Field(min_length=1, max_length=128)


class MembershipUpdate(StrictRequest):
    email: str = Field(min_length=3, max_length=320)
    role: Literal["ORGANISATION_ADMIN", "DEVELOPER", "VIEWER", "OPERATIONS_ANALYST", "APPROVER"]
    status: Literal["ACTIVE", "DISABLED"] = "ACTIVE"


class APIKeyScopesUpdate(StrictRequest):
    scopes: list[APIKeyScope] = Field(min_length=1, max_length=32)


def add_routes(router: APIRouter, deps: AdminDeps) -> None:
    PrincipalDep = Annotated[Principal, Depends(deps.principal)]
    session_factory = deps.session_factory
    settings = deps.settings
    require_csrf = deps.require_csrf

    @router.get("/admin/v1/environments")
    def get_environments(principal: PrincipalDep) -> list[dict[str, str]]:
        with session_factory() as session, session.begin():
            return [
                {
                    "id": item.public_id,
                    "name": item.name,
                    "type": item.environment_type,
                    "status": item.status,
                }
                for item in list_environments(session, principal)
            ]

    @router.post("/admin/v1/organisations", status_code=201)
    def post_organisation(
        payload: OrganisationCreate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, str]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            organisation = provision_organisation(session, principal=principal, name=payload.name)
            return {"id": organisation.public_id, "name": organisation.name}

    @router.get("/admin/v1/memberships")
    def get_memberships(principal: PrincipalDep) -> list[dict[str, str]]:
        with session_factory() as session, session.begin():
            return [
                {
                    "userId": str(user.id),
                    "email": user.email_normalized,
                    "displayName": user.display_name,
                    "role": membership.role,
                    "status": membership.status,
                }
                for membership, user in list_memberships(session, principal)
            ]

    @router.put("/admin/v1/memberships")
    def put_membership(
        payload: MembershipUpdate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, str]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            membership = set_membership(
                session,
                principal=principal,
                email=payload.email,
                role=payload.role,
                status=payload.status,
            )
            return {
                "userId": str(membership.user_id),
                "role": membership.role,
                "status": membership.status,
            }

    @router.post("/admin/v1/environments/{environment_id}/api-keys", status_code=201)
    def post_api_key(
        environment_id: str,
        payload: APIKeyCreate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            key, version, issued = create_api_key(
                session,
                principal=principal,
                environment_public_id=environment_id,
                name=payload.name,
                scopes=list(payload.scopes),
                pepper=settings.API_KEY_PEPPER.get_secret_value(),
            )
            return {
                "id": key.public_id,
                "version": version.version,
                "secret": issued.plaintext,
                "status": version.status,
            }

    @router.post(
        "/admin/v1/environments/{environment_id}/api-keys/{key_id}/rotate",
        status_code=201,
    )
    def post_api_key_rotation(
        environment_id: str,
        key_id: str,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            version, issued = rotate_api_key(
                session,
                principal=principal,
                environment_public_id=environment_id,
                key_public_id=key_id,
                pepper=settings.API_KEY_PEPPER.get_secret_value(),
            )
            return {
                "version": version.version,
                "secret": issued.plaintext,
                "status": version.status,
            }

    @router.post(
        "/admin/v1/environments/{environment_id}/api-keys/{key_id}/versions/{version}/activate"
    )
    def post_api_key_activation(
        environment_id: str,
        key_id: str,
        version: int,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            activate_api_key_version(
                session,
                principal=principal,
                environment_public_id=environment_id,
                key_public_id=key_id,
                version_number=version,
            )
        return {"version": version, "status": "ACTIVE"}

    @router.post("/admin/v1/environments/{environment_id}/api-keys/{key_id}/revoke")
    def post_api_key_revocation(
        environment_id: str,
        key_id: str,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, str]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            revoke_api_key(
                session,
                principal=principal,
                environment_public_id=environment_id,
                key_public_id=key_id,
            )
        return {"id": key_id, "status": "REVOKED"}

    @router.patch("/admin/v1/environments/{environment_id}/api-keys/{key_id}/scopes")
    def patch_api_key_scopes(
        environment_id: str,
        key_id: str,
        payload: APIKeyScopesUpdate,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            key = set_api_key_scopes(
                session,
                principal=principal,
                environment_public_id=environment_id,
                key_public_id=key_id,
                scopes=list(payload.scopes),
            )
            return {"id": key.public_id, "scopes": key.scopes}
