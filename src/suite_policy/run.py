"""What one process knows about the run it is part of, shared by the plugin's modules."""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import Literal

import pytest

from suite_policy import database
from suite_policy.affected import Selection
from suite_policy.settings import Settings

Role = Literal["controller", "worker", "single"]

SETTINGS = pytest.StashKey[Settings]()
STATE = pytest.StashKey["RunState"]()
VIOLATION = pytest.StashKey[str]()
KIND = pytest.StashKey[str]()

KIND_PROPERTY = "suite_kind"
LIMIT = "suite_limit"
RUN_KEY = "suite_policy_run"
TEMPLATE_KEY = "suite_policy_template"


@dataclass
class KindStats:
    tests: int = 0
    call_seconds: float = 0.0
    setup_seconds: float = 0.0
    footprint_seconds: float = 0.0
    footprint_tests: int = 0
    slowest: list[tuple[float, str]] = field(default_factory=list)


@dataclass
class RunState:
    role: Role
    run: str
    ci: bool
    exits: ExitStack = field(default_factory=ExitStack)
    database_url: database.DatabaseUrl | None = None
    # The source database URL as the product gave it, on every process that has a test database.
    base_url: database.DatabaseUrl | None = None
    template_url: database.DatabaseUrl | None = None
    noise: bool = False
    reference_photo: dict[str, Counter[int]] | None = None
    database_source: str = ""
    stack: str = ""
    template_kept: Literal["", "built", "reused"] = ""
    stale_checked: bool = False
    stale_dropped: list[str] = field(default_factory=list)
    unkinded: int = 0
    stats: dict[str, KindStats] = field(default_factory=lambda: defaultdict(KindStats))
    overruns: list[tuple[str, float, float]] = field(default_factory=list)
    skipped_required: list[tuple[str, str]] = field(default_factory=list)
    # The migration check's report lines, gathered from the call reports of its tests.
    migration_deviations: list[str] = field(default_factory=list)
    migration_summary: list[str] = field(default_factory=list)
    # --suite-affected: the decision, and the tests collected and selected (from a worker under
    # xdist).
    affected: Selection | None = None
    affected_counts: tuple[int, int] | None = None


def settings_of(config: pytest.Config) -> Settings:
    return config.stash[SETTINGS]


def state_of(config: pytest.Config) -> RunState:
    return config.stash[STATE]
