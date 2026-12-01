from pathlib import Path

from triage.enums import StopReason
from triage.hooks import Allow, Block, HookRegistry, RunContext
from triage.models import RunResult, ToolContext, Usage


def _ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(root=tmp_path, run_id="r")


def test_first_block_stops_the_pre_chain(tmp_path: Path) -> None:
    ran: list[str] = []
    hooks = HookRegistry()

    def allow(ctx: ToolContext) -> Allow | Block:
        ran.append("allow")
        return Allow()

    def deny(ctx: ToolContext) -> Allow | Block:
        ran.append("deny")
        return Block("nope")

    def never(ctx: ToolContext) -> Allow | Block:
        ran.append("never")
        return Allow()

    for hook in (allow, deny, never):
        hooks.pre_tool()(hook)
    blocked = hooks.run_pre_tool("any", _ctx(tmp_path))
    assert blocked is not None
    assert (blocked[0], blocked[1].reason) == ("deny", "nope")
    assert ran == ["allow", "deny"]


def test_all_allow_returns_none(tmp_path: Path) -> None:
    hooks = HookRegistry()
    hooks.pre_tool()(lambda ctx: Allow())
    assert hooks.run_pre_tool("any", _ctx(tmp_path)) is None


def test_tool_filter_limits_hooks_to_named_tools(tmp_path: Path) -> None:
    hooks = HookRegistry()
    hooks.pre_tool("read_log", "get_test_source")(lambda ctx: Block("guarded"))
    assert hooks.run_pre_tool("list_failures", _ctx(tmp_path)) is None
    assert hooks.run_pre_tool("read_log", _ctx(tmp_path)) is not None


def test_post_chain_runs_in_registration_order_and_reports_changes(tmp_path: Path) -> None:
    hooks = HookRegistry()

    @hooks.post_tool()
    def first(ctx: ToolContext, result: str) -> str:
        return result + "1"

    @hooks.post_tool()
    def untouched(ctx: ToolContext, result: str) -> str:
        return result

    @hooks.post_tool("only_this")
    def second(ctx: ToolContext, result: str) -> str:
        return result + "2"

    assert hooks.run_post_tool("other", _ctx(tmp_path), "x") == ("x1", ["first"])
    assert hooks.run_post_tool("only_this", _ctx(tmp_path), "x") == ("x12", ["first", "second"])


def test_run_hooks_receive_context_and_result(tmp_path: Path) -> None:
    seen: list[str] = []
    hooks = HookRegistry()
    hooks.pre_run(lambda ctx: seen.append(f"pre:{ctx.run_id}"))
    hooks.post_run(lambda ctx, result: seen.append(f"post:{result.stop_reason}"))
    ctx = RunContext(tmp_path, "r1")
    hooks.run_pre_run(ctx)
    hooks.run_post_run(
        ctx,
        RunResult(
            verdict=None,
            stop_reason=StopReason.ERROR,
            steps=0,
            events=[],
            usage=Usage(),
            duration_s=0.0,
        ),
    )
    assert seen == ["pre:r1", "post:error"]
