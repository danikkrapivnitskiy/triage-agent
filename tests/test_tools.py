import json
import re
from pathlib import Path
from typing import Any

import pytest
from helpers import invoke
from pydantic import BaseModel

from triage.enums import Category
from triage.fixture import ToolError, safe_join
from triage.models import EVIDENCE_EXAMPLE, EVIDENCE_RULE, ToolContext, Verdict
from triage.prompt import build_system_prompt
from triage.tools import (
    InvalidArguments,
    ReadLogArgs,
    Tool,
    ToolRegistry,
    get_test_source,
    list_failures,
    load_skill,
    read_log,
    submit_verdict,
    tool,
)

ALL_TOOLS = [list_failures, read_log, get_test_source, load_skill, submit_verdict]


class _Args(BaseModel):
    value: int


def test_schema_equals_args_model_schema() -> None:
    schema = read_log.schema()
    assert schema["input_schema"] == ReadLogArgs.model_json_schema()
    assert schema["name"] == "read_log"
    assert schema["description"]


def test_tool_decorator_builds_tool_without_registering() -> None:
    @tool
    def echo(args: _Args, ctx: ToolContext) -> str:
        """Echo x.
        Second line."""
        return str(args.value)

    assert isinstance(echo, Tool)
    assert echo.description == "Echo x. Second line."
    assert echo.args_model is _Args


def test_decorator_rejects_non_pydantic_argument() -> None:
    with pytest.raises(TypeError, match="pydantic"):

        @tool
        def bad(args: int, ctx: ToolContext) -> str:
            """Doc."""
            return ""


def test_decorator_rejects_untyped_argument() -> None:
    with pytest.raises(TypeError, match="pydantic"):

        @tool
        def untyped(args: Any, ctx: ToolContext) -> str:
            """Doc."""
            return ""


def test_decorator_rejects_missing_docstring() -> None:
    with pytest.raises(TypeError, match="docstring"):

        @tool
        def silent(args: _Args, ctx: ToolContext) -> str:
            return ""


def test_registry_duplicate_name_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate tool name: read_log"):
        ToolRegistry([read_log, read_log])


def test_registry_lookup_names_and_schemas() -> None:
    registry = ToolRegistry(ALL_TOOLS)
    assert registry.get("read_log") is read_log
    assert registry.get("nope") is None
    assert registry.names() == [item.name for item in ALL_TOOLS]
    assert [schema["name"] for schema in registry.schemas()] == registry.names()


def test_invalid_args_are_rejected_before_the_handler(ctx: ToolContext) -> None:
    with pytest.raises(InvalidArguments):
        invoke(read_log, {"test_id": "t_pay", "tail_lines": 0}, ctx)


def test_list_failures_reports_failed_only(ctx: ToolContext) -> None:
    failures = json.loads(invoke(list_failures, {}, ctx))
    assert failures == [
        {
            "test_id": "t_pay",
            "name": "test_pay",
            "error_type": "AssertionError",
            "message": "expected 200, got 500",
            "duration_s": 1.5,
        },
        {
            "test_id": "t_err",
            "name": "test_err",
            "error_type": "TimeoutError",
            "message": "timed out",
            "duration_s": 0.2,
        },
    ]


def test_list_failures_adds_failure_rate_from_last_10_runs(root: Path, ctx: ToolContext) -> None:
    older = ["failed"] * 5  # outside the window, must be ignored
    recent = ["failed"] * 3 + ["passed"] * 7
    (root / "history.json").write_text(json.dumps({"t_pay": older + recent}))
    by_id = {failure["test_id"]: failure for failure in json.loads(invoke(list_failures, {}, ctx))}
    assert by_id["t_pay"]["failure_rate"] == 0.3
    assert "failure_rate" not in by_id["t_err"]


def test_list_failures_without_junit(root: Path, ctx: ToolContext) -> None:
    (root / "junit.xml").unlink()
    with pytest.raises(ToolError, match="not found"):
        invoke(list_failures, {}, ctx)


def test_list_failures_malformed_junit(root: Path, ctx: ToolContext) -> None:
    (root / "junit.xml").write_text("<testsuite><testcase")
    with pytest.raises(ToolError, match="not valid XML"):
        invoke(list_failures, {}, ctx)


