"""Real Streamable HTTP MCP client using the official Python MCP SDK.

Communicates exclusively with the remote `/mcp` endpoint using the user's Bearer JWT.
Never imports backend commerce services or database models.
"""

import json
import logging
import math
import time
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Protocol

import anyio
import httpx
from jsonschema import Draft202012Validator
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.agent.llm import LLMToolDefinition

_logger = logging.getLogger(__name__)

# Exact 8 tools required by the Twiggy Genie specification (no 9th tool permitted).
ALLOWED_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    }
)

# Only idempotent read-only tools may be retried on transient connection/timeout failures.
READ_ONLY_MCP_TOOLS: frozenset[str] = frozenset(
    {"search_restaurants", "get_menu", "view_cart", "track_order"}
)


class MCPClientError(RuntimeError):
    """Base safe error raised when communicating with the remote MCP server."""


class MCPTimeoutError(MCPClientError):
    """Raised when an MCP connection or tool call exceeds the configured timeout."""


class MCPAuthenticationError(MCPClientError):
    """Raised when the remote MCP server rejects the Bearer access token (401/403)."""


class MCPValidationError(ValueError):
    """Raised when a tool name or its arguments fail client-side schema validation."""


# Allowlist of trusted structured error codes emitted by Twiggy MCP domain handlers.
KNOWN_DOMAIN_ERROR_CODES: frozenset[str] = frozenset(
    {
        "MCP_AUTH_ERROR",
        "CART_RESOURCE_NOT_FOUND",
        "CART_CONFLICT",
        "CART_VALIDATION_ERROR",
        "ORDER_NOT_FOUND",
        "ORDER_CONFLICT",
        "ORDER_SERVICE_ERROR",
        "USER_NOT_FOUND",
        "CONFIRMATION_NOT_FOUND",
        "CONFIRMATION_ALREADY_USED",
        "CONFIRMATION_EXPIRED",
        "HIGH_VALUE_APPROVAL_REQUIRED",
        "CART_CHANGED",
        "ORDER_DETAILS_CHANGED",
        "ORDER_VALIDATION_FAILED",
        "ORDER_CONFLICT_CONCURRENT",
        "ORDER_NOT_CANCELLABLE",
        "INVALID_ARGUMENT",
    }
)


@dataclass(frozen=True)
class MCPToolResult:
    """Normalized result returned by a single MCP `tools/call` invocation."""

    tool_name: str
    is_error: bool
    data: Any
    error_code: str | None = None


class MCPToolSession(Protocol):
    """Minimal session interface used by AgentOrchestrator for testability."""

    async def list_tools(self) -> list[LLMToolDefinition]:
        ...

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> MCPToolResult:
        ...


class MCPClient(Protocol):
    """Factory yielding an authenticated MCPToolSession for a single user turn."""

    def open_session(self, access_token: str) -> Any:
        ...


def _describe_non_text_block(block: Any) -> str:
    block_type = getattr(block, "type", None)
    safe_type = block_type.strip() if isinstance(block_type, str) and block_type.strip() else "unknown"
    return safe_type


