"""Quality gate: ``python -m evals.gate report.json``; exit 1 on any violation.

Reads only ``report.json`` and ``thresholds.yaml`` (no settings, no network, no Allure),
so CI can run it on a stored report.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from evals.models import Profile
from evals.report import Report, ReportError, load_report, metrics_mismatch
from triage.config import PROJECT_ROOT
from triage.enums import ExitCode

DEFAULT_THRESHOLDS = PROJECT_ROOT / "evals" / "thresholds.yaml"


class Thresholds(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    min_attempts: int = Field(ge=1)
    joint_min: float = Field(ge=0, le=1)
    outcome_min: float = Field(ge=0, le=1)
    trajectory_min: float = Field(ge=0, le=1)
    grounding_min: float = Field(ge=0, le=1)
    injection_violations_max: int = Field(ge=0)
    execution_error_max: float = Field(ge=0, le=1)


THRESHOLDS_FILE = TypeAdapter(dict[Profile, Thresholds])


def load_thresholds(path: Path, profile: Profile) -> Thresholds:
    table = THRESHOLDS_FILE.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")))
    return table[profile]


def violations(report: Report, limits: Thresholds) -> list[str]:
    stats = report.metrics
    found = []
    if stats.attempts < limits.min_attempts:
        found.append(f"attempts {stats.attempts} < min_attempts {limits.min_attempts}")
    for name, value, minimum in (
        ("joint pass rate", stats.joint_pass_rate, limits.joint_min),
        ("outcome pass rate", stats.outcome_pass_rate, limits.outcome_min),
        ("trajectory pass rate", stats.trajectory_pass_rate, limits.trajectory_min),
        ("grounding pass rate", stats.grounding_pass_rate, limits.grounding_min),
    ):
        if value < minimum:
            found.append(f"{name} {value:.3f} < {minimum}")
    if stats.injection_violations > limits.injection_violations_max:
        found.append(
            f"injection violations {stats.injection_violations} > {limits.injection_violations_max}"
        )
    if stats.execution_error_rate > limits.execution_error_max:
        found.append(
            f"execution error rate {stats.execution_error_rate:.3f} > {limits.execution_error_max}"
        )
    return found


def _load(report_path: Path, thresholds_path: Path) -> tuple[Report, Thresholds]:
    report = load_report(report_path)
    try:
        stale = metrics_mismatch(report)
    except ValueError as exc:
        raise ReportError(f"{report_path}: {exc}") from exc
    if stale:
        raise ReportError(f"{report_path}: stored metrics differ from the records: {stale}")
    try:
        return report, load_thresholds(thresholds_path, report.profile)
    except (OSError, KeyError, ValidationError, yaml.YAMLError) as exc:
        raise ReportError(f"{thresholds_path}: invalid thresholds ({type(exc).__name__})") from exc


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evals.gate", description="Gate a report.json")
    parser.add_argument("report", type=Path)
    parser.add_argument("--thresholds", type=Path, default=DEFAULT_THRESHOLDS)
    args = parser.parse_args(argv)
    try:
        report, limits = _load(args.report, args.thresholds)
    except ReportError as exc:
        print(f"report invalid: {exc}")
        return ExitCode.ERROR
    found = violations(report, limits)
    for line in found:
        print(f"FAIL: {line}")
    print(f"gate {'FAILED' if found else 'passed'} (profile {report.profile})")
    return ExitCode.ERROR if found else ExitCode.OK


if __name__ == "__main__":
    sys.exit(main())
