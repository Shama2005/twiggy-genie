"""Bearer-token ASGI authentication middleware and request-scoped user context for /mcp."""

import json
import logging
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

from sqlalchemy.orm import Session, sessionmaker
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from mcp_server.config import ensure_backend_on_path

ensure_backend_on_path()

from app.core.security import InvalidTokenError, decode_access_token  # noqa: E402
from app.db.models import User  # noqa: E402

_logger = logging.getLogger(__name__)

# Matches FastMCP's default max_request_body_size (4 MiB).
MAX_REQUEST_BODY_BYTES = 4 * 1024 * 1024

# Holds ONLY the authenticated user's UUID string (never raw tokens or ORM objects).
_current_mcp_user_id: ContextVar[str | None] = ContextVar("current_mcp_user_id", default=None)

SessionFactory = sessionmaker[Session] | Callable[[], Session]


class MCPAuthenticationError(PermissionError):
    """Raised when a tool executes without a validated authenticated user context."""


def require_mcp_user_id() -> str:
    """Return the authenticated user ID for the active MCP request or fail closed."""
    user_id = _current_mcp_user_id.get()
    if not user_id:
        raise MCPAuthenticationError("Authentication required.")
    return user_id


def extract_bearer_token(headers: list[tuple[bytes, bytes]]) -> str | None:
    """Strictly parse `Authorization: Bearer <token>` from raw ASGI headers."""
    auth_values = [v.decode("latin-1") for k, v in headers if k.lower() == b"authorization"]
    if len(auth_values) != 1:
        return None
    parts = auth_values[0].strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        return None
    return parts[1]


def _unauthorized_response(detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"error": "unauthorized", "detail": detail},
        headers={"WWW-Authenticate": "Bearer"},
    )


def _validate_user_from_token(token: str, session_factory: SessionFactory) -> str | None:
    """Verify JWT (`type='access'` only) and confirm user+profile still exist in DB."""
    try:
        payload = decode_access_token(token)
    except InvalidTokenError:
        return None

    user_id = payload["sub"]
    db = session_factory()
    try:
        user = db.get(User, user_id)
        if user is None or user.profile is None:
            return None
        return str(user.id)
    except Exception as exc:
        _logger.error("MCP auth DB lookup failed (%s)", type(exc).__name__)
        return None
    finally:
        db.close()


class MCPBearerAuthMiddleware:
    """Authenticate every request to the MCP endpoint and reject unknown tool arguments."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        mcp_path: str,
        session_factory: SessionFactory,
        tool_allowed_args: dict[str, frozenset[str]],
    ) -> None:
        self._app = app
        self._mcp_path = mcp_path.rstrip("/") or "/mcp"
        self._session_factory = session_factory
        self._tool_allowed_args = tool_allowed_args

    def _is_mcp_path(self, path: str) -> bool:
        normalized = path.rstrip("/") or "/"
        return normalized == self._mcp_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self._is_mcp_path(scope.get("path", "")):
            await self._app(scope, receive, send)
            return

        token = extract_bearer_token(list(scope.get("headers", [])))
        if token is None:
            resp = _unauthorized_response("Missing or malformed Bearer authentication token.")
            await resp(scope, receive, send)
            return

        user_id = _validate_user_from_token(token, self._session_factory)
        if user_id is None:
            resp = _unauthorized_response("Invalid or expired authentication token.")
            await resp(scope, receive, send)
            return

        # For JSON-RPC POST calls, cap body size while streaming chunks (prevents unbounded RAM use)
        # and reject undeclared tool arguments (e.g., user_id, confirm_high_value).
        replay_receive = receive
        if scope.get("method") == "POST":
            body_chunks: list[bytes] = []
            total_bytes = 0
            more_body = True
            while more_body:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                total_bytes += len(chunk)
                if total_bytes > MAX_REQUEST_BODY_BYTES:
                    resp = JSONResponse(
                        status_code=413,
                        content={
                            "error": "payload_too_large",
                            "detail": f"Request body exceeds maximum size of {MAX_REQUEST_BODY_BYTES} bytes.",
                        },
                    )
                    await resp(scope, receive, send)
                    return
                body_chunks.append(chunk)
                more_body = message.get("more_body", False)
            raw_body = b"".join(body_chunks)

            rejection = self._check_forbidden_tool_args(raw_body)
            if rejection is not None:
                await rejection(scope, receive, send)
                return

            sent = False

            async def _replay() -> dict[str, Any]:
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": raw_body, "more_body": False}
                return {"type": "http.disconnect"}

            replay_receive = _replay

        ctx_token = _current_mcp_user_id.set(user_id)
        try:
            await self._app(scope, replay_receive, send)
        finally:
            _current_mcp_user_id.reset(ctx_token)

    def _validate_single_entry(self, entry: object) -> dict[str, Any] | None:
        if not isinstance(entry, dict) or entry.get("method") != "tools/call":
            return None

        params = entry.get("params")
        if not isinstance(params, dict):
            return None
        tool_name = params.get("name")
        arguments = params.get("arguments")
        if not isinstance(tool_name, str) or tool_name not in self._tool_allowed_args:
            return None
        if arguments is None:
            return None
        if not isinstance(arguments, dict):
            return {
                "jsonrpc": "2.0",
                "id": entry.get("id"),
                "error": {"code": -32602, "message": "Tool arguments must be a JSON object."},
            }

        allowed = self._tool_allowed_args[tool_name]
        unexpected = sorted(k for k in arguments.keys() if k not in allowed)
        if unexpected:
            return {
                "jsonrpc": "2.0",
                "id": entry.get("id"),
                "error": {
                    "code": -32602,
                    "message": f"Unexpected argument(s) not permitted for '{tool_name}': {', '.join(unexpected)}",
                },
            }
        return None

    def _check_forbidden_tool_args(self, raw_body: bytes) -> JSONResponse | None:
        if not raw_body:
            return None
        try:
            payload = json.loads(raw_body)
        except Exception:
            return None

        if isinstance(payload, dict):
            err = self._validate_single_entry(payload)
            return JSONResponse(status_code=200, content=err) if err is not None else None

        if isinstance(payload, list):
            errors = [
                err
                for item in payload
                if (err := self._validate_single_entry(item)) is not None
            ]
            if errors:
                return JSONResponse(
                    status_code=200,
                    content=errors[0] if len(errors) == 1 else errors,
                )
        return None
