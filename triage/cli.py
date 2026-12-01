"""``triage run``: the process boundary. Only ``main`` unpacks ``Settings``."""

import argparse
import sys
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path
from typing import NoReturn

from pydantic import ValidationError

from triage.config import Settings, load_settings
from triage.enums import STOP_REASON_EXIT_CODE, EventType, ExitCode, StopReason
from triage.factory import make_gateway, run_with_settings
from triage.llm import GatewayLLM
from triage.models import RunResult
from triage.skills import SkillError

OPERATION_ID = "triage:run"


def summarize(result: RunResult) -> str:
    verdict = result.verdict
    lines = [
        f"stop_reason: {result.stop_reason}",
        f"verdict: {f'{verdict.category} (confidence {verdict.confidence})' if verdict else '-'}",
    ]
    if verdict:
        lines.append(f"action: {verdict.suggested_action}")
    if result.stop_reason is StopReason.ERROR:
        reasons = [
            event.reason
            for event in result.events
            if event.type is EventType.ERROR and event.reason
        ]
        lines.append(f"error: {reasons[-1] if reasons else 'unknown'}")
    lines.append(
        f"steps: {result.steps}, tokens: {result.usage.input_tokens} in / "
        f"{result.usage.output_tokens} out, {result.duration_s:.1f}s"
    )
    return "\n".join(lines)


def report(result: RunResult, runs_dir: Path) -> int:
    """Print the summary and return the process exit code."""
    print(summarize(result))
    print(f"transcript dir: {runs_dir}")
    return STOP_REASON_EXIT_CODE[result.stop_reason]


class _Parser(argparse.ArgumentParser):
    """Usage errors exit with ``ExitCode.ERROR`` like every other failure (argparse uses 2)."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(ExitCode.ERROR, f"{self.prog}: error: {message}\n")


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = _Parser(prog="triage", description="CI failure triage agent")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="triage one failed CI run folder")
    run.add_argument("fixture_dir", type=Path)
    run.add_argument("--max-steps", type=int, default=None, help="model calls (default: settings)")
    run.add_argument("--no-skills", action="store_true", help="no skill index, no load_skill")
    return parser.parse_args(argv)


def _fail(message: str) -> int:
    print(f"triage: {message}", file=sys.stderr)
    return ExitCode.ERROR


def main(
    argv: Sequence[str] | None = None,
    *,
    load_settings: Callable[[], Settings] = load_settings,
    make_gateway: Callable[[Settings, str], GatewayLLM] = make_gateway,
) -> int:
    """``load_settings`` and ``make_gateway`` are injected so tests need no patching."""
    args = parse_args(argv)
    try:
        settings = load_settings()
    except ValidationError as exc:
        fields = sorted(
            {
                ".".join(map(str, error["loc"])) or error["msg"]
                for error in exc.errors(include_input=False)
            }
        )
        return _fail(f"invalid configuration: {'; '.join(fields)} (see .env.example)")
    max_steps = args.max_steps if args.max_steps is not None else settings.max_steps
    if max_steps < 1:
        return _fail("--max-steps must be >= 1")
    gateway = make_gateway(settings, OPERATION_ID)
    try:
        with closing(gateway):
            result = run_with_settings(
                args.fixture_dir,
                llm=gateway,
                settings=settings,
                skills_enabled=not args.no_skills,
                max_steps=max_steps,
                runs_dir=settings.runs_dir,
            )
    except SkillError as exc:
        return _fail(str(exc))
    return report(result, settings.runs_dir)


if __name__ == "__main__":
    sys.exit(main())
