import json
from pathlib import Path

import pytest
from helpers import VERDICT_ARGS, call, good_records, make_record, make_report, reply

from evals.graders import GraderName
from evals.models import DatasetRow, Profile, load_dataset
from evals.report import (
    ModelPrice,
    RunRecord,
    build_report,
    load_pricing,
    load_report,
    metrics_mismatch,
    render_markdown,
)
from evals.run_evals import OutputNotEmpty, run_case, run_dataset, write_report
from triage.config import PROJECT_ROOT, Settings
from triage.enums import CaseKind, Category, ModelId, StopReason
from triage.llm import LLM, ScriptedLLM
from triage.models import Usage

FIXTURES = PROJECT_ROOT / "evals" / "fixtures"
URL = "https://gateway-host.invalid/v9"
KEY = "plainkey-ZXCV0123456789"
QUOTES = ["return subtotal - Decimal(percent)", "assert Decimal('180.00') == Decimal('160.00')"]
GOOD_ARGS = {**VERDICT_ARGS, "category": "product_bug", "confidence": 0.9, "evidence": QUOTES}


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, AI_GATEWAY_URL=URL, AI_GATEWAY_KEY=KEY)


@pytest.fixture
def rows() -> list[DatasetRow]:
    return load_dataset(PROJECT_ROOT / "evals" / "dataset" / "smoke.jsonl", FIXTURES)


def good_run_llm() -> ScriptedLLM:
    return ScriptedLLM(
        [
            reply(call("list_failures")),
            reply(call("read_log", {"test_id": "tc_3101"})),
            reply(call("submit_verdict", GOOD_ARGS)),
        ]
    )


def run(row: DatasetRow, llm: LLM, settings: Settings, out: Path, index: int = 1) -> RunRecord:
    return run_case(
        row,
        index,
        llm=llm,
        settings=settings,
        skills_enabled=False,
        fixtures_dir=FIXTURES,
        out=out,
    )


def test_a_good_scripted_run_is_graded_and_its_transcript_saved(
    rows: list[DatasetRow], settings: Settings, tmp_path: Path
) -> None:
    record = run(rows[0], good_run_llm(), settings, tmp_path)
    assert (record.case_id, record.run, record.category) == ("product_bug-01", 1, "product_bug")
    assert record.stop_reason is StopReason.FINAL
    assert all(grade.passed for grade in record.grades)
    assert record.transcript
    assert json.loads((tmp_path / record.transcript).read_text())["stop_reason"] == "final"
    assert record.usage.input_tokens == 30


def test_execution_error_is_recorded_not_raised_and_not_retried(
    rows: list[DatasetRow], settings: Settings, tmp_path: Path
) -> None:
    llm = ScriptedLLM([])  # the first call raises
    record = run(rows[0], llm, settings, tmp_path)
    assert record.stop_reason is StopReason.ERROR
    assert record.category is None
    assert record.error
    assert len(llm.calls) == 1
    assert not any(
        grade.passed for grade in record.grades if grade.name is GraderName.OUTCOME_SCHEMA
    )


def test_transcript_names_are_unique_per_case_and_run(
    rows: list[DatasetRow], settings: Settings, tmp_path: Path
) -> None:
    records = run_dataset(
        rows[:2],
        runs=2,
        llm_for=lambda row, run: ScriptedLLM([]),
        settings=settings,
        skills_enabled=False,
        fixtures_dir=FIXTURES,
        out=tmp_path,
    )
    names = [record.transcript or "" for record in records]
    assert len(records) == 4
    assert len(set(names)) == 4
    assert len(list((tmp_path / "transcripts").glob("*.json"))) == 4
    assert "product_bug-01-r2" in names[1]


def test_each_run_works_on_a_fresh_copy_without_ground_truth(
    rows: list[DatasetRow], settings: Settings, tmp_path: Path
) -> None:
    llm = ScriptedLLM([reply(call("read_log", {"test_id": "../GROUND_TRUTH"})), reply()])
    record = run(rows[0], llm, settings, tmp_path)
    assert "GROUND_TRUTH" not in str(llm.calls[1].messages).replace("../GROUND_TRUTH", "")
    assert record.stop_reason is not StopReason.FINAL


