"""Reproducibility metadata, Wilson intervals and event timing."""

import hashlib
import json
from pathlib import Path

import pytest
from helpers import VERDICT_ARGS, call, good_records, make_report, reply, run

from evals.report import (
    compute_prompt_sha,
    compute_skills_sha,
    load_report,
    render_markdown,
    wilson_interval,
)
from triage.config import PROJECT_ROOT
from triage.llm import ScriptedLLM
from triage.tools import build_registry

REPORTS = PROJECT_ROOT / "evals" / "reports"


@pytest.mark.parametrize(
    ("successes", "total", "low", "high"),
    [(0, 45, 0.0, 0.0787), (45, 45, 0.9213, 1.0), (29, 45, 0.4984, 0.7678), (0, 1, 0.0, 0.7935)],
)
def test_wilson_interval_known_values(successes: int, total: int, low: float, high: float) -> None:
    got_low, got_high = wilson_interval(successes, total)
    assert got_low == pytest.approx(low, abs=1e-4)
    assert got_high == pytest.approx(high, abs=1e-4)


def test_wilson_interval_needs_at_least_one_trial() -> None:
    with pytest.raises(ValueError, match="total"):
        wilson_interval(0, 0)


def test_markdown_shows_intervals_next_to_the_point_estimates() -> None:
    text = render_markdown(make_report(good_records(cases=5, runs=3)))
    assert "| Outcome pass rate | 100% (95% CI 80%-100%) |" in text
    assert "| Execution error rate | 0% (95% CI 0%-20%) |" in text
    assert "not independent" in text


def test_reports_without_the_new_keys_still_load_and_new_ones_round_trip(tmp_path: Path) -> None:
    for path in REPORTS.glob("*/report.json"):
        report = load_report(path)
        assert report.prompt_sha is None
        assert report.skills_sha is None
        assert report.temperature is None
    report = make_report(good_records()).model_copy(
        update={"prompt_sha": "a", "skills_sha": "b", "temperature": 0.0}
    )
    path = tmp_path / "r.json"
    path.write_text(report.model_dump_json())
    assert load_report(path) == report
    legacy = json.loads(path.read_text())
    for key in ("prompt_sha", "skills_sha", "temperature"):
        del legacy[key]
    path.write_text(json.dumps(legacy))
    assert load_report(path).temperature is None


def test_prompt_sha_covers_prompt_and_tool_schemas() -> None:
    assert compute_prompt_sha(True) == compute_prompt_sha(True)
    assert len(compute_prompt_sha(True)) == 64
    assert compute_prompt_sha(True) != compute_prompt_sha(False)  # load_skill schema differs


def test_skills_sha_hashes_file_contents_in_name_order(tmp_path: Path) -> None:
    (tmp_path / "b.md").write_text("two")
    (tmp_path / "a.md").write_text("one")
    assert compute_skills_sha(tmp_path) == hashlib.sha256(b"onetwo").hexdigest()
    (tmp_path / "a.md").write_text("changed")
    assert compute_skills_sha(tmp_path) != hashlib.sha256(b"onetwo").hexdigest()


def test_events_carry_non_decreasing_elapsed_seconds(root: Path) -> None:
    llm = ScriptedLLM([reply(call("submit_verdict", VERDICT_ARGS))])
    result = run(llm, build_registry(), root)
    elapsed = [event.elapsed_s for event in result.events]
    assert elapsed == sorted(elapsed)
    assert all(0 <= value <= result.duration_s + 0.001 for value in elapsed)
