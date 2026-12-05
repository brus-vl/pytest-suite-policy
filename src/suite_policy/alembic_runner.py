"""Alembic, run in a process of its own against the check's database.

See "The migration check" in the README.

A test of the check starts one runner (``python -m suite_policy.alembic_runner <config path>``) when
it sets up, before its database exists, and keeps it for the whole test. The check's database URL
reaches it in ``SUITE_POLICY_MIGRATION_URL`` (absent when the test has none), and it builds
Alembic's ``Config`` before reading any command. The runner gets:

- the working directory at the rootdir, so relative paths in the configuration resolve as on the
  command line run there;
- the test process's environment as it is then, with every set variable of ``suite_database_env``
  replaced by the check's database URL (spelled as the source variable is), or removed when the test
  has no database; other variables are inherited as they are;
- ``-c lock_timeout=<suite_lock_timeout>`` appended to ``PGOPTIONS``.

The runner builds Alembic's ``Config`` from the file and sets its main option ``sqlalchemy.url`` to
the check's database URL with every ``%`` doubled (the option goes through ``ConfigParser``
interpolation), overriding the file's value.

So the product's ``env.py``, and whatever settings it caches, find the check's database exactly as
they would under ``alembic upgrade``, and nothing the product imports is imported in the test
process. Reading the chain connects to nothing, so it works before the database is created.

Commands, one JSON line each way:

- ``{"command": "chain"}`` — the revisions and the heads (``alembic_chain.read_chain``);
- ``{"command": "apply", "revisions": [...]}`` — one upgrade step per revision, in that order,
  built with ``MigrationStep.upgrade_from_script``; with no revisions it runs ``env.py`` alone,
  which lets Alembic create its version table;
- ``{"command": "undo", "revision": "..."}`` — the one downgrade step of that revision, built with
  ``MigrationStep.downgrade_from_script``: every other applied revision stays as it is, so a merge
  un-merges into its parents and a revision's ``depends_on`` stays applied;
- ``{"command": "check"}`` — what ``alembic check`` does, on the guarded connection.

``apply`` and ``undo`` run the product's ``env.py`` with a step function of the check's own, which
first asks the migration connection for ``current_database()`` and, if it is not the check's
database, raises inside the migration's transaction, so no step runs there. ``check`` runs
``env.py`` with a function that applies the same guard and then compares the target metadata with
that connection through Alembic's autogenerate API. Every answer is ``{"ok": true, ...}`` or
``{"ok": false, "error": "...", "revision": "<id or empty>"}``: a failed ``apply`` names the
revision whose step failed. Every answer of a command that ran ``env.py`` names Alembic's version
table as ``schema.table`` (``version_table``), as far as the migration context got. A runner that
exits or breaks the protocol raises :class:`RunnerGone`. If the installed Alembic has no
``MigrationStep.upgrade_from_script`` or ``downgrade_from_script``, the runner answers every
command with an error naming the installed version and 1.19 as the version tried.

Descriptor 1 is duplicated for these lines and then pointed at descriptor 2, so anything the product
prints goes to standard error. The test process drains standard error on a thread into a bounded
buffer; its last lines are added to an error.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import IO, TYPE_CHECKING, Any

from suite_policy.alembic_chain import Chain, ChainUnreadable, Revision
from suite_policy.database import DatabaseUrl

if TYPE_CHECKING:
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

URL_VARIABLE = "SUITE_POLICY_MIGRATION_URL"
TRIED_ALEMBIC = "1.19"
# Written to standard error right before every answer, so the test process knows it has read all
# the runner printed while answering.
_MARK = "\x1esuite-policy-runner-answered "
_TAIL_LINES = 40
_TAIL_LINE_LENGTH = 1000
_KEPT_LINES = 400


@dataclass(frozen=True)
class Reply:
    """What one command did: ``ok``, or the error that stopped it with the end of the runner's
    standard error; the revision whose step failed (empty otherwise); and Alembic's version table
    as ``schema.table``, when the command ran ``env.py``."""

    ok: bool
    error: str = ""
    revision: str = ""
    version_table: str = ""


class RunnerGone(RuntimeError):
    """The runner exited or broke the protocol; carries the end of its standard error."""


def runner_environment(
    environment: Mapping[str, str],
    database: DatabaseUrl | None,
    variables: Sequence[str],
    lock_timeout: str,
) -> dict[str, str]:
    """The runner's environment: ``environment`` with the database variables pointed at
    ``database`` (or removed without one), and the lock timeout appended to ``PGOPTIONS``."""
    changed = dict(environment)
    for name in (*variables, URL_VARIABLE):
        if database is None:
            changed.pop(name, None)
        elif name in changed or name == URL_VARIABLE:
            changed[name] = database.raw
    options = changed.get("PGOPTIONS", "").strip()
    changed["PGOPTIONS"] = f"{options} -c lock_timeout={lock_timeout}".strip()
    return changed


class _Tail:
    """The runner's standard error, drained on a thread; keeps the last lines and the answers."""

    def __init__(self, stream: IO[bytes]) -> None:
        self._lines: deque[tuple[int, str]] = deque(maxlen=_KEPT_LINES)
        self._count = 0
        self._answered = 0
        self._ended = False
        self._changed = threading.Condition()
        self._thread = threading.Thread(target=self._drain, args=(stream,), daemon=True)
        self._thread.start()

    def _drain(self, stream: IO[bytes]) -> None:
        """Read until the end of the pipe, then close it. Only this thread closes it: a process the
        product started may hold the pipe past the runner's end, and closing it from another thread
        would wait, uninterruptibly, for the read this thread is blocked in."""
        try:
            for raw in iter(stream.readline, b""):
                line = raw.decode("utf-8", "replace").rstrip("\n")
                with self._changed:
                    if _MARK in line:
                        before, _, number = line.partition(_MARK)
                        if before:
                            self._append(before)
                        self._answered = max(self._answered, int(number.strip() or 0))
                        self._changed.notify_all()
                        continue
                    self._append(line)
        finally:
            stream.close()
            with self._changed:
                self._ended = True
                self._changed.notify_all()

    def _append(self, line: str) -> None:
        self._count += 1
        self._lines.append((self._count, line[:_TAIL_LINE_LENGTH]))

    @property
    def position(self) -> int:
        with self._changed:
            return self._count

    def wait_for_answer(self, number: int, seconds: float = 5.0) -> None:
        with self._changed:
            self._changed.wait_for(lambda: self._answered >= number or self._ended, seconds)

    def wait_for_end(self, seconds: float = 5.0) -> None:
        self._thread.join(seconds)

    def since(self, position: int) -> str:
        with self._changed:
            lines = [line for number, line in self._lines if number > position and line.strip()]
        return "\n".join(lines[-_TAIL_LINES:])