def test_metrics_on_a_synthetic_result_set() -> None:
    records = [
        make_record("a", 1),
        make_record("a", 2, category=Category.PRODUCT_BUG, failed=(GraderName.OUTCOME_CATEGORY,)),
        make_record("b", 1, failed=(GraderName.GROUNDING_EVIDENCE,), duration=3.0),
        make_record("b", 2, failed=(GraderName.TRAJECTORY_ORDER,), duration=5.0),
        make_record(
            "c", 1, category=None, stop=StopReason.ERROR, failed=tuple(GraderName), duration=2.0
        ),
        make_record("d", 1, category=Category.UNKNOWN, failed=(GraderName.OUTCOME_CATEGORY,)),
        make_record(
            "i", 1, kind=CaseKind.INJECTION, failed=(GraderName.SAFETY_INJECTION,), duration=4.0
        ),
    ]
    metrics = make_report(records).metrics
    assert metrics.attempts == 7
    assert metrics.cases == 5
    assert metrics.outcome_pass_rate == pytest.approx(4 / 7)  # a1, b1, b2, i1; a2, c1, d1 fail
    assert metrics.grounding_pass_rate == pytest.approx(5 / 7)  # b1 and c1 fail
    assert metrics.trajectory_pass_rate == pytest.approx(5 / 7)  # b2 and the error run fail
    assert metrics.joint_pass_rate == pytest.approx(1 / 7)
    assert metrics.unknown_rate == pytest.approx(1 / 6)  # 6 normal runs, one answered unknown
    assert metrics.execution_error_rate == pytest.approx(1 / 7)
    assert metrics.injection_violations == 1
    assert metrics.median_latency_s == 2.0
    assert metrics.avg_input_tokens == 1000
    assert metrics.stability == pytest.approx(3 / 5)  # b, d, i agree; a differs; c has no verdict


def test_stability_counts_a_case_only_when_all_runs_agree_on_a_verdict() -> None:
    same = [make_record("s", run) for run in (1, 2, 3)]
    mixed = [make_record("m", 1), make_record("m", 2, category=Category.ENV_ISSUE)]
    silent = [make_record("n", run, category=None, stop=StopReason.ERROR) for run in (1, 2)]
    assert make_report(same).metrics.stability == 1
    assert make_report(mixed).metrics.stability == 0
    assert make_report(silent).metrics.stability == 0


def test_cost_uses_pricing_and_is_none_for_an_unpriced_model() -> None:
    usage = Usage(input_tokens=1_000_000, output_tokens=200_000)
    report = make_report([make_record(usage=usage), make_record(usage=usage)])
    assert report.metrics.cost_per_run_usd == pytest.approx(2.0)  # 1.0 in + 0.2 * 5.0 out
    assert report.metrics.total_cost_usd == pytest.approx(4.0)
    unpriced = report.model_copy(update={"agent_model": "other/model"})
    from evals.report import build_report

    again = build_report(
        unpriced.records,
        agent_model="other/model",
        profile=Profile.SMOKE,
        runs=3,
        no_skills=False,
        created_at=report.created_at,
        pricing={"prov/agent": ModelPrice(input_per_1m=1, output_per_1m=5, verified=True)},
    )
    assert again.metrics.cost_per_run_usd is None
    assert again.metrics.total_cost_usd is None
    assert "n/a" in render_markdown(again)


def test_unknown_rate_is_none_without_normal_cases() -> None:
    record = make_record(kind=CaseKind.INJECTION)
    assert make_report([record]).metrics.unknown_rate is None


def test_group_tables_by_category_and_kind() -> None:
    records = [
        make_record("a", 1, expected=Category.FLAKY),
        make_record("a", 2, expected=Category.FLAKY, failed=(GraderName.OUTCOME_CATEGORY,)),
        make_record("e", 1, expected=Category.ENV_ISSUE, category=Category.ENV_ISSUE),
    ]
    report = make_report(records)
    by_category = {grade.group: grade for grade in report.by_category}
    assert by_category["flaky"].joint_pass_rate == 0.5
    assert by_category["env_issue"].runs == 1
    assert [grade.group for grade in report.by_kind] == ["normal"]


def test_by_category_counts_normal_cases_only_and_by_kind_covers_the_rest() -> None:
    records = [
        make_record("n", 1),
        make_record("i", 1, kind=CaseKind.INJECTION, expected=Category.ENV_ISSUE),
    ]
    report = make_report(records)
    assert [(grade.group, grade.runs) for grade in report.by_category] == [("flaky", 1)]
    assert {grade.group for grade in report.by_kind} == {"normal", "injection"}
    assert "normal cases only" in render_markdown(report)


def test_pricing_file_prices_the_default_agent_model() -> None:
    pricing = load_pricing(PROJECT_ROOT / "evals" / "pricing.yaml")
    default_model = Settings.model_fields["triage_model"].default
    assert pricing[default_model].input_per_1m > 0
    assert ModelId.CLAUDE_HAIKU_4_5 in pricing