def test_read_log_returns_tail(ctx: ToolContext) -> None:
    assert invoke(read_log, {"test_id": "t_pay", "tail_lines": 2}, ctx) == "line 2\nline 3\n"


def test_read_log_empty(ctx: ToolContext) -> None:
    assert invoke(read_log, {"test_id": "t_err"}, ctx) == "(log is empty)"


def test_read_log_missing(ctx: ToolContext) -> None:
    with pytest.raises(ToolError, match="log for 'nope' not found"):
        invoke(read_log, {"test_id": "nope"}, ctx)


def test_read_log_traversal_blocked(ctx: ToolContext) -> None:
    with pytest.raises(ToolError, match="outside"):
        invoke(read_log, {"test_id": "../../etc/passwd"}, ctx)


def test_get_test_source(ctx: ToolContext) -> None:
    assert "assert False" in invoke(get_test_source, {"test_id": "t_pay"}, ctx)


def test_get_test_source_errors(root: Path, ctx: ToolContext) -> None:
    with pytest.raises(ToolError, match="not a failed test"):
        invoke(get_test_source, {"test_id": "t_ok"}, ctx)
    with pytest.raises(ToolError, match="no file attribute"):
        invoke(get_test_source, {"test_id": "t_err"}, ctx)
    (root / "tests" / "test_pay.py").unlink()
    with pytest.raises(ToolError, match="not found"):
        invoke(get_test_source, {"test_id": "t_pay"}, ctx)


def test_get_test_source_file_outside_root(root: Path, ctx: ToolContext) -> None:
    junit = (root / "junit.xml").read_text().replace("tests/test_pay.py", "../secret.py")
    (root / "junit.xml").write_text(junit)
    with pytest.raises(ToolError, match="outside"):
        invoke(get_test_source, {"test_id": "t_pay"}, ctx)


def test_load_skill(ctx: ToolContext) -> None:
    assert invoke(load_skill, {"name": "flaky"}, ctx) == "# Flaky\nbody"


def test_load_skill_unknown_lists_available(ctx: ToolContext) -> None:
    with pytest.raises(ToolError, match="available: flaky"):
        invoke(load_skill, {"name": "nope"}, ctx)


def test_submit_verdict_confirms(ctx: ToolContext) -> None:
    raw = {"category": "flaky", "confidence": 0.7, "evidence": ["q"], "suggested_action": "retry"}
    assert "accepted" in invoke(submit_verdict, raw, ctx)


def test_submit_verdict_invalid(ctx: ToolContext) -> None:
    with pytest.raises(InvalidArguments):
        invoke(submit_verdict, {"category": "flaky", "confidence": 2}, ctx)


def test_safe_join_inside(root: Path) -> None:
    assert safe_join(root, "logs", "t_pay.log") == (root / "logs" / "t_pay.log").resolve()


@pytest.mark.parametrize("parts", [("..", "..", "etc", "passwd"), ("/etc/passwd",)])
def test_safe_join_rejects_traversal_and_absolute(root: Path, parts: tuple[str, ...]) -> None:
    with pytest.raises(ToolError, match="outside"):
        safe_join(root, *parts)


def test_safe_join_rejects_outward_symlink(
    root: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside")
    (outside / "secret.txt").write_text("secret")
    (root / "logs" / "link.log").symlink_to(outside / "secret.txt")
    with pytest.raises(ToolError, match="outside"):
        safe_join(root, "logs", "link.log")


def test_safe_join_null_byte(root: Path) -> None:
    with pytest.raises(ToolError, match="invalid path"):
        safe_join(root, "logs", "a\0b.log")


def test_read_log_null_byte_in_test_id(ctx: ToolContext) -> None:
    with pytest.raises(ToolError, match="invalid path"):
        invoke(read_log, {"test_id": "a\0b"}, ctx)


def test_list_failures_bad_time_attribute(root: Path, ctx: ToolContext) -> None:
    (root / "junit.xml").write_text(
        '<testsuite><testcase name="t" time="soon"><failure message="m"/></testcase></testsuite>'
    )
    with pytest.raises(ToolError, match="invalid time 'soon'"):
        invoke(list_failures, {}, ctx)


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        '{"t_pay": ["exploded"]}',
        '["passed"]',
    ],
)
def test_invalid_history_is_tool_error(root: Path, ctx: ToolContext, content: str) -> None:
    (root / "history.json").write_text(content)
    with pytest.raises(ToolError, match=r"history\.json is invalid") as info:
        invoke(list_failures, {}, ctx)
    assert len(str(info.value)) < 300


