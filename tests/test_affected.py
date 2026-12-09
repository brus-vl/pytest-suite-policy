"""--suite-affected runs the tests a change affects, and the whole suite when it cannot tell.

Each test builds a small project in a git repository, commits it, changes something, and checks what
runs. The decision itself is tested directly where an inner suite would only repeat it.
"""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest

from suite_policy.affected import Project, Rules, Selection, decide

pytestmark = pytest.mark.integration

INI = """
[pytest]
strict = true
suite_env_prefixes = none
suite_migrate = none
pythonpath = .
"""

UNIT = "import pytest\n\npytestmark = pytest.mark.unit\n\n"

PROJECT = {
    "app/__init__.py": "",
    "app/money.py": "def add(a, b):\n    return a + b\n",
    "app/report.py": "from app.money import add\n\n\ndef total(values):\n    return sum(values)\n",
    "app/clock.py": "def now():\n    return 0\n",
    "tests/test_money.py": UNIT + "from app.money import add\n\n\ndef test_add():\n"
    "    assert add(1, 2) == 3\n",
    "tests/test_report.py": UNIT + "from app.report import total\n\n\ndef test_total():\n"
    "    assert total([1, 2]) == 3\n",
    "tests/test_clock.py": UNIT + "from app.clock import now\n\n\ndef test_now():\n"
    "    assert now() == 0\n",
    "tests/sub/conftest.py": "import pytest\n\n\n@pytest.fixture\ndef answer():\n    return 42\n",
    "tests/sub/test_in_sub.py": UNIT + "def test_answer(answer):\n    assert answer == 42\n",
}


def git(path: Path, *arguments: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Suite",
            "-c",
            "user.email=suite@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *arguments,
        ],
        cwd=path,
        check=True,
        capture_output=True,
    )


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))


def commit(root: Path, files: dict[str, str] | None = None) -> None:
    if files:
        write(root, files)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "state")


@pytest.fixture
def project(suite: pytest.Pytester) -> pytest.Pytester:
    """A committed project of four tests: money, report (which imports money), clock, and one in a
    folder with a conftest.py of its own."""
    suite.makeini(INI)
    git(suite.path, "init", "-q")
    write(suite.path, PROJECT)
    # What pytester itself leaves in the folder is not part of the project.
    (suite.path / ".gitignore").write_text(
        "__pycache__/\n.pytest_cache/\nrunpytest-*\nstdout\nstderr\n"
    )
    commit(suite.path)
    return suite


def affected_line(result: pytest.RunResult) -> list[str]:
    return [line for line in result.outlines if "affected since" in line]


# --- Without the option ----------------------------------------------------------------------


def test_without_the_option_the_whole_suite_runs_and_nothing_is_said(
    project: pytest.Pytester,
) -> None:
    write(project.path, {"app/money.py": "def add(a, b):\n    return b + a\n"})
    result = project.runpytest()
    result.assert_outcomes(passed=4)
    assert affected_line(result) == []


# --- What counts as affected -----------------------------------------------------------------


def test_a_changed_module_selects_the_tests_that_import_it_directly_or_through_others(
    project: pytest.Pytester,
) -> None:
    write(project.path, {"app/money.py": "def add(a, b):\n    return b + a\n"})
    result = project.runpytest("--suite-affected", "HEAD", "-v")
    result.assert_outcomes(passed=2, deselected=2)
    result.stdout.fnmatch_lines(["*test_money.py::test_add PASSED*", "*test_report.py::*PASSED*"])
    result.stdout.fnmatch_lines(["*affected since HEAD: 2 of 4 tests selected; 1 files changed*"])


def test_a_change_that_breaks_a_test_far_away_is_caught(project: pytest.Pytester) -> None:
    write(project.path, {"app/money.py": "def add(a, b):\n    return a - b\n"})
    result = project.runpytest("--suite-affected", "HEAD")
    result.assert_outcomes(passed=1, failed=1, deselected=2)


def test_a_committed_change_is_seen_against_an_older_ref(project: pytest.Pytester) -> None:
    commit(project.path, {"app/clock.py": "def now():\n    return 0  # midnight\n"})
    result = project.runpytest("--suite-affected", "HEAD~1")
    result.assert_outcomes(passed=1, deselected=3)


