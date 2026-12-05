"""A PostgreSQL database of its own for every process of every run.

Two processes on one database is not a smaller version of two databases: it is a run whose failures
cannot be told apart from a regression. Suites that shared one learned it the hard
way — a second run dropped the first run's databases mid-test, and worktrees recreated each other's
schema mid-run. So:

- every process (each xdist worker, or the single process of a run without workers) creates its
  own database before collection and drops it at the end;
- the name carries the run and the process, and the run part starts with the creation time, so
  databases left behind by a killed run can be recognised and cleaned up by age;
- the name fits PostgreSQL's 63-byte identifier limit by shortening the base, never the suffix,
  because the server would silently cut the suffix and two runs would land on one database;
- nothing is ever dropped that this module did not name, and a name that is already taken is
  refused rather than reused;
- the database is created from ``template0`` with the encoding and locale of the base database,
  and probed once: in a ``C`` locale ``lower()`` leaves non-Latin letters alone, and
  case-insensitive unique indexes then pass tests without catching duplicates;
- when the product names its migration command, the migrations run once per run into a template
  database, and every process's database is a copy of it (``CREATE DATABASE … TEMPLATE``). The
  same copy returns a process's database to the migrated state after a test that committed;
- when the product also names what its migrations are made of, the migrated template is kept
  between runs under a name that carries a fingerprint of those files, and is built again only
  when the fingerprint changes. A kept template accepts no connections, so nothing can change it,
  and it gets its name only after the migration command succeeded.

Before any of that, the server itself is asked whose it is. Tests run only on the compose stack of
their own checkout (README: "The checkout's own stack"): a server installed on the machine keeps
what runs leave on it, and a server shared by two checkouts lets them get in each other's way. The
stack's server is started with ``cluster_name`` set to its compose project, a setting only the
server's own start can give, so a client cannot claim it; a server that names no stack, or another
one, is refused before anything is created or dropped on it.

The URL variables are redirected in the environment before collection, so modules that read the
URL at import time, subprocesses and migration environments all find the process's own database.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import subprocess
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import SplitResult, urlsplit

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    import psycopg

IDENTIFIER_LIMIT = 63
_NAME_TAKEN = frozenset({"42P04", "23505"})
_TEMPLATE_BUSY = "55006"
TEMPLATE_PROCESS = "tmpl"
_UNICODE_PROBE = "  ПрОвЕрКа Ёлка Ärger  "
_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"
STACK_ENV = "COMPOSE_PROJECT_NAME"
_PROJECT_CHARACTERS = re.compile(r"[a-z0-9_-]")
KEPT_MARK = "suite-policy kept template, used "
_KEPT_NAME = re.compile(r"^(?P<head>.*)_k[0-9a-f]{12}_tmpl$")


def _unsplit(parts: SplitResult) -> str:
    """``urlunsplit`` that keeps ``//`` when there is no host.

    ``postgresql:///name`` is a socket URL; ``postgresql:/name`` is not a URL libpq reads at all.
    """
    url = f"{parts.scheme}://{parts.netloc}{parts.path}"
    if parts.query:
        url += f"?{parts.query}"
    if parts.fragment:
        url += f"#{parts.fragment}"
    return url


class DatabaseNameTaken(RuntimeError):
    """The name this process computed is already taken; nothing was dropped."""


class ForeignServer(RuntimeError):
    """The server is not the stack of this checkout; nothing was created or dropped on it."""


class DatabaseLocaleMismatch(RuntimeError):
    """The database lower-cases text differently from Python, so case rules cannot be tested."""


class MigrationFailed(RuntimeError):
    """The product's migration command did not bring the template database to head."""


def _base36(value: int) -> str:
    digits = []
    while True:
        value, remainder = divmod(value, 36)
        digits.append(_DIGITS[remainder])
        if value == 0:
            return "".join(reversed(digits))


def new_run_id(now: float | None = None) -> str:
    """``t<creation time in base 36>_<4 hex>``: unique per run, and readable for its age."""
    stamp = int(time.time() if now is None else now)
    return f"t{_base36(stamp)}_{secrets.token_hex(2)}"


