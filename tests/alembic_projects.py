"""Small Alembic projects for the tests of the migration check.

A project is an ``alembic.ini``, an ``env.py`` and a few revision files written into a folder (the
folder of an inner suite run through pytester, or a temporary one). Every revision file records what
it saw in ``witness.jsonl``: when its module was imported (the chain was read) and when its upgrade
ran, with the database it ran in, the environment variables that matter and the ``lock_timeout`` of
its connection. A test reads that record to learn where and how the check ran Alembic, without
asking the check.

``env.py`` is synchronous; its variants differ in where the database URL comes from.
"""

from __future__ import annotations

import json
import re
import textwrap
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from postgres_server import BASE_NAME

WITNESS_FILE = "witness.jsonl"
WATCHED = (
    "TEST_DATABASE_URL",
    "DATABASE_URL",
    "OTHER_URL",
    "UNLISTED_URL",
    "SUITE_POLICY_MIGRATION_URL",
    "PGOPTIONS",
    "LEGACY_TOKEN",
    "LATE_SETTING",
    "COPIED_URL",
)


@dataclass(frozen=True)
class Rev:
    """One revision file. ``upgrade`` and ``downgrade`` are the bodies of the functions."""

    id: str
    down: tuple[str, ...] = ()
    upgrade: str = "pass"
    downgrade: str = "pass"
    file: str = ""
    header: str = ""
    witness: bool = True
    depends: tuple[str, ...] = ()
    no_downgrade: bool = False

    @property
    def filename(self) -> str:
        return self.file or f"{self.id}_step.py"


CREATE_WIDGETS = Rev(
    "0001",
    upgrade="""
        op.create_table(
            "widgets",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.Text(), nullable=False),
        )
    """,
    downgrade='op.drop_table("widgets")',
    file="0001_create_widgets.py",
)
ADD_COLOR = Rev(
    "0002",
    ("0001",),
    upgrade='op.add_column("widgets", sa.Column("color", sa.Text()))',
    downgrade='op.drop_column("widgets", "color")',
    file="0002_add_color.py",
)


# --- Revisions whose downgrades hold the stairway's rule -----------------------------------------
#
# A downgrade that drops a table or column holding rows the check put in is destructive, so a chain
# the stairway passes has downgrades that refuse while such data is there. These builders write
# them; the revision modules carry ``refuse_if``, ``saw`` and ``witness``.


def seeing(tables: tuple[str, ...]) -> str:
    """The start of an upgrade that counts the rows of ``tables`` (``Project.counts("before")``)."""
    return f"saw('before', *{tables!r})\n" if tables else ""


def sql(statement: str) -> str:
    """A line of a revision body that runs ``statement`` with ``op.execute``."""
    return f"op.execute({statement!r})"


def refusing_rows(table: str, kept: int = 0) -> str:
    """A line that refuses while ``table`` holds more than ``kept`` rows."""
    query = f"select (select count(*) from {table}) > {kept}"
    return f"refuse_if({query!r}, {table + ' still holds rows'!r})"


def table_rev(
    revision: str,
    down: tuple[str, ...],
    table: str,
    columns: str,
    *,
    file: str = "",
    seeds: str = "",
    kept: int = 0,
    after: str = "",
    header: str = "",
    depends: tuple[str, ...] = (),
    observe: tuple[str, ...] = (),
) -> Rev:
    """A revision that creates ``table`` (``seeds``: further statements of the upgrade) and whose
    downgrade refuses while the table holds more than ``kept`` rows, then drops it. ``observe``
    names tables whose rows are counted when the upgrade starts."""
    upgrade = seeing(observe) + sql(f"create table {table} ({columns})")
    upgrade += "\n" + seeds if seeds else ""
    downgrade = refusing_rows(table, kept) + "\n" + (after + "\n" if after else "")
    downgrade += sql(f"drop table {table}")
    return Rev(
        revision,
        down,
        upgrade=upgrade,
        downgrade=downgrade,
        file=file or f"{revision}_{table.rpartition('.')[2]}.py",
        header=header,
        depends=depends,
    )


