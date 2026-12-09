"""The pytest hooks that hold the rules described in the README.

Which process does what under xdist:

- the **controller** (``-n N``) runs no tests. It cleans up stale databases, hands every worker the
  run id, and aggregates the reports: the per-kind summary, budget overruns and required-kind
  skips are decided here, from the reports the workers send;
- every **worker**, and the **single** process of a run without workers, creates its own database,
  installs the network gate, and checks kinds at collection.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from suite_policy import (
    affected,
    channels,
    database,
    hang,
    hermetic,
    hooks,
    kinds,
    migration_check,
    network,
    reference,
)
from suite_policy.footprint import FOOTPRINT_PROPERTY, short
from suite_policy.run import (
    KIND,
    KIND_PROPERTY,
    LIMIT,
    RUN_KEY,
    SETTINGS,
    STATE,
    TEMPLATE_KEY,
    VIOLATION,
    Role,
    RunState,
)
from suite_policy.settings import Settings, add_ini, read

FOOTPRINT_SHARE_LIMIT = 5.0
AFFECTED_KEY = "suite_policy_affected"


RERUN_PLUGINS = ("rerunfailures", "flaky")


def pytest_addhooks(pluginmanager: pytest.PytestPluginManager) -> None:
    pluginmanager.add_hookspecs(hooks)


def pytest_addoption(parser: pytest.Parser) -> None:
    add_ini(parser)
    group = parser.getgroup("suite-policy")
    group.addoption(
        "--suite-ci",
        action="store_true",
        default=False,
        help="Treat this run as CI: a skipped test of a required kind fails the run "
        "(also on when the CI environment variable is set)",
    )
    group.addoption(
        "--suite-noise",
        action="store_true",
        default=False,
        help="The noisy run: extra rows in every reference table through the product's "
        "pytest_suite_reference_noise hook, and reference data checked after every test",
    )
    group.addoption(
        "--suite-fresh-template",
        action="store_true",
        default=False,
        help="Build the migrated template again even if one is kept for this state of the "
        "migrations (suite_migration_sources)",
    )
    group.addoption(
        "--suite-affected",
        action="store",
        default=None,
        metavar="REF",
        help="Run only the tests affected by the files changed between the git ref REF and the "
        "working tree (untracked files included); the whole suite when the change cannot be mapped",
    )


def _role(config: pytest.Config) -> Role:
    if hasattr(config, "workerinput"):
        return "worker"
    distributing = getattr(config.option, "dist", "no") != "no"
    if (
        distributing
        and getattr(config.option, "numprocesses", None)
        and not config.option.collectonly
    ):
        return "controller"
    return "single"


def _ci(config: pytest.Config) -> bool:
    if config.getoption("--suite-ci"):
        return True
    return os.environ.get("CI", "").strip().lower() in {"1", "true", "yes"}


def _strict(config: pytest.Config, name: str) -> bool:
    value = config.getini(name)
    if value is None:
        value = config.getini("strict")
    return bool(value)


def _require_strictness(config: pytest.Config) -> None:
    missing = [name for name in ("strict_markers", "strict_xfail") if not _strict(config, name)]
    if missing:
        raise pytest.UsageError(
            f"suite-policy: {', '.join(missing)} must be on. Set `strict = true` in "
            "[tool.pytest.ini_options]: an unknown marker is a typo that silently drops a test "
            "out of its kind, and an xfail that passes is a fixed bug nobody noticed."
        )


def _refuse_reruns(config: pytest.Config) -> None:
    present = [name for name in RERUN_PLUGINS if config.pluginmanager.hasplugin(name)]
    if present:
        raise pytest.UsageError(
            f"suite-policy: {', '.join(present)} is installed. A test that passes on the second "
            "attempt is a defect in the test or the code, and a rerun hides it; remove the plugin."
        )


def _register_markers(config: pytest.Config, settings: Settings) -> None:
    for kind in settings.kinds:
        config.addinivalue_line("markers", f"{kind}: kind of test (suite policy)")
    for origin in settings.origins:
        config.addinivalue_line("markers", f"{origin}: who wrote the test (suite policy)")
    config.addinivalue_line("markers", "serial: cannot run in parallel (suite policy)")
    config.addinivalue_line(
        "markers",
        "slow(max_seconds, reason): allowed over the kind budget, up to max_seconds (suite policy)",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    settings = read(config)
    config.stash[SETTINGS] = settings
    _register_markers(config, settings)
    _require_strictness(config)
    _refuse_reruns(config)
    hang.refuse_timeout_plugin(config)

    role = _role(config)
    workerinput = getattr(config, "workerinput", {})
    run = str(workerinput.get(RUN_KEY) or database.new_run_id())
    state = RunState(role=role, run=run, ci=_ci(config), noise=config.getoption("--suite-noise"))
    config.stash[STATE] = state

    _decide_affected(config, settings, state)
    _set_up_database(config, settings, state)
    if role != "worker":
        config.pluginmanager.register(
            Aggregator(config, settings, state), "suite_policy_aggregator"
        )
    if settings.network_gate and role != "controller":
        allowed = network.allowed_addresses(settings.database_env, settings.network_allow_hosts)
        state.exits.enter_context(network.block_outbound_connections(allowed))


def _decide_affected(config: pytest.Config, settings: Settings, state: RunState) -> None:
    ref = config.getoption("--suite-affected")
    if ref is None:
        return
    root = config.rootpath
    configuration: tuple[str, ...] = ()
    if config.inipath is not None:
        configuration = (os.path.relpath(config.inipath, root).replace(os.sep, "/"),)
    rules = affected.Rules(
        ignore=settings.affected_ignore,
        mapping=settings.affected_map,
        loads=settings.affected_loads,
        test_files=tuple(str(pattern) for pattern in config.getini("python_files")),
        python_path=tuple(
            os.path.relpath(path, root).replace(os.sep, "/") for path in config.getini("pythonpath")
        ),
        alembic_config=settings.alembic_config,
        migration_sources=settings.migration_sources,
        migration_command=settings.migrate_command,
        configuration=configuration,
        plugins=tuple(
            str(name) for name in config.option.plugins or () if not str(name).startswith("no:")
        ),
    )
    try:
        state.affected = affected.decide(root, str(ref), rules)
    except affected.AffectedRefused as error:
        raise pytest.UsageError(f"suite-policy: --suite-affected {ref}: {error}") from error


def _set_up_database(config: pytest.Config, settings: Settings, state: RunState) -> None:
    if not settings.database_env:
        return
    source = settings.database_env[0]
    state.database_source = source
    raw = os.environ.get(source)
    if not raw:
        return
    try:
        import psycopg
    except ImportError as error:
        raise pytest.UsageError(
            f"suite-policy: {source} is set, and a database per process needs psycopg 3: "
            "install pytest-suite-policy[postgres]"
        ) from error

    if not settings.migrate:
        raise pytest.UsageError(
            f"suite-policy: {source} is set, so tests get a database, and its schema must come "
            "from the product's migrations (README: The database). Set suite_migrate to the "
            "migration command, for example `suite_migrate = alembic upgrade head`; a product with "
            "no migrations at all writes `suite_migrate = none`, and the report says so."
        )
    base = database.DatabaseUrl(raw)
    state.base_url = base
    try:
        _create_database(config, settings, state, base)
    except (
        psycopg.Error,
        database.DatabaseNameTaken,
        database.ForeignServer,
        database.MigrationFailed,
        ValueError,
    ) as error:
        state.exits.close()
        raise pytest.UsageError(
            f"suite-policy: cannot prepare a test database from {source} ({base.redacted}): {error}"
        ) from error


def _create_database(
    config: pytest.Config, settings: Settings, state: RunState, base: database.DatabaseUrl
) -> None:
    workerinput = getattr(config, "workerinput", {})
    if state.role in ("controller", "single"):
        if settings.stack_server:
            # Before anything is created or dropped: a server that is not ours is left untouched.
            expected = database.expected_stack(os.environ, config.rootpath)
            database.require_stack(database.named_stack(base), expected, base.redacted)
            state.stack = expected
        state.stale_dropped = database.drop_stale_databases(base, settings.database_stale_hours)
        state.stale_checked = True
        if settings.migrate_command:
            template = _template(config, settings, state, base)
            state.template_url = template
            if state.noise:
                _add_noise(config, template)
        elif state.noise:
            raise database.MigrationFailed(
                "the noisy run adds rows to the migrated template; set suite_migrate"
            )
    elif workerinput.get(TEMPLATE_KEY):
        state.template_url = base.with_name(str(workerinput[TEMPLATE_KEY]))
    if state.role == "controller":
        return

    worker = str(workerinput.get("workerid", "main"))
    own = database.create_own_database(base, state.run, worker, state.template_url)
    state.exits.callback(database.drop_own_database, own)
    if state.noise:
        import psycopg

        with psycopg.connect(own.libpq) as connection:
            state.reference_photo = reference.photograph(connection)
    if settings.database_unicode_probe:
        try:
            database.probe_unicode_lower(own)
        except database.DatabaseLocaleMismatch as error:
            state.exits.close()
            raise pytest.UsageError(str(error)) from error
    state.database_url = own

    originals = {name: os.environ.get(name) for name in settings.database_env}
    state.exits.callback(_restore_environment, originals)
    for name in settings.database_env:
        if name == settings.database_env[0] or originals[name]:
            os.environ[name] = own.raw


def _template(
    config: pytest.Config, settings: Settings, state: RunState, base: database.DatabaseUrl
) -> database.DatabaseUrl:
    """The run's migrated template: a kept one where the product named its sources, else its own.

    The noisy run writes rows into its template, so it always builds one of its own.
    """
    root = str(config.rootpath)
    if not settings.migration_sources or state.noise:
        template = database.build_template(
            base, state.run, settings.migrate_command, settings.database_env, root
        )
        state.exits.callback(database.drop_own_database, template)
        return template
    fingerprint = database.sources_fingerprint(
        config.rootpath, settings.migration_sources, settings.migrate_command
    )
    template, built = database.kept_template(
        base,
        state.run,
        settings.migrate_command,
        settings.database_env,
        root,
        fingerprint,
        fresh=bool(config.getoption("--suite-fresh-template")),
    )
    state.template_kept = "built" if built else "reused"
    state.stale_dropped += database.drop_unused_kept_templates(
        base, template.name, settings.database_stale_hours
    )
    return template


def _add_noise(config: pytest.Config, template: database.DatabaseUrl) -> None:
    caller = config.hook.pytest_suite_reference_noise
    if not caller.get_hookimpls():
        raise database.MigrationFailed(
            "the noisy run needs the product's pytest_suite_reference_noise(database_url) in its "
            "conftest.py: only the product knows plausible rows for its reference tables"
        )
    caller(database_url=template.raw)


def _restore_environment(originals: dict[str, str | None]) -> None:
    for name, value in originals.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: object) -> None:
    """Every worker of one run shares the controller's run id and template (xdist hook)."""
    config: pytest.Config = node.config  # type: ignore[attr-defined]
    state = config.stash[STATE]
    node.workerinput[RUN_KEY] = state.run  # type: ignore[attr-defined]
    if state.template_url is not None:
        node.workerinput[TEMPLATE_KEY] = state.template_url.name  # type: ignore[attr-defined]


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config: pytest.Config) -> None:
    state = config.stash.get(STATE, None)
    if state is not None:
        state.exits.close()


