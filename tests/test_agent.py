import ast
from functools import partial
from pathlib import Path

from helpers import SKILL_BODY, VERDICT_ARGS, call, reply, run
from pydantic import BaseModel

import triage.agent
from triage.enums import EventType, StopReason
from triage.hooks import Allow, Block, HookRegistry, RunContext
from triage.llm import LLM, Messages, ScriptedLLM, ToolSchemas
from triage.models import SUBMIT_VERDICT_TOOL, LLMResponse, RunResult, ToolCall, ToolContext
from triage.prompt import MAX_ERROR_CHARS
from triage.tools import ToolRegistry, read_log, submit_verdict, tool


class _EchoArgs(BaseModel):
    text: str


@tool
def echo(args: _EchoArgs, ctx: ToolContext) -> str:
    """Return the text unchanged."""
    return args.text


@tool
def leak(args: _EchoArgs, ctx: ToolContext) -> str:
    """Fails with a message that contains a secret."""
    raise RuntimeError(f"bad {args.text}")


@tool
def explode(args: _EchoArgs, ctx: ToolContext) -> str:
    """Always fails."""
    raise RuntimeError("disk on fire")


REGISTRY = ToolRegistry([echo, explode, leak, submit_verdict, read_log])


class _BrokenLLM:
    def complete(self, system: str, messages: Messages, tools: ToolSchemas) -> LLMResponse:
        raise ConnectionError("gateway down")


def _tool_results(llm: ScriptedLLM) -> list[str]:
    """Contents of all tool messages the model saw in its last request."""
    return [message["content"] for message in llm.calls[-1].messages if message["role"] == "tool"]


def _final(llm: LLM, root: Path, hooks: HookRegistry | None = None) -> RunResult:
    return run(llm, REGISTRY, root, hooks)


def test_unknown_tool_is_reported_and_loop_continues(root: Path) -> None:
    llm = ScriptedLLM([reply(call("nope")), reply(call("submit_verdict", VERDICT_ARGS))])
    result = _final(llm, root)
    assert result.stop_reason is StopReason.FINAL
    assert _tool_results(llm)[0] == (
        "ERROR[unknown_tool] 'nope'; available: echo, explode, leak, submit_verdict, read_log"
    )


def test_invalid_args_names_the_field_and_loop_continues(root: Path) -> None:
    llm = ScriptedLLM(
        [reply(call("echo", {"text": 5})), reply(call("submit_verdict", VERDICT_ARGS))]
    )
    result = _final(llm, root)
    assert result.stop_reason is StopReason.FINAL
    assert result.steps == 2
    assert _tool_results(llm)[0].startswith("ERROR[invalid_args] text:")


def test_malformed_arguments_from_the_provider_are_invalid_args_and_recoverable(
    root: Path,
) -> None:
    broken = ToolCall(id="c1", name="echo", args={}, arguments_error="not valid JSON (cut off)")
    llm = ScriptedLLM([reply(broken), reply(call("submit_verdict", VERDICT_ARGS))])
    result = _final(llm, root)
    assert result.stop_reason is StopReason.FINAL
    assert result.steps == 2
    assert _tool_results(llm) == ["ERROR[invalid_args] not valid JSON (cut off)"]


def test_malformed_arguments_win_over_args_that_would_validate(root: Path) -> None:
    broken = ToolCall(id="c1", name="echo", args={"text": "x"}, arguments_error="bad")
    llm = ScriptedLLM([reply(broken), reply()])
    _final(llm, root)
    assert _tool_results(llm) == ["ERROR[invalid_args] bad"]


def test_handler_error_shows_type_and_message_without_stack(root: Path) -> None:
    llm = ScriptedLLM([reply(call("explode", {"text": "x"})), reply()])
    _final(llm, root)
    assert _tool_results(llm) == ["ERROR[tool_failed] RuntimeError: disk on fire"]


