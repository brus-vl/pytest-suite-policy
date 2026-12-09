"""Which tests a change affects: the decision behind ``--suite-affected``.

See "Affected tests" in the README. The decision reads git and the working tree, builds the import
graph of the project's Python files with the standard library's ``ast``, and walks it backwards from
the changed files. It keeps no state between runs. Whenever it cannot see what a change reaches, it
chooses the whole suite and says which file made it do so: a selection that misses a failing test is
worse than a slow run.

The module imports only the standard library, so the decision can be taken for a product without
loading the plugin (to measure it over a product's history, say).
"""

from __future__ import annotations

import ast
import configparser
import fnmatch
import functools
import importlib.util
import os
import re
import shlex
import subprocess
import sys
import tomllib
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CONFIGURATION_FILES = frozenset(
    {
        "pyproject.toml",
        "setup.cfg",
        "setup.py",
        "tox.ini",
        "pytest.ini",
        "uv.lock",
        "poetry.lock",
        "Pipfile",
        "Pipfile.lock",
        ".python-version",
    }
)
CONFIGURATION_PATTERNS = ("requirements*.txt", "constraints*.txt")

# Calls that load a module by a name given at run time.
LOADING_CALLS = frozenset(
    {
        "import_module",
        "__import__",
        "run_module",
        "run_path",
        "spec_from_file_location",
        "walk_packages",
        "iter_modules",
        "entry_points",
        "iter_entry_points",
        "load_entry_point",
        "importorskip",
    }
)
# Calls whose first argument is the name of the module they load, and calls given its file.
MODULE_CALLS = frozenset({"import_module", "__import__", "run_module", "importorskip"})
FILE_CALLS = {"run_path": "path_name", "spec_from_file_location": "location"}
PACKAGE_WALKS = frozenset({"walk_packages", "iter_modules"})
# Imports of tools that read the source as data rather than importing it.
SOURCE_READERS = frozenset({"grimp", "importlinter"})

MIGRATION = "<migration environment>"
DOTTED = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+(?::[A-Za-z_][\w.]*)?")


class AffectedRefused(Exception):
    """The selection cannot be taken at all: no git, no work tree, or a ref git does not know."""


@dataclass(frozen=True)
class Rules:
    """What the product declares, relative to the rootdir."""

    ignore: tuple[str, ...] = ()
    mapping: tuple[tuple[str, tuple[str, ...]], ...] = ()
    loads: tuple[tuple[str, tuple[str, ...]], ...] = ()
    test_files: tuple[str, ...] = ("test_*.py", "*_test.py")
    python_path: tuple[str, ...] = ()
    alembic_config: str = "alembic.ini"
    migration_sources: tuple[str, ...] = ()
    # The command that builds the schema before the tests (``suite_migrate``).
    migration_command: str = ""
    configuration: tuple[str, ...] = ()
    # Modules pytest loads as plugins by name (``-p``), besides the project's own entry points.
    plugins: tuple[str, ...] = ()