@pytest.fixture(scope="session")
def suite_database_url(pytestconfig: pytest.Config) -> str:
    """The URL of this process's own database, or a skip naming the variable to set."""
    state = pytestconfig.stash[STATE]
    if state.database_url is None:
        pytest.skip(f"no test database: set {state.database_source or 'suite_database_env'}")
    return state.database_url.raw


# --- Kinds, at collection --------------------------------------------------------------------


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    settings = config.stash[SETTINGS]
    state = config.stash[STATE]
    for item in items:
        _classify(item, config.rootpath, settings, state)
    if state.affected is not None:
        _select_affected(config, settings, state, state.affected, items)


def _select_affected(
    config: pytest.Config,
    settings: Settings,
    state: RunState,
    selection: affected.Selection,
    items: list[pytest.Item],
) -> None:
    """Keep the tests the change affects (README: Affected tests); a test of no kind may reach the
    database."""
    no_database = settings.pure_kinds | settings.no_database_kinds
    kept: list[pytest.Item] = []
    deselected: list[pytest.Item] = []
    for item in items:
        path = os.path.relpath(item.path, config.rootpath).replace(os.sep, "/")
        kind = item.stash.get(KIND, "")
        chosen = kept if selection.selects(path, kind not in no_database) else deselected
        chosen.append(item)
    state.affected_counts = (len(items), len(kept))
    workeroutput = getattr(config, "workeroutput", None)
    if workeroutput is not None:
        workeroutput[AFFECTED_KEY] = [len(items), len(kept)]
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = kept