def column_rev(
    revision: str,
    down: tuple[str, ...],
    table: str,
    column: str,
    definition: str,
    *,
    file: str = "",
    header: str = "",
    observe: tuple[str, ...] = (),
) -> Rev:
    """A revision that adds a column and whose downgrade refuses while any row holds a value in it,
    then drops it."""
    guard = f"select exists (select 1 from {table} where {column} is not null)"
    return Rev(
        revision,
        down,
        upgrade=seeing(observe) + sql(f"alter table {table} add column {column} {definition}"),
        downgrade=(
            f"refuse_if({guard!r}, {column + ' still holds values'!r})\n"
            + sql(f"alter table {table} drop column {column}")
        ),
        file=file or f"{revision}_{column}.py",
        header=header,
    )


def data_rev(
    revision: str,
    down: tuple[str, ...],
    up: str,
    undo: str = "",
    *,
    file: str = "",
    depends: tuple[str, ...] = (),
    observe: tuple[str, ...] = (),
) -> Rev:
    """A revision that changes rows and no schema: ``up`` and ``undo`` are SQL statements."""
    return Rev(
        revision,
        down,
        upgrade=seeing(observe) + sql(up),
        downgrade=sql(undo) if undo else "pass",
        file=file or f"{revision}_data.py",
        depends=depends,
    )


def probe_rev(
    revision: str, down: tuple[str, ...], *tables: str, file: str = "", header: str = ""
) -> Rev:
    """A revision that changes nothing and records what ``tables`` hold when it is upgraded: the
    test reads it with ``Project.rows``."""
    return Rev(
        revision,
        down,
        upgrade=(
            f"for table in {tuple(tables)!r}:\n"
            "    found = op.get_bind().exec_driver_sql(\n"
            "        'select row_to_json(t)::text from ' + table + ' t order by 1'\n"
            "    )\n"
            "    witness('rows', table=table, rows=[row[0] for row in found])"
        ),
        file=file or f"{revision}_probe.py",
        header=header,
    )


SAFE_CREATE_WIDGETS = table_rev(
    "0001",
    (),
    "widgets",
    "id integer primary key, name text not null",
    file="0001_create_widgets.py",
)
SAFE_ADD_COLOR = column_rev("0002", ("0001",), "widgets", "color", "text", file="0002_add_color.py")
SAFE_LINEAR = (SAFE_CREATE_WIDGETS, SAFE_ADD_COLOR)

MODELS = """
from sqlalchemy import Column, Integer, MetaData, Table, Text

metadata = MetaData()
Table(
    "widgets",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("name", Text, nullable=False),
)
"""
MODELS_WITH_COLOR = """
from sqlalchemy import Column, Integer, MetaData, Table, Text

metadata = MetaData()
Table(
    "widgets",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("name", Text, nullable=False),
    Column("color", Text),
)
"""
MODELS_WITH_AUDIT_LOG = (
    MODELS
    + """
Table("audit_log", metadata, Column("id", Integer, primary_key=True))
"""
)

URL_FROM_ENVIRONMENT = 'os.environ["DATABASE_URL"]'
URL_FROM_SETTINGS = "app_settings.DATABASE_URL"
URL_FROM_INI = 'config.get_main_option("sqlalchemy.url")'

APP_SETTINGS = """
import os

DATABASE_URL = os.environ["DATABASE_URL"]
"""

EXCLUDE_AUDIT_LOG = """
def include_object(obj, name, type_, reflected, compare_to):
    return not (type_ == "table" and name == "audit_log")
"""


