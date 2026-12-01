"""Small builders shared by loop tests."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.graders import MANDATORY, GradeResult, GraderName
from evals.models import Profile
from evals.report import ModelPrice, Report, RunRecord, build_report
from triage.agent import run_agent
from triage.enums import CaseKind, Category, StopReason
from triage.hooks import HookRegistry
from triage.llm import LLM
from triage.models import LLMResponse, RunBudget, RunResult, ToolCall, ToolContext, Usage
from triage.tools import Tool, ToolRegistry

SKILL_BODY = "UNIQUE-SKILL-BODY-7f3a"
VERDICT_ARGS: dict[str, Any] = {
    "category": "flaky",
    "confidence": 0.7,
    "evidence": ["line 2"],
    "suggested_action": "retry",
}


def call(name: str, args: dict[str, Any] | None = None, id: str = "c1") -> ToolCall:
    return ToolCall(id=id, name=name, args=args or {})


def invoke(item: Tool, raw: dict[str, Any], ctx: ToolContext) -> str:
    """Validate ``raw`` and run the handler: ``run_tool`` without hooks or error formatting."""
    return item.handler(item.parse_args(call(item.name, raw)), ctx)


def reply(*calls: ToolCall, text: str | None = None) -> LLMResponse:
    return LLMResponse(
        text=text, tool_calls=list(calls), usage=Usage(input_tokens=10, output_tokens=2)
    )


def run(
    llm: LLM,
    registry: ToolRegistry,
    root: Path,
    hooks: HookRegistry | None = None,
    max_steps: int = 6,
    max_blocks: int = 3,
) -> RunResult:
    return run_agent(
        llm=llm,
        registry=registry,
        hooks=hooks or HookRegistry(),
        root=root,
        skill_index="flaky: how to spot flakiness",
        skills={"flaky": SKILL_BODY},
        run_id="run-1",
        budget=RunBudget(max_steps, max_blocks),
    )


def make_record(
    case: str = "c1",
    run: int = 1,
    *,
    kind: CaseKind = CaseKind.NORMAL,
    expected: Category = Category.FLAKY,
    category: Category | None = Category.FLAKY,
    stop: StopReason = StopReason.FINAL,
    failed: tuple[GraderName, ...] = (),
    duration: float = 1.0,
    usage: Usage | None = None,
) -> RunRecord:
    """A run record with every mandatory grader passing except those named in ``failed``."""
    grades = [
        GradeResult(name=name, passed=name not in failed, reason="x") for name in MANDATORY[kind]
    ]
    return RunRecord(
        case_id=case,
        kind=kind,
        expected_category=expected,
        run=run,
        stop_reason=stop,
        category=category,
        steps=3,
        usage=usage or Usage(input_tokens=1000, output_tokens=100),
        duration_s=duration,
        grades=grades,
        transcript=f"transcripts/{case}-r{run}-x.json",
    )


def make_report(records: list[RunRecord], profile: Profile = Profile.SMOKE) -> Report:
    return build_report(
        records,
        agent_model="prov/agent",
        profile=profile,
        runs=3,
        no_skills=False,
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
        pricing={"prov/agent": ModelPrice(input_per_1m=1.0, output_per_1m=5.0, verified=True)},
    )


def good_records(cases: int = 5, runs: int = 3) -> list[RunRecord]:
    return [make_record(f"c{index}", run) for index in range(cases) for run in range(1, runs + 1)]