def _directories(item: pytest.Item, root: Path) -> tuple[str, ...]:
    try:
        return item.path.parent.relative_to(root).parts
    except ValueError:
        return ()


def _classify(item: pytest.Item, root: Path, settings: Settings, state: RunState) -> None:
    slow = item.get_closest_marker("slow")
    decision = kinds.classify(
        markers={mark.name for mark in item.iter_markers()},
        fixtures=getattr(item, "fixturenames", ()),
        directories=_directories(item, root),
        slow=dict(slow.kwargs) if slow is not None else None,
        settings=settings,
    )
    if not decision.kind:
        state.unkinded += 1
    item.stash[KIND] = decision.kind
    item.user_properties.append((KIND_PROPERTY, decision.kind))
    item.user_properties.append((LIMIT, decision.limit))
    if decision.problems:
        item.stash[VIOLATION] = "suite-policy: this test " + "; it ".join(decision.problems)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    """Fail before any fixture is set up — and before a skip marker could hide the violation.

    A plain hook rather than a wrapper: the wrappers of other plugins (capture, logging) must get
    to run around it, or their teardown finds nothing to tear down.
    """
    violation = item.stash.get(VIOLATION, None)
    if violation is not None:
        pytest.fail(violation, pytrace=False)


# --- Reports, on the process that sees all of them --------------------------------------------