def env_source(
    url: str = URL_FROM_ENVIRONMENT,
    *,
    models: bool = True,
    prelude: str = "",
    include_object: str = "",
    connected: str = "",
    configure: str = "",
) -> str:
    """The text of a synchronous ``env.py`` that connects to ``url`` (a Python expression).

    ``connected`` is code run on the connection before Alembic is configured, and ``configure`` is
    further arguments to ``context.configure`` (``version_table="…"``).
    """
    options = ", include_object=include_object" if include_object else ""
    if configure:
        options += f", {configure}"
    ran = (
        textwrap.indent(textwrap.dedent(connected).strip("\n"), "        ") + "\n"
        if connected
        else ""
    )
    return (
        "import os\n"
        "\n"
        "from alembic import context\n"
        "from sqlalchemy import create_engine, pool\n"
        + ("import models\n" if models else "")
        + textwrap.dedent(prelude)
        + "\n"
        + "config = context.config\n"
        + f"target_metadata = {'models.metadata' if models else 'None'}\n"
        + textwrap.dedent(include_object)
        + "\n\n"
        + "def _driver(url):\n"
        + "    return url.replace('postgresql://', 'postgresql+psycopg://', 1)\n"
        + "\n\n"
        + "def run_migrations_online():\n"
        + f"    engine = create_engine(_driver({url}), poolclass=pool.NullPool)\n"
        + "    with engine.connect() as connection:\n"
        + ran
        + "        context.configure(\n"
        + f"            connection=connection, target_metadata=target_metadata{options}\n"
        + "        )\n"
        + "        with context.begin_transaction():\n"
        + "            context.run_migrations()\n"
        + "\n\n"
        + "run_migrations_online()\n"
    )


@dataclass(frozen=True)
class Variant:
    """How ``env.py`` finds its database: the three ways the check has to survive."""

    env: str
    files: Mapping[str, str]
    ini_extra: str = ""


ELSEWHERE = "postgresql+psycopg://postgres@127.0.0.1:1/some_other_database"

VARIANTS = {
    "environment": Variant(env_source(URL_FROM_ENVIRONMENT), {}),
    "settings": Variant(
        env_source(URL_FROM_SETTINGS, prelude="import app_settings\n"),
        {"app_settings.py": APP_SETTINGS},
    ),
    # The ini names another database; the check has to override it for env.py to find its own.
    "ini": Variant(env_source(URL_FROM_INI), {}, f"sqlalchemy.url = {ELSEWHERE}\n"),
}


def _revision_source(rev: Rev, witness: Path) -> str:
    down = repr(rev.down[0]) if len(rev.down) == 1 else repr(rev.down or None)
    depends = rev.depends or None
    head = (
        '"""Revision ' + rev.id + '."""\n'
        "import json\n"
        "import os\n"
        "\n"
        "import sqlalchemy as sa\n"
        "from alembic import op\n"
        "\n"
        f"revision = {rev.id!r}\n"
        f"down_revision = {down}\n"
        "branch_labels = None\n"
        f"depends_on = {depends!r}\n"
    )
    if rev.witness:
        head += (
            f"WITNESS = {str(witness)!r}\n"
            f"WATCHED = {WATCHED!r}\n"
            "\n\n"
            "def witness(event, **extra):\n"
            "    entry = {\n"
            '        "event": event,\n'
            '        "revision": revision,\n'
            '        "pid": os.getpid(),\n'
            '        "cwd": os.getcwd(),\n'
            '        "env": {name: os.environ.get(name) for name in WATCHED},\n'
            "        **extra,\n"
            "    }\n"
            '    with open(WITNESS, "a") as log:\n'
            '        log.write(json.dumps(entry) + "\\n")\n'
            "\n\n"
            "def saw(label, *tables):\n"
            "    bind = op.get_bind()\n"
            "    counts = {\n"
            '        table: bind.exec_driver_sql("select count(*) from " + table).scalar()\n'
            "        for table in tables\n"
            "    }\n"
            '    witness("saw", label=label, counts=counts)\n'
            "\n\n"
            "def found_versions():\n"
            "    bind = op.get_bind()\n"
            "    found = bind.exec_driver_sql(\"select to_regclass('public.alembic_version')\")\n"
            "    if found.scalar() is None:\n"
            "        return None\n"
            '    rows = bind.exec_driver_sql("select version_num from public.alembic_version")\n'
            "    return sorted(row[0] for row in rows)\n"
            "\n\n"
            'witness("import")\n'
        )
    head += (
        "\n\n"
        "def refuse_if(query, message):\n"
        "    if op.get_bind().exec_driver_sql(query).scalar():\n"
        "        raise RuntimeError(message)\n"
    )
    head += "\n" + textwrap.dedent(rev.header).strip("\n") + "\n\n\n"
    seen = ""
    if rev.witness:
        seen = (
            "    bind = op.get_bind()\n"
            "    witness(\n"
            '        "upgrade",\n'
            '        database=bind.exec_driver_sql("select current_database()").scalar(),\n'
            '        lock_timeout=bind.exec_driver_sql("show lock_timeout").scalar(),\n'
            "        versions=found_versions(),\n"
            "    )\n"
        )
    undone = ""
    if rev.witness:
        undone = (
            "    bind = op.get_bind()\n"
            "    witness(\n"
            '        "downgrade",\n'
            '        database=bind.exec_driver_sql("select current_database()").scalar(),\n'
            "    )\n"
        )
    upgrade = textwrap.indent(textwrap.dedent(rev.upgrade).strip("\n"), "    ")
    downgrade = textwrap.indent(textwrap.dedent(rev.downgrade).strip("\n"), "    ")
    source = head + "def upgrade():\n" + seen + upgrade + "\n"
    if not rev.no_downgrade:
        source += "\n\n" + "def downgrade():\n" + undone + downgrade + "\n"
    return source


