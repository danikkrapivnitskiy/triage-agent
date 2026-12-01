"""The agent loop and the tool pipeline: no concrete tools, hooks or provider."""

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from triage import models, prompt
from triage.enums import ErrorCode, EventType, StopReason
from triage.hooks import HookFailed, HookRegistry, RunContext
from triage.llm import LLM
from triage.tools import InvalidArguments, ToolRegistry


def _hook_failed(failure: HookFailed, tool: str, state: models.RunState) -> models.ToolOutcome:
    state.note(EventType.ERROR, tool, hook=failure.hook, reason=failure.reason)
    return prompt.error_outcome(ErrorCode.HOOK_FAILED, str(failure))


def run_tool(
    call: models.ToolCall,
    registry: ToolRegistry,
    hooks: HookRegistry,
    ctx: models.ToolContext,
    state: models.RunState,
) -> models.ToolOutcome:
    """lookup -> validation -> pre hooks -> handler -> post hooks; failures become results."""
    item = registry.get(call.name)
    if item is None:
        return prompt.unknown_tool(call.name, registry.names())
    try:
        args = item.parse_args(call)
    except InvalidArguments as exc:
        return prompt.error_outcome(ErrorCode.INVALID_ARGS, str(exc))
    ctx.begin_call(call)
    try:
        blocked = hooks.run_pre_tool(call.name, ctx)
    except HookFailed as failure:
        return _hook_failed(failure, call.name, state)
    if blocked:
        state.note(EventType.HOOK, call.name, hook=blocked[0], reason=blocked[1].reason)
        return prompt.error_outcome(ErrorCode.BLOCKED, blocked[1].reason)
    try:
        outcome = models.ToolOutcome(item.handler(args, ctx))
    except Exception as exc:
        outcome = prompt.error_outcome(ErrorCode.TOOL_FAILED, prompt.describe(exc))
    try:  # the error text of a failed handler goes through the same post chain
        text, changed = hooks.run_post_tool(call.name, ctx, outcome.text)
    except HookFailed as failure:
        return _hook_failed(failure, call.name, state)
    for hook in changed:
        state.note(EventType.HOOK, call.name, hook=hook, reason="result transformed")
    return replace(outcome, text=text)


def _steps(
    llm: LLM,
    registry: ToolRegistry,
    hooks: HookRegistry,
    ctx: models.ToolContext,
    state: models.RunState,
    budget: models.RunBudget,
) -> StopReason:
    blocks = 0
    reminded = False  # total, not consecutive: a second tool-less reply ends the run
    for step in range(1, budget.max_steps + 1):
        state.steps = step
        response = llm.complete(state.system, state.messages, registry.schemas())
        state.record_model(response)
        state.messages.append(prompt.assistant_message(response))
        if not response.tool_calls:
            if reminded:
                return StopReason.NO_VERDICT
            reminded = True
            state.messages.append(prompt.user_message(prompt.REMINDER))
            continue
        for call in response.tool_calls:
            state.note(EventType.TOOL_CALL, call.name, args=call.args)
            outcome = run_tool(call, registry, hooks, ctx, state)
            state.note(EventType.TOOL_RESULT, call.name, result=outcome.text, error=outcome.error)
            state.messages.append(prompt.tool_message(call, outcome))
            if outcome.error is ErrorCode.BLOCKED:
                blocks += 1
            if call.name == models.SUBMIT_VERDICT_TOOL and outcome.error is None:
                # first verdict wins; args were validated in run_tool, this only builds the object
                state.verdict = state.verdict or models.Verdict.model_validate(call.args)
        if state.verdict:
            return StopReason.FINAL
        if blocks >= budget.max_blocks:
            return StopReason.BLOCKED
    return StopReason.MAX_STEPS


def run_agent(
    llm: LLM,
    registry: ToolRegistry,
    hooks: HookRegistry,
    root: Path,
    skill_index: str,
    skills: Mapping[str, str],
    run_id: str,
    budget: models.RunBudget,
) -> models.RunResult:
    run_ctx = RunContext(root, run_id)
    state = models.RunState(
        system=prompt.build_system_prompt(skill_index),
        messages=[prompt.user_message(prompt.build_first_message(root))],
    )
    stop = StopReason.ERROR
    try:
        hooks.run_pre_run(run_ctx)
        stop = _steps(llm, registry, hooks, models.ToolContext(root, run_id, skills), state, budget)
    except Exception as exc:
        state.note(EventType.ERROR, reason=prompt.describe(exc))
    finally:
        for failure in hooks.run_post_run(run_ctx, state.result(stop)):
            state.note(EventType.ERROR, hook=failure.hook, reason=failure.reason)
    return state.result(stop)