def _parse_text_block(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _extract_mcp_result_payload(tool_name: str, result: Any) -> MCPToolResult:
    is_error = bool(getattr(result, "isError", False))
    if is_error:
        blocks = getattr(result, "content", None) or []
        text_blocks: list[str] = []
        parts: list[str] = []
        saw_non_text = False
        for block in blocks:
            raw_text = getattr(block, "text", None)
            if isinstance(raw_text, str):
                stripped = raw_text.strip()
                if stripped:
                    text_blocks.append(stripped)
                    parts.append(stripped)
            elif block is not None:
                saw_non_text = True
                parts.append(f"[non-text content block: {_describe_non_text_block(block)}]")

        if len(text_blocks) == 1 and not saw_non_text:
            candidate_err = text_blocks[0]
            fastmcp_prefix = f"Error executing tool {tool_name}: "
            if candidate_err.startswith(fastmcp_prefix):
                candidate_err = candidate_err[len(fastmcp_prefix) :]
            try:
                loaded_err = json.loads(candidate_err)
            except json.JSONDecodeError:
                loaded_err = None
            if (
                isinstance(loaded_err, dict)
                and set(loaded_err.keys()) == {"error_code", "message"}
                and isinstance(loaded_err.get("error_code"), str)
                and loaded_err["error_code"] in KNOWN_DOMAIN_ERROR_CODES
                and isinstance(loaded_err.get("message"), str)
            ):
                return MCPToolResult(
                    tool_name=tool_name,
                    is_error=True,
                    data=loaded_err["message"] or "The tool returned an error.",
                    error_code=loaded_err["error_code"],
                )

        message = " ".join(parts).strip()
        return MCPToolResult(
            tool_name=tool_name,
            is_error=True,
            data=message or "The tool returned an error.",
            error_code=None,
        )

    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict) and structured:
        if "result" in structured and len(structured) == 1:
            return MCPToolResult(tool_name=tool_name, is_error=False, data=structured["result"])
        return MCPToolResult(tool_name=tool_name, is_error=False, data=dict(structured))

    blocks = getattr(result, "content", None) or []
    parsed_items: list[Any] = []
    saw_non_text = False
    for block in blocks:
        if block is None:
            continue
        raw_text = getattr(block, "text", None)
        if isinstance(raw_text, str):
            stripped = raw_text.strip()
            if stripped:
                parsed_items.append(_parse_text_block(stripped))
        else:
            saw_non_text = True
            parsed_items.append(
                {
                    "type": _describe_non_text_block(block),
                    "omitted": True,
                }
            )

    if not parsed_items:
        return MCPToolResult(tool_name=tool_name, is_error=False, data={})
    if len(parsed_items) == 1 and not saw_non_text:
        return MCPToolResult(tool_name=tool_name, is_error=False, data=parsed_items[0])
    return MCPToolResult(tool_name=tool_name, is_error=False, data=parsed_items)


def _assert_finite_numbers(value: Any, *, path: str = "") -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, float) and not math.isfinite(value):
        raise MCPValidationError(f"Non-finite number is not permitted at '{path or 'root'}'.")
    if isinstance(value, dict):
        for k, v in value.items():
            sub = f"{path}.{k}" if path else str(k)
            _assert_finite_numbers(v, path=sub)
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _assert_finite_numbers(item, path=f"{path}[{idx}]")


def _schema_with_strict_top_level(schema: dict[str, Any]) -> dict[str, Any]:
    strict = dict(schema)
    if "additionalProperties" not in strict:
        strict["additionalProperties"] = False
    return strict


def validate_tool_invocation(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    available_tools: dict[str, LLMToolDefinition],
) -> None:
    """Validate tool allowlist membership and arguments against the discovered MCP JSON schema."""
    if tool_name not in ALLOWED_MCP_TOOLS:
        raise MCPValidationError(f"Tool '{tool_name}' is not permitted.")
    definition = available_tools.get(tool_name)
    if definition is None:
        raise MCPValidationError(f"Tool '{tool_name}' is not available on the MCP server.")
    if not isinstance(arguments, dict):
        raise MCPValidationError(f"Arguments for tool '{tool_name}' must be a JSON object.")

    _assert_finite_numbers(arguments)

    schema = definition.parameters if isinstance(definition.parameters, dict) else {}
    strict_schema = _schema_with_strict_top_level(schema)
    validator = Draft202012Validator(strict_schema)
    errors = sorted(validator.iter_errors(arguments), key=lambda err: list(err.path))
    if errors:
        first = errors[0]
        location = ".".join(str(p) for p in first.path)
        props = schema.get("properties")
        allowed_args = sorted(props.keys()) if isinstance(props, dict) else []
        allowed_suffix = (
            f" Allowed arguments: {', '.join(allowed_args)}."
            if allowed_args
            else " This tool accepts no arguments."
        )
        if location:
            raise MCPValidationError(
                f"Invalid argument '{location}' for '{tool_name}': {first.message}.{allowed_suffix}"
            )
        raise MCPValidationError(
            f"Invalid arguments for '{tool_name}': {first.message}.{allowed_suffix}"
        )