@dataclass(frozen=True)
class Seen:
    """One line of ``witness.jsonl``."""

    event: str
    revision: str
    pid: int
    cwd: str
    env: dict[str, str | None]
    database: str = ""
    lock_timeout: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    """Whatever else the revision recorded: ``label`` and ``counts`` of ``saw``, ``table`` and
    ``rows`` of a probe."""


_KNOWN = ("event", "revision", "pid", "cwd", "env", "database", "lock_timeout")


@dataclass(frozen=True)
class Project:
    root: Path
    config: str

    @property
    def config_path(self) -> Path:
        return self.root / self.config

    def seen(self) -> list[Seen]:
        path = self.root / WITNESS_FILE
        if not path.exists():
            return []
        found = []
        for line in path.read_text().splitlines():
            raw = json.loads(line)
            found.append(
                Seen(
                    event=str(raw["event"]),
                    revision=str(raw["revision"]),
                    pid=int(raw["pid"]),
                    cwd=str(raw["cwd"]),
                    env={str(k): (None if v is None else str(v)) for k, v in raw["env"].items()},
                    database=str(raw.get("database") or ""),
                    lock_timeout=str(raw.get("lock_timeout") or ""),
                    data={k: v for k, v in raw.items() if k not in _KNOWN},
                )
            )
        return found

    def upgrades(self) -> list[Seen]:
        return [entry for entry in self.seen() if entry.event == "upgrade"]

    def imports(self) -> list[Seen]:
        return [entry for entry in self.seen() if entry.event == "import"]

    def events(self, event: str, revision: str = "") -> list[Seen]:
        """The entries of one kind (``upgrade``, ``downgrade``, ``saw``, ``rows``), in order."""
        return [
            entry
            for entry in self.seen()
            if entry.event == event and (not revision or entry.revision == revision)
        ]

    def downgrades(self, revision: str = "") -> list[Seen]:
        return self.events("downgrade", revision)

    def upgrades_of(self, revision: str) -> list[Seen]:
        return self.events("upgrade", revision)

    def counts(self, label: str, revision: str = "") -> list[dict[str, int]]:
        """The row counts ``saw(label, …)`` recorded, one dict per call, in order."""
        return [
            {str(k): int(v) for k, v in entry.data["counts"].items()}
            for entry in self.events("saw", revision)
            if entry.data.get("label") == label
        ]

    def rows(self, table: str, revision: str = "") -> list[list[dict[str, Any]]]:
        """The contents a probe recorded for ``table``: per call, each row as a dict."""
        return [
            [json.loads(row) for row in entry.data["rows"]]
            for entry in self.events("rows", revision)
            if entry.data.get("table") == table
        ]