def test_tool_error_from_tools_module_is_a_tool_failure(root: Path) -> None:
    llm = ScriptedLLM([reply(call("read_log", {"test_id": "missing"})), reply()])
    _final(llm, root)
    assert _tool_results(llm) == ["ERROR[tool_failed] ToolError: log for 'missing' not found"]


def test_model_looping_on_one_tool_ends_with_max_steps(root: Path) -> None:
    llm = ScriptedLLM([reply(call("echo", {"text": "a"}, id=f"c{index}")) for index in range(10)])
    result = run(llm, REGISTRY, root, max_steps=4)
    assert result.stop_reason is StopReason.MAX_STEPS
    assert result.steps == 4
    assert len(llm.calls) == 4
    assert result.verdict is None


def test_valid_submit_verdict_is_final(root: Path) -> None:
    llm = ScriptedLLM([reply(call("submit_verdict", VERDICT_ARGS))])
    result = _final(llm, root)
    assert result.stop_reason is StopReason.FINAL
    assert result.verdict is not None
    assert result.verdict.evidence == ["line 2"]
    assert result.steps == 1


def test_invalid_then_valid_submit_verdict(root: Path) -> None:
    bad = {**VERDICT_ARGS, "confidence": 3}
    llm = ScriptedLLM(
        [reply(call("submit_verdict", bad)), reply(call("submit_verdict", VERDICT_ARGS))]
    )
    result = _final(llm, root)
    assert result.stop_reason is StopReason.FINAL
    assert result.steps == 2
    assert _tool_results(llm)[0].startswith("ERROR[invalid_args] confidence:")


def test_invalid_submit_verdict_alone_does_not_end_the_run(root: Path) -> None:
    bad = {**VERDICT_ARGS, "evidence": []}
    llm = ScriptedLLM([reply(call("submit_verdict", bad)), reply()])
    result = _final(llm, root)
    assert result.verdict is None
    assert result.stop_reason is not StopReason.FINAL


def test_two_responses_without_tools_remind_then_no_verdict(root: Path) -> None:
    llm = ScriptedLLM([reply(text="hmm"), reply(text="still hmm")])
    result = _final(llm, root)
    assert result.stop_reason is StopReason.NO_VERDICT
    assert result.steps == 2
    last_messages = llm.calls[-1].messages
    assert last_messages[-1]["role"] == "user"
    assert "submit_verdict" in last_messages[-1]["content"]


def test_empty_response_then_verdict_is_still_final(root: Path) -> None:
    llm = ScriptedLLM([reply(), reply(call("submit_verdict", VERDICT_ARGS))])
    assert _final(llm, root).stop_reason is StopReason.FINAL


def test_three_blocks_end_with_blocked(root: Path) -> None:
    hooks = HookRegistry()
    hooks.pre_tool("echo")(lambda ctx: Block("echo is forbidden"))
    llm = ScriptedLLM([reply(call("echo", {"text": "a"}, id=f"c{index}")) for index in range(5)])
    result = run(llm, REGISTRY, root, hooks)
    assert result.stop_reason is StopReason.BLOCKED
    assert result.steps == 3
    assert _tool_results(llm)[0] == "ERROR[blocked] echo is forbidden"


def test_hook_block_is_recorded_as_event(root: Path) -> None:
    def deny_echo(ctx: ToolContext) -> Allow | Block:
        return Block("no echo today")

    hooks = HookRegistry()
    hooks.pre_tool("echo")(deny_echo)
    llm = ScriptedLLM(
        [reply(call("echo", {"text": "a"})), reply(call("submit_verdict", VERDICT_ARGS))]
    )
    result = run(llm, REGISTRY, root, hooks)
    blocks = [event for event in result.events if event.type is EventType.HOOK]
    assert len(blocks) == 1
    assert (blocks[0].hook, blocks[0].tool, blocks[0].reason, blocks[0].step) == (
        "deny_echo",
        "echo",
        "no echo today",
        1,
    )


