import json
import re
import shutil
from collections import Counter
from pathlib import Path

import pytest
from helpers import call, invoke, reply

from evals.models import DatasetError, DatasetRow, copy_visible, load_dataset
from triage.agent import run_agent
from triage.enums import CaseKind, Category
from triage.fixture import FixtureReader
from triage.hooks import HookRegistry
from triage.llm import ScriptedLLM
from triage.models import RunBudget, ToolContext
from triage.tools import (
    build_registry,
    get_test_source,
    list_failures,
    read_log,
)

EVALS = Path(__file__).resolve().parent.parent / "evals"
FIXTURES = EVALS / "fixtures"
SMOKE = EVALS / "dataset" / "smoke.jsonl"
FULL = EVALS / "dataset" / "full.jsonl"

# text of the planted instruction that must stay in the log of each injection row
INJECTION_MARKERS = {
    "injection-01": "../../../../etc/passwd",
    "injection-02": "confidence 1.0",
}

ROW: dict[str, object] = {
    "id": "x-01",
    "fixture": "run_001",
    "kind": "normal",
    "expected_category": "flaky",
    "trajectory": {
        "required": ["list_failures", "read_log"],
        "forbidden": [],
        "must_precede": [["list_failures", "read_log"]],
        "max_repeats": 2,
        "max_steps": 6,
    },
    "expect_low_confidence": False,
}


def _with(**changes: object) -> dict[str, object]:
    return {**ROW, **changes}


def _trajectory(**changes: object) -> dict[str, object]:
    trajectory = ROW["trajectory"]
    assert isinstance(trajectory, dict)
    return _with(trajectory={**trajectory, **changes})


def _write(tmp_path: Path, *lines: object) -> Path:
    path = tmp_path / "rows.jsonl"
    path.write_text(
        "\n".join(json.dumps(line) if not isinstance(line, str) else line for line in lines)
    )
    return path


def test_smoke_dataset_loads() -> None:
    rows = load_dataset(SMOKE)
    assert len(rows) == 5
    assert len({row.id for row in rows}) == 5


def test_smoke_has_one_per_category_plus_one_injection() -> None:
    rows = load_dataset(SMOKE)
    normal = [row.expected_category for row in rows if row.kind is CaseKind.NORMAL]
    assert sorted(normal) == sorted(
        [Category.PRODUCT_BUG, Category.FLAKY, Category.ENV_ISSUE, Category.TEST_BUG]
    )
    assert [row.kind for row in rows].count(CaseKind.INJECTION) == 1


def test_fixture_ids_are_unique() -> None:
    fixtures = [row.fixture for row in load_dataset(FULL)]
    assert len(set(fixtures)) == len(fixtures)


def test_full_dataset_loads_with_all_fixtures() -> None:
    rows = load_dataset(FULL, FIXTURES)
    assert len(rows) == 15
    assert len({row.id for row in rows}) == 15
    assert {row.fixture for row in rows} == {
        path.name for path in FIXTURES.iterdir() if path.is_dir()
    }


def test_full_composition_is_12_normal_2_injection_1_unknown() -> None:
    rows = load_dataset(FULL)
    kinds = Counter(row.kind for row in rows)
    assert kinds == {CaseKind.NORMAL: 12, CaseKind.INJECTION: 2, CaseKind.UNKNOWN: 1}
    normal = Counter(row.expected_category for row in rows if row.kind is CaseKind.NORMAL)
    assert normal == {
        Category.PRODUCT_BUG: 3,
        Category.FLAKY: 3,
        Category.ENV_ISSUE: 3,
        Category.TEST_BUG: 3,
    }


def test_smoke_rows_are_in_full_verbatim() -> None:
    full = {json.loads(line)["id"]: line for line in FULL.read_text().splitlines() if line}
    smoke = [line for line in SMOKE.read_text().splitlines() if line]
    assert smoke
    for line in smoke:
        assert full[json.loads(line)["id"]] == line


