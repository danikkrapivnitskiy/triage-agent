"""Optional Allure layer: write ``allure-results/*-result.json`` by hand (no dependency).

``python -m evals.allure_export <results dir>``; each case-run is one test. ``gate.py``
never depends on this module.
"""

import argparse
import hashlib
import json
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from evals.report import REPORT_JSON_FILE, Report, ReportError, RunRecord, joint_ok, load_report
from triage.enums import EventType, ExitCode, StopReason


class TranscriptError(Exception):
    """A transcript file lacks the structure the export needs."""


def _md5(text: str) -> str:
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()


def _status(record: RunRecord) -> str:
    if record.stop_reason is StopReason.ERROR:
        return "broken"
    return "passed" if joint_ok(record) else "failed"


def _attach(content: str, name: str, out: Path) -> dict[str, str]:
    source = f"{uuid.uuid4()}-attachment.json"
    (out / source).write_text(content, encoding="utf-8")
    return {"name": name, "source": source, "type": "application/json"}


def _contained(results_dir: Path, relative: str) -> Path:
    """The transcript path, refused when it points outside ``results_dir``."""
    path = (results_dir / relative).resolve()
    if not path.is_relative_to(results_dir.resolve()):
        raise TranscriptError(f"transcript path escapes the results directory: {relative}")
    return path


def _is_failure(event: dict[str, Any]) -> bool:
    return bool(event["type"] == EventType.ERROR or event.get("error"))


def _steps(transcript: Path) -> list[dict[str, Any]]:
    if not transcript.is_file():
        return []
    try:
        events = json.loads(transcript.read_text(encoding="utf-8"))["events"]
        return [
            {
                "name": f"step {event['step']}: {event['type']} {event.get('tool') or ''}".strip(),
                "status": "failed" if _is_failure(event) else "passed",
            }
            for event in events
        ]
    except (KeyError, TypeError, ValueError) as exc:
        raise TranscriptError(f"{transcript.name}: unexpected structure ({exc!r})") from exc


def result_for(
    record: RunRecord, report: Report, results_dir: Path, out: Path, start_ms: int
) -> dict[str, Any]:
    transcript = _contained(results_dir, record.transcript or "")
    grades = json.dumps([grade.model_dump(mode="json") for grade in record.grades], indent=2)
    failed = [f"{grade.name}: {grade.reason}" for grade in record.grades if not grade.passed]
    name = f"{record.case_id} run {record.run}"
    case = f"{report.profile}.{record.case_id}"
    return {
        "uuid": str(uuid.uuid4()),
        "historyId": _md5(f"{case}.{record.run}"),
        "testCaseId": _md5(case),
        "name": name,
        "fullName": f"{report.profile}.{name}",
        "status": _status(record),
        "statusDetails": {"message": record.error or "; ".join(failed)},
        "start": start_ms,
        "stop": start_ms + int(record.duration_s * 1000),
        "steps": _steps(transcript),
        "attachments": [
            _attach(
                transcript.read_text(encoding="utf-8") if transcript.is_file() else "null",
                "transcript",
                out,
            ),
            _attach(grades, "grader results", out),
        ],
        "labels": [{"name": "suite", "value": str(report.profile)}],
    }


def export(results_dir: Path, out: Path) -> int:
    report = load_report(results_dir / REPORT_JSON_FILE)
    out.mkdir(parents=True, exist_ok=True)
    clock = int(report.created_at.timestamp() * 1000)  # runs laid out one after another
    for record in report.records:
        result = result_for(record, report, results_dir, out, clock)
        clock = result["stop"]
        (out / f"{result['uuid']}-result.json").write_text(
            json.dumps(result, indent=2), encoding="utf-8"
        )
    return len(report.records)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evals.allure_export")
    parser.add_argument("results_dir", type=Path)
    parser.add_argument("--out", type=Path, default=Path("allure-results"))
    args = parser.parse_args(argv)
    try:
        print(f"wrote {export(args.results_dir, args.out)} results to {args.out}")
    except (ReportError, TranscriptError, OSError) as exc:
        print(f"allure export failed: {exc}")
        return ExitCode.ERROR
    return ExitCode.OK


if __name__ == "__main__":
    sys.exit(main())
