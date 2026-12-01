import json
import ssl
from typing import Any

import httpx
import pytest
from helpers import call, reply

from triage import prompt
from triage.enums import GatewayErrorKind
from triage.llm import GatewayError, GatewayLLM
from triage.models import ToolOutcome

KEY = "sk-test-SECRET-key-1234567890"
URL = "https://gateway.invalid/v1"
TOOLS = [
    {
        "name": "read_log",
        "description": "Read a log.",
        "input_schema": {"type": "object", "properties": {"test_id": {"type": "string"}}},
    }
]
OK_BODY: dict[str, Any] = {
    "choices": [
        {
            "finish_reason": "tool_calls",
            "message": {
                "content": "",
                "tool_calls": [
                    {
                        "id": "tc1",
                        "type": "function",
                        "function": {"name": "read_log", "arguments": '{"test_id": "t1"}'},
                    }
                ],
            },
        }
    ],
    "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
}


class Gateway:
    """MockTransport handler that replays scripted outcomes and records requests and sleeps."""

    def __init__(self, *outcomes: httpx.Response | Exception) -> None:
        self.outcomes = list(outcomes)
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def llm(self) -> GatewayLLM:
        return GatewayLLM(
            URL,
            KEY,
            model="prov/model",
            timeout=30.0,
            operation_id="triage:test",
            temperature=0.0,
            transport=httpx.MockTransport(self),
            sleep=self.sleeps.append,
        )


def ok() -> httpx.Response:
    return httpx.Response(200, json=OK_BODY)


def complete(llm: GatewayLLM) -> Any:
    return llm.complete("sys", [{"role": "user", "content": "hi"}], TOOLS)


def sent(gateway: Gateway) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(gateway.requests[-1].content)
    return body


def test_request_follows_the_gateway_protocol() -> None:
    gateway = Gateway(ok())
    complete(gateway.llm())
    request = gateway.requests[0]
    assert str(request.url) == URL + "/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert request.headers["x-operation-id"] == "triage:test"
    body = sent(gateway)
    assert body["model"] == "prov/model"
    assert body["tool_choice"] == "auto"
    assert body["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
    ]
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "read_log",
                "description": "Read a log.",
                "parameters": TOOLS[0]["input_schema"],
            },
        }
    ]


def test_response_maps_to_llm_response() -> None:
    response = complete(Gateway(ok()).llm())
    assert response.text is None
    assert [
        (tool_call.id, tool_call.name, tool_call.args) for tool_call in response.tool_calls
    ] == [("tc1", "read_log", {"test_id": "t1"})]
    assert (response.usage.input_tokens, response.usage.output_tokens) == (11, 7)


def test_text_only_response() -> None:
    body = {"choices": [{"message": {"content": "hello"}}]}
    response = complete(Gateway(httpx.Response(200, json=body)).llm())
    assert (response.text, response.tool_calls) == ("hello", [])
    assert response.usage.input_tokens == 0