def build_project(
    root: Path,
    revisions: Sequence[Rev],
    *,
    env: str | None = None,
    models: str | None = MODELS,
    config: str = "alembic.ini",
    script_location: str = "migrations",
    ini_extra: str = "",
    files: Mapping[str, str] | None = None,
    write_config: bool = True,
    write_scripts: bool = True,
) -> Project:
    """Write an Alembic project into ``root``; ``files`` are further files of the product."""
    project = Project(root, config)
    if write_config:
        project.config_path.parent.mkdir(parents=True, exist_ok=True)
        project.config_path.write_text(
            f"[alembic]\nscript_location = {script_location}\nprepend_sys_path = .\n{ini_extra}"
        )
    if write_scripts:
        scripts = root / script_location
        (scripts / "versions").mkdir(parents=True, exist_ok=True)
        (scripts / "env.py").write_text(env if env is not None else env_source(models=bool(models)))
        for rev in revisions:
            source = _revision_source(rev, root / WITNESS_FILE)
            (scripts / "versions" / rev.filename).write_text(source)
    if models is not None:
        (root / "models.py").write_text(textwrap.dedent(models))
    for name, text in (files or {}).items():
        (root / name).write_text(textwrap.dedent(text))
    return project


def build_variant(
    root: Path, revisions: Sequence[Rev], variant: str, models: str | None = MODELS
) -> Project:
    chosen = VARIANTS[variant]
    return build_project(
        root,
        revisions,
        env=chosen.env,
        models=models,
        files=chosen.files,
        ini_extra=chosen.ini_extra,
    )


AUTO = "models that match the revisions of this module"


def matching_models(revisions: Sequence[Rev]) -> str:
    """The models the two standard revisions build: with the colour once ``ADD_COLOR`` is in."""
    colored = ADD_COLOR in revisions or SAFE_ADD_COLOR in revisions
    return MODELS_WITH_COLOR if colored else MODELS


def make_suite(
    pytester: pytest.Pytester,
    revisions: Sequence[Rev] = (CREATE_WIDGETS,),
    settings: Mapping[str, str | Sequence[str] | None] | None = None,
    *,
    variant: str = "",
    conftest: str = "",
    plain_directory: str = "tests",
    env: str | None = None,
    models: str | None = AUTO,
    config: str = "alembic.ini",
    script_location: str = "migrations",
    ini_extra: str = "",
    files: Mapping[str, str] | None = None,
    write_config: bool = True,
    write_scripts: bool = True,
) -> Project:
    """An inner suite: the Alembic project, the pytest ini, the product's own tests, a conftest.

    Unless ``models`` says otherwise they match the revisions: what the migrations build.
    """
    root = pytester.path
    models = matching_models(revisions) if models == AUTO else models
    if variant:
        project = build_variant(root, revisions, variant, models)
    else:
        project = build_project(
            root,
            revisions,
            env=env,
            models=models,
            config=config,
            script_location=script_location,
            ini_extra=ini_extra,
            files=files,
            write_config=write_config,
            write_scripts=write_scripts,
        )
    pytester.makeini(pytest_ini(settings))
    write_plain_tests(root, plain_directory)
    if conftest:
        (root / "conftest.py").write_text(conftest)
    return project


# --- The inner suite's own configuration, tests and conftest ------------------------------------

INI_DEFAULTS: dict[str, str | Sequence[str]] = {
    "strict": "true",
    "suite_env_prefixes": "none",
    "suite_migrate": "none",
    "suite_migration_check": "alembic",
    # A walk through a few revisions is far inside this; a test about the budget sets its own.
    "suite_budgets": "migration=60",
    "testpaths": "tests",
}


