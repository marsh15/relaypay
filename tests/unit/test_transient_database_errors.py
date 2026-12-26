import psycopg
import pytest
from relaypay.database import is_transient_database_error

from tests.support.db import database_error


@pytest.mark.parametrize(
    "original",
    [
        psycopg.errors.DeadlockDetected("deadlock"),
        psycopg.errors.SerializationFailure("serialization"),
        psycopg.errors.LockNotAvailable("lock"),
        psycopg.errors.TooManyConnections("connections"),
        psycopg.errors.AdminShutdown("restart"),
        psycopg.OperationalError("server closed the connection unexpectedly"),
    ],
)
def test_errors_that_a_later_retry_can_clear_are_transient(original: psycopg.Error) -> None:
    assert is_transient_database_error(database_error(original))


def test_an_invalidated_connection_is_transient() -> None:
    assert is_transient_database_error(
        database_error(psycopg.InterfaceError("gone"), invalidated=True)
    )


@pytest.mark.parametrize(
    "error",
    [
        database_error(psycopg.errors.UniqueViolation("duplicate")),
        database_error(psycopg.errors.CheckViolation("check")),
        database_error(psycopg.errors.QueryCanceled("statement timeout")),
        RuntimeError("reconciliation run has no statement import"),
    ],
)
def test_errors_that_would_repeat_are_not_transient(error: Exception) -> None:
    assert not is_transient_database_error(error)