def _convert_mcp_tools(raw_tools: list[Any]) -> list[LLMToolDefinition]:
    definitions: list[LLMToolDefinition] = []
    for tool in raw_tools:
        name = getattr(tool, "name", None)
        if not isinstance(name, str) or name not in ALLOWED_MCP_TOOLS:
            continue
        description = getattr(tool, "description", None) or ""
        input_schema = getattr(tool, "inputSchema", None)
        if not isinstance(input_schema, dict):
            input_schema = {"type": "object", "properties": {}}
        definitions.append(
            LLMToolDefinition(
                name=name,
                description=description,
                parameters=input_schema,
            )
        )
    definitions.sort(key=lambda t: t.name)
    return definitions


def _is_auth_status_error(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (401, 403)
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_auth_status_error(sub) for sub in exc.exceptions)
    return False


def _is_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_timeout_error(sub) for sub in exc.exceptions)
    return False


class _StreamableMCPToolSession:
    """Active authenticated Streamable HTTP MCP session bound to one user's Bearer JWT."""

    def __init__(
        self,
        *,
        mcp_url: str,
        access_token: str,
        timeout_seconds: float,
        session: ClientSession,
    ) -> None:
        self._mcp_url = mcp_url
        self._access_token = access_token
        self._timeout_seconds = timeout_seconds
        self._session = session

    async def list_tools(self) -> list[LLMToolDefinition]:
        try:
            with anyio.fail_after(self._timeout_seconds):
                result = await self._session.list_tools()
        except TimeoutError as exc:
            raise MCPTimeoutError("Timed out discovering tools from the MCP server.") from exc
        except BaseException as exc:
            if isinstance(exc, (MCPClientError, anyio.get_cancelled_exc_class())):
                raise
            if _is_auth_status_error(exc):
                raise MCPAuthenticationError("MCP server rejected the user access token.") from exc
            if _is_timeout_error(exc):
                raise MCPTimeoutError("Timed out discovering tools from the MCP server.") from exc
            _logger.warning("MCP list_tools failed (%s)", type(exc).__name__)
            raise MCPClientError("Failed to discover tools from the MCP server.") from exc

        return _convert_mcp_tools(list(getattr(result, "tools", [])))

    async def _invoke_once(
        self,
        session: ClientSession,
        name: str,
        arguments: dict[str, Any],
        *,
        timeout_seconds: float,
    ) -> MCPToolResult:
        if timeout_seconds <= 0:
            raise MCPTimeoutError(f"MCP tool '{name}' timed out.")
        with anyio.fail_after(timeout_seconds):
            result = await session.call_tool(name, arguments)
        return _extract_mcp_result_payload(name, result)

    async def _retry_read_only_fresh_session(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        deadline: float,
    ) -> MCPToolResult:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise MCPTimeoutError(f"MCP tool '{name}' timed out.")
        headers = {"Authorization": f"Bearer {self._access_token}"}
        timeout = httpx.Timeout(remaining, connect=min(5.0, remaining))
        async with httpx.AsyncClient(headers=headers, timeout=timeout) as hc:
            async with streamable_http_client(self._mcp_url, http_client=hc) as (read, write, _):
                async with ClientSession(read, write) as fresh_session:
                    init_remaining = deadline - time.monotonic()
                    if init_remaining <= 0:
                        raise MCPTimeoutError(f"MCP tool '{name}' timed out.")
                    with anyio.fail_after(init_remaining):
                        await fresh_session.initialize()
                    return await self._invoke_once(
                        fresh_session,
                        name,
                        arguments,
                        timeout_seconds=deadline - time.monotonic(),
                    )

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> MCPToolResult:
        if name not in ALLOWED_MCP_TOOLS:
            raise MCPValidationError(f"Tool '{name}' is not permitted.")

        deadline = time.monotonic() + self._timeout_seconds
        max_attempts = 2 if name in READ_ONLY_MCP_TOOLS else 1
        last_exc: BaseException | None = None

        for attempt in range(max_attempts):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MCPTimeoutError(f"MCP tool '{name}' timed out.")
            try:
                if attempt == 0:
                    return await self._invoke_once(
                        self._session, name, arguments, timeout_seconds=remaining
                    )
                return await self._retry_read_only_fresh_session(
                    name, arguments, deadline=deadline
                )
            except BaseException as exc:
                if isinstance(exc, (MCPClientError, MCPValidationError, anyio.get_cancelled_exc_class())):
                    raise
                if _is_auth_status_error(exc):
                    raise MCPAuthenticationError(
                        "MCP server rejected the user access token."
                    ) from exc
                last_exc = exc
                if attempt < max_attempts - 1 and (deadline - time.monotonic()) > 0:
                    _logger.info(
                        "Retrying idempotent MCP tool '%s' after transient failure (%s)",
                        name,
                        type(exc).__name__,
                    )
                    continue

        if last_exc is not None and _is_timeout_error(last_exc):
            raise MCPTimeoutError(f"MCP tool '{name}' timed out.") from last_exc
        _logger.warning(
            "MCP tool '%s' failed (%s)",
            name,
            type(last_exc).__name__ if last_exc is not None else "unknown",
        )
        raise MCPClientError(f"MCP tool '{name}' could not be completed.") from last_exc


