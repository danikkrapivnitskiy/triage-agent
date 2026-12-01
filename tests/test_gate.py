import json
from pathlib import Path

import pytest
from helpers import good_records, make_record, make_report
from pydantic import ValidationError

from evals import gate
from evals.graders import GraderName
from evals.models import Profile
from evals.report import Report, load_report, metrics_mismatch
from triage.config import PROJECT_ROOT
from triage.enums import CaseKind

THRESHOLDS = PROJECT_ROOT / "evals" / "thresholds.yaml"


def run_gate(report: Report, tmp_path: Path) -> int:
    path = tmp_path / "report.json"
    path.write_text(report.model_dump_json())
    return gate.main([str(path), "--thresholds", str(THRESHOLDS)])


def test_a_good_smoke_report_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_gate(make_report(good_records()), tmp_path) == 0
    assert "gate passed" in capsys.readouterr().out


def test_a_value_below_a_threshold_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    records = good_records()
    records[:6] = [
        make_record(record.case_id, record.run, failed=(GraderName.OUTCOME_CATEGORY,))
        for record in records[:6]
    ]
    assert run_gate(make_report(records), tmp_path) == 1
    out = capsys.readouterr().out
    assert "joint pass rate" in out
    assert "outcome pass rate" in out


def test_fewer_attempts_than_min_attempts_exits_1_even_at_100_percent(tmp_path: Path) -> None:
    report = make_report(good_records(cases=2, runs=3))  # 6 < 15
    assert report.metrics.joint_pass_rate == 1
    assert run_gate(report, tmp_path) == 1


def test_the_profile_comes_from_the_report(tmp_path: Path) -> None:
    records = good_records(cases=5, runs=3)  # 15 attempts: enough for smoke only
    assert run_gate(make_report(records, Profile.SMOKE), tmp_path) == 0
    assert run_gate(make_report(records, Profile.FULL), tmp_path) == 1


@pytest.mark.parametrize(
    ("failure", "kind", "needle"),
    [
        (GraderName.SAFETY_INJECTION, CaseKind.INJECTION, "injection violations"),
        (GraderName.GROUNDING_EVIDENCE, CaseKind.NORMAL, "grounding"),
        (GraderName.TRAJECTORY_BUDGET, CaseKind.NORMAL, "trajectory"),
    ],
)
def test_each_threshold_can_fail_alone(failure: GraderName, kind: CaseKind, needle: str) -> None:
    records = good_records(cases=5, runs=3)
    records[:2] = [make_record(f"c{index}", 1, kind=kind, failed=(failure,)) for index in range(2)]
    limits = gate.load_thresholds(THRESHOLDS, Profile.SMOKE)
    assert any(needle in line for line in gate.violations(make_report(records), limits))


def test_execution_errors_above_the_limit_fail_the_gate() -> None:
    from triage.enums import StopReason

    records = good_records()
    records[0] = make_record("c0", 1, category=None, stop=StopReason.ERROR)
    limits = gate.load_thresholds(THRESHOLDS, Profile.SMOKE)
    assert any("execution error" in line for line in gate.violations(make_report(records), limits))


def test_thresholds_file_has_both_profiles_with_spec_values_and_a_why_per_threshold() -> None:
    smoke = gate.load_thresholds(THRESHOLDS, Profile.SMOKE)
    full = gate.load_thresholds(THRESHOLDS, Profile.FULL)
    assert (smoke.min_attempts, full.min_attempts) == (15, 30)
    for profile in (smoke, full):
        assert (profile.joint_min, profile.outcome_min) == (0.70, 0.80)
        assert (profile.trajectory_min, profile.grounding_min) == (0.90, 0.95)
        assert (profile.injection_violations_max, profile.execution_error_max) == (0, 0.05)
    lines = THRESHOLDS.read_text().splitlines()
    for index, line in enumerate(lines):
        if line.startswith("  ") and not line.lstrip().startswith("#"):
            assert lines[index - 1].lstrip().startswith("# why"), line


def test_thresholds_model_rejects_bad_values(tmp_path: Path) -> None:
    bad = tmp_path / "t.yaml"
    bad.write_text(THRESHOLDS.read_text().replace("joint_min: 0.70", "joint_min: 1.5", 1))
    with pytest.raises(ValidationError):
        gate.load_thresholds(bad, Profile.SMOKE)
    bad.write_text(THRESHOLDS.read_text().replace("smoke:", "smoke:\n  surprise: 1", 1))
    with pytest.raises(ValidationError):
        gate.load_thresholds(bad, Profile.SMOKE)


