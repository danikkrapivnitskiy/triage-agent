"""Read access to a failed-run fixture folder: JUnit XML, history, logs and test sources.

The one place that knows the folder layout and keeps every path inside the fixture root.
Depends only on ``enums``/``models``, pydantic and the standard library,
so tools, hooks and evals can share it.
"""

import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from triage.enums import RunOutcome

JUNIT_FILE = "junit.xml"
LOGS_DIR = "logs"
HISTORY_FILE = "history.json"
HISTORY_WINDOW = 10
MAX_ERROR_SNIPPET_CHARS = 200
EMPTY_LOG_TEXT = "(log is empty)"


class ToolError(Exception):
    """A read failed for a reason the model can act on."""


class UnsafePath(ToolError):
    """A path escapes the fixture root or cannot be resolved."""


def safe_join(root: Path, *parts: str) -> Path:
    """Join ``parts`` under ``root``, resolving symlinks; raise if the result escapes ``root``."""
    try:
        resolved_root = root.resolve()
        path = resolved_root.joinpath(*parts).resolve()
    except ValueError as exc:
        raise UnsafePath("invalid path") from exc
    if not path.is_relative_to(resolved_root):
        raise UnsafePath("path is outside the fixture root")
    return path


class FailedTest(BaseModel):
    test_id: str
    name: str
    error_type: str | None
    message: str
    duration_s: float
    failure_rate: float | None = None
    file: str | None = Field(default=None, exclude=True)


def _short(exc: Exception, limit: int = MAX_ERROR_SNIPPET_CHARS) -> str:
    return _first_line(str(exc))[:limit]


def _first_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[0] if lines else ""


def _duration(case: ET.Element) -> float:
    raw = case.get("time", "0")
    try:
        return float(raw)
    except ValueError as exc:
        raise ToolError(f"{JUNIT_FILE}: invalid time '{raw[:50]}' in testcase") from exc


class FixtureReader:
    def __init__(self, root: Path) -> None:
        self.root = root

    def log_path(self, test_id: str) -> Path:
        return safe_join(self.root, LOGS_DIR, f"{test_id}.log")

    def source_path(self, test_id: str) -> Path:
        """Path of a failed test's source file, taken from the JUnit ``file`` attribute."""
        match = next((test for test in self.failed_tests() if test.test_id == test_id), None)
        if match is None:
            raise ToolError(f"'{test_id}' is not a failed test in {JUNIT_FILE}")
        if not match.file:
            raise ToolError(f"'{test_id}' has no file attribute in {JUNIT_FILE}")
        return safe_join(self.root, match.file)

    def read_log(self, test_id: str, tail_lines: int) -> str:
        path = self.log_path(test_id)
        if not path.is_file():
            raise ToolError(f"log for '{test_id}' not found")
        with path.open(encoding="utf-8", errors="replace") as log:
            tail = "".join(deque(log, maxlen=tail_lines))
        return tail if tail.strip() else EMPTY_LOG_TEXT

    def read_test_source(self, test_id: str) -> str:
        path = self.source_path(test_id)
        if not path.is_file():
            raise ToolError(f"source of '{test_id}' not found")
        return path.read_text(encoding="utf-8", errors="replace")

    def failure_rates(self) -> dict[str, float]:
        """Share of failed runs per test over the last ``HISTORY_WINDOW``; empty without history."""
        path = safe_join(self.root, HISTORY_FILE)
        if not path.is_file():
            return {}
        try:
            history = TypeAdapter(dict[str, list[RunOutcome]]).validate_json(
                path.read_text(encoding="utf-8")
            )
        except (ValidationError, UnicodeDecodeError) as exc:
            raise ToolError(f"{HISTORY_FILE} is invalid: {_short(exc)}") from exc
        rates: dict[str, float] = {}
        for test_id, outcomes in history.items():
            recent = outcomes[-HISTORY_WINDOW:]
            if recent:
                rates[test_id] = recent.count(RunOutcome.FAILED) / len(recent)
        return rates

    def failed_tests(self) -> list[FailedTest]:
        rates = self.failure_rates()
        found: list[FailedTest] = []
        for case in self._junit().iter("testcase"):
            problem = case.find("failure")
            if problem is None:
                problem = case.find("error")
            if problem is None:
                continue
            name = case.get("name", "")
            test_id = case.get("id") or name
            found.append(
                FailedTest(
                    test_id=test_id,
                    name=name,
                    error_type=problem.get("type"),
                    message=_first_line(problem.get("message") or problem.text or ""),
                    duration_s=_duration(case),
                    failure_rate=rates.get(test_id),
                    file=case.get("file"),
                )
            )
        return found

    def _junit(self) -> ET.Element:
        path = safe_join(self.root, JUNIT_FILE)
        if not path.is_file():
            raise ToolError(f"{JUNIT_FILE} not found")
        try:
            return ET.parse(path).getroot()
        except (ET.ParseError, UnicodeDecodeError) as exc:
            raise ToolError(f"{JUNIT_FILE} is not valid XML: {exc}") from exc