def own_database_name(base: str, run: str, worker: str) -> str:
    """The database one process of one run works in, at most 63 bytes, never equal to ``base``."""
    suffix = f"_{run}_{worker}"
    room = IDENTIFIER_LIMIT - len(suffix.encode())
    if room < 1:
        raise ValueError(f"run {run!r} and process {worker!r} leave no room for a database name")
    head = base
    while len(head.encode()) > room:
        head = head[:-1]
    return head + suffix


# A process's own database, the run's template, or the database of the migration check of a process.
_OWN_NAME = re.compile(
    r"^(?P<head>.*)_t(?P<stamp>[0-9a-z]+)_[0-9a-f]{4}_(?:gw\d+|main|tmpl)(?:_mig[12])?$"
)
_RUN_ID = re.compile(r"^t(?P<stamp>[0-9a-z]+)_[0-9a-f]{4}$")


def run_started(run: str) -> float:
    """When the run with id ``run`` (:func:`new_run_id`) started, in seconds since the epoch."""
    match = _RUN_ID.match(run)
    if match is None:
        raise ValueError(f"{run!r} is not a run id")
    return float(int(match["stamp"], 36))


def stale_names(names: list[str], base: str, now: float, hours: float) -> list[str]:
    """Which of ``names`` this module created for ``base`` more than ``hours`` ago."""
    stale = []
    for name in names:
        match = _OWN_NAME.match(name)
        if match is None:
            continue
        head = match["head"]
        # The head is the base itself, or the base shortened to make the name exactly fit.
        shortened = len(name.encode()) == IDENTIFIER_LIMIT and head and base.startswith(head)
        if head != base and not shortened:
            continue
        created = int(match["stamp"], 36)
        if now - created > hours * 3600:
            stale.append(name)
    return stale


@dataclass(frozen=True)
class DatabaseUrl:
    """A database URL as the product spells it (``postgresql+psycopg://…`` included)."""

    raw: str

    @property
    def _parts(self) -> SplitResult:
        return urlsplit(self.raw)

    @property
    def name(self) -> str:
        name = self._parts.path.lstrip("/")
        if not name:
            raise ValueError(f"{self.redacted} names no database")
        return name

    def with_name(self, name: str) -> DatabaseUrl:
        return DatabaseUrl(_unsplit(self._parts._replace(path=f"/{name}")))

    @property
    def libpq(self) -> str:
        """The same URL as libpq reads it: the SQLAlchemy driver part removed."""
        parts = self._parts
        scheme = parts.scheme.split("+", 1)[0]
        if scheme == "postgres":
            scheme = "postgresql"
        return _unsplit(parts._replace(scheme=scheme))

    @property
    def redacted(self) -> str:
        parts = self._parts
        if parts.password is None:
            return self.raw
        netloc = parts.netloc.replace(f":{parts.password}@", ":***@")
        return _unsplit(parts._replace(netloc=netloc))


def _connect_admin(base: DatabaseUrl) -> psycopg.Connection[tuple[object, ...]]:
    import psycopg

    return psycopg.connect(base.with_name("postgres").libpq, autocommit=True)


def compose_project_name(folder: str) -> str:
    """The name Docker Compose gives a project started in ``folder``.

    Lower case, only ``a-z``, ``0-9``, ``_`` and ``-``, and no leading ``_`` or ``-`` — the same
    normalisation Compose applies to the folder's name.
    """
    return "".join(_PROJECT_CHARACTERS.findall(folder.lower())).lstrip("_-")


def expected_stack(environment: Mapping[str, str], root: Path) -> str:
    """The stack this checkout's tests belong to: ``COMPOSE_PROJECT_NAME``, else the folder."""
    return environment.get(STACK_ENV, "").strip() or compose_project_name(root.name)


def named_stack(base: DatabaseUrl) -> str:
    """The stack the server says it is: its ``cluster_name``, empty when it names none."""
    with _connect_admin(base) as connection:
        row = connection.execute("SHOW cluster_name").fetchone()
    return "" if row is None else str(row[0])