class Aggregator:
    """Collects every test report on the controller (or the single process) and decides the run.

    Registered as a plugin object so its hooks have the configuration at hand; workers do not get
    one, because their reports reach the controller anyway.
    """

    def __init__(self, config: pytest.Config, settings: Settings, state: RunState) -> None:
        self.config = config
        self.settings = settings
        self.state = state

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        state = self.state
        properties = {str(pair[0]): pair[1] for pair in report.user_properties}
        kind = str(properties.get(KIND_PROPERTY, ""))
        limit = properties.get(LIMIT, 0.0)
        stats = state.stats[kind or "(no kind)"]
        if report.when == "setup":
            stats.setup_seconds += report.duration
        if report.when == "call":
            stats.tests += 1
            stats.call_seconds += report.duration
            stats.slowest.append((report.duration, report.nodeid))
            stats.slowest.sort(reverse=True)
            del stats.slowest[3:]
            footprint = properties.get(FOOTPRINT_PROPERTY)
            if isinstance(footprint, int | float):
                stats.footprint_seconds += float(footprint)
                stats.footprint_tests += 1
            if report.passed and isinstance(limit, int | float) and 0 < limit < report.duration:
                state.overruns.append((report.nodeid, report.duration, float(limit)))
            for name, lines in (
                (migration_check.DEVIATION_PROPERTY, state.migration_deviations),
                (migration_check.SUMMARY_PROPERTY, state.migration_summary),
            ):
                found = properties.get(name)
                if isinstance(found, list):
                    lines.extend(str(line) for line in found)
        skipped = report.skipped and not hasattr(report, "wasxfail")
        if skipped and kind in self.settings.required_kinds:
            state.skipped_required.append((report.nodeid, _skip_reason(report)))

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: object, error: object) -> None:
        """Under xdist the workers collect; every one of them collects the same tests."""
        output = getattr(node, "workeroutput", {})
        counts = output.get(AFFECTED_KEY)
        if counts and self.state.affected_counts is None:
            self.state.affected_counts = (int(counts[0]), int(counts[1]))

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        state = self.state
        failed = bool(state.overruns) or (state.ci and bool(state.skipped_required))
        if failed and session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
        counts = state.affected_counts
        nothing_affected = counts is not None and counts[0] > 0 and counts[1] == 0
        if nothing_affected and session.exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED:
            session.exitstatus = pytest.ExitCode.OK

    def pytest_terminal_summary(self, terminalreporter: pytest.TerminalReporter) -> None:
        terminalreporter.section("suite policy")
        for line in _summary_lines(self.state, self.settings, self.config):
            terminalreporter.write_line(line)


def _skip_reason(report: pytest.TestReport) -> str:
    longrepr = report.longrepr
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        return str(longrepr[2]).removeprefix("Skipped: ")
    return str(longrepr)