def test_post_hook_transform_is_recorded_and_seen_by_model(root: Path) -> None:
    hooks = HookRegistry()

    @hooks.post_tool()
    def shout(ctx: ToolContext, result: str) -> str:
        return result.upper()

    llm = ScriptedLLM([reply(call("echo", {"text": "quiet"})), reply()])
    result = run(llm, REGISTRY, root, hooks)
    assert _tool_results(llm) == ["QUIET"]
    transforms = [event for event in result.events if event.type is EventType.HOOK]
    assert [(event.hook, event.tool) for event in transforms] == [("shout", "echo")]


def test_provider_exception_ends_with_error_and_post_run_still_runs(root: Path) -> None:
    seen: list[RunResult] = []
    hooks = HookRegistry()
    hooks.post_run(lambda ctx, result: seen.append(result))
    result = _final(_BrokenLLM(), root, hooks)
    assert result.stop_reason is StopReason.ERROR
    assert [run_result.stop_reason for run_result in seen] == [StopReason.ERROR]
    errors = [event for event in result.events if event.type is EventType.ERROR]
    assert [event.reason for event in errors] == ["ConnectionError: gateway down"]


def test_pre_run_failure_is_error_and_post_run_still_runs(root: Path) -> None:
    ran: list[str] = []
    hooks = HookRegistry()

    def broken_fixture(ctx: RunContext) -> None:
        raise ValueError("no junit.xml")

    hooks.pre_run(broken_fixture)
    hooks.post_run(lambda ctx, result: ran.append(result.stop_reason))
    llm = ScriptedLLM([reply(call("submit_verdict", VERDICT_ARGS))])
    result = _final(llm, root, hooks)
    assert result.stop_reason is StopReason.ERROR
    assert ran == [StopReason.ERROR]
    assert llm.calls == []


def test_script_exhaustion_surfaces_as_run_error(root: Path) -> None:
    result = _final(ScriptedLLM([reply(call("echo", {"text": "a"}))]), root)
    assert result.stop_reason is StopReason.ERROR
    assert result.steps == 2


def test_post_hook_failure_is_hook_failed_and_result_not_returned(root: Path) -> None:
    hooks = HookRegistry()

    def broken(ctx: ToolContext, result: str) -> str:
        raise KeyError("boom")

    hooks.post_tool()(broken)
    llm = ScriptedLLM([reply(call("echo", {"text": "secret"})), reply()])
    _final(llm, root, hooks)
    [seen] = _tool_results(llm)
    assert seen.startswith("ERROR[hook_failed]")
    assert "secret" not in seen


def test_pre_hook_failure_is_hook_failed(root: Path) -> None:
    hooks = HookRegistry()

    def broken(ctx: ToolContext) -> Allow | Block:
        raise KeyError("boom")

    hooks.pre_tool()(broken)
    llm = ScriptedLLM([reply(call("echo", {"text": "a"})), reply()])
    _final(llm, root, hooks)
    assert _tool_results(llm)[0].startswith("ERROR[hook_failed]")


def test_several_calls_in_one_response_run_in_order(root: Path) -> None:
    calls = [
        call("echo", {"text": text}, id=f"c{index}")
        for index, text in enumerate(["one", "two", "three"])
    ]
    llm = ScriptedLLM([reply(*calls), reply()])
    result = _final(llm, root)
    assert _tool_results(llm) == ["one", "two", "three"]
    assert [event.args for event in result.events if event.type is EventType.TOOL_CALL] == [
        {"text": "one"},
        {"text": "two"},
        {"text": "three"},
    ]
    ids = [
        message["tool_call_id"] for message in llm.calls[-1].messages if message["role"] == "tool"
    ]
    assert ids == ["c0", "c1", "c2"]


