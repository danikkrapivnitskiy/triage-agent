"""Schema-first tools: ``@tool`` turns a typed function into a ``Tool``.

Tools only read the fixture. Expected failures raise ``ToolError``; turning them
into ``ERROR[<code>]`` strings for the model is the job of ``run_tool``.
"""

import inspect
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, get_type_hints

from pydantic import BaseModel, Field, ValidationError

from triage.fixture import FixtureReader, ToolError
from triage.models import ToolCall, ToolContext, Verdict, field_errors

MAX_TEST_ID_CHARS = 200
DEFAULT_TAIL_LINES = 200
MAX_TAIL_LINES = 1000


class InvalidArguments(ToolError):
    """The call's arguments are unusable; the text is what the model sees."""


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
    failures = FixtureReader(ctx.root).failed_tests()
    return json.dumps([item.model_dump(exclude_none=True) for item in failures])


@tool
def read_log(args: ReadLogArgs, ctx: ToolContext) -> str:
    """Return the last N lines of a failed test's log. Call after list_failures."""
    return FixtureReader(ctx.root).read_log(args.test_id, args.tail_lines)


@tool
def get_test_source(args: GetTestSourceArgs, ctx: ToolContext) -> str:
    """Return the source file of a failed test. Call when the log alone does not explain
    whether the test or the product code is wrong."""
    return FixtureReader(ctx.root).read_test_source(args.test_id)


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