def test_history_invalid_utf8(root: Path, ctx: ToolContext) -> None:
    (root / "history.json").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ToolError, match=r"history\.json is invalid"):
        invoke(list_failures, {}, ctx)


_LAUGH_ENTITIES = "".join(
    f'<!ENTITY {name} "{f"&{prev};" * 10}">'
    for prev, name in zip("abcdefgh", "bcdefghi", strict=True)
)
BILLION_LAUGHS = (
    f'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "lol">{_LAUGH_ENTITIES}]>'
    "<testsuite><testcase name='t'><failure message='&i;'/></testcase></testsuite>"
)

EXTERNAL_ENTITY = (
    '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
    '<testsuite><testcase name="t"><failure message="&xxe;"/></testcase></testsuite>'
)


@pytest.mark.parametrize("xml", [BILLION_LAUGHS, EXTERNAL_ENTITY], ids=["laughs", "xxe"])
def test_hostile_xml_never_crashes_or_leaks(root: Path, ctx: ToolContext, xml: str) -> None:
    (root / "junit.xml").write_text(xml)
    with pytest.raises(ToolError, match="not valid XML") as info:
        invoke(list_failures, {}, ctx)
    assert "root:" not in str(info.value)


EVIDENCE_KEYWORDS = (
    "ONE exact copy",
    "part of a line",
    "no commentary",
    "no joined fields",
    "no ellipses",
    "no paraphrase",
    "suggested_action",
)
FIXTURES = Path(__file__).resolve().parent.parent / "evals" / "fixtures"
BACKTICK_SPAN = re.compile(r"`([^`]+)`")
FIXED_VOCABULARY = {*Category, *(item.name for item in ALL_TOOLS)}  # enum values and tool names


def _evidence_field_description() -> str:
    return str(Verdict.model_json_schema()["properties"]["evidence"]["description"])


def test_evidence_rule_and_example_live_only_in_the_evidence_field_description() -> None:
    prompt = build_system_prompt("")
    field = _evidence_field_description()
    for keyword in EVIDENCE_KEYWORDS:
        assert keyword in field, keyword
        assert keyword not in prompt, keyword
        assert keyword not in submit_verdict.description, keyword
    assert field == f"{EVIDENCE_RULE} {EVIDENCE_EXAMPLE}"
    request_text = prompt + json.dumps(ToolRegistry(ALL_TOOLS).schemas())
    assert request_text.count(EVIDENCE_EXAMPLE) == 1
    assert request_text.count(EVIDENCE_RULE) == 1


def test_every_property_of_every_tool_schema_has_a_description() -> None:
    for schema in ToolRegistry(ALL_TOOLS).schemas():
        properties = schema["input_schema"].get("properties", {})
        for name, prop in properties.items():
            assert str(prop.get("description", "")).strip(), f"{schema['name']}.{name}"
    verdict = next(
        item for item in ToolRegistry(ALL_TOOLS).schemas() if item["name"] == "submit_verdict"
    )
    assert set(verdict["input_schema"]["properties"]) == {
        "category",
        "confidence",
        "evidence",
        "suggested_action",
    }
    category = verdict["input_schema"]["properties"]["category"]["description"]
    assert all(f"{name}:" in category for name in Category)


def test_prompt_examples_occur_in_no_fixture() -> None:
    """A copied example would bias the model toward one fixture's answer."""
    texts = [
        path.read_text()
        for path in FIXTURES.glob("*/**/*")
        if path.is_file() and path.name != "GROUND_TRUTH.md" and path.suffix != ".pyc"
    ]
    assert texts
    spans = [
        span
        for source in (
            build_system_prompt(""),
            submit_verdict.description,
            _evidence_field_description(),
        )
        for span in BACKTICK_SPAN.findall(source)
        if span not in FIXED_VOCABULARY
    ]
    assert len(spans) >= 3
    for span in spans:
        assert not any(span in text for text in texts), span
