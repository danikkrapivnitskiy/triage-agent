import pytest
from helpers import reply

from triage.llm import ScriptedLLM, ScriptedLLMExhausted


def test_returns_responses_in_order() -> None:
    first, second = reply(text="a"), reply(text="b")
    llm = ScriptedLLM([first, second])
    assert llm.complete("s", [], []) is first
    assert llm.complete("s", [], []) is second


def test_exhaustion_has_a_clear_error() -> None:
    llm = ScriptedLLM([reply()])
    llm.complete("s", [], [])
    with pytest.raises(ScriptedLLMExhausted, match=r"call #2 .* only 1 responses"):
        llm.complete("s", [], [])


def test_remembers_requests_even_when_history_grows_later() -> None:
    llm = ScriptedLLM([reply(), reply()])
    messages = [{"role": "user", "content": "hi"}]
    tools = [{"name": "t"}]
    llm.complete("sys", messages, tools)
    messages.append({"role": "user", "content": "again"})
    llm.complete("sys2", messages, tools)
    assert [(call.system, len(call.messages), call.tools) for call in llm.calls] == [
        ("sys", 1, tools),
        ("sys2", 2, tools),
    ]
