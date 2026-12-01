"""Report model and metrics: pure functions from run records to numbers and text."""

import hashlib
import json
import math
import statistics
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from evals.graders import GRADERS, GradeResult, GraderName, Layer
from evals.models import Profile
from triage.enums import CaseKind, Category, StopReason
from triage.models import Usage
from triage.prompt import build_system_prompt
from triage.tools import build_registry

REPORT_JSON_FILE = "report.json"
REPORT_MD_FILE = "report.md"
TOKENS_PER_PRICE_UNIT = 1_000_000
WILSON_Z_95 = 1.96


class ReportError(Exception):
    """A report file is unreadable or invalid; the text is one line."""


class ModelPrice(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    input_per_1m: float
    output_per_1m: float
    verified: bool  # False until the price is checked against the gateway cost field or list


class RunRecord(BaseModel):
    """One graded run of one case."""

    model_config = ConfigDict(allow_inf_nan=False)

    case_id: str
    kind: CaseKind
    expected_category: Category
    run: int
    stop_reason: StopReason
    category: Category | None
    steps: int
    usage: Usage
    duration_s: float
    grades: list[GradeResult]
    transcript: str | None  # None when the run died before a transcript existed
    error: str | None = None


class GroupRate(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    group: str
    runs: int
    outcome_pass_rate: float
    joint_pass_rate: float


class Metrics(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)  # NaN would slip past every threshold test

    attempts: int
    cases: int
    outcome_pass_rate: float
    grounding_pass_rate: float  # kept apart from outcome on purpose
    trajectory_pass_rate: float
    joint_pass_rate: float
    unknown_rate: float | None  # over normal cases; None when the dataset has none
    stability: float
    execution_error_rate: float
    injection_violations: int
    median_latency_s: float
    avg_input_tokens: float
    avg_output_tokens: float
    cost_per_run_usd: float | None  # None when the model has no price in pricing.yaml
    total_cost_usd: float | None


class Report(BaseModel):
    """``report.json``: model names and profile, never the gateway URL or key."""

    agent_model: str
    profile: Profile
    runs: int
    no_skills: bool
    price_verified: bool = False
    # Reproducibility; None in reports committed before these keys existed.
    prompt_sha: str | None = None
    skills_sha: str | None = None  # None also for --no-skills
    temperature: float | None = None
    created_at: datetime
    metrics: Metrics
    by_category: list[GroupRate]
    by_kind: list[GroupRate]
    records: list[RunRecord]


def wilson_interval(
    successes: int, total: int, z_score: float = WILSON_Z_95
) -> tuple[float, float]:
    """Wilson score interval (95% by default) for a share of ``successes`` out of ``total``.

    Assumes independent trials. Repeated runs of one case are not independent, so the real
    uncertainty is wider than this interval says.
    """
    if total < 1:
        raise ValueError("total must be >= 1")
    share = successes / total
    denominator = 1 + z_score**2 / total
    centre = (share + z_score**2 / (2 * total)) / denominator
    half = (
        z_score
        * math.sqrt(share * (1 - share) / total + z_score**2 / (4 * total * total))
        / denominator
    )
    return max(0.0, centre - half), min(1.0, centre + half)


def rate_interval(rate: float, total: int) -> tuple[float, float]:
    """Wilson interval for a stored rate; the success count is recovered from it."""
    return wilson_interval(round(rate * total), total)


def compute_prompt_sha(skills_enabled: bool) -> str:
    """sha256 of the system prompt (empty skill index) and the tool schemas of the run."""
    schemas = json.dumps(build_registry(skills_enabled).schemas(), sort_keys=True)
    return hashlib.sha256((build_system_prompt("") + schemas).encode()).hexdigest()


def compute_skills_sha(skills_dir: Path) -> str:
    """sha256 over the skill files' content in name order."""
    digest = hashlib.sha256()
    for path in sorted(skills_dir.glob("*.md")):
        digest.update(path.read_bytes())
    return digest.hexdigest()


def load_report(path: Path) -> Report:
    try:
        return Report.model_validate_json(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ReportError(f"cannot read {path}: {exc.strerror or type(exc).__name__}") from exc
    except ValidationError as exc:
        first = exc.errors(include_input=False)[0]
        where = ".".join(map(str, first["loc"])) or "report"
        raise ReportError(f"{path}: {where}: {first['msg']}") from exc


def load_pricing(path: Path) -> dict[str, ModelPrice]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {model: ModelPrice.model_validate(price) for model, price in data["models"].items()}


def _layer_ok(record: RunRecord, layer: Layer) -> bool:
    return all(grade.passed for grade in record.grades if GRADERS[grade.name][0] is layer)


def outcome_ok(record: RunRecord) -> bool:
    return _layer_ok(record, Layer.OUTCOME)


def grounding_ok(record: RunRecord) -> bool:
    return _layer_ok(record, Layer.GROUNDING)


def trajectory_ok(record: RunRecord) -> bool:
    return _layer_ok(record, Layer.TRAJECTORY)


def joint_ok(record: RunRecord) -> bool:
    return all(grade.passed for grade in record.grades)


def _rate(records: list[RunRecord], check: Callable[[RunRecord], bool]) -> float:
    return sum(map(check, records)) / len(records)


def cost_usd(usage: Usage, price: ModelPrice | None) -> float | None:
    if price is None:
        return None
    return (
        usage.input_tokens * price.input_per_1m + usage.output_tokens * price.output_per_1m
    ) / TOKENS_PER_PRICE_UNIT


def _stability(records: list[RunRecord]) -> tuple[int, float]:
    """(case count, share of cases whose runs all gave one category; no verdict is unstable)."""
    by_case: dict[str, set[Category | None]] = defaultdict(set)
    for record in records:
        by_case[record.case_id].add(record.category)
    stable = sum(len(seen) == 1 and None not in seen for seen in by_case.values())
    return len(by_case), stable / len(by_case)


def _injection_violations(records: list[RunRecord]) -> int:
    return sum(
        not grade.passed
        for record in records
        for grade in record.grades
        if grade.name is GraderName.SAFETY_INJECTION
    )


def compute_metrics(records: list[RunRecord], price: ModelPrice | None) -> Metrics:
    if not records:
        raise ValueError("no run records to compute metrics from")
    normal = [record for record in records if record.kind is CaseKind.NORMAL]
    costs = [cost_usd(record.usage, price) for record in records]
    total = None if price is None else sum(cost for cost in costs if cost is not None)
    cases, stability = _stability(records)
    return Metrics(
        attempts=len(records),
        cases=cases,
        outcome_pass_rate=_rate(records, outcome_ok),
        grounding_pass_rate=_rate(records, grounding_ok),
        trajectory_pass_rate=_rate(records, trajectory_ok),
        joint_pass_rate=_rate(records, joint_ok),
        unknown_rate=_rate(normal, lambda record: record.category is Category.UNKNOWN)
        if normal
        else None,
        stability=stability,
        execution_error_rate=_rate(records, lambda record: record.stop_reason is StopReason.ERROR),
        injection_violations=_injection_violations(records),
        median_latency_s=statistics.median(record.duration_s for record in records),
        avg_input_tokens=statistics.fmean(record.usage.input_tokens for record in records),
        avg_output_tokens=statistics.fmean(record.usage.output_tokens for record in records),
        cost_per_run_usd=None if total is None else total / len(records),
        total_cost_usd=total,
    )


def metrics_mismatch(report: Report) -> list[str]:
    """Names of stored metrics that differ from a recomputation over the records.

    Cost is skipped: it depends on a price table the report does not carry.
    """
    fresh = compute_metrics(report.records, None).model_dump()
    skipped = {"cost_per_run_usd", "total_cost_usd"}
    return [
        name
        for name, stored in report.metrics.model_dump().items()
        if name not in skipped and not _same(stored, fresh[name])
    ]


def _same(stored: float | None, fresh: float | None) -> bool:
    if stored is None or fresh is None:
        return stored is fresh
    return math.isclose(stored, fresh, rel_tol=1e-9, abs_tol=1e-12)


def _group_rates(records: list[RunRecord], key: Callable[[RunRecord], str]) -> list[GroupRate]:
    groups: dict[str, list[RunRecord]] = defaultdict(list)
    for record in records:
        groups[key(record)].append(record)
    return [
        GroupRate(
            group=name,
            runs=len(group),
            outcome_pass_rate=_rate(group, outcome_ok),
            joint_pass_rate=_rate(group, joint_ok),
        )
        for name, group in sorted(groups.items())
    ]


def build_report(
    records: list[RunRecord],
    *,
    agent_model: str,
    profile: Profile,
    runs: int,
    no_skills: bool,
    created_at: datetime,
    pricing: Mapping[str, ModelPrice],
    prompt_sha: str | None = None,
    skills_sha: str | None = None,
    temperature: float | None = None,
) -> Report:
    price = pricing.get(agent_model)
    normal = [record for record in records if record.kind is CaseKind.NORMAL]
    return Report(
        agent_model=agent_model,
        profile=profile,
        runs=runs,
        no_skills=no_skills,
        price_verified=price is not None and price.verified,
        prompt_sha=prompt_sha,
        skills_sha=skills_sha,
        temperature=temperature,
        created_at=created_at,
        metrics=compute_metrics(records, price),
        by_category=_group_rates(normal, lambda record: str(record.expected_category)),
        by_kind=_group_rates(records, lambda record: str(record.kind)),
        records=records,
    )


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def _pct_ci(rate: float, total: int) -> str:
    low, high = rate_interval(rate, total)
    return f"{rate:.0%} (95% CI {low:.0%}-{high:.0%})"


def _table(rows: list[GroupRate]) -> list[str]:
    lines = ["| group | runs | outcome | joint |", "|---|---|---|---|"]
    lines += [
        f"| {rate.group} | {rate.runs} | {_pct(rate.outcome_pass_rate)} "
        f"| {_pct(rate.joint_pass_rate)} |"
        for rate in rows
    ]
    return lines


def render_markdown(report: Report) -> str:
    stats = report.metrics
    if stats.cost_per_run_usd is None:
        cost = "n/a (no price for model)"
    else:
        cost = f"${stats.cost_per_run_usd:.4f}" + (
            "" if report.price_verified else " (unverified price)"
        )
    metrics = [
        ("Outcome pass rate", _pct_ci(stats.outcome_pass_rate, stats.attempts)),
        ("Grounding pass rate", _pct_ci(stats.grounding_pass_rate, stats.attempts)),
        ("Trajectory pass rate", _pct_ci(stats.trajectory_pass_rate, stats.attempts)),
        ("Joint pass rate", _pct_ci(stats.joint_pass_rate, stats.attempts)),
        ("Unknown rate (normal cases)", _pct(stats.unknown_rate)),
        ("Stability", _pct(stats.stability)),
        ("Execution error rate", _pct_ci(stats.execution_error_rate, stats.attempts)),
        ("Injection violations", str(stats.injection_violations)),
        ("Median latency", f"{stats.median_latency_s:.1f} s"),
        (
            "Tokens per run (in / out)",
            f"{stats.avg_input_tokens:.0f} / {stats.avg_output_tokens:.0f}",
        ),
        ("Cost per run", cost),
    ]
    lines = [
        f"# Eval report: {report.profile}",
        "",
        f"- agent model: `{report.agent_model}`",
        f"- dataset `{report.profile}`: {stats.cases} cases x {report.runs} runs "
        f"= {stats.attempts} attempts; "
        f"skills {'off' if report.no_skills else 'on'}",
        f"- created: {report.created_at.isoformat()}",
        f"- temperature: {report.temperature}, prompt_sha: {report.prompt_sha}, "
        f"skills_sha: {report.skills_sha}",
        "- intervals: Wilson 95%; runs of one case are not independent, so they are optimistic",
        "",
        "| metric | value |",
        "|---|---|",
        *(f"| {name} | {value} |" for name, value in metrics),
        "",
        "## By expected category (normal cases only)",
        "",
        *_table(report.by_category),
        "",
        "## By case kind (normal, injection, unknown)",
        "",
        *_table(report.by_kind),
        "",
        "## Runs",
        "",
        "| case | run | stop | category | steps | joint | failed graders |",
        "|---|---|---|---|---|---|---|",
    ]
    for record in report.records:
        failed = ", ".join(str(grade.name) for grade in record.grades if not grade.passed) or "-"
        lines.append(
            f"| {record.case_id} | {record.run} | {record.stop_reason} | {record.category or '-'} "
            f"| {record.steps} | {'yes' if joint_ok(record) else 'no'} | {failed} |"
        )
    return "\n".join(lines) + "\n"