def test_a_changed_test_file_selects_itself(project: pytest.Pytester) -> None:
    write(
        project.path,
        {
            "tests/test_clock.py": PROJECT["tests/test_clock.py"]
            + "\n\ndef test_more():\n    pass\n"
        },
    )
    result = project.runpytest("--suite-affected", "HEAD")
    result.assert_outcomes(passed=2, deselected=3)


def test_an_untracked_test_file_is_seen(project: pytest.Pytester) -> None:
    write(project.path, {"tests/test_new.py": UNIT + "def test_new():\n    pass\n"})
    result = project.runpytest("--suite-affected", "HEAD")
    result.assert_outcomes(passed=1, deselected=4)


def test_a_changed_conftest_selects_its_folder_and_nothing_else(
    project: pytest.Pytester,
) -> None:
    write(project.path, {"tests/sub/conftest.py": PROJECT["tests/sub/conftest.py"] + "\n# note\n"})
    result = project.runpytest("--suite-affected", "HEAD", "-v")
    result.assert_outcomes(passed=1, deselected=3)
    result.stdout.fnmatch_lines(["*tests/sub/test_in_sub.py::test_answer PASSED*"])


def test_a_conftest_that_imports_a_changed_module_selects_its_folder(
    project: pytest.Pytester,
) -> None:
    commit(
        project.path,
        {"tests/sub/conftest.py": "import app.clock\n" + PROJECT["tests/sub/conftest.py"]},
    )
    write(project.path, {"app/clock.py": "def now():\n    return 1 - 1\n"})
    result = project.runpytest("--suite-affected", "HEAD")
    result.assert_outcomes(passed=2, deselected=2)


def test_a_root_conftest_runs_everything_and_the_report_says_why(
    project: pytest.Pytester,
) -> None:
    write(project.path, {"conftest.py": "# the root\n"})
    result = project.runpytest("--suite-affected", "HEAD")
    result.assert_outcomes(passed=4)
    result.stdout.fnmatch_lines(
        ["*affected since HEAD: 4 of 4 tests selected*the whole suite: conftest.py at the rootdir*"]
    )


def test_a_root_conftest_that_imports_a_changed_module_runs_everything(
    project: pytest.Pytester,
) -> None:
    commit(project.path, {"conftest.py": "import app.clock\n"})
    write(project.path, {"app/clock.py": "def now():\n    return 1 - 1\n"})
    result = project.runpytest("--suite-affected", "HEAD")
    result.assert_outcomes(passed=4)
    result.stdout.fnmatch_lines(["*the whole suite: conftest.py at the rootdir imports*"])


# --- Fallbacks -------------------------------------------------------------------------------


def test_an_unmapped_non_python_file_runs_everything_and_is_named(
    project: pytest.Pytester,
) -> None:
    commit(project.path, {"data/rates.csv": "usd,1\n"})
    write(project.path, {"data/rates.csv": "usd,2\n"})
    result = project.runpytest("--suite-affected", "HEAD")
    result.assert_outcomes(passed=4)
    result.stdout.fnmatch_lines(
        ["*the whole suite: data/rates.csv is not Python, and neither suite_affected_map nor*"]
    )


def test_an_ignored_file_affects_nothing_and_the_run_passes(project: pytest.Pytester) -> None:
    commit(project.path, {"docs/guide.md": "# Guide\n"})
    project.makeini(INI + "suite_affected_ignore = docs/*\n")
    git(project.path, "add", "-A")
    git(project.path, "commit", "-q", "-m", "ignore docs")
    write(project.path, {"docs/guide.md": "# The guide\n"})
    result = project.runpytest("--suite-affected", "HEAD")
    assert result.ret == pytest.ExitCode.OK
    result.assert_outcomes(deselected=4)
    result.stdout.fnmatch_lines(
        ["*affected since HEAD: 0 of 4 tests selected; 1 files changed, 1 ignored*"]
    )


def test_a_mapped_file_selects_what_the_map_names(project: pytest.Pytester) -> None:
    commit(project.path, {"data/rates.csv": "usd,1\n"})
    project.makeini(INI + "suite_affected_map = data/*.csv = app/money.py\n")
    git(project.path, "add", "-A")
    git(project.path, "commit", "-q", "-m", "map rates")
    write(project.path, {"data/rates.csv": "usd,2\n"})
    result = project.runpytest("--suite-affected", "HEAD")
    result.assert_outcomes(passed=2, deselected=2)