def _summary_lines(state: RunState, settings: Settings, config: pytest.Config) -> Iterator[str]:
    yield (
        f"budget factor {settings.budget_factor:g}; network gate "
        f"{'on' if settings.network_gate else 'OFF'}; kind check "
        f"{'on' if settings.kind_check else 'OFF (report only)'}; CI {'yes' if state.ci else 'no'}"
    )
    yield (
        f"hang limit: {settings.hang_factor:g}x the budget, at least {hang.HANG_FLOOR:g}s per phase"
        if hang.available()
        else "hang limit: OFF (no SIGALRM in this process)"
    )
    yield from hermetic.summary_lines(config)
    yield from channels.summary_lines(config)
    yield from migration_check.summary_lines(config)
    yield from _affected_lines(state)
    if state.database_url is not None or (state.role == "controller" and state.stale_checked):
        yield f"database per process from {state.database_source}, run {state.run}"
        if state.stack:
            yield f"database server is this checkout's stack, {state.stack}"
        elif not settings.stack_server:
            yield (
                "DEVIATION: suite_stack_server = false, the database server was not checked to "
                "be this checkout's compose stack"
            )
        if state.template_kept == "reused":
            yield (
                "schema from the migrations, kept template reused: the migration sources have "
                f"not changed since `{settings.migrate_command}` built it"
            )
        elif state.template_url is not None:
            kept = "; kept until the migration sources change" if state.template_kept else ""
            yield f"schema from the migrations, once, via `{settings.migrate_command}`{kept}"
        else:
            yield (
                "DEVIATION: suite_migrate = none, the product declares no migrations; the "
                "databases start empty and committing fixtures are unavailable"
            )
        if state.reference_photo is not None:
            tables = ", ".join(sorted(map(short, state.reference_photo))) or "none"
            yield f"noisy run: reference data checked after every test ({tables})"
    if state.stale_dropped:
        dropped = ", ".join(state.stale_dropped)
        yield f"dropped {len(state.stale_dropped)} stale test databases: {dropped}"
    yield f"{'kind':<16}{'tests':>7}{'call s':>10}{'setup s':>10}  slowest"
    ordered = [kind for kind in settings.kinds if kind in state.stats]
    ordered += [kind for kind in state.stats if kind not in settings.kinds]
    for kind in ordered:
        stats = state.stats[kind]
        slowest = ", ".join(f"{seconds:.2f}s {nodeid}" for seconds, nodeid in stats.slowest[:1])
        yield (
            f"{kind:<16}{stats.tests:>7}{stats.call_seconds:>10.2f}{stats.setup_seconds:>10.2f}"
            f"  {slowest}"
        )
    yield from _footprint_lines(state, ordered)
    if state.unkinded and not settings.kind_check:
        yield f"{state.unkinded} tests have no single kind (kind check is off)"
    if state.overruns:
        yield f"FAILED: {len(state.overruns)} tests over their kind budget:"
        for nodeid, seconds, limit in state.overruns:
            yield f"  {nodeid}: {seconds:.2f}s, budget {limit:.2f}s"
        yield "  mark a test slow(max_seconds=..., reason=...) only when the time is inherent"
    if state.skipped_required:
        verdict = "FAILED" if state.ci else "WARNING"
        yield (
            f"{verdict}: {len(state.skipped_required)} tests of required kinds were skipped, "
            "which means not checked:"
        )
        for nodeid, reason in state.skipped_required[:20]:
            yield f"  {nodeid}: {reason}"


def _affected_lines(state: RunState) -> Iterator[str]:
    selection = state.affected
    if selection is None:
        return
    counts = state.affected_counts
    tests = f"{counts[1]} of {counts[0]} tests selected" if counts else "no tests collected"
    changed = len(selection.changed)
    ignored = f", {selection.ignored} ignored" if selection.ignored else ""
    line = f"affected since {selection.ref}: {tests}; {changed} files changed{ignored}"
    if selection.everything:
        line += f"; the whole suite: {selection.everything}"
    yield line
    if selection.by_name and not selection.everything:
        yield (
            f"  run on any Python change, as they load modules by name (suite_affected_loads "
            f"narrows them): {', '.join(selection.by_name)}"
        )


def _footprint_lines(state: RunState, ordered: list[str]) -> Iterator[str]:
    """The footprint check is a trial; its cost is shown in every run that uses it."""
    used = [kind for kind in ordered if state.stats[kind].footprint_tests]
    if not used:
        return
    total = sum(stats.call_seconds + stats.setup_seconds for stats in state.stats.values())
    spent = sum(state.stats[kind].footprint_seconds for kind in used)
    share = spent / total * 100 if total else 0.0
    per_kind = ", ".join(
        f"{kind} {state.stats[kind].footprint_seconds:.2f}s in "
        f"{state.stats[kind].footprint_tests} tests"
        for kind in used
    )
    verdict = "WARNING: " if share > FOOTPRINT_SHARE_LIMIT else ""
    yield f"{verdict}footprint checks (trial): {spent:.2f}s, {share:.1f}% of test time ({per_kind})"
    if verdict:
        yield f"  over {FOOTPRINT_SHARE_LIMIT:g}%: the footprint checks cost more than they give"
