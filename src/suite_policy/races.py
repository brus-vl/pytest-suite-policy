"""A race test waits for the state of the database, not for time.

See "The database" in the README.

A test of two sessions fighting for one row has to bring them to the fight: the first holds the
lock, the second asks for it, and only then may the first go on. With a ``sleep`` in between the
test catches the defect only when the schedule is lucky and passes for nothing the rest of the time.
``suite_until_blocked()`` returns as soon as a session of this process's database is waiting on a
lock another session holds, and fails the test when none does within the limit — the race the test
builds did not happen::

    holder = engine.connect(); holder.execute(text("SELECT ... FOR UPDATE"))
    contender = threading.Thread(target=place_bet, args=(...)); contender.start()
    suite_until_blocked()          # the contender now waits on the holder's lock
    holder.commit(); contender.join()

It looks through a connection of its own, outside the test's transactions, so it reaches the
database for real and belongs to ``integration`` tests, like the committing fixtures.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator

import pytest

from suite_policy.run import state_of

POLL_SECONDS = 0.01
DEFAULT_LIMIT_SECONDS = 5.0

_WAITING = """
SELECT count(*) FROM pg_stat_activity
WHERE datname = current_database() AND cardinality(pg_blocking_pids(pid)) > 0
"""


class NobodyBlocked(AssertionError):
    """No session waited on a lock within the limit."""


@pytest.fixture
def suite_until_blocked(pytestconfig: pytest.Config) -> Iterator[Callable[..., None]]:
    """``suite_until_blocked(sessions=1, limit=5.0)``: return once that many sessions wait."""
    import psycopg

    state = state_of(pytestconfig)
    if state.database_url is None:
        pytest.skip(f"no test database: set {state.database_source or 'suite_database_env'}")
    watcher = psycopg.connect(state.database_url.libpq, autocommit=True)

    def until_blocked(sessions: int = 1, limit: float = DEFAULT_LIMIT_SECONDS) -> None:
        deadline = time.monotonic() + limit
        while True:
            row = watcher.execute(_WAITING).fetchone()
            waiting = int(row[0]) if row else 0
            if waiting >= sessions:
                return
            if time.monotonic() >= deadline:
                raise NobodyBlocked(
                    f"suite-policy: {waiting} sessions waited on a lock after {limit:g}s, the "
                    f"test waited for {sessions}: the race it builds did not happen, so it checks "
                    "nothing"
                )
            time.sleep(POLL_SECONDS)

    try:
        yield until_blocked
    finally:
        watcher.close()