def test_the_project_configuration_runs_everything_whatever_is_ignored(
    project: pytest.Pytester,
) -> None:
    project.makeini(INI + "suite_affected_ignore = *\n")
    commit(project.path, {"pyproject.toml": "[project]\nname = 'x'\n"})
    write(project.path, {"pyproject.toml": "[project]\nname = 'y'\n"})
    result = project.runpytest("--suite-affected", "HEAD")
    result.assert_outcomes(passed=4)
    result.stdout.fnmatch_lines(
        ["*the whole suite: pyproject.toml is the project's configuration*"]
    )


def test_the_ini_file_pytest_read_runs_everything(project: pytest.Pytester) -> None:
    project.makeini(INI + "suite_budgets = unit=0.5\n")
    result = project.runpytest("--suite-affected", "HEAD")
    result.assert_outcomes(passed=4)
    result.stdout.fnmatch_lines(["*the whole suite: tox.ini is the project's configuration*"])


def test_python_that_nothing_reaches_runs_everything(project: pytest.Pytester) -> None:
    commit(project.path, {"scripts/tool.py": "print('tool')\n"})
    write(project.path, {"scripts/tool.py": "print('the tool')\n"})
    result = project.runpytest("--suite-affected", "HEAD")
    result.assert_outcomes(passed=4)
    result.stdout.fnmatch_lines(
        ["*the whole suite: scripts/tool.py is Python that no test, conftest.py or migration*"]
    )


def test_an_unknown_ref_refuses_the_run(project: pytest.Pytester) -> None:
    result = project.runpytest("--suite-affected", "no-such-branch")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*--suite-affected no-such-branch: git knows no commit*"])


def test_a_folder_outside_git_refuses_the_run(suite: pytest.Pytester) -> None:
    suite.makeini(INI)
    suite.makepyfile(test_one=UNIT + "def test_one():\n    pass\n")
    result = suite.runpytest("--suite-affected", "HEAD")
    assert result.ret == pytest.ExitCode.USAGE_ERROR


@pytest.mark.parametrize(
    "setting",
    [
        "suite_affected_map = templates/* = app/rendering.py",
        "suite_affected_map = templates/* = test/render",
        "suite_affected_loads = tests/test_money.py = app/plugin",
    ],
    ids=["a file that is not there", "a folder that is not there", "a loads target"],
)
def test_a_path_in_a_setting_that_names_no_python_refuses_the_run(
    project: pytest.Pytester, setting: str
) -> None:
    project.makeini(INI + f"{setting}\n")
    commit(project.path, {"templates/a.html": "<p>a</p>\n"})
    write(project.path, {"templates/a.html": "<p>b</p>\n"})
    result = project.runpytest("--suite-affected", "HEAD")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        ["*neither a Python file of the project nor a folder that holds one*"]
    )


# --- Loads by name ---------------------------------------------------------------------------

REGISTRY = (
    UNIT
    + """\
import importlib
import os


def test_loads():
    for name in os.environ.get("REGISTRY_MODULES", "").split():
        importlib.import_module(name)
"""
)


def test_a_computed_import_makes_its_file_run_on_any_python_change(
    project: pytest.Pytester,
) -> None:
    commit(project.path, {"tests/test_registry.py": REGISTRY})
    write(project.path, {"app/clock.py": "def now():\n    return 1 - 1\n"})
    result = project.runpytest("--suite-affected", "HEAD")
    result.assert_outcomes(passed=2, deselected=3)
    result.stdout.fnmatch_lines(
        [
            "*run on any Python change, as they load modules by name*"
            "tests/test_registry.py (line 11: import_module()*"
        ]
    )


def test_a_declaration_of_what_a_file_loads_narrows_it(project: pytest.Pytester) -> None:
    project.makeini(INI + "suite_affected_loads = tests/test_registry.py = app/money.py\n")
    commit(project.path, {"tests/test_registry.py": REGISTRY})
    write(project.path, {"app/clock.py": "def now():\n    return 1 - 1\n"})
    result = project.runpytest("--suite-affected", "HEAD")
    result.assert_outcomes(passed=1, deselected=4)
    write(project.path, {"app/money.py": "def add(a, b):\n    return b + a\n"})
    result = project.runpytest("--suite-affected", "HEAD")
    result.assert_outcomes(passed=4, deselected=1)


