"""Typed SSE event models, formatting, and secret redaction for the Genie agent."""

import json
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

AgentEventType = Literal[
    "conversation_init",
    "assistant_delta",
    "tool_call_started",
    "tool_call_completed",
    "tool_error",
    "order_preview",
    "cancellation_confirmation",
    "final_response",
    "error",
    "done",
]

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bcnf_[A-Za-z0-9_-]{8,}"), "[REDACTED_CONFIRMATION_TOKEN]"),
    (re.compile(r"\bcxl_[A-Za-z0-9_-]{8,}"), "[REDACTED_CANCELLATION_TOKEN]"),
    (re.compile(r"\bhvc_[A-Za-z0-9_-]{8,}"), "[REDACTED_CHALLENGE]"),
    (re.compile(r"(#challenge=)[A-Za-z0-9_-]+"), r"\1[REDACTED_CHALLENGE]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._-]+"), r"\1[REDACTED_TOKEN]"),
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
        "[REDACTED_JWT]",
    ),
)

_SENSITIVE_KEY_NAMES = frozenset(
    {"confirmation_id", "challenge", "authorization", "access_token", "token", "password"}
)


def redact_sensitive_text(text: str) -> str:
    """Scrub raw confirmation tokens, approval challenges, and Bearer JWTs from strings."""
    cleaned = text
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


_APPROVAL_PATH_RE = re.compile(r"^/approve-order/[A-Za-z0-9_-]+$")
_APPROVAL_FRAGMENT_RE = re.compile(r"^challenge=[A-Za-z0-9_-]+$")


def is_valid_approval_url(url: Any, *, frontend_origin: str | None) -> bool:
    """Validate approval_url matches the configured frontend origin and approval route shape."""
    if not isinstance(url, str) or not frontend_origin:
        return False
    expected = urlsplit(frontend_origin.strip().rstrip("/"))
    if expected.scheme not in {"http", "https"} or not expected.netloc:
        return False
    if expected.username is not None or expected.password is not None:
        return False
    parsed = urlsplit(url.strip())
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.scheme.lower() != expected.scheme.lower():
        return False
    if parsed.netloc.lower() != expected.netloc.lower():
        return False
    if parsed.query:
        return False
    if not _APPROVAL_PATH_RE.match(parsed.path):
        return False
    if not _APPROVAL_FRAGMENT_RE.match(parsed.fragment):
        return False
    return True


def redact_sensitive_data(
    value: Any,
    *,
    preserve_approval_url: bool = False,
    expected_frontend_origin: str | None = None,
) -> Any:
    """Recursively redact sensitive fields and token patterns from structured payloads."""
    if isinstance(value, str):
        return redact_sensitive_text(value)
    if isinstance(value, list):
        return [
            redact_sensitive_data(
                item,
                preserve_approval_url=preserve_approval_url,
                expected_frontend_origin=expected_frontend_origin,
            )
            for item in value
        ]
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for k, v in value.items():
            key_lower = str(k).lower()
            if key_lower == "confirmation_id" and isinstance(v, str) and v:
                result[k] = "[HELD_BY_SERVER]"
            elif key_lower in _SENSITIVE_KEY_NAMES:
                result[k] = "[REDACTED]"
            elif key_lower == "approval_url" and preserve_approval_url:
                result[k] = (
                    v
                    if is_valid_approval_url(v, frontend_origin=expected_frontend_origin)
                    else None
                )
            else:
                result[k] = redact_sensitive_data(
                    v,
                    preserve_approval_url=preserve_approval_url,
                    expected_frontend_origin=expected_frontend_origin,
                )
        return result
    return value


class AgentEvent(BaseModel):
    """Single typed event emitted over the POST /api/agent/chat SSE stream."""

    model_config = ConfigDict(extra="forbid")

    event: AgentEventType
    data: dict[str, Any] = Field(default_factory=dict)


def format_sse_event(event: AgentEvent) -> str:
    """Serialize an AgentEvent into a standard Server-Sent Events frame."""
    payload = json.dumps(event.data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event.event}\ndata: {payload}\n\n"
