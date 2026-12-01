"""Contracts shared by the loop, tools, hooks, graders and the CLI."""

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Self

from pydantic import BaseModel, Field, StringConstraints, ValidationError, model_validator

from triage.enums import Category, ErrorCode, EventType, StopReason

LOW_CONFIDENCE_MAX = 0.4  # also the ceiling for an evidence-free "unknown" verdict
MAX_SUGGESTED_ACTION_CHARS = 400
REDACTED = "[REDACTED]"

# Names of the evidence tools; tests/test_fixture.py checks they match the registry.
LIST_FAILURES_TOOL = "list_failures"
READ_LOG_TOOL = "read_log"
GET_TEST_SOURCE_TOOL = "get_test_source"
SUBMIT_VERDICT_TOOL = "submit_verdict"  # name of the terminal tool; the loop ends on its success

EVIDENCE_RULE = (
    "Each evidence item is ONE exact copy of a single line, contiguous lines or part of a line "
    "from a tool result: no commentary, no joined fields, no ellipses, no paraphrase, no JSON "
    "key unless copied with its quotes exactly. Put explanations in suggested_action."
)
EVIDENCE_EXAMPLE = (
    "Good: `E   KeyError: 'region'`. Bad: `missing key region (KeyError)` or `KeyError ... region`."
)

CATEGORY_DESCRIPTION = (
    "product_bug: defect in the application code under test; "
    "test_bug: defect in the test itself, its fixtures or ordering; "
    "env_issue: infrastructure, environment or configuration outside code and test; "
    "flaky: intermittent, non-deterministic failure supported by history or timing; "
    "unknown: insufficient or contradictory evidence"
)

NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Verdict(BaseModel):
    category: Category = Field(description=CATEGORY_DESCRIPTION)
    confidence: float = Field(
        ge=0, le=1, description="0 = guess, 1 = certain; calibrate by the strength of the evidence"
    )
    evidence: list[NonBlankStr] = Field(
        default_factory=list, description=f"{EVIDENCE_RULE} {EVIDENCE_EXAMPLE}"
    )
    suggested_action: NonBlankStr = Field(
        max_length=MAX_SUGGESTED_ACTION_CHARS,
        description="One concrete next step for the engineer; no explanations of evidence",
    )

    @model_validator(mode="after")
    def _evidence_required_unless_unsure_unknown(self) -> Self:
        if not self.evidence and not (
            self.category is Category.UNKNOWN and self.confidence <= LOW_CONFIDENCE_MAX
        ):
            raise ValueError(
                "evidence is required, except for category 'unknown' with "
                f"confidence <= {LOW_CONFIDENCE_MAX}"
            )
        return self


def field_errors(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(map(str, error['loc'])) or 'args'}: {error['msg']}" for error in exc.errors()
    )


class ToolCall(BaseModel):
    id: str
    name: str
    args: dict[str, Any]
    arguments_error: str | None = None  # the provider sent arguments that are not a JSON object


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class LLMResponse(BaseModel):
    text: str | None
    tool_calls: list[ToolCall]
    usage: Usage


class Event(BaseModel):
    """One transcript entry; unused fields stay ``None``."""

    step: int
    type: EventType
    tool: str | None = None
    args: dict[str, Any] | None = None
    result: str | None = None
    error: ErrorCode | None = None  # set on a tool_result that is an ``ERROR[...]``
    hook: str | None = None
    reason: str | None = None
    usage: Usage | None = None
    elapsed_s: float = 0.0  # seconds since the run started (monotonic clock)


class RunResult(BaseModel):
    verdict: Verdict | None
    stop_reason: StopReason
    steps: int
    events: list[Event]
    usage: Usage
    duration_s: float


@dataclass
class ToolContext:
    """Per-run state handed to tools and tool hooks.

    ``skills`` maps skill name to markdown body, so ``load_skill`` stays a plain
    ``@tool`` function without a factory or closure.
    """

    root: Path
    run_id: str
    skills: Mapping[str, str] = field(default_factory=dict)
    call_counts: dict[str, int] = field(default_factory=dict)
    tool: str = ""
    args: dict[str, Any] = field(default_factory=dict)

    def begin_call(self, call: ToolCall) -> None:
        """Make the call visible to tool hooks and count it (blocked calls count too).

        ``tool`` and ``args`` are only valid while that call is being processed.
        """
        self.tool = call.name
        self.args = call.args
        self.call_counts[call.name] = self.call_counts.get(call.name, 0) + 1


@dataclass(frozen=True)
class RunBudget:
    """Limits of one run: model calls and accumulated pre-hook blocks."""

    max_steps: int
    max_blocks: int


@dataclass(frozen=True)
class ToolOutcome:
    """What the model sees for one tool call; ``error`` is set when it is an ``ERROR[...]``."""

    text: str
    error: ErrorCode | None = None


@dataclass
class RunState:
    """Mutable record of one run, kept outside the loop so it survives an exception."""

    system: str = ""
    messages: list[dict[str, Any]] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    steps: int = 0
    verdict: Verdict | None = None
    started: float = field(default_factory=time.monotonic)

    def note(self, type_: EventType, tool: str | None = None, **fields: Any) -> None:
        elapsed = round(time.monotonic() - self.started, 3)
        self.events.append(
            Event(step=self.steps, type=type_, tool=tool, elapsed_s=elapsed, **fields)
        )

    def result(self, stop_reason: StopReason) -> RunResult:
        return RunResult(
            verdict=self.verdict,
            stop_reason=stop_reason,
            steps=self.steps,
            events=self.events,
            usage=self.usage,
            duration_s=time.monotonic() - self.started,
        )

    def record_model(self, response: LLMResponse) -> None:
        self.usage = Usage(
            input_tokens=self.usage.input_tokens + response.usage.input_tokens,
            output_tokens=self.usage.output_tokens + response.usage.output_tokens,
        )
        self.note(EventType.MODEL, result=response.text, usage=response.usage)
