"""Hook plumbing: types and ``HookRegistry``. Concrete hooks are added in stage 3."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from triage.models import RunResult, ToolContext


class Allow:
    """Returned by a ``pre_tool`` hook that lets the call through."""


@dataclass
class Block:
    reason: str


@dataclass(frozen=True)
class RunContext:
    root: Path
    run_id: str


PreRunHook = Callable[[RunContext], None]
PreToolHook = Callable[[ToolContext], Allow | Block]
PostToolHook = Callable[[ToolContext, str], str]
PostRunHook = Callable[[RunContext, RunResult], None]


def hook_name(hook: Callable[..., object]) -> str:
    """Name for transcripts; also works for ``functools.partial`` and callable objects."""
    target = hook.func if isinstance(hook, partial) else hook
    return getattr(target, "__name__", type(target).__name__)


class HookFailed(Exception):
    """A hook raised; remembers which one so the transcript and the model can name it."""

    def __init__(self, hook: str, cause: Exception) -> None:
        self.hook = hook
        self.reason = f"{type(cause).__name__}: {cause}"
        super().__init__(f"{hook}: {self.reason}")


def _call[**Params, Result](
    hook: Callable[Params, Result], *args: Params.args, **kwargs: Params.kwargs
) -> Result:
    try:
        return hook(*args, **kwargs)
    except Exception as exc:
        raise HookFailed(hook_name(hook), exc) from exc


def _applies(tools: frozenset[str], name: str) -> bool:
    return not tools or name in tools


class HookRegistry:
    """Hooks of one event run in registration order; an empty tool filter means all tools."""

    def __init__(self) -> None:
        self._pre_run: list[PreRunHook] = []
        self._pre_tool: list[tuple[frozenset[str], PreToolHook]] = []
        self._post_tool: list[tuple[frozenset[str], PostToolHook]] = []
        self._post_run: list[PostRunHook] = []

    def pre_run(self, hook: PreRunHook) -> PreRunHook:
        self._pre_run.append(hook)
        return hook

    def post_run(self, hook: PostRunHook) -> PostRunHook:
        self._post_run.append(hook)
        return hook

    def pre_tool(self, *tools: str) -> Callable[[PreToolHook], PreToolHook]:
        def register(hook: PreToolHook) -> PreToolHook:
            self._pre_tool.append((frozenset(tools), hook))
            return hook

        return register

    def post_tool(self, *tools: str) -> Callable[[PostToolHook], PostToolHook]:
        def register(hook: PostToolHook) -> PostToolHook:
            self._post_tool.append((frozenset(tools), hook))
            return hook

        return register

    def run_pre_run(self, ctx: RunContext) -> None:
        for hook in self._pre_run:
            _call(hook, ctx)

    def run_post_run(self, ctx: RunContext, result: RunResult) -> list[HookFailed]:
        """Run every post_run hook even if one fails; failures are returned, never raised."""
        failures: list[HookFailed] = []
        for hook in self._post_run:
            try:
                _call(hook, ctx, result)
            except HookFailed as failure:
                failures.append(failure)
        return failures

    def run_pre_tool(self, name: str, ctx: ToolContext) -> tuple[str, Block] | None:
        """Return ``(hook name, Block)`` of the first blocking hook, or ``None`` if all allow."""
        for tools, hook in self._pre_tool:
            if _applies(tools, name) and isinstance(decision := _call(hook, ctx), Block):
                return hook_name(hook), decision
        return None

    def run_post_tool(self, name: str, ctx: ToolContext, result: str) -> tuple[str, list[str]]:
        """Return the transformed result and the names of hooks that changed it."""
        changed: list[str] = []
        for tools, hook in self._post_tool:
            if _applies(tools, name) and (new := _call(hook, ctx, result)) != result:
                result = new
                changed.append(hook_name(hook))
        return result, changed
