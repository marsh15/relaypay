import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from relaypay.errors import RelayPayError, not_found
from relaypay.identity.models import (
    APIKey,
    APIKeyVersion,
    AuditRecord,
    Environment,
    Organisation,
    OrganisationMembership,
    User,
)
from relaypay.identity.security import IssuedAPIKey, Principal, issue_api_key
from relaypay.ids import new_public_id
from relaypay.observability.service import emit_structured_audit


def require_organisation_admin(principal: Principal) -> None:
    if principal.kind != "SESSION" or principal.membership_role != "ORGANISATION_ADMIN":
        raise RelayPayError(
            code="FORBIDDEN",
            message="Organisation administrator permission required",
            http_status=403,
        )


def require_operator(principal: Principal) -> None:
    """For working the queues: lookups, mismatches, failed runs. None of it sends or books money."""
    operators = {"ORGANISATION_ADMIN", "OPERATIONS_ANALYST"}
    if principal.kind != "SESSION" or principal.membership_role not in operators:
        raise RelayPayError(
            code="FORBIDDEN",
            message="Operations analyst or organisation administrator permission required",
            http_status=403,
        )


def provision_organisation(session: Session, *, principal: Principal, name: str) -> Organisation:
    if principal.kind != "SESSION" or principal.platform_role != "PLATFORM_ADMIN":
        raise RelayPayError(
            code="FORBIDDEN", message="Platform administrator permission required", http_status=403
        )
    organisation = Organisation(public_id=new_public_id("org"), name=name, status="ACTIVE")
    session.add(organisation)
    session.flush()
    if principal.user_id is not None:
        session.add(
            OrganisationMembership(
                organisation_id=organisation.id,
                user_id=principal.user_id,
                role="ORGANISATION_ADMIN",
                status="ACTIVE",
            )
        )
    append_audit(
        session,
        principal=principal,
        action="ORGANISATION_PROVISIONED",
        target_type="ORGANISATION",
        target_id=organisation.public_id,
    )
    return organisation