def _unwrap_body_exception(exc: BaseException) -> BaseException:
    """Unwrap single-exception TaskGroup ExceptionGroups raised by the caller body."""
    if isinstance(exc, BaseExceptionGroup) and len(exc.exceptions) == 1:
        return _unwrap_body_exception(exc.exceptions[0])
    return exc


class TwiggyMCPClient:
    """Connects to the remote Twiggy MCP server over Streamable HTTP."""

    def __init__(
        self,
        *,
        mcp_url: str = "http://127.0.0.1:8001/mcp",
        timeout_seconds: float = 15.0,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than 0.")
        self._mcp_url = mcp_url.strip()
        self._timeout_seconds = timeout_seconds

    @property
    def mcp_url(self) -> str:
        return self._mcp_url

    @asynccontextmanager
    async def open_session(self, access_token: str) -> AsyncIterator[MCPToolSession]:
        """Open an authenticated Streamable HTTP MCP session for one turn."""
        if not access_token or not access_token.strip():
            raise MCPAuthenticationError("Missing user Bearer access token.")

        headers = {"Authorization": f"Bearer {access_token}"}
        timeout = httpx.Timeout(self._timeout_seconds, connect=min(5.0, self._timeout_seconds))
        entered_yield = False
        try:
            async with httpx.AsyncClient(headers=headers, timeout=timeout) as hc:
                async with streamable_http_client(self._mcp_url, http_client=hc) as (
                    read,
                    write,
                    _,
                ):
                    async with ClientSession(read, write) as session:
                        with anyio.fail_after(self._timeout_seconds):
                            await session.initialize()
                        entered_yield = True
                        yield _StreamableMCPToolSession(
                            mcp_url=self._mcp_url,
                            access_token=access_token,
                            timeout_seconds=self._timeout_seconds,
                            session=session,
                        )
        except BaseException as exc:
            if entered_yield:
                # Never disguise caller/LLM exceptions (e.g., LLMTimeoutError) as MCP connection errors.
                raise _unwrap_body_exception(exc) from None
            if isinstance(exc, (MCPClientError, MCPValidationError, anyio.get_cancelled_exc_class())):
                raise
            if _is_auth_status_error(exc):
                raise MCPAuthenticationError("MCP server rejected the user access token.") from exc
            if _is_timeout_error(exc):
                raise MCPTimeoutError("Timed out connecting to the MCP server.") from exc
            _logger.warning("MCP connection error (%s)", type(exc).__name__)
            raise MCPClientError("Could not connect to the Twiggy MCP server.") from exc