# --- The decision, directly ------------------------------------------------------------------


def decided(
    root: Path, files: dict[str, str], change: dict[str, str], rules: Rules | None = None
) -> Selection:
    git(root, "init", "-q")
    commit(root, files)
    write(root, change)
    return decide(root, "HEAD", rules or Rules())


def test_a_module_level_constant_and_a_string_naming_a_module_are_imports(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/clock.py": "",
        "app/money.py": "",
        "app/jobs.py": "",
        "tests/test_constant.py": 'import importlib\nMODULE = "app.clock"\n\n'
        "def test_it():\n    importlib.import_module(MODULE)\n",
        "tests/test_loop.py": 'import importlib\nMODULES = ("app.money",)\n\n'
        "def test_it():\n    for name in MODULES:\n        importlib.import_module(name)\n",
        "tests/test_patch.py": "from unittest import mock\n\ndef test_it():\n"
        '    mock.patch("app.jobs.run")\n',
    }
    selection = decided(tmp_path, files, {"app/clock.py": "x = 1\n"})
    assert not selection.everything
    assert "tests/test_constant.py" in selection.files
    assert {"tests/test_loop.py", "tests/test_patch.py"}.isdisjoint(selection.files)
    assert selection.by_name == ()
    files_after = Project(tmp_path, list(files), Rules()).select("HEAD", ["app/jobs.py"])
    assert "tests/test_patch.py" in files_after.files
    assert "tests/test_constant.py" not in files_after.files


def test_a_loader_in_product_code_is_not_affected_by_a_change_of_test_code(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/runner.py": "import sys\n\nPYTHON = sys.executable\n",
        "app/clock.py": "",
        "tests/test_runner.py": "import app.runner\n",
        "tests/test_clock.py": "import app.clock\n",
        "tests/test_walk.py": "from pathlib import Path\n\nFILES = Path('app').rglob('*.py')\n",
    }
    selection = decided(tmp_path, files, {"tests/test_clock.py": "import app.clock  # now\n"})
    assert "tests/test_runner.py" not in selection.files
    assert {"tests/test_clock.py", "tests/test_walk.py"} <= selection.files
    product = Project(tmp_path, list(files), Rules()).select("HEAD", ["app/clock.py"])
    assert {"tests/test_runner.py", "tests/test_walk.py", "tests/test_clock.py"} <= product.files


def test_a_deleted_module_selects_the_tests_that_import_it(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/legacy.py": "",
        "tests/test_legacy.py": "from app import legacy\n",
        "tests/test_other.py": "import os\n",
    }
    git(tmp_path, "init", "-q")
    commit(tmp_path, files)
    (tmp_path / "app/legacy.py").unlink()
    selection = decide(tmp_path, "HEAD", Rules())
    assert not selection.everything
    assert selection.selects("tests/test_legacy.py", reaches_database=False)
    assert not selection.selects("tests/test_other.py", reaches_database=False)


def test_a_relative_import_and_a_walk_of_a_package_are_followed(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/plugins/__init__.py": "",
        "app/plugins/fx.py": "",
        "app/core.py": "from .plugins import fx\n",
        "tests/test_core.py": "import app.core\n",
        "tests/test_walk.py": "import pkgutil\nimport importlib\nimport app.plugins as plugins\n\n"
        "def test_it():\n    for one in pkgutil.walk_packages(plugins.__path__):\n"
        "        importlib.import_module(one.name)\n",
    }
    selection = decided(tmp_path, files, {"app/plugins/fx.py": "x = 1\n"})
    assert {"tests/test_core.py", "tests/test_walk.py"} <= selection.files
    assert selection.by_name == ()