class AlembicProcess:
    """A running runner bound to the check's database (which need not exist yet), or to none
    (``database=None``: the database variables are removed) for reading the chain alone."""

    def __init__(
        self,
        config_path: Path,
        root: Path,
        database: DatabaseUrl | None,
        variables: tuple[str, ...],
        lock_timeout: str,
    ) -> None:
        environment = runner_environment(os.environ, database, variables, lock_timeout)
        self._process = subprocess.Popen(
            # -P: the rootdir is not put first on sys.path, so a product's own package named
            # like a library does not shadow it; Alembic's prepend_sys_path adds the product's
            # paths, as on the command line.
            [sys.executable, "-P", "-m", "suite_policy.alembic_runner", str(config_path.resolve())],
            cwd=root,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert self._process.stderr is not None
        self._tail = _Tail(self._process.stderr)
        self._sent = 0
        self._closed = False

    def _ask(self, command: dict[str, object]) -> dict[str, Any]:
        process = self._process
        assert process.stdin is not None
        assert process.stdout is not None
        start = self._tail.position
        self._sent += 1
        try:
            process.stdin.write((json.dumps(command) + "\n").encode())
            process.stdin.flush()
            line = process.stdout.readline()
        except (BrokenPipeError, OSError, ValueError) as error:
            raise self._gone(start, f"the runner stopped taking commands ({error})") from error
        if not line:
            raise self._gone(start, "the runner exited before it answered")
        try:
            answer = json.loads(line)
        except ValueError as error:
            raise self._gone(start, f"the runner answered {line[:200]!r}") from error
        if not isinstance(answer, dict):
            raise self._gone(start, f"the runner answered {line[:200]!r}")
        self._tail.wait_for_answer(self._sent)
        if not answer.get("ok"):
            tail = self._tail.since(start)
            message = str(answer.get("error", ""))
            answer["error"] = f"{message}\n{tail}".strip() if tail else message
        return answer

    def _gone(self, start: int, what: str) -> RunnerGone:
        try:
            code = self._process.wait(5)
        except subprocess.TimeoutExpired:
            code = None
        self._tail.wait_for_end()
        tail = self._tail.since(start)
        exited = f" with code {code}" if code is not None else ""
        return RunnerGone(f"{what}{exited}" + (f":\n{tail}" if tail else ""))

    @staticmethod
    def _reply(answer: Mapping[str, Any]) -> Reply:
        version_table = str(answer.get("version_table", ""))
        if answer.get("ok"):
            return Reply(ok=True, version_table=version_table)
        return Reply(
            ok=False,
            error=str(answer.get("error", "")),
            revision=str(answer.get("revision", "")),
            version_table=version_table,
        )

    def chain(self) -> Chain:
        """The chain; raises ``ChainUnreadable`` with Alembic's error."""
        answer = self._ask({"command": "chain"})
        if not answer.get("ok"):
            raise ChainUnreadable(str(answer.get("error", "")))
        return Chain(
            revisions=tuple(
                Revision(
                    id=str(item["id"]),
                    down=tuple(str(down) for down in item["down"]),
                    path=Path(item["path"]),
                    depends=tuple(str(depends) for depends in item.get("depends", ())),
                    deliberate=(
                        None if item.get("deliberate") is None else str(item["deliberate"])
                    ),
                    has_downgrade=bool(item.get("has_downgrade", True)),
                )
                for item in answer["revisions"]
            ),
            heads=tuple(str(head) for head in answer["heads"]),
        )

    def apply(self, revisions: Sequence[str]) -> Reply:
        return self._reply(self._ask({"command": "apply", "revisions": list(revisions)}))

    def undo(self, revision: str) -> Reply:
        """The one downgrade step of ``revision``, leaving every other applied revision as it is
        (a merge un-merges into its parents)."""
        return self._reply(self._ask({"command": "undo", "revision": revision}))

    def check(self) -> Reply:
        """``alembic check``: the product's target metadata compared with the database, through
        the comparison options its ``env.py`` gives."""
        return self._reply(self._ask({"command": "check"}))

    def close(self) -> None:
        """Close the input, wait up to 2 s, terminate, wait up to 5 s, kill; return once the
        runner has exited."""
        if self._closed:
            return
        self._closed = True
        process = self._process
        try:
            if process.stdin is not None:
                process.stdin.close()
        except OSError:
            pass
        try:
            try:
                process.wait(2)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            # Standard error is closed by the thread that drains it, once nothing holds it open.
            self._tail.wait_for_end()
        finally:
            # Only this thread reads the protocol pipe, so closing it cannot wait on a reader,
            # even when the hang guard interrupted the waits above.
            if process.stdout is not None:
                process.stdout.close()

    def __enter__(self) -> AlembicProcess:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()


# --- The runner's side ---------------------------------------------------------------------------


class WrongDatabase(RuntimeError):
    """``env.py`` connected to a database other than the check's."""


class NoTargetMetadata(RuntimeError):
    """``env.py`` gives Alembic no target metadata to compare."""


class _Runner:
    def __init__(self, config_path: Path) -> None:
        from suite_policy.alembic_chain import alembic_config

        self.root = Path.cwd()
        self.config = alembic_config(config_path, self.root)
        raw = os.environ.get(URL_VARIABLE)
        self.database = DatabaseUrl(raw) if raw else None
        if self.database is not None:
            self.config.set_main_option("sqlalchemy.url", self.database.raw.replace("%", "%%"))
        self._script: ScriptDirectory | None = None
        self.problem = _missing_step_api()

    @property
    def script(self) -> ScriptDirectory:
        from suite_policy.alembic_chain import script_directory

        if self._script is None:
            self._script = script_directory(self.config)
        return self._script

    def answer(self, command: Mapping[str, Any]) -> dict[str, object]:
        if self.problem:
            return {"ok": False, "error": self.problem}
        name = command.get("command")
        if name == "chain":
            return self.chain()
        if name == "apply":
            return self.apply([str(revision) for revision in command.get("revisions", [])])
        if name == "undo":
            return self.undo(str(command.get("revision", "")))
        if name == "check":
            return self.check()
        return {"ok": False, "error": f"unknown command {name!r}"}

    def chain(self) -> dict[str, object]:
        from suite_policy.alembic_chain import chain_of

        try:
            found = chain_of(self.script)
        except ChainUnreadable as error:
            return {"ok": False, "error": str(error)}
        return {
            "ok": True,
            "revisions": [
                {
                    "id": r.id,
                    "down": list(r.down),
                    "path": str(r.path),
                    "depends": list(r.depends),
                    "deliberate": r.deliberate,
                    "has_downgrade": r.has_downgrade,
                }
                for r in found.revisions
            ],
            "heads": list(found.heads),
        }

    def _guard(self, context: MigrationContext) -> None:
        if self.database is None:
            raise WrongDatabase("the check has no database of its own; nothing may be migrated")
        connection = context.connection
        if connection is None:
            raise WrongDatabase("env.py gave the migration context no connection")
        actual = str(connection.exec_driver_sql("select current_database()").scalar())
        expected = self.database.name
        if actual != expected:
            raise WrongDatabase(
                f"env.py connected to database {actual}, not to the check's database {expected}; "
                f"nothing ran in {actual}. If env.py reads a variable that still names {actual}, "
                "list that variable in suite_database_env, so the check points it at its own "
                "database."
            )

    def _version_table(self, context: MigrationContext) -> str:
        """Alembic's version table as ``schema.table``. When ``env.py`` names no schema, the one
        the connection's search path finds the table in, as Alembic's unqualified name does; the
        connection's own schema while the table does not exist yet."""
        schema = context.version_table_schema
        if not schema and context.connection is not None:
            name = context.version_table.replace("'", "''")
            schema = str(
                context.connection.exec_driver_sql(
                    "select coalesce((select n.nspname from pg_class c join pg_namespace n "
                    "on n.oid = c.relnamespace "
                    f"where c.oid = to_regclass(quote_ident('{name}'))), current_schema())"
                ).scalar()
            )
        return f"{schema or 'public'}.{context.version_table}"

    def _step(self, revisions: Sequence[str], *, down: bool) -> dict[str, object]:
        from alembic.runtime.environment import EnvironmentContext
        from alembic.runtime.migration import MigrationStep

        try:
            script = self.script
        except ChainUnreadable as error:
            return {"ok": False, "error": str(error)}
        current = [""]
        version_table = [""]

        def steps(heads: object, context: MigrationContext) -> Iterator[Any]:
            self._guard(context)
            version_table[0] = self._version_table(context)
            for revision in revisions:
                current[0] = revision
                found = script.get_revision(revision)
                if found is None:
                    raise ValueError(f"revision {revision} is not in the chain")
                if down:
                    yield MigrationStep.downgrade_from_script(script.revision_map, found)
                else:
                    yield MigrationStep.upgrade_from_script(script.revision_map, found)
            current[0] = ""

        try:
            with EnvironmentContext(self.config, script, fn=steps, as_sql=False):
                script.run_env()
        except (Exception, SystemExit) as error:
            return {
                "ok": False,
                "error": _described(error),
                "revision": current[0],
                "version_table": version_table[0],
            }
        return {"ok": True, "version_table": version_table[0]}

    def apply(self, revisions: Sequence[str]) -> dict[str, object]:
        return self._step(revisions, down=False)

    def undo(self, revision: str) -> dict[str, object]:
        return self._step([revision], down=True)

    def check(self) -> dict[str, object]:
        from alembic import autogenerate
        from alembic.runtime.environment import EnvironmentContext

        try:
            script = self.script
        except ChainUnreadable as error:
            return {"ok": False, "error": str(error)}
        revision_context = autogenerate.RevisionContext(
            self.config,
            script,
            {
                "message": None,
                "autogenerate": True,
                "sql": False,
                "head": "head",
                "splice": False,
                "branch_label": None,
                "version_path": None,
                "rev_id": None,
                "depends_on": None,
            },
        )

        version_table = [""]

        def compare(heads: tuple[str, ...], context: MigrationContext) -> list[Any]:
            self._guard(context)
            version_table[0] = self._version_table(context)
            if context.opts.get("target_metadata") is None:
                raise NoTargetMetadata(
                    "env.py gives no target_metadata, so there is nothing to compare the schema "
                    "with: give env.py a target_metadata (the product's models), or set "
                    "suite_migration_compare = false"
                )
            revision_context.run_autogenerate(heads, context)
            return []

        try:
            with EnvironmentContext(
                self.config,
                script,
                fn=compare,
                as_sql=False,
                template_args=revision_context.template_args,
                revision_context=revision_context,
            ):
                script.run_env()
            differences: list[Any] = []
            for operations in revision_context.generated_revisions[-1].upgrade_ops_list:
                differences.extend(operations.as_diffs())
        except (Exception, SystemExit) as error:
            return {"ok": False, "error": _described(error), "version_table": version_table[0]}
        if differences:
            return {
                "ok": False,
                "error": "the models differ from the migrated schema; Alembic would add these "
                f"operations: {differences}",
                "version_table": version_table[0],
            }
        return {"ok": True, "version_table": version_table[0]}


def _described(error: BaseException) -> str:
    if isinstance(error, WrongDatabase | NoTargetMetadata):
        return str(error)
    return f"{type(error).__name__}: {error}"


def _missing_step_api() -> str:
    try:
        import alembic
        from alembic.runtime.migration import MigrationStep
    except ImportError as error:
        return f"Alembic cannot be imported: {error}"
    missing = [
        name
        for name in ("upgrade_from_script", "downgrade_from_script")
        if not hasattr(MigrationStep, name)
    ]
    if not missing:
        return ""
    return (
        f"the installed Alembic {alembic.__version__} has no MigrationStep."
        f"{' or '.join(missing)}; the migration check was tried on Alembic {TRIED_ALEMBIC}"
    )


def main() -> None:
    """The runner's side: answer commands from standard input until it closes."""
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)
    runner: _Runner | None = None
    problem = ""
    try:
        runner = _Runner(Path(sys.argv[1]))
    except Exception as error:
        problem = _described(error)
    for count, line in enumerate(sys.stdin, start=1):
        answer: dict[str, object]
        try:
            command = json.loads(line)
            if runner is None:
                answer = {"ok": False, "error": problem}
            else:
                answer = runner.answer(command if isinstance(command, dict) else {})
        except Exception as error:
            answer = {"ok": False, "error": _described(error)}
        sys.stdout.flush()
        sys.stderr.flush()
        os.write(2, f"\n{_MARK}{count}\n".encode())
        answers.write(json.dumps(answer) + "\n")
        answers.flush()


if __name__ == "__main__":
    main()
