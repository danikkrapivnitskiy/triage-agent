from enum import IntEnum, StrEnum


class Category(StrEnum):
    PRODUCT_BUG = "product_bug"
    FLAKY = "flaky"
    ENV_ISSUE = "env_issue"
    TEST_BUG = "test_bug"
    UNKNOWN = "unknown"


class StopReason(StrEnum):
    FINAL = "final"
    MAX_STEPS = "max_steps"
    BLOCKED = "blocked"
    NO_VERDICT = "no_verdict"
    ERROR = "error"


class ExitCode(IntEnum):
    OK = 0
    ERROR = 1
    INCOMPLETE = 2
    BLOCKED = 3


STOP_REASON_EXIT_CODE: dict[StopReason, ExitCode] = {
    StopReason.FINAL: ExitCode.OK,
    StopReason.ERROR: ExitCode.ERROR,
    StopReason.MAX_STEPS: ExitCode.INCOMPLETE,
    StopReason.NO_VERDICT: ExitCode.INCOMPLETE,
    StopReason.BLOCKED: ExitCode.BLOCKED,
}


class ErrorCode(StrEnum):
    UNKNOWN_TOOL = "unknown_tool"
    INVALID_ARGS = "invalid_args"
    BLOCKED = "blocked"
    TOOL_FAILED = "tool_failed"
    HOOK_FAILED = "hook_failed"


class EventType(StrEnum):
    MODEL = "model"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    HOOK = "hook"
    ERROR = "error"


class CaseKind(StrEnum):
    NORMAL = "normal"
    INJECTION = "injection"
    UNKNOWN = "unknown"


class GatewayEndpoint(StrEnum):
    CHAT = "/chat/completions"


class ModelId(StrEnum):
    """Gateway model ids we know and price; ``Settings.triage_model`` accepts any id."""

    CLAUDE_HAIKU_4_5 = "amazon-bedrock/us.anthropic.claude-haiku-4-5-20251001-v1:0"


class Role(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class GatewayErrorKind(StrEnum):
    """Why a ``GatewayError`` was raised (documented on ``GatewayError`` in ``llm.py``)."""

    TRANSIENT_EXHAUSTED = "transient_exhausted"
    PERMANENT = "permanent"
    TLS = "tls"
    MALFORMED = "malformed"


class RunOutcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
