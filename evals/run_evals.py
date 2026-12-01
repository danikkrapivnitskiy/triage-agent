"""Eval harness: run every case N times against a real model, grade, write the report.

``python -m evals.run_evals --dataset smoke --runs 3``. Execution errors are recorded
(``stop_reason=error``), never raised and never retried. Pass/fail is ``evals.gate``'s job.

Failure policy: ``run_agent`` already turns any model, tool or hook exception into an error
result. Around it only ``OSError`` (temp dir, fixture copy: the environment, not the code) becomes
an execution-error record for that one run. Anything else is a programming error and propagates,
but every finished run is already appended to ``records.jsonl``, so a paid run is never lost.
Writing into a non-empty ``--out`` is refused.
"""

import argparse
import sys
import tempfile
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from evals.graders import MANDATORY, GradeResult, grade_run
from evals.models import DatasetError, DatasetRow, Profile, copy_visible, load_dataset
from evals.report import (
    REPORT_JSON_FILE,
    REPORT_MD_FILE,
    Report,
    RunRecord,
    build_report,
    compute_prompt_sha,
    compute_skills_sha,
    load_pricing,
    render_markdown,
)
from triage.config import PROJECT_ROOT, Settings, load_settings
from triage.enums import EventType, ExitCode, StopReason
from triage.factory import make_gateway, run_with_settings
from triage.llm import LLM
from triage.models import RunResult, Usage
from triage.skills import SkillError

EVALS_DIR = PROJECT_ROOT / "evals"
OPERATION_ID = "triage:eval"
TRANSCRIPTS_DIR = "transcripts"
RECORDS_FILE = "records.jsonl"
DEFAULT_RUNS = 3

LLMFactory = Callable[[DatasetRow, int], LLM]


def run_name(row: DatasetRow, run: int) -> str:
    """Unique per case and run; it names the temp directory and so the transcript file."""
    return f"{row.id}-r{run}"


def _find_transcript(transcripts: Path, name: str) -> str:
    found = sorted(transcripts.glob(f"{name}-*.json"))
    if len(found) != 1:
        raise RuntimeError(f"expected one transcript for {name}, found {len(found)}")
    return f"{TRANSCRIPTS_DIR}/{found[0].name}"


class OutputNotEmpty(Exception):
    """``--out`` already holds files; reusing it would mix runs and confuse transcript lookup."""


def _execution_error(row: DatasetRow, run: int, exc: OSError) -> RunRecord:
    reason = f"{type(exc).__name__}: {exc.strerror or 'failed'}"
    return RunRecord(
        case_id=row.id,
        kind=row.kind,
        expected_category=row.expected_category,
        run=run,
        stop_reason=StopReason.ERROR,
        category=None,
        steps=0,
        usage=Usage(),
        duration_s=0.0,
        grades=[
            GradeResult(name=name, passed=False, reason="not graded: execution error")
            for name in MANDATORY[row.kind]
        ],
        transcript=None,
        error=reason,
    )


def _error_reason(result: RunResult) -> str | None:
    reasons = [
        event.reason for event in result.events if event.type is EventType.ERROR and event.reason
    ]
    return reasons[-1] if reasons else None


def run_case(
    row: DatasetRow,
    run: int,
    *,
    llm: LLM,
    settings: Settings,
    skills_enabled: bool,
    fixtures_dir: Path,
    out: Path,
) -> RunRecord:
    """One graded run on a fresh temp copy of the visible fixture files."""
    name = run_name(row, run)
    transcripts = out / TRANSCRIPTS_DIR
    with tempfile.TemporaryDirectory(prefix="triage-eval-") as tmp:
        root = Path(tmp) / name
        copy_visible(fixtures_dir / row.fixture, root)
        result = run_with_settings(
            root,
            llm=llm,
            settings=settings,
            skills_enabled=skills_enabled,
            max_steps=settings.max_steps,
            runs_dir=transcripts,
        )
    return RunRecord(
        case_id=row.id,
        kind=row.kind,
        expected_category=row.expected_category,
        run=run,
        stop_reason=result.stop_reason,
        category=result.verdict.category if result.verdict else None,
        steps=result.steps,
        usage=result.usage,
        duration_s=result.duration_s,
        grades=grade_run(row, result),
        transcript=_find_transcript(transcripts, name),
        error=_error_reason(result),
    )


def run_dataset(
    rows: Sequence[DatasetRow],
    *,
    runs: int,
    llm_for: LLMFactory,
    settings: Settings,
    skills_enabled: bool,
    fixtures_dir: Path,
    out: Path,
) -> list[RunRecord]:
    if out.exists() and any(out.iterdir()):
        raise OutputNotEmpty(f"{out} is not empty; pick a new --out")
    out.mkdir(parents=True, exist_ok=True)
    records = []
    for row in rows:
        for run in range(1, runs + 1):
            try:
                record = run_case(
                    row,
                    run,
                    llm=llm_for(row, run),
                    settings=settings,
                    skills_enabled=skills_enabled,
                    fixtures_dir=fixtures_dir,
                    out=out,
                )
            except OSError as exc:
                record = _execution_error(row, run, exc)
            with (out / RECORDS_FILE).open("a", encoding="utf-8") as file:
                file.write(record.model_dump_json() + "\n")
            print(f"{record.case_id} run {run}: {record.stop_reason} {record.category or '-'}")
            records.append(record)
    return records


def write_report(report: Report, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / REPORT_JSON_FILE).write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (out / REPORT_MD_FILE).write_text(render_markdown(report), encoding="utf-8")


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="evals.run_evals", description="Run the live evals")
    parser.add_argument("--dataset", type=Profile, choices=list(Profile), required=True)
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    parser.add_argument("--no-skills", action="store_true", help="skills ablation baseline")
    parser.add_argument("--out", type=Path, default=None, help="default: evals/results/<run_id>")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be >= 1")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        settings = load_settings()
        rows = load_dataset(EVALS_DIR / "dataset" / f"{args.dataset}.jsonl", EVALS_DIR / "fixtures")
        pricing = load_pricing(settings.pricing_path)
    except (ValidationError, DatasetError, OSError) as exc:
        print(f"evals: {type(exc).__name__}: cannot start (check .env and the dataset)")
        if isinstance(exc, DatasetError):
            print(exc)
        return ExitCode.ERROR
    created_at = datetime.now(UTC)
    out = args.out or EVALS_DIR / "results" / f"{args.dataset}-{created_at:%Y%m%dT%H%M%SZ}"
    gateway = make_gateway(settings, OPERATION_ID)
    try:
        with closing(gateway):
            records = run_dataset(
                rows,
                runs=args.runs,
                llm_for=lambda row, run: gateway,
                settings=settings,
                skills_enabled=not args.no_skills,
                fixtures_dir=EVALS_DIR / "fixtures",
                out=out,
            )
    except (SkillError, OutputNotEmpty) as exc:
        print(f"evals: {exc}", file=sys.stderr)
        return ExitCode.ERROR
    report = build_report(
        records,
        agent_model=settings.triage_model,
        profile=args.dataset,
        runs=args.runs,
        no_skills=args.no_skills,
        created_at=created_at,
        pricing=pricing,
        prompt_sha=compute_prompt_sha(not args.no_skills),
        skills_sha=None if args.no_skills else compute_skills_sha(settings.skills_dir),
        temperature=settings.temperature,
    )
    write_report(report, out)
    print(f"report: {out / REPORT_JSON_FILE}")
    return ExitCode.OK


if __name__ == "__main__":
    sys.exit(main())
