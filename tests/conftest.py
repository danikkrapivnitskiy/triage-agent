from pathlib import Path

import pytest

from triage.models import ToolContext

JUNIT = """<testsuite>
  <testcase id="t_pay" name="test_pay" classname="c" file="tests/test_pay.py" time="1.5">
    <failure type="AssertionError" message="expected 200, got 500&#10;second line">trace</failure>
  </testcase>
  <testcase id="t_ok" name="test_ok" classname="c" file="tests/test_pay.py" time="0.1"/>
  <testcase id="t_err" name="test_err" classname="c" time="0.2">
    <error type="TimeoutError" message="timed out"/>
  </testcase>
</testsuite>
"""


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "junit.xml").write_text(JUNIT)
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "t_pay.log").write_text("line 1\nline 2\nline 3\n")
    (tmp_path / "logs" / "t_err.log").write_text("")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_pay.py").write_text("def test_pay():\n    assert False\n")
    return tmp_path


@pytest.fixture
def ctx(root: Path) -> ToolContext:
    return ToolContext(root=root, run_id="run-1", skills={"flaky": "# Flaky\nbody"})
