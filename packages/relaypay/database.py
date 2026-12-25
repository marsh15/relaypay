from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

# SQLSTATE classes and codes that say the server could not do the work now, not that the work is
# wrong: connection loss, transaction rollback (deadlock, serialization), out of resources, lock
# not available, shutdown and restart. A statement timeout (57014) is absent on purpose, because
# the same statement would usually time out again.
_TRANSIENT_SQLSTATE_CLASSES = ("08", "40", "53")
_TRANSIENT_SQLSTATES = frozenset({"55P03", "57P01", "57P02", "57P03"})


def is_transient_database_error(error: BaseException) -> bool:
    """True when retrying the same transaction later can succeed."""
    if not isinstance(error, DBAPIError):
        return False
    if error.connection_invalidated:
        return True
    sqlstate = getattr(error.orig, "sqlstate", None)
    if sqlstate is None:
        # The driver raised it before the server answered: the connection failed or was lost.
        return isinstance(error, OperationalError)
    return sqlstate.startswith(_TRANSIENT_SQLSTATE_CLASSES) or sqlstate in _TRANSIENT_SQLSTATES


class Base(DeclarativeBase):
    pass


class RelayPaySession(Session):
    def flush(self, objects: Sequence[Any] | None = None) -> None:
        # Partial flushes can strand legacy tenant rows deferred until TEST exists.
        super().flush()


# A process suspended inside a transaction would hold its row locks until someone noticed. No
# transaction here waits for the network, so a healthy one is never idle for this long.
IDLE_TRANSACTION_SECONDS = 60


def build_engine(
    database_url: str, *, application_name: str, lock_timeout_seconds: int | None = None
) -> Engine:
    """``lock_timeout_seconds`` is for a worker that has other work than the row it waits for."""
    options = f"-c idle_in_transaction_session_timeout={IDLE_TRANSACTION_SECONDS}s"
    if lock_timeout_seconds is not None:
        options += f" -c lock_timeout={lock_timeout_seconds}s"
    engine = create_engine(
        database_url,
        connect_args={"application_name": application_name, "options": options},
        pool_pre_ping=True,
    )
    from relaypay.observability.telemetry import instrument_sqlalchemy_engine

    instrument_sqlalchemy_engine(engine)
    return engine


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    from relaypay.identity.environments import install_environment_defaults
    from relaypay.merchant_balances.defaults import install_merchant_defaults

    install_environment_defaults()
    install_merchant_defaults()
    return sessionmaker(
        bind=engine, class_=RelayPaySession, expire_on_commit=False, autobegin=False
    )


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Open a synchronous session; callers explicitly demarcate transactions."""

    with factory() as session:
        yield session