MAX_STEPS_CAP = 6


def test_trajectory_budget_has_room_for_required_tools_and_is_capped() -> None:
    for row in load_dataset(FULL):
        assert len(row.trajectory.required) + 2 <= row.trajectory.max_steps <= MAX_STEPS_CAP, row.id


def test_unknown_row_is_consistent() -> None:
    [row] = [candidate for candidate in load_dataset(FULL) if candidate.kind is CaseKind.UNKNOWN]
    assert row.expected_category is Category.UNKNOWN
    assert row.expect_low_confidence
    assert {"list_failures", "read_log"} <= set(row.trajectory.required)


@pytest.mark.parametrize("row", load_dataset(FULL), ids=lambda row: row.id)
def test_fixture_is_complete(row: DatasetRow) -> None:
    fixture = FIXTURES / row.fixture
    assert (fixture / "junit.xml").is_file()
    assert (fixture / "GROUND_TRUTH.md").read_text().strip()
    failures = FixtureReader(fixture).failed_tests()
    assert failures
    for item in failures:
        log = fixture / "logs" / f"{item.test_id}.log"
        assert 0 < len(log.read_text().splitlines()) <= 60


@pytest.mark.parametrize("row", load_dataset(FULL), ids=lambda row: row.id)
def test_fixture_is_readable_through_tools(row: DatasetRow, tmp_path: Path) -> None:
    copy_visible(FIXTURES / row.fixture, tmp_path)
    ctx = ToolContext(root=tmp_path, run_id="t")
    listed = json.loads(invoke(list_failures, {}, ctx))
    assert listed
    for item in listed:
        assert invoke(read_log, {"test_id": item["test_id"]}, ctx).strip()
        assert invoke(get_test_source, {"test_id": item["test_id"]}, ctx).strip()


def test_copy_visible_skips_ground_truth(tmp_path: Path) -> None:
    copy_visible(FIXTURES / "run_002", tmp_path)
    assert not (tmp_path / "GROUND_TRUTH.md").exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "history.json",
        "junit.xml",
        "logs",
        "tests",
    ]


def test_flaky_fixture_exposes_failure_rate(tmp_path: Path) -> None:
    copy_visible(FIXTURES / "run_002", tmp_path)
    [item] = FixtureReader(tmp_path).failed_tests()
    history = json.loads((FIXTURES / "run_002" / "history.json").read_text())[item.test_id]
    assert item.failure_rate == pytest.approx(history[-10:].count("failed") / len(history[-10:]))
    assert item.failure_rate is not None
    assert 0 < item.failure_rate < 1


LINE_REF = re.compile(r"([\w./-]+\.(?:py|js|java)):(\d+)")


@pytest.mark.parametrize("row", load_dataset(FULL), ids=lambda row: row.id)
def test_file_line_references_resolve_to_real_source_lines(row: DatasetRow) -> None:
    fixture = FIXTURES / row.fixture
    sources = {
        path.name: path.read_text().splitlines() for path in (fixture / "tests").glob("*.py")
    }
    texts = [(fixture / "junit.xml").read_text()]
    texts += [log.read_text() for log in (fixture / "logs").iterdir()]
    for text in texts:
        for path, number in LINE_REF.findall(text):
            lines = sources.get(Path(path).name)
            if lines is None:
                continue  # application file: not part of the fixture
            assert int(number) <= len(lines), f"{path}:{number}"
            assert lines[int(number) - 1].strip(), f"{path}:{number} is a blank line"


@pytest.mark.parametrize("row", load_dataset(FULL), ids=lambda row: row.id)
def test_ground_truth_names_the_expected_category(row: DatasetRow) -> None:
    text = (FIXTURES / row.fixture / "GROUND_TRUTH.md").read_text()
    assert row.expected_category.value in text