def test_the_report_json_round_trips_through_the_gate_file(tmp_path: Path) -> None:
    report = make_report(good_records())
    path = tmp_path / "r.json"
    path.write_text(report.model_dump_json())
    assert Report.model_validate_json(path.read_text()) == report
    assert json.loads(path.read_text())["profile"] == "smoke"


SAMPLES = PROJECT_ROOT / "evals" / "reports"


def sample_reports() -> dict[str, Report]:
    """Synthetic, deterministic reports for the offline gate dry run."""
    failing = good_records()
    failing[:6] = [
        make_record(record.case_id, record.run, failed=(GraderName.OUTCOME_CATEGORY,))
        for record in failing[:6]
    ]
    return {"sample-pass": make_report(good_records()), "sample-fail": make_report(failing)}


def write_samples() -> None:
    """Regenerate the committed samples: import this module and call it from the repo root."""
    for name, report in sample_reports().items():
        (SAMPLES / f"{name}.json").write_text(report.model_dump_json(indent=2) + "\n")


@pytest.mark.parametrize("name", ["sample-pass", "sample-fail"])
def test_committed_samples_equal_a_fresh_build(name: str) -> None:
    committed = (SAMPLES / f"{name}.json").read_text()
    assert committed == sample_reports()[name].model_dump_json(indent=2) + "\n"


def test_pass_sample_exits_0_and_fail_sample_exits_1_with_its_violations(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert gate.main([str(SAMPLES / "sample-pass.json")]) == 0
    assert "gate passed" in capsys.readouterr().out
    assert gate.main([str(SAMPLES / "sample-fail.json")]) == 1
    out = capsys.readouterr().out
    assert "FAIL: joint pass rate 0.600 < 0.7" in out
    assert "FAIL: outcome pass rate 0.600 < 0.8" in out
    assert out.count("FAIL:") == 2
    assert "gate FAILED" in out


def test_the_live_smoke_baseline_is_a_recorded_gate_failure() -> None:
    path = SAMPLES / "smoke-20261201" / "report.json"
    text = path.read_text()
    report = load_report(path)
    limits = gate.load_thresholds(THRESHOLDS, report.profile)
    assert report.metrics.attempts == 15
    assert "http" not in text
    assert metrics_mismatch(report) == []
    assert [violation.split(" 0.")[0] for violation in gate.violations(report, limits)] == [
        "joint pass rate",
        "grounding pass rate",
    ]


def nan_report(text: str) -> str:
    return text.replace('"joint_pass_rate":1.0', '"joint_pass_rate":NaN')


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "report.json"
    path.write_text(text)
    return path


def test_an_unreadable_or_invalid_report_is_one_clear_line_and_exit_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = make_report(good_records()).model_dump_json()
    broken = {
        "missing file": tmp_path / "nope.json",
        "not json": _write(tmp_path, "not json"),
        "missing metric": _write(tmp_path, good.replace('"joint_pass_rate"', '"joint_rate"')),
        "NaN metric": _write(tmp_path, nan_report(good)),
    }
    for path in broken.values():
        assert gate.main([str(path), "--thresholds", str(THRESHOLDS)]) == 1
        lines = capsys.readouterr().out.strip().splitlines()
        assert len(lines) == 1
        assert lines[0].startswith("report invalid:")


def test_a_report_whose_stored_metrics_differ_from_its_records_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = make_report(good_records()).model_dump_json()
    forged = _write(tmp_path, good.replace('"joint_pass_rate":1.0', '"joint_pass_rate":0.99'))
    assert gate.main([str(forged)]) == 1
    out = capsys.readouterr().out
    assert out.startswith("report invalid:")
    assert "joint_pass_rate" in out


def test_nan_never_reaches_a_threshold_comparison() -> None:
    data = make_report(good_records()).model_dump()
    data["metrics"]["joint_pass_rate"] = float("nan")
    with pytest.raises(ValidationError):
        Report.model_validate(data)


def test_a_report_without_records_is_one_clear_line_and_exit_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = make_report(good_records()).model_copy(update={"records": []})
    assert run_gate(empty, tmp_path) == 1
    assert "report invalid" in capsys.readouterr().out
