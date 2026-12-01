from pathlib import Path

import pytest

from triage import tools
from triage.fixture import FixtureReader, ToolError, UnsafePath
from triage.models import GET_TEST_SOURCE_TOOL, LIST_FAILURES_TOOL, READ_LOG_TOOL

JUNIT = (
    '<testsuite><testcase id="t_pay" name="pay" time="1.5" file="tests/test_pay.py">'
    '<failure type="AssertionError" message="boom&#10;second"/></testcase>'
    '<testcase name="ok" time="0.1"/></testsuite>'
)


@pytest.fixture
def reader(tmp_path: Path) -> FixtureReader:
    (tmp_path / "junit.xml").write_text(JUNIT)
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "t_pay.log").write_text("one\ntwo\nthree\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_pay.py").write_text("def test_pay(): ...\n")
    (tmp_path / "history.json").write_text('{"t_pay": ["failed", "passed", "failed", "failed"]}')
    return FixtureReader(tmp_path)


def test_failed_tests_with_history_rate(reader: FixtureReader) -> None:
    [item] = reader.failed_tests()
    assert (item.test_id, item.error_type, item.message, item.duration_s) == (
        "t_pay",
        "AssertionError",
        "boom",
        1.5,
    )
    assert item.failure_rate == pytest.approx(0.75)
    assert reader.failure_rates() == {"t_pay": 0.75}


def test_read_log_tail_and_source(reader: FixtureReader) -> None:
    assert reader.read_log("t_pay", 2) == "two\nthree\n"
    assert reader.read_test_source("t_pay") == "def test_pay(): ...\n"


def test_missing_things_raise_tool_error(reader: FixtureReader) -> None:
    with pytest.raises(ToolError, match="log for 'nope' not found"):
        reader.read_log("nope", 5)
    with pytest.raises(ToolError, match="not a failed test"):
        reader.read_test_source("ok")


def test_path_escape_is_unsafe(reader: FixtureReader) -> None:
    with pytest.raises(UnsafePath, match="outside"):
        reader.log_path("../../etc/passwd")


def test_evidence_tool_names_match_constants() -> None:
    assert (tools.list_failures.name, tools.read_log.name, tools.get_test_source.name) == (
        LIST_FAILURES_TOOL,
        READ_LOG_TOOL,
        GET_TEST_SOURCE_TOOL,
    )
