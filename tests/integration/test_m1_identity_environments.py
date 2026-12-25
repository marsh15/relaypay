import uuid

import pytest
from relaypay.database import build_engine, build_session_factory
from relaypay.errors import RelayPayError
from relaypay.identity.models import (
    APIKeyVersion,
    AuditRecord,
    Environment,
    Organisation,
    OrganisationMembership,
    User,
)
from relaypay.identity.security import (
    Principal,
    authenticate_api_key,
    authenticate_session,
    hash_password,
    issue_session,
)
from relaypay.identity.service import (
    activate_api_key_version,
    create_api_key,
    revoke_api_key,
    rotate_api_key,
    set_api_key_scopes,
    set_membership,
)
from relaypay.ids import new_public_id
from relaypay.payments.models import Customer, PaymentIntent
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from scripts.bootstrap_platform_admin import bootstrap_platform_admin
from scripts.seed import DemoOrganisation, _seed_colleagues, disable_demo_access
from tests.support.db import relaypay_database_url

pytestmark = pytest.mark.integration

DATABASE_URL = relaypay_database_url()
PEPPER = "m1-api-key-pepper-at-least-32-bytes"


def test_production_seed_disables_existing_demo_sessions_and_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email = f"demo-{uuid.uuid4().hex}@example.test"
    password = "Synthetic-Production-Migration-Test!"
    name = "Synthetic public demo"
    colleague = f"approver-{uuid.uuid4().hex}@example.test"
    monkeypatch.setattr(
        "scripts.seed.DEMO_ORGANISATIONS",
        (organisation := DemoOrganisation(name, email, password, ((colleague, "APPROVER"),)),),
    )
    engine = build_engine(DATABASE_URL, application_name="m1-production-seed-test")
    factory = build_session_factory(engine)
    with factory() as session, session.begin():
        user = User(
            email_normalized=email, display_name=name, password_hash=hash_password(password)
        )
        demo = Organisation(public_id=new_public_id("org"), name=name)
        other = Organisation(public_id=new_public_id("org"), name="Private tenant")
        session.add_all([user, demo, other])
        session.flush()
        session.add(
            OrganisationMembership(
                organisation_id=demo.id, user_id=user.id, role="ORGANISATION_ADMIN"
            )
        )
        environment = session.scalar(
            select(Environment).where(
                Environment.organisation_id == demo.id, Environment.environment_type == "TEST"
            )
        )
        assert environment is not None
        _, _, key = create_api_key(
            session,
            principal=_principal(demo, user),
            environment_public_id=environment.public_id,
            name="Previously issued key",
            scopes=["payments:read"],
            pepper=PEPPER,
        )
        issued = issue_session(
            session, email=email, password=password, session_secret=PEPPER, csrf_secret=PEPPER
        )
        session.flush()
        assert authenticate_session(session, token=issued.token, session_secret=PEPPER)
        assert authenticate_api_key(session, plaintext=key.plaintext, pepper=PEPPER)

        # The same people exist after every seed, once.
        for _ in range(2):
            _seed_colleagues(session, organisation)
            session.flush()
        approver = issue_session(
            session, email=colleague, password=password, session_secret=PEPPER, csrf_secret=PEPPER
        )
        session.flush()
        signed_in = authenticate_session(session, token=approver.token, session_secret=PEPPER)
        assert signed_in.membership_role == "APPROVER"

        disable_demo_access(session)
        disable_demo_access(session)

        with pytest.raises(RelayPayError):
            authenticate_session(session, token=approver.token, session_secret=PEPPER)
        assert other.status == "ACTIVE"
        with pytest.raises(RelayPayError) as login_error:
            issue_session(
                session, email=email, password=password, session_secret=PEPPER, csrf_secret=PEPPER
            )
        assert login_error.value.code == "INVALID_CREDENTIALS"
        with pytest.raises(RelayPayError) as session_error:
            authenticate_session(session, token=issued.token, session_secret=PEPPER)
        assert session_error.value.code == "UNAUTHENTICATED"
        with pytest.raises(RelayPayError) as key_error:
            authenticate_api_key(session, plaintext=key.plaintext, pepper=PEPPER)
        assert key_error.value.code == "UNAUTHENTICATED"
    engine.dispose()


