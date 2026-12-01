"""The model boundary: ``LLM`` protocol, the offline ``ScriptedLLM`` and the ``GatewayLLM``."""

import json
import math
import ssl
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any, Protocol

import httpx

from triage.enums import GatewayEndpoint, GatewayErrorKind, Role
from triage.models import REDACTED, LLMResponse, ToolCall, Usage

Messages = list[dict[str, Any]]
ToolSchemas = list[dict[str, Any]]


class LLM(Protocol):
    def complete(self, system: str, messages: Messages, tools: ToolSchemas) -> LLMResponse: ...


@dataclass(frozen=True)
class LLMCall:
    system: str
    messages: Messages
    tools: ToolSchemas


class ScriptedLLMExhausted(Exception):
    """The loop asked for more responses than the script contains."""


class ScriptedLLM:
    """Returns preset responses in order and remembers every request for assertions."""

    def __init__(self, responses: Sequence[LLMResponse]) -> None:
        self._total = len(responses)
        self._responses = deque(responses)
        self.calls: list[LLMCall] = []

    def complete(self, system: str, messages: Messages, tools: ToolSchemas) -> LLMResponse:
        self.calls.append(LLMCall(system, list(messages), list(tools)))
        if not self._responses:
            raise ScriptedLLMExhausted(
                f"loop made call #{len(self.calls)} but only {self._total} responses were scripted"
            )
        return self._responses.popleft()


# Retry knobs are constants here on purpose: not user-tunable settings.
MAX_ATTEMPTS = 3
BACKOFF_BASE_S = 1.0
MAX_BODY_EXCERPT = 200
MAX_RETRY_AFTER_S = 30.0
RETRY_AFTER_STATUS = frozenset({HTTPStatus.TOO_MANY_REQUESTS, HTTPStatus.SERVICE_UNAVAILABLE})
RETRYABLE_STATUS = frozenset(
    {
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)
HEADER_CONTENT_TYPE = "Content-Type"
HEADER_AUTHORIZATION = "Authorization"
HEADER_OPERATION_ID = "x-operation-id"
CONTENT_TYPE_JSON = "application/json"
TOOL_CHOICE_AUTO = "auto"
TLS_HINT = (
    "TLS certificate verification failed: set SSL_CERT_FILE to your corporate CA bundle "
    "(PEM file), e.g. SSL_CERT_FILE=/path/to/ca.pem triage run ..."
)


class GatewayError(Exception):
    """The gateway call failed for good. The text never holds the key, headers or the URL.

    ``kind`` says why (one class, no subclasses):
    ``transient_exhausted`` 429/5xx/transport errors on every attempt;
    ``permanent`` the gateway rejected the request (other 4xx);
    ``tls`` certificate verification failed;
    ``malformed`` the reply is not JSON, cannot be decoded or lacks the chat-completion
    structure.
    """

    def __init__(self, message: str, kind: GatewayErrorKind) -> None:
        super().__init__(message)
        self.kind = kind


def _caused_by_tls(exc: BaseException) -> bool:
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, ssl.SSLError):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def to_chat_tools(tools: ToolSchemas) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": tool["input_schema"],
            },
        }
        for tool in tools
    ]


def _to_chat_message(message: dict[str, Any]) -> dict[str, Any]:
    if message["role"] == Role.TOOL:
        return {key: message[key] for key in ("role", "tool_call_id", "content")}
    calls = message.get("tool_calls")
    if message["role"] != Role.ASSISTANT or not calls:
        return dict(message)
    return {
        "role": Role.ASSISTANT,
        "content": message.get("content") or None,
        "tool_calls": [
            {
                "id": call["id"],
                "type": "function",
                "function": {"name": call["name"], "arguments": json.dumps(call["args"])},
            }
            for call in calls
        ],
    }


def to_chat_messages(system: str, messages: Messages) -> list[dict[str, Any]]:
    return [{"role": Role.SYSTEM, "content": system}, *map(_to_chat_message, messages)]


def parse_chat_response(data: Any) -> LLMResponse:
    """OpenAI chat completion -> ``LLMResponse``.

    Structural damage is a ``GatewayError``. Unusable tool arguments are not: the call is
    kept with ``arguments_error`` so the loop can tell the model and let it retry.
    """
    try:
        choice = data["choices"][0]
        message = choice["message"]
        text = message.get("content") or None
        cut_off = choice.get("finish_reason") == "length"
        calls = [
            _tool_call(raw["id"], raw["function"]["name"], raw["function"]["arguments"], cut_off)
            for raw in message.get("tool_calls") or []
        ]
        usage = data.get("usage") or {}
        tokens = Usage(
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
        )
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
        raise GatewayError(
            f"malformed gateway response ({type(exc).__name__})", GatewayErrorKind.MALFORMED
        ) from exc
    if text is None and not calls:
        raise GatewayError(
            "empty gateway response: no text and no tool calls", GatewayErrorKind.MALFORMED
        )
    return LLMResponse(text=text, tool_calls=calls, usage=tokens)


