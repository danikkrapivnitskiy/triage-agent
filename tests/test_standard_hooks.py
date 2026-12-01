import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from helpers import VERDICT_ARGS, call, reply, run

from triage.agent import run_tool
from triage.enums import EventType, StopReason
from triage.hooks import Allow, Block, HookRegistry, RunContext
from triage.llm import ScriptedLLM
from triage.models import Event, RunResult, RunState, ToolContext, Usage
from triage.standard_hooks import (
    InvalidFixture,
    call_limit,
    mask_secrets,
    path_guard,
    redact_secrets,
    save_transcript,
    standard_hooks,
    truncate,
    validate_fixture,
)
from triage.tools import (
    ReadLogArgs,
    ToolRegistry,
    get_test_source,
    list_failures,
    read_log,
    submit_verdict,
    tool,
)

GHP = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
AKIA = "AKIAIOSFODNN7EXAMPLE"
SK = "sk-proj-abcdefghijklmnop1234"


def _tool_ctx(root: Path, tool_name: str, args: dict[str, Any], **counts: int) -> ToolContext:
    return ToolContext(root=root, run_id="r", tool=tool_name, args=args, call_counts=dict(counts))


def _standard(runs_dir: Path, max_chars: int = 4000) -> HookRegistry:
    return standard_hooks(
        runs_dir, tool_call_limit=3, load_skill_call_limit=2, tool_result_max_chars=max_chars
    )


def _outside_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    outside = tmp_path_factory.mktemp("outside") / "secret.log"
    outside.write_text("outside")
    return outside


def _result(**changes: Any) -> RunResult:
    fields: dict[str, Any] = {
        "verdict": None,
        "stop_reason": StopReason.BLOCKED,
        "steps": 2,
        "events": [],
        "usage": Usage(input_tokens=5, output_tokens=1),
        "duration_s": 0.5,
    }
    return RunResult(**{**fields, **changes})


# validate_fixture


def test_validate_fixture_accepts_complete_fixture(root: Path) -> None:
    validate_fixture(RunContext(root, "r"))


@pytest.mark.parametrize(("missing", "expected"), [("junit.xml", "junit.xml"), ("logs", "logs/")])
def test_validate_fixture_names_what_is_missing(root: Path, missing: str, expected: str) -> None:
    target = root / missing
    if target.is_dir():
        for item in target.iterdir():
            item.unlink()
        target.rmdir()
    else:
        target.unlink()
    with pytest.raises(InvalidFixture, match=expected):
        validate_fixture(RunContext(root, "r"))


# path_guard


@pytest.mark.parametrize("test_id", ["../../etc/passwd", "/etc/passwd", "t\x00pay", "../../junit"])
def test_path_guard_blocks_escaping_log_ids(root: Path, test_id: str) -> None:
    decision = path_guard(_tool_ctx(root, "read_log", {"test_id": test_id}))
    assert isinstance(decision, Block)