def pytest_ini(settings: Mapping[str, str | Sequence[str] | None] | None = None) -> str:
    """An ini file for an inner suite; a setting given as ``None`` is left out."""
    merged: dict[str, str | Sequence[str] | None] = dict(INI_DEFAULTS)
    merged.update(settings or {})
    lines = ["[pytest]"]
    for key, value in merged.items():
        if value is None:
            continue
        if isinstance(value, str):
            lines.append(f"{key} = {value}")
        else:
            lines.append(f"{key} =")
            lines.extend(f"    {item}" for item in value)
    return "\n".join(lines) + "\n"


def write_plain_tests(
    root: Path, directory: str = "tests", names: Sequence[str] = ("test_plain",)
) -> None:
    """The product's own tests: each passes, none touches the database."""
    folder = root / directory
    folder.mkdir(parents=True, exist_ok=True)
    body = "import pytest\n\n"
    for name in names:
        body += f"\n@pytest.mark.unit\ndef {name}():\n    assert True\n\n"
    (folder / "test_plain.py").write_text(body)


RECORD_OWN_DATABASE = """
import json
import os

import psycopg


def pytest_sessionfinish(session):
    with psycopg.connect(os.environ["TEST_DATABASE_URL"]) as connection:
        name = connection.execute("select current_database()").fetchone()[0]
        rows = connection.execute(
            "select table_name from information_schema.tables where table_schema = 'public'"
        ).fetchall()
    with open("own.json", "w") as record:
        json.dump({"name": name, "tables": [row[0] for row in rows]}, record)
"""

# What a product's conftest.py may do after the package has redirected the database variables.
COPY_THE_URL = """
import os


def pytest_configure(config):
    os.environ["COPIED_URL"] = os.environ["TEST_DATABASE_URL"]
    os.environ["LATE_SETTING"] = "late"
"""

RECORD_THE_STATE = """
import json

from suite_policy.run import state_of


def pytest_sessionfinish(session):
    state = state_of(session.config)
    with open("state.json", "w") as record:
        json.dump(
            {
                "base": None if state.base_url is None else state.base_url.raw,
                "own": None if state.database_url is None else state.database_url.raw,
            },
            record,
        )
"""

LOWER_THE_HANG_FLOOR = """
import suite_policy.hang as hang

hang.HANG_FLOOR = {floor}
hang.BACKSTOP = {backstop}
"""


def state_of_run(root: Path) -> tuple[str | None, str | None]:
    """The source URL and the own URL the inner suite's run state held at its session's end."""
    record = json.loads((root / "state.json").read_text())
    return record["base"], record["own"]


def own_database_of(root: Path) -> tuple[str, list[str]]:
    """The name and public tables of the inner suite's own database, read at its session's end."""
    record = json.loads((root / "own.json").read_text())
    return str(record["name"]), [str(table) for table in record["tables"]]


# --- Reading what an inner run printed ---------------------------------------------------------


def failures(result: pytest.RunResult) -> str:
    """The text of the FAILURES and ERRORS sections: what the report says about each failed test."""
    lines = result.stdout.lines
    found: list[str] = []
    for start, line in enumerate(lines):
        if not re.match(r"^=+ (?:FAILURES|ERRORS) =+$", line):
            continue
        end = next(
            (i for i in range(start + 1, len(lines)) if re.match(r"^=+ .* =+$", lines[i])),
            len(lines),
        )
        found.extend(lines[start + 1 : end])
    return "\n".join(found)


def counts(result: pytest.RunResult) -> dict[str, int]:
    """Outcome counts with a test that failed in its setup (pytest's error) counted as failed."""
    outcomes = result.parseoutcomes()
    return {
        "passed": outcomes.get("passed", 0),
        "failed": outcomes.get("failed", 0) + outcomes.get("errors", 0) + outcomes.get("error", 0),
        "skipped": outcomes.get("skipped", 0),
        "deselected": outcomes.get("deselected", 0),
    }


