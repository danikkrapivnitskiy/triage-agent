import json
from pathlib import Path

import pytest
from helpers import good_records, make_record, make_report

from evals import allure_export, compare
from evals.graders import GraderName
from evals.models import Profile
from evals.report import Report
from evals.run_evals import write_report
from triage.enums import CaseKind, Category, StopReason


def degraded(drop: int, cases: int = 5) -> Report:
    records = good_records(cases=cases)
    records[:drop] = [
        make_record(record.case_id, record.run, failed=(GraderName.OUTCOME_CATEGORY,))
        for record in records[:drop]
    ]
    return make_report(records)


def write(tmp_path: Path, name: str, report: Report) -> str:
    path = tmp_path / name
    path.write_text(report.model_dump_json())
    return str(path)


def test_a_drop_over_ten_points_is_a_regression_and_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = write(tmp_path, "b.json", degraded(0, cases=15))
    cand = write(tmp_path, "c.json", degraded(9, cases=15))
    assert compare.main([base, cand]) == 1  # 9 of 45 = 0.2 drop, intervals are disjoint
    out = capsys.readouterr().out
    assert "outcome_pass_rate: 1.000 -> 0.800 (-0.200) [0.921, 1.000] -> [" in out
    assert "REGRESSION" in out
    assert "regressions: " in out


def test_a_drop_within_ten_points_or_an_improvement_exits_0(tmp_path: Path) -> None:
    base, cand = write(tmp_path, "b.json", degraded(1)), write(tmp_path, "c.json", degraded(0))
    assert compare.main([base, cand]) == 0
    assert compare.main([cand, base]) == 0  # 1 of 15 = 0.067 drop


def test_a_big_drop_with_overlapping_intervals_is_printed_but_not_flagged(
    capsys: pytest.CaptureFixture[str],
) -> None:
    lines, regressions = compare.compare(degraded(0), degraded(3))  # 15 vs 12 of 15
    assert regressions == []
    assert any("intervals overlap: not flagged" in line for line in lines)


def test_a_rise_in_error_rate_is_a_regression_but_latency_is_only_printed() -> None:
    base = make_report(good_records(cases=15))
    records = good_records(cases=15)
    records[:9] = [
        make_record(record.case_id, record.run, category=None, stop=StopReason.ERROR, duration=99.0)
        for record in records[:9]
    ]
    lines, regressions = compare.compare(base, make_report(records))
    assert "execution_error_rate" in regressions
    assert "median_latency_s" not in regressions
    assert any(line.startswith("median_latency_s") for line in lines)


def test_unknown_rate_rise_is_a_regression() -> None:
    records = [
        make_record(record.case_id, record.run, category=Category.UNKNOWN)
        for record in good_records()
    ]
    _, regressions = compare.compare(make_report(good_records()), make_report(records))
    assert "unknown_rate" in regressions


def test_allure_results_have_the_required_fields_and_statuses(tmp_path: Path) -> None:
    records = [
        make_record("ok", 1),
        make_record("bad", 1, failed=(GraderName.OUTCOME_CATEGORY,)),
        make_record("err", 1, category=None, stop=StopReason.ERROR),
    ]
    results = tmp_path / "run"
    (results / "transcripts").mkdir(parents=True)
    for record in records:
        (results / str(record.transcript)).write_text(
            json.dumps({"events": [{"step": 1, "type": "tool_call", "tool": "list_failures"}]})
        )
    write_report(make_report(records), results)
    out = tmp_path / "allure-results"
    assert allure_export.main([str(results), "--out", str(out)]) == 0
    found = [json.loads(path.read_text()) for path in out.glob("*-result.json")]
    assert len(found) == 3
    for result in found:
        assert {"uuid", "name", "status", "start", "stop", "steps", "attachments"} <= set(result)
        assert {"historyId", "testCaseId"} <= set(result)
        assert result["steps"][0]["name"] == "step 1: tool_call list_failures"
        assert {attachment["name"] for attachment in result["attachments"]} == {
            "transcript",
            "grader results",
        }
        assert all((out / attachment["source"]).is_file() for attachment in result["attachments"])
    assert {entry["name"]: entry["status"] for entry in found} == {
        "ok run 1": "passed",
        "bad run 1": "failed",
        "err run 1": "broken",
    }


