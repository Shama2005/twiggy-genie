"""Provider-independent LLM interface and local Ollama native tool-calling adapter."""

import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

_logger = logging.getLogger(__name__)

TextDeltaCallback = Callable[[str], Awaitable[None]]


class LLMError(RuntimeError):
    """Base safe error raised by LLM adapters (never includes credentials or raw traces)."""


class LLMTimeoutError(LLMError):
    """Raised when the LLM provider exceeds the configured request timeout."""


class LLMResponseError(LLMError):
    """Raised when the LLM provider returns an HTTP error or malformed payload."""


@dataclass(frozen=True)
class LLMToolDefinition:
    """Provider-independent tool schema discovered from the MCP server."""

    name: str
    description: str
    parameters: dict[str, Any]

    def to_ollama_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass(frozen=True)
class LLMToolCall:
    """Normalized structured tool call returned by an LLM."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class LLMResponse:
    """Normalized response returned by a single LLM chat turn."""

    content: str
    tool_calls: list[LLMToolCall] = field(default_factory=list)
    latency_seconds: float = 0.0
    model: str | None = None
    eval_count: int | None = None


class LLMClient(Protocol):
    """Provider-independent interface for chat completion with structured tool calling."""

    async def chat(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[LLMToolDefinition],
        on_delta: TextDeltaCallback | None = None,
    ) -> LLMResponse:
        ...


def parse_ollama_tool_call(raw_call: Any, *, fallback_index: int = 0) -> LLMToolCall:
    """Validate and normalize one Ollama `tool_calls` entry.

    Accepts `function.arguments` as either a JSON object (`dict`) or a JSON string (`str`).
    """
    if not isinstance(raw_call, dict):
        raise LLMResponseError("Model returned a malformed tool call entry.")

    fn = raw_call.get("function")
    if not isinstance(fn, dict):
        raise LLMResponseError("Model returned a tool call without a 'function' object.")

    name = fn.get("name")
    if not isinstance(name, str) or not name.strip():
        raise LLMResponseError("Model returned a tool call with a missing or invalid name.")

    raw_args = fn.get("arguments")
    if raw_args is None:
        parsed_args: dict[str, Any] = {}
    elif isinstance(raw_args, dict):
        parsed_args = dict(raw_args)
    elif isinstance(raw_args, str):
        stripped = raw_args.strip()
        if not stripped:
            parsed_args = {}
        else:
            try:
                loaded = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise LLMResponseError(
                    f"Model returned malformed JSON arguments for tool '{name.strip()}'."
                ) from exc
            if not isinstance(loaded, dict):
                raise LLMResponseError(
                    f"Model returned non-object arguments for tool '{name.strip()}'."
                )
            parsed_args = loaded
    else:
        raise LLMResponseError(
            f"Model returned unsupported argument type for tool '{name.strip()}'."
        )

    raw_id = raw_call.get("id")
    call_id = (
        raw_id.strip()
        if isinstance(raw_id, str) and raw_id.strip()
        else f"call_{fallback_index}"
    )
    return LLMToolCall(id=call_id, name=name.strip(), arguments=parsed_args)


def parse_ollama_chat_response(
    payload: Any,
    *,
    latency_seconds: float = 0.0,
) -> LLMResponse:
    """Parse a complete non-streaming Ollama `/api/chat` JSON payload."""
    if not isinstance(payload, dict):
        raise LLMResponseError("Model returned a non-object response payload.")

    if isinstance(payload.get("error"), str) and payload["error"].strip():
        _logger.warning(
            "Ollama returned error payload (category=error_payload, error_type=%s, length=%d)",
            type(payload["error"]).__name__,
            len(payload["error"]),
        )
        raise LLMResponseError("The local AI model returned an error.")

    message = payload.get("message")
    if not isinstance(message, dict):
        raise LLMResponseError("Model response is missing the 'message' object.")

    raw_content = message.get("content")
    if raw_content is None:
        content = ""
    elif isinstance(raw_content, str):
        content = raw_content
    else:
        raise LLMResponseError("Model response 'message.content' must be a string.")

    raw_tool_calls = message.get("tool_calls")
    parsed_calls: list[LLMToolCall] = []
    if raw_tool_calls is not None:
        if not isinstance(raw_tool_calls, list):
            raise LLMResponseError("Model response 'message.tool_calls' must be a list.")
        for idx, entry in enumerate(raw_tool_calls):
            parsed_calls.append(parse_ollama_tool_call(entry, fallback_index=idx))

    model_name = payload.get("model") if isinstance(payload.get("model"), str) else None
    eval_count = payload.get("eval_count")
    if isinstance(eval_count, bool) or not isinstance(eval_count, int):
        eval_count = None

    return LLMResponse(
        content=content,
        tool_calls=parsed_calls,
        latency_seconds=latency_seconds,
        model=model_name,
        eval_count=eval_count,
    )


class OllamaClient:
    """Local Ollama adapter using `/api/chat` with native structured tool calling."""

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:11434",
        model: str = "qwen2.5:7b-instruct",
        timeout_seconds: float = 120.0,
        temperature: float = 0.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than 0.")
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout_seconds = timeout_seconds
        self._temperature = temperature
        self._transport = transport

    @property
    def model(self) -> str:
        return self._model

    async def chat(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[LLMToolDefinition],
        on_delta: TextDeltaCallback | None = None,
    ) -> LLMResponse:
        use_stream = on_delta is not None
        body: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "stream": use_stream,
            "options": {"temperature": self._temperature},
        }
        if tools:
            body["tools"] = [tool.to_ollama_tool() for tool in tools]

        url = f"{self._base_url}/api/chat"
        timeout = httpx.Timeout(self._timeout_seconds, connect=10.0)
        start = time.perf_counter()

        try:
            async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
                if not use_stream:
                    resp = await client.post(url, json=body)
                    latency = time.perf_counter() - start
                    if resp.status_code >= 400:
                        _logger.warning(
                            "Ollama HTTP error (category=http_error, status=%d)",
                            resp.status_code,
                        )
                        raise LLMResponseError(
                            f"The local AI model returned HTTP {resp.status_code}."
                        )
                    try:
                        payload = resp.json()
                    except ValueError as exc:
                        raise LLMResponseError(
                            "The local AI model returned invalid JSON."
                        ) from exc
                    return parse_ollama_chat_response(payload, latency_seconds=latency)

                # Streaming NDJSON path: emits real token deltas while collecting tool calls.
                content_parts: list[str] = []
                parsed_calls: list[LLMToolCall] = []
                model_name: str | None = None
                eval_count: int | None = None
                saw_done = False

                async with client.stream("POST", url, json=body) as resp:
                    if resp.status_code >= 400:
                        _logger.warning(
                            "Ollama streaming HTTP error (category=http_error, status=%d)",
                            resp.status_code,
                        )
                        raise LLMResponseError(
                            f"The local AI model returned HTTP {resp.status_code}."
                        )
                    async for line in resp.aiter_lines():
                        stripped = line.strip()
                        if not stripped:
                            continue
                        try:
                            chunk = json.loads(stripped)
                        except json.JSONDecodeError as exc:
                            raise LLMResponseError(
                                "The local AI model returned a malformed stream chunk."
                            ) from exc
                        if not isinstance(chunk, dict):
                            raise LLMResponseError(
                                "The local AI model returned an invalid stream chunk."
                            )
                        if isinstance(chunk.get("error"), str) and chunk["error"].strip():
                            _logger.warning(
                                "Ollama stream returned error payload (category=stream_error_payload, error_type=%s, length=%d)",
                                type(chunk["error"]).__name__,
                                len(chunk["error"]),
                            )
                            raise LLMResponseError("The local AI model returned an error.")

                        if isinstance(chunk.get("model"), str):
                            model_name = chunk["model"]
                        raw_eval = chunk.get("eval_count")
                        if not isinstance(raw_eval, bool) and isinstance(raw_eval, int):
                            eval_count = raw_eval

                        msg = chunk.get("message")
                        if isinstance(msg, dict):
                            delta = msg.get("content")
                            if isinstance(delta, str) and delta:
                                content_parts.append(delta)
                                if on_delta is not None:
                                    await on_delta(delta)
                            raw_calls = msg.get("tool_calls")
                            if raw_calls is not None:
                                if not isinstance(raw_calls, list):
                                    raise LLMResponseError(
                                        "Model response 'message.tool_calls' must be a list."
                                    )
                                for entry in raw_calls:
                                    parsed_calls.append(
                                        parse_ollama_tool_call(
                                            entry,
                                            fallback_index=len(parsed_calls),
                                        )
                                    )

                        if chunk.get("done") is True:
                            saw_done = True

                if not saw_done:
                    raise LLMResponseError(
                        "The local AI model stream ended prematurely without completion."
                    )

                latency = time.perf_counter() - start
                return LLMResponse(
                    content="".join(content_parts),
                    tool_calls=parsed_calls,
                    latency_seconds=latency,
                    model=model_name or self._model,
                    eval_count=eval_count,
                )
        except LLMError:
            raise
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(
                "The local AI model timed out while generating a response."
            ) from exc
        except httpx.HTTPError as exc:
            _logger.warning("Ollama connection error (%s)", type(exc).__name__)
            raise LLMResponseError(
                "Could not connect to the local Ollama model server."
            ) from exc