def require_stack(named: str, expected: str, where: str) -> None:
    """Refuse a server that is not the stack ``expected``."""
    if not named:
        raise ForeignServer(
            f"the server at {where} names no compose stack (its cluster_name is empty), so it "
            "is not this checkout's stack; most likely it is a server installed on the machine. "
            "Tests run only on the checkout's own stack (README: The checkout's own stack): "
            "start the stack from the product's compose file, whose database runs "
            "`postgres -c cluster_name=${COMPOSE_PROJECT_NAME}`, and point the tests at it"
        )
    if named != expected:
        raise ForeignServer(
            f"the server at {where} names itself {named!r}, and this checkout's stack is "
            f"{expected!r} ({STACK_ENV}, or the name Compose gives the checkout's folder). Two "
            "checkouts on one server get in each other's way; start this checkout's own stack"
        )


def _identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def create_own_database(
    base: DatabaseUrl, run: str, worker: str, template: DatabaseUrl | None = None
) -> DatabaseUrl:
    """Create this process's database next to ``base``.

    Without ``template`` it is empty, with ``base``'s encoding and locale; with ``template`` it is a
    copy of the migrated template, which already has them.
    """
    import psycopg

    name = own_database_name(base.name, run, worker)
    with _connect_admin(base) as connection:
        stored = connection.execute("SELECT CAST(%s AS name)::text", (name,)).fetchone()
        if stored is None or stored[0] != name:
            raise ValueError(f"the server would cut database name {name!r}; shorten the base name")
        if template is None:
            statement = _create_like_base(connection, base, name)
        else:
            statement = f"CREATE DATABASE {_identifier(name)} TEMPLATE {_identifier(template.name)}"
        try:
            _create(connection, statement)
        except psycopg.Error as error:
            if error.sqlstate not in _NAME_TAKEN:
                raise
            raise DatabaseNameTaken(
                f"database {name!r} already exists; another run computed the same name, and it "
                "was left as it was"
            ) from error
    return base.with_name(name)


def _create_like_base(
    connection: psycopg.Connection[tuple[object, ...]], base: DatabaseUrl, name: str
) -> str:
    row = connection.execute(
        "SELECT pg_encoding_to_char(encoding), datcollate, datctype "
        "FROM pg_database WHERE datname = %s",
        (base.name,),
    ).fetchone()
    if row is None:
        raise ValueError(
            f"base database {base.name!r} does not exist on {base.redacted}; the per-process "
            "databases copy its encoding and locale, so it has to be there"
        )
    encoding, collate, ctype = (str(value) for value in row)
    return (
        f"CREATE DATABASE {_identifier(name)} TEMPLATE template0 ENCODING {_literal(encoding)} "
        f"LC_COLLATE {_literal(collate)} LC_CTYPE {_literal(ctype)}"
    )


def _create(connection: psycopg.Connection[tuple[object, ...]], statement: str) -> None:
    """Run ``CREATE DATABASE``, waiting out a template that is still being let go of.

    A copy refuses while anyone is connected to the template. Right after the migration command
    exits, or while another worker's copy is being made, the server may still count a connection
    for a moment; that is waited out, not reported.
    """
    import psycopg
    from psycopg import sql

    for attempt in range(50):
        try:
            connection.execute(sql.SQL(statement))
        except psycopg.Error as error:
            if error.sqlstate != _TEMPLATE_BUSY or attempt == 49:
                raise
            time.sleep(0.1)
        else:
            return


def migrate(url: str, command: str, variables: tuple[str, ...], cwd: str) -> None:
    """Run the product's migration command with every variable in ``variables`` naming ``url``."""
    environment = dict(os.environ)
    for variable in variables:
        environment[variable] = url
    # The product's own command from its configuration, run as the product would run it.
    completed = subprocess.run(
        command, shell=True, cwd=cwd, env=environment, capture_output=True, text=True, check=False
    )
    if completed.returncode != 0:
        output = (completed.stdout + completed.stderr).strip().splitlines()
        tail = "\n".join(output[-30:])
        raise MigrationFailed(
            f"the migration command `{command}` exited with {completed.returncode} against "
            f"{DatabaseUrl(url).redacted}:\n{tail}"
        )


def build_template(
    base: DatabaseUrl, run: str, command: str, variables: tuple[str, ...], cwd: str
) -> DatabaseUrl:
    """Create the run's template database and run the product's migration command against it.

    Every variable in ``variables`` names the template while the command runs, spelled as the
    source variable is, so the migration environment needs nothing of its own for tests.
    """
    template = create_own_database(base, run, TEMPLATE_PROCESS)
    try:
        migrate(template.raw, command, variables, cwd)
    except MigrationFailed:
        drop_own_database(template)
        raise
    return template


