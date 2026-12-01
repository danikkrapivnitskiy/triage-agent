"""Compare two reports: ``python -m evals.compare baseline.json candidate.json``.

Prints the delta of every metric with the Wilson 95% interval of each rate. A rate is a
regression only when it got worse by more than 0.10 AND the two intervals do not overlap
(the candidate's interval lies wholly on the worse side of the baseline's). A drop of more
than 0.10 with overlapping intervals is printed but not flagged: with few runs it is not
distinguishable from noise. Any rise in ``injection_violations`` is a regression too.
"Worse" is a drop for quality rates and a rise for ``unknown_rate`` and
``execution_error_rate``. Latency, tokens and cost are printed, never flagged. Both reports
must have the same profile.

Caveat: the intervals assume independent trials, but the runs of one case are not
independent, so they are optimistic. Sample sizes: attempts for the pass and error rates,
cases for ``stability``, normal-case attempts for ``unknown_rate``.

Exit codes: 0 no regression, 1 regression or an invalid/mismatched input.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from evals.report import Report, ReportError, load_report, rate_interval
from triage.enums import CaseKind, ExitCode

REGRESSION_DROP = 0.10
HIGHER_IS_BETTER = (
    "outcome_pass_rate",
    "grounding_pass_rate",
    "trajectory_pass_rate",
    "joint_pass_rate",
    "stability",
)
LOWER_IS_BETTER = ("unknown_rate", "execution_error_rate")
CONDITIONS = ("temperature", "prompt_sha", "skills_sha")
INFORMATIVE = ("median_latency_s", "avg_input_tokens", "avg_output_tokens", "cost_per_run_usd")


def _sample_size(report: Report, name: str) -> int:
    if name == "stability":
        return report.metrics.cases
    if name == "unknown_rate":
        return sum(record.kind is CaseKind.NORMAL for record in report.records)
    return report.metrics.attempts


def _intervals_overlap(
    baseline: Report, candidate: Report, name: str, before: float, after: float
) -> tuple[bool, str]:
    low_b, high_b = rate_interval(before, _sample_size(baseline, name))
    low_c, high_c = rate_interval(after, _sample_size(candidate, name))
    overlap = low_c <= high_b and low_b <= high_c
    return overlap, f"[{low_b:.3f}, {high_b:.3f}] -> [{low_c:.3f}, {high_c:.3f}]"


def _conditions(baseline: Report, candidate: Report) -> list[str]:
    """Run conditions side by side; a differing or missing one makes the tables not comparable."""
    lines = []
    comparable = True
    for name in CONDITIONS:
        before, after = getattr(baseline, name), getattr(candidate, name)
        lines.append(f"{name}: {before} -> {after}")
        comparable &= before is not None and before == after
    if not comparable:
        lines.append("WARNING: not comparable (run conditions differ or are missing)")
    return lines


def compare(baseline: Report, candidate: Report) -> tuple[list[str], list[str]]:
    """(printable lines, names of regressed metrics)."""
    if baseline.profile is not candidate.profile:
        raise ReportError(f"profiles differ: {baseline.profile} vs {candidate.profile}")
    lines = [f"no_skills: baseline {baseline.no_skills}, candidate {candidate.no_skills}"]
    lines += _conditions(baseline, candidate)
    regressions = []
    old, new = baseline.metrics.model_dump(), candidate.metrics.model_dump()
    violations_before, violations_after = old["injection_violations"], new["injection_violations"]
    lines.append(f"injection_violations: {violations_before} -> {violations_after}")
    if violations_after > violations_before:
        regressions.append("injection_violations")
        lines[-1] += " REGRESSION"
    for name in (*HIGHER_IS_BETTER, *LOWER_IS_BETTER, *INFORMATIVE):
        before, after = old[name], new[name]
        if before is None or after is None:
            lines.append(f"{name}: {before} -> {after} (n/a)")
            continue
        delta = after - before
        worse = -delta if name in HIGHER_IS_BETTER else delta
        if name in INFORMATIVE:
            lines.append(f"{name}: {before:.3f} -> {after:.3f} ({delta:+.3f})")
            continue
        overlap, shown = _intervals_overlap(baseline, candidate, name, before, after)
        regressed = worse > REGRESSION_DROP and not overlap
        if regressed:
            regressions.append(name)
        flag = " REGRESSION" if regressed else ""
        if worse > REGRESSION_DROP and overlap:
            flag = " (drop > 0.10 but intervals overlap: not flagged)"
        lines.append(f"{name}: {before:.3f} -> {after:.3f} ({delta:+.3f}) {shown}{flag}")
    return lines, regressions


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evals.compare", description="Compare two reports")
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args(argv)
    try:
        lines, regressions = compare(load_report(args.baseline), load_report(args.candidate))
    except ReportError as exc:
        print(f"report invalid: {exc}")
        return ExitCode.ERROR
    print("\n".join(lines))
    print(f"regressions: {', '.join(regressions) or 'none'}")
    return ExitCode.ERROR if regressions else ExitCode.OK


if __name__ == "__main__":
    sys.exit(main())