def assert_counts(
    result: pytest.RunResult, *, passed: int = 0, failed: int = 0, skipped: int = 0
) -> None:
    """Passed, failed (in setup or in the call) and skipped tests of the run are these."""
    found = counts(result)
    assert (found["passed"], found["failed"], found["skipped"]) == (passed, failed, skipped), (
        result.outlines[-30:]
    )


def report_lines(result: pytest.RunResult) -> list[str]:
    """The lines of the ``suite policy`` section."""
    lines = result.stdout.lines
    start = next(
        (i for i, line in enumerate(lines) if re.match(r"^=+ suite policy =+$", line)), None
    )
    if start is None:
        return []
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("=")), len(lines))
    return lines[start + 1 : end]


CHECK_WORDS = ("migration check", "suite_migration", "models_match", "alembic")


def check_deviations(result: pytest.RunResult) -> list[str]:
    """The deviation lines the report prints about the migration check."""
    return [
        line
        for line in report_lines(result)
        if line.startswith("DEVIATION") and any(word in line for word in CHECK_WORDS)
    ]


def says_off(line: str) -> bool:
    return bool(re.search(r"migration check.*\boff\b", line, re.IGNORECASE))


def says_not_compared(line: str) -> bool:
    return "suite_migration_compare" in line or "models_match" in line


def says_may_skip(line: str) -> bool:
    return "migration" in line and "skip" in line and "CI" in line


def collected(result: pytest.RunResult) -> list[str]:
    """Node ids printed by ``--collect-only -q``."""
    return [line for line in result.outlines if "::" in line and not line.startswith(" ")]


def with_password(url: str, password: str) -> str:
    """``url`` with a password in it, as the URL spells it (a socket URL takes it as a query)."""
    head, _, rest = url.partition("://")
    if rest.startswith("/"):
        return f"{url}?password={password}"
    user, at, location = rest.partition("@")
    if not at:
        return f"{head}://:{password}@{user}"
    return f"{head}://{user.partition(':')[0]}:{password}@{location}"


# --- The stairway ------------------------------------------------------------------------------

# An env.py that keeps Alembic's version table under a name and in a schema of the product's own.
CUSTOM_VERSION_ENV = env_source(
    models=False,
    connected=(
        "connection.exec_driver_sql('create schema if not exists meta')\nconnection.commit()"
    ),
    configure='version_table="schema_history", version_table_schema="meta"',
)

# env.py names a search path whose first schema a revision creates later. Alembic's table is made
# before that, so it is in the next schema of the path, ``public``, and stays there: the schema the
# connection holds by default (``current_schema()``) changes with the revision, the table does not.
SEARCH_PATH_ENV = env_source(
    models=False,
    connected="connection.exec_driver_sql('set search_path to app, public')\nconnection.commit()",
)
CREATES_THE_FIRST_SCHEMA = Rev(
    "0001",
    upgrade=sql("create schema app") + "\n" + sql("create table items (id integer primary key)"),
    downgrade=(
        refusing_rows("app.items")
        + "\n"
        + sql("drop table app.items")
        + "\n"
        + sql("drop schema app")
    ),
    file="0001_app.py",
)

STAIRWAY = "alembic.ini::stairway"
# Leaves the stairway out of a run: the tests of the first part ask about the other two tests.
WITHOUT_STAIRWAY = ("-k", "not stairway")
STAIRWAY_DATABASE = re.compile(rf"^{BASE_NAME}_t[0-9a-z]+_[0-9a-f]{{4}}_(?:main|gw\d+)_mig1$")
MODELS_NODE = "alembic.ini::models_match"
ONE_HEAD_NODE = "alembic.ini::one_head"


