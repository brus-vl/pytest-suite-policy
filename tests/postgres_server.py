"""The PostgreSQL server the database tests run against.

``SUITE_POLICY_SERVER_URL`` names it; the package's compose stack sets it for the ``tests`` service.
The server has to name a compose stack (its ``cluster_name``), as every product's test server does.
A base database with a UTF-8 human locale is created on it once and kept; the per-process
databases are created next to it.
"""

from __future__ import annotations

import os

from suite_policy.database import DatabaseUrl

SERVER = DatabaseUrl(os.environ.get("SUITE_POLICY_SERVER_URL", "postgresql:///postgres"))
BASE_NAME = "suite_policy_base"
BASE = SERVER.with_name(BASE_NAME).raw


def databases() -> set[str]:
    import psycopg

    with psycopg.connect(SERVER.with_name("postgres").libpq, autocommit=True) as conn:
        return {str(row[0]) for row in conn.execute("SELECT datname FROM pg_database")}


def stack() -> str:
    """The compose stack the server says it is, empty when it names none."""
    import psycopg

    with psycopg.connect(SERVER.with_name("postgres").libpq, autocommit=True) as conn:
        row = conn.execute("SHOW cluster_name").fetchone()
    return "" if row is None else str(row[0])


def execute(statement: str) -> None:
    import psycopg

    with psycopg.connect(SERVER.with_name("postgres").libpq, autocommit=True) as conn:
        conn.execute(statement)