def test_history_is_converted_to_chat_format() -> None:
    assistant = prompt.assistant_message(reply(call("read_log", {"test_id": "t1"}, id="c9")))
    tool = prompt.tool_message(call("read_log", id="c9"), ToolOutcome("log text"))
    gateway = Gateway(ok())
    gateway.llm().complete("s", [assistant, tool, prompt.user_message("go on")], TOOLS)
    assert sent(gateway)["messages"][1:] == [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "c9",
                    "type": "function",
                    "function": {"name": "read_log", "arguments": '{"test_id": "t1"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c9", "content": "log text"},
        {"role": "user", "content": "go on"},
    ]


def test_assistant_message_without_calls_has_no_tool_calls_key() -> None:
    assert "tool_calls" not in prompt.assistant_message(reply(text="thinking"))
    gateway = Gateway(ok())
    gateway.llm().complete("s", [prompt.assistant_message(reply(text="thinking"))], TOOLS)
    assert sent(gateway)["messages"][1] == {"role": "assistant", "content": "thinking"}


@pytest.mark.parametrize("status", [429, 500, 503])
def test_transient_status_is_retried_with_backoff(status: int) -> None:
    gateway = Gateway(httpx.Response(status), httpx.Response(status), ok())
    assert complete(gateway.llm()).tool_calls[0].name == "read_log"
    assert len(gateway.requests) == 3
    assert gateway.sleeps == [1.0, 2.0]


def test_transport_error_is_retried() -> None:
    gateway = Gateway(httpx.ReadTimeout("slow"), ok())
    complete(gateway.llm())
    assert len(gateway.requests) == 2
    assert gateway.sleeps == [1.0]


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize(
    ("header", "expected_sleep"),
    [
        ("2", 2.0),
        ("999", 30.0),
        ("nan", 1.0),
        ("abc", 1.0),
        ("-1", 1.0),
        ("Wed, 21 Oct 2026 07:28:00 GMT", 1.0),
    ],
)
def test_retry_after_is_honoured_capped_or_ignored(
    status: int, header: str, expected_sleep: float
) -> None:
    gateway = Gateway(httpx.Response(status, headers={"Retry-After": header}), ok())
    complete(gateway.llm())
    assert gateway.sleeps == [expected_sleep]


def test_retry_after_is_ignored_on_other_statuses() -> None:
    gateway = Gateway(httpx.Response(502, headers={"Retry-After": "7"}), ok())
    complete(gateway.llm())
    assert gateway.sleeps == [1.0]


def test_gives_up_after_three_attempts() -> None:
    gateway = Gateway(*[httpx.Response(503, text="busy")] * 3)
    with pytest.raises(GatewayError, match=r"after 3 attempts: HTTP 503: busy") as info:
        complete(gateway.llm())
    assert info.value.kind is GatewayErrorKind.TRANSIENT_EXHAUSTED
    assert len(gateway.requests) == 3
    assert gateway.sleeps == [1.0, 2.0]


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_permanent_4xx_is_not_retried(status: int) -> None:
    gateway = Gateway(httpx.Response(status, text="nope"))
    with pytest.raises(GatewayError, match=rf"HTTP {status}: nope") as info:
        complete(gateway.llm())
    assert info.value.kind is GatewayErrorKind.PERMANENT
    assert len(gateway.requests) == 1
    assert gateway.sleeps == []


def test_error_body_is_capped_and_never_leaks_the_key() -> None:
    body = f"bad key {KEY} " + "x" * 1000
    gateway = Gateway(httpx.Response(401, text=body))
    with pytest.raises(GatewayError) as info:
        complete(gateway.llm())
    text = str(info.value)
    assert KEY not in text
    assert "[REDACTED]" in text
    assert len(text) < 300


def test_key_straddling_the_cap_does_not_leave_a_fragment() -> None:
    body = "x" * 190 + KEY
    gateway = Gateway(httpx.Response(401, text=body))
    with pytest.raises(GatewayError) as info:
        complete(gateway.llm())
    assert KEY[:6] not in str(info.value)


def test_errors_never_contain_headers_or_url() -> None:
    gateway = Gateway(
        httpx.ConnectTimeout("t"), httpx.ConnectTimeout("t"), httpx.ConnectTimeout("t")
    )
    with pytest.raises(GatewayError) as info:
        complete(gateway.llm())
    for secret in (KEY, "gateway.invalid", "Bearer", "x-operation-id"):
        assert secret not in str(info.value)


def test_tls_verification_failure_is_a_typed_error_with_a_hint() -> None:
    failure = httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] gateway.invalid")
    failure.__cause__ = ssl.SSLCertVerificationError("self-signed certificate in chain")
    gateway = Gateway(failure)
    with pytest.raises(GatewayError) as info:
        complete(gateway.llm())
    assert info.value.kind is GatewayErrorKind.TLS
    assert "SSL_CERT_FILE" in str(info.value)
    assert "gateway.invalid" not in str(info.value)
    assert len(gateway.requests) == 1  # not retried: waiting does not fix a trust problem
    assert gateway.sleeps == []


def test_a_response_decoding_error_is_malformed_and_not_retried() -> None:
    gateway = Gateway(httpx.DecodingError("bad gzip"))
    with pytest.raises(GatewayError, match="DecodingError") as info:
        complete(gateway.llm())
    assert info.value.kind is GatewayErrorKind.MALFORMED
    assert len(gateway.requests) == 1
    assert gateway.sleeps == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"choices": []},
        {"choices": [{"message": {"content": None}}]},
        {"choices": [{"message": {"tool_calls": [{"id": "1", "function": {"name": "t"}}]}}]},
    ],
)
def test_malformed_or_empty_response_is_a_gateway_error(body: dict[str, Any]) -> None:
    with pytest.raises(GatewayError) as info:
        complete(Gateway(httpx.Response(200, json=body)).llm())
    assert info.value.kind is GatewayErrorKind.MALFORMED


def test_non_json_body_is_a_gateway_error() -> None:
    with pytest.raises(GatewayError, match="non-JSON") as info:
        complete(Gateway(httpx.Response(200, text="<html>")).llm())
    assert info.value.kind is GatewayErrorKind.MALFORMED


def test_the_configured_temperature_is_sent_in_the_chat_request() -> None:
    gateway = Gateway(ok())
    llm = GatewayLLM(
        URL,
        KEY,
        model="prov/model",
        timeout=30.0,
        operation_id="triage:test",
        temperature=0.7,
        transport=httpx.MockTransport(gateway),
    )
    complete(llm)
    assert sent(gateway)["temperature"] == 0.7


def test_a_gateway_that_rejects_temperature_is_a_hard_error_without_fallback() -> None:
    gateway = Gateway(httpx.Response(400, text="temperature is not supported"))
    with pytest.raises(GatewayError) as info:
        complete(gateway.llm())
    assert info.value.kind is GatewayErrorKind.PERMANENT
    assert len(gateway.requests) == 1