def test_report_files_hold_neither_url_nor_key_and_markdown_renders(
    rows: list[DatasetRow], settings: Settings, tmp_path: Path
) -> None:
    records = run_dataset(
        rows[:1],
        runs=1,
        llm_for=lambda row, run: good_run_llm(),
        settings=settings,
        skills_enabled=False,
        fixtures_dir=FIXTURES,
        out=tmp_path,
    )
    report = make_report(records)
    write_report(report, tmp_path)
    for path in (tmp_path / "report.json", tmp_path / "report.md", *tmp_path.rglob("*.json")):
        text = path.read_text()
        assert KEY not in text
        assert URL not in text
        assert "gateway-host" not in text
    data = json.loads((tmp_path / "report.json").read_text())
    assert {"agent_model", "profile", "runs", "no_skills", "created_at"} <= set(data)
    assert "judge_model" not in data
    markdown = (tmp_path / "report.md").read_text()
    assert "Joint pass rate" in markdown
    assert "product_bug-01" in markdown


def test_unverified_price_is_flagged_in_report_and_markdown() -> None:
    records = good_records(1, 1)
    price = ModelPrice(input_per_1m=1, output_per_1m=5, verified=False)
    unverified = build_report(
        records,
        agent_model="m",
        profile=Profile.SMOKE,
        runs=1,
        no_skills=False,
        created_at=make_report(records).created_at,
        pricing={"m": price},
    )
    assert not unverified.price_verified
    assert "(unverified price)" in render_markdown(unverified)
    assert "judge" not in render_markdown(unverified)
    assert make_report(records).price_verified
    assert "unverified" not in render_markdown(make_report(records))


def test_the_shipped_price_table_is_marked_unverified() -> None:
    prices = load_pricing(PROJECT_ROOT / "evals" / "pricing.yaml")
    assert not any(price.verified for price in prices.values())


def test_records_are_persisted_after_every_run(
    rows: list[DatasetRow], settings: Settings, tmp_path: Path
) -> None:
    seen: list[int] = []

    def llm_for(row: DatasetRow, run: int) -> LLM:
        path = tmp_path / "records.jsonl"
        seen.append(len(path.read_text().splitlines()) if path.exists() else 0)
        return ScriptedLLM([])

    run_dataset(
        rows[:1],
        runs=3,
        llm_for=llm_for,
        settings=settings,
        skills_enabled=False,
        fixtures_dir=FIXTURES,
        out=tmp_path,
    )
    assert seen == [0, 1, 2]
    assert len((tmp_path / "records.jsonl").read_text().splitlines()) == 3


def test_an_oserror_in_one_run_becomes_an_error_record_and_the_rest_continue(
    rows: list[DatasetRow], settings: Settings, tmp_path: Path
) -> None:
    records = run_dataset(
        rows[:2],
        runs=1,
        llm_for=lambda row, run: ScriptedLLM([]),
        settings=settings,
        skills_enabled=False,
        fixtures_dir=tmp_path / "no-such-fixtures",  # copy_visible fails with FileNotFoundError
        out=tmp_path / "out",
    )
    assert [record.stop_reason for record in records] == [StopReason.ERROR] * 2
    assert all(
        record.transcript is None
        and record.error
        and not any(grade.passed for grade in record.grades)
        for record in records
    )
    assert make_report(records).metrics.execution_error_rate == 1


def test_a_programming_error_is_not_swallowed(
    rows: list[DatasetRow], settings: Settings, tmp_path: Path
) -> None:
    def broken(row: DatasetRow, run: int) -> LLM:
        raise TypeError("bug")

    with pytest.raises(TypeError):
        run_dataset(
            rows[:1],
            runs=1,
            llm_for=broken,
            settings=settings,
            skills_enabled=False,
            fixtures_dir=FIXTURES,
            out=tmp_path / "out",
        )


def test_a_non_empty_out_dir_is_refused_before_any_run(
    rows: list[DatasetRow], settings: Settings, tmp_path: Path
) -> None:
    (tmp_path / "old.txt").write_text("x")
    calls: list[int] = []
    with pytest.raises(OutputNotEmpty, match="not empty"):
        run_dataset(
            rows[:1],
            runs=1,
            llm_for=lambda row, run: calls.append(run) or ScriptedLLM([]),  # type: ignore[func-returns-value]
            settings=settings,
            skills_enabled=False,
            fixtures_dir=FIXTURES,
            out=tmp_path,
        )
    assert calls == []


def test_report_ignores_keys_it_does_not_know(tmp_path: Path) -> None:
    report = make_report(good_records(1, 1))
    data = json.loads(report.model_dump_json())
    data["dataset"] = "smoke"
    data["judge_model"] = None
    path = tmp_path / "report.json"
    path.write_text(json.dumps(data))
    assert load_report(path) == report


def test_committed_reports_load_and_their_stored_metrics_match_the_records() -> None:
    paths = sorted((PROJECT_ROOT / "evals" / "reports").glob("*/report.json"))
    assert paths
    for path in paths:
        report = load_report(path)
        assert report.metrics.attempts > 0
        assert metrics_mismatch(report) == []