def sources_fingerprint(root: Path, sources: tuple[str, ...], command: str) -> str:
    """A fingerprint of what the migrated schema is made of: the command and the files' content.

    A source that is not there is refused: it would add nothing to the fingerprint, and every
    state of the migrations would then look the same.
    """
    digest = hashlib.sha256()
    digest.update(command.encode())
    for source in sorted(sources):
        path = root / source
        if path.is_file():
            files = [path]
        elif path.is_dir():
            files = sorted(
                file
                for file in path.rglob("*")
                if file.is_file() and "__pycache__" not in file.parts
            )
        else:
            raise ValueError(
                f"suite_migration_sources names {source!r}, and {path} is neither a file nor a "
                "folder; a source that is not there would make every state of the migrations "
                "look the same"
            )
        for file in files:
            digest.update(b"\0" + os.path.relpath(file, root).encode() + b"\0")
            digest.update(file.read_bytes())
    return digest.hexdigest()


def kept_template_name(base: str, fingerprint: str) -> str:
    """The name of the kept template for one state of the migrations, at most 63 bytes."""
    suffix = f"_k{fingerprint[:12]}_tmpl"
    room = IDENTIFIER_LIMIT - len(suffix.encode())
    head = base
    while len(head.encode()) > room:
        head = head[:-1]
    return head + suffix


def _server_facts(connection: psycopg.Connection[tuple[object, ...]], base: DatabaseUrl) -> str:
    """What besides the migrations shapes a template: the server's version and the base's locale."""
    version = connection.execute("SHOW server_version_num").fetchone()
    locale = connection.execute(
        "SELECT pg_encoding_to_char(encoding), datcollate, datctype "
        "FROM pg_database WHERE datname = %s",
        (base.name,),
    ).fetchone()
    return f"{version}|{locale}"


def _kept_comment(connection: psycopg.Connection[tuple[object, ...]], name: str) -> str | None:
    row = connection.execute(
        "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s",
        (name,),
    ).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def _mark_kept(
    connection: psycopg.Connection[tuple[object, ...]], name: str, moment: float
) -> None:
    from psycopg import sql

    comment = _literal(f"{KEPT_MARK}{int(moment)}")
    connection.execute(sql.SQL(f"COMMENT ON DATABASE {_identifier(name)} IS {comment}"))


def kept_template(
    base: DatabaseUrl,
    run: str,
    command: str,
    variables: tuple[str, ...],
    cwd: str,
    fingerprint: str,
    *,
    fresh: bool = False,
    now: float | None = None,
) -> tuple[DatabaseUrl, bool]:
    """The migrated template for this state of the migrations, and whether this call built it.

    One that is there and carries this package's mark is used as it is. Otherwise the template is
    built under the run's own name, as an unkept one is, and takes the kept name only after the
    migration command succeeded, so the kept name never stands for a half-migrated database. When
    two runs build the same state at once, the second finds the name taken and uses the first's.
    """
    import psycopg
    from psycopg import sql

    moment = time.time() if now is None else now
    with _connect_admin(base) as connection:
        key = hashlib.sha256(f"{fingerprint}|{_server_facts(connection, base)}".encode())
        name = kept_template_name(base.name, key.hexdigest())
        marked = (_kept_comment(connection, name) or "").startswith(KEPT_MARK)
        if marked and fresh:
            connection.execute(sql.SQL(f"DROP DATABASE {_identifier(name)} WITH (FORCE)"))
        elif marked:
            _mark_kept(connection, name, moment)
            return base.with_name(name), False
    template = build_template(base, run, command, variables, cwd)
    with _connect_admin(base) as connection:
        built = _identifier(template.name)
        try:
            _create(connection, f"ALTER DATABASE {built} ALLOW_CONNECTIONS false")
            _create(connection, f"ALTER DATABASE {built} RENAME TO {_identifier(name)}")
        except psycopg.Error as error:
            connection.execute(sql.SQL(f"DROP DATABASE IF EXISTS {built} WITH (FORCE)"))
            if error.sqlstate not in _NAME_TAKEN:
                raise
        _mark_kept(connection, name, moment)
    return base.with_name(name), True