def test_a_module_named_in_one_word_to_a_loading_call_or_pytest_plugins_is_an_import(
    tmp_path: Path,
) -> None:
    files = {
        "fixtures_db.py": "",
        "settings.py": "",
        "app/__init__.py": "",
        "app/load.py": "import importlib\n\nSETTINGS = importlib.import_module('settings')\n",
        "tests/a/conftest.py": "pytest_plugins = ['fixtures_db']\n",
        "tests/a/test_a.py": "def test_a(db):\n    pass\n",
        "tests/test_load.py": "import app.load\n",
        "tests/test_lost.py": "import importlib\n\nimportlib.import_module('nowhere_at_all')\n",
        "tests/test_other.py": "import os\n",
    }
    plugins = decided(tmp_path, files, {"fixtures_db.py": "x = 1\n"})
    assert not plugins.everything
    assert plugins.selects("tests/a/test_a.py", reaches_database=False)
    assert not plugins.selects("tests/test_load.py", reaches_database=False)
    settings = Project(tmp_path, list(files), Rules()).select("HEAD", ["settings.py"])
    assert "tests/test_load.py" in settings.files
    # A name neither in the project nor installed is loaded in a way the selection cannot see.
    assert "tests/test_lost.py" in settings.files
    assert "tests/test_other.py" not in settings.files
    assert settings.by_name == (
        "tests/test_lost.py (line 3: loads 'nowhere_at_all', neither in the project nor installed)",
    )


def test_a_file_named_by_a_constant_is_an_import(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/plugins/__init__.py": "",
        "app/plugins/fx.py": "",
        "app/other.py": "",
        "scripts/gate.py": "print('gate')\n",
        "tests/test_fx.py": "from importlib.util import spec_from_file_location\n\n"
        "SPEC = spec_from_file_location('fx', 'app/plugins/fx.py')\n",
        "tests/test_gate.py": "from pathlib import Path\n\n"
        "SCRIPT = Path(__file__).parents[1] / 'scripts' / 'gate.py'\n",
        "tests/test_other.py": "import app.other\n",
    }
    selection = decided(tmp_path, files, {"app/plugins/fx.py": "x = 1\n"})
    assert "tests/test_fx.py" in selection.files
    assert "tests/test_other.py" not in selection.files
    assert selection.by_name == ()
    gate = Project(tmp_path, list(files), Rules()).select("HEAD", ["scripts/gate.py"])
    assert not gate.everything
    assert "tests/test_gate.py" in gate.files
    assert "tests/test_fx.py" not in gate.files


def test_a_mapped_python_file_nothing_imports_selects_what_the_map_names(tmp_path: Path) -> None:
    files = {
        "scripts/host/env.py": "",
        "tests/test_host.py": "import os\n",
        "tests/test_other.py": "import os\n",
    }
    rules = Rules(mapping=(("scripts/host/*", ("tests/test_host.py",)),))
    selection = decided(tmp_path, files, {"scripts/host/env.py": "x = 1\n"}, rules)
    assert not selection.everything
    assert selection.files == frozenset({"scripts/host/env.py", "tests/test_host.py"})


def test_a_map_target_deleted_by_the_change_itself_is_still_a_target(tmp_path: Path) -> None:
    files = {
        "templates/a.html": "<p>a</p>\n",
        "tests/test_render.py": "import os\n",
        "tests/test_other.py": "import os\n",
    }
    git(tmp_path, "init", "-q")
    commit(tmp_path, files)
    (tmp_path / "tests/test_render.py").unlink()
    write(tmp_path, {"templates/a.html": "<p>b</p>\n"})
    rules = Rules(mapping=(("templates/*", ("tests/test_render.py",)),))
    selection = decide(tmp_path, "HEAD", rules)
    assert not selection.everything
    assert not selection.selects("tests/test_other.py", reaches_database=False)


def test_the_init_of_a_test_package_is_a_dependency_of_its_tests(tmp_path: Path) -> None:
    files = {
        "tests/__init__.py": "",
        "tests/unit/__init__.py": "VALUE = 1\n",
        "tests/unit/test_x.py": "def test_x():\n    pass\n",
        "tests/unit/test_y.py": "from tests.unit import VALUE\n",
        "tests/other/__init__.py": "",
        "tests/other/test_z.py": "def test_z():\n    pass\n",
    }
    selection = decided(tmp_path, files, {"tests/unit/__init__.py": "VALUE = 2\n"})
    assert {"tests/unit/test_x.py", "tests/unit/test_y.py"} <= selection.files
    assert "tests/other/test_z.py" not in selection.files