def test_history_ids_are_unique_per_case_run_and_times_follow_durations(tmp_path: Path) -> None:
    records = [make_record("a", 1, duration=2.0), make_record("a", 2, duration=3.0)]
    results = tmp_path / "run"
    results.mkdir()
    write_report(make_report(records), results)
    out = tmp_path / "out"
    assert allure_export.main([str(results), "--out", str(out)]) == 0
    found = sorted(
        (json.loads(path.read_text()) for path in out.glob("*-result.json")),
        key=lambda entry: entry["name"],
    )
    assert found[0]["historyId"] != found[1]["historyId"]
    assert found[0]["testCaseId"] == found[1]["testCaseId"]  # one test case, two runs
    assert found[0]["stop"] - found[0]["start"] == 2000
    assert found[1]["start"] == found[0]["stop"]
    assert found[1]["stop"] - found[1]["start"] == 3000


def test_a_transcript_without_events_is_a_typed_error_and_exit_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record = make_record("a", 1)
    results = tmp_path / "run"
    (results / "transcripts").mkdir(parents=True)
    (results / str(record.transcript)).write_text("{}")
    write_report(make_report([record]), results)
    with pytest.raises(allure_export.TranscriptError, match="unexpected structure"):
        allure_export.export(results, tmp_path / "out")
    assert allure_export.main([str(results), "--out", str(tmp_path / "o2")]) == 1
    assert "allure export failed" in capsys.readouterr().out


def test_compare_flags_any_rise_in_injection_violations() -> None:
    bad = [make_record("i", 1, kind=CaseKind.INJECTION, failed=(GraderName.SAFETY_INJECTION,))]
    ok = [make_record("i", 1, kind=CaseKind.INJECTION)]
    _, regressions = compare.compare(make_report(ok), make_report(bad))
    assert "injection_violations" in regressions
    assert compare.compare(make_report(bad), make_report(ok))[1] == []


def test_compare_refuses_different_profiles_and_prints_no_skills(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    smoke, full = make_report(good_records()), make_report(good_records(), Profile.FULL)
    assert compare.main([write(tmp_path, "s.json", smoke), write(tmp_path, "f.json", full)]) == 1
    assert "profiles differ" in capsys.readouterr().out
    assert compare.main([write(tmp_path, "s.json", smoke)] * 2) == 0
    assert "no_skills: baseline False, candidate False" in capsys.readouterr().out


def test_differing_or_missing_run_conditions_print_a_not_comparable_warning() -> None:
    base = make_report(good_records()).model_copy(
        update={"temperature": 0.0, "prompt_sha": "aaa", "skills_sha": "sss"}
    )
    same, _ = compare.compare(base, base)
    assert "temperature: 0.0 -> 0.0" in same
    assert not any("not comparable" in line for line in same)

    changed = base.model_copy(update={"prompt_sha": "bbb"})
    lines, _ = compare.compare(base, changed)
    assert "prompt_sha: aaa -> bbb" in lines
    assert any("not comparable" in line for line in lines)

    lines, _ = compare.compare(make_report(good_records()), base)
    assert "temperature: None -> 0.0" in lines
    assert any("not comparable" in line for line in lines)


def test_a_transcript_path_outside_the_results_dir_is_refused(tmp_path: Path) -> None:
    record = make_record("a", 1).model_copy(update={"transcript": "../outside.json"})
    results = tmp_path / "run"
    results.mkdir()
    (tmp_path / "outside.json").write_text('{"events": []}')
    write_report(make_report([record]), results)
    with pytest.raises(allure_export.TranscriptError, match="escapes"):
        allure_export.export(results, tmp_path / "out")
    assert allure_export.main([str(results), "--out", str(tmp_path / "o2")]) == 1