def parse_pairs(lines: Iterable[str], setting: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """``pattern = path [path …]`` lines of a setting."""
    pairs = []
    for line in lines:
        left, separator, right = line.partition("=")
        targets = tuple(right.split())
        if not separator or not left.strip() or not targets:
            raise ValueError(f"{setting}: {line!r} is not `pattern = path [path ...]`")
        pairs.append((left.strip(), targets))
    return tuple(pairs)


@dataclass(frozen=True)
class Selection:
    """The decision for one working tree. Paths are relative to the rootdir, with ``/``."""

    ref: str
    changed: tuple[str, ...]
    everything: str = ""
    files: frozenset[str] = frozenset()
    subtrees: tuple[str, ...] = ()
    migration_check: bool = False
    schema: bool = False
    by_name: tuple[str, ...] = ()
    known: frozenset[str] = frozenset()
    alembic_config: str = ""
    ignored: int = 0

    def selects(self, path: str, reaches_database: bool) -> bool:
        """Whether a test in the file at ``path`` runs. A file the selection does not know runs."""
        if self.everything or path not in self.known or path in self.files:
            return True
        if any(path.startswith(f"{tree}/") for tree in self.subtrees):
            return True
        if self.migration_check and path == self.alembic_config:
            return True
        return self.schema and reaches_database


# --- git ---------------------------------------------------------------------------------------


def _git(root: Path, *arguments: str) -> str:
    try:
        done = subprocess.run(
            ["git", "-C", str(root), *arguments],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as error:
        raise AffectedRefused(
            "git is not installed, and the selection reads the change from git"
        ) from error
    if done.returncode != 0:
        raise AffectedRefused(f"`git {' '.join(arguments)}` failed: {done.stderr.strip()}")
    return done.stdout


def _relative(path: Path, root: Path) -> str:
    return Path(os.path.relpath(path, root)).as_posix()


def changed_files(root: Path, ref: str) -> list[str]:
    """Files changed between ``ref`` and the working tree, and the untracked ones git does not
    ignore."""
    inside = _git(root, "rev-parse", "--is-inside-work-tree").strip() if root.is_dir() else ""
    if inside != "true":
        raise AffectedRefused(f"{root} is not inside a git work tree")
    try:
        _git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    except AffectedRefused as error:
        raise AffectedRefused(f"git knows no commit {ref!r}") from error
    top = Path(_git(root, "rev-parse", "--show-toplevel").strip()).resolve()
    names = _git(root, "diff", "--name-only", "--no-renames", "-z", ref, "--").split("\0")
    names += _git(top, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    return sorted({_relative(top / name, root) for name in names if name})


def project_files(root: Path) -> list[str]:
    """Files of the project under the rootdir: tracked and untracked, without those git ignores."""
    names = _git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z").split("\0")
    return sorted({name for name in names if name and (root / name).is_file()})


# --- one file ----------------------------------------------------------------------------------


@dataclass
class Source:
    """What one Python file refers to, before the names are resolved against the project."""

    imports: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    relative: list[tuple[int, str, tuple[str, ...]]] = field(default_factory=list)
    strings: set[str] = field(default_factory=set)
    walked: set[str] = field(default_factory=set)
    # Module names and file paths given as constants to a call that loads them, by line.
    named: list[tuple[int, str]] = field(default_factory=list)
    paths: list[tuple[int, str]] = field(default_factory=list)
    by_name: list[str] = field(default_factory=list)


def _call_name(node: ast.Call) -> str:
    function = node.func
    if isinstance(function, ast.Name):
        return function.id
    if isinstance(function, ast.Attribute):
        return function.attr
    return ""


def _constant_strings(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    if isinstance(node, ast.Tuple | ast.List | ast.Set):
        return all(_constant_strings(element) for element in node.elts)
    return False


class _Reader:
    def __init__(self) -> None:
        self.source = Source()
        # name -> whether every binding of it is a string constant (or a loop over constants)
        self.bindings: dict[str, list[bool]] = {}
        # The strings a name bound only to string constants can hold.
        self.values: dict[str, set[str]] = {}
        self.modules: dict[str, str] = {}
        self.calls: list[tuple[ast.Call, str]] = []
        # Loop variables, decided once every binding in the file is known.
        self.loops: list[tuple[str, ast.expr]] = []
        # Loop variables over a walk of a package: their ``.name`` is a module of that package.
        self.walks: set[str] = set()

    def read(self, tree: ast.AST) -> None:
        """One pass over every node: cheaper than a visitor's recursion on a large project."""
        handlers: dict[type[ast.AST], Callable[[Any], None]] = {
            ast.Import: self.visit_Import,
            ast.ImportFrom: self.visit_ImportFrom,
            ast.Constant: self.visit_Constant,
            ast.Assign: self.visit_Assign,
            ast.AnnAssign: self.visit_AnnAssign,
            ast.For: self.visit_For,
            ast.AsyncFor: self.visit_For,
            ast.comprehension: self.visit_comprehension,
            ast.arg: self.visit_arg,
            ast.withitem: self.visit_withitem,
            ast.Attribute: self.visit_Attribute,
            ast.Call: self.visit_Call,
        }
        for node in ast.walk(tree):
            handler = handlers.get(type(node))
            if handler is not None:
                handler(node)

    def bind(self, target: ast.expr, constant: bool, value: ast.expr | None = None) -> None:
        if isinstance(target, ast.Name):
            self.bindings.setdefault(target.id, []).append(constant)
            if constant and value is not None:
                self.values.setdefault(target.id, set()).update(self.strings(value))
        elif isinstance(target, ast.Tuple | ast.List):
            for element in target.elts:
                self.bind(element, False)

    def constant(self, node: ast.expr) -> bool:
        if _constant_strings(node):
            return True
        if isinstance(node, ast.Name):
            found = self.bindings.get(node.id, [])
            return bool(found) and all(found)
        if isinstance(node, ast.Attribute) and node.attr == "name":
            return isinstance(node.value, ast.Name) and node.value.id in self.walks
        return False

    def strings(self, node: ast.expr) -> set[str]:
        """The strings a constant expression can be (a walk's ``.name`` is none of them)."""
        if isinstance(node, ast.Constant):
            return {node.value} if isinstance(node.value, str) else set()
        if isinstance(node, ast.Tuple | ast.List | ast.Set):
            return {value for element in node.elts for value in self.strings(element)}
        if isinstance(node, ast.Name):
            return set(self.values.get(node.id, ()))
        return set()

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.source.imports.append((alias.name, ()))
            if alias.name.split(".")[0] in SOURCE_READERS:
                self.source.by_name.append(f"line {node.lineno}: imports {alias.name}")
            bound = alias.asname or alias.name.split(".")[0]
            self.modules[bound] = alias.name if alias.asname else bound
            self.bindings.setdefault(bound, []).append(False)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        names = tuple(alias.name for alias in node.names if alias.name != "*")
        module = node.module or ""
        if node.level:
            self.source.relative.append((node.level, module, names))
        else:
            self.source.imports.append((module, names))
            if module.split(".")[0] in SOURCE_READERS:
                self.source.by_name.append(f"line {node.lineno}: imports from {module}")
        for alias in node.names:
            bound = alias.asname or alias.name
            if not node.level:
                self.modules[bound] = f"{module}.{alias.name}"
            self.bindings.setdefault(bound, []).append(False)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and len(node.value) < 300:
            self.source.strings.add(node.value)

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self.bind(target, _constant_strings(node.value), node.value)
            self.plugins(target, node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        constant = node.value is not None and _constant_strings(node.value)
        self.bind(node.target, constant, node.value)
        if node.value is not None:
            self.plugins(node.target, node.value)

    def plugins(self, target: ast.expr, value: ast.expr) -> None:
        """``pytest_plugins`` names modules pytest imports for the tests under it."""
        if not (isinstance(target, ast.Name) and target.id == "pytest_plugins"):
            return
        if _constant_strings(value):
            self.source.named += [(target.lineno, name) for name in self.strings(value)]
        else:
            self.source.by_name.append(f"line {target.lineno}: pytest_plugins")

    def visit_For(self, node: ast.For | ast.AsyncFor) -> None:
        self.loop(node.target, node.iter)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        self.loop(node.target, node.iter)

    def loop(self, target: ast.expr, iterated: ast.expr) -> None:
        if isinstance(target, ast.Name):
            self.loops.append((target.id, iterated))
            if isinstance(iterated, ast.Call) and _call_name(iterated) in PACKAGE_WALKS:
                self.walks.add(target.id)
        else:
            self.bind(target, False)

    def visit_arg(self, node: ast.arg) -> None:
        self.bindings.setdefault(node.arg, []).append(False)

    def visit_withitem(self, node: ast.withitem) -> None:
        if node.optional_vars is not None:
            self.bind(node.optional_vars, False)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if (
            node.attr == "executable"
            and isinstance(node.value, ast.Name)
            and node.value.id == "sys"
        ):
            self.source.by_name.append(f"line {node.lineno}: starts Python through sys.executable")

    def visit_Call(self, node: ast.Call) -> None:
        name = _call_name(node)
        if name in LOADING_CALLS or name in {"parse", "glob", "rglob"}:
            self.calls.append((node, name))


def _first_argument(call: ast.Call, *keywords: str) -> ast.expr | None:
    if call.args:
        return call.args[0]
    for keyword in call.keywords:
        if keyword.arg in keywords:
            return keyword.value
    return None


def read_source(text: str) -> Source:
    """What a Python file refers to; a file that cannot be parsed loads by name (anything)."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return Source(by_name=["cannot be parsed"])
    reader = _Reader()
    reader.read(tree)
    # A loop variable is a constant when every loop over it iterates over constants.
    for name, iterated in reader.loops:
        constant = reader.constant(iterated)
        reader.bindings.setdefault(name, []).append(constant)
        if constant:
            reader.values.setdefault(name, set()).update(reader.strings(iterated))
    for call, name in reader.calls:
        _read_call(reader, call, name)
    return reader.source


def _read_call(reader: _Reader, call: ast.Call, name: str) -> None:
    line = f"line {call.lineno}"
    if name == "parse":
        function = call.func
        owner = function.value if isinstance(function, ast.Attribute) else None
        if isinstance(owner, ast.Name) and owner.id == "ast":
            reader.source.by_name.append(f"{line}: reads source with ast.parse")
        return
    if name in {"glob", "rglob"}:
        pattern = _first_argument(call, "pattern", "pathname")
        value = pattern.value if isinstance(pattern, ast.Constant) else None
        if isinstance(value, str) and value.endswith(".py"):
            reader.source.by_name.append(f"{line}: lists Python files ({name})")
        return
    if name in FILE_CALLS:
        position = 1 if name == "spec_from_file_location" else 0
        given = call.args[position] if len(call.args) > position else None
        for keyword in call.keywords:
            if keyword.arg == FILE_CALLS[name]:
                given = keyword.value
        if given is not None and reader.constant(given) and reader.strings(given):
            reader.source.paths += [(call.lineno, value) for value in reader.strings(given)]
            return
        reader.source.by_name.append(f"{line}: {name}()")
        return
    argument = _first_argument(call, "name", "modname", "path")
    if name in PACKAGE_WALKS and isinstance(argument, ast.Attribute):
        owner = argument.value
        if argument.attr == "__path__" and isinstance(owner, ast.Name):
            module = reader.modules.get(owner.id)
            if module:
                reader.source.walked.add(module)
                return
    if name in MODULE_CALLS and argument is not None and reader.constant(argument):
        names = reader.strings(argument)
        package = call.args[1] if name == "import_module" and len(call.args) > 1 else None
        for keyword in call.keywords:
            if keyword.arg == "package":
                package = keyword.value
        if any(value.startswith(".") for value in names):
            bases = reader.strings(package) if package is not None else set()
            if not bases:
                reader.source.by_name.append(f"{line}: {name}() of a relative name")
                return
            names = {_absolute(value, base) for value in names for base in bases}
        # Every name, with or without a dot; a walk's ``.name`` is read through the walk.
        reader.source.named += [(call.lineno, value) for value in names]
        return
    if name in PACKAGE_WALKS and argument is not None and reader.constant(argument):
        return
    reader.source.by_name.append(f"{line}: {name}()")


def _absolute(name: str, package: str) -> str:
    """``importlib.import_module``'s reading of a relative name against ``package``."""
    level = len(name) - len(name.lstrip("."))
    base = package.split(".")
    base = base[: len(base) - (level - 1)] if level > 1 else base
    rest = name[level:]
    return ".".join([*base, rest]) if rest else ".".join(base)


@functools.cache
def _installed(name: str) -> bool:
    """Whether a module name the project does not hold is the standard library's, an installed
    package's, or one of pytest's own plugins (``pytester``, say)."""
    top = name.split(".")[0]
    if top in sys.stdlib_module_names:
        return True
    try:
        if importlib.util.find_spec(top) is not None:
            return True
        internal = importlib.util.find_spec("_pytest")
    except (ImportError, ValueError):
        return False
    folders = internal.submodule_search_locations if internal is not None else None
    return any((Path(folder) / f"{top}.py").is_file() for folder in folders or ())


# --- the project -------------------------------------------------------------------------------


def _under(path: str, folder: str) -> bool:
    return folder in ("", ".") or path == folder or path.startswith(f"{folder}/")


def _parent(path: str) -> str:
    return path.rpartition("/")[0]


class Project:
    """The import graph of the project's Python files, and the decision on changed files."""

    def __init__(
        self, root: Path, files: list[str], rules: Rules, deleted: Iterable[str] = ()
    ) -> None:
        self.root = root
        self.rules = rules
        self.files = set(files)
        self.python = sorted(path for path in files if path.endswith(".py"))
        self.deleted = sorted(path for path in deleted if path.endswith(".py"))
        self.known_python = set(self.python) | set(self.deleted)
        self.file_names: dict[str, set[str]] = {}
        for path in self.known_python:
            self.file_names.setdefault(path.rpartition("/")[2], set()).add(path)
        self.index: dict[str, set[str]] = {}
        self.suffixes: dict[str, set[str]] = {}
        self.roots = self._roots()
        for path in self.python + self.deleted:
            for dotted in self._names(path):
                self.index.setdefault(dotted, set()).add(path)
                self.suffixes.setdefault(dotted.rpartition(".")[2], set()).add(dotted)
        self.alembic, self.script_location = self._migration_environment()
        self.migration_runners = self._migration_runners()
        self.plugins = self._plugins()
        # The top folders that hold tests: code there is test code, which product code never loads.
        self.test_folders = {
            path.partition("/")[0] if "/" in path else ""
            for path in self.python
            if self._is_test_file(path)
        }
        self._check_targets()
        self.edges: dict[str, set[str]] = {}
        self.by_name: dict[str, list[str]] = {}
        for path in self.python:
            self.edges[path] = self._dependencies(path)
        self.reverse: dict[str, set[str]] = {}
        for path, targets in self.edges.items():
            for target in targets:
                self.reverse.setdefault(target, set()).add(path)

    # -- names ------------------------------------------------------------------------------

    def _is_test_file(self, path: str) -> bool:
        name = path.rpartition("/")[2]
        return name == "conftest.py" or any(
            fnmatch.fnmatchcase(name, pattern) for pattern in self.rules.test_files
        )

    def _roots(self) -> list[str]:
        roots = {""}
        if (self.root / "src").is_dir():
            roots.add("src")
        roots.update(Path(entry).as_posix().strip("/") for entry in self.rules.python_path)
        # pytest puts the folder above a test file's package (or the file's own folder) on sys.path.
        for path in self.python:
            if self._is_test_file(path):
                folder = _parent(path)
                while folder and f"{folder}/__init__.py" in self.files:
                    folder = _parent(folder)
                roots.add(folder)
        return sorted(roots - {"."})

    def _names(self, path: str) -> Iterator[str]:
        for root in self.roots:
            if root and not path.startswith(f"{root}/"):
                continue
            parts = path[len(root) + 1 if root else 0 :].removesuffix(".py").split("/")
            if parts[-1] == "__init__":
                parts.pop()
            if parts and all(part.isidentifier() for part in parts):
                yield ".".join(parts)

    def _resolve(self, dotted: str, *, fallback: bool) -> set[str]:
        """The files importing ``dotted`` runs: every package on the way and the module itself."""
        parts = dotted.split(".")
        found: set[str] = set()
        for end in range(1, len(parts) + 1):
            found |= self.index.get(".".join(parts[:end]), set())
        if found or not fallback or parts[0] in sys.stdlib_module_names:
            return found
        # Under no root: a module put on sys.path some other way, taken to be each one named so.
        for candidate in self.suffixes.get(parts[-1], set()):
            if candidate.endswith(f".{dotted}"):
                found |= self._resolve(candidate, fallback=False)
        return found

    def _package_files(self, dotted: str) -> set[str]:
        found: set[str] = set()
        for name, paths in self.index.items():
            if name == dotted or name.startswith(f"{dotted}."):
                found |= paths
        return found

    def _expand(self, target: str) -> set[str]:
        """A path of a setting: a Python file, or every Python file under a folder."""
        target = Path(target).as_posix().strip("/")
        if target.endswith(".py"):
            return {target} & self.known_python
        return {path for path in self.known_python if _under(path, target)}

    def _check_targets(self) -> None:
        """A path in a setting that names no Python file would select nothing without a word."""
        for setting, pairs in (
            ("suite_affected_map", self.rules.mapping),
            ("suite_affected_loads", self.rules.loads),
        ):
            for pattern, targets in pairs:
                for target in targets:
                    if not self._expand(target):
                        raise AffectedRefused(
                            f"{setting}: `{pattern} = {' '.join(targets)}`: {target} is neither "
                            "a Python file of the project nor a folder that holds one"
                        )

    def _plugins(self) -> set[str]:
        """Files of the modules pytest loads as plugins: every test runs under them."""
        names = list(self.rules.plugins)
        try:
            project = tomllib.loads((self.root / "pyproject.toml").read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            project = {}
        entry_points = project.get("project", {}).get("entry-points", {}).get("pytest11", {})
        if isinstance(entry_points, dict):
            names += [str(value).partition(":")[0].strip() for value in entry_points.values()]
        found: set[str] = set()
        for name in names:
            found |= self._resolve(name, fallback=False)
        return found

    # -- the migration environment -----------------------------------------------------------

    def _migration_environment(self) -> tuple[str, str]:
        config = Path(self.rules.alembic_config).as_posix()
        if config not in self.files:
            return "", ""
        parser = configparser.ConfigParser(defaults={"here": str((self.root / config).parent)})
        try:
            parser.read(self.root / config, encoding="utf-8")
            location = parser.get("alembic", "script_location", fallback="")
        except configparser.Error:
            location = ""
        if ":" in location and not Path(location).is_absolute():
            package, _, inside = location.partition(":")
            inits = [
                path for path in self.index.get(package, set()) if path.endswith("__init__.py")
            ]
            location = f"{_parent(inits[0])}/{inside}" if inits else ""
        elif location:
            location = _relative((self.root / config).parent / location, self.root)
        return config, location.strip("/")

    def _migration_runners(self) -> set[str]:
        """The project's Python files the migration command runs (``python scripts/migrate.py``,
        ``python -m app.migrate``): what they import builds the schema of every database test."""
        try:
            words = shlex.split(self.rules.migration_command)
        except ValueError:
            words = self.rules.migration_command.split()
        found: set[str] = set()
        for index, word in enumerate(words):
            if word.endswith(".py"):
                found |= {Path(os.path.normpath(word)).as_posix()} & self.known_python
            elif word == "-m" and index + 1 < len(words):
                found |= self._resolve(words[index + 1], fallback=False)
        return found

    def in_migration_environment(self, path: str) -> bool:
        if not self.alembic:
            return False
        return path == self.alembic or bool(
            self.script_location and _under(path, self.script_location)
        )

    # -- edges -------------------------------------------------------------------------------

    def _dependencies(self, path: str) -> set[str]:
        try:
            text = (self.root / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            text = "\0"
        source = read_source(text)
        found: set[str] = set()
        for module, names in source.imports:
            found |= self._resolve(module, fallback=True)
            for name in names:
                found |= self.index.get(f"{module}.{name}", set())
        folder = _parent(path)
        for level, module, names in source.relative:
            base = folder
            for _ in range(level - 1):
                base = _parent(base)
            found |= self._relative_files(base, module, names)
        for text_value in source.strings:
            if DOTTED.fullmatch(text_value):
                dotted = text_value.partition(":")[0]
                found |= self._resolve(dotted, fallback=False)
            if text_value.endswith(".py"):
                found |= self._named_files(text_value)
            if self.alembic and (
                text_value in (self.alembic, self.alembic.rpartition("/")[2])
                or (
                    self.script_location
                    and text_value.strip("/")
                    in (self.script_location, self.script_location.rpartition("/")[2])
                )
            ):
                found.add(MIGRATION)
        for module in source.walked:
            found |= self._package_files(module)
        reasons = list(source.by_name)
        for line, name in source.named:
            modules = self._resolve(name, fallback=True)
            found |= modules
            if not modules and not _installed(name):
                reasons.append(f"line {line}: loads {name!r}, neither in the project nor installed")
        for line, given in source.paths:
            candidates = {
                Path(os.path.normpath(Path(base) / given)).as_posix()
                for base in (folder or ".", ".")
            }
            files = candidates & self.known_python
            found |= files
            if not files:
                reasons.append(f"line {line}: loads {given!r}, which is no Python file here")
        # Importing a module runs the __init__.py of every package around it, a test's too.
        package = folder
        while package and f"{package}/__init__.py" in self.known_python:
            found.add(f"{package}/__init__.py")
            package = _parent(package)
        declared = [
            targets
            for pattern, targets in self.rules.loads
            if fnmatch.fnmatchcase(path, Path(pattern).as_posix())
        ]
        for targets in declared:
            for target in targets:
                found |= self._expand(target)
        if reasons and not declared:
            self.by_name[path] = reasons
        found.discard(path)
        return found

    def _named_files(self, text: str) -> set[str]:
        """The project's Python files a string names, as a path or the end of one (a test that
        builds ``root / "scripts" / "gate.py"`` runs the script)."""
        name = text.strip("/").removeprefix("./")
        return {
            path
            for path in self.file_names.get(name.rpartition("/")[2], ())
            if path == name or path.endswith(f"/{name}")
        }

    def _relative_files(self, base: str, module: str, names: tuple[str, ...]) -> set[str]:
        found: set[str] = set()
        parts = [part for part in module.split(".") if part]
        folder = base
        for part in parts:
            folder = f"{folder}/{part}" if folder else part
            found |= {f"{folder}/__init__.py", f"{folder}.py"}
        for name in names:
            inner = f"{folder}/{name}" if folder else name
            found |= {f"{inner}.py", f"{inner}/__init__.py"}
        known = self.files | set(self.deleted)
        return {path for path in found if path in known}

    # -- the decision ------------------------------------------------------------------------

    def _reach(self, seeds: Iterable[str]) -> set[str]:
        seen = set(seeds)
        queue = deque(seen)
        while queue:
            for importer in self.reverse.get(queue.popleft(), ()):
                if importer not in seen:
                    seen.add(importer)
                    queue.append(importer)
        return seen

    def _configuration(self, path: str) -> bool:
        if path in self.rules.configuration:
            return True
        if "/" in path:
            return False
        return path in CONFIGURATION_FILES or any(
            fnmatch.fnmatchcase(path, pattern) for pattern in CONFIGURATION_PATTERNS
        )

    def _in_tests(self, path: str) -> bool:
        return "" in self.test_folders or path.partition("/")[0] in self.test_folders

    def _in_sources(self, path: str) -> bool:
        return any(
            _under(path, Path(source).as_posix().strip("/"))
            for source in self.rules.migration_sources
        )

    def _seen(self, reached: set[str]) -> bool:
        return any(
            target == MIGRATION
            or target in self.migration_runners
            or self._is_test_file(target)
            or self.in_migration_environment(target)
            for target in reached
        )

    def select(self, ref: str, changed: Iterable[str]) -> Selection:
        changed = tuple(sorted(changed))
        base = Selection(
            ref=ref,
            changed=changed,
            known=frozenset(self.files),
            alembic_config=self.alembic,
        )

        def everything(reason: str, ignored: int = 0) -> Selection:
            return Selection(
                ref=ref, changed=changed, everything=reason, known=base.known, ignored=ignored
            )

        for path in changed:
            if path == "conftest.py":
                return everything("conftest.py at the rootdir changed")
            if self._configuration(path):
                return everything(f"{path} is the project's configuration or lock file")
        seeds: set[str] = set()
        python: list[str] = []
        declared: set[str] = set()
        migration = schema = False
        ignored = 0
        for path in changed:
            if any(fnmatch.fnmatchcase(path, pattern) for pattern in self.rules.ignore):
                ignored += 1
                continue
            mapped = [
                targets
                for pattern, targets in self.rules.mapping
                if fnmatch.fnmatchcase(path, pattern)
            ]
            for targets in mapped:
                declared.add(path)
                for target in targets:
                    seeds |= self._expand(target)
            if path.startswith("../") and path.endswith(".py"):
                return everything(
                    f"{path} is Python outside the rootdir, where the selection does not look; "
                    "name it in suite_affected_ignore if no test depends on it",
                    ignored,
                )
            environment = self.in_migration_environment(path)
            if environment or self._in_sources(path):
                migration = schema = True
            if path.endswith(".py"):
                seeds.add(path)
                python.append(path)
            elif not (mapped or environment or self._in_sources(path)):
                return everything(
                    f"{path} is not Python, and neither suite_affected_map nor "
                    "suite_affected_ignore names it",
                    ignored,
                )
        changed_python = [seed for seed in seeds if seed.endswith(".py")]
        product_changed = any(not self._in_tests(seed) for seed in changed_python)
        # A loader in product code is affected by a change of product code; a loader in test code
        # (a test that walks every module, say) by any change.
        loaders = sorted(
            path
            for path in self.by_name
            if changed_python and (product_changed or self._in_tests(path))
        )
        loaded = self._reach(loaders)
        affected = self._reach(seeds) | loaded
        for path in affected:
            if self.in_migration_environment(path):
                migration = True
                if path.rpartition("/")[2] != "env.py":
                    schema = True
        # The migration command runs product code before any test: a change it reaches changes
        # the schema, and one that breaks it fails every database test.
        if self.migration_runners & affected:
            migration = schema = True
        # Code naming the migration environment (support code that builds the schema, a test
        # that copies the environment) depends on all of it.
        if migration:
            affected |= self._reach({MIGRATION})
        for path in python:
            # A loader is affected by the change, but which files it loads is unknown: it does
            # not make a file nothing imports a file some test runs.
            if path in self.files and path not in declared and not self._seen(self._reach({path})):
                return everything(
                    f"{path} is Python that no test, conftest.py or migration reaches (a script, "
                    "or code loaded in a way the selection cannot see); name it in "
                    "suite_affected_map, suite_affected_loads or suite_affected_ignore",
                    ignored,
                )
        plugins = sorted(self.plugins & affected)
        if plugins:
            return everything(
                f"{plugins[0]} is part of a pytest plugin the project loads (an entry point or "
                "-p), and every test runs under it",
                ignored,
            )
        subtrees = sorted(
            {_parent(path) for path in affected if path.rpartition("/")[2] == "conftest.py"}
        )
        if "" in subtrees:
            return everything("conftest.py at the rootdir imports a changed module", ignored)
        by_name = tuple(
            f"{path} ({'; '.join(self.by_name[path])})"
            for path in loaders
            if any(self._is_test_file(reached) for reached in self._reach({path}))
        )
        return Selection(
            ref=ref,
            changed=changed,
            files=frozenset(path for path in affected if path != MIGRATION),
            subtrees=tuple(subtrees),
            migration_check=migration,
            schema=schema,
            by_name=by_name,
            known=base.known,
            alembic_config=self.alembic,
            ignored=ignored,
        )


def decide(root: Path, ref: str, rules: Rules) -> Selection:
    """The selection for the working tree under ``root`` against ``ref``."""
    root = root.resolve()
    changed = changed_files(root, ref)
    files = project_files(root)
    present = set(files)
    deleted = [path for path in changed if path not in present and not (root / path).exists()]
    return Project(root, files, rules, deleted).select(ref, changed)
