"""The whole footprint of a command: what it changed in every table.

See "Reference data and footprints" in the README; the check is a trial.

A test of a command finds its own rows by key; that alone does not see the stray row the code wrote
into another table or for another player. So the test wraps the action — only the action, not the
whole test — and states everything it changed::

    with suite_footprint(suite_connection) as change:
        place_bet(suite_session, player, amount)
    change.assert_only(gained={"bets": 1}, changed={"wallets"})

A refusal — a forbidden attempt, another tenant's resource, a request over a limit — states that
nothing changed at all: a refusal that answered 403 and wrote anyway is a leak no positive test
sees::

    with suite_footprint(suite_connection) as change:
        assert transfer(suite_session, other_tenants_wallet, 10) == Refused.NOT_FOUND
    change.assert_nothing_changed()

Before and after the action one query takes, for every table in the database, its row count and a
checksum of its rows. Reference data is there before and after, so it is not part of the difference.
Inside the rolled-back transaction the snapshot must be taken on the connection the action writes
through, which is why the fixture takes it as an argument; in ``integration`` any connection sees
the commits.

The checks' own time is a property of every test that uses them and is printed per kind as its own
line of the report, with its share of the run's test time. Over 5% the report warns: the check
is then worth less than it costs, and a suite should use it more sparingly.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest

FOOTPRINT_PROPERTY = "suite_footprint_seconds"

_TABLES = """
SELECT quote_ident(schemaname) || '.' || quote_ident(tablename)
FROM pg_tables
WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
  AND schemaname !~ '^pg_(temp|toast)'
ORDER BY 1
"""

Snapshot = dict[str, tuple[int, int]]


def rows(target: object, sql: str) -> list[tuple[Any, ...]]:
    """Run ``sql`` through whatever the test writes with: a SQLAlchemy connection or session, or
    a psycopg connection."""
    if hasattr(target, "exec_driver_sql"):  # SQLAlchemy Connection
        return [tuple(row) for row in target.exec_driver_sql(sql)]
    if hasattr(target, "get_bind") and hasattr(target, "connection"):  # SQLAlchemy Session
        return rows(target.connection(), sql)
    if hasattr(target, "cursor") and hasattr(target, "execute"):  # psycopg Connection
        return [tuple(row) for row in target.execute(sql).fetchall()]
    raise TypeError(
        f"suite_footprint takes a SQLAlchemy connection or session or a psycopg connection, "
        f"not {type(target).__name__}"
    )


def tables(target: object) -> list[str]:
    """Every table of the database, schema-qualified and quoted."""
    return [str(row[0]) for row in rows(target, _TABLES)]


def literal(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def snapshot(target: object) -> Snapshot:
    """Row count and checksum of every table."""
    names = tables(target)
    if not names:
        return {}
    parts = [
        f"SELECT {literal(name)}, count(*), coalesce(sum(hashtext(t::text)::bigint), 0) "
        f"FROM {name} AS t"
        for name in names
    ]
    found = rows(target, " UNION ALL ".join(parts))
    return {str(name): (int(count), int(checksum)) for name, count, checksum in found}


def short(name: str) -> str:
    schema, _, table = name.partition(".")
    return table.strip('"') if schema == "public" else name


@dataclass
class Footprint:
    """What one action changed: per table, the change of its row count and whether its rows
    changed at all."""

    before: Snapshot = field(default_factory=dict)
    after: Snapshot = field(default_factory=dict)

    def delta(self) -> dict[str, int]:
        """The tables that changed, each with the change of its row count (0: changed in place)."""
        changes = {}
        for name in sorted(set(self.before) | set(self.after)):
            before = self.before.get(name, (0, 0))
            after = self.after.get(name, (0, 0))
            if before != after:
                changes[short(name)] = after[0] - before[0]
        return changes

    def assert_only(
        self,
        gained: Mapping[str, int] | None = None,
        lost: Mapping[str, int] | None = None,
        changed: set[str] | frozenset[str] = frozenset(),
    ) -> None:
        """Every table other than those named is exactly as it was.

        ``gained``/``lost``: tables whose row count went up/down by exactly that many.
        ``changed``: tables whose rows changed in place, whatever the count did.
        """
        expected = dict(gained or {})
        for name, count in (lost or {}).items():
            expected[name] = expected.get(name, 0) - count
        actual = self.delta()
        problems = []
        for name, difference in actual.items():
            if name in expected:
                if difference != expected[name]:
                    problems.append(f"{name}: {difference:+d} rows, expected {expected[name]:+d}")
            elif name not in changed:
                problems.append(
                    f"{name}: {difference:+d} rows" if difference else f"{name}: rows changed"
                )
        for name, count in expected.items():
            if count and name not in actual:
                problems.append(f"{name}: unchanged, expected {count:+d} rows")
        for name in changed:
            if name not in actual:
                problems.append(f"{name}: unchanged, expected a change")
        if problems:
            raise AssertionError(
                "the action's footprint differs from what the test states:\n  "
                + "\n  ".join(problems)
            )

    def assert_nothing_changed(self) -> None:
        """A refused action left every table exactly as it was."""
        actual = self.delta()
        if actual:
            changes = ", ".join(
                f"{name}: {difference:+d} rows" if difference else f"{name}: rows changed"
                for name, difference in actual.items()
            )
            raise AssertionError(
                f"the action was to change nothing, and it changed {changes}: a refusal that "
                "writes anyway is a leak (README: Reference data and footprints)"
            )


@pytest.fixture
def suite_footprint(
    request: pytest.FixtureRequest,
) -> Callable[[object], AbstractContextManager[Footprint]]:
    """``with suite_footprint(connection) as change: <action>``; then ``change.assert_only()``."""
    spent = [0.0]

    @contextmanager
    def around(target: object) -> Iterator[Footprint]:
        footprint = Footprint()
        started = time.perf_counter()
        footprint.before = snapshot(target)
        spent[0] += time.perf_counter() - started
        yield footprint
        started = time.perf_counter()
        footprint.after = snapshot(target)
        spent[0] += time.perf_counter() - started
        if isinstance(request.node, pytest.Item):
            _record(request.node, spent[0])

    return around


def _record(node: pytest.Item, seconds: float) -> None:
    properties = [pair for pair in node.user_properties if pair[0] != FOOTPRINT_PROPERTY]
    properties.append((FOOTPRINT_PROPERTY, seconds))
    node.user_properties[:] = properties