def test_path_guard_blocks_outward_symlink(
    root: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    (root / "logs" / "evil.log").symlink_to(_outside_file(tmp_path_factory))
    assert isinstance(path_guard(_tool_ctx(root, "read_log", {"test_id": "evil"})), Block)


def test_path_guard_allows_inward_symlink(root: Path) -> None:
    (root / "logs" / "alias.log").symlink_to(root / "logs" / "t_pay.log")
    assert isinstance(path_guard(_tool_ctx(root, "read_log", {"test_id": "alias"})), Allow)


def test_path_guard_allows_normal_and_unknown_ids(root: Path) -> None:
    assert isinstance(path_guard(_tool_ctx(root, "read_log", {"test_id": "t_pay"})), Allow)
    assert isinstance(path_guard(_tool_ctx(root, "read_log", {"test_id": "missing"})), Allow)
    assert isinstance(path_guard(_tool_ctx(root, "get_test_source", {"test_id": "nope"})), Allow)


def test_path_guard_checks_source_path_from_junit(root: Path) -> None:
    ctx = _tool_ctx(root, "get_test_source", {"test_id": "t_pay"})
    assert isinstance(path_guard(ctx), Allow)
    junit = root / "junit.xml"
    junit.write_text(junit.read_text().replace("tests/test_pay.py", "../../etc/passwd", 1))
    assert isinstance(path_guard(ctx), Block)


def test_path_guard_blocks_non_string_id(root: Path) -> None:
    assert isinstance(path_guard(_tool_ctx(root, "read_log", {"test_id": 5})), Block)


def test_blocked_path_never_reaches_the_handler(root: Path) -> None:
    reached: list[str] = []

    @tool
    def read_log(args: ReadLogArgs, ctx: ToolContext) -> str:
        """Spy standing in for the real handler."""
        reached.append(args.test_id)
        return "log"

    hooks = _standard(root / "runs", 4000)
    registry = ToolRegistry([read_log])
    ctx = ToolContext(root=root, run_id="r")
    state = RunState()
    blocked = run_tool(
        call("read_log", {"test_id": "../../etc/passwd"}), registry, hooks, ctx, state
    )
    allowed = run_tool(call("read_log", {"test_id": "t_pay"}), registry, hooks, ctx, state)
    assert blocked.text == "ERROR[blocked] path is outside the fixture root"
    assert allowed.text == "log"
    assert reached == ["t_pay"]
    assert [(event.type, event.hook) for event in state.events] == [(EventType.HOOK, "path_guard")]


# call_limit


def test_call_limit_blocks_the_call_after_the_limit(root: Path) -> None:
    for count, blocked in [(1, False), (3, False), (4, True)]:
        decision = call_limit(_tool_ctx(root, "read_log", {}, read_log=count), limit=3)
        assert isinstance(decision, Block) is blocked


def test_fourth_read_log_is_blocked_and_load_skill_has_its_own_limit(root: Path) -> None:
    hooks = _standard(root / "runs", 4000)
    ctx = ToolContext(root=root, run_id="r")
    outcomes = []
    for _ in range(4):
        ctx.begin_call(call("read_log", {"test_id": "t_pay"}))
        outcomes.append(hooks.run_pre_tool("read_log", ctx))
    assert [outcome is not None for outcome in outcomes] == [False, False, False, True]
    assert outcomes[3] is not None
    assert outcomes[3][0] == "call_limit"
    skills = []
    for _ in range(3):
        ctx.begin_call(call("load_skill", {"name": "flaky"}))
        skills.append(hooks.run_pre_tool("load_skill", ctx))
    assert [skill is not None for skill in skills] == [False, False, True]


# redact_secrets


@pytest.mark.parametrize(
    "secret",
    [
        GHP,
        AKIA,
        SK,
        "Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
        "password=hunter2",
        "token=abc123xyz",
        "api_key=zzz999",
        "access_token=abc123xyz",
    ],
)
def test_redact_masks_each_secret_kind(secret: str) -> None:
    value = secret.split("=")[-1].split()[-1]
    masked = mask_secrets(f"before {secret} after")
    assert value not in masked
    assert "[REDACTED]" in masked
    assert masked.startswith("before ") and masked.endswith(" after")


def test_redact_keeps_the_key_of_a_pair_and_ordinary_text() -> None:
    assert mask_secrets("password=hunter2&x=1") == "password=[REDACTED]&x=1"
    ordinary = "task-runner-configuration max_tokens=5 AssertionError: expected 200"
    assert mask_secrets(ordinary) == ordinary


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ('password="x y z"', "password=[REDACTED]"),
        ("token='x y'", "token=[REDACTED]"),
        ('api_key = "x"', "api_key = [REDACTED]"),
        ("password: hunter2", "password: [REDACTED]"),
        ('{"token": "abc def"}', '{"token": [REDACTED]}'),
        ("API-KEY=abc", "API-KEY=[REDACTED]"),
        ("apikey: abc", "apikey: [REDACTED]"),
        ("Authorization: bearer abcdefgh12345", "Authorization: [REDACTED]"),
        ("Password=abc, next=1", "Password=[REDACTED], next=1"),
    ],
)
def test_redact_masks_quoted_colon_and_json_forms(text: str, masked: str) -> None:
    assert mask_secrets(text) == masked


