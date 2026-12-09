# Affected tests (0.9.0)

## Task and why

A product's whole suite can take half an hour (26,924 tests, 31 minutes on the largest backend that installs this
package's rules). While a change is being made, most of those tests cannot fail because of it. Large engineering
organisations run only the tests a change affects while iterating and the whole suite once before merge. This task
gives the package an opt-in option that runs the tests a change affects, falls back to the whole suite whenever it
cannot be sure, and says in the report what it ran and why.

The selection runs inside the product's own test environment, because only there are its packages importable and
its layout known, and this package is already the place that knows the kinds of tests and owns the report.

## What exists, and why the package writes its own

| Tool | How it selects | Why not reused |
|---|---|---|
| pytest-testmon | coverage of the previous runs, kept in a `.testmondata` database | Keeps state between runs and slows every run by tracing; a fresh checkout has no state, so its first run is the whole suite. Does not see non-Python inputs. |
| pytest-picked | test files changed in git | Sees only changed test files: a change to product code selects nothing. |
| pytest-impacted (0.47, beta, NetworkX) | git diff, AST import graph, conftest subtrees | Closest in method. Its defaults go the unsafe way for this package: a changed non-Python file is ignored unless a glob says otherwise, and product code reached by a `conftest.py` counts only with an opt-in flag. Wrapping it would put a beta dependency and a second set of options into every product and still need this package's fallback rules, the migration check and kinds on top. |
| testsift, pytest-selective, pytest-impact | import graph plus heuristics (name references, git co-change history) | Young (testsift 0.1.0) or limited to fixtures (pytest-impact); history-based heuristics are not stateless in the sense needed here. |
| grimp (under import-linter) | a fast import graph of one installed package | Builds the graph of importable packages, not of a test tree that is often not a package, nor of strings naming modules; and the package's only runtime dependency is pytest. |

Decision: write it, on the standard library's `ast`, with no new dependency. The selection is stateless: every
run reads git and the working tree and builds the graph again (about two seconds per thousand files). What makes it
worth having over pytest-impacted is the direction of every default: when the graph cannot see a dependency, the
run is the whole suite and the report names the file that caused it.

## Contract

Command-line option: `--suite-affected REF`. Without it nothing changes. With it, the tests collected are reduced
to those the files changed between `REF` and the working tree affect: `git diff REF` (committed, staged and
unstaged changes, deletions included, renames as a deletion and an addition) and the untracked files git does not
ignore. A ref git does not know, a rootdir outside a git work tree, or a missing `git` refuses the run.

Settings (`[tool.pytest.ini_options]`):

- `suite_affected_ignore` — patterns of files whose change no test depends on (documentation, the frontend).
- `suite_affected_map` — lines `pattern = path [path …]`: a changed file that matches counts as a change to each
  path; a directory counts as a change to every Python file under it. For non-Python files code reads at run time.
- `suite_affected_loads` — lines `file = path [path …]`: the modules a file loads by a name the selection cannot
  read (see S4) are those under the paths.

Patterns are `fnmatch` patterns on the path relative to the rootdir (`*` crosses folders).

Modules: `src/suite_policy/affected.py` holds the whole decision and imports only the standard library, so it can
be run against a product without loading the plugin; `plugin.py` reads the option, applies the decision after kinds
are assigned, and prints the report line; `settings.py` declares the settings.

## Rules

S1. **A changed test file** is selected.

S2. **A test module that imports a changed module**, directly or through other modules, is selected. An import is
`import a.b`, `from a import b` (`a`, `a/__init__.py` on the way, and `a/b.py` when it is a module), relative
imports, and a string constant that names a project module (`"app.jobs.reconcile"`, `"app.jobs:main"`), which covers
`mock.patch` targets, `import_module` of a constant and `python -m` in a subprocess. Names resolve against the
rootdir, `src/`, pytest's `pythonpath` and the folder pytest puts on `sys.path` for a test file outside a package;
an absolute import that resolves under none of them but whose dotted name ends a project module's name is taken to
mean each such module.

S3. **A changed or affected `conftest.py`** selects every test in its folder and below. A `conftest.py` is affected
when it imports a changed module, as in S2. One at the rootdir selects everything, and the report says so.