def test_platform_bootstrap_requires_the_current_password_to_promote_an_existing_user() -> None:
    engine = build_engine(DATABASE_URL, application_name="m1-platform-promotion-test")
    factory = build_session_factory(engine)
    email = f"existing-{uuid.uuid4().hex}@example.test"
    password = "Synthetic-Existing-Password!"
    with factory() as session, session.begin():
        user = User(
            email_normalized=email, display_name="Existing", password_hash=hash_password(password)
        )
        session.add(user)
        session.flush()
        with pytest.raises(ValueError, match="current password"):
            bootstrap_platform_admin(
                session, email=email, password="different", display_name="Admin"
            )
        assert user.platform_role == "STANDARD"
        assert not bootstrap_platform_admin(
            session, email=email, password=password, display_name="Admin"
        )
        assert user.platform_role == "PLATFORM_ADMIN"
    engine.dispose()


def _principal(
    organisation: Organisation, user: User, *, role: str = "ORGANISATION_ADMIN"
) -> Principal:
    return Principal(
        kind="SESSION",
        organisation_id=organisation.id,
        organisation_public_id=organisation.public_id,
        environment_id=None,
        environment_public_id=None,
        display_name=user.display_name,
        scopes=frozenset(),
        membership_role=role,
        user_id=user.id,
    )


def test_memberships_key_rotation_scopes_revocation_and_audits() -> None:
    engine = build_engine(DATABASE_URL, application_name="m1-identity-test")
    factory = build_session_factory(engine)
    with factory() as session, session.begin():
        organisation = Organisation(
            public_id=new_public_id("org"), name="M1 identity test", status="ACTIVE"
        )
        admin = User(
            email_normalized=f"admin-{uuid.uuid4().hex}@example.test",
            display_name="M1 admin",
            password_hash=hash_password("Synthetic-M1-Admin-Password!"),
            platform_role="STANDARD",
            status="ACTIVE",
        )
        developer = User(
            email_normalized=f"developer-{uuid.uuid4().hex}@example.test",
            display_name="M1 developer",
            password_hash=hash_password("Synthetic-M1-Developer-Password!"),
            platform_role="STANDARD",
            status="ACTIVE",
        )
        session.add_all([organisation, admin, developer])
        session.flush()
        session.add(
            OrganisationMembership(
                organisation_id=organisation.id,
                user_id=admin.id,
                role="ORGANISATION_ADMIN",
                status="ACTIVE",
            )
        )
        session.flush()
        environments = list(
            session.scalars(
                select(Environment).where(Environment.organisation_id == organisation.id)
            )
        )
        assert {item.environment_type for item in environments} == {"TEST", "LIVE_LIKE"}
        test_environment = next(item for item in environments if item.environment_type == "TEST")
        live_environment = next(
            item for item in environments if item.environment_type == "LIVE_LIKE"
        )
        principal = _principal(organisation, admin)
        membership = set_membership(
            session,
            principal=principal,
            email=developer.email_normalized,
            role="DEVELOPER",
            status="ACTIVE",
        )
        assert membership.role == "DEVELOPER"
        key, version_one, issued_one = create_api_key(
            session,
            principal=principal,
            environment_public_id=test_environment.public_id,
            name="M1 test key",
            scopes=["payments:read"],
            pepper=PEPPER,
        )
        assert version_one.status == "ACTIVE"
        version_two, issued_two = rotate_api_key(
            session,
            principal=principal,
            environment_public_id=test_environment.public_id,
            key_public_id=key.public_id,
            pepper=PEPPER,
        )
        assert version_two.status == "PENDING"

    with factory() as session, session.begin():
        assert (
            authenticate_api_key(
                session, plaintext=issued_one.plaintext, pepper=PEPPER
            ).environment_public_id
            == test_environment.public_id
        )
        with pytest.raises(RelayPayError):
            authenticate_api_key(session, plaintext=issued_two.plaintext, pepper=PEPPER)
        activate_api_key_version(
            session,
            principal=principal,
            environment_public_id=test_environment.public_id,
            key_public_id=key.public_id,
            version_number=2,
        )
        set_api_key_scopes(
            session,
            principal=principal,
            environment_public_id=test_environment.public_id,
            key_public_id=key.public_id,
            scopes=["payments:read", "payments:write"],
        )
        with pytest.raises(RelayPayError) as cross_environment:
            set_api_key_scopes(
                session,
                principal=principal,
                environment_public_id=live_environment.public_id,
                key_public_id=key.public_id,
                scopes=["payments:read"],
            )
        assert cross_environment.value.http_status == 404

    with factory() as session, session.begin():
        with pytest.raises(RelayPayError):
            authenticate_api_key(session, plaintext=issued_one.plaintext, pepper=PEPPER)
        active = authenticate_api_key(session, plaintext=issued_two.plaintext, pepper=PEPPER)
        assert active.scopes == frozenset({"payments:read", "payments:write"})
        revoke_api_key(
            session,
            principal=principal,
            environment_public_id=test_environment.public_id,
            key_public_id=key.public_id,
        )

    with factory() as session, session.begin():
        with pytest.raises(RelayPayError):
            authenticate_api_key(session, plaintext=issued_two.plaintext, pepper=PEPPER)
        versions = list(
            session.scalars(select(APIKeyVersion).where(APIKeyVersion.api_key_id == key.id))
        )
        assert {item.status for item in versions} == {"REVOKED"}
        actions = set(session.scalars(select(AuditRecord.action)))
        assert {
            "MEMBERSHIP_CREATED",
            "API_KEY_CREATED",
            "API_KEY_ROTATED",
            "API_KEY_VERSION_ACTIVATED",
            "API_KEY_SCOPES_CHANGED",
            "API_KEY_REVOKED",
        } <= actions
        with pytest.raises(RelayPayError) as denied:
            set_membership(
                session,
                principal=_principal(organisation, developer, role="DEVELOPER"),
                email=admin.email_normalized,
                role="VIEWER",
                status="ACTIVE",
            )
        assert denied.value.http_status == 403
    engine.dispose()


