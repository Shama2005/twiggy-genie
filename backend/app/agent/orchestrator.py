"""Controlled agent orchestration loop connecting Ollama (or any LLMClient) to remote MCP.

Design note (M1 — intentional buffered assistant output):
Assistant text deltas are collected until the LLM finishes the current response before
being emitted as `assistant_delta` SSE events. This prevents leaking partial text when a
model mixes prose with `tool_calls` or when a secret pattern splits across chunk boundaries.
"""

import hmac
import json
import logging
import math
import re
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from app.agent.conversations import (
    DEFAULT_MAX_HISTORY_CHARS,
    DEFAULT_MAX_HISTORY_MESSAGES,
    DEFAULT_MAX_MESSAGE_CHARS,
    Conversation,
    ConversationLease,
    ConversationStore,
    PendingCancellation,
    PendingConfirmation,
    UncertainMutationRecord,
    generate_cancellation_confirmation_ref,
    prune_conversation_messages,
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
from app.agent.prompts import (
    GENIE_SYSTEM_PROMPT,
    build_profile_context_block,
    wrap_untrusted_tool_result,
)

_PLACEHOLDER_CITY_TOKENS: frozenset[str] = frozenset(
    {
        "your_city",
        "your city",
        "city_name",
        "city name",
        "my_city",
        "my city",
        "current_city",
        "current city",
        "user_city",
        "user city",
        "location",
        "your_location",
        "your location",
        "my_location",
        "my location",
        "current_location",
        "current location",
        "near_me",
        "near me",
        "nearby",
        "here",
        "unknown",
        "none",
        "null",
        "n/a",
        "na",
        "tbd",
        "todo",
        "placeholder",
        "default",
        "city",
        "somewhere",
    }
)


def _is_placeholder_city(value: Any) -> bool:
    """Return True if a supplied city argument is blank or a known placeholder token."""
    if value is None:
        return False
    if not isinstance(value, str):
        return False
    normalized = " ".join(value.strip().lower().split())
    if not normalized:
        return True
    if normalized in _PLACEHOLDER_CITY_TOKENS:
        return True
    if (
        (normalized.startswith("<") and normalized.endswith(">"))
        or (normalized.startswith("[") and normalized.endswith("]"))
        or (normalized.startswith("{") and normalized.endswith("}"))
    ):
        return True
    return False


_LLM_SEARCH_RESTAURANTS_LIMIT = 6
_LLM_SEARCH_RESTAURANT_FIELDS: tuple[str, ...] = (
    "id",
    "name",
    "city",
    "cuisine",
    "rating",
    "price_band",
    "avg_dish_price",
    "is_available_now",
    "compatible_dish_count",
    "description_flagged",
)


def _compact_search_restaurants_for_llm(result: Any) -> Any:
    """Build a compact, safety-preserving `search_restaurants` projection for the LLM.

    Leaves the underlying MCP/REST responses and SSE `tool_call_completed` payload intact
    while capping multi-restaurant results so local models do not blow past their context
    window during prompt evaluation.
    """
    if not isinstance(result, dict):
        return result
    raw_items = result.get("items")
    if not isinstance(raw_items, list):
        return result

    raw_total = result.get("total")
    if isinstance(raw_total, int) and not isinstance(raw_total, bool) and raw_total >= len(raw_items):
        total_matches = raw_total
    else:
        total_matches = len(raw_items)

    sliced = raw_items[:_LLM_SEARCH_RESTAURANTS_LIMIT]
    include_single_description = len(raw_items) == 1
    compact_items: list[Any] = []
    for item in sliced:
        if not isinstance(item, dict):
            compact_items.append(item)
            continue
        entry: dict[str, Any] = {
            key: item[key] for key in _LLM_SEARCH_RESTAURANT_FIELDS if key in item
        }
        if item.get("description_flagged") is True and item.get("description_flag_reasons"):
            entry["description_flag_reasons"] = item["description_flag_reasons"]
        eta = item.get("eta")
        if isinstance(eta, dict) and "eta_minutes" in eta:
            entry["eta_minutes"] = eta["eta_minutes"]
        if include_single_description and "description" in item:
            entry["description"] = item["description"]
        compact_items.append(entry)

    compact: dict[str, Any] = {
        "items": compact_items,
        "returned_count": len(compact_items),
        "total_matches": total_matches,
        "results_truncated": total_matches > len(compact_items),
    }
    if compact_items:
        compact["price_note"] = (
            "avg_dish_price and max_avg_price reflect restaurant average menu price, "
            "NOT a guaranteed maximum individual dish price. Use get_menu(restaurant_id, "
            "max_price=...) for dish-level budgets."
        )
    if total_matches > len(compact_items):
        compact["truncation_note"] = (
            f"Showing top {len(compact_items)} of {total_matches} matching restaurants "
            "in existing ranked order. Additional matches exist; do not claim these "
            "are all matching restaurants."
        )
    return compact


_logger = logging.getLogger(__name__)

# G8: Structured trusted domain error codes (never inferred from untrusted message substrings).
_PRESERVE_PENDING_CONFIRMATION_ERROR_CODES: frozenset[str] = frozenset(
    {
        "HIGH_VALUE_APPROVAL_REQUIRED",
        "ORDER_CONFLICT_CONCURRENT",
    }
)
_TERMINAL_PLACE_ORDER_ERROR_CODES: frozenset[str] = frozenset(
    {
        "CONFIRMATION_NOT_FOUND",
        "CONFIRMATION_ALREADY_USED",
        "CONFIRMATION_EXPIRED",
        "CART_CHANGED",
        "ORDER_DETAILS_CHANGED",
        "ORDER_VALIDATION_FAILED",
        "USER_NOT_FOUND",
        "CART_VALIDATION_ERROR",
    }
)
_CANCELLABLE_ORDER_STATUSES: frozenset[str] = frozenset({"PLACED", "ACCEPTED"})
_VALID_ORDER_STATUSES: frozenset[str] = frozenset(
    {"PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"}
)
_MUTATING_TOOLS: frozenset[str] = frozenset(
    {"add_to_cart", "preview_order", "place_order", "cancel_order"}
)

# G4: Conservative negation-aware patterns detecting claims that an order was placed
# (including common paraphrases). Used strictly as defense-in-depth when placement_status == "none";
# when placement was attempted or succeeded, responses are enforced deterministically from state.
_ORDER_PLACED_CLAIM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\border\s+(?:has\s+been|is|was)\s+(?:successfully\s+)?(?:placed|confirmed|submitted|booked|accepted|locked\s+in|finalized|completed)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:successfully|already)\s+(?:placed|submitted|confirmed|booked)\s+(?:your|the)\s+order\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:i(?:'ve|\s+have)\s+)?(?:placed|submitted|booked|confirmed)\s+(?:your|the)\s+order\b",
        re.IGNORECASE,
    ),
    re.compile(r"\border\s+(?:status\s*:\s*)?placed\b", re.IGNORECASE),
    re.compile(
        r"\b(?:your\s+)?(?:food|meal|dinner|lunch|breakfast|order)\s+(?:is|are)\s+(?:now\s+)?(?:on\s+(?:the|its)\s+way|heading\s+(?:your|over)\s+way|being\s+prepared|locked\s+in)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:the\s+)?(?:kitchen|restaurant)\s+(?:is|has\s+started)\s+(?:now\s+)?preparing\s+your\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bcheckout\s+(?:is\s+)?(?:complete|completed|done|finished|successful)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:all\s+set|good\s+to\s+go)[!.,\s]+.{0,40}\b(?:ordered|placed|on\s+(?:the|its)\s+way|kitchen|preparing|confirmed)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:thank\s+you|thanks)\s+for\s+(?:your|placing\s+your)\s+order\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bpayment\s+(?:is\s+|has\s+been\s+)?(?:received|succeeded|complete|completed|confirmed)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bsent\s+(?:your|the)\s+order\s+to\s+the\s+(?:kitchen|restaurant)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\byour\s+order\s+id\s*(?:is|:)\s*#?[A-Za-z0-9_-]{4,}\b", re.IGNORECASE),
    re.compile(r"\border\s*(?:id|#)\s*[:=]?\s*(?:ord[_-][A-Za-z0-9_-]+|[0-9a-f]{8}-[0-9a-f-]{27})\b", re.IGNORECASE),
)
_NEGATION_BEFORE_CLAIM_RE = re.compile(
    r"(?:\bnot|\bnever|\bno|\bcannot|\bcan't|\bcouldn't|\bcould\s+not|\bhasn't|\bhas\s+not|\bwasn't|\bwas\s+not|\bunless|\bbefore|\buntil|\bfailed\s+to|\bunable\s+to|\bwithout|\bonce)\s+(?:\w+\s+){0,4}$",
    re.IGNORECASE,
)
_ORDER_ID_MENTION_RE = re.compile(
    r"\b(?:ord[_-][A-Za-z0-9_-]{3,}|order\s*(?:id|#)\s*[:=]?\s*#?([A-Za-z0-9_-]{4,}))",
    re.IGNORECASE,
)
_ORDER_CANCELLED_CLAIM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\border(?:\s+#?[A-Za-z0-9-]{4,})?\s+(?:has\s+been|is|was)\s+(?:now\s+)?(?:successfully\s+)?cancell?ed\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:successfully|already)\s+cancell?ed\s+(?:your|the)\s+order\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:i(?:'ve|\s+have)\s+)?cancell?ed\s+(?:your|the)\s+order\b",
        re.IGNORECASE,
    ),
    re.compile(r"\border\s+(?:status\s*:\s*)?cancell?ed\b", re.IGNORECASE),
    re.compile(
        r"\bcancellation\s+(?:is\s+|has\s+been\s+)?(?:complete|completed|confirmed|successful|succeeded|done)\b",
        re.IGNORECASE,
    ),
)


