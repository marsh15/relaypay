"""Run an administrator's command once per Idempotency-Key."""

import uuid
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from relaypay.errors import RelayPayError
from relaypay.idempotency import Fingerprint, canonical_json_bytes, digest_secret
from relaypay.identity.models import AdminCommandAnswer


def run_admin_command(
    factory: sessionmaker[Session],
    *,
    scope: Callable[[Session], tuple[uuid.UUID, uuid.UUID]],
    idempotency_key: str,
    key_pepper: str,
    fingerprint: Fingerprint,
    command: Callable[[Session, uuid.UUID, uuid.UUID], dict[str, object]],
) -> tuple[bytes, bool]:
    """Do ``command`` and store its answer with the key, in one transaction.

    Returns the answer and whether it is a repeat. A repeat gets the stored answer even when
    things have changed since, so a late retry can never undo a newer command. The same key with
    another request is refused. ``scope`` checks the administrator's permission and returns the
    organisation and environment ids.
    """
    key_digest = digest_secret(idempotency_key, key_pepper)

    def attempt() -> tuple[bytes, bool]:
        with factory() as session, session.begin():
            organisation_id, environment_id = scope(session)
            stored = session.scalar(
                select(AdminCommandAnswer).where(
                    AdminCommandAnswer.organisation_id == organisation_id,
                    AdminCommandAnswer.environment_id == environment_id,
                    AdminCommandAnswer.key_digest == key_digest,
                )
            )
            if stored is not None:
                if stored.fingerprint_sha256 != fingerprint.sha256:
                    raise RelayPayError(
                        code="IDEMPOTENCY_KEY_REUSED",
                        message="The idempotency key was already used for a different request",
                        http_status=409,
                    )
                return stored.response_bytes, True
            answer = canonical_json_bytes(command(session, organisation_id, environment_id))
            session.add(
                AdminCommandAnswer(
                    organisation_id=organisation_id,
                    environment_id=environment_id,
                    key_digest=key_digest,
                    fingerprint_sha256=fingerprint.sha256,
                    response_bytes=answer,
                )
            )
            return answer, False

    try:
        return attempt()
    except IntegrityError:
        # The same key committed first in another request; this attempt changed nothing.
        return attempt()