def drop_unused_kept_templates(
    base: DatabaseUrl, keep: str, hours: float, now: float | None = None
) -> list[str]:
    """Drop this base's kept templates of other states that no run used for ``hours``.

    Only a database that carries this package's mark is ever dropped, and never ``keep``.
    """
    from psycopg import sql

    moment = time.time() if now is None else now
    dropped = []
    with _connect_admin(base) as connection:
        rows = connection.execute(
            "SELECT datname, shobj_description(oid, 'pg_database') FROM pg_database"
        ).fetchall()
        for row in rows:
            name, comment = str(row[0]), row[1]
            match = _KEPT_NAME.match(name)
            if name == keep or match is None or not str(comment or "").startswith(KEPT_MARK):
                continue
            head = match["head"]
            shortened = (
                len(name.encode()) == IDENTIFIER_LIMIT and head and base.name.startswith(head)
            )
            if head != base.name and not shortened:
                continue
            used = str(comment)[len(KEPT_MARK) :]
            if not used.isdigit() or moment - int(used) <= hours * 3600:
                continue
            connection.execute(sql.SQL(f"DROP DATABASE IF EXISTS {_identifier(name)} WITH (FORCE)"))
            dropped.append(name)
    return dropped


def reset_from_template(own: DatabaseUrl, template: DatabaseUrl) -> None:
    """Return a process's database to the migrated state: drop it and copy the template again.

    Connections others hold to it are cut; an engine that pings before use reconnects.
    """
    from psycopg import sql

    with _connect_admin(own) as connection:
        connection.execute(sql.SQL(f"DROP DATABASE IF EXISTS {_identifier(own.name)} WITH (FORCE)"))
        _create(
            connection,
            f"CREATE DATABASE {_identifier(own.name)} TEMPLATE {_identifier(template.name)}",
        )


def drop_own_database(url: DatabaseUrl) -> None:
    from psycopg import sql

    with _connect_admin(url) as connection:
        statement = f"DROP DATABASE IF EXISTS {_identifier(url.name)} WITH (FORCE)"
        connection.execute(sql.SQL(statement))


def drop_stale_databases(base: DatabaseUrl, hours: float, now: float | None = None) -> list[str]:
    """Drop the databases this module created for ``base`` that outlived ``hours``; return them."""
    from psycopg import sql

    moment = time.time() if now is None else now
    with _connect_admin(base) as connection:
        names = [str(row[0]) for row in connection.execute("SELECT datname FROM pg_database")]
        stale = stale_names(names, base.name, moment, hours)
        for name in stale:
            statement = f"DROP DATABASE IF EXISTS {_identifier(name)} WITH (FORCE)"
            connection.execute(sql.SQL(statement))
    return stale


def probe_unicode_lower(url: DatabaseUrl) -> None:
    """Fail when the database lower-cases text unlike ``str.strip().lower()``."""
    import psycopg

    expected = _UNICODE_PROBE.strip().lower()
    with psycopg.connect(url.libpq) as connection:
        row = connection.execute("SELECT lower(btrim(%s))", (_UNICODE_PROBE,)).fetchone()
        locale = connection.execute(
            "SELECT pg_encoding_to_char(encoding), datctype FROM pg_database "
            "WHERE datname = current_database()"
        ).fetchone()
    value = None if row is None else row[0]
    if value != expected:
        raise DatabaseLocaleMismatch(
            f"The test database lower-cases {_UNICODE_PROBE!r} to {value!r}, Python to "
            f"{expected!r} (database encoding and LC_CTYPE: {locale}). Case-insensitive unique "
            "indexes would then pass tests without catching duplicates. Recreate the base "
            "database with a UTF-8 human locale, for example:\n"
            "  CREATE DATABASE <name> TEMPLATE template0 ENCODING 'UTF8' "
            "LC_CTYPE 'en_US.UTF-8' LC_COLLATE 'en_US.UTF-8';\n"
            "or set suite_database_unicode_probe = false if the product stores no text that "
            "is compared case-insensitively."
        )