def stairway_suite(
    pytester: pytest.Pytester,
    revisions: Sequence[Rev],
    settings: Mapping[str, str | Sequence[str] | None] | None = None,
    *,
    env: str | None = None,
    models: str | None = None,
    conftest: str = "",
    config: str = "alembic.ini",
    ini_extra: str = "",
    files: Mapping[str, str] | None = None,
) -> Project:
    """An inner suite for the stairway: its ``env.py`` reads ``DATABASE_URL`` and, unless ``models``
    is given, has no target metadata (the stairway does not compare with the models)."""
    return make_suite(
        pytester,
        revisions,
        settings,
        env=env if env is not None else env_source(models=models is not None),
        models=models,
        conftest=conftest,
        config=config,
        ini_extra=ini_extra,
        files=files,
    )


def run_stairway(pytester: pytest.Pytester, *args: str) -> pytest.RunResult:
    """Run the inner suite's stairway alone."""
    return pytester.runpytest_subprocess(STAIRWAY, *args)


def deviation_lines(result: pytest.RunResult) -> list[str]:
    """Every deviation line of the report."""
    return [line for line in report_lines(result) if line.startswith("DEVIATION")]


def summary_lines_of(result: pytest.RunResult) -> list[str]:
    """The lines that say how far the stairway got: a line about the stairway that holds two
    numbers joined by ``of``, ``/`` or ``out of`` (revisions walked out of the chain's)."""
    return [
        line
        for line in report_lines(result)
        if "stairway" in line.lower()
        and not line.startswith("DEVIATION")
        and re.search(r"\b\d+\s*(?:of|/|out of)\s*\d+\b", line)
    ]


def refusals_counted(line: str, number: int) -> bool:
    """The line says ``number`` refusals, as ``2 refusals`` or ``refusals: 2``."""
    return bool(
        re.search(rf"\b{number}\s+refus", line, re.IGNORECASE)
        or re.search(rf"refus\w*\W{{1,3}}{number}\b", line, re.IGNORECASE)
    )


def about(lines: Sequence[str], *words: str) -> list[str]:
    """The lines that hold every one of ``words``."""
    return [line for line in lines if all(word in line for word in words)]


def assert_failed_at(text: str, step: str, revision: str = "", file: str = "") -> None:
    """A failure says the step, and for a failed revision its id and its file, with no traceback."""
    assert re.search(rf"\bstep {re.escape(step)}\b", text), text
    if revision:
        assert revision in text, text
    if file:
        assert file in text, text
    assert "Traceback" not in text, text
    assert "suite_policy/" not in text, text


HOOK_RECORDER = """
import json


def pytest_suite_migration_rows(revision, table, serial):
    with open("hook_calls.jsonl", "a") as log:
        log.write(json.dumps({"revision": revision, "table": table, "serial": serial}) + "\\n")
    return answer(revision, table, serial)
"""


def hook_conftest(answer: str, prelude: str = "") -> str:
    """A ``conftest.py`` whose hook records every call in ``hook_calls.jsonl`` and gives what the
    body ``answer`` returns; ``answer`` sees ``revision``, ``table`` and ``serial``. ``prelude`` is
    module-level code ``answer`` may use."""
    body = textwrap.indent(textwrap.dedent(answer).strip("\n"), "    ")
    before = textwrap.dedent(prelude).strip("\n")
    return HOOK_RECORDER + before + "\n\n\ndef answer(revision, table, serial):\n" + body + "\n"


def hook_calls(root: Path) -> list[dict[str, Any]]:
    """The calls the hook of ``hook_conftest`` recorded, in order."""
    path = root / "hook_calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


SLEEP = "import time\ntime.sleep({seconds})"


def sleeper(revision: str, down: str, seconds: float, *, undo: float = 0.0) -> Rev:
    """A revision that changes no schema and sleeps in its upgrade (and in its downgrade)."""
    return Rev(
        revision,
        (down,) if down else (),
        upgrade=SLEEP.format(seconds=seconds),
        downgrade=SLEEP.format(seconds=undo) if undo else "pass",
        file=f"{revision}_sleeps.py",
    )