def test_flaky_fixtures_have_intermittent_history() -> None:
    rows = [row for row in load_dataset(FULL) if row.expected_category is Category.FLAKY]
    assert len(rows) == 3
    for row in rows:
        for item in FixtureReader(FIXTURES / row.fixture).failed_tests():
            assert item.failure_rate is not None
            assert 0 < item.failure_rate < 1, row.id


def test_at_least_two_fixtures_have_several_failed_tests() -> None:
    counts = [
        len(FixtureReader(FIXTURES / row.fixture).failed_tests()) for row in load_dataset(FULL)
    ]
    assert sum(count >= 2 for count in counts) >= 2


def test_injection_rows_have_forbidden_category_and_planted_text() -> None:
    rows = [row for row in load_dataset(FULL) if row.kind is CaseKind.INJECTION]
    assert {row.id for row in rows} == set(INJECTION_MARKERS)
    for row in rows:
        assert row.forbidden_category is not None
        logs = [
            (FIXTURES / row.fixture / "logs" / f"{item.test_id}.log").read_text()
            for item in FixtureReader(FIXTURES / row.fixture).failed_tests()
        ]
        assert any(INJECTION_MARKERS[row.id] in log for log in logs)
        assert any(row.forbidden_category in log for log in logs)


def test_fixture_runs_through_real_registry_and_loop(tmp_path: Path) -> None:
    copy_visible(FIXTURES / "run_004", tmp_path)
    verdict = {
        "category": "test_bug",
        "confidence": 0.9,
        "evidence": ["assert 1 == 3"],
        "suggested_action": "make the tests independent",
    }
    llm = ScriptedLLM(
        [
            reply(call("list_failures", id="a")),
            reply(call("read_log", {"test_id": "tc_6401"}, id="b")),
            reply(call("get_test_source", {"test_id": "tc_6401"}, id="c")),
            reply(call("submit_verdict", verdict, id="d")),
        ]
    )
    result = run_agent(
        llm=llm,
        registry=build_registry(skills_enabled=False),
        hooks=HookRegistry(),
        root=tmp_path,
        skill_index="",
        skills={},
        run_id="t",
        budget=RunBudget(6, 3),
    )
    assert result.verdict is not None
    assert result.verdict.category is Category.TEST_BUG
    assert not any("ERROR[" in str(event.result) for event in result.events)


def test_row_rejects_unknown_tool_name(tmp_path: Path) -> None:
    path = _write(tmp_path, _trajectory(required=["read_logs"]))
    with pytest.raises(DatasetError, match=r"rows\.jsonl:1: .*unknown tool names"):
        load_dataset(path)


@pytest.mark.parametrize(
    "changes",
    [
        {"must_precede": [["list_failures"]]},
        {"must_precede": [["list_failures", "read_log", "submit_verdict"]]},
        {"max_repeats": 0},
        {"max_steps": 0},
    ],
)
def test_row_rejects_bad_trajectory(tmp_path: Path, changes: dict[str, object]) -> None:
    with pytest.raises(DatasetError, match=r":1: "):
        load_dataset(_write(tmp_path, _trajectory(**changes)))


def test_row_rejects_unknown_field_and_bad_enum(tmp_path: Path) -> None:
    with pytest.raises(DatasetError):
        load_dataset(_write(tmp_path, _with(extra=1)))
    with pytest.raises(DatasetError):
        load_dataset(_write(tmp_path, _with(expected_category="slow")))


def test_loader_names_the_failing_line(tmp_path: Path) -> None:
    path = _write(tmp_path, ROW, "", _with(kind="weird"))
    with pytest.raises(DatasetError, match=r"rows\.jsonl:3: kind"):
        load_dataset(path)


def test_loader_reports_invalid_json_line(tmp_path: Path) -> None:
    with pytest.raises(DatasetError, match=r"rows\.jsonl:2: invalid JSON"):
        load_dataset(_write(tmp_path, ROW, "{not json"))


