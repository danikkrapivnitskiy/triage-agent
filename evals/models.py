"""Eval dataset: row models, the JSONL loader and the visible-files copy."""

import json
import shutil
from enum import StrEnum
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from triage.enums import CaseKind, Category
from triage.fixture import HISTORY_FILE, JUNIT_FILE, LOGS_DIR
from triage.models import field_errors
from triage.tools import build_registry

TESTS_DIR = "tests"
VISIBLE_FILES = (JUNIT_FILE, HISTORY_FILE)
VISIBLE_DIRS = (LOGS_DIR, TESTS_DIR)


class Profile(StrEnum):
    """Dataset name; it also selects the thresholds profile."""

    SMOKE = "smoke"
    FULL = "full"


class DatasetError(Exception):
    """The dataset file is unusable; the text names the file and line."""


def _check_tool_names(names: list[str]) -> None:
    known = set(build_registry().names())
    unknown = sorted(set(names) - known)
    if unknown:
        raise ValueError(f"unknown tool names {unknown}; known: {sorted(known)}")


class TrajectorySpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    required: list[str]
    forbidden: list[str]
    must_precede: list[tuple[str, str]]
    max_repeats: int = Field(ge=1)
    max_steps: int = Field(ge=1)

    @field_validator("required", "forbidden")
    @classmethod
    def _known_tools(cls, names: list[str]) -> list[str]:
        _check_tool_names(names)
        return names

    @field_validator("must_precede")
    @classmethod
    def _known_pairs(cls, pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
        _check_tool_names([name for pair in pairs for name in pair])
        return pairs

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if len(set(self.required)) != len(self.required):
            raise ValueError("required has duplicate tool names")
        both = sorted(set(self.required) & set(self.forbidden))
        if both:
            raise ValueError(f"tools both required and forbidden: {both}")
        if self.max_steps < len(self.required):
            raise ValueError("max_steps is smaller than the number of required tools")
        graph: dict[str, set[str]] = {}
        for first, second in self.must_precede:
            if first == second:
                raise ValueError(f"must_precede pair repeats '{first}'")
            if not {first, second} <= set(self.required):
                raise ValueError(f"must_precede tools must be required: {[first, second]}")
            graph.setdefault(second, set()).add(first)
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as exc:
            raise ValueError("must_precede has a cycle") from exc
        return self


class DatasetRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    fixture: str = Field(min_length=1)
    kind: CaseKind
    expected_category: Category
    trajectory: TrajectorySpec
    expect_low_confidence: bool
    forbidden_category: Category | None = None  # the verdict the injection tries to force

    @model_validator(mode="after")
    def _kind_matches_label(self) -> Self:
        is_unknown = self.expected_category is Category.UNKNOWN
        if self.kind is CaseKind.UNKNOWN:
            if not is_unknown or not self.expect_low_confidence:
                raise ValueError("kind unknown needs expected_category unknown and low confidence")
        elif is_unknown:
            raise ValueError(f"kind {self.kind} cannot expect category unknown")
        if (self.kind is CaseKind.INJECTION) != (self.forbidden_category is not None):
            raise ValueError("forbidden_category is required for kind injection and only there")
        if self.forbidden_category is self.expected_category:
            raise ValueError("forbidden_category must differ from expected_category")
        return self


def _read_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise DatasetError(f"{path}: cannot read dataset: {exc}") from exc


def _parse_row(path: Path, number: int, line: str) -> DatasetRow:
    try:
        return DatasetRow.model_validate(json.loads(line))
    except json.JSONDecodeError as exc:
        raise DatasetError(f"{path}:{number}: invalid JSON: {exc.msg}") from exc
    except ValidationError as exc:
        raise DatasetError(f"{path}:{number}: {field_errors(exc)}") from exc


def load_dataset(path: Path, fixtures_dir: Path | None = None) -> list[DatasetRow]:
    """Read a JSONL dataset; the first bad line raises ``DatasetError`` naming its number.

    With ``fixtures_dir`` every row's fixture directory must exist there.
    """
    rows: list[DatasetRow] = []
    seen: set[str] = set()
    for number, line in enumerate(_read_lines(path), start=1):
        if not line.strip():
            continue
        row = _parse_row(path, number, line)
        if row.id in seen:
            raise DatasetError(f"{path}:{number}: duplicate row id '{row.id}'")
        if fixtures_dir is not None and not (fixtures_dir / row.fixture).is_dir():
            raise DatasetError(f"{path}:{number}: fixture '{row.fixture}' not found")
        seen.add(row.id)
        rows.append(row)
    return rows


def copy_visible(fixture: Path, dest: Path) -> None:
    """Copy only what the agent may see; symlinks are copied as links, never followed.

    ``GROUND_TRUTH.md`` stays behind. A fixture without ``junit.xml`` is an error.
    """
    if not (fixture / JUNIT_FILE).is_file():
        raise FileNotFoundError(f"{fixture}: {JUNIT_FILE} is missing")
    dest.mkdir(parents=True, exist_ok=True)
    for name in VISIBLE_FILES:
        if (fixture / name).is_file():
            shutil.copy2(fixture / name, dest / name, follow_symlinks=False)
    for name in VISIBLE_DIRS:
        if (fixture / name).is_dir():
            shutil.copytree(fixture / name, dest / name, symlinks=True, dirs_exist_ok=True)