S4. **Loads the graph cannot read.** A call to `import_module`, `__import__`, `run_module`, `run_path`,
`spec_from_file_location`, `walk_packages`, `iter_modules`, `entry_points` or `iter_entry_points` whose name is not
a string constant, a module-level string constant, or a loop over a module-level tuple of string constants; a
`walk_packages`/`iter_modules` over `pkg.__path__` of a project package counts as importing every module under it.
Code that reads the source as data (`ast.parse`, `grimp`, `importlinter`, a `*.py` glob) and code that starts
Python by `sys.executable` count too. Such a file is affected by every Python change unless `suite_affected_loads`
names what it loads; one outside the top folders that hold tests only by a change outside them (added during
measurement: a migration runner in a library's own code made every test-only commit look like a schema change).

S5. **Whole-suite fallbacks**, each naming the file:
- a change to the project's configuration or lock file: `pyproject.toml`, `setup.cfg`, `setup.py`, `tox.ini`,
  `pytest.ini`, the ini file pytest read, `uv.lock`, `poetry.lock`, `Pipfile`, `Pipfile.lock`, `requirements*.txt`,
  `constraints*.txt`, `.python-version` at the rootdir — whatever `suite_affected_ignore` says;
- a change to a non-Python file that neither `suite_affected_ignore` nor `suite_affected_map` covers and that is not
  part of the migration environment;
- a changed Python file that no test, `conftest.py` or migration environment reaches (a script, or code loaded in a
  way S4 does not see), unless ignored or mapped;
- a `conftest.py` at the rootdir that changed or is affected;
- a module of a pytest plugin the project loads (its own `pytest11` entry points, or `-p`) that changed or is
  affected (added during measurement: this package's own suite reaches its code only through its entry points);
- a changed Python file outside the rootdir.

S6. **The migration check** (the tests collected from the Alembic configuration file) is selected when the
configuration file, any file under its `script_location` (revisions, `env.py`, templates), or a module the
revisions or `env.py` import changes, and when a file in `suite_migration_sources` changes.

S7. **The schema.** A change to a revision, to a module a revision imports, to the Alembic configuration or to a
file of `suite_migration_sources` changes the schema every database test runs on, so it also selects every test of
a kind that reaches the database (any kind outside `suite_pure_kinds` and `suite_no_database_kinds`, and a test of
no kind). A module holding the configuration file's name as a string (a support module that builds the template,
say) depends on the migration environment.

S8. **The report** gains a line: `affected since REF: N of M tests selected`, the number of changed files, and the
fallback reason when there is one; when S4 files were affected only because they load by name, a second line
names them. A run where nothing is affected passes with that line instead of pytest's "no tests ran".

S9. **xdist.** Every process decides for itself from the same working tree; the controller prints the line from
the numbers the workers send back.

## Acceptance criteria (planted cases in `tests/test_affected.py`)

1. Without the option the run is unchanged.
2. A changed module selects the test that imports it through another module and deselects the rest.
3. A changed test file selects only itself.
4. A changed `conftest.py` in a subfolder selects its subtree only; a module it imports does the same.
5. A changed root `conftest.py` runs everything and the report names it.
6. A changed unmapped non-Python file runs everything and the report names it; ignored, it selects nothing; mapped,
   it selects what the map names.
7. `pyproject.toml` changed runs everything even when an ignore pattern matches it.
8. An untracked new module and an uncommitted change are seen.
9. A deleted module selects the tests that import it.
10. A computed `import_module` makes its file affected by any Python change; `suite_affected_loads` narrows it; a
    module-level constant and a string naming a module are read as imports.
11. A changed Python file nothing reaches runs everything.
12. Nothing affected: the run passes and the report says 0 of M.
13. An unknown ref refuses the run.
14. The migration check is selected by a revision change and not by an unrelated one; a revision change selects
    database tests and leaves unit tests out.
15. Under `-n 2` the same selection and one report line.

## Out of scope

Raising the version pin in products; TypeScript; who runs the option and when.

## Result

Measured on 2026-12-08 and 2026-12-09, read-only, in throwaway clones with their own databases; nothing was committed
to a product. For each commit, oldest first, the whole suite ran at that commit, then the selection against the
commit's parent. A test "missed" is one that fails in the whole run, passed in the parent's whole run, and was not
selected. The counts below are recomputed with the final code; the selected run times were taken with the code of
the day, which selected somewhat more, so the time ratios are an upper bound. The machine was shared and heavily
loaded during the runs, which shows in the timing tests.

| Product | Commits | Tests per run | Selected | Time, selected of whole | Whole suite | Missed |
|---|---|---|---|---|---|---|
| entryway | 30 | about 150 | 1,029 of 4,514 (23%) | 749 s of 914 s (82%) | 0 commits | 3, none caused by an import |
| tenantry | 30 | about 100 | 2,197 of 3,006 (73%) | 747 s of 706 s (106%) | 0 commits | 0 |
| family-budget backend | 2 (a whole run takes 30–45 minutes) | 28,757 | 17,004 of 57,514 (30%) | 2,635 s of 4,358 s (60%) | 0 commits | 2, both timing tests |

The declarations each product needed:

- entryway and tenantry: `suite_affected_ignore` for documentation and repository metadata (`*.md`, `docs/*`,
  `plan.json`, `typings/*`, `LICENSE`, `NOTICE`, `Makefile`, `.gitleaks.toml`, `.github/*`).
- family-budget: `suite_affected_ignore = .claude/*` and `suite_affected_map` sending documentation, specifications,
  `web/*` and `scripts/*.sh` to `tests/nfr`, `deploy/*` to `tests/nfr` and `tests/acceptance/delivery`, and
  `services/*` to the relay and gateway acceptance tests. Without the map every one of these files runs the whole
  suite, which is the safe answer and the reason the map exists.

What the numbers say:

- The misses are not dependencies the graph failed to see. In entryway two are parametrisations of an index drift
  test that pass and fail across unrelated commits, and the third depends on the order xdist runs tests in (an
  `import_module("scripts.migration_rows")` fails with `No module named 'scripts'` only in some orders). In
  family-budget both are timing tests in `tests/nfr` that failed in the whole run of a one-line change to
  `app/delivery/wallet_connections.py`; dozens of their neighbours failed the same way on the loaded machine.
- On the large suite the selection pays: a third of the tests and about 60% of the time on ordinary commits. The
  time falls less than the count because database setup, collection and the slowest tests stay in.
- On small suites it does not pay. tenantry's core is its schema, so most changes reach most tests, and a run of a
  hundred tests is dominated by fixed costs; the selected run took longer than the whole one.
- family-budget has 96 files that load modules by name. They make `tests/acceptance/delivery` run on every change
  to product code. Declaring what they load with `suite_affected_loads` is the next thing that would shrink its
  selection.
- Building the graph took about 4 seconds on family-budget's 1,918 files.

Found while measuring, and fixed in this branch: a product module that runs `sys.executable` (tenantry's
`src/tenantry/migrations.py`) made every test-only change select the database tests. Loaders in product code now
count only when product code changed.