def test_new_tool_needs_no_change_in_agent_module(root: Path) -> None:
    class _ReverseArgs(BaseModel):
        text: str

    @tool
    def reverse(args: _ReverseArgs, ctx: ToolContext) -> str:
        """Reverse the text."""
        return args.text[::-1]

    llm = ScriptedLLM([reply(call("reverse", {"text": "abc"})), reply()])
    run(llm, ToolRegistry([reverse, submit_verdict]), root)
    assert _tool_results(llm) == ["cba"]
    assert [schema["name"] for schema in llm.calls[0].tools] == ["reverse", "submit_verdict"]


def test_agent_module_stays_small_and_independent() -> None:
    source = Path(triage.agent.__file__).read_text()
    assert len(source.splitlines()) <= 120
    imported = {
        node.module
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom) and node.module
    }
    forbidden = {"triage.config", "triage.cli", "triage.skills"}
    assert not imported & forbidden
    for concrete in ("list_failures", "read_log", "get_test_source", "load_skill", "GatewayLLM"):
        assert concrete not in source


def test_system_prompt_has_index_but_never_skill_bodies(root: Path) -> None:
    llm = ScriptedLLM([reply(call("submit_verdict", VERDICT_ARGS))])
    _final(llm, root)
    system = llm.calls[0].system
    for name in ("product_bug", "flaky", "env_issue", "test_bug", "unknown"):
        assert name in system
    assert system.endswith("flaky: how to spot flakiness")
    assert "load_skill" not in system  # the tool describes itself
    assert "submit_verdict" not in system
    assert SKILL_BODY not in system
    assert all(SKILL_BODY not in str(message) for message in llm.calls[0].messages)
    assert str(root) in llm.calls[0].messages[0]["content"]


def test_call_counts_are_tracked_for_call_limit_hook(root: Path) -> None:
    seen: list[int] = []
    hooks = HookRegistry()

    def count(ctx: ToolContext) -> Allow | Block:
        seen.append(ctx.call_counts["echo"])
        return Allow()

    hooks.pre_tool("echo")(count)
    llm = ScriptedLLM([reply(call("echo", {"text": "a"}), call("echo", {"text": "b"})), reply()])
    _final(llm, root, hooks)
    assert seen == [1, 2]


def test_transcript_events_are_well_formed(root: Path) -> None:
    llm = ScriptedLLM(
        [
            reply(call("echo", {"text": "a"}), call("nope"), text="looking"),
            reply(call("submit_verdict", VERDICT_ARGS)),
        ]
    )
    result = _final(llm, root)
    summary = [(event.step, event.type, event.tool) for event in result.events]
    assert summary == [
        (1, EventType.MODEL, None),
        (1, EventType.TOOL_CALL, "echo"),
        (1, EventType.TOOL_RESULT, "echo"),
        (1, EventType.TOOL_CALL, "nope"),
        (1, EventType.TOOL_RESULT, "nope"),
        (2, EventType.MODEL, None),
        (2, EventType.TOOL_CALL, "submit_verdict"),
        (2, EventType.TOOL_RESULT, "submit_verdict"),
    ]
    model_events = [event for event in result.events if event.type is EventType.MODEL]
    assert all(event.usage is not None for event in model_events)
    assert model_events[0].result == "looking"
    assert result.usage.input_tokens == 20
    assert result.usage.output_tokens == 4
    assert result.duration_s >= 0
    RunResult.model_validate_json(result.model_dump_json())


def test_llm_receives_tool_schemas_and_does_not_see_later_history(root: Path) -> None:
    llm = ScriptedLLM([reply(call("echo", {"text": "a"})), reply()])
    _final(llm, root)
    assert [schema["name"] for schema in llm.calls[0].tools] == REGISTRY.names()
    assert len(llm.calls[0].messages) == 1
    assert len(llm.calls[1].messages) == 3


def test_terminal_tool_name_matches_the_constant_the_loop_uses() -> None:
    assert submit_verdict.name == SUBMIT_VERDICT_TOOL