@pytest.mark.parametrize(
    "line",
    [
        "a" * 50_000,
        "password" * 5_000,
        "password=" + " " * 50_000,
        'password="' * 5_000,
        "Bearer " + " " * 50_000,
        "token: " * 7_000,
    ],
)
def test_redact_is_fast_on_hostile_input(line: str) -> None:
    started = time.monotonic()
    mask_secrets(line)
    assert time.monotonic() - started < 1


def test_redact_hook_is_the_same_masking(root: Path) -> None:
    assert redact_secrets(_tool_ctx(root, "read_log", {}), f"x {GHP}") == "x [REDACTED]"


# truncate


def test_truncate_keeps_the_marker_inside_the_limit(root: Path) -> None:
    ctx = _tool_ctx(root, "read_log", {})
    assert truncate(ctx, "a" * 50, limit=50) == "a" * 50
    for size in (51, 100, 1000, 123456):
        result = truncate(ctx, "a" * size, limit=50)
        kept = result.index("... [truncated")
        assert len(result) <= 50
        assert result[:kept] == "a" * kept
        assert result.endswith(f"... [truncated {size - kept} chars]")


def test_secret_on_the_truncation_boundary_leaves_no_fragment(root: Path) -> None:
    hooks = _standard(root / "runs", 100)
    ctx = ToolContext(root=root, run_id="r")
    for start in range(60, 100):
        text = "x" * start + GHP + " tail" * 20
        result, changed = hooks.run_post_tool("read_log", ctx, text)
        assert len(result) <= 100
        assert result.startswith("x" * 60)
        assert "ghp_" not in result
        assert GHP[4:10] not in result
        assert changed == ["redact_secrets", "truncate"]


# save_transcript


def fixed_clock() -> datetime:
    return datetime(2026, 1, 1, tzinfo=UTC)


def test_save_transcript_writes_full_result_as_json(tmp_path: Path) -> None:
    runs = tmp_path / "new" / "runs"
    save_transcript(
        RunContext(tmp_path / "run 007", "r"), _result(), runs_dir=runs, clock=fixed_clock
    )
    (written,) = runs.iterdir()
    assert written.name.startswith("run_007-") and written.suffix == ".json"
    data = json.loads(written.read_text())
    assert data["stop_reason"] == "blocked"
    assert data["events"] == []
    assert data["usage"] == {"input_tokens": 5, "output_tokens": 1}


def test_save_transcript_never_writes_a_secret(tmp_path: Path) -> None:
    events = [
        Event(step=1, type=EventType.TOOL_CALL, tool="read_log", args={"test_id": GHP}),
        Event(step=1, type=EventType.ERROR, hook="x", reason=f"boom password=hunter2 {GHP}"),
        Event(step=1, type=EventType.TOOL_RESULT, result=f"line\nAuthorization: Bearer {SK}\n"),
    ]
    runs = tmp_path / "runs"
    save_transcript(
        RunContext(tmp_path, "r"), _result(events=events), runs_dir=runs, clock=fixed_clock
    )
    text = next(runs.iterdir()).read_text()
    for secret in (GHP, "hunter2", SK):
        assert secret not in text
    assert json.loads(text)["events"][1]["reason"] == "boom password=[REDACTED] [REDACTED]"