def _tool_call(call_id: str, name: str, raw_arguments: Any, cut_off: bool) -> ToolCall:
    try:
        args = json.loads(raw_arguments) if raw_arguments else {}
        if not isinstance(args, dict):
            raise ValueError("not a JSON object")
    except (ValueError, TypeError) as exc:
        reason = f"arguments are not a valid JSON object ({exc})"
        if cut_off:
            reason += "; the reply was cut off (finish_reason=length): send shorter arguments"
        return ToolCall(id=call_id, name=name, args={}, arguments_error=reason)
    return ToolCall(id=call_id, name=name, args=args)


def _retry_after(response: httpx.Response) -> float | None:
    """Seconds from a 429/503 ``Retry-After`` header, capped; the HTTP-date form is ignored."""
    if response.status_code not in RETRY_AFTER_STATUS:
        return None
    try:
        seconds = float(response.headers.get("retry-after", ""))
    except ValueError:
        return None
    return min(seconds, MAX_RETRY_AFTER_S) if math.isfinite(seconds) and seconds > 0 else None


@dataclass(frozen=True)
class _Transient:
    failure: str
    retry_after: float | None


class GatewayLLM:
    """OpenAI-compatible chat completions through the AI gateway, on ``httpx``.

    Transient failures (429, 5xx, transport errors) are retried with exponential backoff
    inside one ``complete`` call; everything else raises ``GatewayError``.
    """

    def __init__(
        self,
        url: str,
        key: str,
        *,
        model: str,
        timeout: float,
        operation_id: str,
        temperature: float,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._endpoint = url.rstrip("/") + GatewayEndpoint.CHAT
        self._key = key
        self._model = model
        self._temperature = temperature
        self._operation_id = operation_id
        self._sleep = sleep
        self._client = httpx.Client(timeout=timeout, transport=transport)

    def close(self) -> None:
        self._client.close()

    def complete(self, system: str, messages: Messages, tools: ToolSchemas) -> LLMResponse:
        body = {
            "model": self._model,
            "messages": to_chat_messages(system, messages),
            "tools": to_chat_tools(tools),
            "tool_choice": TOOL_CHOICE_AUTO,
            "temperature": self._temperature,
        }
        response = self._post_with_retry(body)
        try:
            data = response.json()
        except ValueError as exc:
            raise GatewayError(
                "gateway returned a non-JSON body", GatewayErrorKind.MALFORMED
            ) from exc
        return parse_chat_response(data)

    def _post_with_retry(self, body: dict[str, Any]) -> httpx.Response:
        headers = {
            HEADER_CONTENT_TYPE: CONTENT_TYPE_JSON,
            HEADER_AUTHORIZATION: f"Bearer {self._key}",
            HEADER_OPERATION_ID: self._operation_id,
        }
        attempt = 1
        while True:
            outcome = self._attempt(body, headers)
            if isinstance(outcome, httpx.Response):
                return outcome
            if attempt == MAX_ATTEMPTS:
                raise GatewayError(
                    f"gateway unavailable after {attempt} attempts: {outcome.failure}",
                    GatewayErrorKind.TRANSIENT_EXHAUSTED,
                )
            self._sleep(outcome.retry_after or BACKOFF_BASE_S * 2 ** (attempt - 1))
            attempt += 1

    def _attempt(
        self, body: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response | _Transient:
        """One request: the response, or why it is worth retrying; permanent failures raise."""
        try:
            response = self._client.post(self._endpoint, json=body, headers=headers)
        except httpx.RequestError as exc:
            if _caused_by_tls(exc):
                raise GatewayError(TLS_HINT, GatewayErrorKind.TLS) from None
            if isinstance(exc, httpx.TransportError):
                return _Transient(f"transport error ({type(exc).__name__})", None)
            raise GatewayError(
                f"unusable gateway response ({type(exc).__name__})", GatewayErrorKind.MALFORMED
            ) from None
        if response.is_success:
            return response
        failure = f"HTTP {response.status_code}: {self._excerpt(response)}"
        if response.status_code not in RETRYABLE_STATUS:
            raise GatewayError(
                f"gateway rejected the request: {failure}", GatewayErrorKind.PERMANENT
            )
        return _Transient(failure, _retry_after(response))

    def _excerpt(self, response: httpx.Response) -> str:
        body = response.text.replace(self._key, REDACTED) if self._key else response.text
        return body[:MAX_BODY_EXCERPT]