def test_a_loader_makes_no_file_nothing_imports_a_file_some_test_runs(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/celery_app.py": "def autodiscover(packages):\n    pass\n\nautodiscover(['app'])\n",
        "app/tasks.py": "",
        "app/loading/__init__.py": "",
        "app/loading/registry.py": "from importlib.util import module_from_spec\n"
        "from importlib.util import spec_from_file_location\n"
        "\n\ndef discover(folder):\n    for path in folder.glob('*.py'):\n"
        "        module_from_spec(spec_from_file_location(path.stem, path))\n",
        "app/loading/plugins/fx.py": "",
        "tests/test_tasks.py": "import app.celery_app\n",
        "tests/test_registry.py": "from pathlib import Path\n"
        "from app.loading.registry import discover\n\n"
        "def test_it():\n    discover(Path(__file__).parent / 'plugins')\n",
        "tests/plugins/fake_plugin.py": "",
        "tests/test_arch.py": "import ast\nfrom pathlib import Path\n\n"
        "TREES = [ast.parse(p.read_text()) for p in Path('app').iterdir()]\n",
    }
    # A test reading every source as data does not run a framework's discovery of app/tasks.py.
    tasks = decided(tmp_path, files, {"app/tasks.py": "x = 1\n"})
    assert tasks.everything.startswith("app/tasks.py is Python that no test")
    # Which files the product's loader runs is unknown, its own folder's or the tests' data.
    project = Project(tmp_path, list(files), Rules())
    for changed in ("tests/plugins/fake_plugin.py", "app/loading/plugins/fx.py"):
        selection = project.select("HEAD", [changed])
        assert selection.everything.startswith(f"{changed} is Python that no test")
    # Said in suite_affected_loads, it is an import of the loader.
    rules = Rules(loads=(("app/loading/registry.py", ("app/loading/plugins", "tests/plugins")),))
    declared = Project(tmp_path, list(files), rules)
    for changed in ("tests/plugins/fake_plugin.py", "app/loading/plugins/fx.py"):
        selection = declared.select("HEAD", [changed])
        assert not selection.everything
        assert "tests/test_registry.py" in selection.files
        assert "tests/test_tasks.py" not in selection.files


