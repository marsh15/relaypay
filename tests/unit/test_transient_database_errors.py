import psycopg
import pytest
from relaypay.database import is_transient_database_error
from sqlalchemy.exc import DBAPIError


def _wrapped(original: psycopg.Error, *, invalidated: bool = False) -> DBAPIError:
    error = DBAPIError.instance("SELECT 1", {}, original, psycopg.Error)
    assert isinstance(error, DBAPIError)
    error.connection_invalidated = invalidated
    return error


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
    assert is_transient_database_error(_wrapped(original))


def test_an_invalidated_connection_is_transient() -> None:
    assert is_transient_database_error(_wrapped(psycopg.InterfaceError("gone"), invalidated=True))


@pytest.mark.parametrize(
    "error",
    [
        _wrapped(psycopg.errors.UniqueViolation("duplicate")),
        _wrapped(psycopg.errors.CheckViolation("check")),
        _wrapped(psycopg.errors.QueryCanceled("statement timeout")),
        RuntimeError("reconciliation run has no statement import"),
    ],
)
def test_errors_that_would_repeat_are_not_transient(error: Exception) -> None:
    assert not is_transient_database_error(error)
