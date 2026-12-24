"""Run two pieces of work so that the second starts while the first is still uncommitted."""

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker


def overlapping[T](
    factory: sessionmaker[Session],
    application_name: str,
    first: Callable[[Session], object],
    second: Callable[[], T],
) -> T:
    """Do ``first``, start ``second`` elsewhere, and commit ``first`` once ``second`` waits for it.

    ``application_name`` is the engine's, used to see the wait in ``pg_stat_activity``. The test
    fails if ``second`` never waits, because the two would then not have overlapped.
    """
    with ThreadPoolExecutor(max_workers=1) as pool:
        with factory() as session, session.begin():
            first(session)
            session.flush()
            future = pool.submit(second)
            deadline = time.monotonic() + 10
            while not _is_waiting(factory, application_name):
                assert not future.done(), "the second transaction did not wait for the first"
                assert time.monotonic() < deadline, "the second transaction never started waiting"
                time.sleep(0.02)
        return future.result(timeout=10)


def _is_waiting(factory: sessionmaker[Session], application_name: str) -> bool:
    with factory() as session, session.begin():
        return bool(
            session.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                    "AND application_name = :name AND datname = current_database())"
                ),
                {"name": application_name},
            )
        )