def test_python_outside_the_rootdir_runs_everything(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    commit(tmp_path, {"shared/money.py": "", "backend/tests/test_one.py": "import os\n"})
    write(tmp_path, {"shared/money.py": "x = 1\n"})
    selection = decide(tmp_path / "backend", "HEAD", Rules())
    assert selection.everything.startswith("../shared/money.py is Python outside the rootdir")
    ignored = decide(tmp_path / "backend", "HEAD", Rules(ignore=("../shared/*",)))
    assert not ignored.everything
    assert ignored.files == frozenset()


def test_a_plugin_of_the_project_runs_everything(tmp_path: Path) -> None:
    files = {
        "pyproject.toml": '[project]\nname = "x"\n\n'
        '[project.entry-points.pytest11]\nx = "app.plug"\n',
        "app/__init__.py": "",
        "app/plug.py": "from app import rules\n",
        "app/rules.py": "",
        "app/other.py": "",
        "tests/test_rules.py": "import app.rules\n",
        "tests/test_other.py": "import app.other\n",
    }
    selection = decided(tmp_path, files, {"app/rules.py": "x = 1\n"})
    assert selection.everything.startswith("app/plug.py is part of a pytest plugin")
    named = Project(tmp_path, list(files), Rules(plugins=("app.other",))).select(
        "HEAD", ["app/other.py"]
    )
    assert named.everything.startswith("app/other.py is part of a pytest plugin")


# --- The migration environment ---------------------------------------------------------------

MIGRATIONS = {
    "alembic.ini": "[alembic]\nscript_location = %(here)s/migrations\n",
    "migrations/env.py": "from app import models\n",
    "migrations/versions/0001_first.py": "from app import seeds\n",
    "app/__init__.py": "",
    "app/models.py": "",
    "app/seeds.py": "",
    "app/clock.py": "",
    "tests/test_clock.py": "import app.clock\n",
    "tests/support.py": 'ALEMBIC_INI = "alembic.ini"\n',
    "tests/test_schema.py": "import support\n",
    "tests/test_copy.py": 'from pathlib import Path\n\nHOST = Path("..") / "migrations"\n',
}


@pytest.mark.parametrize(
    ("changed", "check", "schema"),
    [
        ("migrations/versions/0001_first.py", True, True),
        ("app/seeds.py", True, True),
        ("migrations/env.py", True, True),
        ("app/models.py", True, False),
        ("app/clock.py", False, False),
    ],
)
def test_the_migration_check_runs_when_the_migrations_change(
    tmp_path: Path, changed: str, check: bool, schema: bool
) -> None:
    selection = decided(tmp_path, MIGRATIONS, {changed: "# changed\n"})
    assert not selection.everything
    assert selection.migration_check is check
    assert selection.schema is schema
    assert selection.selects("alembic.ini", reaches_database=True) is check
    # Code naming the environment depends on all of it: support code, a test that copies it.
    assert ("tests/test_schema.py" in selection.files) is check
    assert ("tests/test_copy.py" in selection.files) is check
    assert selection.selects("tests/test_clock.py", reaches_database=False) is (
        changed == "app/clock.py"
    )


def test_migration_sources_change_the_schema(tmp_path: Path) -> None:
    files = {"schema/base.sql": "create table t ();\n", "tests/test_unit.py": "import os\n"}
    selection = decided(
        tmp_path,
        files,
        {"schema/base.sql": "create table u ();\n"},
        Rules(migration_sources=("schema",)),
    )
    assert not selection.everything
    assert selection.schema
    assert selection.selects("tests/test_unit.py", reaches_database=True)
    assert not selection.selects("tests/test_unit.py", reaches_database=False)


@pytest.mark.parametrize(
    "command", ["python scripts/migrate.py", "uv run python -m scripts.migrate"], ids=["file", "-m"]
)
def test_a_module_the_migration_command_runs_changes_the_schema(
    tmp_path: Path, command: str
) -> None:
    files = {
        "app/__init__.py": "",
        "app/models.py": "",
        "app/clock.py": "",
        "scripts/migrate.py": "import app.models\n",
        "tests/test_db.py": "import app.clock\n",
        "tests/test_unit.py": "import os\n",
    }
    rules = Rules(migration_command=command)
    models = decided(tmp_path, files, {"app/models.py": "x = 1\n"}, rules)
    assert not models.everything
    assert models.schema
    assert models.selects("tests/test_db.py", reaches_database=True)
    assert not models.selects("tests/test_unit.py", reaches_database=False)
    project = Project(tmp_path, list(files), rules)
    script = project.select("HEAD", ["scripts/migrate.py"])
    assert not script.everything
    assert script.schema
    clock = project.select("HEAD", ["app/clock.py"])
    assert not clock.schema


def test_a_revision_change_runs_database_tests_and_leaves_unit_tests(
    project: pytest.Pytester,
) -> None:
    commit(
        project.path,
        {
            "alembic.ini": "[alembic]\nscript_location = migrations\n",
            "migrations/env.py": "",
            "migrations/versions/0001_first.py": "revision = '0001'\n",
            "tests/test_rows.py": "import pytest\n\n\n@pytest.mark.database\n"
            "def test_rows():\n    pass\n",
        },
    )
    write(project.path, {"migrations/versions/0001_first.py": "revision = '0001'  # first\n"})
    result = project.runpytest("--suite-affected", "HEAD", "-v")
    result.assert_outcomes(passed=1, deselected=4)
    result.stdout.fnmatch_lines(["*tests/test_rows.py::test_rows PASSED*"])


# --- xdist -----------------------------------------------------------------------------------


def test_under_xdist_the_selection_and_its_line_are_the_same(project: pytest.Pytester) -> None:
    write(project.path, {"app/money.py": "def add(a, b):\n    return b + a\n"})
    result = project.runpytest_subprocess("-n", "2", "--suite-affected", "HEAD")
    result.assert_outcomes(passed=2)
    lines = affected_line(result)
    assert len(lines) == 1
    assert "2 of 4 tests selected" in lines[0]


def test_under_xdist_nothing_affected_passes(project: pytest.Pytester) -> None:
    project.makeini(INI + "suite_affected_ignore = *.md\n")
    commit(project.path, {"notes.md": "a\n"})
    write(project.path, {"notes.md": "b\n"})
    result = project.runpytest_subprocess("-n", "2", "--suite-affected", "HEAD")
    assert result.ret == pytest.ExitCode.OK
    assert "0 of 4 tests selected" in affected_line(result)[0]