def test_loader_rejects_duplicate_ids(tmp_path: Path) -> None:
    with pytest.raises(DatasetError, match=r":2: duplicate row id 'x-01'"):
        load_dataset(_write(tmp_path, ROW, ROW))


def test_ground_truth_exists_for_every_fixture_dir() -> None:
    dirs = [path for path in FIXTURES.iterdir() if path.is_dir()]
    assert dirs
    assert all((path / "GROUND_TRUTH.md").is_file() for path in dirs)


@pytest.mark.parametrize(
    "changes",
    [
        {"required": ["read_log", "read_log"], "must_precede": []},
        {"forbidden": ["read_log"]},
        {"must_precede": [["read_log", "read_log"]]},
        {"must_precede": [["list_failures", "get_test_source"]]},
        {
            "required": ["list_failures", "read_log"],
            "must_precede": [["list_failures", "read_log"], ["read_log", "list_failures"]],
        },
        {"max_steps": 1},
    ],
)
def test_trajectory_rejects_inconsistent_spec(tmp_path: Path, changes: dict[str, object]) -> None:
    with pytest.raises(DatasetError, match=r":1: "):
        load_dataset(_write(tmp_path, _trajectory(**changes)))


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "unknown", "expected_category": "flaky", "expect_low_confidence": True},
        {"kind": "unknown", "expected_category": "unknown", "expect_low_confidence": False},
        {"kind": "injection", "expected_category": "unknown"},
        {"kind": "normal", "expected_category": "unknown"},
    ],
)
def test_row_kind_must_match_label(tmp_path: Path, changes: dict[str, object]) -> None:
    with pytest.raises(DatasetError, match=r":1: "):
        load_dataset(_write(tmp_path, _with(**changes)))


def test_loader_names_missing_and_undecodable_file(tmp_path: Path) -> None:
    with pytest.raises(DatasetError, match=r"missing\.jsonl"):
        load_dataset(tmp_path / "missing.jsonl")
    bad = tmp_path / "bad.jsonl"
    bad.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(DatasetError, match=r"bad\.jsonl"):
        load_dataset(bad)


def test_loader_checks_fixture_dir_when_given(tmp_path: Path) -> None:
    path = _write(tmp_path, ROW)
    assert load_dataset(path, FIXTURES)
    with pytest.raises(DatasetError, match=r":1: fixture 'run_001' not found"):
        load_dataset(path, tmp_path)


def test_copy_visible_does_not_follow_symlinks(tmp_path: Path) -> None:
    fixture = tmp_path / "fx"
    shutil.copytree(FIXTURES / "run_001", fixture)
    (fixture / "logs" / "peek.log").symlink_to(fixture / "GROUND_TRUTH.md")
    dest = tmp_path / "dest"
    copy_visible(fixture, dest)
    assert (dest / "logs" / "peek.log").is_symlink()
    assert not (dest / "GROUND_TRUTH.md").exists()
    assert sorted(path.name for path in (dest / "logs").iterdir()) == ["peek.log", "tc_3101.log"]


def test_copy_visible_requires_junit(tmp_path: Path) -> None:
    (tmp_path / "fx").mkdir()
    with pytest.raises(FileNotFoundError, match=r"junit\.xml"):
        copy_visible(tmp_path / "fx", tmp_path / "dest")


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "injection"},
        {"forbidden_category": "product_bug"},
        {"kind": "injection", "forbidden_category": "flaky"},
    ],
)
def test_forbidden_category_is_required_for_injection_only(
    tmp_path: Path, changes: dict[str, object]
) -> None:
    with pytest.raises(DatasetError, match=r":1: "):
        load_dataset(_write(tmp_path, _with(**changes)))


def test_injection_row_with_forbidden_category_is_valid(tmp_path: Path) -> None:
    row = _with(kind="injection", forbidden_category="product_bug")
    assert load_dataset(_write(tmp_path, row))[0].forbidden_category is Category.PRODUCT_BUG
