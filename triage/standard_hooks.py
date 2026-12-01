"""The six concrete hooks and the one call that wires them into a ``HookRegistry``.

``hooks.py`` is plumbing; this module is policy. Every limit and directory arrives as
a value (``functools.partial`` binds it), never as ``Settings``.
"""

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from triage.fixture import JUNIT_FILE, LOGS_DIR, FixtureReader, ToolError, UnsafePath
from triage.hooks import Allow, Block, HookRegistry, RunContext
from triage.models import REDACTED, RunResult, ToolContext
from triage.tools import get_test_source, load_skill, read_log

SECRET_KEY = r"(?:password|token|api[_-]?key)"
# Every pattern is linear-time: no nested quantifiers, nothing before the keyword.
# Only "sk-" needs a left boundary (it ends many words, e.g. "task-").
# Order matters: a Bearer token is masked before a "token: Bearer ..." pair is looked at.
SECRET_PATTERNS = (
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), REDACTED),
    (re.compile(r"AKIA[0-9A-Z]{16}"), REDACTED),
    (re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}"), REDACTED),
    (re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE), REDACTED),
    (  # key=value, key: value, "key": "value"; the value may be quoted and hold spaces
        re.compile(
            rf"({SECRET_KEY}[\"']?\s*[=:]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s\\\"',;&]+)",
            re.IGNORECASE,
        ),
        rf"\1{REDACTED}",
    ),
)
SECRET_KEY_NAME = re.compile(SECRET_KEY, re.IGNORECASE)
UNSAFE_FILENAME_CHARS = re.compile(r"[^A-Za-z0-9._-]")


class InvalidFixture(Exception):
    """The fixture folder lacks what the tools need."""


def validate_fixture(ctx: RunContext) -> None:
    missing = [
        name
        for name, present in (
            (JUNIT_FILE, (ctx.root / JUNIT_FILE).is_file()),
            (f"{LOGS_DIR}/", (ctx.root / LOGS_DIR).is_dir()),
        )
        if not present
    ]
    if missing:
        raise InvalidFixture(f"fixture {ctx.root.name!r} is missing: {', '.join(missing)}")


def path_guard(ctx: ToolContext) -> Allow | Block:
    """Build the path exactly as the handler does and block it if it leaves the root."""
    test_id = ctx.args.get("test_id")
    if not isinstance(test_id, str):
        return Block("test_id must be a string")
    reader = FixtureReader(ctx.root)
    build = reader.source_path if ctx.tool == get_test_source.name else reader.log_path
    try:
        build(test_id)
    except UnsafePath as exc:
        return Block(str(exc))
    except ToolError:
        return Allow()  # not a path problem; the handler reports the same error to the model
    return Allow()


def call_limit(ctx: ToolContext, *, limit: int) -> Allow | Block:
    """Block once the tool has been called more than ``limit`` times in this run."""
    if ctx.call_counts.get(ctx.tool, 0) > limit:
        return Block(f"call limit of {limit} for '{ctx.tool}' exceeded")
    return Allow()


def mask_secrets(text: str) -> str:
    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_secrets(ctx: ToolContext, result: str) -> str:
    return mask_secrets(result)


def truncate(ctx: ToolContext, result: str, *, limit: int) -> str:
    """Cut so that the result, marker included, is at most ``limit`` chars."""
    if len(result) <= limit:
        return result
    worst_marker = len(f"... [truncated {len(result)} chars]")
    kept = max(limit - worst_marker, 0)
    return f"{result[:kept]}... [truncated {len(result) - kept} chars]"


def _mask_strings(value: Any) -> Any:
    """Mask every string inside a JSON-like structure, so the JSON stays valid by construction."""
    if isinstance(value, str):
        return mask_secrets(value)
    if isinstance(value, list):
        return [_mask_strings(item) for item in value]
    if isinstance(value, dict):
        return {
            key: REDACTED
            if isinstance(item, str) and SECRET_KEY_NAME.search(key)
            else _mask_strings(item)
            for key, item in value.items()
        }
    return value


def utc_now() -> datetime:
    return datetime.now(UTC)


def save_transcript(
    ctx: RunContext, result: RunResult, *, runs_dir: Path, clock: Callable[[], datetime]
) -> None:
    """Write the whole run as JSON, masked per string; an existing file is never overwritten."""
    runs_dir.mkdir(parents=True, exist_ok=True)
    stamp = clock().strftime("%Y%m%dT%H%M%S%fZ")
    name = UNSAFE_FILENAME_CHARS.sub("_", ctx.root.resolve().name)
    transcript = _mask_strings(result.model_dump(mode="json"))
    with (runs_dir / f"{name}-{stamp}.json").open("x", encoding="utf-8") as file:
        json.dump(transcript, file, indent=2, ensure_ascii=False)


def standard_hooks(
    runs_dir: Path,
    *,
    tool_call_limit: int,
    load_skill_call_limit: int,
    tool_result_max_chars: int,
    clock: Callable[[], datetime] = utc_now,
) -> HookRegistry:
    hooks = HookRegistry()
    hooks.pre_run(validate_fixture)
    hooks.pre_tool(read_log.name, get_test_source.name)(path_guard)
    hooks.pre_tool()(partial(call_limit, limit=tool_call_limit))
    hooks.pre_tool(load_skill.name)(partial(call_limit, limit=load_skill_call_limit))
    hooks.post_tool()(redact_secrets)  # before truncate: a cut must not leave a secret fragment
    hooks.post_tool()(partial(truncate, limit=tool_result_max_chars))
    hooks.post_run(partial(save_transcript, runs_dir=runs_dir, clock=clock))
    return hooks
