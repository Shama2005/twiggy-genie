"""Controlled agent orchestration loop connecting Ollama (or any LLMClient) to remote MCP.

Design note (M1 — intentional buffered assistant output):
Assistant text deltas are collected until the LLM finishes the current response before
being emitted as `assistant_delta` SSE events. This prevents leaking partial text when a
model mixes prose with `tool_calls` or when a secret pattern splits across chunk boundaries.
"""

import hmac
import logging
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timezone
from typing import Any

from app.agent.conversations import (
    Conversation,
    ConversationLease,
    ConversationStore,
    PendingConfirmation,
)
from app.agent.events import (
    AgentEvent,
    redact_sensitive_data,
    redact_sensitive_text,
)
from app.agent.llm import LLMClient, LLMError, LLMTimeoutError, LLMToolCall, LLMToolDefinition
from app.agent.mcp_client import (
    MCPAuthenticationError,
    MCPClient,
    MCPClientError,
    MCPTimeoutError,
    MCPToolResult,
    MCPValidationError,
    validate_tool_invocation,
)
from app.agent.prompts import GENIE_SYSTEM_PROMPT, wrap_untrusted_tool_result

_logger = logging.getLogger(__name__)

_TERMINAL_PLACE_ORDER_ERROR_MARKERS = (
    "already been used",
    "expired",
    "cart changed",
    "order details changed",
    "not found",
    "unavailable",
    "delivery address is required",
    "allergen",
    "diet",
    "vegetarian",
    "jain",
    "egg",
    "empty",
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso_datetime(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    normalized = raw.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _build_assistant_tool_call_message(
    content: str,
    tool_calls: list[LLMToolCall],
) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": content,
        "tool_calls": [
            {
                "id": tc.id,
                "type": "function",
                "function": {
                    "name": tc.name,
                    "arguments": redact_sensitive_data(tc.arguments),
                },
            }
            for tc in tool_calls
        ],
    }


def _should_clear_pending_on_place_order_error(error_message: str) -> bool:
    """Return True when a place_order error indicates the pending confirmation is unusable.

    High-value orders awaiting interactive browser approval MUST preserve `pending_confirmation`
    so the user can approve in the browser and place without losing the confirmation reference.
    """
    msg = error_message.lower()
    if "browser approval" in msg or "orders above" in msg:
        return False
    return any(marker in msg for marker in _TERMINAL_PLACE_ORDER_ERROR_MARKERS)


def _check_place_order_confirmation(
    *,
    conversation: Conversation,
    current_turn_index: int,
    explicit_confirmation_ref: str | None,
    now: datetime,
) -> tuple[PendingConfirmation | None, str | None]:
    """Deterministically enforce explicit next-turn user confirmation for `place_order`.

    The LLM can never approve an order with its own generated text or immediately
    call `place_order` in the same turn that called `preview_order`.
    """
    pending = conversation.pending_confirmation
    if pending is None:
        return None, (
            "No active order preview is awaiting confirmation. "
            "Call preview_order first and ask the user to confirm."
        )
    if pending.created_turn_index >= current_turn_index:
        return None, (
            "Cannot call place_order in the same turn as preview_order. "
            "Present the order preview to the user and wait for explicit confirmation on a later turn."
        )
    if pending.expires_at is not None and pending.expires_at <= now:
        conversation.pending_confirmation = None
        return None, "The order confirmation has expired. Please run preview_order again."
    if not explicit_confirmation_ref or not explicit_confirmation_ref.strip():
        return None, (
            "Order placement requires an explicit user confirmation action "
            "referencing the previewed confirmation_ref."
        )
    if not hmac.compare_digest(explicit_confirmation_ref.strip(), pending.confirmation_ref):
        return None, (
            "The supplied confirmation_ref does not match the active preview. "
            "Please preview the order again."
        )
    return pending, None


class AgentOrchestrator:
    """Runs one bounded, safety-enforced multi-tool turn and yields typed AgentEvents."""

    def __init__(
        self,
        *,
        llm_client: LLMClient,
        mcp_client: MCPClient,
        conversation_store: ConversationStore,
        max_tool_rounds: int = 6,
        max_tool_calls_per_turn: int = 12,
        frontend_origin: str | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if max_tool_rounds < 1:
            raise ValueError("max_tool_rounds must be at least 1.")
        if max_tool_calls_per_turn < 1:
            raise ValueError("max_tool_calls_per_turn must be at least 1.")
        self._llm = llm_client
        self._mcp = mcp_client
        self._store = conversation_store
        self._max_tool_rounds = max_tool_rounds
        self._max_tool_calls_per_turn = max_tool_calls_per_turn
        self._frontend_origin = frontend_origin
        self._clock = clock

    async def run_turn(
        self,
        *,
        user_id: str,
        access_token: str,
        conversation: Conversation,
        user_message: str,
        explicit_confirmation_ref: str | None = None,
        reservation: ConversationLease | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """Stream AgentEvents for a single authenticated user message.

        If `reservation` is supplied by the caller (for example, acquired synchronously
        before returning a `StreamingResponse`), `run_turn()` validates it and does not
        double-increment active-turn accounting. Ownership and release stay with the caller.
        Direct callers that omit `reservation` automatically acquire and release one.
        """
        if reservation is not None:
            if reservation.conversation is not conversation:
                raise ValueError("Conversation reservation does not match the target conversation.")
            if reservation.released:
                raise ValueError("Conversation reservation has already been released.")

        if conversation.user_id != user_id:
            yield AgentEvent(event="error", data={"message": "Conversation not found."})
            yield AgentEvent(event="done", data={"status": "error"})
            return

        owned_lease = conversation.reserve() if reservation is None else None
        try:
            async with conversation.get_lock():
                conversation.turn_count += 1
                current_turn = conversation.turn_count
                self._store.touch(conversation)

                yield AgentEvent(
                    event="conversation_init",
                    data={
                        "conversation_id": conversation.id,
                        "turn_index": current_turn,
                    },
                )

                working_messages = list(conversation.messages)
                working_messages.append({"role": "user", "content": user_message})
                tools_executed_this_turn = 0
                tool_progress_made = False
                tool_error_recorded = False
                tool_outcome_uncertain = False
                in_flight_batch: list[LLMToolCall] = []
                in_flight_resolved = 0
                final_text = ""
                completed_ok = False

                def _snapshot_balanced_messages() -> list[dict[str, Any]]:
                    """Build a balanced copy of working history without mutating in-flight state."""
                    snapshot = list(working_messages)
                    for leftover in in_flight_batch[in_flight_resolved:]:
                        snapshot.append(
                            {
                                "role": "tool",
                                "tool_name": leftover.name,
                                "content": wrap_untrusted_tool_result(
                                    leftover.name,
                                    {
                                        "outcome": "not_started",
                                        "error": "Turn was interrupted before this tool call ran.",
                                    },
                                    is_error=True,
                                ),
                            }
                        )
                    return snapshot

                def _record_tool_error(
                    tc: LLMToolCall,
                    payload: dict[str, Any],
                    *,
                    has_uncertain_outcome: bool = False,
                ) -> None:
                    """Append and persist a classified tool-error result before yielding `tool_error`."""
                    nonlocal in_flight_resolved, tool_error_recorded, tool_outcome_uncertain
                    working_messages.append(
                        {
                            "role": "tool",
                            "tool_name": tc.name,
                            "content": wrap_untrusted_tool_result(
                                tc.name, payload, is_error=True
                            ),
                        }
                    )
                    tool_error_recorded = True
                    if has_uncertain_outcome:
                        tool_outcome_uncertain = True
                    in_flight_resolved += 1
                    conversation.messages = (
                        list(working_messages)
                        if in_flight_resolved >= len(in_flight_batch)
                        else _snapshot_balanced_messages()
                    )
                    self._store.touch(conversation)

                def _persist_interrupted_progress() -> None:
                    """Preserve balanced history for any completed, rejected, errored, or uncertain calls."""
                    if not tool_progress_made and not tool_error_recorded:
                        return
                    # Pad any unexecuted calls from an interrupted round so history stays balanced.
                    for leftover in in_flight_batch[in_flight_resolved:]:
                        working_messages.append(
                            {
                                "role": "tool",
                                "tool_name": leftover.name,
                                "content": wrap_untrusted_tool_result(
                                    leftover.name,
                                    {
                                        "outcome": "not_started",
                                        "error": "Turn was interrupted before this tool call ran.",
                                    },
                                    is_error=True,
                                ),
                            }
                        )
                    if tool_progress_made and tool_outcome_uncertain:
                        note = (
                            "The previous turn was interrupted after completing earlier "
                            "tool action(s), and another tool call had an uncertain execution "
                            "outcome. Review the recorded tool results above, do not repeat "
                            "successful mutations, and inspect current cart or order state "
                            "before attempting any uncertain operation again."
                        )
                    elif tool_progress_made:
                        note = (
                            "The previous turn was interrupted after completing earlier "
                            "tool action(s). Review the recorded tool results above and "
                            "do not repeat successful mutations."
                        )
                    elif tool_outcome_uncertain:
                        note = (
                            "The previous turn was interrupted after a tool call ended with "
                            "an uncertain execution outcome. That operation may have executed "
                            "on the server. Do not automatically retry it; inspect the current "
                            "cart or order state before attempting it again."
                        )
                    else:
                        note = (
                            "The previous turn was interrupted after tool call(s) were "
                            "rejected before execution or returned an error. Review the "
                            "recorded tool results above before deciding what to do next."
                        )
                    working_messages.append({"role": "assistant", "content": note})
                    conversation.messages = working_messages
                    self._store.touch(conversation)

                try:
                    async with self._mcp.open_session(access_token) as mcp_session:
                        tool_defs: list[LLMToolDefinition] = await mcp_session.list_tools()
                        available_tools = {t.name: t for t in tool_defs}

                        for round_idx in range(self._max_tool_rounds + 1):
                            llm_messages = [
                                {"role": "system", "content": GENIE_SYSTEM_PROMPT},
                                *working_messages,
                            ]
                            deltas: list[str] = []

                            async def _collect_delta(chunk: str) -> None:
                                deltas.append(chunk)

                            response = await self._llm.chat(
                                messages=llm_messages,
                                tools=tool_defs,
                                on_delta=_collect_delta,
                            )
                            safe_content = redact_sensitive_text(response.content)

                            # Final answer — no tool calls requested.
                            if not response.tool_calls:
                                for chunk in deltas:
                                    yield AgentEvent(
                                        event="assistant_delta",
                                        data={"content": redact_sensitive_text(chunk)},
                                    )
                                final_text = safe_content
                                working_messages.append({"role": "assistant", "content": final_text})
                                completed_ok = True
                                break

                            # Enforce maximum tool-call rounds strictly (never execute round max+1).
                            if round_idx >= self._max_tool_rounds:
                                fallback = (
                                    "I reached the maximum number of tool steps for this request "
                                    "without completing it. Please narrow your request and try again."
                                )
                                yield AgentEvent(
                                    event="tool_error",
                                    data={
                                        "tool_name": response.tool_calls[0].name,
                                        "message": "Maximum tool-call rounds reached.",
                                        "outcome": "rejected_before_execution",
                                    },
                                )
                                yield AgentEvent(
                                    event="assistant_delta",
                                    data={"content": fallback},
                                )
                                final_text = fallback
                                working_messages.append({"role": "assistant", "content": final_text})
                                completed_ok = True
                                break

                            # M3: Reject oversized batches BEFORE executing any tool call in the batch.
                            if (
                                tools_executed_this_turn + len(response.tool_calls)
                                > self._max_tool_calls_per_turn
                            ):
                                fallback = (
                                    f"This request triggered too many tool calls "
                                    f"(limit is {self._max_tool_calls_per_turn} per turn). "
                                    "Please break your request into smaller steps."
                                )
                                yield AgentEvent(
                                    event="tool_error",
                                    data={
                                        "tool_name": response.tool_calls[0].name,
                                        "message": (
                                            f"Tool-call batch rejected: exceeds maximum of "
                                            f"{self._max_tool_calls_per_turn} tool calls per turn."
                                        ),
                                        "outcome": "rejected_before_execution",
                                    },
                                )
                                yield AgentEvent(
                                    event="assistant_delta",
                                    data={"content": fallback},
                                )
                                final_text = fallback
                                working_messages.append({"role": "assistant", "content": final_text})
                                completed_ok = True
                                break

                            # Record assistant tool-call intent safely in working history.
                            in_flight_batch = list(response.tool_calls)
                            in_flight_resolved = 0
                            working_messages.append(
                                _build_assistant_tool_call_message(safe_content, response.tool_calls)
                            )

                            for tc in response.tool_calls:
                                safe_args = redact_sensitive_data(tc.arguments)
                                tools_executed_this_turn += 1

                                # M4: Strict schema validation against the discovered MCP schema.
                                try:
                                    validate_tool_invocation(
                                        tool_name=tc.name,
                                        arguments=tc.arguments,
                                        available_tools=available_tools,
                                    )
                                except MCPValidationError as exc:
                                    err_msg = redact_sensitive_text(str(exc))
                                    _record_tool_error(
                                        tc,
                                        {
                                            "outcome": "rejected_before_execution",
                                            "error": err_msg,
                                            "detail": (
                                                "Call was rejected before execution "
                                                "and did not run."
                                            ),
                                        },
                                    )
                                    yield AgentEvent(
                                        event="tool_error",
                                        data={
                                            "tool_call_id": tc.id,
                                            "tool_name": tc.name,
                                            "message": err_msg,
                                            "outcome": "rejected_before_execution",
                                        },
                                    )
                                    continue

                                # Deterministic confirmation gate for place_order.
                                effective_args = dict(tc.arguments)
                                if tc.name == "place_order":
                                    pending, gate_error = _check_place_order_confirmation(
                                        conversation=conversation,
                                        current_turn_index=current_turn,
                                        explicit_confirmation_ref=explicit_confirmation_ref,
                                        now=self._clock(),
                                    )
                                    if gate_error is not None or pending is None:
                                        err_msg = redact_sensitive_text(
                                            gate_error or "Order confirmation required."
                                        )
                                        _record_tool_error(
                                            tc,
                                            {
                                                "outcome": "rejected_before_execution",
                                                "error": err_msg,
                                                "detail": (
                                                    "Call was rejected before execution "
                                                    "and did not run."
                                                ),
                                            },
                                        )
                                        yield AgentEvent(
                                            event="tool_error",
                                            data={
                                                "tool_call_id": tc.id,
                                                "tool_name": tc.name,
                                                "message": err_msg,
                                                "outcome": "rejected_before_execution",
                                            },
                                        )
                                        continue
                                    # Inject server-held confirmation_id ONLY after gate approval,
                                    # and revalidate the substituted args against the exact MCP schema.
                                    effective_args = {"confirmation_id": pending.confirmation_id}
                                    try:
                                        validate_tool_invocation(
                                            tool_name=tc.name,
                                            arguments=effective_args,
                                            available_tools=available_tools,
                                        )
                                    except MCPValidationError as exc:
                                        raw_err = str(exc)
                                        if pending.confirmation_id:
                                            raw_err = raw_err.replace(
                                                pending.confirmation_id,
                                                "[REDACTED_CONFIRMATION_TOKEN]",
                                            )
                                        err_msg = redact_sensitive_text(raw_err)
                                        _record_tool_error(
                                            tc,
                                            {
                                                "outcome": "rejected_before_execution",
                                                "error": err_msg,
                                                "detail": (
                                                    "Call was rejected before execution "
                                                    "and did not run."
                                                ),
                                            },
                                        )
                                        yield AgentEvent(
                                            event="tool_error",
                                            data={
                                                "tool_call_id": tc.id,
                                                "tool_name": tc.name,
                                                "message": err_msg,
                                                "outcome": "rejected_before_execution",
                                            },
                                        )
                                        continue
                                    safe_args = {"confirmation_ref": pending.confirmation_ref}

                                yield AgentEvent(
                                    event="tool_call_started",
                                    data={
                                        "tool_call_id": tc.id,
                                        "tool_name": tc.name,
                                        "arguments": safe_args,
                                    },
                                )

                                try:
                                    result: MCPToolResult = await mcp_session.call_tool(
                                        tc.name, effective_args
                                    )
                                except MCPAuthenticationError:
                                    raise
                                except (MCPTimeoutError, MCPClientError) as exc:
                                    err_msg = redact_sensitive_text(str(exc))
                                    _record_tool_error(
                                        tc,
                                        {
                                            "outcome": "outcome_unknown",
                                            "error": err_msg,
                                            "detail": (
                                                "The execution outcome is uncertain: this "
                                                "operation may already have executed on the "
                                                "server. Do not automatically retry it. "
                                                "Inspect the current cart or order state "
                                                "before attempting the operation again."
                                            ),
                                        },
                                        has_uncertain_outcome=True,
                                    )
                                    yield AgentEvent(
                                        event="tool_error",
                                        data={
                                            "tool_call_id": tc.id,
                                            "tool_name": tc.name,
                                            "message": err_msg,
                                            "outcome": "outcome_unknown",
                                        },
                                    )
                                    continue

                                if result.is_error:
                                    err_msg = redact_sensitive_text(str(result.data))
                                    # M6: Clear stale pending confirmation on terminal place_order errors,
                                    # while preserving valid high-value confirmations awaiting browser approval.
                                    if tc.name == "place_order" and _should_clear_pending_on_place_order_error(
                                        err_msg
                                    ):
                                        conversation.pending_confirmation = None
                                    _record_tool_error(
                                        tc,
                                        {
                                            "outcome": "executed_error",
                                            "error": err_msg,
                                        },
                                    )
                                    yield AgentEvent(
                                        event="tool_error",
                                        data={
                                            "tool_call_id": tc.id,
                                            "tool_name": tc.name,
                                            "message": err_msg,
                                            "outcome": "executed_error",
                                        },
                                    )
                                    continue

                                # Update server-owned pending confirmation state from authoritative MCP outputs.
                                preview_event_data: dict[str, Any] | None = None
                                if tc.name == "add_to_cart":
                                    conversation.pending_confirmation = None
                                elif tc.name == "place_order":
                                    conversation.pending_confirmation = None
                                elif tc.name == "preview_order" and isinstance(result.data, dict):
                                    raw_cid = result.data.get("confirmation_id")
                                    raw_ref = result.data.get("confirmation_ref")
                                    val_errors = result.data.get("validation_errors") or []
                                    if (
                                        isinstance(raw_cid, str)
                                        and raw_cid
                                        and isinstance(raw_ref, str)
                                        and raw_ref
                                        and not val_errors
                                    ):
                                        conversation.pending_confirmation = PendingConfirmation(
                                            confirmation_id=raw_cid,
                                            confirmation_ref=raw_ref,
                                            restaurant_id=result.data.get("restaurant_id"),
                                            total=int(result.data.get("total", 0)),
                                            requires_extra_confirmation=bool(
                                                result.data.get("requires_extra_confirmation", False)
                                            ),
                                            expires_at=_parse_iso_datetime(
                                                result.data.get("expires_at")
                                            ),
                                            created_turn_index=current_turn,
                                        )
                                    else:
                                        conversation.pending_confirmation = None

                                    # L3: Preserve approval_url ONLY if origin & path match frontend_origin.
                                    preview_event_data = redact_sensitive_data(
                                        result.data,
                                        preserve_approval_url=True,
                                        expected_frontend_origin=self._frontend_origin,
                                    )

                                # Never leak raw confirmation_id or #challenge= into SSE tool trace or LLM history.
                                safe_result = redact_sensitive_data(
                                    result.data,
                                    preserve_approval_url=False,
                                    expected_frontend_origin=self._frontend_origin,
                                )
                                # Record and persist balanced history BEFORE yielding any event that
                                # could suspend execution and be cancelled on client disconnect.
                                working_messages.append(
                                    {
                                        "role": "tool",
                                        "tool_name": tc.name,
                                        "content": wrap_untrusted_tool_result(tc.name, safe_result),
                                    }
                                )
                                tool_progress_made = True
                                in_flight_resolved += 1
                                conversation.messages = (
                                    list(working_messages)
                                    if in_flight_resolved >= len(in_flight_batch)
                                    else _snapshot_balanced_messages()
                                )
                                self._store.touch(conversation)

                                if preview_event_data is not None:
                                    yield AgentEvent(event="order_preview", data=preview_event_data)

                                yield AgentEvent(
                                    event="tool_call_completed",
                                    data={
                                        "tool_call_id": tc.id,
                                        "tool_name": tc.name,
                                        "result": safe_result,
                                    },
                                )

                            # H1: Commit balanced completed round immediately so later LLM errors
                            # never erase successful mutations from conversation history.
                            in_flight_batch = []
                            in_flight_resolved = 0
                            if tool_progress_made:
                                conversation.messages = list(working_messages)
                                self._store.touch(conversation)

                    if completed_ok:
                        conversation.messages = working_messages
                        self._store.touch(conversation)
                        yield AgentEvent(
                            event="final_response",
                            data={
                                "conversation_id": conversation.id,
                                "turn_index": current_turn,
                                "content": final_text,
                                "tool_calls_count": tools_executed_this_turn,
                            },
                        )
                        yield AgentEvent(event="done", data={"status": "ok"})
                except MCPAuthenticationError as exc:
                    _persist_interrupted_progress()
                    yield AgentEvent(
                        event="error",
                        data={"code": "mcp_auth_error", "message": redact_sensitive_text(str(exc))},
                    )
                    yield AgentEvent(event="done", data={"status": "error"})
                except MCPTimeoutError as exc:
                    _persist_interrupted_progress()
                    yield AgentEvent(
                        event="error",
                        data={"code": "mcp_timeout", "message": redact_sensitive_text(str(exc))},
                    )
                    yield AgentEvent(event="done", data={"status": "error"})
                except MCPClientError as exc:
                    _persist_interrupted_progress()
                    yield AgentEvent(
                        event="error",
                        data={"code": "mcp_error", "message": redact_sensitive_text(str(exc))},
                    )
                    yield AgentEvent(event="done", data={"status": "error"})
                except LLMTimeoutError as exc:
                    _persist_interrupted_progress()
                    yield AgentEvent(
                        event="error",
                        data={"code": "llm_timeout", "message": redact_sensitive_text(str(exc))},
                    )
                    yield AgentEvent(event="done", data={"status": "error"})
                except LLMError as exc:
                    _persist_interrupted_progress()
                    yield AgentEvent(
                        event="error",
                        data={"code": "llm_error", "message": redact_sensitive_text(str(exc))},
                    )
                    yield AgentEvent(event="done", data={"status": "error"})
                except BaseException as exc:
                    _persist_interrupted_progress()
                    if isinstance(exc, Exception):
                        _logger.error("Unhandled agent turn error (%s)", type(exc).__name__)
                        yield AgentEvent(
                            event="error",
                            data={
                                "code": "internal_error",
                                "message": "An unexpected error occurred while processing your message.",
                            },
                        )
                        yield AgentEvent(event="done", data={"status": "error"})
                    else:
                        raise
        finally:
            if owned_lease is not None:
                owned_lease.release()