def _claims_order_cancelled(
    text: str,
    *,
    verified_existing_orders: dict[str, str] | None = None,
) -> bool:
    """Return True when assistant prose positively claims an order has been cancelled."""
    if not text:
        return False
    verified_lower = {
        k.strip().lower(): v.strip().upper()
        for k, v in (verified_existing_orders or {}).items()
    }
    for pattern in _ORDER_CANCELLED_CLAIM_PATTERNS:
        for match in pattern.finditer(text):
            prefix = text[max(0, match.start() - 48) : match.start()]
            if _NEGATION_BEFORE_CLAIM_RE.search(prefix):
                continue
            # Allow factual status readback only for an order verified as CANCELLED in this turn.
            if verified_lower:
                window = text[
                    max(0, match.start() - 80) : min(len(text), match.end() + 80)
                ].lower()
                if any(oid in window and st == "CANCELLED" for oid, st in verified_lower.items()):
                    continue
            return True
    return False


def _claims_order_placed(
    text: str,
    *,
    verified_existing_orders: dict[str, str] | None = None,
) -> bool:
    """Return True when assistant prose positively claims an order has been placed."""
    if not text:
        return False
    verified_lower = {k.strip().lower(): v.strip().upper() for k, v in (verified_existing_orders or {}).items()}
    for pattern in _ORDER_PLACED_CLAIM_PATTERNS:
        for match in pattern.finditer(text):
            prefix = text[max(0, match.start() - 48) : match.start()]
            if _NEGATION_BEFORE_CLAIM_RE.search(prefix):
                continue
            # Allow factual status readback for an order explicitly verified via track_order in this turn.
            matched_lower = match.group(0).lower()
            if verified_lower and ("order status" in matched_lower or "order is" in matched_lower or "order id" in matched_lower):
                window = text[max(0, match.start() - 80) : min(len(text), match.end() + 80)].lower()
                if any(oid in window and st == "PLACED" for oid, st in verified_lower.items()):
                    continue
            return True
    return False


def _mentions_fabricated_order_id(
    text: str,
    verified_order_ids: set[str],
) -> bool:
    """Return True if prose mentions an order-ID-like token not in `verified_order_ids`."""
    if not text:
        return False
    verified_lower = {oid.strip().lower() for oid in verified_order_ids if oid.strip()}
    for match in _ORDER_ID_MENTION_RE.finditer(text):
        token = (match.group(1) or match.group(0)).strip().lstrip("#")
        if token.lower() not in verified_lower:
            return True
    return False


def _canonical_mutating_signature(tool_name: str, args: dict[str, Any]) -> str:
    """Build a deterministic canonical action key for per-turn duplicate detection."""
    if tool_name == "add_to_cart":
        normalized: dict[str, Any] = {
            "dish_id": str(args.get("dish_id", "")).strip(),
            "quantity": args.get("quantity"),
            "replace_quantity": bool(args.get("replace_quantity", False)),
        }
    elif tool_name == "cancel_order":
        raw_reason = args.get("reason")
        clean_reason = raw_reason.strip() if isinstance(raw_reason, str) and raw_reason.strip() else None
        normalized = {
            "order_id": str(args.get("order_id", "")).strip(),
            "reason": clean_reason,
        }
    elif tool_name == "place_order":
        normalized = {"confirmation_id": str(args.get("confirmation_id", "")).strip()}
    elif tool_name == "preview_order":
        normalized = {}
    else:
        normalized = dict(args)
    return f"{tool_name}:{json.dumps(normalized, sort_keys=True, separators=(',', ':'), ensure_ascii=False)}"


def _is_valid_backend_order_id(order_id: Any) -> bool:
    """Return True only when `order_id` matches the canonical backend UUID4 string format."""
    if not isinstance(order_id, str) or not order_id or order_id != order_id.strip():
        return False
    try:
        parsed = uuid.UUID(order_id)
    except (ValueError, AttributeError):
        return False
    return parsed.version == 4 and str(parsed) == order_id