def display_names(session: Session, user_ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    """The names of the people who prepared, decided or wrote something."""
    wanted = {user_id for user_id in user_ids if user_id is not None}
    if not wanted:
        return {}
    rows = session.execute(select(User.id, User.display_name).where(User.id.in_(wanted)))
    return dict(rows.tuples().all())


def append_audit(
    session: Session,
    *,
    principal: Principal,
    action: str,
    target_type: str,
    target_id: str,
    environment_id: uuid.UUID | None = None,
    details: dict[str, object] | None = None,
) -> None:
    _record_audit(
        session,
        AuditRecord(
            public_id=new_public_id("aud"),
            organisation_id=principal.organisation_id,
            environment_id=environment_id,
            actor_type="API_KEY" if principal.kind == "API_KEY" else "USER",
            actor_id=principal.api_key_id if principal.kind == "API_KEY" else principal.user_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            details=details or {},
        ),
    )


def append_system_audit(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    action: str,
    target_type: str,
    target_id: str,
    details: dict[str, object],
) -> None:
    """Record something RelayPay noticed by itself and a person has to act on."""
    _record_audit(
        session,
        AuditRecord(
            public_id=new_public_id("aud"),
            organisation_id=organisation_id,
            environment_id=environment_id,
            actor_type="SYSTEM",
            action=action,
            target_type=target_type,
            target_id=target_id,
            details=details,
        ),
    )


def _record_audit(session: Session, audit: AuditRecord) -> None:
    session.add(audit)
    emit_structured_audit(
        audit_id=audit.public_id,
        action=audit.action,
        actor_type=audit.actor_type,
        actor_id=audit.actor_id,
        organisation_id=audit.organisation_id,
        environment_id=audit.environment_id,
        target_type=audit.target_type,
        target_id=audit.target_id,
    )


def list_environments(session: Session, principal: Principal) -> list[Environment]:
    return list(
        session.scalars(
            select(Environment)
            .where(Environment.organisation_id == principal.organisation_id)
            .order_by(Environment.environment_type.desc())
        )
    )


def list_memberships(
    session: Session, principal: Principal
) -> list[tuple[OrganisationMembership, User]]:
    return list(
        session.execute(
            select(OrganisationMembership, User)
            .join(User, User.id == OrganisationMembership.user_id)
            .where(OrganisationMembership.organisation_id == principal.organisation_id)
            .order_by(User.email_normalized)
        ).tuples()
    )


def _has_other_admin(session: Session, organisation_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    return (
        session.scalar(
            select(OrganisationMembership.user_id)
            .join(User, User.id == OrganisationMembership.user_id)
            .where(
                OrganisationMembership.organisation_id == organisation_id,
                OrganisationMembership.user_id != user_id,
                OrganisationMembership.role == "ORGANISATION_ADMIN",
                OrganisationMembership.status == "ACTIVE",
                User.status == "ACTIVE",
            )
            .limit(1)
        )
        is not None
    )


def set_membership(
    session: Session,
    *,
    principal: Principal,
    email: str,
    role: str,
    status: Literal["ACTIVE", "DISABLED"],
) -> OrganisationMembership:
    require_organisation_admin(principal)
    # One membership change per organisation at a time, so two administrators removing each
    # other cannot both pass the last-administrator check.
    session.scalar(
        select(Organisation.id)
        .where(Organisation.id == principal.organisation_id)
        .with_for_update(key_share=True)
    )
    user = session.scalar(select(User).where(User.email_normalized == email.strip().casefold()))
    if user is None:
        raise not_found("User")
    membership = session.scalar(
        select(OrganisationMembership)
        .where(
            OrganisationMembership.organisation_id == principal.organisation_id,
            OrganisationMembership.user_id == user.id,
        )
        .with_for_update()
    )
    action = "MEMBERSHIP_UPDATED"
    if membership is None and principal.platform_role != "PLATFORM_ADMIN":
        # An organisation admin may attach only a user who belongs to no organisation yet.
        # Enrolling another tenant's user would reveal them and, with a second membership,
        # make their console sign-in ask for an organisation. Answer as for an unknown email.
        elsewhere = session.scalar(
            select(OrganisationMembership.organisation_id)
            .where(OrganisationMembership.user_id == user.id)
            .limit(1)
        )
        if elsewhere is not None:
            raise not_found("User")
    if membership is None:
        membership = OrganisationMembership(
            organisation_id=principal.organisation_id,
            user_id=user.id,
            role=role,
            status=status,
        )
        session.add(membership)
        action = "MEMBERSHIP_CREATED"
    else:
        if (role, status) != ("ORGANISATION_ADMIN", "ACTIVE") and not _has_other_admin(
            session, principal.organisation_id, user.id
        ):
            raise RelayPayError(
                code="LAST_ORGANISATION_ADMIN",
                message="An organisation must keep at least one active administrator",
                http_status=409,
            )
        membership.role = role
        membership.status = status
    append_audit(
        session,
        principal=principal,
        action=action,
        target_type="ORGANISATION_MEMBERSHIP",
        target_id=str(user.id),
        details={"role": role, "status": status},
    )
    return membership


def _environment(session: Session, principal: Principal, public_id: str) -> Environment:
    environment = session.scalar(
        select(Environment).where(
            Environment.organisation_id == principal.organisation_id,
            Environment.public_id == public_id,
            Environment.status == "ACTIVE",
        )
    )
    if environment is None:
        raise not_found("Environment")
    return environment


def create_api_key(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    name: str,
    scopes: list[str],
    pepper: str,
) -> tuple[APIKey, APIKeyVersion, IssuedAPIKey]:
    require_organisation_admin(principal)
    environment = _environment(session, principal, environment_public_id)
    issued, digest = issue_api_key(
        pepper=pepper,
        environment_type=environment.environment_type,  # type: ignore[arg-type]
    )
    key = APIKey(
        public_id=new_public_id("key"),
        organisation_id=principal.organisation_id,
        environment_id=environment.id,
        name=name,
        scopes=scopes,
        status="ACTIVE",
    )
    session.add(key)
    session.flush()
    version = APIKeyVersion(
        organisation_id=principal.organisation_id,
        environment_id=environment.id,
        api_key_id=key.id,
        version=1,
        public_prefix=issued.public_prefix,
        secret_digest=digest,
        status="ACTIVE",
        activated_at=datetime.now(UTC),
    )
    session.add(version)
    append_audit(
        session,
        principal=principal,
        environment_id=environment.id,
        action="API_KEY_CREATED",
        target_type="API_KEY",
        target_id=key.public_id,
        details={"version": 1, "scopes": scopes},
    )
    return key, version, issued


def rotate_api_key(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    key_public_id: str,
    pepper: str,
) -> tuple[APIKeyVersion, IssuedAPIKey]:
    require_organisation_admin(principal)
    environment = _environment(session, principal, environment_public_id)
    key = session.scalar(
        select(APIKey)
        .where(
            APIKey.organisation_id == principal.organisation_id,
            APIKey.environment_id == environment.id,
            APIKey.public_id == key_public_id,
            APIKey.status == "ACTIVE",
        )
        .with_for_update()
    )
    if key is None:
        raise not_found("API key")
    next_version = (
        session.scalar(
            select(func.max(APIKeyVersion.version)).where(APIKeyVersion.api_key_id == key.id)
        )
        or 0
    ) + 1
    issued, digest = issue_api_key(
        pepper=pepper,
        environment_type=environment.environment_type,  # type: ignore[arg-type]
    )
    version = APIKeyVersion(
        organisation_id=principal.organisation_id,
        environment_id=environment.id,
        api_key_id=key.id,
        version=next_version,
        public_prefix=issued.public_prefix,
        secret_digest=digest,
        status="PENDING",
    )
    session.add(version)
    append_audit(
        session,
        principal=principal,
        environment_id=environment.id,
        action="API_KEY_ROTATED",
        target_type="API_KEY",
        target_id=key.public_id,
        details={"version": next_version},
    )
    return version, issued


def activate_api_key_version(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    key_public_id: str,
    version_number: int,
) -> None:
    require_organisation_admin(principal)
    environment = _environment(session, principal, environment_public_id)
    key = session.scalar(
        select(APIKey)
        .where(
            APIKey.organisation_id == principal.organisation_id,
            APIKey.environment_id == environment.id,
            APIKey.public_id == key_public_id,
            APIKey.status == "ACTIVE",
        )
        .with_for_update()
    )
    if key is None:
        raise not_found("API key")
    versions = list(
        session.scalars(
            select(APIKeyVersion).where(APIKeyVersion.api_key_id == key.id).with_for_update()
        )
    )
    target = next((item for item in versions if item.version == version_number), None)
    if target is None or target.status != "PENDING":
        raise RelayPayError(
            code="INVALID_KEY_VERSION", message="Pending API key version not found", http_status=409
        )
    now = datetime.now(UTC)
    for item in versions:
        if item.status == "ACTIVE":
            item.status = "REVOKED"
            item.revoked_at = now
    session.flush()
    target.status = "ACTIVE"
    target.activated_at = now
    append_audit(
        session,
        principal=principal,
        environment_id=environment.id,
        action="API_KEY_VERSION_ACTIVATED",
        target_type="API_KEY",
        target_id=key.public_id,
        details={"version": version_number},
    )


def revoke_api_key(
    session: Session, *, principal: Principal, environment_public_id: str, key_public_id: str
) -> None:
    require_organisation_admin(principal)
    environment = _environment(session, principal, environment_public_id)
    key = session.scalar(
        select(APIKey)
        .where(
            APIKey.organisation_id == principal.organisation_id,
            APIKey.environment_id == environment.id,
            APIKey.public_id == key_public_id,
        )
        .with_for_update()
    )
    if key is None:
        raise not_found("API key")
    now = datetime.now(UTC)
    key.status = "REVOKED"
    key.revoked_at = now
    for version in session.scalars(
        select(APIKeyVersion).where(APIKeyVersion.api_key_id == key.id).with_for_update()
    ):
        if version.status != "REVOKED":
            version.status = "REVOKED"
            version.revoked_at = now
    append_audit(
        session,
        principal=principal,
        environment_id=environment.id,
        action="API_KEY_REVOKED",
        target_type="API_KEY",
        target_id=key.public_id,
    )


def set_api_key_scopes(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    key_public_id: str,
    scopes: list[str],
) -> APIKey:
    require_organisation_admin(principal)
    environment = _environment(session, principal, environment_public_id)
    key = session.scalar(
        select(APIKey)
        .where(
            APIKey.organisation_id == principal.organisation_id,
            APIKey.environment_id == environment.id,
            APIKey.public_id == key_public_id,
            APIKey.status == "ACTIVE",
        )
        .with_for_update()
    )
    if key is None:
        raise not_found("API key")
    key.scopes = scopes
    append_audit(
        session,
        principal=principal,
        environment_id=environment.id,
        action="API_KEY_SCOPES_CHANGED",
        target_type="API_KEY",
        target_id=key.public_id,
        details={"scopes": scopes},
    )
    return key