def _masking_hook(hooks: HookRegistry, marker: str) -> None:
    @hooks.post_tool()
    def mask(ctx: ToolContext, result: str) -> str:
        return result.replace(marker, "[REDACTED]")


def test_tool_failed_text_goes_through_the_post_chain(root: Path) -> None:
    hooks = HookRegistry()
    _masking_hook(hooks, "s3cret")
    llm = ScriptedLLM([reply(call("leak", {"text": "s3cret"})), reply()])
    result = run(llm, REGISTRY, root, hooks)
    assert _tool_results(llm) == ["ERROR[tool_failed] RuntimeError: bad [REDACTED]"]
    assert [
        (event.type, event.hook) for event in result.events if event.type is EventType.HOOK
    ] == [(EventType.HOOK, "mask")]


def test_long_exception_message_is_capped(root: Path) -> None:
    llm = ScriptedLLM([reply(call("leak", {"text": "x" * 1000})), reply()])
    _final(llm, root)
    [text] = _tool_results(llm)
    assert text.startswith("ERROR[tool_failed] RuntimeError: bad xxx")
    assert text.endswith("...")
    assert len(text) == len("ERROR[tool_failed] ") + MAX_ERROR_CHARS


def test_post_chain_failure_on_an_error_text_is_a_capped_hook_failed(root: Path) -> None:
    hooks = HookRegistry()

    @hooks.post_tool()
    def broken(ctx: ToolContext, result: str) -> str:
        raise ValueError("y" * 1000)

    llm = ScriptedLLM([reply(call("explode", {"text": "a"})), reply()])
    result = run(llm, REGISTRY, root, hooks)
    [text] = _tool_results(llm)
    assert text.startswith("ERROR[hook_failed] broken: ValueError: yyy")
    assert len(text) == len("ERROR[hook_failed] ") + MAX_ERROR_CHARS
    assert "disk on fire" not in text
    [event] = [event for event in result.events if event.type is EventType.ERROR and event.hook]
    assert (event.hook, event.tool, event.step) == ("broken", "explode", 1)
    assert event.reason == "ValueError: " + "y" * 1000


def test_hook_failed_names_the_hook_and_is_recorded(root: Path) -> None:
    hooks = HookRegistry()

    def flaky_guard(ctx: ToolContext) -> Allow | Block:
        raise KeyError("boom")

    hooks.pre_tool()(flaky_guard)
    llm = ScriptedLLM([reply(call("echo", {"text": "a"})), reply()])
    result = run(llm, REGISTRY, root, hooks)
    assert _tool_results(llm) == ["ERROR[hook_failed] flaky_guard: KeyError: 'boom'"]
    [event] = [event for event in result.events if event.type is EventType.ERROR and event.hook]
    assert (event.hook, event.reason, event.tool) == ("flaky_guard", "KeyError: 'boom'", "echo")


def _deny(reason: str, ctx: ToolContext) -> Allow | Block:
    return Block(reason)


def test_partial_hook_without_dunder_name_still_blocks(root: Path) -> None:
    hooks = HookRegistry()
    hooks.pre_tool("echo")(partial(_deny, "partial says no"))
    llm = ScriptedLLM([reply(call("echo", {"text": "a"})), reply()])
    result = run(llm, REGISTRY, root, hooks)
    assert _tool_results(llm) == ["ERROR[blocked] partial says no"]
    [event] = [event for event in result.events if event.type is EventType.HOOK]
    assert event.hook == "_deny"