def test_platform_bootstrap_is_idempotent_and_sessions_select_an_organisation() -> None:
    engine = build_engine(DATABASE_URL, application_name="m1-bootstrap-test")
    factory = build_session_factory(engine)
    email = f"platform-{uuid.uuid4().hex}@example.test"
    password = "Synthetic-M1-Platform-Password!"
    with factory() as session, session.begin():
        assert bootstrap_platform_admin(
            session, email=email, password=password, display_name="M1 platform admin"
        )
    with factory() as session, session.begin():
        assert not bootstrap_platform_admin(
            session,
            email=email,
            password="Different-Password-Not-Applied!",
            display_name="Different name not applied",
        )
        user = session.scalar(select(User).where(User.email_normalized == email))
        assert user is not None
        memberships = list(
            session.scalars(
                select(OrganisationMembership).where(OrganisationMembership.user_id == user.id)
            )
        )
        assert len(memberships) == 1
        second_organisation = Organisation(
            public_id=new_public_id("org"), name="Second context", status="ACTIVE"
        )
        session.add(second_organisation)
        session.flush()
        session.add(
            OrganisationMembership(
                organisation_id=second_organisation.id,
                user_id=user.id,
                role="VIEWER",
                status="ACTIVE",
            )
        )
    with factory() as session, session.begin():
        with pytest.raises(RelayPayError) as context_required:
            issue_session(
                session,
                email=email,
                password=password,
                session_secret="m1-session-secret-at-least-32-bytes",
                csrf_secret="m1-csrf-secret-at-least-32-bytes",
            )
        assert context_required.value.code == "ORGANISATION_CONTEXT_REQUIRED"
        issued = issue_session(
            session,
            email=email,
            password=password,
            organisation_public_id=second_organisation.public_id,
            session_secret="m1-session-secret-at-least-32-bytes",
            csrf_secret="m1-csrf-secret-at-least-32-bytes",
        )
        assert issued.principal.organisation_public_id == second_organisation.public_id
        assert issued.principal.membership_role == "VIEWER"
        assert issued.principal.platform_role == "PLATFORM_ADMIN"
    engine.dispose()