def _to_exact_decimal(value: Any) -> Decimal | None:
    """Convert an int, finite float, or finite Decimal to an exact Decimal (rejecting bool/NaN/Inf)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return Decimal(str(value))
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    return None


def _validate_verified_placed_order(
    data: Any,
    *,
    expected_total: int | float | Decimal | None = None,
    expected_restaurant_id: str | None = None,
    stale_order_ids: set[str] | None = None,
) -> tuple[str, str, int] | None:
    """Strictly validate an MCP `place_order` success response.

    Returns `(order_id, status, exact_total_int)` only when every invariant holds:
    - `data` is a dict.
    - `id` is a canonical backend UUID4 string and not already seen as an earlier/stale order.
    - `status` is explicitly present, valid in `_VALID_ORDER_STATUSES`, and exactly `"PLACED"`.
    - `total` is present, numeric (not bool), finite (no NaN/Inf), strictly positive, exact
      whole INR amount, and exactly equal to `expected_total` (no floating-point tolerance).
    - If `expected_restaurant_id` is not None, `data["restaurant_id"]` must be present,
      a non-empty string, and exactly equal to `expected_restaurant_id`.
    """
    if not isinstance(data, dict):
        return None

    order_id = data.get("id")
    if not _is_valid_backend_order_id(order_id):
        return None
    if stale_order_ids and order_id in stale_order_ids:
        return None

    status = data.get("status")
    if not isinstance(status, str) or status not in _VALID_ORDER_STATUSES or status != "PLACED":
        return None

    total_dec = _to_exact_decimal(data.get("total"))
    if total_dec is None or total_dec <= 0 or total_dec != total_dec.to_integral_value():
        return None

    if expected_total is not None:
        expected_dec = _to_exact_decimal(expected_total)
        if expected_dec is None or total_dec != expected_dec:
            return None

    if expected_restaurant_id is not None:
        actual_restaurant_id = data.get("restaurant_id")
        if (
            not isinstance(actual_restaurant_id, str)
            or not actual_restaurant_id.strip()
            or actual_restaurant_id != expected_restaurant_id
        ):
            return None

    return order_id, status, int(total_dec)


def _is_verified_placed_order(data: Any) -> bool:
    """Validate strictly that an MCP `place_order` payload proves a placed order."""
    return _validate_verified_placed_order(data) is not None


def _validate_verified_tracked_order(
    data: Any,
    *,
    expected_order_id: Any,
) -> tuple[str, str] | None:
    """Strictly validate an MCP `track_order` response.

    Returns `(order_id, status)` only when every invariant holds:
    - `expected_order_id` is a canonical backend UUID4 string.
    - `data` is a dict.
    - `data["id"]` is a canonical backend UUID4 string strictly equal to `expected_order_id`
      (no `str()` coercion, no fallback).
    - `data["status"]` is a `str` belonging to `_VALID_ORDER_STATUSES`
      (no `str()` coercion or case-folding).
    """
    if not _is_valid_backend_order_id(expected_order_id):
        return None
    if not isinstance(data, dict):
        return None

    actual_order_id = data.get("id")
    if not _is_valid_backend_order_id(actual_order_id) or actual_order_id != expected_order_id:
        return None

    status = data.get("status")
    if not isinstance(status, str) or status not in _VALID_ORDER_STATUSES:
        return None

    return actual_order_id, status


def _authoritative_placement_correction(status: str) -> str:
    if status == "unknown":
        return (
            "I could not confirm whether your order was placed because the request outcome "
            "is uncertain. Please check your Order History before retrying to avoid duplicate orders."
        )
    if status == "failed":
        return (
            "Your order was not placed because the order placement request failed on the server. "
            "Please review the error details above and check your cart or Order History before trying again."
        )
    if status == "rejected":
        return (
            "Your order has not been placed because the placement request was rejected before execution. "
            "Please review your order preview and explicitly confirm placement first."
        )
    return (
        "No order has been placed in this turn. "
        "To place an order, please preview your cart and explicitly confirm placement."
    )


def _authoritative_cancellation_correction(status: str) -> str:
    if status == "unknown":
        return (
            "I could not confirm whether your order was cancelled because the request outcome "
            "is uncertain. Please check your Order History before retrying."
        )
    if status == "failed":
        return (
            "Your order was not cancelled because the cancellation request failed on the server. "
            "Please review the error details above and check your Order History before trying again."
        )
    if status == "rejected":
        return (
            "Your order has not been cancelled because the cancellation request was rejected "
            "before execution. Please review your order status and explicitly confirm cancellation first."
        )
    return (
        "No order has been cancelled in this turn. "
        "Please check your Order History to verify the current status of your order."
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


def _should_clear_pending_on_place_order_error(error_code: str | None) -> bool:
    """Return True only when a trusted structured error code indicates terminal confirmation failure.

    High-value approval errors and transient conflicts ALWAYS preserve `pending_confirmation`.
    Untrusted error text is never inspected.
    """
    if error_code is None:
        return False
    if error_code in _PRESERVE_PENDING_CONFIRMATION_ERROR_CODES:
        return False
    return error_code in _TERMINAL_PLACE_ORDER_ERROR_CODES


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
        cancellation_confirmation_ttl_seconds: int = 300,
        max_history_messages: int = DEFAULT_MAX_HISTORY_MESSAGES,
        max_history_chars: int = DEFAULT_MAX_HISTORY_CHARS,
        max_message_chars: int = DEFAULT_MAX_MESSAGE_CHARS,
        frontend_origin: str | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if max_tool_rounds < 1:
            raise ValueError("max_tool_rounds must be at least 1.")
        if max_tool_calls_per_turn < 1:
            raise ValueError("max_tool_calls_per_turn must be at least 1.")
        if cancellation_confirmation_ttl_seconds < 1:
            raise ValueError("cancellation_confirmation_ttl_seconds must be at least 1.")
        if max_history_messages < 2:
            raise ValueError("max_history_messages must be at least 2.")
        if max_history_chars < 500:
            raise ValueError("max_history_chars must be at least 500.")
        if max_message_chars < 200:
            raise ValueError("max_message_chars must be at least 200.")
        self._llm = llm_client
        self._mcp = mcp_client
        self._store = conversation_store
        self._max_tool_rounds = max_tool_rounds
        self._max_tool_calls_per_turn = max_tool_calls_per_turn
        self._cancellation_ttl_seconds = cancellation_confirmation_ttl_seconds
        self._max_history_messages = max_history_messages
        self._max_history_chars = max_history_chars
        self._max_message_chars = max_message_chars
        self._frontend_origin = frontend_origin
        self._clock = clock

    def _prune_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return prune_conversation_messages(
            messages,
            max_messages=self._max_history_messages,
            max_chars=self._max_history_chars,
            max_message_chars=self._max_message_chars,
        )

    async def run_turn(
        self,
        *,
        user_id: str,
        access_token: str,
        conversation: Conversation,
        user_message: str,
        explicit_confirmation_ref: str | None = None,
        explicit_cancellation_ref: str | None = None,
        reservation: ConversationLease | None = None,
        user_profile: dict[str, Any] | None = None,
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
                seen_mutating_actions: dict[str, str] = {}
                invalid_arg_attempts_by_tool: dict[str, int] = {}
                placeholder_city_attempts = 0
                stop_turn_after_invalid_args = False
                profile_block = build_profile_context_block(user_profile)
                system_prompt = (
                    f"{GENIE_SYSTEM_PROMPT}\n{profile_block}"
                    if profile_block
                    else GENIE_SYSTEM_PROMPT
                )
                raw_profile_city = (
                    user_profile.get("city")
                    if isinstance(user_profile, dict)
                    else None
                )
                resolved_profile_city = (
                    raw_profile_city.strip()
                    if isinstance(raw_profile_city, str)
                    and raw_profile_city.strip()
                    and not _is_placeholder_city(raw_profile_city)
                    else None
                )
                placed_order_ids_this_turn: set[str] = set()
                cancelled_order_ids_this_turn: set[str] = set()
                unknown_cancel_order_ids_this_turn: set[str] = set()
                placement_status_this_turn = "none"
                verified_placed_order_id: str | None = None
                verified_placed_order_status: str | None = None
                verified_placed_order_total: int | None = None
                cancellation_status_this_turn = "none"
                verified_cancelled_order_id: str | None = None
                verified_cancelled_order_status: str | None = None
                verified_existing_orders_this_turn: dict[str, str] = {}
                final_text = ""
                completed_ok = False

                def _snapshot_balanced_messages() -> list[dict[str, Any]]:
                    """Build a balanced copy of working history without mutating in-flight state."""
                    snapshot = list(working_messages)
                    for leftover in in_flight_batch[in_flight_resolved:]:
                        snapshot.append(
                            {
                                "role": "tool",
                                "tool_call_id": leftover.id,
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
                            "tool_call_id": tc.id,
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
                    conversation.messages = self._prune_messages(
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
                                "tool_call_id": leftover.id,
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
                    conversation.messages = self._prune_messages(working_messages)
                    self._store.touch(conversation)

                try:
                    async with self._mcp.open_session(access_token) as mcp_session:
                        tool_defs: list[LLMToolDefinition] = await mcp_session.list_tools()
                        available_tools = {t.name: t for t in tool_defs}

                        for round_idx in range(self._max_tool_rounds + 1):
                            llm_messages = [
                                {"role": "system", "content": system_prompt},
                                *self._prune_messages(working_messages),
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
                                # G4: Enforce authoritative order-placement truth over LLM prose.
                                # Buffered deltas are NEVER emitted before these checks complete.
                                output_chunks = [redact_sensitive_text(chunk) for chunk in deltas]
                                combined_output = f"{safe_content}\n{''.join(output_chunks)}"
                                if (
                                    placement_status_this_turn == "placed"
                                    and verified_placed_order_id is not None
                                    and verified_placed_order_status == "PLACED"
                                ):
                                    # Deterministic verified summary preserves exact backend ID/status/total
                                    # and prevents fabricated IDs or misleading delta text.
                                    total_note = (
                                        f" (total ₹{verified_placed_order_total})"
                                        if verified_placed_order_total is not None
                                        else ""
                                    )
                                    safe_content = (
                                        f"Your order has been placed. Order ID: "
                                        f"{verified_placed_order_id}, status: "
                                        f"{verified_placed_order_status}{total_note}."
                                    )
                                    output_chunks = [safe_content]
                                elif placement_status_this_turn in {"rejected", "failed", "unknown"}:
                                    # Authoritative state-based override (does not rely on regexes).
                                    safe_content = _authoritative_placement_correction(
                                        placement_status_this_turn
                                    )
                                    output_chunks = [safe_content]
                                elif explicit_confirmation_ref is not None:
                                    # Explicit confirmation submitted, yet no verified placement ran.
                                    safe_content = _authoritative_placement_correction("none")
                                    output_chunks = [safe_content]
                                elif _claims_order_placed(
                                    combined_output,
                                    verified_existing_orders=verified_existing_orders_this_turn,
                                ) or _mentions_fabricated_order_id(
                                    combined_output,
                                    set(verified_existing_orders_this_turn.keys()),
                                ):
                                    safe_content = _authoritative_placement_correction("none")
                                    output_chunks = [safe_content]
                                # Deterministic cancellation-success truth guard (mirrors placement guard).
                                if cancellation_status_this_turn == "unknown":
                                    safe_content = _authoritative_cancellation_correction("unknown")
                                    output_chunks = [safe_content]
                                elif cancellation_status_this_turn == "failed":
                                    safe_content = _authoritative_cancellation_correction("failed")
                                    output_chunks = [safe_content]
                                elif (
                                    cancellation_status_this_turn == "rejected"
                                    and _claims_order_cancelled(
                                        combined_output,
                                        verified_existing_orders=verified_existing_orders_this_turn,
                                    )
                                ):
                                    safe_content = _authoritative_cancellation_correction("rejected")
                                    output_chunks = [safe_content]
                                elif (
                                    cancellation_status_this_turn == "none"
                                    and _claims_order_cancelled(
                                        combined_output,
                                        verified_existing_orders=verified_existing_orders_this_turn,
                                    )
                                ):
                                    safe_content = _authoritative_cancellation_correction("none")
                                    output_chunks = [safe_content]
                                elif (
                                    cancellation_status_this_turn == "cancelled"
                                    and (
                                        verified_cancelled_order_id is None
                                        or verified_cancelled_order_status != "CANCELLED"
                                    )
                                ):
                                    safe_content = _authoritative_cancellation_correction("unknown")
                                    output_chunks = [safe_content]
                                for chunk in output_chunks:
                                    yield AgentEvent(
                                        event="assistant_delta",
                                        data={"content": chunk},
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
                                    is_known_read_only = (
                                        tc.name in available_tools
                                        and tc.name not in _MUTATING_TOOLS
                                    )
                                    if not is_known_read_only:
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

                                    tool_params = available_tools[tc.name].parameters
                                    raw_props = (
                                        tool_params.get("properties")
                                        if isinstance(tool_params, dict)
                                        else None
                                    )
                                    allowed_args = (
                                        sorted(raw_props.keys())
                                        if isinstance(raw_props, dict)
                                        else []
                                    )
                                    attempt = invalid_arg_attempts_by_tool.get(tc.name, 0) + 1
                                    invalid_arg_attempts_by_tool[tc.name] = attempt

                                    if attempt == 1:
                                        _record_tool_error(
                                            tc,
                                            {
                                                "outcome": "rejected_before_execution",
                                                "error": err_msg,
                                                "allowed_arguments": allowed_args,
                                                "detail": (
                                                    "Call was rejected before execution and did "
                                                    "not run. You may retry this read-only tool "
                                                    "ONCE using only the exact parameter names "
                                                    "in allowed_arguments."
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

                                    # Bounded recovery exhausted: do not keep retrying invalid
                                    # arguments or stall the user across additional LLM rounds.
                                    _record_tool_error(
                                        tc,
                                        {
                                            "outcome": "rejected_before_execution",
                                            "error": err_msg,
                                            "allowed_arguments": allowed_args,
                                            "detail": (
                                                "Repeated invalid arguments for this read-only "
                                                "tool. Stop retrying and explain the limitation."
                                            ),
                                        },
                                    )
                                    for leftover in in_flight_batch[in_flight_resolved:]:
                                        working_messages.append(
                                            {
                                                "role": "tool",
                                                "tool_call_id": leftover.id,
                                                "tool_name": leftover.name,
                                                "content": wrap_untrusted_tool_result(
                                                    leftover.name,
                                                    {
                                                        "outcome": "not_started",
                                                        "error": (
                                                            "Turn ended after repeated invalid "
                                                            "arguments for a read-only tool."
                                                        ),
                                                    },
                                                    is_error=True,
                                                ),
                                            }
                                        )
                                    if allowed_args:
                                        fallback = (
                                            f"I could not run `{tc.name}` because the requested "
                                            f"arguments did not match its supported parameters "
                                            f"({', '.join(allowed_args)}). Please try a simpler "
                                            "search—for example, specify a city or dietary filter, "
                                            "or ask to check a restaurant's menu for dishes under "
                                            "a specific price."
                                        )
                                    else:
                                        fallback = (
                                            f"I could not run `{tc.name}` because the requested "
                                            "arguments did not match its supported schema. Please "
                                            "try again with a simpler request."
                                        )
                                    final_text = fallback
                                    working_messages.append(
                                        {"role": "assistant", "content": final_text}
                                    )
                                    in_flight_batch = []
                                    in_flight_resolved = 0
                                    completed_ok = True
                                    stop_turn_after_invalid_args = True
                                    conversation.messages = self._prune_messages(working_messages)
                                    self._store.touch(conversation)
                                    yield AgentEvent(
                                        event="tool_error",
                                        data={
                                            "tool_call_id": tc.id,
                                            "tool_name": tc.name,
                                            "message": err_msg,
                                            "outcome": "rejected_before_execution",
                                        },
                                    )
                                    yield AgentEvent(
                                        event="assistant_delta",
                                        data={"content": fallback},
                                    )
                                    break

                                # Deterministic confirmation gate for place_order and cancel_order,
                                # plus G3 same-turn & cross-turn duplicate/uncertain/conflicting guards.
                                effective_args = dict(tc.arguments)
                                # Never forward blank/placeholder cities (e.g., "your_city") to MCP.
                                if (
                                    tc.name == "search_restaurants"
                                    and "city" in effective_args
                                    and _is_placeholder_city(effective_args.get("city"))
                                ):
                                    if resolved_profile_city is not None:
                                        effective_args["city"] = resolved_profile_city
                                        safe_args = redact_sensitive_data(effective_args)
                                    else:
                                        placeholder_city_attempts += 1
                                        city_err = (
                                            "Placeholder city values are not permitted and no "
                                            "city is set on your profile. Ask the user which "
                                            "city they want to search."
                                        )
                                        _record_tool_error(
                                            tc,
                                            {
                                                "outcome": "rejected_before_execution",
                                                "error": city_err,
                                                "detail": (
                                                    "Call was rejected before execution and did "
                                                    "not run. Ask the user concisely for their "
                                                    "city; do not retry with a placeholder city."
                                                ),
                                            },
                                        )
                                        if placeholder_city_attempts >= 2:
                                            for leftover in in_flight_batch[in_flight_resolved:]:
                                                working_messages.append(
                                                    {
                                                        "role": "tool",
                                                        "tool_call_id": leftover.id,
                                                        "tool_name": leftover.name,
                                                        "content": wrap_untrusted_tool_result(
                                                            leftover.name,
                                                            {
                                                                "outcome": "not_started",
                                                                "error": (
                                                                    "Turn ended waiting for a "
                                                                    "valid city from the user."
                                                                ),
                                                            },
                                                            is_error=True,
                                                        ),
                                                    }
                                                )
                                            fallback = (
                                                "Which city would you like me to search in? "
                                                "Please share a city name (for example, Bengaluru "
                                                "or Mumbai)."
                                            )
                                            final_text = fallback
                                            working_messages.append(
                                                {"role": "assistant", "content": final_text}
                                            )
                                            in_flight_batch = []
                                            in_flight_resolved = 0
                                            completed_ok = True
                                            stop_turn_after_invalid_args = True
                                            conversation.messages = self._prune_messages(
                                                working_messages
                                            )
                                            self._store.touch(conversation)
                                            yield AgentEvent(
                                                event="tool_error",
                                                data={
                                                    "tool_call_id": tc.id,
                                                    "tool_name": tc.name,
                                                    "message": city_err,
                                                    "outcome": "rejected_before_execution",
                                                },
                                            )
                                            yield AgentEvent(
                                                event="assistant_delta",
                                                data={"content": fallback},
                                            )
                                            break
                                        yield AgentEvent(
                                            event="tool_error",
                                            data={
                                                "tool_call_id": tc.id,
                                                "tool_name": tc.name,
                                                "message": city_err,
                                                "outcome": "rejected_before_execution",
                                            },
                                        )
                                        continue

                                action_sig: str | None = None
                                action_target_id: str | None = None
                                expected_place_total: int | None = None
                                expected_place_restaurant_id: str | None = None
                                target_cancel_order_id: str | None = None
                                pending_cancel_event_data: dict[str, Any] | None = None

                                if tc.name in _MUTATING_TOOLS:
                                    provisional_sig = _canonical_mutating_signature(tc.name, tc.arguments)
                                    if tc.name == "add_to_cart":
                                        action_target_id = str(tc.arguments.get("dish_id", "")).strip() or None
                                    elif tc.name == "cancel_order":
                                        action_target_id = str(tc.arguments.get("order_id", "")).strip() or None

                                    # Check duplicate identical mutation within this turn (for place_order,
                                    # also re-checked after injecting server-held confirmation_id).
                                    if tc.name != "place_order" and seen_mutating_actions.get(provisional_sig) in {
                                        "completed",
                                        "outcome_unknown",
                                    }:
                                        err_msg = (
                                            f"Duplicate '{tc.name}' call blocked: this exact mutating "
                                            "action already ran (or has an uncertain outcome) in this turn."
                                        )
                                        _record_tool_error(
                                            tc,
                                            {
                                                "outcome": "rejected_before_execution",
                                                "error": err_msg,
                                                "detail": (
                                                    "Duplicate mutating call was rejected before "
                                                    "execution and did not run."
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

                                    # G3 cross-turn protection: block unresolved uncertain mutations
                                    # until reconciled through read-only state inspection.
                                    if tc.name != "place_order":
                                        unresolved = conversation.find_uncertain_mutation(
                                            user_id=user_id,
                                            tool_name=tc.name,
                                            target_id=action_target_id,
                                            action_sig=provisional_sig,
                                        )
                                        if unresolved is not None:
                                            if (
                                                tc.name == "cancel_order"
                                                and cancellation_status_this_turn == "none"
                                            ):
                                                cancellation_status_this_turn = "rejected"
                                            reconcile_tool = (
                                                f"track_order('{action_target_id}')"
                                                if tc.name == "cancel_order" and action_target_id
                                                else "view_cart"
                                            )
                                            err_msg = (
                                                f"Action '{tc.name}' blocked: a previous attempt in "
                                                f"turn {unresolved.turn_index} has an uncertain execution "
                                                f"outcome. Call {reconcile_tool} first to inspect the "
                                                "current state before retrying."
                                            )
                                            _record_tool_error(
                                                tc,
                                                {
                                                    "outcome": "rejected_before_execution",
                                                    "error": err_msg,
                                                    "detail": (
                                                        "Cross-turn uncertain mutation guard rejected "
                                                        "this call before execution."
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
                                    action_sig = provisional_sig

                                if tc.name == "place_order":
                                    # G3 cross-turn protection for uncertain order placement.
                                    unresolved_place = conversation.find_uncertain_mutation(
                                        user_id=user_id,
                                        tool_name="place_order",
                                        target_id=explicit_confirmation_ref.strip()
                                        if isinstance(explicit_confirmation_ref, str)
                                        and explicit_confirmation_ref.strip()
                                        else None,
                                    )
                                    if unresolved_place is not None:
                                        placement_status_this_turn = "unknown"
                                        err_msg = (
                                            "Order placement blocked: a previous 'place_order' attempt "
                                            f"in turn {unresolved_place.turn_index} has an uncertain "
                                            "execution outcome. Check your Order History and call "
                                            "view_cart before attempting a new order; do not retry blindly."
                                        )
                                        _record_tool_error(
                                            tc,
                                            {
                                                "outcome": "rejected_before_execution",
                                                "error": err_msg,
                                                "detail": (
                                                    "Cross-turn uncertain mutation guard rejected "
                                                    "this call before execution."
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

                                    if placement_status_this_turn in {"placed", "unknown"}:
                                        err_msg = (
                                            "Conflicting or duplicate order placement blocked: "
                                            "an order placement already ran (or has an uncertain outcome) "
                                            "in this turn."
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

                                    pending, gate_error = _check_place_order_confirmation(
                                        conversation=conversation,
                                        current_turn_index=current_turn,
                                        explicit_confirmation_ref=explicit_confirmation_ref,
                                        now=self._clock(),
                                    )
                                    if gate_error is not None or pending is None:
                                        if placement_status_this_turn == "none":
                                            placement_status_this_turn = "rejected"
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
                                        if placement_status_this_turn == "none":
                                            placement_status_this_turn = "rejected"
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

                                    action_target_id = pending.confirmation_ref
                                    action_sig = f"place_order:ref:{pending.confirmation_ref}"
                                    expected_place_total = pending.total
                                    expected_place_restaurant_id = pending.restaurant_id
                                    if seen_mutating_actions.get(action_sig) in {
                                        "completed",
                                        "outcome_unknown",
                                    }:
                                        err_msg = (
                                            "Duplicate 'place_order' call blocked: this confirmation "
                                            "was already attempted in this turn."
                                        )
                                        _record_tool_error(
                                            tc,
                                            {
                                                "outcome": "rejected_before_execution",
                                                "error": err_msg,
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

                                elif tc.name == "cancel_order":
                                    requested_order_id = str(tc.arguments.get("order_id", "")).strip()
                                    raw_reason = tc.arguments.get("reason")
                                    requested_reason = (
                                        raw_reason.strip()
                                        if isinstance(raw_reason, str) and raw_reason.strip()
                                        else None
                                    )
                                    target_cancel_order_id = requested_order_id

                                    if not requested_order_id:
                                        err_msg = "order_id is required to cancel an order."
                                        _record_tool_error(
                                            tc,
                                            {
                                                "outcome": "rejected_before_execution",
                                                "error": err_msg,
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

                                    # G3: Reject conflicting terminal actions on the same order in one turn.
                                    if (
                                        requested_order_id in placed_order_ids_this_turn
                                        or requested_order_id in cancelled_order_ids_this_turn
                                        or requested_order_id in unknown_cancel_order_ids_this_turn
                                    ):
                                        err_msg = (
                                            f"Conflicting action blocked: order '{requested_order_id}' "
                                            "cannot be cancelled after being placed or targeted for "
                                            "cancellation in the same turn."
                                        )
                                        _record_tool_error(
                                            tc,
                                            {
                                                "outcome": "rejected_before_execution",
                                                "error": err_msg,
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

                                    if explicit_cancellation_ref is not None:
                                        # G2: Atomically validate and consume the server-issued reference.
                                        pending_cancel, cancel_gate_error = (
                                            conversation.claim_pending_cancellation(
                                                user_id=user_id,
                                                order_id=requested_order_id,
                                                confirmation_ref=explicit_cancellation_ref,
                                                current_turn_index=current_turn,
                                                now=self._clock(),
                                            )
                                        )
                                        if cancel_gate_error is not None or pending_cancel is None:
                                            err_msg = redact_sensitive_text(
                                                cancel_gate_error
                                                or "Cancellation confirmation required."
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

                                        # Re-verify ownership and live order state immediately before cancelling.
                                        try:
                                            live_order_res = await mcp_session.call_tool(
                                                "track_order", {"order_id": pending_cancel.order_id}
                                            )
                                        except MCPAuthenticationError:
                                            raise
                                        except (MCPTimeoutError, MCPClientError) as exc:
                                            err_msg = redact_sensitive_text(str(exc))
                                            _record_tool_error(
                                                tc,
                                                {
                                                    "outcome": "rejected_before_execution",
                                                    "error": (
                                                        "Could not verify the current order status "
                                                        "before cancelling. Cancellation was not executed."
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

                                        if live_order_res.is_error:
                                            err_msg = redact_sensitive_text(str(live_order_res.data))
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

                                        verified_tracked = _validate_verified_tracked_order(
                                            live_order_res.data,
                                            expected_order_id=pending_cancel.order_id,
                                        )
                                        if verified_tracked is None:
                                            err_msg = (
                                                "Order status could not be verified. "
                                                "Cancellation was not executed."
                                            )
                                            _record_tool_error(
                                                tc,
                                                {
                                                    "outcome": "rejected_before_execution",
                                                    "error": err_msg,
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

                                        _, live_status = verified_tracked
                                        if live_status not in _CANCELLABLE_ORDER_STATUSES:
                                            err_msg = (
                                                f"Order '{pending_cancel.order_id}' can no longer "
                                                f"be cancelled because its status is '{live_status}'."
                                            )
                                            _record_tool_error(
                                                tc,
                                                {
                                                    "outcome": "rejected_before_execution",
                                                    "error": err_msg,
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
                                        if live_status != pending_cancel.order_status:
                                            err_msg = (
                                                f"Order '{pending_cancel.order_id}' changed status "
                                                f"from '{pending_cancel.order_status}' to '{live_status}'. "
                                                "Please request cancellation again to confirm the updated state."
                                            )
                                            _record_tool_error(
                                                tc,
                                                {
                                                    "outcome": "rejected_before_execution",
                                                    "error": err_msg,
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

                                        effective_args = {"order_id": pending_cancel.order_id}
                                        if pending_cancel.reason is not None:
                                            effective_args["reason"] = pending_cancel.reason
                                        action_sig = _canonical_mutating_signature(
                                            tc.name, effective_args
                                        )
                                        safe_args = {
                                            "order_id": pending_cancel.order_id,
                                            "confirmation_ref": "[HELD_BY_SERVER]",
                                        }
                                        if pending_cancel.reason is not None:
                                            safe_args["reason"] = pending_cancel.reason
                                    else:
                                        # G2: No explicit cancellation confirmation yet — verify order
                                        # ownership & cancellability via track_order, then mint a
                                        # short-lived server-controlled confirmation reference.
                                        try:
                                            live_order_res = await mcp_session.call_tool(
                                                "track_order", {"order_id": requested_order_id}
                                            )
                                        except MCPAuthenticationError:
                                            raise
                                        except (MCPTimeoutError, MCPClientError) as exc:
                                            err_msg = redact_sensitive_text(str(exc))
                                            _record_tool_error(
                                                tc,
                                                {
                                                    "outcome": "rejected_before_execution",
                                                    "error": (
                                                        "Could not inspect the order before "
                                                        "creating a cancellation confirmation."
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

                                        if live_order_res.is_error:
                                            err_msg = redact_sensitive_text(str(live_order_res.data))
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

                                        verified_tracked = _validate_verified_tracked_order(
                                            live_order_res.data,
                                            expected_order_id=requested_order_id,
                                        )
                                        if verified_tracked is None:
                                            err_msg = (
                                                "Order status could not be verified before "
                                                "creating a cancellation confirmation."
                                            )
                                            _record_tool_error(
                                                tc,
                                                {
                                                    "outcome": "rejected_before_execution",
                                                    "error": err_msg,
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

                                        verified_order_id, live_status = verified_tracked
                                        if live_status not in _CANCELLABLE_ORDER_STATUSES:
                                            err_msg = (
                                                f"Order '{verified_order_id}' cannot be cancelled "
                                                f"in status '{live_status}'."
                                            )
                                            _record_tool_error(
                                                tc,
                                                {
                                                    "outcome": "rejected_before_execution",
                                                    "error": err_msg,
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

                                        verified_total = int(live_order_res.data.get("total", 0))
                                        verified_restaurant_id = str(
                                            live_order_res.data.get("restaurant_id", "")
                                        )
                                        expires_at = self._clock() + timedelta(
                                            seconds=self._cancellation_ttl_seconds
                                        )
                                        cancel_ref = generate_cancellation_confirmation_ref()
                                        pending_cancel = PendingCancellation(
                                            confirmation_ref=cancel_ref,
                                            user_id=user_id,
                                            order_id=verified_order_id,
                                            order_status=live_status,
                                            order_total=verified_total,
                                            restaurant_id=verified_restaurant_id,
                                            reason=requested_reason,
                                            expires_at=expires_at,
                                            created_turn_index=current_turn,
                                        )
                                        conversation.set_pending_cancellation(pending_cancel)
                                        if action_sig is not None:
                                            seen_mutating_actions[action_sig] = "completed"
                                        pending_cancel_event_data = {
                                            "confirmation_ref": cancel_ref,
                                            "order_id": verified_order_id,
                                            "restaurant_id": verified_restaurant_id,
                                            "order_status": live_status,
                                            "order_total": verified_total,
                                            "reason": requested_reason,
                                            "expires_at": expires_at.isoformat(),
                                        }
                                        err_msg = (
                                            f"Cancellation of order '{verified_order_id}' "
                                            f"(status {live_status}, total ₹{verified_total}) "
                                            "requires explicit user confirmation. Ask the user to "
                                            "confirm using the cancellation confirmation button."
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
                                            event="cancellation_confirmation",
                                            data=pending_cancel_event_data,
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
                                    if action_sig is not None:
                                        seen_mutating_actions[action_sig] = "outcome_unknown"
                                    if tc.name in _MUTATING_TOOLS and action_sig is not None:
                                        conversation.record_uncertain_mutation(
                                            UncertainMutationRecord(
                                                action_sig=action_sig,
                                                tool_name=tc.name,
                                                user_id=user_id,
                                                target_id=action_target_id,
                                                turn_index=current_turn,
                                                recorded_at=self._clock(),
                                            )
                                        )
                                    if tc.name == "place_order":
                                        placement_status_this_turn = "unknown"
                                    elif tc.name == "cancel_order":
                                        cancellation_status_this_turn = "unknown"
                                        if target_cancel_order_id:
                                            unknown_cancel_order_ids_this_turn.add(
                                                target_cancel_order_id
                                            )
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
                                    if action_sig is not None:
                                        seen_mutating_actions[action_sig] = "executed_error"
                                    err_msg = redact_sensitive_text(str(result.data))
                                    # G8: Clear pending confirmation ONLY on trusted structured
                                    # terminal error codes — never inspect untrusted text substrings.
                                    if tc.name == "place_order":
                                        if placement_status_this_turn not in {"placed", "unknown"}:
                                            placement_status_this_turn = "failed"
                                        if _should_clear_pending_on_place_order_error(
                                            result.error_code
                                        ):
                                            conversation.pending_confirmation = None
                                    elif tc.name == "cancel_order":
                                        if cancellation_status_this_turn not in {"cancelled", "unknown"}:
                                            cancellation_status_this_turn = "failed"
                                    _record_tool_error(
                                        tc,
                                        {
                                            "outcome": "executed_error",
                                            "error": err_msg,
                                            **(
                                                {"error_code": result.error_code}
                                                if result.error_code is not None
                                                else {}
                                            ),
                                        },
                                    )
                                    error_event_payload: dict[str, Any] = {
                                        "tool_call_id": tc.id,
                                        "tool_name": tc.name,
                                        "message": err_msg,
                                        "outcome": "executed_error",
                                    }
                                    if result.error_code is not None:
                                        error_event_payload["error_code"] = result.error_code
                                    yield AgentEvent(
                                        event="tool_error",
                                        data=error_event_payload,
                                    )
                                    continue

                                if action_sig is not None:
                                    seen_mutating_actions[action_sig] = "completed"

                                # Update server-owned pending confirmation, G3 reconciliation,
                                # and authoritative G4 state.
                                preview_event_data: dict[str, Any] | None = None
                                if tc.name == "view_cart" and isinstance(result.data, dict):
                                    # Successful read-only cart inspection reconciles prior-turn
                                    # uncertain add_to_cart / preview_order / place_order flags
                                    # (place_order confirmation_ref itself stays permanently blocked).
                                    conversation.reconcile_uncertain_mutations(
                                        user_id=user_id,
                                        tool_name="add_to_cart",
                                        current_turn_index=current_turn,
                                    )
                                    conversation.reconcile_uncertain_mutations(
                                        user_id=user_id,
                                        tool_name="preview_order",
                                        current_turn_index=current_turn,
                                    )
                                    conversation.reconcile_uncertain_mutations(
                                        user_id=user_id,
                                        tool_name="place_order",
                                        current_turn_index=current_turn,
                                    )
                                elif tc.name == "track_order":
                                    verified_tracked = _validate_verified_tracked_order(
                                        result.data,
                                        expected_order_id=effective_args.get("order_id"),
                                    )
                                    if verified_tracked is None:
                                        err_msg = (
                                            "Order status could not be verified from the "
                                            "tracking response."
                                        )
                                        _record_tool_error(
                                            tc,
                                            {
                                                "outcome": "executed_error",
                                                "error": err_msg,
                                                "detail": (
                                                    "The tracking response was incomplete or did "
                                                    "not match the requested order."
                                                ),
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
                                    tracked_id, tracked_status = verified_tracked
                                    verified_existing_orders_this_turn[tracked_id] = tracked_status
                                    conversation.record_seen_order_id(tracked_id)
                                    conversation.reconcile_uncertain_mutations(
                                        user_id=user_id,
                                        tool_name="cancel_order",
                                        target_id=tracked_id,
                                        current_turn_index=current_turn,
                                    )
                                elif tc.name == "add_to_cart":
                                    conversation.pending_confirmation = None
                                elif tc.name == "place_order":
                                    conversation.pending_confirmation = None
                                    stale_ids = (
                                        conversation.get_seen_order_ids()
                                        | set(verified_existing_orders_this_turn.keys())
                                        | placed_order_ids_this_turn
                                    )
                                    verified = _validate_verified_placed_order(
                                        result.data,
                                        expected_total=expected_place_total,
                                        expected_restaurant_id=expected_place_restaurant_id,
                                        stale_order_ids=stale_ids,
                                    )
                                    if verified is not None:
                                        v_id, v_status, v_total = verified
                                        placement_status_this_turn = "placed"
                                        verified_placed_order_id = v_id
                                        verified_placed_order_status = v_status
                                        verified_placed_order_total = v_total
                                        placed_order_ids_this_turn.add(v_id)
                                        conversation.record_seen_order_id(v_id)
                                    else:
                                        placement_status_this_turn = "unknown"
                                        if action_sig is not None:
                                            seen_mutating_actions[action_sig] = "outcome_unknown"
                                            conversation.record_uncertain_mutation(
                                                UncertainMutationRecord(
                                                    action_sig=action_sig,
                                                    tool_name="place_order",
                                                    user_id=user_id,
                                                    target_id=action_target_id,
                                                    turn_index=current_turn,
                                                    recorded_at=self._clock(),
                                                )
                                            )
                                        err_msg = (
                                            "Order placement response could not be verified "
                                            "(incomplete or inconsistent order details). "
                                            "Please check your Order History before retrying."
                                        )
                                        _record_tool_error(
                                            tc,
                                            {
                                                "outcome": "outcome_unknown",
                                                "error": err_msg,
                                                "detail": (
                                                    "The execution outcome is uncertain because "
                                                    "the backend response failed validation. Do "
                                                    "not automatically retry place_order."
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
                                elif tc.name == "cancel_order":
                                    verified_cancelled = _validate_verified_tracked_order(
                                        result.data,
                                        expected_order_id=target_cancel_order_id,
                                    )
                                    if (
                                        verified_cancelled is None
                                        or verified_cancelled[1] != "CANCELLED"
                                    ):
                                        cancellation_status_this_turn = "unknown"
                                        if action_sig is not None:
                                            seen_mutating_actions[action_sig] = "outcome_unknown"
                                            conversation.record_uncertain_mutation(
                                                UncertainMutationRecord(
                                                    action_sig=action_sig,
                                                    tool_name="cancel_order",
                                                    user_id=user_id,
                                                    target_id=action_target_id,
                                                    turn_index=current_turn,
                                                    recorded_at=self._clock(),
                                                )
                                            )
                                        if target_cancel_order_id:
                                            unknown_cancel_order_ids_this_turn.add(
                                                target_cancel_order_id
                                            )
                                        err_msg = (
                                            "Cancellation response could not be verified "
                                            "(incomplete or inconsistent order details). "
                                            "Please check your Order History before retrying."
                                        )
                                        _record_tool_error(
                                            tc,
                                            {
                                                "outcome": "outcome_unknown",
                                                "error": err_msg,
                                                "detail": (
                                                    "The execution outcome is uncertain because "
                                                    "the backend response failed validation. Do "
                                                    "not automatically retry cancel_order."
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
                                    cancelled_id, cancelled_status = verified_cancelled
                                    cancellation_status_this_turn = "cancelled"
                                    verified_cancelled_order_id = cancelled_id
                                    verified_cancelled_order_status = cancelled_status
                                    cancelled_order_ids_this_turn.add(cancelled_id)
                                    verified_existing_orders_this_turn[cancelled_id] = cancelled_status
                                    conversation.record_seen_order_id(cancelled_id)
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
                                llm_result = (
                                    _compact_search_restaurants_for_llm(safe_result)
                                    if tc.name == "search_restaurants"
                                    else safe_result
                                )
                                working_messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": tc.id,
                                        "tool_name": tc.name,
                                        "content": wrap_untrusted_tool_result(tc.name, llm_result),
                                    }
                                )
                                tool_progress_made = True
                                in_flight_resolved += 1
                                conversation.messages = self._prune_messages(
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
                                conversation.messages = self._prune_messages(working_messages)
                                self._store.touch(conversation)
                            if stop_turn_after_invalid_args:
                                break

                    if completed_ok:
                        conversation.messages = self._prune_messages(working_messages)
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