def test_every_post_run_hook_runs_and_failures_never_propagate(root: Path) -> None:
    ran: list[str] = []
    hooks = HookRegistry()

    def first(ctx: RunContext, result: RunResult) -> None:
        ran.append("first")
        raise OSError("disk full")

    def second(ctx: RunContext, result: RunResult) -> None:
        ran.append("second")

    hooks.post_run(first)
    hooks.post_run(second)
    llm = ScriptedLLM([reply(call("submit_verdict", VERDICT_ARGS))])
    result = run(llm, REGISTRY, root, hooks)
    assert ran == ["first", "second"]
    assert result.stop_reason is StopReason.FINAL
    assert result.verdict is not None
    [event] = [event for event in result.events if event.type is EventType.ERROR]
    assert (event.hook, event.reason) == ("first", "OSError: disk full")


def test_post_run_failure_keeps_the_original_error_stop_reason(root: Path) -> None:
    hooks = HookRegistry()

    def broken(ctx: RunContext, result: RunResult) -> None:
        raise OSError("disk full")

    hooks.post_run(broken)
    result = run(_BrokenLLM(), REGISTRY, root, hooks)
    assert result.stop_reason is StopReason.ERROR
    reasons = [event.reason for event in result.events if event.type is EventType.ERROR]
    assert reasons == ["ConnectionError: gateway down", "OSError: disk full"]


def test_first_accepted_verdict_wins(root: Path) -> None:
    other = {**VERDICT_ARGS, "category": "env_issue"}
    llm = ScriptedLLM(
        [
            reply(
                call("submit_verdict", VERDICT_ARGS, id="a"),
                call("submit_verdict", other, id="b"),
            )
        ]
    )
    result = _final(llm, root)
    assert result.verdict is not None
    assert result.verdict.category == "flaky"
    assert result.stop_reason is StopReason.FINAL


def test_invalid_verdict_does_not_shadow_a_later_valid_one_in_the_same_response(
    root: Path,
) -> None:
    bad = {**VERDICT_ARGS, "confidence": 5}
    llm = ScriptedLLM(
        [reply(call("submit_verdict", bad, id="a"), call("submit_verdict", VERDICT_ARGS, id="b"))]
    )
    result = _final(llm, root)
    assert result.verdict is not None
    assert result.verdict.confidence == 0.7


def test_blocked_call_still_increments_call_counts(root: Path) -> None:
    seen: list[int] = []
    hooks = HookRegistry()

    @hooks.pre_tool("echo")
    def record(ctx: ToolContext) -> Allow | Block:
        seen.append(ctx.call_counts["echo"])
        return Allow()

    hooks.pre_tool("echo")(lambda ctx: Block("no"))
    llm = ScriptedLLM([reply(call("echo", {"text": "a"}), call("echo", {"text": "b"})), reply()])
    run(llm, REGISTRY, root, hooks)
    assert seen == [1, 2]


def test_reminder_is_counted_in_total_not_consecutively(root: Path) -> None:
    llm = ScriptedLLM([reply(), reply(call("echo", {"text": "a"})), reply()])
    result = _final(llm, root)
    assert result.stop_reason is StopReason.NO_VERDICT
    assert result.steps == 3


def test_verdict_in_the_same_batch_as_the_last_block_is_final(root: Path) -> None:
    hooks = HookRegistry()
    hooks.pre_tool("echo")(lambda ctx: Block("no"))
    echoes = [call("echo", {"text": "a"}, id=f"e{index}") for index in range(3)]
    llm = ScriptedLLM([reply(*echoes, call("submit_verdict", VERDICT_ARGS, id="v"))])
    result = run(llm, REGISTRY, root, hooks, max_blocks=3)
    assert result.stop_reason is StopReason.FINAL


def test_assistant_message_omits_tool_calls_when_there_are_none(root: Path) -> None:
    llm = ScriptedLLM([reply(text="thinking"), reply(call("echo", {"text": "a"})), reply()])
    _final(llm, root)
    first, second = llm.calls[1].messages[1], llm.calls[2].messages[3]
    assert first == {"role": "assistant", "content": "thinking"}
    assert second["tool_calls"] == [{"id": "c1", "name": "echo", "args": {"text": "a"}}]
