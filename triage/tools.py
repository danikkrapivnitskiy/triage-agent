"""Schema-first tools: ``@tool`` turns a typed function into a ``Tool``.

Tools only read the fixture. Expected failures raise ``ToolError``; turning them
into ``ERROR[<code>]`` strings for the model is the job of ``run_tool``.
"""

import inspect
import json
import xml.etree.ElementTree as ET
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_type_hints

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from triage.enums import RunOutcome
from triage.models import ToolCall, ToolContext, Verdict, field_errors

JUNIT_FILE = "junit.xml"
LOGS_DIR = "logs"
HISTORY_FILE = "history.json"
HISTORY_WINDOW = 10
MAX_TEST_ID_CHARS = 200
DEFAULT_TAIL_LINES = 200
MAX_TAIL_LINES = 1000
MAX_ERROR_SNIPPET_CHARS = 200


class ToolError(Exception):
    """A tool could not do its job for a reason the model can act on."""


class InvalidArguments(ToolError):
    """The call's arguments are unusable; the text is what the model sees."""


class UnsafePath(ToolError):
    """A path escapes the fixture root or cannot be resolved."""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[Any, ToolContext], str]

    def schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.args_model.model_json_schema(),
        }

    def parse_args(self, call: ToolCall) -> BaseModel:
        """Validation stage of ``run_tool``: provider-side damage or schema violations."""
        if call.arguments_error:
            raise InvalidArguments(call.arguments_error)
        try:
            return self.args_model.model_validate(call.args)
        except ValidationError as exc:
            raise InvalidArguments(field_errors(exc)) from exc


def tool(handler: Callable[[Any, ToolContext], str]) -> Tool:
    """Build a ``Tool`` from a function ``(args: ArgsModel, ctx: ToolContext) -> str``."""
    name = handler.__name__
    if not handler.__doc__:
        raise TypeError(
            f"tool '{name}' needs a docstring: it is the description shown to the model"
        )
    first_param = next(iter(inspect.signature(handler).parameters), None)
    args_model = get_type_hints(handler).get(first_param) if first_param else None
    if not (inspect.isclass(args_model) and issubclass(args_model, BaseModel)):
        raise TypeError(f"tool '{name}': first parameter must be annotated with a pydantic model")
    return Tool(name, " ".join(handler.__doc__.split()), args_model, handler)


class ToolRegistry:
    def __init__(self, tools: Sequence[Tool]) -> None:
        self._tools: dict[str, Tool] = {}
        for item in tools:
            if item.name in self._tools:
                raise ValueError(f"duplicate tool name: {item.name}")
            self._tools[item.name] = item

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def schemas(self) -> list[dict[str, Any]]:
        return [item.schema() for item in self._tools.values()]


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


def log_path(root: Path, test_id: str) -> Path:
    return safe_join(root, LOGS_DIR, f"{test_id}.log")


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


def _read_junit(root: Path) -> ET.Element:
    path = safe_join(root, JUNIT_FILE)
    if not path.is_file():
        raise ToolError(f"{JUNIT_FILE} not found")
    try:
        return ET.parse(path).getroot()
    except (ET.ParseError, UnicodeDecodeError) as exc:
        raise ToolError(f"{JUNIT_FILE} is not valid XML: {exc}") from exc


def _failure_rates(root: Path) -> dict[str, float]:
    path = safe_join(root, HISTORY_FILE)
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


def _duration(case: ET.Element) -> float:
    raw = case.get("time", "0")
    try:
        return float(raw)
    except ValueError as exc:
        raise ToolError(f"{JUNIT_FILE}: invalid time '{raw[:50]}' in testcase") from exc


def failed_tests(root: Path) -> list[FailedTest]:
    rates = _failure_rates(root)
    found: list[FailedTest] = []
    for case in _read_junit(root).iter("testcase"):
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


def source_path(root: Path, test_id: str) -> Path:
    """Path of a failed test's source file, taken from the JUnit ``file`` attribute."""
    match = next((test for test in failed_tests(root) if test.test_id == test_id), None)
    if match is None:
        raise ToolError(f"'{test_id}' is not a failed test in {JUNIT_FILE}")
    if not match.file:
        raise ToolError(f"'{test_id}' has no file attribute in {JUNIT_FILE}")
    return safe_join(root, match.file)


class ListFailuresArgs(BaseModel):
    pass


class ReadLogArgs(BaseModel):
    test_id: str = Field(max_length=MAX_TEST_ID_CHARS, description="ID from list_failures")
    tail_lines: int = Field(
        DEFAULT_TAIL_LINES, ge=1, le=MAX_TAIL_LINES, description="How many last lines to return"
    )


class GetTestSourceArgs(BaseModel):
    test_id: str = Field(max_length=MAX_TEST_ID_CHARS, description="ID from list_failures")


class LoadSkillArgs(BaseModel):
    name: str = Field(description="Skill name from the skill index in the system prompt")


@tool
def list_failures(args: ListFailuresArgs, ctx: ToolContext) -> str:
    """List the failed tests of this CI run as JSON: id, name, error type, first message line,
    duration and, if history exists, the failure rate over the recent runs.
    Call this first."""
    return json.dumps([item.model_dump(exclude_none=True) for item in failed_tests(ctx.root)])


@tool
def read_log(args: ReadLogArgs, ctx: ToolContext) -> str:
    """Return the last N lines of a failed test's log. Call after list_failures."""
    path = log_path(ctx.root, args.test_id)
    if not path.is_file():
        raise ToolError(f"log for '{args.test_id}' not found")
    with path.open(encoding="utf-8", errors="replace") as log:
        tail = "".join(deque(log, maxlen=args.tail_lines))
    return tail if tail.strip() else "(log is empty)"


@tool
def get_test_source(args: GetTestSourceArgs, ctx: ToolContext) -> str:
    """Return the source file of a failed test. Call when the log alone does not explain
    whether the test or the product code is wrong."""
    path = source_path(ctx.root, args.test_id)
    if not path.is_file():
        raise ToolError(f"source of '{args.test_id}' not found")
    return path.read_text(encoding="utf-8", errors="replace")


@tool
def load_skill(args: LoadSkillArgs, ctx: ToolContext) -> str:
    """Load the full instructions of one analysis skill from the skill index. Call when the
    failure matches a skill's description."""
    if args.name not in ctx.skills:
        available = ", ".join(sorted(ctx.skills)) or "none"
        raise ToolError(f"unknown skill '{args.name}'; available: {available}")
    return ctx.skills[args.name]


@tool
def submit_verdict(args: Verdict, ctx: ToolContext) -> str:
    """Submit the final verdict and end the investigation."""
    return f"verdict accepted: {args.category}"


def build_registry(skills_enabled: bool = True) -> ToolRegistry:
    """The standard registry; ``skills_enabled=False`` (``--no-skills``) drops ``load_skill``."""
    tools = [list_failures, read_log, get_test_source, load_skill, submit_verdict]
    return ToolRegistry([item for item in tools if skills_enabled or item is not load_skill])