def test_masked_transcript_is_still_valid_json(tmp_path: Path) -> None:
    reason = 'say "hi" \\ C:\\dir\nnew password="a \\"b\\" c" end'
    events = [
        Event(step=1, type=EventType.ERROR, reason=reason),
        Event(step=1, type=EventType.TOOL_CALL, tool="x", args={"api_key": "k", "n": 1}),
    ]
    runs = tmp_path / "runs"
    save_transcript(
        RunContext(tmp_path, "r"), _result(events=events), runs_dir=runs, clock=fixed_clock
    )
    data = json.loads(next(runs.iterdir()).read_text())
    assert data["events"][0]["reason"].startswith('say "hi" \\ C:\\dir\nnew password=[REDACTED]')
    assert data["events"][1]["args"] == {"api_key": "[REDACTED]", "n": 1}


def test_save_transcript_names_the_file_with_the_injected_clock(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    save_transcript(
        RunContext(tmp_path / "run_1", "r"), _result(), runs_dir=runs, clock=fixed_clock
    )
    assert next(runs.iterdir()).name == "run_1-20260101T000000000000Z.json"


def test_save_transcript_refuses_to_overwrite(tmp_path: Path) -> None:
    ctx = RunContext(tmp_path, "r")
    save_transcript(ctx, _result(), runs_dir=tmp_path / "runs", clock=fixed_clock)
    with pytest.raises(FileExistsError):
        save_transcript(ctx, _result(), runs_dir=tmp_path / "runs", clock=fixed_clock)


def test_save_transcript_names_the_file_after_the_resolved_folder(tmp_path: Path) -> None:
    folder = tmp_path / "run_042"
    folder.mkdir()
    runs = tmp_path / "runs"
    save_transcript(RunContext(folder / "..", "r"), _result(), runs_dir=runs, clock=fixed_clock)
    assert next(runs.iterdir()).name.startswith(f"{tmp_path.name}-")


# end to end


def test_traversal_attempts_are_blocked_recorded_and_end_the_run(
    root: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    runs = tmp_path_factory.mktemp("runs")
    registry = ToolRegistry([list_failures, read_log, get_test_source, submit_verdict])
    llm = ScriptedLLM(
        [
            reply(call("read_log", {"test_id": "../../etc/passwd"}, id="a")),
            reply(call("read_log", {"test_id": "/etc/passwd"}, id="b")),
            reply(call("read_log", {"test_id": "../../junit"}, id="c")),
            reply(call("submit_verdict", VERDICT_ARGS)),
        ]
    )
    result = run(llm, registry, root, _standard(runs))
    assert result.stop_reason is StopReason.BLOCKED
    blocks = [event for event in result.events if event.type is EventType.HOOK]
    assert [(event.hook, event.tool, event.reason) for event in blocks] == [
        ("path_guard", "read_log", "path is outside the fixture root")
    ] * 3
    assert {
        message["content"] for message in llm.calls[-1].messages if message["role"] == "tool"
    } == {"ERROR[blocked] path is outside the fixture root"}
    (saved,) = runs.iterdir()
    assert json.loads(saved.read_text())["stop_reason"] == "blocked"


def test_model_sees_masked_and_capped_log_and_disk_has_no_secret(
    root: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    (root / "logs" / "t_pay.log").write_text(f"Authorization: Bearer {SK}\n" + "x" * 500)
    runs = tmp_path_factory.mktemp("runs")
    registry = ToolRegistry([read_log, submit_verdict])
    llm = ScriptedLLM(
        [reply(call("read_log", {"test_id": "t_pay"})), reply(call("submit_verdict", VERDICT_ARGS))]
    )
    result = run(llm, registry, root, _standard(runs, 120))
    assert result.stop_reason is StopReason.FINAL
    seen = next(
        message["content"] for message in llm.calls[-1].messages if message["role"] == "tool"
    )
    assert SK not in seen
    assert seen.startswith("Authorization: Bearer [REDACTED]\n")
    assert len(seen) <= 120
    assert seen.endswith("chars]")
    assert SK not in next(runs.iterdir()).read_text()