def test_environment_scopes_business_keys_and_parent_references() -> None:
    engine = build_engine(DATABASE_URL, application_name="m1-environment-constraint-test")
    factory = build_session_factory(engine)
    with factory() as session, session.begin():
        organisation = Organisation(
            public_id=new_public_id("org"), name="M1 environment constraints", status="ACTIVE"
        )
        session.add(organisation)
        session.flush()
        environments = list(
            session.scalars(
                select(Environment).where(Environment.organisation_id == organisation.id)
            )
        )
        test_environment = next(item for item in environments if item.environment_type == "TEST")
        live_environment = next(
            item for item in environments if item.environment_type == "LIVE_LIKE"
        )
        test_customer = Customer(
            public_id=new_public_id("cus"),
            organisation_id=organisation.id,
            environment_id=test_environment.id,
            merchant_customer_reference="shared-reference",
            display_name="Test customer",
        )
        live_customer = Customer(
            public_id=new_public_id("cus"),
            organisation_id=organisation.id,
            environment_id=live_environment.id,
            merchant_customer_reference="shared-reference",
            display_name="Live-like customer",
        )
        session.add_all([test_customer, live_customer])

    with factory() as session, pytest.raises(IntegrityError), session.begin():
        session.add(
            PaymentIntent(
                public_id=new_public_id("pay"),
                organisation_id=organisation.id,
                environment_id=live_environment.id,
                customer_id=test_customer.id,
                merchant_reference="cross-environment-parent",
                amount=100,
                currency="INR",
            )
        )
        session.flush()
    engine.dispose()


def test_an_organisation_admin_cannot_enrol_another_tenants_user() -> None:
    """Attaching a user who already belongs elsewhere is refused exactly like an unknown email.

    Before the fix any organisation admin could enrol any registered user: it confirmed the
    email existed, listed the user's name, and the second membership made the user's console
    sign-in (which sends no organisation) fail with ORGANISATION_CONTEXT_REQUIRED.
    """
    engine = build_engine(DATABASE_URL, application_name="m1-foreign-enrolment-test")
    factory = build_session_factory(engine)

    def user(label: str) -> User:
        return User(
            email_normalized=f"{label}-{uuid.uuid4().hex}@example.test",
            display_name=f"M1 {label}",
            password_hash=hash_password("Synthetic-M1-Foreign-Password!"),
            platform_role="STANDARD",
            status="ACTIVE",
        )

    try:
        with factory() as session, session.begin():
            attacker_org = Organisation(
                public_id=new_public_id("org"), name="M1 attacker", status="ACTIVE"
            )
            victim_org = Organisation(
                public_id=new_public_id("org"), name="M1 victim", status="ACTIVE"
            )
            attacker, victim, newcomer = user("attacker"), user("victim"), user("newcomer")
            session.add_all([attacker_org, victim_org, attacker, victim, newcomer])
            session.flush()
            session.add_all(
                [
                    OrganisationMembership(
                        organisation_id=attacker_org.id,
                        user_id=attacker.id,
                        role="ORGANISATION_ADMIN",
                        status="ACTIVE",
                    ),
                    OrganisationMembership(
                        organisation_id=victim_org.id,
                        user_id=victim.id,
                        role="DEVELOPER",
                        status="ACTIVE",
                    ),
                ]
            )
            session.flush()
            principal = _principal(attacker_org, attacker)
            answers = []
            for email in (victim.email_normalized, f"nobody-{uuid.uuid4().hex}@example.test"):
                with pytest.raises(RelayPayError) as refused:
                    set_membership(
                        session, principal=principal, email=email, role="VIEWER", status="ACTIVE"
                    )
                answers.append((refused.value.code, refused.value.http_status))
            assert answers[0] == answers[1] and answers[0][1] == 404
            victim_orgs = set(
                session.scalars(
                    select(OrganisationMembership.organisation_id).where(
                        OrganisationMembership.user_id == victim.id
                    )
                )
            )
            assert victim_orgs == {victim_org.id}
            # A user who belongs to no organisation yet can still be attached.
            joined = set_membership(
                session,
                principal=principal,
                email=newcomer.email_normalized,
                role="DEVELOPER",
                status="ACTIVE",
            )
            assert joined.organisation_id == attacker_org.id
    finally:
        engine.dispose()
